"""Private Work-side endpoints for approved floor plan images."""

import base64
import hmac
import json
import time
from pathlib import Path

import os
from dataclasses import dataclass
from threading import BoundedSemaphore

import psycopg
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from PIL import Image
from pydantic import ValidationError

from work import (
    Address,
    Approval,
    Fingerprint,
    Selection,
    approvals,
    approvals_path,
    digest,
    image,
    is_as_built,
    jpeg,
    matches,
    parameters,
    query,
    read_file,
    source,
)

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
slots = BoundedSemaphore(2)
MAX_RELAY_BODY = 1_400_000


@app.middleware("http")
async def private(request: Request, call_next):
    token = os.environ.get("WORK_FLOORPLANS_TOKEN", "")
    auth = request.headers.get("authorization", "")
    if (
        len(token) < 32
        or not token.isascii()
        or not hmac.compare_digest(auth.encode(), ("Bearer " + token).encode())
    ):
        return Response(status_code=401)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, _error: RequestValidationError):
    return Response(status_code=422)


@dataclass
class Plan:
    kind: str
    sha256: str
    analysis: bytes
    preview: bytes
    fingerprint: Fingerprint
    exclusive_area_m2: float | None = None
    size_type: str | None = None


def verified(row: dict, approval: Approval) -> Plan:
    kind, raw = source(row)
    if digest(raw) != approval.source:
        raise ValueError("stale source")
    # The private redacted derivative is the only source for outbound pixels.
    masked = read_file(approvals_path().parent / "masked", approval.masked + ".jpg")
    if digest(masked) != approval.masked or approval.masked == approval.source:
        raise ValueError("stale derivative")
    img = image(masked)
    # Hash the bytes the connector can actually deliver when this plan is selected.
    analysis = jpeg(img, 4096, 94, MAX_RELAY_BODY)
    preview = jpeg(img, 1080, 86, 160 * 1024)
    return Plan(kind, digest(analysis), analysis, preview, Fingerprint.of(img), approval.exclusive_area_m2, approval.size_type)


def automatic(row, folder, record):
    """Only an original-pixel, redacted as-built JPEG can leave the Work host."""
    from asbuilt import VERSION, read_delivery

    kind, raw = source(row)
    key = digest(raw)
    if (
        kind != "as_built"
        or key != record.get("sha")
        or record.get("policy") != VERSION
    ):
        raise ValueError("stale source")
    data, preview = read_delivery(folder, record, raw)
    img = image(data)
    return Plan(
        kind,
        digest(data),
        data,
        preview,
        Fingerprint.of(img),
    )


def prioritize(folder, file_id):
    # Only internal identifiers. The watcher validates current eligibility again.
    priority = Path(folder) / "priority"
    priority.mkdir(exist_ok=True, mode=0o700)
    (priority / file_id).touch(mode=0o600)


def candidates(address: Address) -> tuple[str, list[Plan]]:
    params = parameters(address)
    if not params:
        return "needs_address", []
    rows = query(params)
    if not rows:
        return "no_match", []
    if params["dong"] is None and any(
        row.get("block_conflict") is not False or not matches(row, params)
        for row in rows
    ):
        return "unverified", []
    trusted = approvals()
    folder = os.environ.get("WORK_AS_BUILT_CACHE")
    ready = {}
    deferred = {}
    if folder:
        index = Path(folder) / "ready.json"
        if index.is_file():
            ready = json.loads(index.read_bytes())
        failures = Path(folder) / "deferred.json"
        if failures.is_file():
            deferred = json.loads(failures.read_bytes())
    denied = approvals_path().parent / "blocked"
    plans: list[Plan] = []
    pending = False
    preparing = False
    no_index = False
    inaccessible = False
    addressed = False
    attempted = 0
    seen = set()
    for row in rows:
        if not matches(row, params):
            continue
        addressed = True
        if row["file_id"] is None:
            no_index |= not row.get("indexed")
            pending |= bool(row.get("held_format"))
            continue
        if not is_as_built(row):
            continue
        file_id = str(row["file_id"])
        pending = True
        if (denied / file_id).exists() or row.get("usable") is not True:
            continue
        approval = trusted.get(row["file_id"])
        record = ready.get(file_id, {})
        if approval:
            if approval.case_id != row["case_id"]:
                continue
            key = approval.masked
        elif folder and record.get("case") == str(row["case_id"]):
            key = record["sha"]
        else:
            failure = deferred.get(file_id)
            if failure:
                from processor import can_prepare, version

                if failure["version"] == version(row) and not can_prepare(
                    failure, time.time(), requested=True
                ):
                    inaccessible |= failure.get("reason") != "DrawingHeld"
                    continue
            if folder and not preparing:
                prioritize(folder, file_id)
                preparing = True
            continue
        if key in seen:
            continue
        if attempted >= 12:
            break
        attempted += 1
        try:
            plan = (
                verified(row, approval)
                if approval
                else automatic(row, Path(folder), record)
            )
            if plan.kind != "as_built":
                raise ValueError("wrong source")
        except OSError:
            inaccessible = True
        except (ValueError, Image.DecompressionBombError):
            if not approval and folder and not preparing:
                prioritize(folder, file_id)
                preparing = True
            continue
        else:
            seen.add(key)
            if not any(
                plan.sha256 == prev.sha256 or plan.fingerprint.close(prev.fingerprint)
                for prev in plans
            ):
                plans.append(plan)
        if len(plans) == 4:
            break
    if plans:
        return "found", plans
    if preparing:
        return "preparing", []
    if inaccessible:
        return "unavailable", []
    if pending:
        return "unverified", []
    if no_index:
        return "not_indexed", []
    return ("no_match" if addressed else "needs_address"), []


def lookup(address: Address) -> tuple[str, list[Plan]]:
    if not slots.acquire(blocking=False):
        return "unavailable", []
    try:
        return candidates(address)
    except (
        psycopg.Error,
        KeyError,
        OSError,
        ValueError,
        ValidationError,
        TypeError,
        AttributeError,
    ):
        return "unavailable", []
    finally:
        slots.release()


@app.post("/v1/floorplans/search")
def search(address: Address):
    status, plans = lookup(address)
    return {
        "status": status,
        "candidates": [
            {
                "kind": p.kind,
                **({"exclusive_area_m2": p.exclusive_area_m2} if p.exclusive_area_m2 else {}),
                **({"size_type": p.size_type} if p.size_type else {}),
                "sha256": p.sha256,
                "preview_base64": base64.b64encode(p.preview).decode("ascii"),
            }
            for p in plans
        ],
    }


@app.post("/v1/floorplans/select")
def select(selection: Selection):
    status, plans = lookup(selection)
    if status == "unavailable":
        return JSONResponse({"status": status}, status_code=503)
    for plan in plans:
        if hmac.compare_digest(plan.sha256, selection.sha256):
            return Response(
                content=plan.analysis,
                media_type="image/jpeg",
            )
    return Response(status_code=409)
