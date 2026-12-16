"""An unconfirmed address must leave a usable next step in the current chat."""

import uuid
from unittest.mock import AsyncMock

import pytest

from src.agent import tools as agent_tools
from tests.test_agent_work_card import tool_fixture


@pytest.mark.parametrize("failed", [False, True])
async def test_empty_lookup_offers_retry_and_upload_without_searching_previous_home(
    monkeypatch, failed
):
    sid, run_id, db, ctx, tools = await tool_fixture(monkeypatch)
    db.session_addresses[sid] = {"session_id": sid, "unit_ho": "old"}
    result = (
        {"ok": False, "error_code": "ADDRESS_SEARCH_FAILED"}
        if failed
        else {"ok": True, "total_count": 0, "items": []}
    )
    monkeypatch.setattr(
        agent_tools, "search_address_impl", AsyncMock(return_value=result)
    )
    response = await tools["search_address"].ainvoke({"keyword": "가상 단지"})
    assert response["floorplan_card"] and response["await_attachment"]
    assert "지역과 아파트 이름" in response["floorplan_guidance"]
    assert "가상 단지" not in response["floorplan_guidance"]
    await tools["emit_floorplan_request"].ainvoke({})
    saved = db.agent_runs[run_id]["pending_ui"]
    assert len(saved) == len(ctx.pending_ui_components) == 1
    assert (
        saved[0]["elements"]["fp"]["props"]["work_address_revision"] == "needs_address"
    )
    assert "old" not in str(saved)
    assert "work_address_revision" not in response


@pytest.mark.parametrize("kind", ["disabled", "attached", "handoff", "has_candidates"])
async def test_address_lookup_skips_irrelevant_floorplan_request(monkeypatch, kind):
    sid, _, db, ctx, tools = await tool_fixture(monkeypatch, enabled=kind != "disabled")
    if kind == "attached":
        db.sessions[sid]["selected_floorplan_asset_id"] = uuid.uuid4()
    if kind == "handoff":
        ctx.handoff_requested = True
    items = [{"road_addr_part1": "가상로 10"}] if kind == "has_candidates" else []
    monkeypatch.setattr(
        agent_tools,
        "search_address_impl",
        AsyncMock(return_value={"ok": True, "items": items}),
    )
    result = await tools["search_address"].ainvoke({"keyword": "가상 단지"})
    assert not result.get("floorplan_card")
    assert "floorplan_guidance" not in result
    assert not ctx.pending_ui_components


async def test_confirm_after_failed_lookup_starts_current_address_search(monkeypatch):
    _, _, _, ctx, tools = await tool_fixture(monkeypatch)
    monkeypatch.setattr(
        agent_tools,
        "search_address_impl",
        AsyncMock(return_value={"ok": True, "items": []}),
    )
    await tools["search_address"].ainvoke({"keyword": "없는 이름"})
    ctx.user_message = "가상로 1, 101호"
    await tools["confirm_address"].ainvoke(
        {"road_address": "가상로 1", "unit_ho": "101"}
    )
    current = ctx.pending_ui_components[-1]["elements"]["fp"]["props"]
    assert current["work_address_revision"].startswith("unit:")
