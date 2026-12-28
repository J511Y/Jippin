"""시스템 프롬프트 불변식 — 운영 세션(32a62ac9)에서 드러난 네 가지 흐름 결함의 회귀 방지.

프롬프트는 자유 텍스트라 단위 테스트가 어렵지만, 코드(툴·세션 상태 블록)와 정합해야 하는
**규약 문구**는 존재 여부로 잠근다: (1) 선택 되풀이 금지·종합 판단, (2) 창호 경계는 VLM
판정 우선·미확정 창만 질문, (3) 대피공간·스프링클러 선질문 폐지, (4) 도면 재선택은 반드시
show_floorplan_overlay 도구, (5) 평면도 카드의 검색·업로드 안내.
"""

from __future__ import annotations

import uuid

import pytest

from src.agent.prompts import SYSTEM_PROMPT, system_prompt
from src.agent.tools import TOOL_KINDS


def test_prompt_references_only_registered_tools() -> None:
    # 프롬프트가 언급하는 도구 이름은 전부 실제 등록된 도구여야 한다(오타/폐지 도구 방지).
    for name in (
        "show_floorplan_overlay",
        "emit_floorplan_request",
        "segment_floorplan",
        "evaluate_rules",
        "emit_judgment_summary",
        "set_completion_decision",
    ):
        assert name in SYSTEM_PROMPT
        assert name in TOOL_KINDS


def test_work_lookup_is_card_only() -> None:
    assert "lookup_floorplan_candidates" not in TOOL_KINDS
    assert "lookup_floorplan_candidates" not in SYSTEM_PROMPT
    assert "유무·개수·일치 여부를 단정하지 않습니다" in SYSTEM_PROMPT
    assert "floorplan_card=true" in SYSTEM_PROMPT
    assert "좌우 방향" in system_prompt(work_enabled=True)
    assert "좌우 방향" not in system_prompt(work_enabled=False)
    assert "검색을 약속하거나" in system_prompt(work_enabled=False)


def test_selection_requires_visible_choices_and_matching_intent() -> None:
    assert "overlay_emitted=true일 때만" in SYSTEM_PROMPT
    assert "창호를 대신 고르도록 하지" in SYSTEM_PROMPT
    assert "내력벽 후보만 검출된 경우 재첨부로 유도하지" in SYSTEM_PROMPT


def test_no_plan_and_privacy_followup_guidance_is_scoped() -> None:
    enabled = system_prompt(work_enabled=True)
    disabled = system_prompt(work_enabled=False)
    assert "다시 업로드로 돌려보내지" in enabled
    assert "동, 호수 또는 라인이 모두" in enabled
    assert "실물 준공도면만" in enabled and "참고도" not in enabled
    assert "경우에만 업로드" in enabled
    assert "이 질문만으로 도구를 다시 호출하지" in enabled
    # 운영 검토(2026-12): "도면은 없어요"에 주소 조회를 건너뛰고 상담 신청서를 띄웠다.
    assert "상담으로 보내지 말고 주소로\n  준공도면부터 찾습니다" in enabled
    assert "아직 찾아보지 않았는데" in enabled
    # 올리기 화면의 '평면도가 없어요' 버튼이 보내는 말은 그대로 상담으로 잇는다.
    assert "도면 없이 상담하는 방법을 묻거나" in enabled
    assert "평면도 찾기와 첫 구조 비교" not in disabled
    assert "확인 전 철거를 권하지" in disabled


@pytest.mark.parametrize("work_enabled", [False, True])
def test_answer_leads_with_one_next_step_and_retains_safety(work_enabled: bool) -> None:
    prompt = system_prompt(work_enabled=work_enabled)
    assert "기본 답변은 짧은 한두 문장" in prompt
    assert "지금 할 일 하나" in prompt
    assert "필수 확인사항은 분량 때문에 누락하지" in prompt
    assert "카드가 없으면 본문으로 전합니다" in prompt
    assert "같은 내용을 반복하지 마세요" in prompt


def test_build_tools_does_not_register_internal_floorplan_lookup() -> None:
    # 실제 langchain 래핑 결과에서도 빠져 있어야 한다(TOOL_KINDS 와 등록 목록의 정합).
    pytest.importorskip("langchain_core")
    from src.agent.tools import RunContext, build_tools
    from src.config import Settings

    def registered(settings: Settings) -> set[str]:
        return {
            t.name
            for t in build_tools(
                session_id=uuid.uuid4(),
                owner_user_id=uuid.uuid4(),
                owner_is_anonymous=True,
                run_context=RunContext(),
                run_id=uuid.uuid4(),
                settings=settings,
            )
        }

    names = registered(Settings(_env_file=None))
    assert "lookup_floorplan_candidates" not in names
    # 워크 지역 준비사항 조회는 주소·토큰을 설정했을 때만 등록된다.
    assert names == set(TOOL_KINDS) - {"get_district_guide"}
    configured = Settings(
        _env_file=None,
        work_guide_url="https://work.example.test",
        work_guide_token="t" * 40,
    )
    assert registered(configured) == set(TOOL_KINDS)


def test_prompt_guides_unit_floorplan_upload() -> None:
    # 업로드 카드가 단위세대 평면도 예시 2장 + 촬영 안내를 띄우고, 에이전트는 본문에서
    # "예시처럼 단위세대 평면도를 전체가 보이게·선명하게" 를 한두 문장으로 덧붙인다.
    assert "단위세대 평면도" in SYSTEM_PROMPT
    assert "예시" in SYSTEM_PROMPT
    assert "선명하게" in SYSTEM_PROMPT
    # 재요청(벽 후보 0·평면도 아님)도 같은 안내로 흐른다.
    assert "부동산 앱" in SYSTEM_PROMPT


def test_prompt_forbids_parroting_selection() -> None:
    assert "앵무새 금지" in SYSTEM_PROMPT
    assert "어디에 있는 벽인지" in SYSTEM_PROMPT


def test_location_question_uses_only_the_selected_region() -> None:
    prompt = system_prompt(work_enabled=True)
    assert "선택 핀 위치만 있으면 도면 전체를 기준으로" in prompt
    assert "방 이름, 연결될 공간, 창호 경계나 벽 구조를 추측하지" in prompt
    assert "도면 카드를 다시 열거나 다시 고르라고 하지" in prompt
    assert "과거 허가 이력으로 지금 고른 벽의 구조나 철거 가능성을 판단하지" in prompt
    assert "철거 시 어떤 공간이 합쳐지는지" not in prompt
    assert "같은 부위 철거 전례" not in prompt


def test_prompt_requires_explicit_review_before_report() -> None:
    assert "선택만으로 확장 공사를 가정하지" in SYSTEM_PROMPT
    assert "리포트 만들기" in SYSTEM_PROMPT
    assert "라인은 호수가 아닙니다" in SYSTEM_PROMPT
    assert "REVIEW_INCOMPLETE" in SYSTEM_PROMPT
    # 대장 없이 검토하는 것은 고객이 검토 화면의 버튼으로만 정한다. 모델이 대신 정하거나
    # 먼저 권하지 않는다(호수를 알려 주기 어렵다는 고객에게만 한 번 안내).
    assert "건너뛰는 것은 고객이 그 버튼으로만 정합니다" in SYSTEM_PROMPT
    assert (
        "호수를 알려 주기 어렵다는 고객에게 호수를 거듭 요구하지 마세요"
        in SYSTEM_PROMPT
    )


def test_prompt_distinguishes_confirmed_line_and_card_issued_register():
    prompt = system_prompt(work_enabled=True)
    assert "동과 라인을 받았다면 동은 이미 확인" in prompt
    assert "자동 반영되므로 대장 도구를 호출하지" in prompt
    assert "ID를 추측하거나 고객에게 묻지" in prompt
    assert "단지 전체 세대수나 고객이 말한 숫자로 계산하지" in prompt


def test_prompt_requires_overlay_tool_for_reselection() -> None:
    assert "도면에서 다시/추가로 고르게 하기" in SYSTEM_PROMPT
    assert "show_floorplan_overlay(reason=...)" in SYSTEM_PROMPT


@pytest.mark.parametrize("work_enabled", [False, True])
def test_answers_explain_before_handoff_and_offer_followups(work_enabled: bool) -> None:
    # dev 사용자 QA(2026-12)에서 드러난 답변 결함의 회귀 방지.
    prompt = system_prompt(work_enabled=work_enabled)
    assert "해요체로 통일" in prompt
    assert "같은 요청을 다시 하지 않습니다" in prompt
    assert "설명 없이 곧바로 상담 신청서를 띄우지" in prompt
    assert "어디에도 없는 금액은 지어내지 않습니다" in prompt
    assert "관할 행정기관 판단" in prompt
    # 주소·도면이 없다는 이유로 이어 묻기 제안을 생략하지 않는다.
    assert "주소나 도면이 아직 없어도, 리포트가 나온 뒤에도" in prompt
    assert "고객의 다음 행동을 기다릴 때" not in prompt


def test_contact_questions_are_answered_from_registered_contacts() -> None:
    # 운영 검토(2026-12): 대표 전화가 공개돼 있는데 "알려드릴 수 없어요"라고 답했다.
    assert "대표 전화와 이메일을" in SYSTEM_PROMPT
    assert '"알려드릴 수 없어요"라고 답하지 않습니다' in SYSTEM_PROMPT
    assert "통화 가능 시간처럼 등록되지 않은 내용은 지어내지" in SYSTEM_PROMPT
