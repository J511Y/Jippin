"""Private Work-side endpoints for approved floor plan images."""

import base64
import hmac
import json
from pathlib import Path

from layout import load_layout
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
    preview = jpeg(img, 640, 82, 160 * 1024)
    return Plan(kind, digest(analysis), analysis, preview, Fingerprint.of(img))


def automatic(row, folder, expected):
    _, raw = source(row)
    if digest(raw) != expected:
        raise ValueError("stale source")
    result = load_layout(folder, raw)
    if result is None:
        raise ValueError("pending")
    img, geometry = result
    # Preview and analysis are rendered solely from the same geometry.
    data = jpeg(img, 4096, 94, 750000)
    if image(data).size != img.size:
        raise ValueError("coordinate mismatch")
    body = json.dumps(
        {
            "format": "layout-v1",
            "jpeg": base64.b64encode(data).decode(),
            "geometry": geometry,
        },
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    if len(body) > MAX_RELAY_BODY:
        raise ValueError("frame budget")
    return Plan(
        "layout",
        digest(body),
        body,
        jpeg(img, 640, 85, 160 * 1024),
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
    trusted = approvals()
    folder = os.environ.get("WORK_LAYOUT_CACHE")
    ready = {}
    if folder:
        index = Path(folder) / "ready.json"
        if index.is_file():
            ready = json.loads(index.read_bytes())
    denied = approvals_path().parent / "blocked"
    plans: list[Plan] = []
    uncertain = False
    no_index = False
    inaccessible = False
    attempted = 0
    seen = set()
    for row in rows:
        if not matches(row, params):
            continue
        if row["file_id"] is None:
            no_index = True
            continue
        uncertain = True
        approval = trusted.get(row["file_id"])
        file_id = str(row["file_id"])
        if (denied / file_id).exists():
            continue
        record = ready.get(file_id, {})
        if approval:
            if approval.case_id != row["case_id"]:
                continue
            key = approval.masked
        elif folder and record.get("case") == str(row["case_id"]):
            key = record["sha"]
        else:
            if folder and attempted == 0:
                if not (Path(folder) / "priority" / file_id).exists():
                    prioritize(folder, file_id)
                    attempted += 1
            continue
        if key in seen:
            continue
        attempted += 1
        try:
            plan = (
                verified(row, approval)
                if approval
                else automatic(row, Path(folder), key)
            )
        except OSError:
            inaccessible = True
        except (ValueError, Image.DecompressionBombError):
            if not approval and folder:
                prioritize(folder, file_id)
            continue
        else:
            seen.add(key)
            if not any(
                plan.sha256 == prev.sha256 or plan.fingerprint.close(prev.fingerprint)
                for prev in plans
            ):
                plans.append(plan)
        if len(plans) == 4 or attempted >= 12:
            break
    if plans:
        return "found", plans
    if inaccessible:
        return "unavailable", []
    if no_index and not uncertain:
        return "not_indexed", []
    return ("unverified" if uncertain else "needs_address"), []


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
                media_type="application/json"
                if plan.kind == "layout"
                else "image/jpeg",
            )
    return Response(status_code=409)
