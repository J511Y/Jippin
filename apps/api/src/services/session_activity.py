"""Owner-visible agent steps. Only replay operations whose inputs can be verified."""

from __future__ import annotations

import hashlib
import hmac
import re
import uuid
import time
from bisect import bisect_left, bisect_right
from datetime import datetime
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from ..auth.request_token import RequestUser
from ..config import get_settings
from ..errors import ZippinException
from ..logging import get_logger
from ..models import ChatToolCall
from . import leads, main_flow
from .session_register import RegisterSession

log = get_logger("zippin.session_activity")

LABELS = {
    "search_address": "주소 후보 찾기",
    "confirm_address": "세대 주소 확인",
    "get_building_register": "신청한 건축물대장 확인",
    "check_building_register": "건축물대장 발급 요청",
    "segment_floorplan": "첨부 도면 분석",
    "show_floorplan_overlay": "분석한 도면 열기",
    "evaluate_rules": "선택한 위치 판정",
    "emit_judgment_summary": "사전검토 결과 정리",
    "search_knowledge": "안내 자료 확인",
    "estimate_fire_cost": "예상 금액 계산",
    "get_district_guide": "지역 준비사항 확인",
}
# suggest_followups(답변 아래 추천 질문)는 고객에게 보이는 작업 단계가 아니다.
# 여기에 넣지 않아야 지난 작업 목록에서 빠진다.


class ActivityStep(BaseModel):
    id: uuid.UUID
    parent_id: uuid.UUID | None
    label: str
    status: str
    started_at: datetime
    duration_ms: int | None
    retry: Literal["address", "register", "overlay"] | None
    overlay: dict[str, Any] | None = None
    asset_id: str | None = None
    addresses: list[str] = Field(default_factory=list)
    result: str | None


class RetryRequest(BaseModel):
    keyword: str | None = Field(default=None, min_length=1, max_length=120)


def retry_context(
    name: str, args: dict[str, Any], session_id: uuid.UUID
) -> dict[str, str]:
    if name == "get_building_register":
        try:
            return {"register_job": str(uuid.UUID(str(args.get("home_check_id"))))}
        except ValueError:
            return {}
    key = get_settings().work_floorplan_signing_key if name == "search_address" else ""
    keyword = args.get("keyword")
    if key and isinstance(keyword, str) and 0 < len(keyword.strip()) <= 120:
        value = f"activity-search:{session_id}:{keyword.strip()}".encode()
        return {
            "search_fingerprint": hmac.digest(key.encode(), value, hashlib.sha256).hex()
        }
    return {}


def _result(row: dict[str, Any]) -> str | None:
    if (row.get("metadata") or {}).get("activity_retry"):
        return (row.get("output") or {}).get("activity_result")
    # Historical summaries may include internal instructions or resident data.
    # Only render bounded, known result formats from the owning tool.
    summary = row.get("output_summary")
    if not isinstance(summary, str):
        return None
    if row["tool_name"] == "search_address" and re.fullmatch(
        r"주소 후보 [0-9]{1,5}건을 찾았습니다\.", summary
    ):
        return summary
    if row["tool_name"] == "evaluate_rules":
        return {
            "룰 평가 결과: ALLOW": "사전검토 가능",
            "룰 평가 결과: WARN": "추가 조건 확인",
            "룰 평가 결과: HOLD": "전문가 확인 필요",
            "룰 평가 결과: DENY": "철거 어려움",
        }.get(summary)
    return None


def _view(row: dict[str, Any], used: bool) -> ActivityStep:
    meta = row.get("metadata") or {}
    retry = None
    if not used and row["status"] in ("failed", "cancelled"):
        if row["tool_name"] == "search_address" and meta.get("search_fingerprint"):
            retry = "address"
        elif row["tool_name"] == "get_building_register" and meta.get("register_job"):
            retry = "register"
        elif row["tool_name"] == "show_floorplan_overlay" and meta.get("asset_id"):
            retry = "overlay"
    return ActivityStep(
        id=row["id"],
        parent_id=row["parent_tool_call_id"],
        label=LABELS[row["tool_name"]],
        started_at=row["started_at"],
        duration_ms=row["duration_ms"],
        status=row["status"],
        retry=retry,
        result=_result(row),
    )


# --- 턴별 작업 내역 (대화 이력에 함께 내려 준다) -----------------------------
#
# 도구 원장(chat_tool_calls)에는 어느 답변에 속하는지 적혀 있지 않다(message_id 미기록,
# 과거 행 포함). 그래서 읽을 때 시각으로 귀속한다 — 도구가 끝난 뒤 처음 저장된 메시지가
# 답변이면 그 답변의 작업이고, 그 사이 답변 없이 다음 입력이 왔거나 더 이상 메시지가
# 없으면(답변 없이 끝난 턴) 그 작업이 시작되기 직전의 메시지(대개 그 턴의 입력)에
# 붙인다. 라이브 화면(useAgentStream)도 같은 규칙으로 붙이므로 새로고침 전후가 같다.

_TURN_STEP_LIMIT = 2000


def attach_steps(
    steps: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    *,
    running: bool,
) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """도구 행을 메시지에 귀속한다. 둘 다 시간순이어야 한다.

    돌려주는 단계는 ``{"id", "tool", "status"}`` 뿐이다 — 입력·출력·오류 코드는 싣지
    않는다. 표시 문구와 숨김 분류는 프론트 ``tool-labels`` 한 곳이 맡는다.
    """

    times = [message["created_at"] for message in messages]
    owned: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for step in steps:
        done = step["status"] in ("succeeded", "failed")
        at = step.get("completed_at") or step["started_at"]
        index = bisect_left(times, at)
        following = messages[index] if index < len(messages) else None
        if following is not None and following["role"] == "assistant":
            owner = following["id"]
        else:
            # 답변 없이 끝난 턴. 끝나지 않은 호출은 지금 도는 중이거나 사용자가 멈춘
            # 것이라 실패로 단정하지 않고 뺀다. 진행 중인 런의 작업은 그 답변과 함께 온다.
            if not done or (following is None and running):
                continue
            earlier = bisect_right(times, step["started_at"])
            if earlier == 0:
                continue
            owner = messages[earlier - 1]["id"]
        owned.setdefault(owner, []).append(
            {
                "id": step["id"],
                "tool": step["tool_name"],
                "status": "succeeded" if step["status"] == "succeeded" else "failed",
            }
        )
    return owned


async def _turn_rows(
    session_id: uuid.UUID,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    t = ChatToolCall.__table__
    m = main_flow._CHAT_MESSAGES
    r = main_flow._AGENT_RUNS
    async with main_flow.get_engine().connect() as conn:
        steps = await conn.execute(
            sa.select(
                t.c.id, t.c.tool_name, t.c.status, t.c.started_at, t.c.completed_at
            )
            .where(
                t.c.session_id == session_id,
                # 화면에서 따로 다시 실행한 행은 어느 답변의 작업도 아니다.
                sa.func.coalesce(t.c["metadata"]["activity_retry"].astext, "false")
                != "true",
            )
            .order_by(t.c.started_at.desc(), t.c.id.desc())
            .limit(_TURN_STEP_LIMIT)
        )
        step_rows = [dict(row) for row in steps.mappings()][::-1]
        if not step_rows:
            return [], [], False
        messages = await conn.execute(
            sa.select(m.c.id, m.c.role, m.c.created_at)
            .where(m.c.session_id == session_id, m.c.role.in_(("user", "assistant")))
            .order_by(m.c.created_at.asc(), m.c.id.asc())
        )
        message_rows = [dict(row) for row in messages.mappings()]
        running = (
            await conn.execute(
                sa.select(
                    sa.exists().where(
                        r.c.session_id == session_id,
                        r.c.status.in_(("pending", "running")),
                    )
                )
            )
        ).scalar()
    return step_rows, message_rows, bool(running)


async def turn_activity(
    session_id: uuid.UUID, rows: list[dict[str, Any]]
) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """대화 이력 ``rows`` 의 메시지별 작업 내역. 소유권은 호출자가 이미 확인했다.

    작업 내역은 부가 정보다 — 조회가 실패해도 대화 이력 자체는 내려가야 하므로 빈
    결과로 물러난다.
    """

    if not rows:
        return {}
    try:
        steps, messages, running = await _turn_rows(session_id)
    except Exception as exc:  # noqa: BLE001 - 이력 복원을 막지 않는다
        log.warning("turn_activity_unavailable", error_type=type(exc).__name__)
        return {}
    return attach_steps(steps, messages, running=running)


async def _rows(
    session_id: uuid.UUID,
    step_id: uuid.UUID | None = None,
    before: uuid.UUID | None = None,
    limit: int = 50,
):
    t = ChatToolCall.__table__
    child = t.alias("child")
    used = sa.exists().where(
        child.c.session_id == session_id,
        child.c.parent_tool_call_id == t.c.id,
        child.c["metadata"]["activity_retry"].astext == "true",
    )
    stmt = sa.select(
        t.c.id,
        t.c.parent_tool_call_id,
        t.c.tool_name,
        t.c.status,
        t.c.started_at,
        t.c.duration_ms,
        t.c["metadata"],
        t.c.output,
        t.c.output_summary,
        used.label("used"),
    ).where(t.c.session_id == session_id, t.c.tool_name.in_(LABELS))
    if step_id:
        stmt = stmt.where(t.c.id == step_id)
    if before:
        anchor = t.alias("anchor")
        at = (
            sa.select(anchor.c.started_at)
            .where(anchor.c.session_id == session_id, anchor.c.id == before)
            .scalar_subquery()
        )
        stmt = stmt.where(sa.tuple_(t.c.started_at, t.c.id) < sa.tuple_(at, before))
    async with main_flow.get_engine().connect() as conn:
        rows = await conn.execute(
            stmt.order_by(t.c.started_at.desc(), t.c.id.desc()).limit(limit)
        )
        return [dict(row) for row in rows.mappings()]


async def history(
    sid: uuid.UUID, user: RequestUser, before: uuid.UUID | None, limit: int
):
    await main_flow.get_owned_session(
        sid, owner_user_id=user.user_id, owner_is_anonymous=user.is_anonymous
    )
    return [
        _view(row, row["used"]) for row in await _rows(sid, before=before, limit=limit)
    ]


async def retry(
    sid: uuid.UUID, user: RequestUser, step_id: uuid.UUID, request: RetryRequest
):
    await main_flow.get_owned_session(
        sid, owner_user_id=user.user_id, owner_is_anonymous=user.is_anonymous
    )
    rows = await _rows(sid, step_id)
    if not rows:
        raise ZippinException(
            "작업을 찾지 못했어요.", code="ACTIVITY_NOT_FOUND", http_status=404
        )
    row = rows[0]
    mode = _view(row, row["used"]).retry
    if not mode:
        raise ZippinException(
            "이 단계는 현재 다시 실행할 수 없어요.",
            code="ACTIVITY_NOT_RETRYABLE",
            http_status=409,
        )
    meta = row["metadata"]
    context = {}
    if mode == "address":
        context = retry_context("search_address", {"keyword": request.keyword}, sid)
        if not hmac.compare_digest(
            context.get("search_fingerprint", ""), meta["search_fingerprint"]
        ):
            raise ZippinException(
                "처음 입력한 검색어를 확인해 주세요.",
                code="ACTIVITY_INPUT_CHANGED",
                http_status=409,
            )
    elif mode == "register":
        context = {"register_job": meta["register_job"]}
    else:
        inputs = await main_flow.get_session_inputs(sid)
        if not inputs or str(inputs[0]) != meta["asset_id"]:
            raise ZippinException(
                "도면이 바뀌었어요. 현재 도면을 열어 주세요.",
                code="ACTIVITY_STALE",
                http_status=409,
            )
        context = {"asset_id": meta["asset_id"]}
    try:
        attempt = await main_flow.start_chat_tool_call(
            session_id=sid,
            owner_user_id=user.user_id,
            payload={
                "tool_name": row["tool_name"],
                "tool_kind": "external_api",
                "parent_tool_call_id": step_id,
                "metadata": {
                    **context,
                    "activity_retry": True,
                    "lc_tool_call_id": f"activity-retry:{step_id}",
                },
            },
        )
    except IntegrityError:
        raise ZippinException(
            "이미 다시 실행한 단계예요.",
            code="ACTIVITY_ALREADY_RETRIED",
            http_status=409,
        ) from None
    started = time.monotonic()
    addresses = []
    overlay = None
    try:
        if mode == "address":
            data = await leads.search_addresses(
                keyword=request.keyword or "", prefer_buildings=True
            )
            addresses = [
                item["road_addr_part1"]
                for item in data["items"]
                if item.get("road_addr_part1")
            ][:10]
            summary = f"주소 후보 {len(addresses)}개를 찾았어요."
        elif mode == "register":
            data = await RegisterSession(sid, user.user_id, user.is_anonymous).read(
                context["register_job"]
            )
            summary = {
                "completed": "대장 확인 완료",
                "querying": "대장 조회 중",
                "needs_input": "세대 정보 확인 필요",
            }.get(data.get("status"), "대장 발급 상태 확인 필요")
        else:
            from ..agent.tools.domain import build_current_overlay

            data = await build_current_overlay(
                session_id=sid,
                owner_user_id=user.user_id,
                owner_is_anonymous=user.is_anonymous,
            )
            if data.get("asset_id") != context["asset_id"] or not data.get("ok"):
                raise ValueError("overlay no longer available")
            overlay = data["component"]
            summary = "현재 도면에서 고를 수 있는 위치를 불러왔어요."
        status = "succeeded"
    except Exception:
        summary, status = "조회하지 못했어요. 입력한 정보는 그대로예요.", "failed"
    saved = await main_flow.complete_chat_tool_call(
        session_id=sid,
        owner_user_id=user.user_id,
        tool_call_id=attempt["id"],
        payload={
            "status": status,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "output": {"activity_result": summary},
        },
    )
    response = _view(saved, False)
    response.overlay = overlay
    response.asset_id = context.get("asset_id")
    response.addresses = addresses
    return response
