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
    assert response["floorplan_card"] and "await_attachment" not in response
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


@pytest.mark.parametrize("kind", ["disabled", "attached", "handoff"])
async def test_address_lookup_skips_irrelevant_floorplan_request(monkeypatch, kind):
    sid, _, db, ctx, tools = await tool_fixture(monkeypatch, enabled=kind != "disabled")
    if kind == "attached":
        db.sessions[sid]["selected_floorplan_asset_id"] = uuid.uuid4()
    if kind == "handoff":
        ctx.handoff_requested = True
    items = [{"road_addr_part1": "서울특별시 시험구 가상로 10"}]
    monkeypatch.setattr(
        agent_tools,
        "search_address_impl",
        AsyncMock(return_value={"ok": True, "items": items}),
    )
    result = await tools["search_address"].ainvoke({"keyword": "가상 단지"})
    assert not result.get("floorplan_card")
    assert "floorplan_guidance" not in result
    assert not ctx.pending_ui_components


async def test_search_sends_a_single_public_picker_and_waits_for_user(monkeypatch):
    sid, run_id, db, ctx, tools = await tool_fixture(monkeypatch)
    road = "서울특별시 시험구 가상로 10"
    item = {
        "road_addr_part1": road,
        "bd_nm": "시험아파트",
        "unit_ho": "901",
        "other": "private",
    }
    hits = [None, {}, {"road_addr_part1": "123호"}, item, item.copy()] + [
        {"road_addr_part1": f"{road}-{n}"} for n in range(1, 12)
    ]
    monkeypatch.setattr(
        agent_tools,
        "search_address_impl",
        AsyncMock(return_value={"ok": True, "items": hits}),
    )
    ctx.user_message = "시험아파트 224동인데요"
    response = await tools["search_address"].ainvoke({"keyword": "시험아파트"})
    assert response["floorplan_card"] and "await_attachment" not in response
    assert "선택" in response["floorplan_guidance"]
    await tools["emit_address_candidates"].ainvoke(
        {
            "candidates": [
                {"id": "unverified", "road_address": "서울특별시 다른구 거짓로 20"}
            ]
        }
    )
    await tools["confirm_address"].ainvoke({"road_address": road})
    await tools["confirm_address"].ainvoke({"building_dong": "224"})
    for component in (
        {"type": "AddressCandidates", "props": {"candidates": []}},
        {"kind": "address-candidates", "payload": {}},
        {"kind": "floorplan-request", "payload": {"address_options": []}},
        {"x": {"type": "FloorplanRequest", "props": {"address_options": []}}},
        {"x": {"type": "AddressCandidates", "props": {}}},
    ):
        injected = await tools["emit_ui_component"].ainvoke({"components": [component]})
        assert not injected["ok"]
    saved = db.agent_runs[run_id]["pending_ui"]
    assert len(saved) == len(ctx.pending_ui_components) == 1
    props = saved[0]["elements"]["fp"]["props"]
    assert props["work_address_revision"] == "needs_address"
    assert props["address_options"] == [
        {"road_address": road, "apartment_name": "시험아파트"},
        *({"road_address": f"{road}-{n}"} for n in range(1, 10)),
    ]
    assert "private" not in str(saved) and "거짓로" not in str(saved)
    assert sid not in db.session_addresses


async def test_followup_does_not_choose_any_road_or_invent_a_unit(monkeypatch):
    from tests.test_agent_plan_actions import setup_session, submit

    db, args = await setup_session(monkeypatch)
    for question in ("2호 라인인데요", "도면 찾아줘요"):
        _, messages = await submit(
            args, question, {"work_address": {"awaiting_address": True}}
        )
        assert len(messages) == 1
        assert messages[0]["content"] == (
            "2호 라인으로 찾으려면 주소를 먼저 선택해 주세요."
            if "라인" in question
            else "먼저 우리 집 주소를 선택해 주세요."
        )
        assert messages[0]["ui_components"][0]["elements"]["fp"]["props"] == {
            "prior_asset_id": None,
            "work_address_revision": "needs_address",
        }
        assert not db.session_addresses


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


# --- confirm_address: 고객이 보낸 주소만 저장하되 선택 자체는 거부하지 않는다 ----

ROAD = "서울특별시 시험구 가상로 10"
JIBUN = "서울특별시 시험구 가상동 123-4"


def _saved(db, sid):
    return next(
        (row for row in db.session_addresses.values() if row["session_id"] == sid),
        None,
    )


def _register(monkeypatch):
    lookup = AsyncMock(return_value={"status": "querying"})
    monkeypatch.setattr(agent_tools, "check_building_register_impl", lookup)
    return lookup


@pytest.mark.parametrize("enabled", [False, True])
async def test_picked_road_is_saved_without_the_jibun_the_model_added(
    monkeypatch, enabled
):
    sid, _, db, ctx, tools = await tool_fixture(monkeypatch, enabled=enabled)
    # 주소 카드가 보내는 문장에는 도로명과 건물 이름만 있다.
    ctx.user_message = f"이 주소로 진행할게요: {ROAD} (시험아파트)"
    result = await tools["confirm_address"].ainvoke(
        {"road_address": ROAD, "jibun_address": JIBUN, "apartment_name": "시험아파트"}
    )
    assert result["ok"] is True
    assert result["address"]["road_address"] == ROAD
    assert result["address"]["jibun_address"] is None
    assert _saved(db, sid)["road_address"] == ROAD
    assert not _saved(db, sid).get("jibun_address")
    assert ctx.address_unresolved is False


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("road", [ROAD, f"{ROAD} (116동, 시험아파트)"])
async def test_unit_reply_keeps_the_saved_road_even_with_a_bracket_suffix(
    monkeypatch, enabled, road
):
    sid, _, db, ctx, tools = await tool_fixture(monkeypatch, enabled=enabled)
    lookup = _register(monkeypatch)
    ctx.user_message = f"이 주소로 진행할게요: {ROAD} (시험아파트)"
    await tools["confirm_address"].ainvoke({"road_address": ROAD})

    # 다음 턴: 고객은 동·호수만 말하고, 모델이 저장된 도로명을 다시 넘긴다.
    ctx.user_message = "116동 802호요"
    result = await tools["confirm_address"].ainvoke(
        {"road_address": road, "building_dong": "116", "unit_ho": "802"}
    )
    assert result["ok"] is True
    saved = _saved(db, sid)
    assert (saved["building_dong"], saved["unit_ho"]) == ("116", "802")
    # 괄호 설명이 붙은 표기로 저장된 주소를 덮어쓰지 않는다.
    assert saved["road_address"] == result["address"]["road_address"] == ROAD
    assert lookup.await_args.kwargs["road_addr"] == ROAD
    assert result["register_status"] == "querying"


@pytest.mark.parametrize("saved_first", [False, True])
async def test_road_from_neither_the_message_nor_the_session_is_not_saved(
    monkeypatch, saved_first
):
    sid, _, db, ctx, tools = await tool_fixture(monkeypatch, enabled=False)
    lookup = _register(monkeypatch)
    if saved_first:
        ctx.user_message = ROAD
        await tools["confirm_address"].ainvoke({"road_address": ROAD})
    ctx.user_message = "116동 802호요"
    other = "서울특별시 다른구 거짓로 20"
    for road in (other, f"{other} (116동)", f"{ROAD}1", f"{ROAD}(시험아파트)"):
        result = await tools["confirm_address"].ainvoke(
            {"road_address": road, "building_dong": "116", "unit_ho": "802"}
        )
        assert result["ok"] is False
        assert result["error_code"] == "ADDRESS_NOT_CONFIRMED"
        assert "저장되지 않았습니다" in result["guidance"]
    assert ctx.address_unresolved is True
    saved = _saved(db, sid)
    if saved_first:
        assert saved["road_address"] == ROAD
        assert not saved.get("building_dong") and not saved.get("unit_ho")
    else:
        assert saved is None
    lookup.assert_not_awaited()
