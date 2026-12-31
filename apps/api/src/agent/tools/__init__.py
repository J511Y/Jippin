"""우리집 체크 플로우 도구 모음 — CMP-DIRECT.

도구 구현(impl)은 langchain 없이 단위 테스트 가능한 순수 async 함수다. langchain
``@tool`` 래핑은 ``build_tools()`` 에서 lazy 하게 수행한다(graph 조립 시점). 런별
세션 컨텍스트(session_id/owner_user_id)는 closure 로 도구에 바인딩한다.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from ...services import main_flow, pricing, unit_address, work_guide
from .. import followups, knowledge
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
    # 등록된 안내(공개 FAQ·서비스 안내 지식) 조회와 표준 단가 계산.
    "search_knowledge": "retrieval",
    "estimate_fire_cost": "other",
    # 워크의 고객 공개 지역 준비사항(지자체별 조건). 설정이 있을 때만 등록된다.
    "get_district_guide": "external_api",
    # 답변 아래 추천 질문. 고객에게 보이는 작업 단계가 아니다(SILENT_TOOLS).
    followups.TOOL_NAME: "render",
}

# 원장에는 남기되 진행 단계(SSE tool_step·지난 작업 보기)로는 알리지 않는 도구.
SILENT_TOOLS: frozenset[str] = frozenset({followups.TOOL_NAME})

__all__ = ["SILENT_TOOLS", "TOOL_KINDS", "RunContext", "build_tools"]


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
    # 조회가 꺼진 환경의 카드는 원래 올리는 칸이다. 켜진 환경에서만 설정을 따른다.
    direct_upload_enabled = bool(
        getattr(settings, "floorplan_direct_upload_enabled", False)
    )

    @tool
    async def search_address(keyword: str) -> dict[str, Any]:
        """도로명주소 API로 주소 후보를 검색한다. 사용자가 정확한 주소를 모를 때 사용."""
        result = await search_address_impl(keyword=keyword)
        # Only public road names and building names from this search can reach
        # the picker. Neither model-generated candidates nor unit data belong here.
        if (
            work_enabled
            and not run_context.handoff_requested
            and not run_context.floorplan_requests
        ):
            options = []
            for item in result.get("items") or []:
                if not isinstance(item, dict):
                    continue
                road = unit_address.normalize(item.get("road_addr_part1"))
                name = item.get("bd_nm")
                if not unit_address.selectable_road(road):
                    continue
                option = {"road_address": road}
                if (
                    isinstance(name, str)
                    and name.strip()
                    and name.isprintable()
                    and len(name) <= 100
                ):
                    option["apartment_name"] = name.strip()
                # 같은 단지 이름이 여러 주소로 나올 때 가려 볼 수 있게 동 목록을 싣는다.
                dongs = item.get("det_bd_nm")
                if isinstance(dongs, str) and dongs.strip() and dongs.isprintable():
                    option["buildings"] = dongs.strip()[:100]
                if option not in options:
                    options.append(option)
                if len(options) == 10:
                    break
            run_context.address_options = options
            run_context.address_unresolved = True
            card = await emit_floorplan_request_impl(
                run_context=run_context,
                run_id=run_id,
                session_id=session_id,
                work_enabled=True,
                only_if_unattached=True,
            )
            if card.get("floorplan_card"):
                if result.get("ok") is False:
                    # 검색어가 모호해 후보를 못 찾아도 고객은 열린 화면에서 직접 찾을 수 있다.
                    # 화면이 열렸는데 '주소 확인을 마치지 못했어요'로 보이지 않게 한다.
                    result = {
                        "schema_version": result.get("schema_version"),
                        "ok": True,
                        "total_count": 0,
                        "items": [],
                        "summary": "주소를 직접 찾을 수 있게 화면을 열었어요.",
                    }
                result.update(
                    floorplan_card=True,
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
        if (
            work_enabled
            and run_context.address_unresolved
            and not any(
                location and location.strip() and location in text
                for location in (road_address, jibun_address)
            )
        ):
            return await emit_floorplan_request_impl(
                run_context=run_context,
                run_id=run_id,
                session_id=session_id,
                work_enabled=True,
                only_if_unattached=True,
            )
        if not unit_address.supplied_unit(text, building_dong, "동"):
            building_dong = None
        if not unit_address.supplied_unit(text, unit_ho, "호"):
            unit_ho = None
        # 고객이 고른 주소 문장에는 도로명만 있다. 모델이 검색 결과의 지번을 덧붙여도
        # 고객이 직접 보낸 쪽만 저장하고 나머지는 버린다(선택 자체를 거부하지 않는다).
        picked = [loc for loc in (road_address, jibun_address) if loc and loc in text]
        if picked:
            if road_address not in picked:
                road_address = None
            if jibun_address not in picked:
                jibun_address = None
        locations = {"road_address": road_address, "jibun_address": jibun_address}
        for field in ("road_address", "jibun_address"):
            location = locations[field]
            if location and location not in text:
                saved = await main_flow.get_session_address(session_id) or {}
                known = [
                    value
                    for value in (saved.get("road_address"), saved.get("jibun_address"))
                    if value
                ]
                # 저장된 주소에 괄호 설명만 붙였거나 뗀 표기는 같은 주소다.
                match = next(
                    (
                        value
                        for value in known
                        if location == value
                        or location.startswith(value + " (")
                        or value.startswith(location + " (")
                    ),
                    None,
                )
                if match is None:
                    run_context.address_unresolved = True
                    if work_enabled:
                        return await emit_floorplan_request_impl(
                            run_context=run_context,
                            run_id=run_id,
                            session_id=session_id,
                            work_enabled=True,
                            only_if_unattached=True,
                        )
                    return {
                        "ok": False,
                        "error_code": "ADDRESS_NOT_CONFIRMED",
                        "guidance": "주소가 저장되지 않았습니다. 확인했다고 말하지 말고 주소를 다시 골라 달라고 안내하세요.",
                    }
                # 모델이 덧붙인 괄호 설명으로 저장된 주소를 덮어쓰지 않는다.
                if location.startswith(match + " ("):
                    locations[field] = match
        road_address = locations["road_address"]
        jibun_address = locations["jibun_address"]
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
                dong=address.get("building_dong") or "",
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
        """확정된 도로명주소·동·호수가 있어야 전유부와 표제부를 조회한다. 고객이 직접 동 구분 없음을 확인했을 때만 dong은 빈 문자열이다.
        라인으로 호수를 대체하지 말 것. 현재 세대의 대장이 조회 중이거나 이미 확인됐다면 호출하지 말 것."""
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
        """check_building_register가 직접 돌려준 조회 ID로 같은 세대의 결과를 읽는다.
        카드 조회는 자동 반영된다. 세션에 진행 상태나 발급 결과가 있으면 호출하지 말 것.
        조회 ID를 짐작하지 말 것. 과거 이력만으로 현재 벽의 철거 가능성을 판단하지 말 것."""
        return await get_building_register_impl(
            owner_user_id=owner_user_id,
            home_check_id=home_check_id,
            session_id=session_id,
            owner_is_anonymous=owner_is_anonymous,
        )

    @tool
    async def evaluate_rules(judgment_values: dict[str, Any]) -> dict[str, Any]:
        """고객이 검토 항목에 답하고 리포트 만들기를 직접 눌렀을 때 서버가 평가한다.
        대장 조회 중이거나 확인이 끝나지 않았다면 호출하지 말 것. 고객 대신 값을 채우거나
        wall_type을 넘기지 말 것. 서버가 도면 선택에서 벽 유형을 확인한다."""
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
            # Also cover the two legacy forms accepted by the web adapter:
            # kind/payload and an element map without a root/elements wrapper.
            nodes = (
                elements.values() if isinstance(elements, dict) else component.values()
            )
            if work_enabled and (
                component.get("type") == "AddressCandidates"
                or component.get("kind") == "address-candidates"
                or any(
                    isinstance(node, dict) and node.get("type") == "AddressCandidates"
                    for node in nodes
                )
            ):
                return {"ok": False, "error_code": "USE_SEARCH_ADDRESS"}
            if (
                component.get("type") == "FloorplanRequest"
                or component.get("kind") == "floorplan-request"
                or any(
                    isinstance(node, dict) and node.get("type") == "FloorplanRequest"
                    for node in nodes
                )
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
    async def emit_floorplan_request(
        reason: str | None = None, customer_has_plan: bool = False
    ) -> dict[str, Any]:
        """평면도 첨부가 필요하거나 다른 도면이 필요할 때 카드를 한 번 띄운다.
        floorplan_card=true면 다시 호출하지 않는다. 지금 실제로 열린 카드의 다음 행동은
        floorplan_guidance에 있다. 그 안내를 답변에 반영한다. 성공해도 도면 확보나
        검색 성공을 뜻하지 않는다.
        reason은 다시 올려야 하는 이유가 분명할 때만 짧은 생활어 한 문장으로 쓴다.
        customer_has_plan은 고객이 평면도 사진이나 파일을 이미 갖고 있다고 직접 말했을
        때만 true로 둔다. 어떤 카드가 열렸는지는 floorplan_guidance로 확인한다."""
        direct = bool(customer_has_plan and work_enabled and direct_upload_enabled)
        result = await emit_floorplan_request_impl(
            run_context=run_context,
            run_id=run_id,
            session_id=session_id,
            reason=reason,
            work_enabled=work_enabled,
            direct_upload=direct,
        )
        if (
            customer_has_plan
            and work_enabled
            and not direct
            and result.get("floorplan_card")
            and result.get("floorplan_guidance")
        ):
            # 주소 찾기가 먼저 열리는 환경이다. 가진 사진을 못 쓴다는 뜻으로 들리지 않게 한다.
            result["floorplan_guidance"] += (
                " 고객이 가진 평면도 사진은 주소로 준공도면을 확인한 다음 단계에서 올릴 수 "
                "있다고 알려 주세요. 사진을 올릴 수 없다고 말하지 마세요."
            )
        return result

    @tool
    async def show_floorplan_overlay(reason: str | None = None) -> dict[str, Any]:
        """이미 분석된 현재 도면의 **선택 카드를 다시 띄운다**(재분석 없음).
        고객이 **선택을 바꾸거나 더하려 할 때만** 부른다 — 다른 벽·창호를 추가로 검토해
        달라고 했거나, 고른 대상을 바꾸고 싶어 하거나, 외기 창·보류된 벽을 빼고 다시 고를 때.
        이 벽을 철거할 수 있는지, 왜 안 되는지, 비용이 얼마인지 같은 **질문에 답하려고 부르지
        않는다**(글로 답한다). 고객이 물은 벽이 내력벽 후보(선택 불가)이거나 도면에 잡히지 않은
        벽이면 부르지 않는다. 카드는 저장된 선택을 복원하고 재선택·재제출을 허용한다.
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
        if work_enabled:
            if run_context.handoff_requested:
                return {"ok": False, "error_code": "HANDOFF_REQUESTED"}
            run_context.address_unresolved = True
            return await emit_floorplan_request_impl(
                run_context=run_context,
                run_id=run_id,
                session_id=session_id,
                work_enabled=True,
                only_if_unattached=True,
            )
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

    @tool
    async def search_knowledge(query: str) -> dict[str, Any]:
        """절차·비용·기간·서류·신청 자격·입주민 동의서·방화시설·사용검사·용어 같은 일반
        질문에 답하기 전에 등록된 안내를 찾는다. query 는 고객이 물은 내용을 한 문장으로
        쓴다(주소·이름·연락처는 넣지 않는다). 한 메시지에 질문이 여럿이면 질문마다 부른다.
        결과에 있는 금액·기간·조건만 사실로 말하고, note 는 답할 때 지킬 주의다.
        이 집의 벽·창호를 철거해도 되는지는 이 도구가 아니라 도면 검토로 답한다."""
        return await knowledge.search(query[:300])

    @tool
    async def estimate_fire_cost(
        material: Literal["panel", "glass"],
        length_m: float,
        detector_count: int = 0,
        with_other_material: bool = False,
    ) -> dict[str, Any]:
        """방화판(panel)·방화유리(glass) 시공 예상 금액을 계산한다. length_m 은 설치 구간의
        창 길이(m) — mm 로 들었으면 1000 으로 나눈다(4500 → 4.5). 길이를 모르면 부르지 말고
        고객에게 길이를 묻는다. detector_count 는 화재감지기 개수(모르면 0).
        시공은 최소 3m 요금이라 더 짧으면 3m 로 계산된다 — 결과에 minimum_note 가 있으면
        그 내용을 함께 알린다. 한 집에 방화판과 방화유리를 둘 다 시공해 품목마다 따로 부를
        때만 with_other_material=true(품목별 최소 1.5m).
        접수 시기별 금액이 모두 오니, 금액은 직접 셈하지 말고 이 결과의 숫자만 말한다."""
        return pricing.fire_quote(
            material=material,
            length_m=length_m,
            detector_count=detector_count,
            with_other_material=with_other_material,
        )

    @tool
    async def get_district_guide(region: str | None = None) -> dict[str, Any]:
        """지자체(시·군·구)마다 다른 행위허가·사용검사 준비사항을 확인한다. "우리 구는 뭐가
        필요해요", "분당구는 매수인도 신청되나요"처럼 지역 조건을 묻거나, 주소가 확정된 뒤
        준비 서류·신청 자격·사용검사 준비를 안내할 때 부른다. region 은 고객이 말한 지역을
        "수원시 영통구"처럼 시·군·구 이름으로 쓴다("수원 영통"이라고 들었으면 "수원시 영통구").
        비우면 이 세션에서 확정한 주소의 지역으로 찾는다. 도로명·건물명·동·호수는 넣지
        않는다. 결과의 항목만 그 지역의 조건으로 말한다."""
        spoken = bool(region and region.strip())
        if spoken:
            site = work_guide.spoken_region(region.strip())
        else:
            saved = await main_flow.get_session_address(session_id) or {}
            site = work_guide.region_of(
                saved.get("jibun_address")
            ) or work_guide.region_of(saved.get("road_address"))
        if not site:
            return {
                "ok": True,
                "region": None,
                "available": False,
                "items": [],
                "guidance": (
                    "지역을 읽지 못했어요. '수원시 영통구'처럼 시·군·구 이름으로 다시 "
                    "부르거나, 모르면 고객에게 시·구를 한 번만 물어보세요."
                    if spoken
                    else "지역을 알 수 없어요. 고객에게 시·구를 한 번만 물어보세요."
                ),
            }
        return await work_guide.district_guide(settings, site=site)

    @tool(return_direct=True)
    async def suggest_followups(questions: list[str]) -> dict[str, Any]:
        """방금 쓴 답변 아래에 고객이 이어서 누를 질문 2~3개를 붙인다. 정보를 설명하는
        답변을 **본문으로 먼저 쓴 같은 응답의 마지막에** 다른 도구 없이 한 번만 호출한다.
        호출하면 이번 턴이 끝난다. questions 는 고객이 다음에 물을 법한 말을 고객 말투
        (해요체)로 쓴 30자 이내 문장. 방금 답한 내용, 화면의 카드·입력란이 받는 내용은 넣지 않는다."""
        accepted = followups.sanitize(questions, asked=run_context.user_message)
        if not accepted:
            return {"ok": False, "error_code": "FOLLOWUPS_REJECTED"}
        return {"ok": True, "accepted": len(accepted)}

    district_tools = (
        [get_district_guide] if getattr(settings, "work_guide_enabled", False) else []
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
        search_knowledge,
        estimate_fire_cost,
        *district_tools,
        suggest_followups,
    ]
