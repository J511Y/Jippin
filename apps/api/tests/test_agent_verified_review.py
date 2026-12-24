"""Offline agent → session → report regressions. No LLM, real register or lead is used."""

import asyncio
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.agent import review
from src.agent.plan_actions import SKIP_REGISTER, plan_action
from src.agent.session_context import build_session_state_context
from src.agent.tools import domain
from src.errors import ZippinException
from src.routers import sessions
from src.schemas.agent import AgentMessageItem
from src.services import (
    home_check,
    main_flow,
    report_content,
    session_register,
    unit_address,
    work_floorplans,
)
from tests.test_agent_plan_actions import META, ROAD, TEXT, setup_session, submit

UNIT_TEXT = "101동 1203호예요. 건축물대장도 확인해 주세요."
LINE_TEXT = "101동 03라인의 준공도면을 찾아 주세요."


def unit_meta(address, **part):
    return {
        "work_address": {
            "address_revision": work_floorplans.address_revision(address),
            "building_dong": "101",
            **part,
        }
    }


async def select_plan(args, suffix=".as-built.jpg", folder="work/"):
    session_id = args["session_id"]
    uid = args["owner_user_id"]
    saved = await main_flow.create_floorplan_asset(
        **args,
        payload={
            "bucket": "session-floorplans",
            "object_key": f"{uid}/{session_id}/{folder}test{suffix}",
            "content_type": "image/jpeg",
            "byte_size": 1500,
        },
    )
    await main_flow.merge_judgment_schema(
        **args,
        patch={
            "wall_objects": [],
            "window_objects": [{"id": "pred:1"}, {"id": "pred:2"}],
            "vlm_supplement": {
                "confidence": 0.85,
                "judgment_hints": {"floor_count": 18, "has_sprinkler": True},
            },
        },
    )
    await main_flow.merge_judgment_schema(
        **args,
        patch={"selected_windows": ["pred:1", "pred:2"]},
        validate_selection=True,
    )
    return saved["id"]


async def staged(monkeypatch):
    db, args = await setup_session(monkeypatch)
    sid = args["session_id"]
    owner = SimpleNamespace(user_id=args["owner_user_id"], is_anonymous=True)
    await submit(args, TEXT, META)
    address = await main_flow.get_session_address(sid)
    job = uuid.uuid4()
    row = {
        "id": job,
        "status": "querying",
        "road_addr": ROAD,
        "addr_dong": "101",
        "addr_ho": "1203",
    }
    monkeypatch.setattr(
        home_check, "find_reusable_home_check", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(home_check, "create_home_check", AsyncMock(return_value=row))
    monkeypatch.setattr(home_check, "run_home_check", AsyncMock(return_value=None))
    monkeypatch.setattr(home_check, "get_home_check_row", AsyncMock(return_value=row))
    return db, args, sid, owner, address, row


def finish(row):
    row.update(
        status="completed",
        exclusive_floor="12층",
        building_floors="지상 26층",
        violation=False,
        exclusive_violation=False,
        exclusive_area_m2=82,
        heading_comm_unique_no="heading",
        heading_detail={"dong_households": 179, "source": "issued_heading_pdf"},
    )


async def test_two_windows_do_not_bypass_unit_register_and_explicit_answers(
    monkeypatch,
):
    db, args, sid, owner, address, row = await staged(monkeypatch)
    _, answers = await submit(args, LINE_TEXT, unit_meta(address, unit_line="03"))
    saved = await main_flow.get_session_address(sid)
    assert unit_address.line(saved) == "03" and not saved["unit_ho"]
    assert unit_address.can_search(saved) and not unit_address.can_issue(saved)
    context = build_session_state_context(db.sessions[sid], saved)
    assert context and "101동 03라인" in context and "정확한 호수 필요" in context
    home_check.create_home_check.assert_not_called()
    assert answers[0]["ui_components"][0]["elements"]["fp"]["props"][
        "work_address_revision"
    ] == work_floorplans.address_revision(saved)
    aid = await select_plan(args)
    assert (await sessions.get_session(sid, owner)).review_form["status"] == "unit"
    # A stale picker is inert even for the session owner.
    await submit(args, UNIT_TEXT, unit_meta(address, unit_ho="1203"))
    home_check.create_home_check.assert_not_called()
    await submit(args, UNIT_TEXT, unit_meta(saved, unit_ho="1203"))
    home_check.create_home_check.assert_awaited_once_with(
        user_id=owner.user_id,
        is_anonymous=True,
        road_addr=ROAD,
        dong="101",
        ho="1203",
        jibun_addr=None,
    )
    await asyncio.sleep(0)
    assert (await main_flow.get_session_inputs(sid))[0] == aid
    _, answers = await submit(
        args, "도면에서 고른 창호 2곳의 철거 가능성을 검토해 주세요."
    )
    assert "저장" in answers[0]["content"]
    view = await sessions.get_session(sid, owner)
    assert view.review_form["status"] == "pending" and not view.has_report
    context = build_session_state_context(
        db.sessions[sid], await main_flow.get_session_address(sid)
    )
    assert (
        context and "101동 1203호 03라인" in context and "대장 조회 진행 중" in context
    )
    assert "정확한 호수 필요" not in context and "다시 조회" not in context
    home_check.create_home_check.assert_awaited_once()
    for fields in (
        {},
        {"wall_type": "NON_LOAD_BEARING", "has_sprinkler": True, "floor_count": 1},
    ):
        result = await domain.evaluate_rules_impl(
            session_id=sid, judgment_values=fields, run_context=domain.RunContext()
        )
        assert result["error_code"] == "REVIEW_INCOMPLETE" and "result" not in result
    assert not (
        await domain.set_completion_decision_impl(
            session_id=sid,
            completion_decision="PROCEED_RULE",
            run_context=domain.RunContext(),
        )
    )["ok"]
    assert db.sessions[sid]["rule_eval_result"] is None
    finish(row)
    ready = await sessions.get_session(sid, owner)
    assert ready.register_state["verified"]
    assert ready.register_state["dong_households"] == 179
    form = ready.review_form
    assert form["status"] == "questions" and form["floor"] == 12
    assert not ready.has_report
    await submit(
        args,
        "이 내용으로 리포트를 만들어 주세요.",
        {"review": {"revision": form["revision"], "answers": {}}},
    )
    assert db.sessions[sid]["rule_eval_result"] is None
    values = {
        "boundary": "inner",
        "sprinkler": "no",
        "window": "open",
        "stairs": "one",
        "escape": "yes",
    }
    text = "창호 실내와 발코니 사이 · 스프링클러 아니요 · 바깥 창 열리는 창 · 계단실 한 곳 · 대피공간·경량칸막이 있어요\n이 내용으로 리포트를 만들어 주세요."
    meta = {"review": {"revision": form["revision"], "answers": values}}
    await submit(args, text.replace("아니요", "전체에 닿아요"), meta)
    assert db.sessions[sid]["rule_eval_result"] is None
    _, answers = await submit(args, text, meta)
    assert "준비" in answers[0]["content"]
    assert (
        answers[0]["ui_components"][0]["elements"]["j"]["props"]["rule_backed"] is True
    )
    assert (await sessions.get_session(sid, owner)).has_report
    report = await sessions.get_session_report(sid, owner)
    items = {i["code"]: i for i in report.estimate["items"]}
    assert (
        items["RESIDENT_CONSENT"]["amount_min"]
        == items["RESIDENT_CONSENT"]["amount_max"]
        == 220_000
    )
    assert "179세대" in items["RESIDENT_CONSENT"]["note"]
    assert "FIRE_PANEL" in items and "FIRE_DOOR" in items
    # Re-reading a terminal job must not issue or clear a second report.
    current = await main_flow.get_session_address(sid)
    await submit(args, UNIT_TEXT, unit_meta(current, unit_ho="1203"))
    assert home_check.create_home_check.await_count == 1
    assert (await sessions.get_session(sid, owner)).has_report
    await main_flow.upsert_session_address(**args, payload={"unit_ho": "1204"})
    changed = await sessions.get_session(sid, owner)
    assert not changed.has_report and not changed.selected_floorplan_asset_id
    assert changed.register_state is None
    await submit(args, text, meta)
    assert not (await sessions.get_session(sid, owner)).has_report


async def test_background_sync_closes_even_without_a_second_tool_call(monkeypatch):
    db, args, sid, owner, address, row = await staged(monkeypatch)

    async def run(*_, **__):
        finish(row)
        row["change_list"] = [
            {"date": "1999-01-01", "reason": "발코니 행위허가", "source": "exclusive"}
        ] + [
            {"date": f"{year}-08-23", "reason": "건축물 표시변경", "source": "heading"}
            for year in range(2000, 2025)
        ]

    monkeypatch.setattr(home_check, "run_home_check", run)
    await submit(args, UNIT_TEXT, unit_meta(address, unit_ho="1203"))
    if session_register._tasks:
        await asyncio.gather(*session_register._tasks)
    js = db.sessions[sid]["judgment_schema"]
    assert js["register_request"]["status"] == "completed"
    assert js["register_supplement"]["permit_count"] == 1
    assert js["register_supplement"]["permit_entries"][0]["date"] == "1999-01-01"
    await select_plan(args)
    view = await sessions.get_session(sid, owner)
    assert view.review_form["questions"][-1]["key"] == "history"


async def test_work_coordinate_frame_follows_current_verified_attachment(monkeypatch):
    db, args, sid, owner, _, _ = await staged(monkeypatch)
    first = await select_plan(args)
    asset = db.floorplan_assets[first]
    for width, height in ((None, 450), (1000, 0), (-1, 800)):
        asset.update(width_px=width, height_px=height)
        assert (await sessions.get_session(sid, owner)).work_plan_size is None
    asset.update(width_px=1000, height_px=800)
    view = await sessions.get_session(sid, owner)
    assert view.work_plan_size == (1000, 800)
    assert view.model_dump(mode="json")["work_plan_size"] == [1000, 800]
    for key in ("user/photo.jpg", "user/work/old.layout.jpg"):
        asset["object_key"] = key
        assert (await sessions.get_session(sid, owner)).work_plan_size is None
    asset["object_key"] = "user/work/first.as-built.jpg"
    replacement = await select_plan(args)
    assert replacement != first
    assert (await sessions.get_session(sid, owner)).work_plan_size is None


async def test_legacy_asset_is_read_only_and_can_be_replaced(monkeypatch):
    db, args, sid, owner, address, _ = await staged(monkeypatch)
    old = await select_plan(args)
    db.floorplan_assets[old]["object_key"] = (
        f"{owner.user_id}/{sid}/work/old.layout.jpg"
    )
    await main_flow.append_internal_chat_message(
        session_id=sid,
        role="assistant",
        content="이전 판정",
        ui_components=[{"type": "JudgmentSummary"}],
    )
    for message in db.chat_messages.values():
        message["metadata"].pop("plan_policy", None)
    original_ids = set(db.chat_messages)
    await main_flow.append_internal_chat_message(
        session_id=sid, role="assistant", content="새 안내"
    )
    history = await main_flow.list_session_chat_messages(**args)
    assert [m["content"] for m in history] == [TEXT, "새 안내"]
    assert original_ids.issubset(db.chat_messages)
    with pytest.raises(ZippinException) as invalid:
        await main_flow.merge_judgment_schema(
            **args, patch={"selected_windows": ["pred:1"]}, validate_selection=True
        )
    assert invalid.value.code == "ANALYSIS_INPUT_STALE"
    db.sessions[sid].update(
        rule_eval_result={"verdict": "WARN"},
        status="report_ready",
        completion_decision="PROCEED_RULE",
    )
    view = await sessions.get_session(sid, owner)
    assert view.floorplan_needs_refresh and not view.has_report
    assert view.work_detail_revision == work_floorplans.address_revision(address)
    assert not view.selected_floorplan_asset_id and not view.review_form
    assert not view.judgment_schema.get("selected_windows")
    with pytest.raises(ZippinException, match=".*") as exc:
        await sessions.get_session_report(sid, owner)
    assert exc.value.code == "REPORT_NOT_READY"
    assert db.sessions[sid]["selected_floorplan_asset_id"] == old
    assert db.sessions[sid]["rule_eval_result"] == {"verdict": "WARN"}
    fresh = await select_plan(args)
    assert [
        m["content"] for m in await main_flow.list_session_chat_messages(**args)
    ] == [TEXT, "새 안내"]
    assert (await sessions.get_session(sid, owner)).work_attached
    assert (
        fresh != old
        and not (await sessions.get_session(sid, owner)).floorplan_needs_refresh
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"unit_ho": "03"},
        {"unit_ho": "1203", "unit_line": "03"},
        {"unit_line": "03"},
        {"unit_ho": "1202"},
        {"building_dong": "102", "unit_ho": "1203"},
    ],
)
def test_unit_metadata_cannot_substitute_for_a_user_choice(fields):
    assert (
        plan_action(
            UNIT_TEXT,
            {
                "work_address": {
                    "building_dong": "101",
                    "address_revision": "a" * 64,
                    **fields,
                }
            },
        )
        is None
    )


async def test_check_rejects_guessed_contacts_or_unit(monkeypatch):
    _, args, sid, _, address, _ = await staged(monkeypatch)
    for road, dong, ho in (
        (ROAD, "", ""),
        (ROAD, "101", "03"),
        (ROAD, "101", "1203"),
        ("", "101", "1203"),
    ):
        assert not (
            await domain.check_building_register_impl(
                **args, road_addr=road, dong=dong, ho=ho
            )
        )["ok"]
    home_check.create_home_check.assert_not_called()
    assert not unit_address.can_search(address)
    assert not unit_address.supplied_unit("101동 1203호 대신 1204호", "1204", "호")
    assert not unit_address.supplied_unit("테스트동 123번지", "트", "동")
    assert unit_address.supplied_unit("테스트동 제101동 1203호", "101동", "동")


async def test_expired_and_changed_evidence_do_not_set_verdict(monkeypatch):
    _, args, sid, owner, address, row = await staged(monkeypatch)
    await submit(args, UNIT_TEXT, unit_meta(address, unit_ho="1203"))
    aid = await select_plan(args)
    finish(row)
    view = await sessions.get_session(sid, owner)
    form = view.review_form
    address = await main_flow.get_session_address(sid)
    current = view.judgment_schema
    for update in [
        {"is_violation": True},
        {"exclusive_verified": False},
    ]:
        altered = {
            **current,
            "register_supplement": {**current["register_supplement"], **update},
        }
        assert review.form(sid, aid, altered, address)["status"] == "hold"
    stale = {**current, "vlm_supplement": {"confidence": 0.2}}
    assert review.form(sid, aid, stale, address)["status"] == "hold"
    await main_flow.merge_judgment_schema(
        **args, patch={"selected_windows": ["pred:1"]}
    )
    assert (await sessions.get_session(sid, owner)).review_form["revision"] != form[
        "revision"
    ]
    saved = await main_flow.set_session_verdict(
        session_id=sid,
        rule_eval_result={"verdict": "WARN"},
        expected_fields=review.evidence(current),
        expected_address_fingerprint=report_content.address_fingerprint(address),
    )
    assert saved is None


@pytest.mark.parametrize("reuse", [False, True])
async def test_unit_correction_cannot_leave_an_unstarted_job(monkeypatch, reuse):
    _, args, sid, owner, original, row = await staged(monkeypatch)
    await main_flow.upsert_session_address(
        **args, payload={"building_dong": "101", "unit_ho": "1203"}
    )
    reg = session_register.RegisterSession(sid, owner.user_id, True)
    failed = AsyncMock()
    monkeypatch.setattr(home_check, "fail_pending_check", failed)

    async def change(**kwargs):
        await main_flow.upsert_session_address(**args, payload={"unit_ho": "1204"})
        return row

    if reuse:
        monkeypatch.setattr(home_check, "find_reusable_home_check", change)
    else:
        monkeypatch.setattr(home_check, "create_home_check", change)
    with pytest.raises(ZippinException):
        await reg.start(road=ROAD, dong="101", ho="1203")
    if reuse:
        failed.assert_not_called()
    else:
        failed.assert_awaited_once_with(row["id"])
    home_check.run_home_check.assert_not_called()
    assert not (await main_flow.get_session_judgment_schema(sid)).get(
        "register_request"
    )


@pytest.mark.parametrize("size", [1, 2, 7, 200])
async def test_retiring_replies_keeps_pages_full_and_current_inputs_visible(
    monkeypatch, size
):
    db, args, sid, owner, _, _ = await staged(monkeypatch)
    old = await select_plan(args)
    db.floorplan_assets[old]["object_key"] = f"{owner.user_id}/{sid}/work/old.jpg"
    start = db.floorplan_assets[old]["created_at"]
    db.chat_messages.clear()

    # Include enough turns to cross the real 200-row boundary too.
    count = 204 if size == 200 else 7
    for n in range(count):
        await main_flow.append_chat_message(**args, payload={"content": str(n)})
        await main_flow.append_internal_chat_message(
            session_id=sid, role="assistant", content="이전 도면 판정"
        )
    for msg in db.chat_messages.values():
        msg["metadata"].pop("plan_policy", None)
    await main_flow.append_chat_message(**args, payload={"content": "새 질문"})
    await main_flow.append_internal_chat_message(
        session_id=sid, role="assistant", content="현재 답변"
    )
    await main_flow.append_chat_message(
        **args,
        payload={"content": "답변 대기", "metadata": {"reply_retired": True}},
    )
    for n, msg in enumerate(db.chat_messages.values()):
        msg["created_at"] = start + timedelta(seconds=n + 1)
    visible: list[AgentMessageItem] = []
    cursor = None
    for _ in range(count + 4):
        page = await main_flow.list_session_chat_messages(
            **args, limit=size, after_message_id=cursor
        )
        assert len(page) <= size
        visible.extend(AgentMessageItem.model_validate(m) for m in page)
        if len(page) < size:
            break
        cursor = page[-1]["id"]
    assert [m.content for m in visible] == [
        *(str(n) for n in range(count)),
        "새 질문",
        "현재 답변",
        "답변 대기",
    ]
    assert [m.reply_retired for m in visible] == [True] * count + [False] * 3
    assert all("reply_retired" not in row for row in db.chat_messages.values())


def test_history_filter_accepts_old_cards_with_non_mapping_elements():
    assert not main_flow._is_floorplan_request({"elements": ["bad"]})
    assert main_flow._is_floorplan_request(
        {"elements": {"fp": {"type": "FloorplanRequest"}}}
    )
    assert main_flow._is_floorplan_request({"kind": "floorplan-request"})
    assert not main_flow._is_floorplan_request(None)


async def test_legacy_review_note_opens_editable_consultation_without_a_verdict(
    monkeypatch,
):
    db, args, sid, _, _, _ = await staged(monkeypatch)
    memo = "창호 실내와 발코니 사이 · 허가 이력 같은 부위인지 모르겠어요"
    _, replies = await submit(args, memo + "\n이전 답변으로 상담을 이어가고 싶어요.")
    props = replies[0]["ui_components"][0]["elements"]["ch"]["props"]
    assert props["prefill_message"] == memo
    assert props["from_session"] == str(sid)
    assert not db.sessions[sid].get("rule_eval_result")


def test_unit_history_excludes_heading_before_cleaning_and_reports_inspection():
    row = {
        "change_list": [
            {"source": "heading", "reason": "행위허가 발코니 확장 사용검사 완료"},
            {"source": "heading", "reason": "행위허가 다른 세대"},
            {"source": "exclusive", "reason": "발코니 확장 행위허가"},
            {"source": "exclusive", "reason": "사용검사 신청"},
        ]
    }
    req = {"home_check_id": "job", "address_fingerprint": "a"}
    detail = session_register._supplement(row, req)
    assert detail["permit_count"] == 2
    assert detail["inspection_record"] == "mentioned"
    assert all(e["source"] == "전유부" for e in detail["permit_entries"])
    row["change_list"].append(
        {"source": "exclusive", "reason": "발코니 확장 사용검사 완료"}
    )
    assert (
        session_register._supplement(row, req)["inspection_record"] == "completed_entry"
    )
    row["change_list"] = row["change_list"][:2]
    detail = session_register._supplement(row, req)
    assert detail["permit_count"] == 0 and detail["inspection_record"] == "no_entry"


async def test_written_resident_answer_selects_only_explicit_meaning():
    from src.agent.written_answers import resolve

    q = {
        "key": "boundary",
        "title": "창의 위치",
        "options": [
            {"value": "inner", "label": "실내와 발코니 사이"},
            {"value": "outer", "label": "외부와 직접 닿는 창 포함"},
        ],
    }
    assert await resolve(q, "둘 다 실내와 발코니 사이") == "inner"
    assert await resolve(q, "한 곳은 모르겠어요") is None


def skip_meta(address=None, **extra):
    pick = {"register_skip": True, **extra}
    if address is not None:
        pick["address_revision"] = work_floorplans.address_revision(address)
    return {"work_address": pick}


@pytest.mark.parametrize(
    "text,metadata",
    [
        (SKIP_REGISTER, None),
        ("건축물대장 없이 해 주세요.", {"work_address": {"register_skip": True}}),
        (SKIP_REGISTER, {"work_address": {"register_skip": "true"}}),
        (SKIP_REGISTER, {"work_address": {"register_skip": True, "unit_ho": "1"}}),
        (
            SKIP_REGISTER,
            {"work_address": {"register_skip": True, "address_revision": "now"}},
        ),
        (SKIP_REGISTER, {"work_address": {"register_skip": True}, "note": "x"}),
    ],
)
def test_only_the_exact_skip_button_skips_the_register(text, metadata):
    assert plan_action(text, metadata) is None


async def test_resident_can_skip_the_register_and_the_report_says_so(monkeypatch):
    db, args, sid, owner, address, row = await staged(monkeypatch)
    await submit(args, LINE_TEXT, unit_meta(address, unit_line="03"))
    saved = await main_flow.get_session_address(sid)
    aid = await select_plan(args)
    assert (await sessions.get_session(sid, owner)).review_form["status"] == "unit"
    # 이전 주소를 본 화면의 버튼은 아무것도 바꾸지 않는다.
    _, answers = await submit(args, SKIP_REGISTER, skip_meta(address))
    assert "주소가 바뀌었어요" in answers[0]["content"]
    assert (await sessions.get_session(sid, owner)).review_form["status"] == "unit"
    _, answers = await submit(args, SKIP_REGISTER, skip_meta(saved))
    assert "확인하지 못한 채로 검토" in answers[0]["content"]
    skipped = await main_flow.get_session_address(sid)
    assert unit_address.register_skipped(skipped)
    assert unit_address.line(skipped) == "03" and not skipped["unit_ho"]
    home_check.create_home_check.assert_not_called()
    view = await sessions.get_session(sid, owner)
    assert view.selected_floorplan_asset_id == aid and view.register_state is None
    form = view.review_form
    assert form["status"] == "questions" and form["register_unchecked"] is True
    assert form["floor"] is None
    keys = [q["key"] for q in form["questions"]]
    assert "floor" in keys and "history" not in keys
    context = build_session_state_context(db.sessions[sid], skipped)
    assert context and "건축물대장 없이 검토하기로 선택" in context
    assert "리포트 보류" not in context and "정확한 호수 필요" not in context
    # 모델은 고객 대신 답하거나 판정을 만들 수 없다.
    result = await domain.evaluate_rules_impl(
        session_id=sid,
        judgment_values={"wall_type": "NON_LOAD_BEARING", "floor_count": 1},
        run_context=domain.RunContext(),
    )
    assert result["error_code"] == "REVIEW_INCOMPLETE"
    values = {
        "boundary": "inner",
        "floor": "12",
        "sprinkler": "no",
        "window": "open",
        "stairs": "one",
        "escape": "yes",
    }
    text = (
        "창호 실내와 발코니 사이 · 세대 층 12층 · 스프링클러 아니요 · 바깥 창 열리는 창"
        " · 계단실 한 곳 · 대피공간·경량칸막이 있어요\n이 내용으로 리포트를 만들어 주세요."
    )
    _, answers = await submit(
        args, text, {"review": {"revision": form["revision"], "answers": values}}
    )
    assert "건축물대장은 확인하지 않았어요" in answers[0]["content"]
    card = answers[0]["ui_components"][0]["elements"]["j"]["props"]
    assert card["rule_backed"] is True
    assert card["risks"] == [review.REGISTER_UNCHECKED_NOTE]
    assert (
        review.REGISTER_UNCHECKED_NOTE
        in db.sessions[sid]["rule_eval_result"]["additional_checks"]
    )
    report = await sessions.get_session_report(sid, owner)
    assert (
        review.REGISTER_UNCHECKED_NOTE in report.rule_eval_result["additional_checks"]
    )
    # 세대수를 모르므로 동의서 대행료를 추정하지 않는다.
    consent = {i["code"]: i for i in report.estimate["items"]}["RESIDENT_CONSENT"]
    assert "179세대" not in str(consent)
    # 호수를 입력하면 건너뛰기 선택과 대장 없이 낸 판정이 함께 사라진다.
    await submit(args, UNIT_TEXT, unit_meta(skipped, unit_ho="1203"))
    entered = await main_flow.get_session_address(sid)
    assert entered["unit_ho"] == "1203"
    assert not unit_address.register_skipped(entered)
    home_check.create_home_check.assert_awaited_once()
    later = await sessions.get_session(sid, owner)
    assert not later.has_report and later.review_form["status"] == "pending"


async def test_skip_is_refused_while_a_register_is_being_checked(monkeypatch):
    db, args, sid, owner, address, row = await staged(monkeypatch)
    await submit(args, LINE_TEXT, unit_meta(address, unit_line="03"))
    await select_plan(args)
    saved = await main_flow.get_session_address(sid)
    await submit(args, UNIT_TEXT, unit_meta(saved, unit_ho="1203"))
    await asyncio.sleep(0)
    current = await main_flow.get_session_address(sid)
    assert (await sessions.get_session(sid, owner)).review_form["status"] == "pending"
    _, answers = await submit(args, SKIP_REGISTER, skip_meta(current))
    assert "건너뛸 수 없어요" in answers[0]["content"]
    assert not unit_address.register_skipped(await main_flow.get_session_address(sid))
    # 확인한 대장이 있으면 대장이 우선한다.
    finish(row)
    form = (await sessions.get_session(sid, owner)).review_form
    assert form["status"] == "questions" and form["register_unchecked"] is False
    assert form["floor"] == 12


async def test_skip_that_meets_an_expert_hold_does_not_ask_for_answers(monkeypatch):
    db, args, sid, owner, address, row = await staged(monkeypatch)
    await submit(args, LINE_TEXT, unit_meta(address, unit_line="03"))
    await select_plan(args)
    # 대장과 무관한 보류는 대장 단계에 가려져 있다가 건너뛴 뒤에 드러난다.
    await main_flow.merge_judgment_schema(
        **args,
        patch={
            "vlm_supplement": {
                "confidence": 0.85,
                "judgment_hints": {"floor_count": 18, "fire_zone": True},
            }
        },
    )
    saved = await main_flow.get_session_address(sid)
    assert (await sessions.get_session(sid, owner)).review_form["status"] == "unit"
    _, answers = await submit(args, SKIP_REGISTER, skip_meta(saved))
    reply = answers[0]["content"]
    assert "방화구획에 해당하는지 전문가 확인이 필요해요" in reply
    assert "답해 주세요" not in reply
    assert unit_address.register_skipped(await main_flow.get_session_address(sid))
    form = (await sessions.get_session(sid, owner)).review_form
    assert form == {
        "status": "hold",
        "message": "방화구획에 해당하는지 전문가 확인이 필요해요.",
        "register_unchecked": True,
    }


async def test_skip_without_any_address_keeps_the_uploaded_plan(monkeypatch):
    db, args = await setup_session(monkeypatch)
    sid = args["session_id"]
    owner = SimpleNamespace(user_id=args["owner_user_id"], is_anonymous=True)
    aid = await select_plan(args, suffix=".jpg", folder="")
    assert (await sessions.get_session(sid, owner)).review_form["status"] == "unit"
    # 주소가 없는데 리비전을 보내면(다른 화면의 버튼) 받지 않는다.
    _, answers = await submit(args, SKIP_REGISTER, skip_meta(address_revision="a" * 64))
    assert "주소가 바뀌었어요" in answers[0]["content"]
    assert not await main_flow.get_session_address(sid)
    await submit(args, SKIP_REGISTER, skip_meta())
    assert unit_address.register_skipped(await main_flow.get_session_address(sid))
    view = await sessions.get_session(sid, owner)
    assert view.selected_floorplan_asset_id == aid
    assert view.review_form["status"] == "questions"
    assert view.review_form["register_unchecked"] is True
