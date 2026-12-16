"""Read-only Work search. A session receives only approved previews and opaque grants."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import io
import json
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from cryptography.fernet import Fernet, InvalidToken
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError

from ..auth.request_token import RequestUser
from ..config import Settings, get_settings
from ..errors import ZippinException
from ..logging import get_logger
from . import main_flow, storage

logger = get_logger("zippin.work_floorplans")
_QUERY = ("road_address", "jibun_address", "apartment_name", "building_dong", "unit_ho")
_CONTEXT = (
    *_QUERY,
    "id",
    "session_id",
    "user_id",
    "floor_no",
    "size_type",
    "exclusive_area_m2",
    "building_identity",
)
_GRANT_TTL = 600
_MAX_IMAGE = 10 * 1024**2
_MAX_PREVIEW = 160 * 1024
Kind = Literal["as_built", "before", "layout"]
Status = Literal[
    "found", "no_match", "not_indexed", "unverified", "needs_address", "unavailable"
]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    address_revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class SelectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=1, max_length=1024)


class _Preview(BaseModel):
    kind: Kind
    preview_base64: str = Field(max_length=4 * ((_MAX_PREVIEW + 2) // 3))


class _Match(_Preview):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class _Matches(BaseModel):
    status: Status
    candidates: list[_Match] = Field(max_length=4)


class Candidate(_Preview):
    token: str


class SearchResult(BaseModel):
    status: Status | Literal["disabled"]
    candidates: list[Candidate] = Field(default_factory=list)


def _context(row: dict[str, Any]) -> dict[str, Any]:
    return {k: row.get(k) for k in _CONTEXT}


def address_revision(address: dict[str, Any]) -> str:
    # On conflict, session_addresses retains its UUID. Bind cards to actual values.
    payload = json.dumps(_context(address), default=str, sort_keys=True).encode()
    return hmac.digest(
        get_settings().work_floorplan_signing_key.encode(),
        b"revision:" + payload,
        "sha256",
    ).hex()


def _cipher(settings: Settings) -> Fernet:
    key = hmac.digest(
        settings.work_floorplan_signing_key.encode(), b"work-selection-v1", "sha256"
    )
    return Fernet(base64.urlsafe_b64encode(key))


async def _owned(session_id: uuid.UUID, user: RequestUser) -> None:
    session = await main_flow.get_owned_session(
        session_id, owner_user_id=user.user_id, owner_is_anonymous=user.is_anonymous
    )
    expiry = session.get("expires_at")
    if (
        session.get("selected_floorplan_asset_id")
        or session.get("status") in {"deleted", "expired"}
        or (expiry and expiry <= datetime.now(UTC))
    ):
        raise main_flow.stale_work_floorplan()


async def _budget(settings: Settings, user: RequestUser) -> bool:
    # Bound enumeration across sessions belonging to the same authenticated user.
    key = f"work-floorplans:{user.user_id}"
    async with Redis.from_url(
        settings.redis_url, socket_timeout=1, socket_connect_timeout=1
    ) as client:
        async with client.pipeline() as tx:
            tx.incr(key)
            tx.expire(key, 60, nx=True)
            count, _ = await tx.execute()
    return count <= 20


async def _call(
    settings: Settings,
    user: RequestUser,
    address: dict[str, Any],
    digest: str | None = None,
) -> bytes:
    payload = {k: address.get(k) for k in _QUERY}
    if digest:
        payload["sha256"] = digest
    action = "select" if digest else "search"
    url = f"{settings.work_floorplan_url.rstrip('/')}/v1/floorplans/{action}"
    headers = {
        "Authorization": f"Bearer {settings.work_floorplan_token}",
        "Accept-Encoding": "identity",
    }
    limit = _MAX_IMAGE if digest else 1024**2
    async with asyncio.timeout(15 if digest else 8):
        if not await _budget(settings, user):
            raise ValueError("rate limit")
        if settings.work_floorplan_url == "relay://work":
            from ..routers.work_relay import exchange

            data = await exchange(settings, action, payload)
            if len(data) > limit:
                raise ValueError("relay frame too large")
            return data
        async with httpx.AsyncClient(
            timeout=12, trust_env=False, follow_redirects=False
        ) as client:
            async with client.stream(
                "POST", url, json=payload, headers=headers
            ) as response:
                if digest and response.status_code == 409:
                    raise main_flow.stale_work_floorplan()
                response.raise_for_status()
                mime = (
                    response.headers.get("content-type", "")
                    .split(";")[0]
                    .strip()
                    .lower()
                )
                if mime not in (
                    ("image/jpeg", "application/json")
                    if digest
                    else ("application/json",)
                ):
                    raise ValueError("unexpected type")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > limit:
                        raise ValueError("response too large")
                    data.extend(chunk)
                return bytes(data)


def _jpeg(data: bytes, max_pixels: int) -> None:
    with Image.open(io.BytesIO(data), formats=("JPEG",)) as picture:
        if picture.width * picture.height > max_pixels or not data.endswith(
            b"\xff\xd9"
        ):
            raise ValueError("invalid dimensions or truncated image")
        picture.load()


_FAILURES = (
    httpx.HTTPError,
    RedisError,
    OSError,
    ValueError,
    TimeoutError,
    Image.DecompressionBombError,
    KeyError,
    TypeError,
)


async def search(
    session_id: uuid.UUID, user: RequestUser, revision: str
) -> SearchResult:
    await _owned(session_id, user)
    settings = get_settings()
    if not settings.work_floorplan_enabled:
        return SearchResult(status="disabled")
    address = await main_flow.get_session_address(session_id)
    if not address:
        return SearchResult(status="needs_address")
    if not hmac.compare_digest(address_revision(address), revision):
        raise main_flow.stale_work_floorplan()
    if not (address.get("road_address") or address.get("jibun_address")):
        return SearchResult(status="needs_address")
    try:
        matches = _Matches.model_validate_json(await _call(settings, user, address))
        if bool(matches.candidates) != (matches.status == "found"):
            raise ValueError("inconsistent match status")
        result = SearchResult(status=matches.status)
        seen: set[str] = set()
        cipher = _cipher(settings)
        for match in matches.candidates:
            if match.sha256 in seen:
                continue
            preview = base64.b64decode(match.preview_base64, validate=True)
            if len(preview) > _MAX_PREVIEW:
                raise ValueError("preview too large")
            await asyncio.to_thread(_jpeg, preview, 4_000_000)
            seen.add(match.sha256)
            token = cipher.encrypt(
                f"{session_id}:{user.user_id}:{revision}:{match.sha256}".encode()
            )
            result.candidates.append(
                Candidate(
                    kind=match.kind,
                    preview_base64=match.preview_base64,
                    token=token.decode(),
                )
            )
    except _FAILURES as exc:
        logger.warning("work_search_unavailable", reason=type(exc).__name__)
        return SearchResult(status="unavailable")
    # Do not display a response for an address edited during the bridge call.
    if (
        address_revision(await main_flow.get_session_address(session_id) or {})
        != revision
    ):
        raise main_flow.stale_work_floorplan()
    return result


def _layout_key(path: str, digest: str) -> str:
    return "work:layout:" + hashlib.sha256((path + ":" + digest).encode()).hexdigest()


async def cache_layout(settings, path, digest, geometry, jpeg):
    # No OCR, source identifiers, raw drawing or user-controlled upload keys.
    if not isinstance(geometry, dict) or not isinstance(geometry.get("image"), dict):
        raise ValueError("layout shape")
    rows = geometry.get("predictions")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise ValueError("region count")
    with Image.open(io.BytesIO(jpeg), formats=("JPEG",)) as im:
        if max(im.size) > 4096 or geometry["image"] != {
            "width": im.width,
            "height": im.height,
        }:
            raise ValueError("layout size")
        for row in rows:
            poly = row["polygon"]
            if (
                not isinstance(poly, list)
                or not 6 <= len(poly) <= 8192
                or len(poly) % 2
                or any(
                    type(v) not in (int, float) or not 0 <= v <= im.size[i % 2]
                    for i, v in enumerate(poly)
                )
            ):
                raise ValueError("layout polygon")
    async with Redis.from_url(
        settings.redis_url, socket_timeout=2, socket_connect_timeout=2
    ) as client:
        await client.set(
            _layout_key(path, digest),
            json.dumps(geometry, allow_nan=False),
            ex=30 * 86400,
        )


async def saved_layout(settings, asset):
    try:
        async with Redis.from_url(
            settings.redis_url, socket_timeout=2, socket_connect_timeout=2
        ) as client:
            data = await client.get(
                _layout_key(asset["object_key"], asset["sha256_hex"])
            )
            return json.loads(data) if data else None
    except _FAILURES:
        return None


async def select(
    session_id: uuid.UUID, user: RequestUser, token: str
) -> dict[str, Any]:
    await _owned(session_id, user)
    settings = get_settings()
    address = await main_flow.get_session_address(session_id)
    if not settings.work_floorplan_enabled or not address:
        raise main_flow.stale_work_floorplan()
    try:
        raw = _cipher(settings).decrypt(token.encode(), ttl=_GRANT_TTL)
        sid, uid, revision, digest = raw.decode().split(":")
    except (InvalidToken, ValueError):
        raise main_flow.stale_work_floorplan() from None
    if (
        sid != str(session_id)
        or uid != str(user.user_id)
        or address_revision(address) != revision
    ):
        raise main_flow.stale_work_floorplan()
    bucket = settings.session_floorplan_bucket
    path = f"{user.user_id}/{session_id}/work/{uuid.uuid4()}.jpg"
    try:
        data = await _call(settings, user, address, digest)
        if hashlib.sha256(data).hexdigest() != digest:
            raise main_flow.stale_work_floorplan()
        if data.startswith(b"{"):
            packet = json.loads(data)
            if not isinstance(packet, dict) or packet.get("format") != "layout-v1":
                raise ValueError("unsupported layout")
            data = base64.b64decode(packet["jpeg"], validate=True)
            digest = hashlib.sha256(data).hexdigest()
            path = path.removesuffix(".jpg") + ".layout.jpg"
            await cache_layout(settings, path, digest, packet["geometry"], data)
        await asyncio.to_thread(_jpeg, data, 32_000_000)
        uploaded = await storage.upload_object(
            settings,
            bucket=bucket,
            object_path=path,
            content=data,
            content_type="image/jpeg",
            upsert=False,
            operation="work_floorplan",
        )
        if not uploaded:
            raise ValueError("storage unavailable")
    except _FAILURES as exc:
        logger.warning("work_selection_unavailable", reason=type(exc).__name__)
        raise ZippinException(
            "Could not retrieve this floorplan.",
            code="WORK_FLOORPLAN_UNAVAILABLE",
            http_status=503,
        ) from None
    try:
        return await main_flow.create_floorplan_asset(
            session_id=session_id,
            owner_user_id=user.user_id,
            owner_is_anonymous=user.is_anonymous,
            expected_work_address=_context(address),
            payload={
                "bucket": bucket,
                "object_key": path,
                "byte_size": len(data),
                "content_type": "image/jpeg",
                "sha256_hex": digest,
            },
        )
    except ZippinException as exc:
        # Only remove an object when it definitely wasn't linked.
        if exc.code in {"WORK_FLOORPLAN_STALE", "SESSION_NOT_FOUND"}:
            await storage.discard_unlinked_work_object(
                settings, session_id=session_id, user_id=user.user_id, path=path
            )
        raise
