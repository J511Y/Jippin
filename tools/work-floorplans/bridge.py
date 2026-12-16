"""Private Work-side endpoints for approved floor plan images."""

import base64
import hmac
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
    analysis = jpeg(img, 4096, 94, 10 * 1024 * 1024)
    preview = jpeg(img, 640, 82, 160 * 1024)
    return Plan(kind, digest(analysis), analysis, preview, Fingerprint.of(img))


def candidates(address: Address) -> tuple[str, list[Plan]]:
    params = parameters(address)
    if not params:
        return "needs_address", []
    rows = query(params)
    if not rows:
        return "no_match", []
    trusted = approvals()
    plans: list[Plan] = []
    uncertain = False
    attempted = 0
    seen = set()
    for row in rows:
        if not matches(row, params):
            continue
        uncertain = True
        approval = trusted.get(row["file_id"])
        if (
            not approval
            or approval.case_id != row["case_id"]
            or approval.masked in seen
        ):
            continue
        attempted += 1
        try:
            plan = verified(row, approval)
        except (OSError, ValueError, Image.DecompressionBombError):
            # Missing or modified files never authorize a different image.
            pass
        else:
            seen.add(approval.masked)
            if not any(
                plan.sha256 == prev.sha256 or plan.fingerprint.close(prev.fingerprint)
                for prev in plans
            ):
                plans.append(plan)
        if len(plans) == 4 or attempted >= 12:
            break
    if plans:
        return "found", plans
    return ("unverified" if uncertain else "needs_address"), []


def lookup(address: Address) -> tuple[str, list[Plan]]:
    if not slots.acquire(blocking=False):
        return "unavailable", []
    try:
        return candidates(address)
    except (psycopg.Error, KeyError, OSError, ValueError, ValidationError):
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
            return Response(content=plan.analysis, media_type="image/jpeg")
    return Response(status_code=409)
