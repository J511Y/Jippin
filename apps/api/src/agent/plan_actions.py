"""고객이 카드에서 이미 정한 다음 행동을 저장하고 같은 대화에 결과를 돌려준다."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, replace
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

# 카드에서 고른 항목과 주소를 확인한 뒤 직접 입력한 세대 답변을 처리한다.
START = "도면이 없어요. 어떻게 시작하나요?"
CONSULT = "직접 올릴 평면도가 없어요. 도면 없이 상담하는 방법을 알려 주세요."
# 대장 확인을 건너뛰는 것은 검토 화면의 버튼으로만 한다. 채팅 글이나 모델은 대신할 수 없다.
SKIP_REGISTER = "건축물대장 없이 검토를 이어갈게요."


@dataclass(frozen=True)
class PlanAction:
    kind: Literal[
        "start",
        "resume_address",
        "address",
        "unit",
        "unit_reply",
        "register_address",
        "skip_register",
        "consult",
        "review",
        "selection",
    ]
    road: str | None = None
    apartment: str | None = None
    revision: str | None = None
    dong: str | None = None
    ho: str | None = None
    line: str | None = None
    dong_absent: bool = False
    review: dict[str, Any] | None = None
    consult_message: str | None = None


# Match the entire answer, never numbers embedded in a comparison
# with a neighbour or an example. A bare number has no unit or line meaning.
_UNIT_REPLY = re.compile(
    r"(?:(?:저희|우리)\s*집(?:은|이)?\s*)?"
    r"(?:(?P<dong>제?\s*[0-9]{1,5}[A-Za-z]?|[A-Za-z][0-9]{0,4})\s*동)?"
    r"(?:\s*(?:(?P<ho>[0-9]{3,5})\s*호|(?P<line>[0-9]{1,2})\s*(?:호\s*)?라인))?"
    r"(?:\s*(?:이에요|이예요|예요|이요|요|입니다|인데요?|이야|야|"
    r"(?:(?:으)?로\s*)?(?:(?:준공)?도면(?:을)?\s*)?찾아\s*"
    r"(?:줘요?|주세요|주실\s*수\s*있나요[?？]?|줄래요?[?？]?)))?[.!]?"
)
_ASK_PLAN = re.compile(
    r"(?:준공\s*)?(?:도면|평면도)(?:을|를)?\s*(?:좀\s*)?찾아\s*"
    r"(?:줘요?|주세요|주실\s*수\s*있나요[?？]?|줄래요?[?？]?)[.!]?"
)
_UNKNOWN_UNIT = re.compile(
    r"[.,]?\s*호수(?:는|를)?\s*(?:아직\s*)?(?:몰라요|모릅니다|모르겠어요)[.!]?$"
)
_NO_DONG = re.compile(
    r"(?:(?:저희|우리)\s*(?:집|아파트)(?:은|는)?\s*)?"
    r"동(?:\s*구분)?(?:이|은)?\s*(?:없어요|없습니다|없고요?|없는데요?|없음|없는\s*아파트(?:예요|입니다))"
    r"(?:[.,!]\s*|\s+|$)"
)


def _unit_reply(text: str | None, revision: Any) -> PlanAction | None:
    if not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{64}", revision):
        return None
    return _parse_unit(text, revision=revision)


def _parse_unit(text: str | None, *, revision: str | None) -> PlanAction | None:
    message = unit_address.normalize(text)
    if not message or len(message) > 80:
        return None
    absent = _NO_DONG.match(message)
    if absent:
        message = message[absent.end() :].strip()
        if not message:
            return PlanAction("unit_reply", revision=revision, dong_absent=True)
    # "04라인이요. 호수는 아직 몰라요." supplies a line and never a unit.
    if "라인" in message:
        message = _UNKNOWN_UNIT.sub("", message)
    if not (match := _UNIT_REPLY.fullmatch(message)):
        return None
    dong = unit_address.dong_number(match["dong"])
    ho = unit_address.unit_number(match["ho"])
    line = unit_address.line_number(match["line"])
    # An invalid part must not turn a conflicting answer into a partial one.
    if not any((dong, ho, line)) or (
        (match["dong"] and not dong)
        or (match["ho"] and not ho)
        or (match["line"] and not line)
    ):
        return None
    if absent and (dong or not (ho or line)):
        return None
    return PlanAction(
        "unit_reply",
        revision=revision,
        dong=dong,
        ho=ho,
        line=line,
        dong_absent=bool(absent),
    )


def _complete_unit(action: PlanAction, previous: dict[str, Any]) -> PlanAction | None:
    """Typed replies fill blanks for the same home. Use the card to switch homes."""
    dong = unit_address.dong_number(previous.get("building_dong"))
    absent = unit_address.dong_absent(previous)
    ho = unit_address.unit_number(previous.get("unit_ho"))
    line = unit_address.line(previous)
    given_line = action.ho[-2:] if action.ho else action.line
    if (
        (previous.get("building_dong") and not dong)
        or (absent and action.dong)
        or (dong and action.dong_absent)
        or (previous.get("unit_ho") and not ho)
        or (dong and action.dong and action.dong != dong)
        or (ho and action.ho and action.ho != ho)
        or (line and given_line and given_line != line)
    ):
        return None
    return replace(
        action,
        dong=action.dong or dong,
        dong_absent=action.dong_absent or absent,
        ho=action.ho or ho,
        line=None if action.ho or ho else action.line or line,
    )


def _unit_action(text: str | None, pick: dict[str, Any]) -> PlanAction | None:
    revision = pick.get("address_revision")
    if not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{64}", revision):
        return None
    dong = unit_address.dong_number(pick.get("building_dong"))
    absent = pick.get("dong_absent") is True
    if not absent and (not dong or dong != pick.get("building_dong")):
        return None
    ho = unit_address.unit_number(pick.get("unit_ho"))
    line = unit_address.line_number(pick.get("unit_line"))
    keys = {"address_revision", "dong_absent" if absent else "building_dong"}
    prefix = "동 구분이 없어요." if absent else f"{dong}동"
    if ho and pick.keys() == keys | {"unit_ho"} and ho == pick["unit_ho"]:
        if text == f"{prefix} {ho}호예요. 건축물대장도 확인해 주세요.":
            return PlanAction(
                "unit", revision=revision, dong=dong, ho=ho, dong_absent=absent
            )
    if line and pick.keys() == keys | {"unit_line"} and line == pick["unit_line"]:
        if text == f"{prefix} {line}라인의 준공도면을 찾아 주세요.":
            return PlanAction(
                "unit", revision=revision, dong=dong, line=line, dong_absent=absent
            )
    return None


def plan_action(text: str | None, metadata: dict[str, Any] | None) -> PlanAction | None:
    """Keep typed answers separate from buttons with explicit structured choices."""

    if text == "선택한 위치를 도면에서 확인해 주세요.":
        return PlanAction("selection")
    if text == START:
        return PlanAction("start")
    if text and text.endswith("\n이전 답변으로 상담을 이어가고 싶어요."):
        memo = text.rsplit("\n", 1)[0].strip()
        if memo and len(memo) <= 2000:
            return PlanAction("consult", consult_message=memo)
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
    if pick.get("register_skip") is True:
        revision = pick.get("address_revision")
        if (
            text != SKIP_REGISTER
            or (metadata or {}).keys() != {"work_address"}
            or pick.keys() - {"register_skip", "address_revision"}
            or (
                "address_revision" in pick
                and not (
                    isinstance(revision, str) and re.fullmatch("[a-f0-9]{64}", revision)
                )
            )
        ):
            return None
        return PlanAction("skip_register", revision=revision)
    if (
        metadata == {"work_address": {"awaiting_address": True}}
        and pick.get("awaiting_address") is True
    ):
        # A line in an address-selection turn is only a draft. Do not choose a
        # search hit, issue a register, or attach a sheet on the resident's behalf.
        reply = unit_address.normalize(text)
        if reply and len(reply) <= 80:
            if _NO_DONG.match(reply) and (draft := _parse_unit(reply, revision=None)):
                return PlanAction("resume_address", dong_absent=True, line=draft.line)
            match = _UNIT_REPLY.fullmatch(_UNKNOWN_UNIT.sub("", reply))
            if _ASK_PLAN.fullmatch(reply):
                return PlanAction("resume_address")
            if match and any(match.groups()):
                return PlanAction(
                    "resume_address", line=unit_address.line_number(match["line"])
                )
        return None
    if (
        pick.keys() == {"reply_to_address"}
        and metadata
        and metadata.keys() == {"work_address"}
    ):
        return _unit_reply(text, pick["reply_to_address"])
    if "address_revision" in pick:
        return _unit_action(text, pick)
    if pick.keys() - {"road_address", "apartment_name"}:
        return None
    road, apartment = pick.get("road_address"), pick.get("apartment_name")
    if not unit_address.selectable_road(road):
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
        from .selected_regions import complete_selected_regions

        await complete_selected_regions(
            session, session_id, owner_user_id, owner_is_anonymous
        )
        return "위치를 저장했어요. 아래에서 검토를 이어가세요."
    consult_message = action.consult_message
    if (
        action.kind == "review"
        and action.review
        and str(action.review.get("message", "")).endswith(
            "이 항목을 전문가와 확인하고 싶어요."
        )
    ):
        from . import review

        address = await main_flow.get_session_address(session_id)
        form = review.form(
            session_id,
            session.get("selected_floorplan_asset_id"),
            session.get("judgment_schema") or {},
            address,
        )
        if review.required_followup(form, action.review):
            consult_message = action.review["message"].rsplit("\n", 1)[0]
            action = PlanAction("consult")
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
        from . import review

        unchecked = review.REGISTER_UNCHECKED_NOTE in (
            result["result"].get("additional_checks") or []
        )
        card = await emit_judgment_summary_impl(
            run_context=run_context,
            run_id=run_id,
            session_id=session_id,
            decision=decision,
            title="선택한 부위 사전검토",
            summary=message,
            risks=[review.REGISTER_UNCHECKED_NOTE] if unchecked else None,
        )
        if not card["ok"]:
            return "입력 정보가 바뀌었어요. 검토할 위치를 확인해 주세요."
        await set_completion_decision_impl(
            session_id=session_id,
            completion_decision="PROCEED_RULE",
            run_context=run_context,
            run_id=run_id,
        )
        if unchecked:
            return "리포트가 준비됐어요. 건축물대장은 확인하지 않았어요."
        return "리포트가 준비됐어요."
    if action.kind == "skip_register":
        from . import review

        previous = await main_flow.get_session_address(session_id) or {}
        known = unit_address.has_address(previous)
        stale = "주소가 바뀌었어요. 화면에서 다시 선택해 주세요."
        # 주소가 있으면 카드가 본 주소와 같아야 한다. 없으면 리비전도 없어야 한다.
        if known != (action.revision is not None) or (
            known and address_revision(previous) != action.revision
        ):
            return stale
        form = review.form(
            session_id,
            session.get("selected_floorplan_asset_id"),
            session.get("judgment_schema") or {},
            previous or None,
        )
        # 조회 중이거나 이미 확인한 대장은 건너뛸 수 없다. 대장만 남은 단계에서만 받는다.
        if not form or form.get("status") != "unit":
            return "지금은 건축물대장 확인을 건너뛸 수 없어요. 화면의 안내를 확인해 주세요."
        identity = dict(previous.get("building_identity") or {})
        identity["register_skipped"] = True
        try:
            await main_flow.upsert_session_address(
                session_id=session_id,
                owner_user_id=owner_user_id,
                owner_is_anonymous=owner_is_anonymous,
                payload={"building_identity": identity},
                expected_revision=action.revision,
            )
        except ZippinException as exc:
            if exc.code == "WORK_FLOORPLAN_STALE":
                return stale
            raise
        # 대장과 무관한 보류(벽 구조·방화구획·도면 판독)는 건너뛴 뒤에야 드러난다.
        # 답할 항목이 없는데 답해 달라고 하지 않는다.
        after = review.form(
            session_id,
            session.get("selected_floorplan_asset_id"),
            session.get("judgment_schema") or {},
            {**previous, "building_identity": identity},
        )
        if after and after.get("status") == "hold":
            return f"건축물대장 없이 이어가요. {after['message']}"
        return "위반 표시와 공사 이력은 확인하지 못한 채로 검토해요. 아래 항목에 답해 주세요."
    if attached and action.kind in ("address", "start", "resume_address"):
        return "이미 도면이 연결되어 있어요. 동·호수는 건축물대장 확인에서 수정할 수 있어요."
    missing_unit = None
    if action.kind in ("unit", "unit_reply"):
        previous = await main_flow.get_session_address(session_id) or {}
        # The revision covers owner, session and every address field, including
        # the explicit line. Recheck it under the lock during the upsert too.
        if (
            not unit_address.has_address(previous)
            or address_revision(previous) != action.revision
        ):
            return "주소가 바뀌었어요. 현재 주소에서 동·호수를 다시 입력해 주세요."
        if action.kind == "unit_reply":
            completed = _complete_unit(action, previous)
            if not completed:
                return "앞서 입력한 세대와 달라요. 동·호수 입력란에서 수정해 주세요."
            action = completed
            if not (action.dong or action.dong_absent):
                missing_unit = "몇 동인지 알려 주세요. 동이 없으면 ‘동 구분이 없어요’를 선택해 주세요."
            elif not (action.ho or action.line):
                missing_unit = "호수나 라인을 알려 주세요."
            if (
                action.dong == unit_address.dong_number(previous.get("building_dong"))
                and action.dong_absent == unit_address.dong_absent(previous)
                and action.ho == unit_address.unit_number(previous.get("unit_ho"))
                and (action.ho or action.line == unit_address.line(previous))
            ):
                return (
                    missing_unit
                    or "이미 입력한 세대예요. 수정하려면 동·호수 입력란을 이용해 주세요."
                )
        if action.dong_absent and not unit_address.selectable_road(
            previous.get("road_address")
        ):
            return "동 구분이 없으면 주소 변경에서 도로명주소를 선택해 주세요."
        identity = dict(previous.get("building_identity") or {})
        # 세대를 다시 입력하면 대장 건너뛰기 선택도 함께 지운다.
        for key in (
            "building_dong",
            "unit_ho",
            "unit_line",
            "dong_absent",
            "register_skipped",
        ):
            identity.pop(key, None)
        if action.dong_absent:
            identity["dong_absent"] = True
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
                dong=updated.get("building_dong") or "",
                ho=updated["unit_ho"],
                retry=action.kind == "unit",
            )
            if (
                attached
                and (await main_flow.get_session_inputs(session_id) or (None,))[0]
            ):
                return (
                    result.get("summary")
                    or "건축물대장 조회를 시작하지 못했어요. 다시 시도해 주세요."
                )
        if attached and action.kind == "unit_reply":
            if not updated.get("road_address"):
                return "건축물대장 확인을 위해 도로명주소를 선택해 주세요."
            return missing_unit or "건축물대장 확인을 위해 정확한 호수를 알려 주세요."
    if action.kind == "consult":
        result = await set_completion_decision_impl(
            session_id=session_id,
            run_id=run_id,
            run_context=run_context,
            completion_decision="HOLD_OR_HANDOFF",
            reason="신청 내용을 확인해 주세요.",
            prefill_message=consult_message,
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

    if action.kind == "resume_address":
        run_context.address_unresolved = True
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
    if action.kind == "resume_address":
        if action.dong_absent:
            return "주소를 먼저 선택한 뒤 ‘동 구분이 없어요’를 체크해 주세요."
        if action.line:
            return f"{int(action.line)}호 라인으로 찾으려면 주소를 먼저 선택해 주세요."
        return "먼저 우리 집 주소를 선택해 주세요."
    if result.get("unit_required"):
        return (
            missing_unit or "호수 또는 라인을 확인하고 ‘준공도면 찾기’를 눌러 주세요."
        )
    return "입력한 동·라인으로 준공도면 조회를 요청했어요."
