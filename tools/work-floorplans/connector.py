"""Work initiates all connections. No inbound LAN port or shared database credentials."""

import base64
import hmac
import json
import os
import time

import httpx
from cryptography.fernet import Fernet

from bridge import search, select
from work import Address, Selection


def dispatch(frame, cipher):
    nonce, action, payload = json.loads(cipher.decrypt(frame, ttl=15))
    try:
        if action == "search":
            body = json.dumps(search(Address.model_validate(payload))).encode()
        elif action == "select":
            response = select(Selection.model_validate(payload))
            body = {200: response.body, 409: b"stale"}.get(
                response.status_code, b"unavailable"
            )
        else:
            raise ValueError("action")
        if len(body) > 1400000:
            body = b"unavailable"
    except Exception:
        body = b"unavailable"
    return cipher.encrypt(nonce.encode() + b":" + body)


def main():
    url = os.environ["JIPPIN_API_ORIGIN"].rstrip("/") + "/internal/work-plans/poll"
    if not url.startswith("https://"):
        raise ValueError("HTTPS required")
    token = os.environ["WORK_FLOORPLANS_TOKEN"]
    cipher = Fernet(
        base64.urlsafe_b64encode(hmac.digest(token.encode(), b"work-rpc-v1", "sha256"))
    )
    pending = b""
    with httpx.Client(
        headers={"authorization": "Bearer " + token}, timeout=30, trust_env=False
    ) as client:
        while True:
            try:
                response = client.post(url, content=pending)
                pending = b""
                response.raise_for_status()
                if response.content:
                    pending = dispatch(response.content, cipher)
            except Exception as exc:
                print(type(exc).__name__, flush=True)
                pending = b""
                time.sleep(10)


if __name__ == "__main__":
    main()
