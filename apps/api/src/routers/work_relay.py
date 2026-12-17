"""Authenticated outbound Work connector. Redis carries opaque short-lived frames."""

import asyncio
import base64
import hashlib
import hmac
import json
import secrets

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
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


def _channel(settings, key):
    # Keep a draining release from consuming a new master's encrypted messages.
    token = settings.work_floorplan_token.encode()
    return key + ":" + hmac.digest(token, b"work-channel-v1", "sha256").hex()[:32]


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
        from ..services.work_floorplans import LookupDelay

        if not await client.exists(_channel(settings, ONLINE)):
            raise LookupDelay("connector_offline")
        if await client.llen(_channel(settings, QUEUE)) >= 16:
            raise LookupDelay("connector_busy")
        async with client.pipeline() as tx:
            tx.rpush(_channel(settings, QUEUE), frame)
            tx.expire(_channel(settings, QUEUE), 20)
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


@router.post("/pair")
async def pair(request: Request):
    """Seal this boot's connector token to the one pinned RSA public key."""
    settings = get_settings()
    if not (
        settings.work_floorplan_ephemeral
        and settings.work_floorplan_enabled
        and settings.work_floorplan_url == "relay://work"
    ):
        return Response(status_code=404)
    der = bytearray()
    async for part in request.stream():
        if len(der) + len(part) > 1024:
            return Response(status_code=413)
        der.extend(part)
    if not hmac.compare_digest(
        hashlib.sha256(der).hexdigest(), settings.work_floorplan_peer_sha256
    ):
        return Response(status_code=404)
    peer = serialization.load_der_public_key(bytes(der))
    if not isinstance(peer, rsa.RSAPublicKey) or peer.key_size < 3072:
        return Response(status_code=400)
    sealed = peer.encrypt(
        settings.work_floorplan_token.encode(),
        padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=b"jippin-work-v1",
        ),
    )
    return Response(
        content=sealed,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )


def _authenticated(request, settings):
    return (
        settings.work_floorplan_enabled
        and settings.work_floorplan_url == "relay://work"
        and hmac.compare_digest(
            request.headers.get("authorization", "").encode(),
            ("Bearer " + settings.work_floorplan_token).encode(),
        )
    )


@router.post("/check")
async def check(request: Request):
    """An empty search verifies both directions without a session or a Work query."""
    settings = get_settings()
    if not _authenticated(request, settings):
        return Response(status_code=404)
    try:
        async with asyncio.timeout(8):
            reply = await exchange(settings, "search", {})
            if json.loads(reply) == {"status": "needs_address", "candidates": []}:
                return Response(status_code=204)
    except (RedisError, OSError, ValueError, TimeoutError):
        pass
    return Response(status_code=503)


@router.post("/poll")
async def poll(request: Request):
    settings = get_settings()
    if not _authenticated(request, settings):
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
            await client.set(_channel(settings, ONLINE), b"1", ex=45)
            async with asyncio.timeout(22):
                job = await client.blpop(_channel(settings, QUEUE), timeout=18)
            return Response(
                content=job[1] if job else b"", headers={"Cache-Control": "no-store"}
            )
    except (InvalidToken, ValueError):
        return Response(status_code=400)
    except (RedisError, OSError, TimeoutError):
        return Response(status_code=503)
