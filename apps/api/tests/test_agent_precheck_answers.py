"""운영 사전검토 리뷰(2026-12)에서 드러난 답변 결함의 회귀 방지.

1) 고객이 물은 벽이 내력벽 후보인데 "골라 주세요"만 되풀이 — 세션 상태에 내력벽 후보 위치
3) 내부 식별자 유출("ENSURE_ATTACHMENT 카드") — 출력 가드
5) 비용 답변이 오락가락 — 리포트 견적을 세션 상태에, 프롬프트에 순서 고정
6) 벽+창호 혼합 선택에서 벽 보류가 창호 답을 삼킴 — 보류 대상·위치·방법 명시
8) 분석 시간 초과 — 실패를 알리기 전에 자동 재시도 + 진행 안내
9) 층수 99 — 서버 범위 검증과 안내 문구
그 밖에 10(굵게 표시·추천 질문), 11(주소 후보 순서), 4(사진 먼저)도 함께 잠근다.
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from src.agent import followups, internal_terms, markdown_guard, review, script_guard
from src.agent.prompts import SYSTEM_PROMPT, system_prompt
from src.agent.session_context import build_session_state_context
from src.agent.tools import segmentation
from src.agent.tools.domain import (
    RunContext,
    customer_text,
    emit_floorplan_request_impl,
)
from src.agent.tools.segmentation import segment_floorplan_impl
from src.services import leads as leads_service
from src.services import rule_engine


def _vlm(assessments: list[dict], **extra) -> dict:
    return {
        "provider": "OPENAI",
        "model": "m",
        "notes": [],
        "reclassifications": [],
        "confidence": 0.9,
        "region_assessments": assessments,
        **extra,
    }


def _wall(rid: str, location: str, assessment: str = "NON_LOAD_BEARING") -> dict:
    return {
        "region_id": rid,
        "kind": "wall",
        "location": location,
        "assessment": assessment,
    }


def _window(rid: str, location: str, assessment: str = "BALCONY_BOUNDARY") -> dict:
    return {
        "region_id": rid,
        "kind": "window",
        "location": location,
        "assessment": assessment,
    }


# --- 1) 고객이 물은 벽이 내력벽 후보 -------------------------------------------


def _plan_session(walls: list[dict], assessments: list[dict], **js) -> dict:
    return {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": walls,
            "vlm_supplement": _vlm(assessments),
            **js,
        },
    }


def test_load_bearing_candidates_are_listed_as_not_selectable() -> None:
    session = _plan_session(
        [
            {"id": "pred:1", "wall_type": "NON_LOAD_BEARING"},
            {"id": "pred:2", "wall_type": "LOAD_BEARING"},
        ],
        [
            _wall("pred:1", "주방과 다용도실 사이"),
            _wall("pred:2", "거실과 침실2 사이", "LOAD_BEARING"),
        ],
    )
    ctx = build_session_state_context(
        session, None, user_message="거실이랑 작은방 사이 벽 없애고 싶어요"
    )
    assert ctx is not None
    assert "선택 불가 · 내력벽 후보의 도면상 위치" in ctx
    assert "«거실과 침실2 사이»" in ctx
    assert "도면에서 고르라고 하지 말 것" in ctx
    assert "전문가 상담을 안내" in ctx
    # 고를 수 없는 벽의 내부 번호는 선택 가능 목록에 섞이지 않는다.
    assert "pred:2=" not in ctx
    assert "pred:1=«주방과 다용도실 사이»(비내력벽 후보)" in ctx
    # 위치를 모두 읽었으니 "목록에 없는 벽은 도면에 잡히지 않았다"고 말할 수 있다.
    assert "위치를 읽은 벽·창호 전부" in ctx


def test_unread_regions_forbid_claiming_a_wall_is_absent() -> None:
    session = _plan_session(
        [
            {"id": "pred:1", "wall_type": "NON_LOAD_BEARING"},
            {"id": "pred:2", "wall_type": "LOAD_BEARING"},
        ],
        [_wall("pred:1", "주방과 다용도실 사이")],  # pred:2 는 위치를 읽지 못했다
    )
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "위치를 읽은 벽·창호 전부" not in ctx
    assert "벽이 없다고 단정하지 말 것" in ctx


def test_truncation_keeps_the_walls_the_customer_asked_about() -> None:
    walls = [{"id": f"pred:{i}", "wall_type": "LOAD_BEARING"} for i in range(40)]
    assessments = [
        _wall(f"pred:{i}", f"복도 {i}번 구간", "LOAD_BEARING") for i in range(39)
    ]
    # 고객이 물은 벽은 목록 맨 끝에 있다 — 앞에서부터 자르면 사라진다.
    assessments.append(_wall("pred:39", "거실과 침실2 사이", "LOAD_BEARING"))
    session = _plan_session(
        [*walls, {"id": "pred:n", "wall_type": "NON_LOAD_BEARING"}],
        [*assessments, _wall("pred:n", "주방 옆")],
    )
    asked = build_session_state_context(
        session, None, user_message="거실이랑 작은방 사이 벽 철거돼요?"
    )
    plain = build_session_state_context(session, None)
    assert asked is not None and plain is not None
    assert "«거실과 침실2 사이»" in asked
    assert "«거실과 침실2 사이»" not in plain
    # 줄였다는 사실을 알려, 목록에 없다고 벽이 없다고 단정하지 않게 한다.
    assert "생략한 벽·창호가 16곳" in asked


def test_low_confidence_reading_lists_no_load_bearing_locations() -> None:
    session = _plan_session(
        [{"id": "pred:2", "wall_type": "LOAD_BEARING"}],
        [_wall("pred:2", "거실과 침실2 사이", "LOAD_BEARING")],
    )
    session["judgment_schema"]["vlm_supplement"]["confidence"] = 0.1
    ctx = build_session_state_context(session, None)
    assert ctx is not None and "거실과 침실2 사이" not in ctx


def test_prompt_answers_the_asked_wall_before_asking_to_pick() -> None:
    assert "고객이 말한 벽부터 답합니다" in SYSTEM_PROMPT
    assert "선택 불가 · 내력벽 후보" in SYSTEM_PROMPT
    assert "그 자리에 벽이\n       잡히지 않았다고" in SYSTEM_PROMPT
    assert (
        "선택할 수 없는 벽(빨간 실선)을 골라 달라고 요청하지 않습니다" in SYSTEM_PROMPT
    )
    # 2) 질문에 답하려고 선택 카드를 다시 띄우지 않는다.
    assert "질문에 답하려고 카드를 다시 띄우지 않습니다" in SYSTEM_PROMPT
    # 7) 화면 범례와 같은 말을 쓴다.
    assert "청록 겹선은 창호" in SYSTEM_PROMPT
    assert "파란" not in system_prompt(work_enabled=True, district_guide_enabled=True)


# --- 3) 내부 식별자 유출 --------------------------------------------------------


def test_sentence_with_an_invented_identifier_is_removed() -> None:
    text, found = internal_terms.clean(
        "평면도 사진이 있으시군요. ENSURE_ATTACHMENT 카드를 이용해 주세요."
    )
    assert text == "평면도 사진이 있으시군요."
    assert found == ["ENSURE_ATTACHMENT"]


@pytest.mark.parametrize(
    "leak",
    [
        "HOLD_OR_HANDOFF",
        "segment_floorplan",
        "show_floorplan_overlay",
        "FloorplanRequest",
        "selected_walls",
        "has_sprinkler",
        "SEGMENTATION_TIMEOUT",
    ],
)
def test_known_and_shaped_identifiers_are_caught(leak: str) -> None:
    text, found = internal_terms.clean(
        f"확인했어요.\n- {leak} 를 다시 실행할게요.\n끝이에요."
    )
    assert found == [leak]
    assert leak not in text
    assert text == "확인했어요.\n끝이에요."


@pytest.mark.parametrize(
    "text",
    [
        "전용 84.97㎡ 기준이에요. PDF 리포트로 받을 수 있어요.",
        "행위허가 대행은 330,000원(부가세 포함)이에요.",
        "KS F 2845 기준의 방화유리를 써요.",
        "자세한 내용은 /faq?category=cost 에서 볼 수 있어요.",
    ],
)
def test_ordinary_answers_are_untouched(text: str) -> None:
    assert internal_terms.clean(text) == (text, [])


def test_stream_hides_an_identifier_split_across_tokens() -> None:
    stream = internal_terms.StreamFilter()
    shown = "".join(
        stream.feed(token)
        for token in [
            "사진을 올려 주세요. ENSURE_ATT",
            "ACHMENT 카드를",
            "\n다음 줄이에요. ",
        ]
    )
    assert "ENSURE" not in shown and "ACHMENT" not in shown
    assert shown == "사진을 올려 주세요. \n다음 줄이에요. "


async def test_runner_drops_the_leaked_sentence_from_the_final_message() -> None:
    from src.agent.runner import AssistantMessage, _translate_message

    class Msg:
        type = "ai"
        id = "m1"
        tool_calls: list = []
        content = "평면도 사진이 있으시군요. ENSURE_ATTACHMENT 카드를 이용해 주세요."

    out = [sig async for sig in _translate_message(Msg(), {})]
    assert [type(sig) for sig in out] == [AssistantMessage]
    assert out[0].content == "평면도 사진이 있으시군요."

    Msg.content = "ENSURE_ATTACHMENT 카드를 이용해 주세요."
    out = [sig async for sig in _translate_message(Msg(), {})]
    assert out[0].content == script_guard.FALLBACK


def test_card_copy_written_by_the_model_is_guarded() -> None:
    assert customer_text("  벽이 선명한 평면도를 올려 주세요. ") == (
        "벽이 선명한 평면도를 올려 주세요."
    )
    assert customer_text("SEGMENTATION_TIMEOUT 때문에 다시 올려 주세요.") is None
    assert followups.sanitize(
        [
            "행위허가는 어떻게 받나요?",
            "HOLD_OR_HANDOFF 는 뭔가요?",
            "비용은 얼마인가요?",
        ]
    ) == ["행위허가는 어떻게 받나요?", "비용은 얼마인가요?"]


def test_tool_results_no_longer_carry_the_attachment_flag(monkeypatch) -> None:
    # 모델이 흉내 낸 것으로 보이는 키. 안내는 floorplan_guidance 한 곳에만 둔다.
    import inspect

    from src.agent import tools
    from src.agent.tools import domain

    assert "await_attachment" not in inspect.getsource(domain)
    assert "await_attachment" not in inspect.getsource(tools)


# --- 5) 비용 답변 ---------------------------------------------------------------


def _verdict(**values) -> dict:
    from datetime import UTC, datetime

    return rule_engine.evaluate_judgment_values(values).to_contract_dict(
        evaluated_at=datetime.now(UTC)
    )


def test_report_estimate_is_in_the_session_state() -> None:
    rev = _verdict(
        wall_type="NON_LOAD_BEARING",
        wall_demolition_target=True,
        balcony_attached=False,
        permit_history_known=True,
    )
    assert rev["verdict"] in ("ALLOW", "WARN") and rev["permit_required"] is True
    ctx = build_session_state_context(
        {"judgment_schema": {}, "rule_eval_result": rev}, None
    )
    assert ctx is not None
    assert "리포트 준비됨" in ctx
    assert "리포트의 예상 견적(부가세 포함)" in ctx
    assert "행위허가 대행 (기본 패키지) 330,000원" in ctx
    assert "입주민 동의서 대행 별도 견적(합계 제외)" in ctx
    assert "금액을 확인할 수 없다거나" in ctx
    assert "선택 화면을 다시 띄우지 말 것" in ctx


def test_denied_verdict_has_no_estimate_line() -> None:
    rev = _verdict(wall_type="LOAD_BEARING", wall_demolition_target=True)
    assert rev["verdict"] == "DENY"
    ctx = build_session_state_context(
        {"judgment_schema": {}, "rule_eval_result": rev}, None
    )
    assert ctx is not None
    assert "리포트 준비됨. 판정 철거 어려움" in ctx
    assert "리포트의 예상 견적" not in ctx
    assert "330,000" not in ctx


def test_prompt_fixes_the_order_of_cost_answers() -> None:
    assert "비용을 물으면 항상 금액부터 답합니다" in SYSTEM_PROMPT
    assert "반드시 search_knowledge 로 비용 안내를 찾아" in SYSTEM_PROMPT
    assert "'리포트의 예상 견적'이 있으면" in SYSTEM_PROMPT


# --- 6) 벽 + 창호 혼합 선택 ------------------------------------------------------

_SKIPPED = {"building_identity": {"register_skipped": True}}


def _mixed_js(wall_type: str = "UNKNOWN") -> dict:
    return {
        "wall_objects": [{"id": "pred:1", "wall_type": wall_type}],
        "window_objects": [{"id": "pred:7"}],
        "selected_walls": ["pred:1"],
        "selected_windows": ["pred:7"],
        "vlm_supplement": _vlm(
            [
                _wall("pred:1", "욕실1 옆 짧은 벽", "UNCERTAIN"),
                _window("pred:7", "안방과 발코니 사이"),
            ]
        ),
    }


def test_wall_hold_names_the_wall_and_keeps_the_window_reviewable() -> None:
    form = review.form(uuid.uuid4(), "asset-1", _mixed_js(), _SKIPPED)
    assert form is not None and form["status"] == "hold"
    assert form["held_targets"] == [
        {
            "kind": "wall",
            "region_id": "pred:1",
            "reason": "도면만으로 구조를 가리기 어려운 미확정 벽이에요",
            "location": "욕실1 옆 짧은 벽",
        }
    ]
    assert form["reviewable_targets"] == [{"kind": "window", "region_id": "pred:7"}]
    assert form["message"] == (
        "선택한 벽(욕실1 옆 짧은 벽)은 구조를 전문가와 확인해야 해요. 함께 고른 창호는 "
        "이 벽을 선택에서 빼고 다시 제출하면 바로 검토할 수 있어요."
    )


def test_wall_only_hold_keeps_its_message_and_names_the_wall() -> None:
    js = _mixed_js()
    js["selected_windows"] = []
    form = review.form(uuid.uuid4(), "asset-1", js, _SKIPPED)
    assert form is not None
    assert form["message"] == "선택한 벽의 구조를 전문가와 확인해 주세요."
    assert [t["region_id"] for t in form["held_targets"]] == ["pred:1"]
    assert "reviewable_targets" not in form


def test_window_is_not_promised_when_it_cannot_be_reviewed_alone() -> None:
    js = _mixed_js()
    js["vlm_supplement"]["judgment_hints"] = {"fire_zone": True}
    form = review.form(uuid.uuid4(), "asset-1", js, _SKIPPED)
    assert form is not None
    assert form["message"] == "선택한 벽의 구조를 전문가와 확인해 주세요."
    assert "reviewable_targets" not in form


def test_held_walls_explains_each_cause() -> None:
    js = {
        "wall_objects": [
            {"id": "a", "wall_type": "NON_LOAD_BEARING"},
            {"id": "b", "wall_type": "UNKNOWN"},
            {"id": "c", "wall_type": "NON_LOAD_BEARING"},
            {"id": "d", "wall_type": "LOAD_BEARING"},
        ],
        "selected_walls": ["a", "b", "c", "d"],
        "vlm_supplement": _vlm([_wall("c", "거실 옆", "LOAD_BEARING")]),
    }
    assert [rid for rid, _ in review.held_walls(js)] == ["b", "c", "d"]


def test_agent_is_told_which_target_is_on_hold_and_what_to_do() -> None:
    session = {"selected_floorplan_asset_id": "asset-1", "judgment_schema": _mixed_js()}
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "벽과 창호를 함께 선택했고 벽 때문에 전체 검토가 보류된 상태" in ctx
    assert "보류된 벽: «욕실1 옆 짧은 벽» — 도면만으로 구조를 가리기 어려운" in ctx
    assert (
        "함께 고른 창호: «안방과 발코니 사이»(발코니-실내 사이 경계 창(분합창))" in ctx
    )
    assert "창호만 다시 제출하면" in ctx
    assert "다른 방 이름으로 바꾸지 말 것" in ctx


def test_agent_does_not_promise_a_window_result_that_would_also_be_held() -> None:
    js = _mixed_js()
    js["vlm_supplement"]["judgment_hints"] = {"fire_zone": True}
    session = {"selected_floorplan_asset_id": "asset-1", "judgment_schema": js}
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "보류된 벽: «욕실1 옆 짧은 벽»" in ctx
    assert "방화구획에 해당하는지 전문가 확인이 필요해요." in ctx
    assert "결과가 나온다고 안내하지 말 것" in ctx
    assert "창호 검토 결과를" not in ctx


def test_no_hold_note_when_every_selected_wall_is_reviewable() -> None:
    js = _mixed_js("NON_LOAD_BEARING")
    js["vlm_supplement"] = _vlm(
        [_wall("pred:1", "거실과 침실1 사이"), _window("pred:7", "안방과 발코니 사이")]
    )
    ctx = build_session_state_context(
        {"selected_floorplan_asset_id": "asset-1", "judgment_schema": js}, None
    )
    assert ctx is not None and "전체 검토가 보류된 상태" not in ctx


# --- 8) 분석 시간 초과 -----------------------------------------------------------

_IMG = "https://example.supabase.co/storage/v1/object/sign/floorplans/abc.png"


def _settings(**overrides):
    from types import SimpleNamespace

    base = {
        "hf_segmentation_endpoint_url": "https://hf.example/endpoint",
        "hf_segmentation_token": None,
        "hf_segmentation_timeout_seconds": 5,
        "hf_segmentation_cold_start_max_wait_seconds": 0,
        "hf_segmentation_cold_start_poll_seconds": 0,
        "hf_segmentation_expected_vocab_version": 4,
        "hf_segmentation_threshold": None,
        "hf_segmentation_mask_threshold": 0.5,
        "hf_segmentation_max_tiles": 80,
        "hf_segmentation_allowed_image_hosts": ["example.supabase.co"],
        "supabase_url": None,
        "next_public_supabase_url": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


async def test_read_timeout_retries_once_and_reports_progress(monkeypatch) -> None:
    monkeypatch.setattr(segmentation, "_image_url_rejected", lambda *_: False)
    attempts = 0
    progress: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadTimeout("timeout", request=req)
        return httpx.Response(200, json={"predictions": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await segment_floorplan_impl(
            image_url=_IMG,
            settings=_settings(),
            client=client,
            progress=progress.append,
        )
    assert attempts == 2
    # 재시도가 성공하면 실패는 어디에도 남지 않는다 — 고객은 실패 안내를 보지 않는다.
    assert res["ok"] is True and res["error_code"] is None
    assert "auto_retried" not in res
    assert progress == [segmentation.TIMEOUT_RETRY_PROGRESS]
    assert len(segmentation.TIMEOUT_RETRY_PROGRESS) <= 100  # tool_progress 길이 상한


async def test_second_timeout_fails_and_says_it_was_retried(monkeypatch) -> None:
    monkeypatch.setattr(segmentation, "_image_url_rejected", lambda *_: False)
    attempts = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("timeout", request=req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await segment_floorplan_impl(
            image_url=_IMG, settings=_settings(), client=client
        )
    assert attempts == 1 + segmentation.SEGMENTATION_TIMEOUT_RETRIES
    assert res["ok"] is False
    assert res["error_code"] == "SEGMENTATION_TIMEOUT"
    assert res["auto_retried"] is True
    assert "auto_retried=true" in SYSTEM_PROMPT


async def test_retry_progress_reaches_the_stream_as_a_started_step() -> None:
    from src.agent.runner import ToolProgress, translate_stream
    from src.agent.tools import TOOL_KINDS

    async def raw():
        yield (
            "custom",
            {
                "type": "tool_progress",
                "tool_name": "segment_floorplan",
                "summary": segmentation.TIMEOUT_RETRY_PROGRESS,
            },
        )

    out = [sig async for sig in translate_stream(raw(), tool_kinds=TOOL_KINDS)]
    assert out == [
        ToolProgress(
            tool_name="segment_floorplan",
            tool_kind="ai_model",
            summary="분석이 오래 걸려 한 번 더 시도하고 있어요",
        )
    ]


# --- 9) 층수 검증 · 질문 수 -------------------------------------------------------


def _window_js() -> dict:
    return {
        "wall_objects": [],
        "window_objects": [{"id": "pred:7"}],
        "selected_windows": ["pred:7"],
        "vlm_supplement": _vlm([_window("pred:7", "안방과 발코니 사이")]),
    }


@pytest.mark.parametrize(
    "value,ok",
    [
        ("1", True),
        ("25", True),
        ("90", True),
        ("91", False),
        ("99", False),
        ("200", False),
        ("0", False),
        ("-1", False),
        ("3층", False),
    ],
)
def test_floor_must_be_in_a_sane_range(value: str, ok: bool) -> None:
    assert review.valid_floor(value) is ok


def test_out_of_range_floor_is_refused_with_a_helpful_message() -> None:
    form = review.form(uuid.uuid4(), "asset-1", _window_js(), _SKIPPED)
    assert form is not None and form["status"] == "questions"
    floor = next(q for q in form["questions"] if q["key"] == "floor")
    assert (floor["min"], floor["max"]) == (1, review.MAX_UNIT_FLOOR)
    submission = {
        "revision": form["revision"],
        "answers": {"floor": "99", "sprinkler": "yes"},
        "message": "세대 층 99층 · 스프링클러 전체에 닿아요\n이 내용으로 리포트를 만들어 주세요.",
    }
    assert review.checked_answers(form, submission) is None
    message = review.submission_error(form, submission)
    assert message == review.FLOOR_RANGE_MESSAGE
    assert "1부터 90 사이" in message
    # 범위 안의 층은 오류가 아니다. 모르겠다는 답도 오류가 아니다.
    submission["answers"]["floor"] = "12"
    assert review.submission_error(form, submission) is None
    submission["answers"]["floor"] = "_unsure"
    assert review.submission_error(form, submission) is None


def test_known_floor_drops_questions_that_floor_can_never_reach() -> None:
    js = _window_js()
    address = {
        "road_address": "서울 강서구 양천로 400-12",
        "building_dong": "101",
        "unit_ho": "302",
    }
    # 대장으로 1층을 아는 집 — 고층 전용 질문(바깥 창·계단실·대피공간)은 보내지 않는다.
    low = _with_register(js, address, "1층")
    high = _with_register(js, address, "25층")
    low_keys = [
        q["key"]
        for q in review.form(uuid.uuid4(), "asset-1", low, address)["questions"]
    ]
    high_keys = [
        q["key"]
        for q in review.form(uuid.uuid4(), "asset-1", high, address)["questions"]
    ]
    assert low_keys == ["sprinkler"]
    assert high_keys == ["sprinkler", "window", "stairs", "escape"]


def _with_register(js: dict, address: dict, floor: str) -> dict:
    from src.services import report_content

    job = str(uuid.uuid4())
    fingerprint = report_content.address_fingerprint(address)
    return {
        **js,
        "register_request": {
            "home_check_id": job,
            "status": "completed",
            "address_fingerprint": fingerprint,
        },
        "register_supplement": {
            "home_check_id": job,
            "address_fingerprint": fingerprint,
            "permit_scope": "exclusive",
            "unit_floor": floor,
            "exclusive_verified": True,
            "is_violation": False,
            "permit_count": 0,
            "permit_entries": [],
        },
    }


# --- 10) 답변 품질 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "before,after",
    [
        ('**"조건부 가능"**이라고 나와요', '"**조건부 가능**"이라고 나와요'),
        ("**(예: 방화판)**을 써요", "(**예: 방화판**)을 써요"),
        ("결과는 **조건부 가능**이에요", "결과는 **조건부 가능**이에요"),
        ('**"조건부 가능"** 판정이에요', '**"조건부 가능"** 판정이에요'),
        # 끝의 괄호가 안쪽 중간에서 열렸으면 짝이 갈라지지 않게 그 앞에서 굵게를 끝낸다.
        ("**330,000원(부가세 포함)**이에요", "**330,000원**(부가세 포함)이에요"),
        (
            "**비내력벽 후보(건물 무게를 받지 않는 것으로 추정되는 벽)**로 보여요",
            "**비내력벽 후보**(건물 무게를 받지 않는 것으로 추정되는 벽)로 보여요",
        ),
        ("**대행 (기본 패키지)**는 있어요", "**대행** (기본 패키지)는 있어요"),
        ('**판정 "조건부 가능"**이에요', '**판정** "조건부 가능"이에요'),
        ("**판정 “조건부 가능”**이에요", "**판정** “조건부 가능”이에요"),
        ("**내력벽(a(b))**이라", "**내력벽**(a(b))이라"),
        # 짝이 없는 닫는 괄호·마침표는 그 글자만 밖으로.
        ("**가능해요.**그리고", "**가능해요**.그리고"),
        ("**조건부 가능)**이라고", "**조건부 가능**)이라고"),
        # 굵게로 잘 읽히는 것은 건드리지 않는다.
        ("**330,000원(부가세 포함)** 이에요", "**330,000원(부가세 포함)** 이에요"),
        ("**330,000원(부가세 포함)**.", "**330,000원(부가세 포함)**."),
    ],
)
def test_bold_that_would_show_asterisks_is_repaired(before: str, after: str) -> None:
    assert markdown_guard.fix_bold(before) == after


def test_prompt_covers_bold_first_answers_and_followups() -> None:
    assert (
        "굵게 표시 안쪽을 따옴표·괄호·마침표 같은 문장부호로 시작하거나 끝내지"
        in SYSTEM_PROMPT
    )
    assert '"단정할 수 없어요"와 "관할 기관에' in SYSTEM_PROMPT
    assert "빠짐없이 적습니다" in SYSTEM_PROMPT


_LONG_ANSWER = (
    "발코니 확장은 스프링클러나 대피공간 같은 안전시설을 갖추면 가능한 경우가 많아요. "
    "이 집에서 되는지는 벽 구조와 층에 따라 달라서 주소와 평면도로 확인해요."
)


def test_followups_are_filled_when_the_model_writes_none() -> None:
    filled = followups.complete(
        [], asked="안방 베란다 트고 싶은데 되나요?", answer=_LONG_ANSWER
    )
    assert filled == [
        "행위허가는 어떻게 받나요?",
        "비용은 얼마나 드나요?",
        "기간은 얼마나 걸리나요?",
    ]


def test_followups_keep_the_models_own_and_skip_covered_topics() -> None:
    own = ["방화유리는 꼭 필요한가요?"]
    filled = followups.complete(
        own,
        asked="비용이 얼마예요?",
        answer=_LONG_ANSWER + " 행위허가 대행은 330,000원이에요.",
    )
    assert filled[0] == own[0]
    assert "비용은 얼마나 드나요?" not in filled
    assert "행위허가는 어떻게 받나요?" not in filled
    assert 2 <= len(filled) <= 3
    # 모델이 충분히 적었으면 그대로 둔다.
    two = ["방화유리는 꼭 필요한가요?", "공사는 얼마나 걸리나요?"]
    assert followups.complete(two, asked="", answer=_LONG_ANSWER) == two


def test_short_or_fallback_answers_get_no_filled_followups() -> None:
    assert followups.complete([], asked="네", answer="위치를 저장했어요.") == []
    assert followups.complete([], asked="?", answer=script_guard.FALLBACK) == []


# --- 11) 주소 후보 순서 ----------------------------------------------------------


def _juso(road: str, name: str, apartment: bool, dongs: str = "") -> dict:
    return {
        "roadAddr": road,
        "roadAddrPart1": road,
        "roadAddrPart2": "",
        "bdNm": name,
        "bdKdcd": "1" if apartment else "0",
        "detBdNmList": dongs,
    }


class _Client:
    def __init__(self, juso: list[dict]):
        self.juso = juso
        self.params: dict = {}

    async def get(self, url: str, params: dict):
        self.params = params

        class Response:
            status_code = 200

            def raise_for_status(_self) -> None:
                return None

            def json(_self) -> dict:
                return {
                    "results": {
                        "common": {"errorCode": "0", "totalCount": str(len(self.juso))},
                        "juso": self.juso,
                    }
                }

        return Response()


async def test_apartment_name_matches_come_before_road_name_matches(
    monkeypatch,
) -> None:
    from src.config import get_settings

    monkeypatch.setenv("JUSO_CONFM_KEY", "test-confm-key")
    get_settings.cache_clear()
    client = _Client(
        [
            _juso("경기도 고양시 일산동구 은마길 10", "", False),
            _juso("경기도 고양시 일산동구 은마길 12", "은마빌라", False),
            _juso("경기도 고양시 일산동구 은마길 14", "", False),
            _juso("서울특별시 강남구 삼성로 212", "은마아파트", True, "1동, 2동"),
        ]
    )
    try:
        ranked = await leads_service.search_addresses(
            keyword="은마", per_page=2, http_client=client, prefer_buildings=True
        )
        assert [item["bd_nm"] for item in ranked["items"]] == ["은마아파트", "은마빌라"]
        assert ranked["items"][0]["det_bd_nm"] == "1동, 2동"
        assert ranked["items"][0]["is_apartment"] is True
        # 넉넉히 받아 다시 줄 세운다. 둘째 쪽과 기본 호출은 API 순서 그대로다.
        assert client.params["countPerPage"] == "50"
        plain = await leads_service.search_addresses(
            keyword="은마", per_page=2, http_client=client
        )
        assert client.params["countPerPage"] == "2"
        assert plain["items"][0]["road_addr_part1"].endswith("은마길 10")
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_reranked_pages_do_not_drop_or_repeat_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.config import get_settings

    monkeypatch.setenv("JUSO_CONFM_KEY", "test-confm-key")
    get_settings.cache_clear()
    upstream = [_juso(f"은마길 {n}", "", False) for n in range(1, 6)]
    upstream.append(_juso("삼성로 212", "은마아파트", True))
    client = _Client(upstream)
    try:
        seen: list[str] = []
        for page in (1, 2, 3):
            got = await leads_service.search_addresses(
                keyword="은마",
                page=page,
                per_page=2,
                http_client=client,
                prefer_buildings=True,
            )
            # 다시 줄 세우는 범위 안의 쪽은 모두 같은 첫 묶음에서 자른다.
            assert client.params["currentPage"] == "1"
            assert client.params["countPerPage"] == "50"
            seen += [item["road_addr_part1"] for item in got["items"]]
        assert seen[0] == "삼성로 212"
        assert sorted(seen) == sorted(
            ["삼성로 212", *(f"은마길 {n}" for n in range(1, 6))]
        )
        # 범위 뒤의 쪽은 API 의 쪽 그대로 받는다(경계가 쪽 크기의 배수라 겹치지 않는다).
        await leads_service.search_addresses(
            keyword="은마",
            page=26,
            per_page=2,
            http_client=client,
            prefer_buildings=True,
        )
        assert client.params["currentPage"] == "26"
        assert client.params["countPerPage"] == "2"
    finally:
        get_settings.cache_clear()


def test_road_queries_keep_the_api_order() -> None:
    items = [
        {"bd_nm": "가나빌딩", "is_apartment": False, "road_addr_part1": "양천로 400"},
        {"bd_nm": "다라아파트", "is_apartment": True, "road_addr_part1": "양천로 402"},
    ]
    assert leads_service.rank_building_matches(items, "양천로 400") == items


# --- 4) 사진이 있다는 고객 -------------------------------------------------------


async def test_direct_upload_card_skips_the_address_step(monkeypatch) -> None:
    from src.agent.tools import domain

    async def no_asset(session_id):
        return (None, None)

    async def buffered(**kwargs):
        return None

    monkeypatch.setattr(domain.main_flow, "get_session_inputs", no_asset)
    monkeypatch.setattr(domain.main_flow, "append_pending_ui", buffered)
    ctx = RunContext()
    result = await emit_floorplan_request_impl(
        run_context=ctx,
        run_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        work_enabled=True,
        direct_upload=True,
    )
    props = ctx.pending_ui_components[0]["elements"]["fp"]["props"]
    assert props == {"prior_asset_id": None, "direct_upload": True}
    assert result["floorplan_card"] is True and result["unit_required"] is False
    assert "사진을 바로 올릴 수 없다고" in result["floorplan_guidance"]
    assert "customer_has_plan=true" in SYSTEM_PROMPT


# --- 고객의 방 이름 ↔ 도면 표기 --------------------------------------------------


def _production_shape() -> dict:
    # 운영 리뷰 세션과 같은 모양: 거실–침실1 사이는 내력벽 후보, 고를 수 있는 벽은 다른 자리.
    return _plan_session(
        [
            {"id": "pred:53", "wall_type": "LOAD_BEARING"},
            {"id": "pred:63", "wall_type": "LOAD_BEARING"},
            {"id": "pred:16", "wall_type": "NON_LOAD_BEARING"},
            {"id": "pred:20", "wall_type": "NON_LOAD_BEARING"},
            {"id": "pred:31", "wall_type": "UNKNOWN"},
        ],
        [
            _wall("pred:53", "거실과 침실1 사이 하부", "UNCERTAIN"),
            _wall("pred:63", "침실2와 욕실1 사이", "LOAD_BEARING"),
            _wall("pred:16", "침실2와 드레스룸 사이"),
            _wall("pred:20", "주방과 다용도실 사이"),
            _wall("pred:31", "욕실2 옆 벽", "UNCERTAIN"),
        ],
    )


@pytest.mark.parametrize(
    "said", ["작은방", "작은 방", "아이방", "큰방", "안방", "침실", "공부방"]
)
def test_customer_room_names_are_matched_to_plan_bedrooms(said: str) -> None:
    ctx = build_session_state_context(
        _production_shape(),
        None,
        user_message=f"거실이랑 {said} 사이 벽을 철거하고 싶어요. 가능할까요?",
    )
    assert ctx is not None
    assert "고객이 이번에 말한 벽(거실·침실 사이)으로 볼 수 있는 도면의 벽" in ctx
    assert "«거실과 침실1 사이 하부»(내력벽 후보 · 선택 불가)" in ctx
    assert "한 곳뿐이니 이 벽을 두고 답할 것" in ctx
    assert "'그 자리에 벽이 잡히지 않았다'고 답하지 말 것" in ctx


def test_a_numbered_bedroom_is_not_matched_to_another_bedroom() -> None:
    walls = [
        {"id": "a", "wall_type": "LOAD_BEARING"},
        {"id": "b", "wall_type": "NON_LOAD_BEARING"},
    ]
    only_one = _plan_session(
        walls[:1], [_wall("a", "거실과 침실1 사이", "LOAD_BEARING")]
    )
    ctx = build_session_state_context(
        only_one, None, user_message="거실과 침실2 사이 벽 철거돼요?"
    )
    assert ctx is not None
    assert "한 곳뿐이니 이 벽을 두고 답할 것" not in ctx

    both = _plan_session(
        walls,
        [
            _wall("a", "거실과 침실1 사이", "LOAD_BEARING"),
            _wall("b", "거실과 침실 2 사이"),
        ],
    )
    ctx = build_session_state_context(
        both, None, user_message="거실이랑 침실 2 사이 벽 철거돼요?"
    )
    assert ctx is not None
    assert "한 곳뿐이니 이 벽을 두고 답할 것" in ctx
    asked = ctx.split("고객이 이번에 말한 벽")[1].split("\n")[0]
    assert "«거실과 침실 2 사이»(비내력벽 후보 · 선택 가능)" in asked
    assert "«거실과 침실1 사이»" not in asked


def test_several_possible_bedroom_walls_are_listed_with_status() -> None:
    session = _plan_session(
        [
            {"id": "a", "wall_type": "LOAD_BEARING"},
            {"id": "b", "wall_type": "NON_LOAD_BEARING"},
            {"id": "c", "wall_type": "UNKNOWN"},
        ],
        [
            _wall("a", "거실과 침실1 사이", "LOAD_BEARING"),
            _wall("b", "거실과 침실2 사이"),
            _wall("c", "거실과 침실3 사이", "UNCERTAIN"),
        ],
    )
    ctx = build_session_state_context(
        session, None, user_message="거실이랑 작은방 사이 벽 없애도 돼요?"
    )
    assert ctx is not None
    assert "«거실과 침실2 사이»(비내력벽 후보 · 선택 가능)" in ctx
    assert "«거실과 침실3 사이»(미확정 벽 · 선택 가능)" in ctx
    assert "«거실과 침실1 사이»(내력벽 후보 · 선택 불가)" in ctx
    assert "여러 곳이니 각 벽의 상태를 짧게 나열하고" in ctx


def test_no_match_note_without_a_plausible_wall_or_with_one_room_only() -> None:
    shape = _production_shape()
    for message in ("부엌이랑 거실 사이 벽 없애고 싶어요", "작은방 벽 철거돼요?", None):
        ctx = build_session_state_context(shape, None, user_message=message)
        assert ctx is not None and "고객이 이번에 말한 벽" not in ctx


def test_prompt_maps_room_names_and_splits_cost_from_construction() -> None:
    assert "작은방·아이방·공부방·끝방은 도면의 침실1~3 중 하나" in SYSTEM_PROMPT
    assert "침실 후보가 하나라도 있는 동안에는" in SYSTEM_PROMPT
    assert (
        "벽 철거가 되는지와 비용을 한 번에 물어도 금액을 빼놓지 않습니다"
        in SYSTEM_PROMPT
    )
    assert "현장을 본 시공업체 견적이 필요하다고 분명히 말합니다" in SYSTEM_PROMPT
    assert "구조 검토가\n     먼저 필요하다는 점을 덧붙입니다" in SYSTEM_PROMPT


async def test_cold_start_timeout_reports_waking_and_stops_the_agent_retrying(
    monkeypatch,
) -> None:
    """잠든 분석 서버가 한도 안에 깨어나지 않으면, 깨우는 중이라고 한 번 알리고 실패를
    '서버가 이미 기다렸다'로 돌려준다 — 모델이 같은 턴에 또 불러 두 배로 기다리게 하거나
    상담으로 넘기지 않게."""
    monkeypatch.setattr(segmentation, "_image_url_rejected", lambda *_: False)
    progress: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await segment_floorplan_impl(
            image_url=_IMG,
            settings=_settings(),
            client=client,
            progress=progress.append,
        )
    assert res["ok"] is False
    assert res["error_code"] == "SEGMENTATION_COLD_START_TIMEOUT"
    assert res["auto_retried"] is True
    assert progress == [segmentation.COLD_START_PROGRESS]
    assert len(segmentation.COLD_START_PROGRESS) <= 100  # tool_progress 길이 상한
    assert "상담으로 넘기지도 말고" in SYSTEM_PROMPT


def test_warmup_is_open_to_a_first_time_visitor_without_a_token(monkeypatch) -> None:
    """처음 온 방문자는 세션을 만들기 전이라 토큰이 없다. 그때도 웨이크업이 걸려야 한다."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.routers import agent as agent_router

    calls: list[object] = []
    monkeypatch.setattr(
        agent_router, "maybe_warm_segmentation", lambda s: calls.append(s) or True
    )
    app = FastAPI()
    app.include_router(agent_router.router)
    res = TestClient(app).post("/sessions/agent/warmup", json={})
    assert res.status_code == 200
    assert res.json() == {"warmed": True}
    assert len(calls) == 1
