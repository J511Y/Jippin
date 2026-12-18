import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.agent import review
from src.errors import ZippinException
from src.services import session_activity as activity


def form(key, answer, label, *, mandatory=False):
    question = {"key": key, "when": {}, "options": []}
    data = {
        "status": "questions",
        "revision": "current",
        "floor": None,
        "questions": [question],
    }
    submission = {
        "answers": {key: answer},
        "revision": "current",
        "message": review._LABELS[key]
        + " "
        + label
        + (
            "\n미확인 답변을 남겨 주세요."
            if mandatory
            else "\n이 내용으로 리포트를 만들어 주세요."
        ),
    }
    return data, submission


@pytest.mark.parametrize(
    "value,label",
    [
        ("_skip", "건너뜀"),
        ("_unsure", "잘 모르겠어요"),
        ("note:일부만 닿아요", "일부만 닿아요"),
    ],
)
def test_unconfirmed_answer_never_becomes_a_fact(value, label):
    data, submission = form("sprinkler", value, label)
    values = review.checked_answers(data, submission)
    assert values is not None and "has_sprinkler" not in values
    assert review.checked_answers(data, {**submission, "revision": "stale"}) is None
    assert review.checked_answers(data, {**submission, "message": "다른 답"}) is None


@pytest.mark.parametrize("key", ["boundary", "history"])
@pytest.mark.parametrize(
    "value,label",
    [
        ("_unsure", "잘 모르겠어요"),
        ("note:도면으로 확인해 주세요", "도면으로 확인해 주세요"),
    ],
)
def test_critical_unknown_is_handed_over_and_cannot_authorize_verdict(
    key, value, label
):
    data, submission = form(key, value, label, mandatory=True)
    assert review.checked_answers(data, submission) is None
    followup = review.required_followup(data, submission)
    assert review._LABELS[key] in followup
    assert "선택지" not in followup and "판정하려면" not in followup
    # The same unknown answer is accepted with the hand-over message the panel sends,
    # and is rejected as a report request.
    handed = {
        **submission,
        "message": submission["message"].rsplit("\n", 1)[0]
        + "\n이 항목을 전문가와 확인하고 싶어요.",
    }
    assert review.required_followup(data, handed)
    assert review.checked_answers(data, handed) is None
    report = {
        **submission,
        "message": submission["message"].rsplit("\n", 1)[0]
        + "\n이 내용으로 리포트를 만들어 주세요.",
    }
    assert review.required_followup(data, report) is None
    assert review.checked_answers(data, report) is None


@pytest.mark.parametrize(
    "value,label",
    [
        ("_skip", "건너뜀"),
        ("_unsure", "잘 모르겠어요"),
        ("note:아직 못 정했어요", "아직 못 정했어요"),
    ],
)
def test_unknown_scope_is_reviewed_conservatively_never_as_interior_work(value, label):
    from src.services import rule_engine

    data, submission = form("scope", value, label)
    values = review.checked_answers(data, submission)
    assert values is not None and "balcony_attached" not in values
    assert review.required_followup(data, submission) is None
    verdict = rule_engine.evaluate_judgment_values(
        {**values, "wall_type": "NON_LOAD_BEARING", "wall_demolition_target": True}
    )
    assert verdict.verdict.value == "WARN"
    assert verdict.to_contract_dict(evaluated_at=datetime.now(UTC))["additional_checks"]


@pytest.mark.parametrize(
    "value,label,attached",
    [("expand", "발코니 확장", True), ("interior", "실내 벽만 철거", False)],
)
def test_answered_scope_still_decides_the_rule_path(value, label, attached):
    data, submission = form("scope", value, label)
    data["questions"][0]["options"] = [{"value": value, "label": label}]
    assert review.checked_answers(data, submission)["balcony_attached"] is attached


def test_window_boundary_still_decides_expansion_without_a_scope_question():
    for value, label, attached in (
        ("inner", "실내와 발코니 사이", True),
        ("outer", "외부와 직접 닿는 창 포함", False),
    ):
        data, submission = form("boundary", value, label)
        data["questions"][0]["options"] = [{"value": value, "label": label}]
        assert review.checked_answers(data, submission)["balcony_attached"] is attached


def test_only_model_evidence_bound_to_the_selected_wall():
    js = {
        "wall_objects": [
            {"id": "w", "source_engine": "MASK2FORMER", "confidence": 0.76},
            {"id": "v", "source_engine": "VLM", "confidence": 0.95},
            {"id": "z", "source_engine": "MASK2FORMER", "confidence": 0},
        ],
        "selected_walls": ["w", "z", "v"],
        "vlm_supplement": {
            "confidence": 0.99,
            "region_assessments": [
                {"region_id": "w", "location": "거실 옆"},
                {"region_id": "u", "location": "침실"},
            ],
        },
    }
    assert review.selected_evidence(js) == {
        "w": {"model_score": 0.76, "model_location": "거실 옆"}
    }
    js["vlm_supplement"]["confidence"] = 0.1
    assert review.selected_evidence(js) == {"w": {"model_score": 0.76}}


@pytest.mark.asyncio
async def test_step_retry_uses_original_query_and_keeps_addresses_out_of_history(
    monkeypatch,
):
    sid, step, uid, child = (uuid.uuid4() for _ in range(4))
    user = SimpleNamespace(user_id=uid, is_anonymous=True)
    monkeypatch.setattr(
        activity,
        "get_settings",
        lambda: SimpleNamespace(work_floorplan_signing_key="test-secret"),
    )
    metadata = activity.retry_context("search_address", {"keyword": "원래 검색어"}, sid)
    row = {
        "id": step,
        "parent_tool_call_id": None,
        "tool_name": "search_address",
        "status": "failed",
        "metadata": metadata,
        "started_at": datetime.now(UTC),
        "duration_ms": 2,
        "used": False,
    }
    owner = AsyncMock()
    monkeypatch.setattr(activity.main_flow, "get_owned_session", owner)
    monkeypatch.setattr(activity, "_rows", AsyncMock(return_value=[row]))
    run = AsyncMock(return_value={"id": child})
    monkeypatch.setattr(activity.main_flow, "start_chat_tool_call", run)
    get = AsyncMock(return_value={"items": [{"road_addr_part1": "확인한 주소"}]})
    monkeypatch.setattr(activity.leads, "search_addresses", get)
    finish = AsyncMock(
        return_value={
            **row,
            "id": child,
            "parent_tool_call_id": step,
            "status": "succeeded",
        }
    )
    monkeypatch.setattr(activity.main_flow, "complete_chat_tool_call", finish)
    with pytest.raises(ZippinException, match="검색어"):
        await activity.retry(
            sid, user, step, activity.RetryRequest(keyword="다른 검색어")
        )
    run.assert_not_awaited()
    result = await activity.retry(
        sid, user, step, activity.RetryRequest(keyword="원래 검색어")
    )
    assert result.addresses == ["확인한 주소"] and result.parent_id == step
    assert "확인한 주소" not in str(finish.await_args.kwargs)
    assert "원래 검색어" not in str(run.await_args.kwargs)
    owner.assert_awaited_with(sid, owner_user_id=uid, owner_is_anonymous=True)
    row["used"] = True
    with pytest.raises(ZippinException) as duplicate:
        await activity.retry(
            sid, user, step, activity.RetryRequest(keyword="원래 검색어")
        )
    assert duplicate.value.code == "ACTIVITY_NOT_RETRYABLE"
    get.assert_awaited_once()


def test_identical_detections_are_one_position_but_conflicts_still_block():
    from src.services.floorplan_regions import distinct_regions

    wall = {"id": "w", "wall_type": "UNKNOWN", "coords": [{"x": 1, "y": 1}]}
    repeated = [wall.copy() for _ in range(3)]
    assert distinct_regions(repeated, "id") == [wall]
    assert review._valid_ids(
        {"selected_walls": ["w"], "wall_objects": repeated}, "wall"
    )
    conflict = [wall, {**wall, "coords": [{"x": 2, "y": 1}]}]
    assert distinct_regions(conflict, "id") == conflict
    assert not review._valid_ids(
        {"selected_walls": ["w"], "wall_objects": conflict}, "wall"
    )


@pytest.mark.parametrize("boundary", ["EXTERIOR", "BALCONY_BOUNDARY", "UNCERTAIN"])
def test_form_uses_selected_window_evidence_and_only_asks_for_missing_facts(
    monkeypatch, boundary
):
    detail = {"exclusive_verified": True, "unit_floor": "2층"}
    monkeypatch.setattr(review.report_content, "current_register", lambda *args: detail)
    js = {
        "selected_windows": ["w"],
        "window_objects": [{"id": "w"}],
        "vlm_supplement": {
            "confidence": 0.8,
            "region_assessments": [
                {"region_id": "w", "assessment": boundary, "location": "창"}
            ],
        },
    }
    data = review.form(
        "session",
        "asset",
        js,
        {"road_address": "서울 가상로 12", "building_dong": "101", "unit_ho": "203"},
    )
    keys = [q["key"] for q in data["questions"]]
    assert ("boundary" in keys) == (boundary == "UNCERTAIN")
    if boundary == "UNCERTAIN":
        assert data["uncertain_window_ids"] == ["w"]
        return
    inner = boundary == "BALCONY_BOUNDARY"
    text = (
        "스프링클러 건너뜀\n" if inner else ""
    ) + "이 내용으로 리포트를 만들어 주세요."
    submission = {
        "revision": data["revision"],
        "answers": {"sprinkler": "_skip"} if inner else {},
        "message": text,
    }
    facts = review.checked_answers(data, submission)
    assert facts["window_demolition_boundary"] == boundary
    assert facts["balcony_attached"] == inner
    assert (
        review.checked_answers(data, {**submission, "answers": {"boundary": "inner"}})
        is None
    )


def test_focus_only_unassessed_selected_geometry():
    from src.agent.selected_regions import missing_regions

    item = {"coords": [{"x": 1, "y": 2}, {"x": 3, "y": 4}, {"x": 3, "y": 2}]}
    js = {
        "selected_windows": ["a", "b"],
        "window_objects": [{**item, "id": rid} for rid in ("a", "b", "c")],
        "vlm_supplement": {
            "confidence": 0.78,
            "region_assessments": [{"region_id": "a", "assessment": "UNCERTAIN"}],
        },
    }
    assert [r["region_id"] for r in missing_regions(js)] == ["b"]
    js["vlm_supplement"]["confidence"] = 0.2
    assert not missing_regions(js)
