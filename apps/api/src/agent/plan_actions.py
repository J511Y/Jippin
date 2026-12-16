"""고객이 카드에서 이미 정한 다음 행동을 저장하고 같은 대화에 결과를 돌려준다."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from ..errors import ZippinException
from ..services import main_flow, unit_address
from ..services.work_floorplans import address_revision
from .tools.domain import (
    RunContext,
    check_building_register_impl,
    emit_floorplan_request_impl,
    emit_judgment_summary_impl,
    evaluate_rules_impl,
    set_completion_decision_impl,
)

# 화면의 명시적 선택만 처리한다. 일반 질문은 에이전트에 맡긴다.
START = "도면이 없어요. 어떻게 시작하나요?"
CONSULT = "직접 올릴 평면도가 없어요. 도면 없이 상담하는 방법을 알려 주세요."
_ROAD = re.compile(
    r"[가-힣]{2,12}(?: [가-힣A-Za-z0-9·.ㆍ-]{1,40}){0,4}"
    r" [가-힣A-Za-z0-9·.ㆍ-]{1,48}(?:로|길) [0-9]{1,6}(?:-[0-9]{1,6})?"
)


@dataclass(frozen=True)
class PlanAction:
    kind: Literal[
        "start", "address", "unit", "register_address", "consult", "review", "selection"
    ]
    road: str | None = None
    apartment: str | None = None
    revision: str | None = None
    dong: str | None = None
    ho: str | None = None
    line: str | None = None
    review: dict[str, Any] | None = None


def _unit_action(text: str | None, pick: dict[str, Any]) -> PlanAction | None:
    revision = pick.get("address_revision")
    if not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{64}", revision):
        return None
    dong = unit_address.dong_number(pick.get("building_dong"))
    if not dong or dong != pick.get("building_dong"):
        return None
    ho = unit_address.unit_number(pick.get("unit_ho"))
    line = unit_address.line_number(pick.get("unit_line"))
    keys = {"address_revision", "building_dong"}
    if ho and pick.keys() == keys | {"unit_ho"} and ho == pick["unit_ho"]:
        if text == f"{dong}동 {ho}호예요. 건축물대장도 확인해 주세요.":
            return PlanAction("unit", revision=revision, dong=dong, ho=ho)
    if line and pick.keys() == keys | {"unit_line"} and line == pick["unit_line"]:
        if text == f"{dong}동 {line}라인의 준공도면을 찾아 주세요.":
            return PlanAction("unit", revision=revision, dong=dong, line=line)
    return None


def plan_action(text: str | None, metadata: dict[str, Any] | None) -> PlanAction | None:
    """Accept only a visible button message and the same explicit choice."""

    if text == START:
        return PlanAction("start")
    if text == CONSULT:
        return PlanAction("consult")
    if text == "전문가 확인을 받고 싶어요.":
        return PlanAction("consult")
    review = (metadata or {}).get("review")
    if isinstance(review, dict) and text:
        return PlanAction("review", review={**review, "message": text})
    if text and re.fullmatch(
        r"도면에서 고른 (?:비내력벽 후보|미확정 벽|창호) [1-9][0-9]*곳"
        r"(?:, (?:미확정 벽|창호) [1-9][0-9]*곳){0,2}의 철거 가능성을 검토해 주세요\.",
        text,
    ):
        return PlanAction("selection")
    pick = (metadata or {}).get("work_address")
    if not isinstance(pick, dict):
        return None
    if "address_revision" in pick:
        return _unit_action(text, pick)
    if pick.keys() - {"road_address", "apartment_name"}:
        return None
    road, apartment = pick.get("road_address"), pick.get("apartment_name")
    if not isinstance(road, str) or len(road) > 200 or not _ROAD.fullmatch(road):
        return None
    if apartment is not None and (
        not isinstance(apartment, str)
        or not apartment.isprintable()
        or not apartment.strip()
        or len(apartment) > 100
    ):
        return None
    suffix = f" ({apartment})" if apartment else ""
    if text == f"건축물대장 주소를 선택했어요. {road}{suffix}":
        return PlanAction("register_address", road, apartment)
    if text not in (
        f"이 주소로 평면도를 찾아 주세요. {road}{suffix}",
        f"우리 집 주소예요. {road}{suffix}",
    ):
        return None
    return PlanAction("address", road, apartment)


async def handle_plan_action(
    action: PlanAction,
    *,
    run_id: uuid.UUID,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool,
    run_context: RunContext,
) -> str:
    session = await main_flow.get_owned_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    attached = session.get("selected_floorplan_asset_id") is not None
    if action.kind == "selection":
        js = session.get("judgment_schema") or {}
        if not attached or not (js.get("selected_walls") or js.get("selected_windows")):
            return "도면에서 검토할 위치를 다시 선택해 주세요."
        return "위치를 저장했어요. 검토에 필요한 항목을 확인해 주세요."
    if action.kind == "review":
        run_context.review_submission = action.review
        result = await evaluate_rules_impl(
            session_id=session_id, judgment_values={}, run_context=run_context
        )
        if not result["ok"]:
            return result["message"]
        verdict = result["result"]["verdict"]
        decision, message = {
            "ALLOW": ("possible", "철거 전 현장 구조와 허가 절차를 확인해 주세요."),
            "WARN": (
                "conditional",
                "공사 전 필요한 조치와 예상 견적을 리포트에서 확인해 주세요.",
            ),
            "DENY": (
                "not_possible",
                "선택한 부위는 철거가 어려워요. 도면에서 다른 위치를 고를 수 있어요.",
            ),
        }[verdict]
        card = await emit_judgment_summary_impl(
            run_context=run_context,
            run_id=run_id,
            session_id=session_id,
            decision=decision,
            title="선택한 부위 사전검토",
            summary=message,
        )
        if not card["ok"]:
            return "입력 정보가 바뀌었어요. 검토할 위치를 확인해 주세요."
        await set_completion_decision_impl(
            session_id=session_id,
            completion_decision="PROCEED_RULE",
            run_context=run_context,
            run_id=run_id,
        )
        return "리포트가 준비됐어요."
    if attached and action.kind in ("address", "start"):
        return "이미 도면이 연결되어 있어요. 동·호수는 건축물대장 확인에서 수정할 수 있어요."
    if action.kind == "unit":
        previous = await main_flow.get_session_address(session_id) or {}
        # The revision covers owner, session and every address field, including
        # the explicit line. Recheck it under the lock during the upsert too.
        if not previous or address_revision(previous) != action.revision:
            return "주소가 바뀌었어요. 현재 주소에서 동·호수를 다시 입력해 주세요."
        identity = dict(previous.get("building_identity") or {})
        for key in ("building_dong", "unit_ho", "unit_line"):
            identity.pop(key, None)
        if action.line:
            identity["unit_line"] = action.line
        unit_fields: dict[str, Any] = {
            "building_dong": action.dong,
            "unit_ho": action.ho,
            "building_identity": identity,
        }
        if main_flow.unit_location_changed(previous, {**previous, **unit_fields}):
            unit_fields.update(exclusive_area_m2=None, size_type=None)
        try:
            updated = await main_flow.upsert_session_address(
                session_id=session_id,
                owner_user_id=owner_user_id,
                payload=unit_fields,
                owner_is_anonymous=owner_is_anonymous,
                expected_revision=action.revision,
            )
        except ZippinException as exc:
            if exc.code == "WORK_FLOORPLAN_STALE":
                return "주소가 바뀌었어요. 현재 주소에서 동·호수를 다시 입력해 주세요."
            raise
        if unit_address.can_issue(updated):
            result = await check_building_register_impl(
                session_id=session_id,
                owner_user_id=owner_user_id,
                owner_is_anonymous=owner_is_anonymous,
                road_addr=updated["road_address"],
                dong=updated["building_dong"],
                ho=updated["unit_ho"],
                retry=True,
            )
            if (
                attached
                and (await main_flow.get_session_inputs(session_id) or (None,))[0]
            ):
                return (
                    result.get("summary")
                    or "건축물대장 조회를 시작하지 못했어요. 다시 시도해 주세요."
                )
    if action.kind == "consult":
        result = await set_completion_decision_impl(
            session_id=session_id,
            run_id=run_id,
            run_context=run_context,
            completion_decision="HOLD_OR_HANDOFF",
            reason="신청 내용을 확인해 주세요.",
        )
        if not result.get("handoff_emitted"):
            raise RuntimeError("handoff unavailable")
        if session.get("status") == "handoff":
            return "이 대화에서 상담을 신청한 기록이 있어요. 다른 내용일 때만 새로 신청해 주세요."
        return "아래에서 직접 신청해야 상담이 접수돼요."

    if action.kind in ("address", "register_address"):
        previous = await main_flow.get_session_address(session_id) or {}
        payload: dict[str, Any] = {"road_address": action.road}
        if action.apartment:
            payload["apartment_name"] = action.apartment
        # 일반 주소 보완은 부분 갱신이다. 다른 집을 선택했을 때만 기존 동·호,
        # 건물 식별자, 지번과 면적이 새 집의 검색·판단에 섞이지 않도록 비운다.
        if previous and (
            previous.get("road_address") != action.road
            or (
                action.apartment
                and previous.get("apartment_name") not in (None, action.apartment)
            )
        ):
            payload.update(
                apartment_name=action.apartment,
                jibun_address=None,
                building_dong=None,
                unit_ho=None,
                floor_no=None,
                exclusive_area_m2=None,
                size_type=None,
                building_identity={},
                address_provider=None,
            )
        await main_flow.upsert_session_address(
            session_id=session_id,
            owner_user_id=owner_user_id,
            owner_is_anonymous=owner_is_anonymous,
            payload=payload,
        )
        if attached and (await main_flow.get_session_inputs(session_id) or (None,))[0]:
            return "건축물대장을 확인할 동·호수를 입력해 주세요."

    result = await emit_floorplan_request_impl(
        session_id=session_id,
        run_id=run_id,
        run_context=run_context,
        work_enabled=True,
        only_if_unattached=True,
    )
    if not result.get("floorplan_card"):
        return "도면이 바뀌었어요. 대화를 다시 열어 확인해 주세요."
    if action.kind == "start":
        return "지역과 아파트 이름으로 우리 집 주소를 선택해 주세요."
    if result.get("unit_required"):
        return "동과 호수 또는 라인을 입력하면 준공도면을 찾아볼게요."
    return "준공도면이 나오면 방 배치와 좌우 방향을 확인해 주세요."
