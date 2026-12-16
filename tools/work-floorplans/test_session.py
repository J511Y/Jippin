"""Run from apps/api with python -m pytest ../../tools/work-floorplans/test_session.py.

Real agent tool, both ASGI apps and file verification. Synthetic rows and storage.
"""

from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

import bridge
from test_bridge import ADDRESS, TOKEN, add, env  # noqa: F401


@pytest.mark.asyncio
async def test_agent_to_work(env, monkeypatch):  # noqa: F811
    pytest.importorskip("src.agent")
    from src.agent import tools as agent_tools
    from src.agent.tools import RunContext, build_tools
    from src.auth.request_token import RequestUser, require_supabase_request_user
    from src.config import get_settings
    from src.main import create_app
    from src.services import main_flow, storage, work_floorplans
    from tests._main_flow_db_fake import install_main_flow_fake

    monkeypatch.setenv("WORK_FLOORPLAN_URL", "https://work.example")
    monkeypatch.setenv("WORK_FLOORPLAN_TOKEN", TOKEN)
    monkeypatch.setenv("WORK_FLOORPLAN_SIGNING_KEY", "y" * 32)
    monkeypatch.setenv("TEST_MODE", "true")
    get_settings.cache_clear()
    try:
        db = install_main_flow_fake(monkeypatch)
        user = RequestUser(user_id=uuid4(), is_anonymous=True)
        row = await main_flow.create_session(
            user_id=user.user_id, is_anonymous_owner=True, judgment_schema_version=None
        )
        sid = row["id"]
        ctx = RunContext()
        tools = build_tools(
            session_id=sid,
            owner_user_id=user.user_id,
            owner_is_anonymous=True,
            run_context=ctx,
            run_id=uuid4(),
            settings=get_settings(),
        )
        confirm = next(t for t in tools if t.name == "confirm_address")
        register = AsyncMock(return_value={"status": "querying"})
        monkeypatch.setattr(agent_tools, "check_building_register_impl", register)
        # A tool supplying a full unit cannot replace a missing customer answer.
        ctx.user_message = ADDRESS["road_address"]
        first = await confirm.ainvoke(ADDRESS)
        assert first["floorplan_card"] and first["unit_required"]
        prompts, _ = ctx.drain_ui()
        detail = prompts[0]["elements"]["fp"]["props"]["work_address_revision"]
        assert detail.startswith("unit:")
        assert not (await main_flow.get_session_address(sid))["unit_ho"]
        register.assert_not_called()

        ctx.user_message = "101동 402호예요."
        result = await confirm.ainvoke(ADDRESS)
        assert result["floorplan_card"] and not result["unit_required"]
        register.assert_awaited_once()
        (card,) = ctx.pending_ui_components
        rev = card["elements"]["fp"]["props"]["work_address_revision"]
        app = create_app()
        app.dependency_overrides[require_supabase_request_user] = lambda: user
        orig = httpx.AsyncClient
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda **kw: orig(transport=httpx.ASGITransport(app=bridge.app), **kw),
        )
        monkeypatch.setattr(work_floorplans, "_budget", AsyncMock(return_value=True))
        monkeypatch.setattr(storage, "upload_object", AsyncMock(return_value=True))
        with TestClient(app) as client:
            path = f"/sessions/{sid}/work-floorplans/"

            def search():
                response = client.post(path + "search", json={"address_revision": rev})
                assert response.status_code == 200
                return response.json()

            add(env, approve=False)
            assert search()["status"] == "unverified"
            add(env)
            add(env, quality=90)
            add(env, x=416, name="변경전-모형.jpg", approve=False)
            plans = search()["candidates"]
            assert [p["kind"] for p in plans] == ["as_built"]
            assert not db.floorplan_assets
            selected = client.post(path + "select", json={"token": plans[0]["token"]})
            assert selected.status_code == 201
            assert (
                str(db.sessions[sid]["selected_floorplan_asset_id"])
                == selected.json()["id"]
            )
            assert (
                b"SENSITIVE" not in storage.upload_object.await_args.kwargs["content"]
            )
    finally:
        get_settings.cache_clear()
