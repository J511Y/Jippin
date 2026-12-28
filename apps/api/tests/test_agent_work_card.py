"""세션 주소 → 도면 카드 연결. 외부 모델, 원본 도면 및 운영 DB는 사용하지 않는다."""

from __future__ import annotations

import asyncio
import sys
import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from src.agent.tools import RunContext, build_tools
from src.config import Settings
from src.services import main_flow
from tests._main_flow_db_fake import install_main_flow_fake


@pytest.mark.parametrize("pct", [-1, 101])
def test_canary_percent_bounds(pct: int) -> None:
    with pytest.raises(ValidationError):
        Settings(agent_sol_percent=pct)


@pytest.mark.parametrize("initial", [0, 100])
async def test_sol_is_sticky_for_started_sessions(monkeypatch, initial):
    install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    settings = Settings(agent_sol_percent=initial)
    monkeypatch.setattr(main_flow, "get_settings", lambda: settings)
    base = settings.agent_model

    async def execute() -> str:
        row = await main_flow.create_agent_run(
            session_id=session["id"], owner_user_id=owner, model=base
        )
        await main_flow.mark_agent_run_running(run_id=row["id"])
        await main_flow.finalize_agent_run(run_id=row["id"], status="succeeded")
        return row["model"]

    first = await execute()
    assert first == (main_flow.SOL_MODEL if initial else base)
    settings.agent_sol_percent = 100 if not initial else 1
    assert await execute() == first
    settings.agent_sol_percent = 0
    assert await execute() == base
    assert settings.agent_model == base


async def tool_fixture(monkeypatch, *, enabled=True):
    fake = install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    sid = session["id"]
    run = await main_flow.create_agent_run(
        session_id=sid, owner_user_id=owner, model="openai:gpt-5.6-luna"
    )
    monkeypatch.setitem(
        sys.modules,
        "src.services.work_floorplans",
        SimpleNamespace(address_revision=lambda row: f"revision-{row['unit_ho']}"),
    )
    ctx = RunContext()
    tools = build_tools(
        session_id=sid,
        run_id=run["id"],
        owner_user_id=owner,
        owner_is_anonymous=False,
        run_context=ctx,
        settings=SimpleNamespace(work_floorplan_enabled=enabled),
    )
    return sid, run["id"], fake, ctx, {t.name: t for t in tools}


async def test_confirm_auto_card_once_per_revision(monkeypatch):
    _, rid, fake, ctx, tools = await tool_fixture(monkeypatch)
    from src.agent import tools as agent_tools
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        agent_tools,
        "check_building_register_impl",
        AsyncMock(return_value={"status": "querying"}),
    )
    ctx.user_message = "테스트로 1 101동 101호"
    result = await tools["confirm_address"].ainvoke(
        {"road_address": "테스트로 1", "building_dong": "101", "unit_ho": "101"}
    )
    assert result["floorplan_card"] is True and "await_attachment" not in result
    assert "revision-" not in str(result)
    assert "방 배치" in result["floorplan_guidance"]
    assert "테스트로" not in result["floorplan_guidance"]
    replies = await asyncio.gather(
        *(tools["emit_floorplan_request"].ainvoke({}) for _ in range(2))
    )
    assert all(reply["duplicate"] for reply in replies)
    assert all(
        reply["floorplan_guidance"] == result["floorplan_guidance"] for reply in replies
    )
    assert len(fake.agent_runs[rid]["pending_ui"]) == 1
    ctx.user_message = "201호로 바꿀게요."
    await tools["confirm_address"].ainvoke({"unit_ho": "201"})
    cards, _ = ctx.drain_ui()
    assert [c["elements"]["fp"]["props"] for c in cards] == [
        {"work_address_revision": "revision-101", "prior_asset_id": None},
        {"work_address_revision": "revision-201", "prior_asset_id": None},
    ]


@pytest.mark.parametrize("enabled", [False, True])
async def test_disabled_or_missing_address_allows_upload(monkeypatch, enabled):
    _, _, _, ctx, tools = await tool_fixture(monkeypatch, enabled=enabled)
    if not enabled:
        ctx.user_message = "테스트로 1"
        res = await tools["confirm_address"].ainvoke({"road_address": "테스트로 1"})
        assert not res.get("floorplan_card")
    request = await tools["emit_floorplan_request"].ainvoke({})
    guidance = request["floorplan_guidance"]
    assert ("지역과 아파트 이름" in guidance) is enabled
    assert ("직접 첨부용" in guidance) is not enabled
    assert "needs_address" not in guidance
    cards, _ = ctx.drain_ui()
    assert len(cards) == 1
    props = {"prior_asset_id": None}
    if enabled:
        props["work_address_revision"] = "needs_address"
    assert cards[0]["elements"]["fp"]["props"] == props


async def test_existing_asset_skips_search_and_permits_replacement(monkeypatch):
    sid, _, fake, ctx, tools = await tool_fixture(monkeypatch)
    aid = uuid.uuid4()
    fake.sessions[sid]["selected_floorplan_asset_id"] = aid
    ctx.user_message = "테스트로 1"
    await tools["confirm_address"].ainvoke({"road_address": "테스트로 1"})
    assert not ctx.pending_ui_components
    result = await tools["emit_floorplan_request"].ainvoke({"reason": "다른 도면"})
    assert "직접 첨부용" in result["floorplan_guidance"]
    assert str(aid) not in result["floorplan_guidance"]
    assert ctx.pending_ui_components[0]["elements"]["fp"]["props"] == {
        "prior_asset_id": str(aid),
        "reason": "다른 도면",
    }


async def test_work_asset_does_not_offer_a_second_upload(monkeypatch):
    sid, _, fake, ctx, tools = await tool_fixture(monkeypatch)
    aid = uuid.uuid4()
    fake.sessions[sid]["selected_floorplan_asset_id"] = aid
    fake.floorplan_assets[aid] = {"object_key": f"owner/{sid}/work/{aid}.as-built.jpg"}
    result = await tools["emit_floorplan_request"].ainvoke({"reason": "다른 도면"})
    assert not result["floorplan_card"]
    assert "전문가" in result["floorplan_guidance"] and not ctx.pending_ui_components


async def test_model_cannot_supply_own_address_revision(monkeypatch):
    _, _, _, ctx, tools = await tool_fixture(monkeypatch)
    result = await tools["emit_ui_component"].ainvoke(
        {"components": [{"root": "x", "elements": {"x": {"type": "FloorplanRequest"}}}]}
    )
    assert not result["ok"]
    assert not ctx.pending_ui_components
