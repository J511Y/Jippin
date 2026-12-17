"""Plain replies after the address picker. No real register, lead or LLM."""

import asyncio

import pytest

from src.agent.plan_actions import plan_action
from src.routers import sessions
from src.services import (
    home_check,
    main_flow,
    report_content,
    session_register,
    unit_address,
    work_floorplans,
)
from tests.test_agent_plan_actions import submit
from tests.test_agent_verified_review import select_plan, staged


def reply_to(address):
    return {
        "work_address": {"reply_to_address": work_floorplans.address_revision(address)}
    }


@pytest.mark.parametrize(
    "text",
    [
        "동 구분이 없어요.",
        "동이 없어요",
        "저희 아파트는 동이 없는데요",
        "동 없는 아파트입니다",
    ],
)
def test_explicit_single_building_does_not_supply_a_unit(text):
    action = plan_action(text, {"work_address": {"reply_to_address": "a" * 64}})
    assert (
        action
        and action.dong_absent
        and action.dong is action.ho is action.line is None
    )


@pytest.mark.parametrize(
    "text",
    [
        "동을 몰라요",
        "동이 없나요?",
        "동이 없어요. 101동 1203호",
        "옆집은 동이 없어요",
        "동 구분이 없어요. 예를 들어 1203호",
        "동이 없어요. 00라인",
    ],
)
def test_unknown_or_contradictory_text_is_not_a_single_building(text):
    assert plan_action(text, {"work_address": {"reply_to_address": "a" * 64}}) is None


@pytest.mark.parametrize(
    "text", ["동 구분이 없어요.", "동이 없어요. 1203호예요", "동이 없고 3라인이에요"]
)
def test_no_dong_before_an_address_keeps_the_address_picker(text):
    pending = {"work_address": {"awaiting_address": True}}
    action = plan_action(text, pending)
    assert action and action.kind == "resume_address" and action.dong_absent
    assert action.dong is action.ho is action.revision is None


def test_absence_requires_exact_explicit_action():
    message = "동 구분이 없어요. 1203호예요. 건축물대장도 확인해 주세요."
    fields = {"address_revision": "b" * 64, "dong_absent": True, "unit_ho": "1203"}
    assert plan_action(message, {"work_address": fields}).dong_absent
    for extra in (
        {"dong_absent": 1},
        {"dong_absent": "true"},
        {"dong_absent": False},
        {"building_dong": "1"},
        {"building_dong": ""},
        {"unit_line": "03"},
    ):
        assert plan_action(message, {"work_address": {**fields, **extra}}) is None
    assert (
        plan_action(
            message.replace("동 구분이 없어요.", "101동"), {"work_address": fields}
        )
        is None
    )


async def test_no_dong_line_then_exact_unit_keeps_plan_and_issues_only_after_confirmation(
    monkeypatch,
):
    from src.agent.session_context import build_session_state_context
    from tests.test_agent_verified_review import finish

    db, args, sid, owner, address, job = await staged(monkeypatch)
    meta = {
        "work_address": {
            "address_revision": work_floorplans.address_revision(address),
            "dong_absent": True,
            "unit_line": "03",
        }
    }
    _, answers = await submit(
        args, "동 구분이 없어요. 03라인의 준공도면을 찾아 주세요.", meta
    )
    assert answers[0]["content"] == "입력한 동·라인으로 준공도면 조회를 요청했어요."
    saved = await main_flow.get_session_address(sid)
    assert saved["building_dong"] is None and saved["unit_ho"] is None
    assert saved["building_identity"] == {"dong_absent": True, "unit_line": "03"}
    assert unit_address.can_search(saved) and not unit_address.can_issue(saved)
    assert answers[0]["ui_components"][0]["elements"]["fp"]["props"][
        "work_address_revision"
    ] == work_floorplans.address_revision(saved)
    home_check.create_home_check.assert_not_called()
    assert "동 구분 없음" in build_session_state_context(db.sessions[sid], saved)
    aid = await select_plan(args)
    assert (await sessions.get_session(sid, owner)).review_form["status"] == "unit"
    job["addr_dong"] = None
    await submit(args, "1203호예요.", reply_to(saved))
    await asyncio.sleep(0)
    exact = await main_flow.get_session_address(sid)
    assert unit_address.dong_absent(exact) and unit_address.can_issue(exact)
    assert exact["building_identity"] == {"dong_absent": True}
    assert exact["unit_ho"] == "1203" and not main_flow.unit_location_changed(
        saved, exact
    )
    home_check.find_reusable_home_check.assert_not_awaited()
    home_check.create_home_check.assert_awaited_once()
    assert home_check.create_home_check.await_args.kwargs["dong"] == ""
    assert home_check.run_home_check.await_args.kwargs["dong_absent"] is True
    assert (await sessions.get_session(sid, owner)).selected_floorplan_asset_id == aid
    assert session_register._matches(exact, exact["road_address"], None, "1203")
    for wrong in ("없음", "1", "101동", "0", " "):
        assert not session_register._matches(
            exact, exact["road_address"], wrong, "1203"
        )
    missing = {**exact, "building_identity": {}}
    assert not unit_address.can_search(missing) and not unit_address.can_issue(missing)
    assert main_flow.unit_location_changed(exact, missing)
    assert work_floorplans.address_revision(exact) != work_floorplans.address_revision(
        missing
    )
    assert report_content.address_fingerprint(
        exact
    ) != report_content.address_fingerprint(missing)
    finish(job)
    view = await sessions.get_session(sid, owner)
    assert (
        view.register_state["verified"]
        and view.register_state["dong_households"] == 179
    )
    assert view.review_form["status"] == "questions" and not view.has_report
    assert not report_content.current_register(view.judgment_schema, missing)
    # Typed text cannot silently switch to another building after choosing no dong.
    await submit(args, "1동 1203호", reply_to(exact))
    assert (await main_flow.get_session_address(sid))["building_dong"] is None
    assert home_check.create_home_check.await_count == 1


async def test_empty_dong_still_waits_then_customer_can_specify_no_dong(monkeypatch):
    _, args, sid, _, address, _ = await staged(monkeypatch)
    await submit(args, "2호 라인인데요", reply_to(address))
    partial = await main_flow.get_session_address(sid)
    assert not unit_address.can_search(partial)
    await submit(args, "동 구분이 없어요.", reply_to(partial))
    ready = await main_flow.get_session_address(sid)
    assert unit_address.can_search(ready) and unit_address.line(ready) == "02"
    await submit(args, "동이 없어요. 1202호", reply_to(partial))
    home_check.create_home_check.assert_not_called()
    await main_flow.upsert_session_address(**args, payload={"building_dong": "4"})
    switched = await main_flow.get_session_address(sid)
    assert not unit_address.can_search(switched) and not unit_address.dong_absent(
        switched
    )


async def test_typed_single_building_and_unit_at_once(monkeypatch):
    _, args, sid, _, address, job = await staged(monkeypatch)
    job["addr_dong"] = None
    await submit(args, "동이 없어요. 1203호예요.", reply_to(address))
    await asyncio.sleep(0)
    current = await main_flow.get_session_address(sid)
    assert unit_address.can_issue(current) and unit_address.dong_absent(current)
    assert home_check.run_home_check.await_args.kwargs["dong_absent"] is True


@pytest.mark.parametrize(
    "message,dong,ho,line",
    [
        ("106동 04라인이에요.", "106", None, "04"),
        ("제0106동4라인으로 찾아줘", "106", None, "04"),
        ("A동 2라인으로 준공도면을 찾아 주세요.", "A", None, "02"),
        ("106동", "106", None, None),
        ("04라인이요", None, None, "04"),
        ("2호 라인인데요.", None, None, "02"),
        ("2호라인이요", None, None, "02"),
        ("224동 2호 라인인데요", "224", None, "02"),
        ("04라인이요. 호수는 아직 몰라요.", None, None, "04"),
        ("106동 4라인으로 도면 찾아주실 수 있나요?", "106", None, "04"),
        ("106동 1504호 도면 찾아줄래?", "106", "1504", None),
        ("1504호예요.", None, "1504", None),
        ("저희 집은 106동 1504호입니다!", "106", "1504", None),
    ],
)
def test_only_reads_the_residents_own_answer(message, dong, ho, line):
    meta = {"work_address": {"reply_to_address": "a" * 64}}
    assert plan_action(message, None) is None
    action = plan_action(message, meta)
    assert action and action.kind == "unit_reply"
    assert (action.dong, action.ho, action.line) == (dong, ho, line)


@pytest.mark.parametrize(
    "message",
    [
        "같은 동 다른 집인 1604호도 같은 도면일까?",
        "예를 들면 106동 1504호",
        "106동 04라인인가요?",
        "106동이나 107동 04라인",
        "106동 1203호 04라인",
        "우리 집 1504호 옆집 1505호",
        "옆집은 106동 1504호예요.",
        "106동 1504호 아니에요.",
        "106동 1504호예요. 호수는 몰라요.",
        "106동 00라인",
        "0동 04라인",
        "106동 00호",
        "1500호",
        "106동 04호",
        "1504호 라인",
        "2호",
        "2호 라인 아니고 3호 라인이요",
        "04",
        "1504",
        "역삼동 1504호",
        "도면 찾아줘",
        "라인만 알아요.",
    ],
)
def test_no_guess_or_overwrite_from_ambiguous_text(message):
    assert (
        plan_action(message, {"work_address": {"reply_to_address": "a" * 64}}) is None
    )


@pytest.mark.parametrize(
    "message",
    [
        "같은 동 다른 집인 1604호도 같은 도면일까?",
        "예를 들어 101동 1604호",
        "윗집 1604호예요.",
    ],
)
def test_an_example_cannot_authorize_register_via_a_model_tool(message):
    assert not unit_address.supplied_unit(message, "1604", "호")


def test_no_revision_substitution_or_mixed_metadata():
    tag = {"reply_to_address": "a" * 64}
    for meta in [
        {"work_address": {**tag, "unit_ho": "1504"}},
        {"work_address": {**tag, "address_revision": "b" * 64}},
        {"work_address": tag, "extra": "other"},
        {"work_address": {"reply_to_address": "invalid"}},
        {"work_address": {"reply_to_address": []}},
    ]:
        assert plan_action("106동 04라인", meta) is None


async def test_typed_line_then_exact_unit_keeps_wall_selection_and_issues_once(
    monkeypatch,
):
    db, args, sid, owner, address, _ = await staged(monkeypatch)
    rid, answers = await submit(args, "101동 3라인으로 찾아줘", reply_to(address))
    assert db.agent_runs[rid]["current_step"] == "plan_action"
    saved = await main_flow.get_session_address(sid)
    assert saved["building_dong"] == "101"
    assert unit_address.line(saved) == "03" and not saved["unit_ho"]
    assert unit_address.can_search(saved) and not unit_address.can_issue(saved)
    assert answers[0]["ui_components"][0]["elements"]["fp"]["props"][
        "work_address_revision"
    ] == work_floorplans.address_revision(saved)
    aid = await select_plan(args)
    for text, target in [
        ("1203호", address),
        ("1204호요", saved),
        ("102동 1203호입니다.", saved),
        ("03라인이에요", saved),
    ]:
        await submit(args, text, reply_to(target))
        assert await main_flow.get_session_address(sid) == saved
        home_check.create_home_check.assert_not_called()
    await submit(args, "1203호예요.", reply_to(saved))
    await asyncio.sleep(0)
    current = await main_flow.get_session_address(sid)
    assert current["unit_ho"] == "1203" and unit_address.explicit_line(current) is None
    await submit(args, "101동 1203호", reply_to(current))
    await submit(args, "03라인", reply_to(current))
    assert await main_flow.get_session_address(sid) == current
    home_check.create_home_check.assert_awaited_once()
    assert home_check.create_home_check.await_args.kwargs["ho"] == "1203"
    view = await sessions.get_session(sid, owner)
    assert view.selected_floorplan_asset_id == aid
    assert view.judgment_schema["selected_windows"] == ["pred:1", "pred:2"]
    assert not view.has_report


@pytest.mark.parametrize(
    "first,second,ask",
    [
        ("101동이요", "03라인입니다", "호수나 라인"),
        ("3라인", "101동이요", "몇 동"),
        ("1203호예요", "101동", "몇 동"),
    ],
)
async def test_collects_only_missing_fields_and_never_searches_early(
    monkeypatch, first, second, ask
):
    _, args, sid, _, address, _ = await staged(monkeypatch)
    _, answers = await submit(args, first, reply_to(address))
    assert ask in answers[0]["content"]
    assert answers[0]["ui_components"][0]["elements"]["fp"]["props"][
        "work_address_revision"
    ].startswith("unit:")
    partial = await main_flow.get_session_address(sid)
    assert not unit_address.can_search(partial)
    home_check.create_home_check.assert_not_called()
    await submit(args, second, reply_to(partial))
    current = await main_flow.get_session_address(sid)
    assert unit_address.can_search(current)
    assert current["building_dong"] == "101" and unit_address.line(current) == "03"
    assert home_check.create_home_check.await_count == int("호" in first)
