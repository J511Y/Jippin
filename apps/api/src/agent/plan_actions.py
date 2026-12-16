"""고객이 카드에서 이미 정한 다음 행동을 저장하고 같은 대화에 결과를 돌려준다."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from ..services import main_flow
from .tools.domain import (
    RunContext,
    emit_floorplan_request_impl,
    set_completion_decision_impl,
)

# 화면에 명시한 두 질문만 처리한다. 비슷한 자유 질문은 에이전트에 맡긴다.
START = "도면이 없어요. 어떻게 시작하나요?"
CONSULT = "직접 올릴 평면도가 없어요. 도면 없이 상담하는 방법을 알려 주세요."
_ROAD = re.compile(
    r"[가-힣]{2,12}(?: [가-힣A-Za-z0-9·.ㆍ-]{1,40}){0,4}"
    r" [가-힣A-Za-z0-9·.ㆍ-]{1,48}(?:로|길) [0-9]{1,6}(?:-[0-9]{1,6})?"
)


@dataclass(frozen=True)
class PlanAction:
    kind: Literal["start", "address", "consult"]
    road: str | None = None
    apartment: str | None = None


def plan_action(text: str | None, metadata: dict[str, Any] | None) -> PlanAction | None:
    """The visible message must name exactly the same road as the picker.

    Metadata is untrusted user input, never authority to read a file. No unit,
    address id, file id, building identity or inference may come from it.
    """

    if text == START:
        return PlanAction("start")
    if text == CONSULT:
        return PlanAction("consult")
    pick = (metadata or {}).get("work_address")
    if not isinstance(pick, dict) or pick.keys() - {"road_address", "apartment_name"}:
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
    if text != f"이 주소로 평면도를 찾아 주세요. {road}{suffix}":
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
    if session.get("selected_floorplan_asset_id") is not None:
        return "이미 도면이 연결되어 있어요. 바꾸려면 새 도면을 올려 주세요."
    if action.kind == "consult":
        result = await set_completion_decision_impl(
            session_id=session_id,
            run_id=run_id,
            run_context=run_context,
            completion_decision="HOLD_OR_HANDOFF",
            reason="도면을 준비하기 전에 상담할 수 있어요.",
        )
        if not result.get("handoff_emitted"):
            raise RuntimeError("handoff unavailable")
        if session.get("status") == "handoff":
            return (
                "이 대화에서 상담을 신청한 기록이 있어요. 같은 내용은 다시 신청하지 "
                "않으셔도 돼요. 다른 내용이라면 상담 신청서에서 새로 신청할 수 있어요."
            )
        return "도면 없이도 상담할 수 있어요. 상담 신청서에서 직접 신청하시면 접수돼요."

    if action.kind == "address":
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

    result = await emit_floorplan_request_impl(
        session_id=session_id,
        run_id=run_id,
        run_context=run_context,
        work_enabled=True,
        only_if_unattached=True,
    )
    if not result.get("floorplan_card"):
        return "도면 상태가 바뀌었어요. 대화를 다시 열어 첨부한 도면을 확인해 주세요."
    if action.kind == "start":
        return "도면이 없어도 시작할 수 있어요. 지역과 아파트 이름으로 주소를 찾아보세요. 도면 없이 상담하는 방법도 안내해 드릴게요."
    return "선택한 주소로 평면도를 찾아볼게요. 후보가 보이면 방 배치와 좌우 방향, 발코니 모양이 우리 집과 같은지 확인해 주세요."
