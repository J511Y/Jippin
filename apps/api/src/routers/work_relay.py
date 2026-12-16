"""Authenticated outbound Work connector. Redis carries opaque short-lived frames."""

import asyncio
import base64
import hmac
import json
import secrets

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Request, Response
from redis.asyncio import Redis
from redis.exceptions import RedisError

from ..config import get_settings
from ..services import main_flow

router = APIRouter(prefix="/internal/work-plans", include_in_schema=False)
QUEUE = "work:inbox:v1"
ONLINE = "work:online:v1"
LIMIT = 2 * 1024**2


def _fernet(token: str) -> Fernet:
    return Fernet(
        base64.urlsafe_b64encode(hmac.digest(token.encode(), b"work-rpc-v1", "sha256"))
    )


def _client(settings):
    return Redis.from_url(
        settings.redis_url, socket_connect_timeout=2, socket_timeout=24
    )


async def exchange(settings, action, payload):
    """A random reply key and a Fernet-bound ID prevent cross-session delivery."""
    nonce = secrets.token_hex(24)
    cipher = _fernet(settings.work_floorplan_token)
    frame = cipher.encrypt(json.dumps([nonce, action, payload]).encode())
    async with _client(settings) as client:
        if not await client.exists(ONLINE) or await client.llen(QUEUE) >= 16:
            raise ValueError("connector offline or busy")
        async with client.pipeline() as tx:
            tx.rpush(QUEUE, frame)
            tx.expire(QUEUE, 20)
            await tx.execute()
        reply = await client.blpop(
            "work:out:" + nonce, timeout=12 if action == "select" else 6
        )
    if not reply:
        raise TimeoutError
    try:
        message = cipher.decrypt(reply[1], ttl=20)
    except InvalidToken:
        raise ValueError("invalid frame") from None
    if not message.startswith(nonce.encode() + b":"):
        raise ValueError("reply mismatch")
    body = message[49:]
    if body == b"stale":
        raise main_flow.stale_work_floorplan()
    if body == b"unavailable":
        raise ValueError("connector failed")
    return body


@router.post("/poll")
async def poll(request: Request):
    settings = get_settings()
    if (
        not settings.work_floorplan_enabled
        or settings.work_floorplan_url != "relay://work"
        or not hmac.compare_digest(
            request.headers.get("authorization", "").encode(),
            ("Bearer " + settings.work_floorplan_token).encode(),
        )
    ):
        return Response(status_code=404)
    try:
        async with _client(settings) as client:
            buf = bytearray()
            async for chunk in request.stream():
                if len(buf) + len(chunk) > LIMIT:
                    return Response(status_code=413)
                buf.extend(chunk)
            if buf:
                frame = bytes(buf)
                plain = _fernet(settings.work_floorplan_token).decrypt(frame, ttl=20)
                nonce = plain[:48].decode()
                if (
                    len(nonce) != 48
                    or plain[48:49] != b":"
                    or any(c not in "0123456789abcdef" for c in nonce)
                ):
                    return Response(status_code=400)
                async with client.pipeline() as tx:
                    tx.rpush("work:out:" + nonce, frame)
                    tx.expire("work:out:" + nonce, 20)
                    await tx.execute()
            await client.set(ONLINE, b"1", ex=45)
            async with asyncio.timeout(22):
                job = await client.blpop(QUEUE, timeout=18)
            return Response(
                content=job[1] if job else b"", headers={"Cache-Control": "no-store"}
            )
    except (InvalidToken, ValueError):
        return Response(status_code=400)
    except (RedisError, OSError, TimeoutError):
        return Response(status_code=503)
