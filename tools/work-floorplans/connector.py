"""Work initiates all connections. No inbound LAN port or shared database credentials."""

import base64
import hmac
import json
import os
import time
from pathlib import Path

import httpx
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from bridge import MAX_RELAY_BODY, search, select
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
        if len(body) > MAX_RELAY_BODY:
            body = b"unavailable"
    except Exception:
        body = b"unavailable"
    return cipher.encrypt(nonce.encode() + b":" + body)


def pair(client, url, key):
    public = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    response = client.post(url + "/pair", content=public)
    response.raise_for_status()
    return key.decrypt(
        response.content,
        padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=b"jippin-work-v1",
        ),
    ).decode("ascii")


def heartbeat(ok):
    path = os.getenv("WORK_CONNECTOR_HEALTH")
    if path:
        try:
            target = Path(path)
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps({"at": int(time.time()), "ok": ok}))
            temporary.replace(target)
        except OSError:
            print("HealthWriteError", flush=True)


def main():
    url = os.environ["JIPPIN_API_ORIGIN"].rstrip("/") + "/internal/work-plans"
    if not url.startswith("https://"):
        raise ValueError("HTTPS required")
    key = None
    if os.getenv("WORK_CONNECTOR_KEY_FILE"):
        key = serialization.load_pem_private_key(
            Path(os.environ["WORK_CONNECTOR_KEY_FILE"]).read_bytes(), password=None
        )
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 3072:
            raise ValueError("invalid identity")
    token = None if key else os.environ["WORK_FLOORPLANS_TOKEN"]
    pending = b""
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
        while True:
            try:
                if not token:
                    token = pair(client, url, key)
                cipher = Fernet(
                    base64.urlsafe_b64encode(
                        hmac.digest(token.encode(), b"work-rpc-v1", "sha256")
                    )
                )
                response = client.post(
                    url + "/poll",
                    content=pending,
                    headers={"authorization": "Bearer " + token},
                )
                if key and response.status_code in (401, 404):
                    token = None
                pending = b""
                response.raise_for_status()
                heartbeat(True)
                if response.content:
                    pending = dispatch(response.content, cipher)
            except Exception as exc:
                heartbeat(False)
                print(type(exc).__name__, flush=True)
                pending = b""
                time.sleep(10)


if __name__ == "__main__":
    main()
