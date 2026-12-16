"""우리집 체크 플로우 도구 모음 — CMP-DIRECT.

도구 구현(impl)은 langchain 없이 단위 테스트 가능한 순수 async 함수다. langchain
``@tool`` 래핑은 ``build_tools()`` 에서 lazy 하게 수행한다(graph 조립 시점). 런별
세션 컨텍스트(session_id/owner_user_id)는 closure 로 도구에 바인딩한다.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ...services import main_flow, unit_address
from .domain import (
    RunContext,
    check_building_register_impl,
    confirm_address_impl,
    emit_address_candidates_impl,
    emit_floorplan_request_impl,
    emit_judgment_summary_impl,
    emit_ui_component_impl,
    evaluate_rules_impl,
    get_building_register_impl,
    search_address_impl,
    set_completion_decision_impl,
    show_floorplan_overlay_impl,
)
from .segmentation import segment_session_floorplan

if TYPE_CHECKING:
    from ...config import Settings

# 도구 이름 → chat_tool_calls.tool_kind 매핑. 런너의 투영 writer 가 ledger row 의
# tool_kind 를 채울 때 참조한다(astream tool 이벤트엔 kind 가 없으므로).
# 후보 조회는 FloorplanRequest에서 세션 권한으로 수행한다. 모델에 별도 검색 도구,
# 타 의뢰 정보, 선택 토큰을 노출하지 않는다.
TOOL_KINDS: dict[str, str] = {
    "search_address": "external_api",
    "confirm_address": "external_api",
    "segment_floorplan": "ai_model",
    "check_building_register": "external_api",
    "get_building_register": "external_api",
    "evaluate_rules": "rule_engine",
    "emit_ui_component": "render",
    "emit_floorplan_request": "render",
    "show_floorplan_overlay": "render",
    "emit_address_candidates": "render",
    "emit_judgment_summary": "render",
    "set_completion_decision": "rule_engine",
}

__all__ = ["TOOL_KINDS", "RunContext", "build_tools"]


def build_tools(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool,
    run_context: RunContext,
    run_id: uuid.UUID,
    settings: "Settings",
) -> list[Any]:
    """impl 함수를 langchain ``@tool`` 로 래핑(런별 세션 컨텍스트 closure 바인딩).

    langchain 은 여기서만 lazy import 한다 — agent_enabled 가 꺼진 환경에서 본
    패키지 import 가 깨지지 않도록.
    """

    from langchain_core.tools import tool

    work_enabled = getattr(settings, "work_floorplan_enabled", False)

    @tool
    async def search_address(keyword: str) -> dict[str, Any]:
        """도로명주소 API로 주소 후보를 검색한다. 사용자가 정확한 주소를 모를 때 사용."""
        result = await search_address_impl(keyword=keyword)
        # 검색 결과가 없어도 고객은 주소를 고치거나 곧바로 파일을 올릴 수 있다.
        if (
            work_enabled
            and not result.get("items")
            and not run_context.handoff_requested
            and not run_context.floorplan_requests
        ):
            run_context.address_unresolved = True
            card = await emit_floorplan_request_impl(
                run_context=run_context,
                run_id=run_id,
                session_id=session_id,
                work_enabled=True,
                only_if_unattached=True,
            )
            if card.get("floorplan_card"):
                result.update(
                    floorplan_card=True,
                    await_attachment=True,
                    floorplan_guidance=card["floorplan_guidance"],
                )
        return result

    @tool
    async def confirm_address(
        road_address: str | None = None,
        jibun_address: str | None = None,
        apartment_name: str | None = None,
        building_dong: str | None = None,
        unit_ho: str | None = None,
        floor_no: int | None = None,
        exclusive_area_m2: float | None = None,
    ) -> dict[str, Any]:
        """지금 고객이 직접 입력한 주소만 저장한다. 동·호수와 도로명을 임의로 채우지 않는다."""
        text = run_context.user_message
        # A search hit is not a resident choice. The picker has its own
        # signed flow. Model parameters alone never authorize issuance.
        if not unit_address.supplied_unit(text, building_dong, "동"):
            building_dong = None
        if not unit_address.supplied_unit(text, unit_ho, "호"):
            unit_ho = None
        for location in (road_address, jibun_address):
            if location and location not in text:
                saved = await main_flow.get_session_address(session_id) or {}
                if location not in (
                    saved.get("road_address"),
                    saved.get("jibun_address"),
                ):
                    run_context.address_unresolved = True
                    if work_enabled:
                        return await emit_floorplan_request_impl(
                            run_context=run_context,
                            run_id=run_id,
                            session_id=session_id,
                            work_enabled=True,
                            only_if_unattached=True,
                        )
                    return {"ok": False, "error_code": "ADDRESS_NOT_CONFIRMED"}
        if not any(
            [
                road_address,
                jibun_address,
                apartment_name,
                building_dong,
                unit_ho,
                floor_no,
                exclusive_area_m2,
            ]
        ):
            if work_enabled:
                return await emit_floorplan_request_impl(
                    run_context=run_context,
                    run_id=run_id,
                    session_id=session_id,
                    work_enabled=True,
                    only_if_unattached=True,
                )
            return {"ok": False, "error_code": "ADDRESS_NOT_CONFIRMED"}
        result = await confirm_address_impl(
            session_id=session_id,
            owner_user_id=owner_user_id,
            owner_is_anonymous=owner_is_anonymous,
            road_address=road_address,
            jibun_address=jibun_address,
            apartment_name=apartment_name,
            building_dong=building_dong,
            unit_ho=unit_ho,
            floor_no=floor_no,
            exclusive_area_m2=exclusive_area_m2,
        )
        address = result.get("address") or {}
        if result["ok"] and unit_ho and unit_address.can_issue(address):
            register = await check_building_register_impl(
                owner_user_id=owner_user_id,
                session_id=session_id,
                owner_is_anonymous=owner_is_anonymous,
                road_addr=address["road_address"],
                dong=address["building_dong"],
                ho=address["unit_ho"],
            )
            result["register_status"] = register.get("status") or "failed"
        if work_enabled and result["ok"]:
            run_context.address_unresolved = False
            # 카드 요청을 모델의 추가 도구 호출에 의존하지 않는다.
            card = await emit_floorplan_request_impl(
                run_context=run_context,
                run_id=run_id,
                session_id=session_id,
                work_enabled=True,
                only_if_unattached=True,
            )
            if card.get("floorplan_card"):
                result.update(
                    floorplan_card=True,
                    await_attachment=True,
                    unit_required=card["unit_required"],
                    floorplan_guidance=card["floorplan_guidance"],
                )
        return result

    @tool
    async def segment_floorplan() -> dict[str, Any]:
        """세션에 업로드된 평면도를 세그멘테이션한다(벽/공간 분류). 도면 출처는 세션에
        선택된 asset 으로 고정된다(인자 없음). 도면 미업로드/엔드포인트 실패 시 ok=false."""
        # LangGraph custom stream으로 긴 분석의 실제 내부 경계를 알린다. build_tools 산출물을
        # 그래프 밖에서 직접 호출하는 진단 경로도 깨지지 않도록 writer 부재는 조용히 폴백.
        progress_callback: Callable[[str], None] | None = None
        with contextlib.suppress(RuntimeError):
            from langgraph.config import get_stream_writer

            writer = get_stream_writer()

            def emit_progress(summary: str) -> None:
                writer(
                    {
                        "type": "tool_progress",
                        "tool_name": "segment_floorplan",
                        "summary": summary,
                    }
                )

            progress_callback = emit_progress

        return await segment_session_floorplan(
            session_id=session_id,
            owner_user_id=owner_user_id,
            owner_is_anonymous=owner_is_anonymous,
            settings=settings,
            run_context=run_context,
            run_id=run_id,
            progress=progress_callback,
        )

    @tool
    async def check_building_register(
        road_addr: str,
        dong: str,
        ho: str,
    ) -> dict[str, Any]:
        """확정된 도로명·동·호가 모두 있어야 전유부와 표제부를 조회한다. 라인으로 대체하지 말 것."""
        return await check_building_register_impl(
            session_id=session_id,
            owner_user_id=owner_user_id,
            owner_is_anonymous=owner_is_anonymous,
            road_addr=road_addr,
            dong=dong,
            ho=ho,
        )

    @tool
    async def get_building_register(home_check_id: str) -> dict[str, Any]:
        """check_building_register 로 시작한 건축물대장 조회의 **결과를 읽어 온다**.
        status=completed 면 위반건축물 여부와 변동/행위허가 이력(change_history)을 돌려준다 —
        이력에 이번 검토와 관련된 내용(예: 발코니 확장, 비내력벽 철거 행위허가)이 있으면
        판단·리포트 설명에 반드시 반영하라. status=querying 이면 아직 조회 중이니 다음
        턴에서 다시 확인하라(같은 턴에서 반복 폴링하지 말 것)."""
        return await get_building_register_impl(
            owner_user_id=owner_user_id,
            home_check_id=home_check_id,
            session_id=session_id,
            owner_is_anonymous=owner_is_anonymous,
        )

    @tool
    async def evaluate_rules(judgment_values: dict[str, Any]) -> dict[str, Any]:
        """수집된 판단값(floor_count/balcony_attached/has_sprinkler 등)으로 리모델링 룰을
        평가한다. wall_type 은 넘기지 말 것 — 사용자의 도면 선택(selected_walls)에서
        서버가 유도한다. 결과는 세션 리포트에 자동 저장된다."""
        return await evaluate_rules_impl(
            session_id=session_id,
            judgment_values=judgment_values,
            run_context=run_context,
        )

    @tool
    async def emit_ui_component(
        components: list[dict[str, Any]],
        judgment_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """A2UI 컴포넌트/판단 스냅샷을 등록한다. 도면 요청은 emit_floorplan_request 전용."""
        for component in components:
            elements = component.get("elements")
            nodes = elements.values() if isinstance(elements, dict) else ()
            if component.get("type") == "FloorplanRequest" or any(
                isinstance(node, dict) and node.get("type") == "FloorplanRequest"
                for node in nodes
            ):
                return {"ok": False, "error_code": "USE_EMIT_FLOORPLAN_REQUEST"}
            if component.get("type") == "JudgmentSummary" or any(
                isinstance(node, dict) and node.get("type") == "JudgmentSummary"
                for node in nodes
            ):
                return {"ok": False, "error_code": "USE_EMIT_JUDGMENT_SUMMARY"}
        return await emit_ui_component_impl(
            run_context=run_context,
            run_id=run_id,
            components=components,
            judgment_snapshot=judgment_snapshot,
        )

    @tool
    async def emit_floorplan_request(reason: str | None = None) -> dict[str, Any]:
        """평면도 첨부가 필요하거나 다른 도면이 필요할 때 카드를 한 번 띄운다.
        floorplan_card=true면 다시 호출하지 않는다. 지금 실제로 열린 카드의 다음 행동은
        floorplan_guidance에 있다. 그 안내를 답변에 반영한다. 성공해도 도면 확보나
        검색 성공을 뜻하지 않는다.
        reason은 다시 올려야 하는 이유가 분명할 때만 짧은 생활어 한 문장으로 쓴다."""
        return await emit_floorplan_request_impl(
            run_context=run_context,
            run_id=run_id,
            session_id=session_id,
            reason=reason,
            work_enabled=work_enabled,
        )

    @tool
    async def show_floorplan_overlay(reason: str | None = None) -> dict[str, Any]:
        """이미 분석된 현재 도면의 **오버레이 선택 카드를 다시 띄운다**(재분석 없음).
        사용자에게 "도면에서 (다른/추가) 벽이나 창호를 골라 달라"고 해야 할 때는 말로만
        요청하지 말고 **반드시 이 도구를 호출**하라 — 예: 검토를 마친 뒤 사용자가 다른
        벽(날개벽·다른 방 벽 등)을 묻거나, 고른 대상을 바꾸고 싶어 하거나, 외기 창을 빼고
        다시 고르게 할 때. 카드는 저장된 선택을 복원하고 재선택·재제출을 허용한다.
        reason 에 무엇을 고르면 되는지 생활어 한 문장(카드 머리말). 도면 미첨부/미분석이면
        ok=false 와 함께 다음 단계(emit_floorplan_request / segment_floorplan)를 알려 준다."""
        return await show_floorplan_overlay_impl(
            run_context=run_context,
            run_id=run_id,
            session_id=session_id,
            owner_user_id=owner_user_id,
            owner_is_anonymous=owner_is_anonymous,
            reason=reason,
        )

    @tool
    async def emit_address_candidates(
        candidates: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """search_address 후보가 여럿이라 사용자가 골라야 할 때 **주소 선택 카드**를 띄운다.
        본문에 후보를 글로 나열하지 말고 이 도구를 호출하라. candidates 각 원소:
        {id, road_address, jibun_address?, building_name?}."""
        return await emit_address_candidates_impl(
            run_context=run_context,
            run_id=run_id,
            candidates=candidates,
        )

    @tool
    async def emit_judgment_summary(
        decision: str,
        title: str,
        summary: str,
        risks: list[str] | None = None,
    ) -> dict[str, Any]:
        """최종 판단을 정리해 **결과 카드**로 보여 준다. decision 은
        possible|conditional|not_possible|needs_expert 중 하나. title 짧은 결론,
        summary 생활어 설명, risks 주의/위험 항목 목록(선택)."""
        return await emit_judgment_summary_impl(
            run_context=run_context,
            run_id=run_id,
            session_id=session_id,
            decision=decision,
            title=title,
            summary=summary,
            risks=risks,
        )

    @tool
    async def set_completion_decision(
        completion_decision: str, reason: str | None = None
    ) -> dict[str, Any]:
        """플로우 결정을 기록한다: ASK_MORE/REQUEST_OVERLAY_REVIEW/PROCEED_RULE/HOLD_OR_HANDOFF.
        HOLD_OR_HANDOFF(상담 전환)면 상담 인입 카드가 자동으로 함께 뜬다."""
        return await set_completion_decision_impl(
            session_id=session_id,
            completion_decision=completion_decision,
            reason=reason,
            run_context=run_context,
            run_id=run_id,
        )

    return [
        search_address,
        confirm_address,
        segment_floorplan,
        check_building_register,
        get_building_register,
        evaluate_rules,
        emit_ui_component,
        emit_floorplan_request,
        show_floorplan_overlay,
        emit_address_candidates,
        emit_judgment_summary,
        set_completion_decision,
    ]
