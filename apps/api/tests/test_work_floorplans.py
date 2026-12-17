"""Exercise public selection through the same session + asset seams as direct uploads."""

import base64
import hashlib
import io
import json
import uuid
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.auth.request_token import RequestUser, require_supabase_request_user
from src.config import get_settings
from src.main import create_app
from src.services import main_flow, storage, work_floorplans as work
from . import _main_flow_db_fake


@pytest.fixture
async def ctx(monkeypatch):
    monkeypatch.setenv("WORK_FLOORPLAN_TOKEN", "t" * 32)
    monkeypatch.setenv("WORK_FLOORPLAN_SIGNING_KEY", "k" * 32)
    monkeypatch.setenv("WORK_FLOORPLAN_URL", "https://bridge.example")
    get_settings.cache_clear()
    db = _main_flow_db_fake.install_main_flow_fake(monkeypatch)
    user = RequestUser(user_id=uuid.uuid4(), is_anonymous=True)
    sid = (
        await main_flow.create_session(
            user_id=user.user_id, is_anonymous_owner=True, judgment_schema_version=None
        )
    )["id"]
    addr = await main_flow.upsert_session_address(
        session_id=sid,
        owner_user_id=user.user_id,
        owner_is_anonymous=True,
        payload={
            "road_address": "서울 강서구 가상로 12",
            "unit_ho": "402호",
            "building_dong": "101동",
        },
    )
    rev = work.address_revision(addr)
    app = create_app()
    app.dependency_overrides[require_supabase_request_user] = lambda: user
    img = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(img, "JPEG")
    data = img.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    candidate = {
        "kind": "as_built",
        "sha256": digest,
        "preview_base64": base64.b64encode(data).decode(),
        "private": "SECRET",
    }

    def handler(req):
        assert req.headers["Authorization"] == "Bearer " + "t" * 32
        payload = json.loads(req.content)
        assert payload["unit_ho"] == "402호"
        if payload.get("building_dong") is None:
            assert payload["dong_absent"] is True
        else:
            assert "dong_absent" not in payload
        assert "user_id" not in payload
        if req.url.path == "/v1/floorplans/search":
            return httpx.Response(
                200, json={"status": "found", "candidates": [candidate, candidate]}
            )
        assert req.url.path == "/v1/floorplans/select" and payload["sha256"] == digest
        return httpx.Response(200, content=data, headers={"content-type": "image/jpeg"})

    orig = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: orig(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setattr(work, "_budget", AsyncMock(return_value=True))
    monkeypatch.setattr(storage, "upload_object", AsyncMock(return_value=True))
    monkeypatch.setattr(storage, "discard_unlinked_work_object", AsyncMock())
    with TestClient(app) as client:
        yield client, f"/sessions/{sid}/work-floorplans/", rev, db, addr, digest
    get_settings.cache_clear()


def search(ctx):
    client, path, rev, *_ = ctx
    return client.post(path + "search", json={"address_revision": rev})


def token(ctx):
    return search(ctx).json()["candidates"][0]["token"]


def select(ctx, t):
    return ctx[0].post(ctx[1] + "select", json={"token": t})


def test_single_building_proof_bound_to_offer_and_selection(ctx):
    client, path, _, db, addr, _ = ctx
    row = db.session_addresses[addr["id"]]
    previous = token(ctx)
    row.update(building_dong=None, building_identity={"dong_absent": True})
    assert select(ctx, previous).status_code == 409
    result = client.post(
        path + "search", json={"address_revision": work.address_revision(row)}
    )
    assert result.json()["status"] == "found"
    token_for_single = result.json()["candidates"][0]["token"]
    row["building_identity"] = {}
    assert select(ctx, token_for_single).status_code == 409
    row["building_identity"] = {"dong_absent": True}
    assert select(ctx, token_for_single).status_code == 201


def test_search_confirm_once(ctx):
    _, _, _, db, addr, digest = ctx
    result = search(ctx)
    assert result.status_code == 200
    assert "no-store" in result.headers["cache-control"]
    assert not db.floorplan_assets and not storage.upload_object.called
    assert len(result.json()["candidates"]) == 1
    assert all(x not in result.text for x in ("SECRET", digest, "402호", "가상로"))
    t = result.json()["candidates"][0]["token"]
    response = select(ctx, t)
    assert response.status_code == 201
    asset = db.floorplan_assets[uuid.UUID(response.json()["id"])]
    assert asset["sha256_hex"] == digest and asset["scan_status"] == "pending"
    assert asset["object_key"].startswith(
        f"{addr['user_id']}/{addr['session_id']}/work/"
    )
    assert db.sessions[addr["session_id"]]["selected_floorplan_asset_id"] == asset["id"]
    assert select(ctx, t).status_code == 409
    storage.upload_object.assert_awaited_once()


def test_stale_address_and_foreign_session(ctx):
    _, _, _, db, addr, _ = ctx
    t = token(ctx)
    assert select(ctx, "invalid").status_code == 409
    db.session_addresses[addr["id"]]["unit_ho"] = "403호"
    assert search(ctx).status_code == 409
    assert select(ctx, t).status_code == 409
    db.sessions[addr["session_id"]]["user_id"] = uuid.uuid4()
    assert search(ctx).status_code == 404
    assert select(ctx, t).status_code == 404
    assert not storage.upload_object.called


async def test_correcting_unit_detaches_previous_work_plan(ctx):
    _, _, _, db, addr, _ = ctx
    assert select(ctx, token(ctx)).status_code == 201
    sid = addr["session_id"]
    session = db.sessions[sid]
    session["judgment_schema"] = {"selected_walls": ["wall"], "wall_objects": [{}]}
    for unit in ("402호", "405호"):
        await main_flow.upsert_session_address(
            session_id=sid,
            owner_user_id=addr["user_id"],
            owner_is_anonymous=True,
            payload={"unit_ho": unit},
        )
        assert bool(session["selected_floorplan_asset_id"]) == (unit == "402호")
    assert session["status"] == "address_ready"
    assert session["judgment_schema"] == {}
    assert len(db.floorplan_assets) == 1


def test_no_approval_or_outage(ctx, monkeypatch):
    for status in ("unverified", "no_match", "needs_address", "unavailable"):
        monkeypatch.setattr(
            work,
            "_call",
            AsyncMock(
                return_value=json.dumps({"status": status, "candidates": []}).encode()
            ),
        )
        assert search(ctx).json() == {"status": status, "candidates": []}
    for failure in (TimeoutError(), httpx.ConnectError("work")):
        monkeypatch.setattr(work, "_call", AsyncMock(side_effect=failure))
        assert search(ctx).json()["status"] == "unavailable"
    monkeypatch.setattr(get_settings(), "work_floorplan_token", "")
    assert search(ctx).json()["status"] == "disabled"


def test_reject_changed_bytes(ctx, monkeypatch):
    t = token(ctx)
    monkeypatch.setattr(work, "_call", AsyncMock(return_value=b"changed"))
    assert select(ctx, t).status_code == 409
    assert not storage.upload_object.called


def test_race_cleanup(ctx, monkeypatch):
    _, _, _, db, addr, _ = ctx
    t = token(ctx)

    async def race(*args, **kwargs):
        db.session_addresses[addr["id"]]["building_dong"] = "102동"
        return True

    monkeypatch.setattr(storage, "upload_object", race)
    assert select(ctx, t).status_code == 409
    assert not db.floorplan_assets
    storage.discard_unlinked_work_object.assert_awaited_once()


def test_expired_and_budget(ctx, monkeypatch):
    t = token(ctx)
    monkeypatch.setattr(work, "_GRANT_TTL", -1)
    assert select(ctx, t).status_code == 409
    monkeypatch.setattr(work, "_budget", AsyncMock(return_value=False))
    assert search(ctx).json()["status"] == "unavailable"
    assert not storage.upload_object.called


@pytest.mark.parametrize("kind", ["before", "layout"])
def test_bridge_cannot_offer_another_kind(ctx, monkeypatch, kind):
    payload = {
        "status": "found",
        "candidates": [{"kind": kind, "sha256": ctx[-1], "preview_base64": "AAAA"}],
    }
    monkeypatch.setattr(
        work, "_call", AsyncMock(return_value=json.dumps(payload).encode())
    )
    assert search(ctx).json() == {"status": "unavailable", "candidates": []}
    storage.upload_object.assert_not_called()


@pytest.mark.parametrize(
    "partial",
    [
        {"unit_ho": None},
        {"building_dong": ""},
        {"unit_ho": "01"},
        {"building_dong": "미정"},
        {"building_dong": None, "building_identity": {"dong_absent": "true"}},
        {"building_dong": None, "building_identity": {"dong_absent": 1}},
        {"building_dong": "101", "building_identity": {"dong_absent": True}},
        {
            "building_dong": None,
            "building_identity": {"dong_absent": True},
            "road_address": None,
            "jibun_address": "서울 강서구 가상동 1",
        },
        {"unit_ho": "100호"},
    ],
)
def test_full_address_required_before_even_querying(ctx, monkeypatch, partial):
    client, path, _, db, addr, _ = ctx
    row = db.session_addresses[addr["id"]]
    row.update(partial)
    call = AsyncMock(side_effect=AssertionError("no Work lookup"))
    monkeypatch.setattr(work, "_call", call)
    resp = client.post(
        path + "search", json={"address_revision": work.address_revision(row)}
    )
    assert resp.json()["status"] == "needs_address"
    call.assert_not_awaited()


async def test_legacy_layout_is_hidden_and_can_be_replaced(ctx, monkeypatch):
    from src.agent.tools import segmentation

    _, _, _, db, address, _ = ctx
    sid = address["session_id"]
    user = address["user_id"]
    selected = select(ctx, token(ctx))
    assert selected.status_code == 201
    asset = db.floorplan_assets[uuid.UUID(selected.json()["id"])]
    assert asset["object_key"].endswith(".as-built.jpg")
    asset["object_key"] = asset["object_key"].replace(".as-built.jpg", ".layout.jpg")
    session = db.sessions[sid]
    session.update(
        rule_eval_result={"verdict": "ALLOW"},
        status="report_ready",
        judgment_schema={"selected_walls": ["wall"]},
    )
    args = dict(session_id=sid, owner_user_id=user, owner_is_anonymous=True)
    view = await main_flow.get_owned_session_view(**args)
    assert view["floorplan_needs_refresh"] and view["status"] == "address_ready"
    assert not view["selected_floorplan_asset_id"] and not view["judgment_schema"]
    assert await main_flow.get_session_verdict(sid) is None
    assert session["status"] == "report_ready"
    assert ctx[0].get(f"/sessions/{sid}/report").status_code == 404
    monkeypatch.setattr(
        storage, "sign_object_url", AsyncMock(side_effect=AssertionError("old data"))
    )
    assert not (
        await segmentation.segment_session_floorplan(**args, settings=get_settings())
    )["ok"]
    assert select(ctx, token(ctx)).status_code == 201
    assert not (await main_flow.get_owned_session_view(**args)).get(
        "floorplan_needs_refresh"
    )


def test_no_layout_packet_on_selection(ctx, monkeypatch):
    raw = b'{"format":"layout-v1"}'
    digest = hashlib.sha256(raw).hexdigest()
    original = token(ctx)
    cipher = work._cipher(get_settings())
    forged = cipher.encrypt(
        cipher.decrypt(original.encode()).rsplit(b":", 1)[0] + b":" + digest.encode()
    ).decode()
    monkeypatch.setattr(work, "_call", AsyncMock(return_value=raw))
    assert select(ctx, forged).status_code == 503
    storage.upload_object.assert_not_awaited()


def test_relay_requires_credentials(ctx, monkeypatch):
    monkeypatch.setattr(get_settings(), "work_floorplan_url", "relay://work")
    assert get_settings().work_floorplan_enabled
    assert ctx[0].post("/internal/work-plans/poll").status_code == 404
    assert (
        ctx[0]
        .post(
            "/internal/work-plans/poll",
            headers={"authorization": "Bearer " + "t" * 32},
            content=b"invalid",
        )
        .status_code
        == 400
    )


def test_pinned_work_identity_seals_only_transport_token(ctx, monkeypatch):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    settings = get_settings()
    client = ctx[0]
    path = "/internal/work-plans/pair"
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    monkeypatch.setattr(settings, "work_floorplan_url", "relay://work")
    monkeypatch.setattr(
        settings, "work_floorplan_peer_sha256", hashlib.sha256(der).hexdigest()
    )
    assert client.post(path, content=der).status_code == 404
    monkeypatch.setattr(settings, "work_floorplan_ephemeral", True)
    assert client.post(path, content=der[:-1]).status_code == 404
    assert client.post(path, content=b"x" * 1025).status_code == 413
    response = client.post(path, content=der)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert len(response.content) == 384
    assert (
        key.decrypt(
            response.content,
            padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=b"jippin-work-v1",
            ),
        )
        == settings.work_floorplan_token.encode()
    )


def test_gunicorn_relay_credential_scope(monkeypatch):
    import os

    from src.gunicorn_config import on_starting

    token = "WORK_FLOORPLAN_TOKEN"
    signing = "WORK_FLOORPLAN_SIGNING_KEY"
    flag = "WORK_FLOORPLAN_EPHEMERAL"
    for var in (token, signing, flag):
        monkeypatch.setenv(var, "")
    monkeypatch.setenv("WORK_FLOORPLAN_URL", "relay://work")
    monkeypatch.setenv("WORK_FLOORPLAN_RELAY_APP", "live")
    monkeypatch.setenv("FLY_APP_NAME", "preview")
    monkeypatch.setenv("WORK_FLOORPLAN_PEER_SHA256", "c" * 64)
    on_starting(None)
    assert not os.environ[token] and not os.environ[signing]
    monkeypatch.setenv("FLY_APP_NAME", "live")
    monkeypatch.setenv(token, "t" * 32)
    on_starting(None)
    assert os.environ[token] == "t" * 32 and not os.environ[signing]
    monkeypatch.setenv(token, "")
    on_starting(None)
    assert os.environ[flag] == "true"
    assert os.environ[token] != os.environ[signing]
    assert min(len(os.environ[v]) for v in (token, signing)) >= 32
    original = os.environ[signing]
    first = os.environ[token]
    monkeypatch.setenv(token, "")
    monkeypatch.setenv(flag, "")
    on_starting(None)
    assert os.environ[flag] == "true"
    assert os.environ[signing] == original
    assert len(os.environ[token]) >= 32
    assert os.environ[token] not in (first, original)


def test_authenticated_readiness_never_needs_an_address(ctx, monkeypatch):
    from src.routers import work_relay

    settings = get_settings()
    monkeypatch.setattr(settings, "work_floorplan_url", "relay://work")
    call = AsyncMock(return_value=b'{"status":"needs_address","candidates":[]}')
    monkeypatch.setattr(work_relay, "exchange", call)
    path = "/internal/work-plans/check"
    headers = {"authorization": "Bearer " + settings.work_floorplan_token}
    assert ctx[0].post(path).status_code == 404
    call.assert_not_awaited()
    assert ctx[0].post(path, headers=headers).status_code == 204
    call.assert_awaited_once_with(settings, "search", {})
    call.side_effect = TimeoutError()
    assert ctx[0].post(path, headers=headers).status_code == 503
