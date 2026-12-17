"""Phase A 메인 흐름 (사전검토 세션/주소/도면/채팅) DB-backed 서비스.

CMP-609 skeleton 의 in-memory 저장소를 실 Phase A 테이블
(``sessions`` / ``session_addresses`` / ``floorplan_uploads`` /
``floorplan_candidates`` / ``chat_messages`` / ``chat_tool_calls``,
``supabase/migrations/20260604073000_0008_main_feature_phase_a.sql``) 로
영속화한 구현이다 (CMP-608 상당). DB write 는 ``services.leads`` 와 동일하게
``get_engine().begin()`` 경로를 쓴다.

구조:

- public 서비스 함수 (``create_session`` 등) 는 ownership/검증 로직을 담당하고,
  실제 SQL 은 ``_db_*`` seam 함수가 트랜잭션 단위로 소유한다. 테스트는
  ``test_leads_router`` 가 ``_insert_lead`` 를 monkeypatch 하는 패턴 그대로
  ``_db_*`` seam 을 stateful fake 로 대체한다 (``tests/_main_flow_db_fake.py``).
- 각 seam 의 반환 dict 는 Pydantic ``from_attributes=True`` response 모델이
  그대로 읽을 수 있도록 컬럼 이름 (``metadata`` 포함) 을 키로 쓴다.

비고:

- ``sessions.user_id`` 는 Supabase ``auth.users.id`` 다. 익명/비익명 모두
  자기 자신의 row 만 본다. 타인 세션은 404 (열거 누수 방지).
- DB row 에는 ``is_anonymous_owner`` 컬럼이 없다 — 익명 owner 여부는
  ``expires_at IS NOT NULL`` 로 표현된다 (익명 TTL 정책, board round-3 #1).
- migration 0008 의 client guard trigger 들은 ``current_role = 'authenticated'``
  에만 적용된다. 본 서비스는 backend 역할로 접속하므로 service-controlled
  컬럼 (status/expires_at/last_activity_at 등) 을 직접 관리한다.
- ``floorplan_candidates`` 는 ``(session_id, lookup_revision, floorplan_id)``
  와 ``(session_id, lookup_revision, rank)`` 이 unique 다. 같은 revision 안에
  중복 저장이 들어오면 409 로 막는다.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from ..config import get_settings
from ..db import get_engine
from ..errors import ZippinException
from ..logging import get_logger
from ..models import (
    AgentRun,
    ChatMessage,
    ChatToolCall,
    Floorplan,
    FloorplanAsset,
    FloorplanCandidate,
    FloorplanUpload,
    Session,
    SessionAddress,
    SessionStatusEvent,
)
from . import report_content, unit_address

_SESSIONS = Session.__table__
_SESSION_ADDRESSES = SessionAddress.__table__
_SESSION_STATUS_EVENTS = SessionStatusEvent.__table__
_FLOORPLANS = Floorplan.__table__
_FLOORPLAN_UPLOADS = FloorplanUpload.__table__
_FLOORPLAN_ASSETS = FloorplanAsset.__table__
_FLOORPLAN_CANDIDATES = FloorplanCandidate.__table__
_CHAT_MESSAGES = ChatMessage.__table__
_CHAT_TOOL_CALLS = ChatToolCall.__table__
_AGENT_RUNS = AgentRun.__table__

# completion_decision 처럼 None 자체가 유효한 값(결정 해제)인 필드의 "미지정"을
# 구분하기 위한 sentinel — set_session_decision 참조.
_UNSET: Any = object()

# 사전검토 세션 퍼널 단계 순서(0008 status check 의 진행 단계, 종료 상태 제외). status 는
# 이 순서로만 전진하며(forward-only) 뒤로 가지 않는다 — advance_session_status 가 강제한다.
STATUS_ORDER: tuple[str, ...] = (
    "draft",
    "address_ready",
    "floorplan_selected",
    "analyzing",
    "awaiting_overlay",
    "collecting_info",
    "ready_for_rule",
    "report_ready",
    "handoff",
)
_STATUS_RANK: dict[str, int] = {name: i for i, name in enumerate(STATUS_ORDER)}
_TERMINAL_STATUSES: frozenset[str] = frozenset({"expired", "deleted"})

_log = get_logger("zippin.main_flow")


def _now() -> datetime:
    return datetime.now(UTC)


def _not_found(message: str, code: str = "NOT_FOUND") -> ZippinException:
    return ZippinException(message, code=code, http_status=404)


def _conflict(message: str, code: str) -> ZippinException:
    return ZippinException(message, code=code, http_status=409)


def _unprocessable(message: str, code: str) -> ZippinException:
    return ZippinException(message, code=code, http_status=422)


def _touch_session_stmt(session_id: uuid.UUID) -> sa.Update:
    """세션 활동 timestamp 갱신 statement.

    updated_at trigger 는 authenticated role 전용이라 backend write 경로에서는
    서비스가 직접 ``updated_at`` 을 관리한다.
    """

    return (
        sa.update(_SESSIONS)
        .where(_SESSIONS.c.id == session_id)
        .values(last_activity_at=sa.func.now(), updated_at=sa.func.now())
    )


# ---------------------------------------------------------------------------
# DB seams — 각 함수가 트랜잭션 1개를 소유한다. 테스트 monkeypatch 지점
# (``tests/_main_flow_db_fake.py`` 가 같은 시그니처로 대체).
# ---------------------------------------------------------------------------


async def _db_insert_session(values: dict[str, Any]) -> dict[str, Any]:
    """`sessions` INSERT + 진입 이벤트(draft). id/created_at 등은 RETURNING 으로 회수.

    세션 생성 자체를 퍼널 진입(draft 도달)으로 기록해, 누적 퍼널의 모수(draft)가 전체
    세션이 되게 한다 — 이후 단계 이벤트는 advance_session_status 가 쌓는다.
    """

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.insert(_SESSIONS).values(**values).returning(*_SESSIONS.c)
            )
        ).one()
        await conn.execute(
            sa.insert(_SESSION_STATUS_EVENTS).values(
                session_id=row._mapping["id"],
                from_status=None,
                to_status="draft",
                reason="session_created",
            )
        )
    return dict(row._mapping)


async def _db_advance_session_status(
    session_id: uuid.UUID,
    target: str,
    *,
    reason: str | None,
    run_id: uuid.UUID | None,
    only_if_live_selection: bool = False,
    only_if_rule_eval: bool = False,
    only_if_selected_asset: Any = _UNSET,
) -> dict[str, Any] | None:
    """마일스톤 도달을 기록하고 status 를 forward-only 로 전이한다(단일 트랜잭션).

    두 관심사를 분리한다:
      - **이력**(session_status_events): target 마일스톤을 단계별 1회 기록한다(이미 같은
        to_status 이벤트가 있으면 생략). status 가 이미 더 높아도 기록한다 — 순서가
        뒤바뀐 마일스톤(도면 먼저 올리고 주소를 나중에 확정)도 퍼널에 잡히게(리뷰 지적).
      - **status(배지)**: target rank 가 현재보다 높을 때만 전진한다(뒤로 안 감).
    종료 상태(expired/deleted)면 아무것도 하지 않는다. reference-scope 등 트리거가 전이를
    거부하면 트랜잭션 전체가 롤백된다. 반환은 status 가 실제 전진했을 때만 갱신된 row, 아니면
    None(전진 안 함; 이벤트는 기록됐을 수 있음).

    ``only_if_live_selection`` 이면 **같은 트랜잭션에서** judgment_schema 를 다시 읽어
    살아 있는 선택이 없으면 이벤트·전진 모두 생략한다 — 선택 커밋과 이 지연된 전진
    사이에 재분석 프루닝이 그 선택을 걷어낸 경우, 빈 세션을 '선택 완료'로 전진시키지
    않는다(#advance-recheck-selection, reopen 의 only_if_no_selection 과 대칭 가드).

    ``only_if_rule_eval`` 이면 같은 트랜잭션에서 ``rule_eval_result`` 를 다시 읽어
    비어 있으면 생략한다 — verdict 쓰기와 이 지연된 report_ready 전진 사이에 재분석
    병합이 판정을 소거한 경우, 리포트 없는 세션이 report_ready 배지를 달지 않는다
    (#advance-recheck-verdict; GET /report 의 준비 기준 = rule_eval_result 존재).

    ``only_if_selected_asset`` 이 오면 같은 트랜잭션에서 ``selected_floorplan_asset_id``
    를 다시 읽어 다르면 이벤트·전진 모두 생략한다 — 분석이 도는 동안 도면이 교체된
    경우, 그 stale 분석의 전이가 교체 재개(floorplan_selected) 뒤에 도착해 새 도면의
    배지를 다시 밀어 올리지 않는다(#advance-recheck-asset, merge 지문과 대칭 가드).
    """

    target_rank = _STATUS_RANK[target]
    async with get_engine().begin() as conn:
        # 같은 세션의 동시 전이를 직렬화한다 — FOR UPDATE 로 행을 잠가, 두 트랜잭션이
        # 같은 현재 status 를 읽고 낮은 rank 로 덮어쓰거나 잘못된 forward 이벤트를 남기는
        # race 를 막는다(병행 주소확정/도면업로드, handoff 와 에이전트 전이 경합 등).
        row0 = (
            await conn.execute(
                sa.select(
                    _SESSIONS.c.status,
                    _SESSIONS.c.judgment_schema,
                    _SESSIONS.c.rule_eval_result,
                    _SESSIONS.c.selected_floorplan_asset_id,
                )
                .where(_SESSIONS.c.id == session_id)
                .with_for_update()
            )
        ).one_or_none()
        if row0 is None:
            return None
        current = row0.status
        if current in _TERMINAL_STATUSES:
            return None
        if only_if_live_selection and not _has_live_selection(row0.judgment_schema):
            return None
        if only_if_rule_eval and row0.rule_eval_result is None:
            return None
        if (
            only_if_selected_asset is not _UNSET
            and row0.selected_floorplan_asset_id != only_if_selected_asset
        ):
            return None

        # 마일스톤 이벤트 — 단계별 1회(중복 방지). status 전진 여부와 무관하게 기록한다.
        already = (
            await conn.execute(
                sa.select(_SESSION_STATUS_EVENTS.c.id)
                .where(
                    _SESSION_STATUS_EVENTS.c.session_id == session_id,
                    _SESSION_STATUS_EVENTS.c.to_status == target,
                )
                .limit(1)
            )
        ).first()
        if already is None:
            await conn.execute(
                sa.insert(_SESSION_STATUS_EVENTS).values(
                    session_id=session_id,
                    from_status=current,
                    to_status=target,
                    reason=reason,
                    run_id=run_id,
                )
            )

        # status(배지)는 forward-only — 더 높을 때만 전진.
        if _STATUS_RANK.get(current, -1) >= target_rank:
            return None
        row = (
            await conn.execute(
                sa.update(_SESSIONS)
                .where(_SESSIONS.c.id == session_id)
                .values(
                    status=target,
                    last_activity_at=sa.func.now(),
                    updated_at=sa.func.now(),
                )
                .returning(*_SESSIONS.c)
            )
        ).one()
    return dict(row._mapping)


async def advance_session_status(
    *,
    session_id: uuid.UUID,
    target: str,
    reason: str | None = None,
    run_id: uuid.UUID | None = None,
    only_if_live_selection: bool = False,
    only_if_rule_eval: bool = False,
    only_if_selected_asset: Any = _UNSET,
) -> dict[str, Any] | None:
    """도구/플로우 마일스톤에서 세션 status 를 한 단계 전진시킨다(best-effort, runtime-only).

    forward-only(뒤로 안 감) + 종료 상태 보호. 전이가 reference-scope 트리거에 막히거나
    (예: 주소/도면 없이 분석 단계 진입) 기타 오류가 나도 **사용자 플로우를 막지 않도록**
    예외를 삼키고 None 을 반환한다 — status 는 진행 상황의 투영일 뿐 정본 데이터가 아니다.
    실제 전이가 일어났으면 갱신된 세션 row 를 반환한다. ``only_if_live_selection`` 은
    전진 직전 같은 트랜잭션에서 살아 있는 선택을(#advance-recheck-selection),
    ``only_if_rule_eval`` 은 판정 존재를(#advance-recheck-verdict),
    ``only_if_selected_asset`` 은 선택 도면이 그대로인지를(#advance-recheck-asset)
    재확인한다.
    """

    if target not in _STATUS_RANK:
        raise ValueError(f"advance_session_status: 알 수 없는 상태 {target!r}.")
    try:
        return await _db_advance_session_status(
            session_id,
            target,
            reason=reason,
            run_id=run_id,
            only_if_live_selection=only_if_live_selection,
            only_if_rule_eval=only_if_rule_eval,
            only_if_selected_asset=only_if_selected_asset,
        )
    except Exception:  # noqa: BLE001 - 상태 전이 실패는 도구/플로우를 막지 않는다
        _log.warning(
            "session_status_advance_failed",
            session_id=str(session_id),
            target=target,
        )
        return None


def _has_live_selection(judgment_schema: Any) -> bool:
    """판단스키마에 비어 있지 않은 선택(selected_walls/windows)이 하나라도 있으면 True."""
    js = judgment_schema if isinstance(judgment_schema, dict) else {}
    return any(
        isinstance(js.get(key), list) and len(js[key]) > 0
        for key in ("selected_walls", "selected_windows")
    )


async def _db_regress_session_status(
    session_id: uuid.UUID,
    target: str,
    *,
    reason: str | None,
    only_if_no_selection: bool = False,
    clear_rule_eval: bool = False,
    only_if_selected_asset: Any = _UNSET,
) -> dict[str, Any] | None:
    """status 를 명시적으로 **뒤로** 되돌린다(재개 전용, 단일 트랜잭션).

    forward-only 는 배지의 기본 불변식이지만, 입력이 무효화되어 사용자가 이전 단계를
    **다시 해야 하는** 경우(예: 재분석이 오버레이 선택을 전부 무효화)는 전진 이력이
    현실과 어긋난다 — 이때만 이 경로로 되돌린다. 마일스톤 이벤트와 달리 재개 이벤트는
    매번 기록한다(반복 재개도 각각 의미 있는 이력). 종료 상태와 handoff(상담 전환 —
    사람 소유 단계)는 건드리지 않는다. 현재가 target 이하면 no-op(None).

    ``only_if_no_selection`` 이면 **같은 트랜잭션에서** 현재 judgment_schema 를 다시
    읽어, 살아 있는 선택이 하나라도 있으면 되돌리지 않는다 — 프루닝(빈 선택) 기록과
    재개 사이에 사용자의 새 선택 PATCH 가 끼어든 경우, 그 최신 선택을 배지 후퇴로
    덮어쓰지 않게 한다(#reopen-recheck-selection).

    ``clear_rule_eval`` 이면 되돌리는 **같은 트랜잭션에서** rule_eval_result 도 비운다 —
    병합(verdict 소거)과 이 재개 사이에 set_session_verdict 가 끼어들어 무효화된 선택
    기준의 판정을 다시 써 놓았을 수 있다(#reopen-clears-verdict). 오버레이를 다시
    골라야 하는 세션에서 GET /report 가 그 stale 판정을 제공하지 않게 한다.

    ``only_if_selected_asset`` 이 오면 같은 트랜잭션에서 ``selected_floorplan_asset_id``
    를 재확인해 다르면 되돌리지 않는다 — 교체 링크와 이 지연된 재개 사이에 **또 다른**
    교체·분석이 끼어든 경우, 그 최신 도면의 유효한 진행 배지를 옛 교체의 재개가
    후퇴시키지 않는다(#advance-recheck-asset 의 재개 쪽 대칭).
    """

    target_rank = _STATUS_RANK[target]
    async with get_engine().begin() as conn:
        row0 = (
            await conn.execute(
                sa.select(
                    _SESSIONS.c.status,
                    _SESSIONS.c.judgment_schema,
                    _SESSIONS.c.selected_floorplan_asset_id,
                )
                .where(_SESSIONS.c.id == session_id)
                .with_for_update()
            )
        ).one_or_none()
        if row0 is None:
            return None
        current = row0.status
        if current in _TERMINAL_STATUSES or current == "handoff":
            return None
        if _STATUS_RANK.get(current, -1) <= target_rank:
            return None
        if only_if_no_selection and _has_live_selection(row0.judgment_schema):
            return None
        if (
            only_if_selected_asset is not _UNSET
            and row0.selected_floorplan_asset_id != only_if_selected_asset
        ):
            return None
        await conn.execute(
            sa.insert(_SESSION_STATUS_EVENTS).values(
                session_id=session_id,
                from_status=current,
                to_status=target,
                reason=reason,
                run_id=None,
            )
        )
        values: dict[str, Any] = {"status": target}
        if clear_rule_eval:
            values["rule_eval_result"] = None
            values["rule_evaluated_at"] = None
        row = (
            await conn.execute(
                sa.update(_SESSIONS)
                .where(_SESSIONS.c.id == session_id)
                .values(
                    last_activity_at=sa.func.now(),
                    updated_at=sa.func.now(),
                    **values,
                )
                .returning(*_SESSIONS.c)
            )
        ).one()
    return dict(row._mapping)


async def reopen_session_status(
    *,
    session_id: uuid.UUID,
    target: str,
    reason: str | None = None,
    only_if_no_selection: bool = False,
    clear_rule_eval: bool = False,
    only_if_selected_asset: Any = _UNSET,
) -> dict[str, Any] | None:
    """세션 status 를 이전 단계로 재개한다(best-effort, runtime-only).

    advance_session_status 의 역방향 쌍 — 입력 무효화로 사용자가 이전 단계를 다시
    수행해야 할 때만 쓴다(#selection-invalidation-reopen). 실패는 삼킨다(status 는
    진행 상황의 투영일 뿐 정본 데이터가 아니다). ``only_if_no_selection`` 은 되돌리기
    직전 같은 트랜잭션에서 선택이 여전히 비어 있는지 재확인하고(동시 PATCH 방어),
    ``clear_rule_eval`` 은 같은 트랜잭션에서 stale 판정도 함께 비우며
    (#reopen-clears-verdict), ``only_if_selected_asset`` 은 선택 도면이 그대로일
    때만 되돌린다(#advance-recheck-asset 의 재개 쪽 대칭).
    """

    if target not in _STATUS_RANK:
        raise ValueError(f"reopen_session_status: 알 수 없는 상태 {target!r}.")
    try:
        return await _db_regress_session_status(
            session_id,
            target,
            reason=reason,
            only_if_no_selection=only_if_no_selection,
            clear_rule_eval=clear_rule_eval,
            only_if_selected_asset=only_if_selected_asset,
        )
    except Exception:  # noqa: BLE001 - 상태 재개 실패는 플로우를 막지 않는다
        _log.warning(
            "session_status_reopen_failed",
            session_id=str(session_id),
            target=target,
        )
        return None


def retired_work_plan(key: Any) -> bool:
    # Older Work JPEGs did not prove the source kind, and include generated
    # layouts. Never sign, analyse or present a verdict based on one of them.
    return (
        isinstance(key, str) and "/work/" in key and not key.endswith(".as-built.jpg")
    )


def _session_read() -> sa.Select:
    return sa.select(
        _SESSIONS,
        _FLOORPLAN_ASSETS.c.object_key.label("_selected_key"),
        _FLOORPLAN_ASSETS.c.width_px.label("_selected_width"),
        _FLOORPLAN_ASSETS.c.height_px.label("_selected_height"),
    ).outerjoin(
        _FLOORPLAN_ASSETS,
        _FLOORPLAN_ASSETS.c.id == _SESSIONS.c.selected_floorplan_asset_id,
    )


def _visible_session(row: dict[str, Any]) -> dict[str, Any]:
    # A read never edits a customer's historical session. A new, explicitly
    # confirmed drawing can replace the retired asset under the usual lock.
    key = row.pop("_selected_key", None)
    row["work_attached"] = (
        isinstance(key, str) and "/work/" in key and not retired_work_plan(key)
    )
    # Read the coordinate frame in the same snapshot as the selected asset.
    # Without it the client must not scale a saved wall to its bounding box.
    width = row.pop("_selected_width", None)
    height = row.pop("_selected_height", None)
    if row["work_attached"] and all(type(n) is int and n > 0 for n in (width, height)):
        row["work_plan_size"] = (width, height)
    if retired_work_plan(key):
        if row["status"] not in (*_TERMINAL_STATUSES, "handoff"):
            row["status"] = "address_ready" if row.get("address_id") else "draft"
        row.update(
            selected_floorplan_asset_id=None,
            floorplan_needs_refresh=True,
            rule_eval_result=None,
            rule_evaluated_at=None,
            completion_decision=None,
            judgment_schema={
                k: v
                for k, v in (row.get("judgment_schema") or {}).items()
                if k not in _FLOORPLAN_ANALYSIS_KEYS and k != "judgment_values"
            },
        )
    return row


async def _db_select_session(session_id: uuid.UUID) -> dict[str, Any] | None:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(_session_read().where(_SESSIONS.c.id == session_id))
        ).one_or_none()
    return _visible_session(dict(row._mapping)) if row is not None else None


async def _db_clear_session_expiry(session_id: uuid.UUID) -> dict[str, Any]:
    """익명 owner 세션의 permanent 승격 — ``expires_at`` 해제 (board P2-5)."""

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.update(_SESSIONS)
                .where(_SESSIONS.c.id == session_id)
                .values(expires_at=None, updated_at=sa.func.now())
                .returning(*_SESSIONS.c)
            )
        ).one()
    return dict(row._mapping)


async def _db_select_session_address(
    session_id: uuid.UUID,
) -> dict[str, Any] | None:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.select(_SESSION_ADDRESSES).where(
                    _SESSION_ADDRESSES.c.session_id == session_id
                )
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


def unit_location_changed(old: dict[str, Any], new: dict[str, Any]) -> bool:
    if unit_address.dong_absent(old) != unit_address.dong_absent(new):
        return True
    if any(
        old.get(k) and old[k] != new.get(k)
        for k in (
            "road_address",
            "jibun_address",
            "apartment_name",
        )
    ):
        return True
    if old.get("building_dong") and (
        unit_address.dong_number(old["building_dong"])
        != unit_address.dong_number(new.get("building_dong"))
    ):
        return True
    if old.get("unit_ho"):
        return unit_address.unit_number(old["unit_ho"]) != unit_address.unit_number(
            new.get("unit_ho")
        )
    return bool(
        unit_address.line(old) and unit_address.line(old) != unit_address.line(new)
    )


async def _db_upsert_session_address(
    address_values: dict[str, Any],
    *,
    session_id: uuid.UUID,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """`session_addresses` upsert + 세션 pointer/status 전이 (단일 트랜잭션).

    ``session_addresses.session_id`` 가 unique 이므로 ``ON CONFLICT`` 로
    1 session = 1 address 를 보장한다. conflict 경로에서는 id/created_at/
    normalized_at 을 보존한다 (set 절에 포함하지 않음). migration 0008 의
    ``trg_sessions_reference_scope`` 가 ``sessions.address_id`` 의 동일-세션
    참조를 검증하므로 address row 를 먼저 쓰고 session 을 갱신한다.
    """

    insert_stmt = pg_insert(_SESSION_ADDRESSES).values(**address_values)
    update_set = {
        key: insert_stmt.excluded[key]
        for key in address_values
        if key not in ("session_id", "user_id")
    }
    async with get_engine().begin() as conn:
        # Keep the lock order identical to Work selection (address, session).
        prior = (
            (
                await conn.execute(
                    sa.select(_SESSION_ADDRESSES)
                    .where(_SESSION_ADDRESSES.c.session_id == session_id)
                    .with_for_update()
                )
            )
            .mappings()
            .one_or_none()
        )
        if expected_revision is not None:
            from .work_floorplans import address_revision

            if prior is None or address_revision(dict(prior)) != expected_revision:
                raise stale_work_floorplan()
        row = (
            await conn.execute(
                insert_stmt.on_conflict_do_update(
                    index_elements=[_SESSION_ADDRESSES.c.session_id],
                    set_=update_set,
                ).returning(*_SESSION_ADDRESSES.c)
            )
        ).one()
        # A different home must not inherit the old approved drawing or its
        # wall selections. Keep the historical asset, as for direct replacement.
        changes: dict[str, Any] = {}
        moved = prior is not None and unit_location_changed(dict(prior), address_values)
        register_changed = prior is not None and (
            report_content.address_fingerprint(dict(prior))
            != report_content.address_fingerprint(address_values)
        )
        if moved or register_changed:
            selected = (
                await conn.execute(
                    sa.select(
                        _SESSIONS.c.judgment_schema,
                        _SESSIONS.c.status,
                        _FLOORPLAN_ASSETS.c.object_key,
                    )
                    .select_from(
                        _SESSIONS.outerjoin(
                            _FLOORPLAN_ASSETS,
                            _FLOORPLAN_ASSETS.c.id
                            == _SESSIONS.c.selected_floorplan_asset_id,
                        )
                    )
                    .where(_SESSIONS.c.id == session_id)
                    .with_for_update(of=_SESSIONS)
                )
            ).one()
            schema = dict(selected.judgment_schema or {})
            if register_changed:
                # A → B → A must not resurrect a pending reservation or an old issue.
                schema.pop("register_request", None)
                schema.pop("register_supplement", None)
                changes["judgment_schema"] = schema
            if moved and (selected.object_key or "").startswith(
                f"{address_values['user_id']}/{session_id}/work/"
            ):
                changes["selected_floorplan_asset_id"] = None
                changes["judgment_schema"] = {
                    k: v
                    for k, v in schema.items()
                    if k not in _FLOORPLAN_ANALYSIS_KEYS and k != "judgment_values"
                }
                if (
                    selected.status not in _TERMINAL_STATUSES
                    and selected.status != "handoff"
                ):
                    changes["status"] = "address_ready"
                    await conn.execute(
                        sa.insert(_SESSION_STATUS_EVENTS).values(
                            session_id=session_id,
                            from_status=selected.status,
                            to_status="address_ready",
                            reason="work_address_changed",
                        )
                    )
        await conn.execute(
            sa.update(_SESSIONS)
            .where(_SESSIONS.c.id == session_id)
            .values(
                address_id=row._mapping["id"],
                last_activity_at=sa.func.now(),
                updated_at=sa.func.now(),
                **changes,
            )
        )
    return dict(row._mapping)


async def _db_insert_floorplan_upload(
    values: dict[str, Any], *, session_id: uuid.UUID
) -> dict[str, Any]:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.insert(_FLOORPLAN_UPLOADS)
                .values(**values)
                .returning(*_FLOORPLAN_UPLOADS.c)
            )
        ).one()
        await conn.execute(_touch_session_stmt(session_id))
    return dict(row._mapping)


async def _db_select_candidate_revision_keys(
    session_id: uuid.UUID, lookup_revision: int
) -> tuple[set[uuid.UUID], set[int]]:
    """같은 revision 에 이미 저장된 (floorplan_id, rank) 집합 — 사전 충돌 검사용."""

    async with get_engine().begin() as conn:
        rows = (
            await conn.execute(
                sa.select(
                    _FLOORPLAN_CANDIDATES.c.floorplan_id,
                    _FLOORPLAN_CANDIDATES.c.rank,
                ).where(
                    _FLOORPLAN_CANDIDATES.c.session_id == session_id,
                    _FLOORPLAN_CANDIDATES.c.lookup_revision == lookup_revision,
                )
            )
        ).all()
    floorplan_ids = {row.floorplan_id for row in rows if row.floorplan_id is not None}
    ranks = {row.rank for row in rows}
    return floorplan_ids, ranks


async def _db_insert_floorplan_candidates(
    rows: list[dict[str, Any]], *, session_id: uuid.UUID
) -> list[dict[str, Any]]:
    """후보 batch INSERT — 단일 트랜잭션이라 partial-save 가 남지 않는다.

    사전 검사를 통과해도 동시 호출이 같은 unique key 를 먼저 점유할 수 있다 —
    DB unique constraint 위반은 같은 409 (REVISION_CONFLICT) 로 매핑하고
    트랜잭션 전체가 롤백된다.
    """

    saved: list[dict[str, Any]] = []
    try:
        async with get_engine().begin() as conn:
            for values in rows:
                row = (
                    await conn.execute(
                        sa.insert(_FLOORPLAN_CANDIDATES)
                        .values(**values)
                        .returning(*_FLOORPLAN_CANDIDATES.c)
                    )
                ).one()
                saved.append(dict(row._mapping))
            await conn.execute(_touch_session_stmt(session_id))
    except IntegrityError as exc:
        raise _conflict(
            "Candidate already exists for this revision.",
            code="FLOORPLAN_CANDIDATE_REVISION_CONFLICT",
        ) from exc
    return saved


async def _db_insert_chat_message(
    values: dict[str, Any], *, session_id: uuid.UUID
) -> dict[str, Any]:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.insert(_CHAT_MESSAGES).values(**values).returning(*_CHAT_MESSAGES.c)
            )
        ).one()
        await conn.execute(_touch_session_stmt(session_id))
    return dict(row._mapping)


async def _db_select_chat_message(
    message_id: uuid.UUID,
) -> dict[str, Any] | None:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.select(_CHAT_MESSAGES).where(_CHAT_MESSAGES.c.id == message_id)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_select_chat_tool_call(
    tool_call_id: uuid.UUID,
) -> dict[str, Any] | None:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.select(_CHAT_TOOL_CALLS).where(_CHAT_TOOL_CALLS.c.id == tool_call_id)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_insert_chat_tool_call(
    values: dict[str, Any], *, session_id: uuid.UUID
) -> dict[str, Any]:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.insert(_CHAT_TOOL_CALLS)
                .values(**values)
                .returning(*_CHAT_TOOL_CALLS.c)
            )
        ).one()
        await conn.execute(_touch_session_stmt(session_id))
    return dict(row._mapping)


async def _db_complete_chat_tool_call(
    tool_call_id: uuid.UUID,
    values: dict[str, Any],
    *,
    session_id: uuid.UUID,
) -> dict[str, Any] | None:
    """tool call 완료 UPDATE — ``status='started'`` guard 로 이중 완료를 차단.

    동시 완료 race 에서 진 쪽은 row 를 얻지 못하고 None 을 받는다 (호출자가
    409 로 매핑).
    """

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.update(_CHAT_TOOL_CALLS)
                .where(
                    _CHAT_TOOL_CALLS.c.id == tool_call_id,
                    _CHAT_TOOL_CALLS.c.status == "started",
                )
                .values(completed_at=sa.func.now(), **values)
                .returning(*_CHAT_TOOL_CALLS.c)
            )
        ).one_or_none()
        if row is None:
            return None
        await conn.execute(_touch_session_stmt(session_id))
    return dict(row._mapping)


# ---------------------------------------------------------------------------
# agent projection seams (CMP-DIRECT) — 에이전트 런타임이 astream 이벤트를
# chat_messages / chat_tool_calls 로 투영할 때의 lc_* idempotency 조회 + 세션
# 결정 전이 + agent_runs 라이프사이클. 모두 internal/runtime-only.
# ---------------------------------------------------------------------------


async def _db_select_chat_message_by_lc_id(
    session_id: uuid.UUID, lc_message_id: str
) -> dict[str, Any] | None:
    """같은 세션에서 ``metadata->>'lc_message_id'`` 로 기존 투영 메시지 조회."""

    # Table.c 는 컬럼 *이름*("metadata")으로 키된다 — ORM 속성명(metadata_)이 아니다.
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.select(_CHAT_MESSAGES).where(
                    _CHAT_MESSAGES.c.session_id == session_id,
                    _CHAT_MESSAGES.c["metadata"]["lc_message_id"].astext
                    == lc_message_id,
                )
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_select_chat_tool_call_by_lc_id(
    session_id: uuid.UUID, lc_tool_call_id: str
) -> dict[str, Any] | None:
    """같은 세션에서 ``metadata->>'lc_tool_call_id'`` 로 기존 투영 툴콜 조회."""

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.select(_CHAT_TOOL_CALLS).where(
                    _CHAT_TOOL_CALLS.c.session_id == session_id,
                    _CHAT_TOOL_CALLS.c["metadata"]["lc_tool_call_id"].astext
                    == lc_tool_call_id,
                )
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_update_session_fields(
    session_id: uuid.UUID, values: dict[str, Any]
) -> dict[str, Any] | None:
    """세션 service-controlled 필드(status/completion_decision) UPDATE.

    migration 0008 의 reference-scope trigger 가 항상(role 무관) 적용되므로
    분석 단계로의 전이는 주소/도면 선택 선행을 요구한다 — 위반 시 DB 가 raise 하고
    런너가 런을 failed 로 마감한다.
    """

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.update(_SESSIONS)
                .where(_SESSIONS.c.id == session_id)
                .values(
                    last_activity_at=sa.func.now(),
                    updated_at=sa.func.now(),
                    **values,
                )
                .returning(*_SESSIONS.c)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


# 도면 교체 시 함께 무효화하는 judgment_schema 의 분석 산출 키. 전부 '이전 asset 의
# 도면'을 설명하는 값이라 새 asset 이 붙는 순간 의미가 깨진다(#floorplan-replace-reset).
# 사용자 답(judgment_values)·주소/대장 유래(building_info, register_supplement)는
# 도면과 무관하므로 보존한다.
_FLOORPLAN_ANALYSIS_KEYS: tuple[str, ...] = (
    "wall_objects",
    "space_objects",
    "window_objects",
    "vlm_supplement",
    "selected_walls",
    "selected_windows",
)


async def _db_insert_and_link_floorplan_asset(
    session_id: uuid.UUID,
    asset_values: dict[str, Any],
    *,
    expected_work_address: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """asset INSERT 와 세션 링크(+교체 리셋·배지 재개)를 **한 행잠금 트랜잭션**으로
    수행한다(#atomic-asset-link, #atomic-replace-reopen).

    insert 와 링크를 별개 트랜잭션으로 나누면, insert 커밋 뒤 링크 전에 요청이 죽는
    경우(취소/오류) 링크된 적 없는 고아 asset row 가 남는다 — 그러면 '세션의 asset
    row 2개째 = 교체'라는 floorplan_replaced 파생(#legacy-judgment-freshness)이 고아
    + 첫 실링크를 교체로 오판해 스탬프 없는 결과 카드의 상담 CTA 를 영구히 잠근다.
    원자화로 '모든 asset row 는 생성 시점에 링크됐다' 불변식을 세운다(링크 실패는
    insert 도 함께 롤백). 세션 행잠금을 **먼저** 잡고 insert 한다 — insert 의 FK
    KEY SHARE 를 먼저 잡으면 동시 업로드 둘이 서로의 FOR UPDATE 승격을 기다리는
    교착이 된다(#lock-then-insert).

    교체(replaced) 시 이전 분석 산출 제거(#floorplan-replace-reset)와 배지 재개
    (floorplan_selected)도 같은 트랜잭션이다 — 재개를 별도 호출로 미루면 링크 커밋과
    재개 사이 창에서 새 asset 의 분석 완료가 전진시킨 유효 배지를 지연된 재개가
    후퇴시킬 수 있다. 재개 규칙은 _db_regress_session_status 와 동일(종료/handoff
    불변, 현재가 target 이하면 no-op, 재개 이벤트는 매번 기록). verdict/
    completion_decision 무효화는 0016 트리거가 처리하므로 중복하지 않는다.

    반환은 (asset_row, replaced). 세션이 없으면(호출 직전 소유 검증과 이 트랜잭션
    사이에 삭제) 404 — asset insert 없이 전체 롤백.
    """

    async with get_engine().begin() as conn:
        if expected_work_address is not None:
            # 주소 upsert와 같은 잠금 순서. address_id는 수정 시에도 그대로다.
            address = (
                (
                    await conn.execute(
                        sa.select(_SESSION_ADDRESSES)
                        .where(_SESSION_ADDRESSES.c.session_id == session_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .one_or_none()
            )
            if address is None or any(
                address[k] != v for k, v in expected_work_address.items()
            ):
                raise stale_work_floorplan()
        row0 = (
            await conn.execute(
                sa.select(
                    _SESSIONS.c.selected_floorplan_asset_id,
                    _SESSIONS.c.judgment_schema,
                    _SESSIONS.c.status,
                    _SESSIONS.c.user_id,
                    _SESSIONS.c.expires_at,
                    sa.select(_FLOORPLAN_ASSETS.c.object_key)
                    .where(
                        _FLOORPLAN_ASSETS.c.id
                        == _SESSIONS.c.selected_floorplan_asset_id
                    )
                    .correlate(_SESSIONS)
                    .scalar_subquery()
                    .label("selected_key"),
                )
                .where(_SESSIONS.c.id == session_id)
                .with_for_update()
            )
        ).one_or_none()
        if row0 is None:
            raise _not_found("Session not found.", code="SESSION_NOT_FOUND")
        if expected_work_address is not None and (
            (
                row0.selected_floorplan_asset_id is not None
                and not retired_work_plan(row0.selected_key)
            )
            or row0.status in _TERMINAL_STATUSES
            or row0.user_id != asset_values["owner_user_id"]
            or (row0.expires_at and row0.expires_at <= datetime.now(UTC))
        ):
            raise stale_work_floorplan()
        asset_row = (
            await conn.execute(
                sa.insert(_FLOORPLAN_ASSETS)
                .values(**asset_values)
                .returning(*_FLOORPLAN_ASSETS.c)
            )
        ).one()
        asset = dict(asset_row._mapping)
        # 직접 업로드 asset 이 곧 세션의 도면 소스다 — 다른 소스 포인터(카탈로그
        # selected_floorplan_id / 업로드 메타 selected_floorplan_upload_id)는 함께
        # 비워 단일 소스 불변식을 지킨다(#single-floorplan-source). 현재는 이 포인터들을
        # 쓰는 흐름이 없어 no-op 이지만, 카탈로그 선택 흐름이 생겨도 직접 업로드가
        # 이전 소스의 분석·선택을 물려받는 구멍이 열리지 않는다.
        values: dict[str, Any] = {
            "selected_floorplan_asset_id": asset["id"],
            "selected_floorplan_id": None,
            "selected_floorplan_upload_id": None,
        }
        prior = row0.selected_floorplan_asset_id
        replaced = prior is not None and prior != asset["id"]
        if replaced:
            js = row0.judgment_schema if isinstance(row0.judgment_schema, dict) else {}
            reset = {k: v for k, v in js.items() if k not in _FLOORPLAN_ANALYSIS_KEYS}
            if retired_work_plan(row0.selected_key):
                reset.pop("judgment_values", None)
            if reset != js:
                values["judgment_schema"] = reset
            current = row0.status
            if (
                current not in _TERMINAL_STATUSES
                and current != "handoff"
                and _STATUS_RANK.get(current, -1) > _STATUS_RANK["floorplan_selected"]
            ):
                values["status"] = "floorplan_selected"
                await conn.execute(
                    sa.insert(_SESSION_STATUS_EVENTS).values(
                        session_id=session_id,
                        from_status=current,
                        to_status="floorplan_selected",
                        reason="floorplan_replaced",
                        run_id=None,
                    )
                )
        await conn.execute(
            sa.update(_SESSIONS)
            .where(_SESSIONS.c.id == session_id)
            .values(
                last_activity_at=sa.func.now(),
                updated_at=sa.func.now(),
                **values,
            )
        )
    return asset, replaced


async def _db_insert_agent_run(values: dict[str, Any]) -> dict[str, Any] | None:
    """`agent_runs` INSERT(멱등). 같은 ``id`` 가 이미 있으면 ON CONFLICT DO NOTHING 으로
    None 을 반환한다 — 라우터가 헤더 노출 전에 만든 placeholder 나 이른 ``/interrupt``
    가 만든 취소 row 위로 generator 가 다시 create 해도 충돌하지 않게(#early-interrupt-
    race). 활성 런 1개 부분 유니크 위반(IntegrityError)은 호출자(``create_agent_run``)가
    409 로 매핑한다 — seam 이 fake 로 교체돼도 매핑이 유지되도록 public 함수에 둔다.
    """

    stmt = (
        pg_insert(_AGENT_RUNS)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(*_AGENT_RUNS.c)
    )
    async with get_engine().begin() as conn:
        row = (await conn.execute(stmt)).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_last_agent_model(session_id: uuid.UUID) -> str | None:
    """이미 시작한 대화의 모델을 유지한다. 스트림 시작 전 취소한 런은 제외한다."""
    async with get_engine().begin() as conn:
        return await conn.scalar(
            sa.select(_AGENT_RUNS.c.model)
            .where(
                _AGENT_RUNS.c.session_id == session_id,
                _AGENT_RUNS.c.started_at.is_not(None),
            )
            .order_by(_AGENT_RUNS.c.created_at.desc())
            .limit(1)
        )


async def _db_select_agent_run(run_id: uuid.UUID) -> dict[str, Any] | None:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(sa.select(_AGENT_RUNS).where(_AGENT_RUNS.c.id == run_id))
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_update_agent_run(
    run_id: uuid.UUID, values: dict[str, Any]
) -> dict[str, Any] | None:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.update(_AGENT_RUNS)
                .where(_AGENT_RUNS.c.id == run_id)
                .values(updated_at=sa.func.now(), **values)
                .returning(*_AGENT_RUNS.c)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


_ACTIVE_RUN_STATUSES: tuple[str, ...] = (
    "pending",
    "running",
    "awaiting_input",
    "interrupted",
)


async def _db_select_active_agent_run(
    session_id: uuid.UUID,
) -> dict[str, Any] | None:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.select(_AGENT_RUNS)
                .where(
                    _AGENT_RUNS.c.session_id == session_id,
                    _AGENT_RUNS.c.status.in_(_ACTIVE_RUN_STATUSES),
                )
                .order_by(_AGENT_RUNS.c.created_at.desc())
                .limit(1)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_mark_agent_run_running(
    run_id: uuid.UUID,
) -> dict[str, Any] | None:
    """pending → running 조건부 전이(+started_at). 아니면 None."""

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.update(_AGENT_RUNS)
                .where(
                    _AGENT_RUNS.c.id == run_id,
                    _AGENT_RUNS.c.status == "pending",
                )
                .values(
                    status="running",
                    started_at=sa.func.now(),
                    updated_at=sa.func.now(),
                )
                .returning(*_AGENT_RUNS.c)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_cancel_agent_run(run_id: uuid.UUID) -> dict[str, Any] | None:
    """비-terminal 런만 원자적으로 cancelled 로 전이.

    status read 이후 런이 자연 종료되는 race 에서, 무조건 UPDATE 가 terminal
    succeeded/failed 를 cancelled 로 덮어쓰는 것을 막는다 — 조건부라 no-op 이면 None.
    """

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.update(_AGENT_RUNS)
                .where(
                    _AGENT_RUNS.c.id == run_id,
                    _AGENT_RUNS.c.status.not_in(["succeeded", "failed", "cancelled"]),
                )
                .values(
                    status="cancelled",
                    finished_at=sa.func.now(),
                    updated_at=sa.func.now(),
                )
                .returning(*_AGENT_RUNS.c)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_finalize_agent_run(
    run_id: uuid.UUID, status: str
) -> dict[str, Any] | None:
    """비-terminal 런만 주어진 terminal status 로 마감(+finished_at). 조건부.

    finalize read 이후 마감 write 직전에 /interrupt 가 cancelled 로 바꾼 race 에서,
    무조건 write 가 그 cancelled 를 succeeded/failed 로 덮어쓰는 것을 막는다 —
    no-op 이면 None(호출자가 실제 terminal 을 다시 읽는다).
    """

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.update(_AGENT_RUNS)
                .where(
                    _AGENT_RUNS.c.id == run_id,
                    _AGENT_RUNS.c.status.not_in(["succeeded", "failed", "cancelled"]),
                )
                .values(
                    status=status,
                    finished_at=sa.func.now(),
                    updated_at=sa.func.now(),
                )
                .returning(*_AGENT_RUNS.c)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


async def _db_claim_resumable_agent_run(
    run_id: uuid.UUID,
) -> dict[str, Any] | None:
    """resumable(awaiting_input/interrupted) 런을 원자적으로 running 으로 전이.

    조건부 UPDATE 라 동시 resume(두 탭/재시도/더블서브밋) 중 단 하나만 성공한다 —
    진 쪽은 None 을 받아 409 로 매핑된다. 같은 row 라 활성-런 유니크는 못 막는다.
    """

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.update(_AGENT_RUNS)
                .where(
                    _AGENT_RUNS.c.id == run_id,
                    _AGENT_RUNS.c.status.in_(["awaiting_input", "interrupted"]),
                )
                .values(
                    status="running",
                    started_at=sa.func.now(),
                    updated_at=sa.func.now(),
                    # 이전 마감의 stale terminal 메타를 지운다 — running 인데 finished_at
                    # 이 남아 lifecycle 소비자가 "이미 끝남"으로 오해하지 않게.
                    finished_at=None,
                    error_code=None,
                    error_message=None,
                )
                .returning(*_AGENT_RUNS.c)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


# ---------------------------------------------------------------------------
# ownership helpers
# ---------------------------------------------------------------------------


async def _resolve_owner_session(
    session_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool,
) -> dict[str, Any]:
    """Owner-gated session lookup + identity-link conversion side effect.

    타인 세션 또는 부재 세션은 동일하게 404 (열거 누수 방지).

    Supabase ``linkIdentity()`` 는 같은 ``auth.users.id`` 를 permanent user 로
    승격한다. DB 에는 ``is_anonymous_owner`` 컬럼이 없으므로 "익명 owner" 는
    ``expires_at IS NOT NULL`` 로 판별한다 — 같은 owner UUID 가 non-anonymous
    token 으로 다시 접근하면 ``expires_at`` 을 해제해 가입 완료 사용자의
    사전검토 artifact 가 익명 TTL cleanup 으로 삭제되지 않게 한다 (board P2-5).
    """

    row = await _db_select_session(session_id)
    if row is None or row["user_id"] != owner_user_id:
        raise _not_found("Session not found.", code="SESSION_NOT_FOUND")
    if not owner_is_anonymous and row["expires_at"] is not None:
        await _db_clear_session_expiry(session_id)
        row["expires_at"] = None
    return row


# ---------------------------------------------------------------------------
# sessions / session_addresses
# ---------------------------------------------------------------------------


async def create_session(
    *,
    user_id: uuid.UUID,
    is_anonymous_owner: bool,
    judgment_schema_version: str | None,
) -> dict[str, Any]:
    """`sessions` row 생성. 익명 owner 도 허용된다.

    익명 owner 가 만든 사전검토 세션은 retention 정책 (``ANON_SESSION_TTL_DAYS``)
    에 따라 ``expires_at`` 가 설정된다. permanent user 는 별도 expiry policy 가
    있을 때까지 ``expires_at = None`` 으로 둔다. cleanup cron 은 Phase D 에서
    이 컬럼을 기준으로 만료 익명 세션을 정리한다.
    """

    settings = get_settings()
    expires_at: datetime | None = None
    if is_anonymous_owner:
        expires_at = _now() + timedelta(days=settings.anon_session_ttl_days)
    return await _db_insert_session(
        {
            "user_id": user_id,
            "judgment_schema_version": judgment_schema_version,
            "expires_at": expires_at,
        }
    )


async def get_owned_session(
    session_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
) -> dict[str, Any]:
    """Owner 가 본인인 session row 만 반환. 아니면 404 (열거 누수 방지).

    같은 user_id 가 non-anonymous token 으로 다시 GET 하면 anon-conversion
    side-effect 가 한 번 발생한다 (``_resolve_owner_session`` 참조).
    """

    return await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )


async def _db_count_session_floorplan_assets(session_id: uuid.UUID) -> int:
    async with get_engine().begin() as conn:
        count = (
            await conn.execute(
                sa.select(sa.func.count())
                .select_from(_FLOORPLAN_ASSETS)
                .where(_FLOORPLAN_ASSETS.c.session_id == session_id)
            )
        ).scalar()
    return int(count or 0)


async def get_owned_session_view(
    session_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
) -> dict[str, Any]:
    """``GET /sessions/{id}`` 응답용 — 소유 세션 row 에 표시 파생 필드를 붙인다.

    ``floorplan_replaced``(#legacy-judgment-freshness): asset row 는 업로드마다 쌓이고
    교체는 삭제 없는 대체라(#floorplan-replace-reset), 두 번째 row 부터가 곧 교체 이력
    이다 — 모든 asset row 는 생성 시점에 세션에 링크되므로(#atomic-asset-link, 링크
    실패 시 insert 도 롤백) 링크된 적 없는 고아 row 가 count 를 부풀리지 않는다.
    has_report/분석 키와 달리 새 도면의 재검토가 완료돼도 **되돌아가지 않는 단조
    신호**라, 스탬프 없는 레거시 결과 카드의 상담 CTA 가 이 값으로 신선도를 가른다.
    runner 등 내부 경로는 count 비용 없는 ``get_owned_session`` 을 그대로 쓴다.
    """

    row = await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    count = await _db_count_session_floorplan_assets(session_id)
    address = await _db_select_session_address(session_id)
    view = {
        **row,
        "address": address,
        "floorplan_replaced": count >= 2 or bool(row.get("floorplan_needs_refresh")),
    }
    view["work_enabled"] = get_settings().work_floorplan_enabled
    view["work_can_search"] = bool(address and unit_address.can_search(address))
    if (
        address
        and unit_address.has_address(address)
        and (view["work_enabled"] or row.get("selected_floorplan_asset_id"))
    ):
        from .work_floorplans import address_revision

        view["work_detail_revision"] = address_revision(address)
    return view


async def get_session_address(session_id: uuid.UUID) -> dict[str, Any] | None:
    """세션 주소 row 를 반환(없으면 None). 에이전트 세션 컨텍스트 스냅샷용 — 호출자가
    이미 owner-gated 세션을 들고 있으므로 추가 소유권 검사는 하지 않는다."""

    return await _db_select_session_address(session_id)


async def get_session_verdict(session_id: uuid.UUID) -> dict[str, Any] | None:
    """세션에 영속된 ``rule_eval_result``(룰엔진 판정)를 반환(없으면 None). 내부용 —
    emit_judgment_summary 가 최종 판정이 룰엔진 backing 인지 확인할 때 쓴다."""

    row = await _db_select_session(session_id)
    rev = row.get("rule_eval_result") if isinstance(row, dict) else None
    return rev if isinstance(rev, dict) else None


async def get_session_judgment_schema(session_id: uuid.UUID) -> dict[str, Any]:
    """세션의 공통 판단 스키마(JSONB)를 반환(없으면 빈 dict). 내부용 — evaluate_rules 가
    selected_walls/wall_objects 에서 wall_type 을 유도할 때 쓴다."""

    row = await _db_select_session(session_id)
    js = row.get("judgment_schema") if isinstance(row, dict) else None
    return js if isinstance(js, dict) else {}


async def is_work_floorplan(session_id: uuid.UUID) -> bool:
    """Source of the selected asset, for internal tools that already own the session."""
    row = await _db_select_session(session_id)
    return bool(row and row.get("work_attached"))


async def _db_search_floorplan_catalog(
    *, apartment_name: str, building_dong: str | None, limit: int
) -> list[dict[str, Any]]:
    async with get_engine().begin() as conn:
        stmt = sa.select(_FLOORPLANS).where(
            _FLOORPLANS.c.visibility == "public_catalog",
            _FLOORPLANS.c.quality_status == "verified",
            _FLOORPLANS.c.apartment_name.ilike(f"%{apartment_name}%"),
        )
        if building_dong:
            stmt = stmt.where(_FLOORPLANS.c.building_dong == building_dong)
        stmt = stmt.order_by(_FLOORPLANS.c.updated_at.desc()).limit(limit)
        rows = (await conn.execute(stmt)).all()
    return [dict(r._mapping) for r in rows]


async def search_floorplan_catalog(
    *,
    apartment_name: str | None,
    building_dong: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """내부 보유 도면 카탈로그(``floorplans``)에서 아파트명으로 후보를 검색한다(INPUT-
    lookupFloorplanCandidates). 공개·검증된(catalog/verified) 행만 반환한다. 아파트명이
    없으면 검색하지 않는다(빈 목록)."""

    if not apartment_name or not apartment_name.strip():
        return []
    return await _db_search_floorplan_catalog(
        apartment_name=apartment_name.strip(),
        building_dong=building_dong,
        limit=limit,
    )


def _selectable_selection_ids(js: dict[str, Any]) -> tuple[set[Any], set[Any]]:
    """판단스키마의 (선택 가능 벽 id, 창호 id) — 벽은 LOAD_BEARING 제외."""

    walls = js.get("wall_objects")
    windows = js.get("window_objects")
    selectable_walls = {
        w.get("id")
        for w in (walls if isinstance(walls, list) else [])
        if isinstance(w, dict) and w.get("wall_type") != "LOAD_BEARING"
    }
    selectable_windows = {
        w.get("id")
        for w in (windows if isinstance(windows, list) else [])
        if isinstance(w, dict)
    }
    return selectable_walls, selectable_windows


def _prune_selections_inplace(merged: dict[str, Any]) -> bool:
    """merged 판단스키마의 저장된 선택을 현행 객체의 선택 가능 id 와 교집합으로 줄인다.

    벽은 ``wall_objects`` 중 선택 가능 타입(LOAD_BEARING 제외), 창호는
    ``window_objects`` 만 인정한다. 하나라도 걸러냈으면 True.
    """

    selectable_walls, selectable_windows = _selectable_selection_ids(merged)
    changed = False
    for key, valid_ids in (
        ("selected_walls", selectable_walls),
        ("selected_windows", selectable_windows),
    ):
        prev = merged.get(key)
        if not isinstance(prev, list):
            continue
        kept = [s for s in prev if isinstance(s, str) and s in valid_ids]
        if kept != prev:
            merged[key] = kept
            changed = True
    return changed


#: _db_merge_judgment_schema 의 검증 실패 sentinel — 쓰기 없이 중단됐음을 알린다.
_MERGE_SELECTION_STALE = "selection_stale"
#: 분석 입력(선택 asset)이 분석 시작 시점과 달라져 병합을 중단한 sentinel.
_MERGE_INPUT_STALE = "analysis_input_stale"


async def _address_still_matches(
    conn: Any, session_id: uuid.UUID, fingerprint: str | None
) -> bool:
    if fingerprint is None:
        return True
    # Lock addresses before sessions, as in selection/address writes. Upsert
    # preserves the row ID, so comparing IDs alone cannot detect a changed unit.
    row = (
        (
            await conn.execute(
                sa.select(_SESSION_ADDRESSES)
                .where(_SESSION_ADDRESSES.c.session_id == session_id)
                .with_for_update()
            )
        )
        .mappings()
        .one_or_none()
    )
    return bool(
        row is not None and report_content.address_fingerprint(dict(row)) == fingerprint
    )


def _fields_match(js: Any, expected: dict[str, Any] | None) -> bool:
    current = js if isinstance(js, dict) else {}
    return all(current.get(k) == v for k, v in (expected or {}).items())


async def _db_merge_judgment_schema(
    session_id: uuid.UUID,
    *,
    patch: dict[str, Any],
    validate_selection: bool = False,
    expected_asset_id: Any = _UNSET,
    expected_address_fingerprint: str | None = None,
    expected_fields: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool] | str | None:
    """판단스키마 병합 + 선택 검증/프루닝 + rule_eval 무효화를 **단일 행잠금 트랜잭션**으로.

    분석 산출(wall/window_objects)을 갈아끼우는 쓰기와 저장된 선택의 프루닝이 분리돼
    있으면, 그 사이에 옛 오버레이 카드의 PATCH 가 끼어들어(검증은 아직 옛 객체 기준으로
    통과) 방금 사라진 id 가 새 객체 옆에 살아남는다 — FOR UPDATE 로 잠근 같은
    트랜잭션에서 병합 직후 프루닝까지 마쳐 그 창을 없앤다(#atomic-merge-prune).

    ``validate_selection`` 이면 patch 에 실린 선택 id 를 **잠근 행의 현행 객체**와
    대조해, 하나라도 어긋나면 아무것도 쓰지 않고 ``_MERGE_SELECTION_STALE`` 을
    돌려준다 — 스냅숏 검증과 영속 사이의 재분석 커밋 창 제거(#stale-overlay-submission).

    ``expected_asset_id`` 가 오면 **잠근 행의 현재 선택 asset** 과 대조해, 다르면
    아무것도 쓰지 않고 ``_MERGE_INPUT_STALE`` 을 돌려준다 — 분석이 도는 동안 도면이
    교체되면(#floorplan-replace-reset 직후) 옛 도면의 분석 산출이 새 도면에 붙는 창을
    행잠금 안에서 막는다(#analysis-merge-fingerprint).

    반환은 (merged, selection_pruned) / 검증 실패 sentinel / 행 부재 None(호출자
    owner-gate 이후의 삭제 race).
    """

    prune = "wall_objects" in patch or "window_objects" in patch
    clear_rule_eval = any(
        key in patch
        for key in (
            "selected_walls",
            "wall_objects",
            "selected_windows",
            "window_objects",
            "register_request",
            "register_supplement",
        )
    )
    async with get_engine().begin() as conn:
        if not await _address_still_matches(
            conn, session_id, expected_address_fingerprint
        ):
            return _MERGE_INPUT_STALE
        row0 = (
            await conn.execute(
                sa.select(
                    _SESSIONS.c.id,
                    _SESSIONS.c.judgment_schema,
                    _SESSIONS.c.selected_floorplan_asset_id,
                )
                .where(_SESSIONS.c.id == session_id)
                .with_for_update()
            )
        ).one_or_none()
        if row0 is None:
            return None
        if (
            expected_asset_id is not _UNSET
            and row0.selected_floorplan_asset_id != expected_asset_id
        ):
            return _MERGE_INPUT_STALE  # 쓰기 전 중단 — 세션 무변경.
        current = row0.judgment_schema
        if not _fields_match(current, expected_fields):
            return _MERGE_INPUT_STALE
        merged: dict[str, Any] = dict(current) if isinstance(current, dict) else {}
        merged.update(patch)
        if validate_selection:
            selectable_walls, selectable_windows = _selectable_selection_ids(merged)
            for key, valid_ids in (
                ("selected_walls", selectable_walls),
                ("selected_windows", selectable_windows),
            ):
                requested = patch.get(key)
                if isinstance(requested, list) and any(
                    rid not in valid_ids for rid in requested
                ):
                    return _MERGE_SELECTION_STALE  # 쓰기 전 중단 — 세션 무변경.
        selection_pruned = _prune_selections_inplace(merged) if prune else False
        values: dict[str, Any] = {"judgment_schema": merged}
        # 분석·선택이 바뀌면 그 입력으로 계산된 기존 판정은 stale 이다 — rule_eval_result
        # 를 비워 옛 판정이 rule-backed 로 보이지 않게 한다(#stale-verdict-on-input-change).
        if clear_rule_eval:
            values["rule_eval_result"] = None
            values["rule_evaluated_at"] = None
        await conn.execute(
            sa.update(_SESSIONS)
            .where(_SESSIONS.c.id == session_id)
            .values(
                last_activity_at=sa.func.now(),
                updated_at=sa.func.now(),
                **values,
            )
        )
    return merged, selection_pruned


async def merge_judgment_schema(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool,
    patch: dict[str, Any],
    validate_selection: bool = False,
    expected_asset_id: Any = _UNSET,
    expected_address_fingerprint: str | None = None,
    expected_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """공통 판단 스키마(JSONB)에 top-level 키를 병합한다(owner-gated).

    OVERLAY 가 수집한 ``selected_walls``, AI 분석의 ``wall_objects``/``space_objects``
    등을 ``sessions.judgment_schema`` 에 누적한다. 전체 CommonJudgmentSchema 검증은
    RULE 진입 시점에 별도로 하고, 여기선 부분 누적만 한다(top-level merge). 타인/부재
    세션은 404 (``_resolve_owner_session``).

    분석 산출(wall/window_objects)이 패치되면 저장된 선택(selected_walls/windows)을
    새 객체의 선택 가능 id 와 교집합으로 **같은 트랜잭션에서** 줄인다 — 재분석과 옛
    카드 제출의 경합에서도 유령 id 가 남지 않는다(#atomic-merge-prune).

    ``validate_selection``(사용자 선택 PATCH 경로)이면 patch 의 선택 id 를 잠근 행의
    현행 객체와 대조해, 어긋나면 아무것도 쓰지 않고 409(SELECTION_STALE)를 던진다 —
    스냅숏 검증으로는 재분석 커밋이 사이에 끼는 TOCTOU 를 못 막는다
    (#stale-overlay-submission).

    ``expected_asset_id``(분석 영속 경로)가 오면 병합 시점의 선택 asset 이 그 값과
    다를 때 아무것도 쓰지 않고 409(ANALYSIS_INPUT_STALE)를 던진다 — 분석 도중 도면이
    교체되면 옛 도면의 산출이 새 도면에 붙지 않게 한다(#analysis-merge-fingerprint).
    """

    session = await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    if session.get("floorplan_needs_refresh") and (
        validate_selection or any(k in patch for k in _FLOORPLAN_ANALYSIS_KEYS)
    ):
        raise _conflict("Choose a current floorplan first.", "ANALYSIS_INPUT_STALE")
    result = await _db_merge_judgment_schema(
        session_id,
        patch=patch,
        validate_selection=validate_selection,
        expected_asset_id=expected_asset_id,
        expected_address_fingerprint=expected_address_fingerprint,
        expected_fields=expected_fields,
    )
    if result is None:
        # owner-gate 통과 직후의 삭제 race — 부재 세션과 동일하게 취급.
        raise _not_found("Session not found.")
    if result == _MERGE_INPUT_STALE:
        raise _conflict(
            "Selected floorplan changed since this analysis started.",
            "ANALYSIS_INPUT_STALE",
        )
    if isinstance(result, str):
        raise _conflict(
            "Selection does not match the latest analysis objects.",
            "SELECTION_STALE",
        )
    merged, selection_pruned = result

    # 분석/선택 마일스톤에 따라 status 전진. selected_*(사용자 선택)는 wall_objects
    # (분석 산출)보다 뒤 단계라 우선 처리한다(둘 다 오면 collecting_info).
    #
    # 마일스톤은 **비어 있지 않은 선택**만 인정한다 — 재분석 프루닝이 싣는
    # `selected_walls: []` 는 "사용자가 골랐다"가 아니라 "선택이 무효화됐다"는 신호다.
    # 키 존재만 보고 walls_selected 로 전진하면, 선택이 전부 사라졌는데도 forward-only
    # 배지가 collecting_info 에 남아 오버레이 단계로 못 돌아간다(#selection-invalidation-
    # reopen).
    def _nonempty_selection(value: Any) -> bool:
        return isinstance(value, list) and len(value) > 0

    selection_keys = ("selected_walls", "selected_windows")
    patched_selection = [k for k in selection_keys if k in patch]
    if any(_nonempty_selection(patch[k]) for k in patched_selection):
        # only_if_live_selection: 이 병합의 선택 커밋과 여기 지연된 전진 사이에 재분석
        # 프루닝이 그 선택을 걷어냈을 수 있다(두 탭 경합) — 전진 직전 같은 트랜잭션에서
        # 저장된 선택이 여전히 살아 있는지 재확인해, 빈 세션을 '선택 완료'로 올리지
        # 않는다(#advance-recheck-selection, 아래 재개 가드와 대칭).
        await advance_session_status(
            session_id=session_id,
            target="collecting_info",
            reason="walls_selected",
            only_if_live_selection=True,
        )
    elif "wall_objects" in patch and (
        patch.get("wall_objects") or patch.get("window_objects")
    ):
        # 분석 영속 경로가 지문을 줬으면 지연된 전진에도 같은 가드를 건다 — 병합 커밋과
        # 이 전진 사이에 도면이 교체되면 새 도면의 배지를 밀어 올리지 않는다
        # (#advance-recheck-asset).
        await advance_session_status(
            session_id=session_id,
            target="awaiting_overlay",
            reason="analysis_complete",
            only_if_selected_asset=expected_asset_id,
        )
    elif "wall_objects" in patch:
        # 빈 분석(벽·창호 후보 0)은 고를 게 없다 — 오버레이 카드도 안 뜨는데 배지가
        # '오버레이 대기'면 관리 목록이 선택 가능한 세션처럼 표시한다. 첫 분석이면
        # 전진 생략으로 충분하지만, **재분석이 후보를 전부 잃은** 경우엔 이미
        # awaiting_overlay 이므로 도면 선택 단계로 재개한다(이미 그 이하면 no-op,
        # 아래 프루닝 재개(awaiting_overlay)는 낮아진 배지에서 no-op 이 된다)
        # (#no-overlay-for-empty-analysis).
        await reopen_session_status(
            session_id=session_id,
            target="floorplan_selected",
            reason="analysis_empty",
            only_if_selected_asset=expected_asset_id,
        )
    if (patched_selection or selection_pruned) and not any(
        _nonempty_selection(merged.get(k)) for k in selection_keys
    ):
        # 선택이 패치로 비워졌거나 원자 프루닝이 걷어냈는데 살아 있는 선택이 하나도
        # 없다 — 사용자가 다시 골라야 하므로 오버레이 단계로 재개한다(이미 그 이하
        # 단계면 no-op).
        # only_if_no_selection: 빈 선택 기록과 이 재개 사이에 사용자의 새 선택 PATCH 가
        # 끼어들 수 있다 — 되돌리기 직전 같은 트랜잭션에서 선택이 여전히 비었는지
        # 재확인해, 최신 선택을 배지 후퇴로 덮어쓰지 않는다(#reopen-recheck-selection).
        await reopen_session_status(
            session_id=session_id,
            target="awaiting_overlay",
            reason="selection_invalidated",
            only_if_no_selection=True,
            # 병합의 verdict 소거와 이 재개 사이에 set_session_verdict 가 끼어들어
            # 무효화된 선택 기준 판정을 되살렸을 수 있다 — 재개와 같은 트랜잭션에서
            # 다시 비운다(#reopen-clears-verdict).
            clear_rule_eval=True,
        )
    return merged


async def _db_clear_owner_sessions_expiry(owner_user_id: uuid.UUID) -> None:
    async with get_engine().begin() as conn:
        await conn.execute(
            sa.update(_SESSIONS)
            .where(
                _SESSIONS.c.user_id == owner_user_id,
                _SESSIONS.c.expires_at.isnot(None),
            )
            .values(expires_at=None, updated_at=sa.func.now())
        )


async def _db_list_sessions(
    owner_user_id: uuid.UUID, limit: int
) -> list[dict[str, Any]]:
    async with get_engine().begin() as conn:
        session_rows = (
            await conn.execute(
                _session_read()
                .where(
                    _SESSIONS.c.user_id == owner_user_id,
                    _SESSIONS.c.status != "deleted",
                )
                .order_by(_SESSIONS.c.last_activity_at.desc())
                .limit(limit)
            )
        ).all()
        sessions = [_visible_session(dict(row._mapping)) for row in session_rows]
        session_ids = [row["id"] for row in sessions]
        address_rows = (
            (
                await conn.execute(
                    sa.select(_SESSION_ADDRESSES).where(
                        _SESSION_ADDRESSES.c.session_id.in_(session_ids)
                    )
                )
            ).all()
            if session_ids
            else []
        )

    # 목록에서 N+1 조회 없이 주소를 붙인다. 세션 쿼리가 먼저 owner_user_id 로 제한되므로
    # 다른 사용자의 주소가 섞일 수 없고, 주소가 아직 없는 draft 세션은 None 이다.
    addresses_by_session = {
        row._mapping["session_id"]: dict(row._mapping) for row in address_rows
    }
    for session in sessions:
        session["address"] = addresses_by_session.get(session["id"])
    return sessions


async def list_owned_sessions(
    *,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """요청자 본인 소유 세션을 최신 활동순으로 반환(목록 화면용). deleted 제외.

    owner_user_id(Supabase sub)로 직접 필터링하므로 익명/permanent 모두 본인 것만
    본다. 익명→OAuth 전환 사용자가 목록만 보고 개별 세션을 안 열어도 anon TTL 이
    풀리도록, non-anonymous 접근이면 expires_at 를 먼저 해제한다(#list-clear-expiry,
    `_resolve_owner_session` 의 전환 side-effect 를 목록 경로에서도 보장).
    """

    if not owner_is_anonymous:
        await _db_clear_owner_sessions_expiry(owner_user_id)
    return await _db_list_sessions(owner_user_id, limit)


async def get_session_report(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
) -> dict[str, Any]:
    """리포트용 세션+주소 번들을 반환. 판정이 없으면 404 REPORT_NOT_READY.

    리포트의 정본은 ``sessions.rule_eval_result`` 다(에이전트 evaluate_rules 가 영속).
    아직 없으면(대화 미완료) 가짜 판정을 내지 않고 미준비로 응답한다.
    """

    session = await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    if session.get("rule_eval_result") is None:
        raise _not_found("Report is not ready yet.", code="REPORT_NOT_READY")
    address = await _db_select_session_address(session_id)
    return {"session": session, "address": address}


# session_addresses 컬럼 — partial upsert 가 기존 값을 덮어쓰지 않도록 본 화이트리스트
# 안에 있는 key 만 payload 에서 받아 row 에 적용한다.
_ADDRESS_FIELDS: tuple[str, ...] = (
    "road_address",
    "jibun_address",
    "apartment_name",
    "building_dong",
    "unit_ho",
    "floor_no",
    "exclusive_area_m2",
    "size_type",
    "building_identity",
    "address_provider",
)


# Address sufficiency 기준 — `address_ready` 로 status 를 전이시키려면 본
# heuristic 을 통과해야 한다. road/jibun 주소 문자열 또는 의미 있는
# building_identity (PNU 등) 중 하나 이상이 있어야 한다.
def _address_is_sufficient(row: dict[str, Any]) -> bool:
    if (row.get("road_address") or "").strip():
        return True
    if (row.get("jibun_address") or "").strip():
        return True
    identity = row.get("building_identity") or {}
    return bool(identity)


async def upsert_session_address(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    payload: dict[str, Any],
    owner_is_anonymous: bool = False,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """`session_addresses` row 를 partial-upsert 한다 (1 session = 1 address).

    Router 는 ``model_dump(exclude_unset=True)`` 로 client 가 명시한 key 만
    payload 로 넘긴다. 본 함수는 기존 row 를 읽어 그 key 만 merge 해 누락
    필드를 보존한다 (board P2-1). road/jibun/building_identity 중 최소 한
    가지가 없으면 ``INSUFFICIENT_ADDRESS_DATA`` 로 거절하고 status 도 전이하지
    않는다 (board P2-2).
    """

    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )

    existing = await _db_select_session_address(session_id)
    if existing is not None:
        row: dict[str, Any] = dict(existing)
    else:
        row = {
            "road_address": None,
            "jibun_address": None,
            "apartment_name": None,
            "building_dong": None,
            "unit_ho": None,
            "floor_no": None,
            "exclusive_area_m2": None,
            "size_type": None,
            "building_identity": {},
            "address_provider": None,
        }

    # 명시된 field 만 덮어쓴다 — 나머지는 기존 값을 유지.
    for field in _ADDRESS_FIELDS:
        if field not in payload:
            continue
        value = payload[field]
        if field == "exclusive_area_m2":
            row[field] = _decimal(value)
        elif field == "building_identity":
            # explicit None 으로 비우려는 의도가 없으므로 None 은 무시,
            # dict 만 받는다. 빈 dict 는 sufficiency 체크에서 자연 reject.
            if value is None:
                continue
            row[field] = dict(value)
        else:
            row[field] = value

    # A new location cannot inherit the previous unit/line or another home's
    # credentials. For the same line, entering a real unit keeps its drawing.
    if existing:
        new_location = any(
            k in payload
            and payload[k]
            and existing.get(k)
            and existing[k] != payload[k]
            for k in ("road_address", "jibun_address", "apartment_name")
        )
        if new_location:
            for k in (
                "building_dong",
                "unit_ho",
                "floor_no",
                "exclusive_area_m2",
                "size_type",
            ):
                if k not in payload:
                    row[k] = None
            if "building_identity" not in payload:
                row["building_identity"] = {}
            if "road_address" in payload and "jibun_address" not in payload:
                row["jibun_address"] = None
            if "jibun_address" in payload and "road_address" not in payload:
                row["road_address"] = None
        elif "building_dong" in payload and (
            (
                existing.get("building_dong")
                and (
                    unit_address.dong_number(row.get("building_dong"))
                    != unit_address.dong_number(existing.get("building_dong"))
                )
            )
            or (unit_address.dong_absent(existing) and row.get("building_dong"))
        ):
            if "unit_ho" not in payload:
                row["unit_ho"] = None
            if "building_identity" not in payload:
                row["building_identity"] = {}
        if "floor_no" not in payload and (
            unit_address.dong_absent(existing) != unit_address.dong_absent(row)
            or any(existing.get(k) != row.get(k) for k in ("building_dong", "unit_ho"))
        ):
            row["floor_no"] = None
    if row.get("unit_ho") and "unit_line" in (row.get("building_identity") or {}):
        row["building_identity"] = {
            k: v for k, v in row["building_identity"].items() if k != "unit_line"
        }

    if not _address_is_sufficient(row):
        raise _unprocessable(
            (
                "Address payload must include road_address, jibun_address, "
                "or a non-empty building_identity."
            ),
            code="INSUFFICIENT_ADDRESS_DATA",
        )

    address_values: dict[str, Any] = {field: row[field] for field in _ADDRESS_FIELDS}
    address_values["session_id"] = session_id
    address_values["user_id"] = owner_user_id
    saved = await _db_upsert_session_address(
        address_values,
        session_id=session_id,
        expected_revision=expected_revision,
    )
    # 충분한 주소가 확정됐으니 status 를 address_ready 로 전진(draft 에서만 실제 전이).
    await advance_session_status(
        session_id=session_id, target="address_ready", reason="address_confirmed"
    )
    return saved


# ---------------------------------------------------------------------------
# floorplan_uploads / floorplan_candidates
# ---------------------------------------------------------------------------


async def create_floorplan_upload(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    payload: dict[str, Any],
    owner_is_anonymous: bool = False,
) -> dict[str, Any]:
    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    return await _db_insert_floorplan_upload(
        {
            "session_id": session_id,
            "user_id": owner_user_id,
            "file_name": payload.get("file_name"),
            "source_note": payload.get("source_note"),
            "upload_metadata": dict(payload.get("upload_metadata") or {}),
        },
        session_id=session_id,
    )


async def _db_select_selected_floorplan_asset(
    session_id: uuid.UUID,
) -> dict[str, Any] | None:
    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.select(_FLOORPLAN_ASSETS)
                .select_from(
                    _SESSIONS.join(
                        _FLOORPLAN_ASSETS,
                        _SESSIONS.c.selected_floorplan_asset_id
                        == _FLOORPLAN_ASSETS.c.id,
                    )
                )
                .where(_SESSIONS.c.id == session_id)
            )
        ).one_or_none()
    return dict(row._mapping) if row is not None else None


def stale_work_floorplan() -> ZippinException:
    return ZippinException(
        "Floorplan selection has expired. Refresh the candidates.",
        code="WORK_FLOORPLAN_STALE",
        http_status=409,
    )


async def create_floorplan_asset(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    payload: dict[str, Any],
    owner_is_anonymous: bool = False,
    expected_work_address: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """업로드된 도면 파일의 storage 메타데이터를 ``floorplan_assets`` 에 기록하고,
    세션의 ``selected_floorplan_asset_id`` 로 연결한다.

    실제 바이너리는 클라이언트가 presigned URL 로 Storage 에 직접 PUT 한 뒤이며,
    본 함수는 ``bucket``/``object_key`` 등 메타만 받는다(파일 자체는 저장하지 않음).
    세그멘테이션 도구가 이 asset 을 서명해 HF 엔드포인트로 보낸다.
    """

    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    # asset 기록과 세션 링크는 한 트랜잭션이다(#atomic-asset-link) — 링크된 적 없는
    # 고아 asset row 를 남기지 않아 floorplan_replaced 파생(row 수)이 건전해진다.
    # main_flow 는 비-authenticated 풀러로 쓰므로 0008 client-guard 트리거는
    # early-return 하고, 같은 세션 소속 asset 이라 reference-scope 도 통과한다.
    # 재업로드(기존 asset 에서 갈아타기)면 이전 도면의 분석 산출 제거와 배지 재개
    # (floorplan_selected)도 같은 행잠금 트랜잭션에서 일어난다(#floorplan-replace-
    # reset, #atomic-replace-reopen) — 이전 도면 자체(asset row/파일)는 남는다.
    asset, _replaced = await _db_insert_and_link_floorplan_asset(
        session_id,
        {
            "session_id": session_id,
            "owner_user_id": owner_user_id,
            "kind": "original",
            "storage_provider": "s3",
            "bucket": payload["bucket"],
            "object_key": payload["object_key"],
            "content_type": payload["content_type"],
            "byte_size": payload["byte_size"],
            "sha256_hex": payload.get("sha256_hex"),
            # 사용자 업로드 원본은 검사 전이므로 pending — 세그멘테이션은 clean(또는
            # 설정상 허용)일 때만 분석한다(#scan-gate, schema plan §1534/§1588).
            "scan_status": "pending",
        },
        **(
            {"expected_work_address": expected_work_address}
            if expected_work_address is not None
            else {}
        ),
    )
    # 도면 asset 이 세션에 연결됐으니 status 를 floorplan_selected 로 전진.
    await advance_session_status(
        session_id=session_id,
        target="floorplan_selected",
        reason="floorplan_selected",
        only_if_selected_asset=asset["id"],
    )
    return asset


async def get_selected_floorplan_asset(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
) -> dict[str, Any] | None:
    """세션에 선택된 도면 asset 을 반환(없으면 None). owner-gated."""

    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    asset = await _db_select_selected_floorplan_asset(session_id)
    return None if asset and retired_work_plan(asset.get("object_key")) else asset


async def _db_update_floorplan_asset_dimensions(
    asset_id: uuid.UUID, *, width_px: int, height_px: int
) -> None:
    async with get_engine().begin() as conn:
        await conn.execute(
            sa.update(_FLOORPLAN_ASSETS)
            .where(_FLOORPLAN_ASSETS.c.id == asset_id)
            .values(width_px=width_px, height_px=height_px)
        )


async def set_floorplan_asset_dimensions(
    *, asset_id: uuid.UUID, width_px: int, height_px: int
) -> None:
    """세그멘테이션이 확인한 원본 이미지 크기를 asset row 에 기록한다(#asset-dimensions).

    오버레이 카드는 이미지 좌표계(width/height)로 폴리곤을 그린다. 카드 이력이 없어
    판단객체만으로 오버레이를 재구성할 때 이 값이 없으면 폴리곤 bbox 로 크기를 추정해
    이미지와 어긋난다 — 분석 시점에 한 번 영속해 재구성이 같은 좌표계를 쓰게 한다.
    """

    if width_px <= 0 or height_px <= 0:
        return
    await _db_update_floorplan_asset_dimensions(
        asset_id, width_px=int(width_px), height_px=int(height_px)
    )


def verdict_revision(rule_evaluated_at: Any) -> int | None:
    """영속 verdict 의 리비전 — ``rule_evaluated_at`` 의 epoch ms(없으면 None).

    문자열 ISO 표기는 직렬화 경로(pydantic/isoformat/JS)마다 달라 대조에 쓸 수 없어
    정수로 고정한다. 세션 응답(``verdict_revision``)과 선택 지문이 같은 함수를 쓴다.
    """

    if isinstance(rule_evaluated_at, datetime):
        return int(rule_evaluated_at.timestamp() * 1000)
    return None


def judgment_selection_key(judgment_schema: Any, rule_evaluated_at: Any = None) -> str:
    """결과 카드/리드 제출의 선택 지문 — ``<정렬 selected_walls>|<정렬 selected_windows>#
    <verdict 리비전>``.

    CHAT(emit_judgment_summary)이 카드에 스탬프하고, 웹 JudgmentSummaryCard 가 세션과
    대조하며, 리드 생성(services.leads)이 제출 시점에 재검증한다(#judgment-selection-
    stamp). 리비전(rule_evaluated_at)을 함께 넣는 이유: 같은 asset 을 **같은 선택 id 로
    재분석**하면(VLM 의견만 바뀌는 등) merge 가 verdict 를 지우지만 선택 지문은 그대로라,
    선택만으로는 옛 결과 카드가 현재처럼 통과한다(Codex P1). verdict 가 지워지면 리비전이
    비고, 다시 평가되면 새 시각이 되어 어느 쪽이든 옛 스탬프와 달라진다. 웹
    `selectionKeyOf` 와 형식이 같아야 한다.
    """

    def _ids(key: str) -> list[str]:
        raw = judgment_schema.get(key) if isinstance(judgment_schema, dict) else None
        return (
            sorted(s for s in raw if isinstance(s, str))
            if isinstance(raw, list)
            else []
        )

    rev = verdict_revision(rule_evaluated_at)
    return (
        ",".join(_ids("selected_walls"))
        + "|"
        + ",".join(_ids("selected_windows"))
        + "#"
        + ("" if rev is None else str(rev))
    )


async def get_session_selection_key(session_id: uuid.UUID) -> str | None:
    """세션 row **한 번 읽기**로 현재 선택 지문(선택 + verdict 리비전)을 만든다. 내부용."""

    row = await _db_select_session(session_id)
    if row is None:
        return None
    return judgment_selection_key(
        row.get("judgment_schema"), row.get("rule_evaluated_at")
    )


async def get_session_inputs(
    session_id: uuid.UUID,
) -> tuple[uuid.UUID | None, uuid.UUID | None] | None:
    """세션의 분석 입력 식별자(selected_floorplan_asset_id, address_id)를 반환 —
    runtime-only. 분석 시작 시점 스냅샷을 떠 verdict 영속을 조건부로 만들 때 쓴다."""

    row = await _db_select_session(session_id)
    if row is None:
        return None
    return row.get("selected_floorplan_asset_id"), row.get("address_id")


def _stored_selection(judgment_schema: Any, key: str) -> list[Any]:
    """판단스키마의 선택 리스트(없거나 형식 밖이면 빈 리스트) — 지문 비교용 정규화."""
    js = judgment_schema if isinstance(judgment_schema, dict) else {}
    value = js.get(key)
    return value if isinstance(value, list) else []


async def _db_set_session_verdict_if_inputs(
    session_id: uuid.UUID,
    values: dict[str, Any],
    expected_asset_id: Any,
    expected_address_id: Any,
    expected_selected_walls: Any = _UNSET,
    expected_selected_windows: Any = _UNSET,
    expected_address_fingerprint: str | None = None,
    expected_fields: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    # 조건부 UPDATE: 분석 시작 때 본 입력(asset/address)과 **평가가 읽은 선택**이 현재
    # 값과 같을 때만 verdict 를 쓴다 — FOR UPDATE 로 잠근 같은 트랜잭션에서 검사·쓰기를
    # 마쳐, 평가와 영속 사이에 재분석 프루닝/사용자 재선택이 끼면 stale 판정을 버린다
    # (#verdict-selection-fingerprint). _UNSET 인 항목은 검사를 건너뛴다(None 은 "값이
    # 없음"으로 검사 대상).
    async with get_engine().begin() as conn:
        if not await _address_still_matches(
            conn, session_id, expected_address_fingerprint
        ):
            return None
        row0 = (
            await conn.execute(
                sa.select(
                    _SESSIONS.c.selected_floorplan_asset_id,
                    _SESSIONS.c.address_id,
                    _SESSIONS.c.judgment_schema,
                )
                .where(_SESSIONS.c.id == session_id)
                .with_for_update()
            )
        ).one_or_none()
        if row0 is None:
            return None
        if (
            expected_asset_id is not _UNSET
            and row0.selected_floorplan_asset_id != expected_asset_id
        ):
            return None
        if expected_address_id is not _UNSET and row0.address_id != expected_address_id:
            return None
        if not _fields_match(row0.judgment_schema, expected_fields):
            return None
        for expected, key in (
            (expected_selected_walls, "selected_walls"),
            (expected_selected_windows, "selected_windows"),
        ):
            if expected is not _UNSET and (
                _stored_selection(row0.judgment_schema, key) != expected
            ):
                return None
        row = (
            await conn.execute(
                sa.update(_SESSIONS)
                .where(_SESSIONS.c.id == session_id)
                .values(updated_at=sa.func.now(), **values)
                .returning(*_SESSIONS.c)
            )
        ).one()
    return dict(row._mapping)


async def set_session_verdict(
    *,
    session_id: uuid.UUID,
    rule_eval_result: dict[str, Any],
    expected_asset_id: Any = _UNSET,
    expected_address_id: Any = _UNSET,
    expected_selected_walls: Any = _UNSET,
    expected_selected_windows: Any = _UNSET,
    expected_address_fingerprint: str | None = None,
    expected_fields: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """룰 판정 결과(rule-eval-result)를 세션에 영속한다 — runtime-only.

    에이전트가 evaluate_rules 로 verdict 를 만든 직후 호출한다. 이 값이 채워지면
    GET /sessions/{id}/report 가 리포트를 제공한다(rule_eval_result IS NOT NULL =
    리포트 준비됨). owner 검증은 caller(런너)가 세션 컨텍스트로 이미 보장한다.

    분석 시작 때 캡처한 입력(asset_id/address_id)을 넘기면, 그 사이 입력이 바뀌었을
    경우 stale verdict 를 쓰지 않고 None 을 반환한다 — 분석 중 도면 교체로 옛 판정이
    새 입력에 report-ready 로 붙는 race 를 막는다(#stale-verdict-write). 평가가 읽은
    선택 스냅숏(expected_selected_walls/windows)을 넘기면 같은 방식으로, 평가와 영속
    사이에 재분석 프루닝/재선택으로 저장 선택이 바뀐 판정을 버린다
    (#verdict-selection-fingerprint). status 는 건드리지 않는다(reference-scope
    트리거가 asset-only report_ready 를 거부).
    """

    values = {
        "rule_eval_result": dict(rule_eval_result),
        "rule_evaluated_at": _now(),
    }
    persisted = await _db_set_session_verdict_if_inputs(
        session_id,
        values,
        expected_asset_id,
        expected_address_id,
        expected_selected_walls=expected_selected_walls,
        expected_selected_windows=expected_selected_windows,
        expected_address_fingerprint=expected_address_fingerprint,
        expected_fields=expected_fields,
    )
    # 판정이 실제로 영속됐을 때만(입력이 안 바뀌었을 때) 리포트 준비됨으로 전진.
    # only_if_rule_eval: 판정 쓰기와 이 지연된 전진 사이에 재분석 병합이 판정을
    # 소거했을 수 있다 — 전진 직전 같은 트랜잭션에서 rule_eval_result 존재를
    # 재확인해, 리포트 없는 세션이 report_ready 배지를 달지 않는다
    # (#advance-recheck-verdict).
    if persisted is not None:
        await advance_session_status(
            session_id=session_id,
            target="report_ready",
            reason="report_ready",
            only_if_rule_eval=True,
        )
    return persisted


async def save_floorplan_candidate_snapshot(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    lookup_revision: int,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """후보 snapshot 저장 — **internal/runtime-only**.

    Public HTTP route 가 없다. 백엔드 검색/매칭 서비스 (Phase B agent runtime)
    가 직접 호출하며, owner_user_id 는 호출 측이 미리 검증한 session owner 다
    (board P2-3: client-writable 화면에서 후보 snapshot 을 받지 않는다).

    같은 ``(session_id, lookup_revision, floorplan_id)`` 또는 ``(..., rank)`` 가
    중복되면 409. 다른 ``lookup_revision`` 끼리는 독립이다.

    batch 절반만 들어간 partial-save 상태를 남기면 후속 재시도가
    ``REVISION_CONFLICT`` 로 막혀 복구 불가능해진다. 그래서 (1) 모든 item 을
    먼저 검증해 staged row 를 만들고, (2) 단일 트랜잭션으로 INSERT 한다 —
    DB unique constraint 위반 (동시 호출 race) 도 트랜잭션 전체 롤백 + 409 다.

    각 item 은 사용자가 본 후보 표시값을 영구 보존하기 위해
    ``floorplan_snapshot`` (비어 있지 않은 dict) 을 반드시 포함한다.
    ``floorplans`` catalog row 가 ``ON DELETE SET NULL`` 로 사라져도 후보 화면
    재현이 가능해야 한다 (board round-3 #4).
    """

    session = await _db_select_session(session_id)
    if session is None or session["user_id"] != owner_user_id:
        raise _not_found("Session not found.", code="SESSION_NOT_FOUND")

    existing_floorplans, existing_ranks = await _db_select_candidate_revision_keys(
        session_id, lookup_revision
    )

    # Pass 1 — 모든 item 을 검증하고 staged row 를 만든다. 어떤 row 도
    # 아직 INSERT 되지 않는다.
    seen_ranks: set[int] = set()
    seen_floorplans: set[uuid.UUID] = set()
    staged: list[dict[str, Any]] = []
    for item in items:
        floorplan_id = item["floorplan_id"]
        rank = item["rank"]
        if floorplan_id in seen_floorplans:
            raise _conflict(
                "Duplicate floorplan_id within candidate snapshot.",
                code="FLOORPLAN_CANDIDATE_DUPLICATE_FLOORPLAN",
            )
        if rank in seen_ranks:
            raise _conflict(
                "Duplicate rank within candidate snapshot.",
                code="FLOORPLAN_CANDIDATE_DUPLICATE_RANK",
            )
        seen_floorplans.add(floorplan_id)
        seen_ranks.add(rank)

        if floorplan_id in existing_floorplans:
            raise _conflict(
                "Candidate already exists for this revision.",
                code="FLOORPLAN_CANDIDATE_REVISION_CONFLICT",
            )
        # DB unique (session_id, lookup_revision, rank) — 다른 batch 에서
        # 이미 사용된 rank 가 같은 revision 안으로 다시 들어오면 reject.
        if rank in existing_ranks:
            raise _conflict(
                "Rank already used within this revision.",
                code="FLOORPLAN_CANDIDATE_REVISION_CONFLICT",
            )

        snapshot_raw = item.get("floorplan_snapshot")
        if not isinstance(snapshot_raw, dict) or not snapshot_raw:
            raise _unprocessable(
                (
                    "Candidate item must include a non-empty floorplan_snapshot "
                    "(display label, type, thumbnail metadata) so deleted "
                    "catalog rows do not erase user-visible history."
                ),
                code="FLOORPLAN_CANDIDATE_SNAPSHOT_REQUIRED",
            )

        staged.append(
            {
                "session_id": session_id,
                "lookup_revision": lookup_revision,
                "floorplan_id": floorplan_id,
                "rank": rank,
                "confidence": _decimal(item["confidence"]),
                "match_reasons": list(item.get("match_reasons") or []),
                "lookup_input": dict(item.get("lookup_input") or {}),
                "floorplan_snapshot": dict(snapshot_raw),
            }
        )

    # Pass 2 — 모든 검증이 끝났으므로 단일 트랜잭션으로 commit.
    rows = await _db_insert_floorplan_candidates(staged, session_id=session_id)
    rows.sort(key=lambda r: r["rank"])
    return rows


# ---------------------------------------------------------------------------
# chat_messages / chat_tool_calls
# ---------------------------------------------------------------------------


async def append_chat_message(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    payload: dict[str, Any],
    owner_is_anonymous: bool = False,
) -> dict[str, Any]:
    """공개 endpoint 경로 — ``role='user'`` message 만 받는다.

    assistant / system / tool message 는 ``append_internal_chat_message`` 로만
    만든다. Pydantic schema 가 1차 차단하지만 service 단에서도 ``role`` 을
    무시하고 항상 user 로 기록한다 (depth-in-defense).
    """

    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    return await _db_insert_chat_message(
        {
            "session_id": session_id,
            "user_id": owner_user_id,
            "role": "user",
            "content": payload["content"],
            # user-source content 는 외부 입력 — masking 정책은 별 이슈 (Phase A
            # PII redaction track) 이지만 기본값은 False 로 둔다.
            "content_redacted": False,
            "ui_components": [],
            "judgment_snapshot": None,
            "metadata": dict(payload.get("metadata") or {}),
        },
        session_id=session_id,
    )


async def append_internal_chat_message(
    *,
    session_id: uuid.UUID,
    role: str,
    content: str,
    ui_components: list[Any] | None = None,
    judgment_snapshot: dict[str, Any] | None = None,
    content_redacted: bool = False,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Runtime/내부 서비스 전용 — HTTP 로 노출하지 않는다.

    agent runtime, FLOW_GUARD evaluator, rule engine 등이 만들어내는
    assistant/system/tool message 를 ``chat_messages`` 에 기록한다. 외부
    request 에서는 호출하지 않으며, 호출 권한은 caller (내부 서비스 / Phase B
    job runner) 가 관리한다. owner check 가 없는 이유는 caller 가 이미 session
    소유권을 검증한 상태에서 부르기 때문이다.
    """

    if role not in {"assistant", "system", "tool"}:
        raise ValueError(
            "append_internal_chat_message 는 assistant/system/tool 만 허용한다."
        )

    session = await _db_select_session(session_id)
    if session is None:
        raise _not_found("Session not found.", code="SESSION_NOT_FOUND")

    return await _db_insert_chat_message(
        {
            "session_id": session_id,
            # assistant/system/tool message 는 agent runtime 이 만든 것이라
            # user_id 는 null 이 맞다 (DB 설계 문서의 chat_messages 설명).
            "user_id": None,
            "role": role,
            "content": content,
            "content_redacted": bool(content_redacted),
            "ui_components": list(ui_components or []),
            "judgment_snapshot": judgment_snapshot,
            # Allow new guidance to survive a reload while a retired plan awaits
            # replacement. This flag can only be set for replies by the server.
            "metadata": {**(metadata or {}), "plan_policy": "as_built"}
            if role == "assistant"
            else dict(metadata or {}),
        },
        session_id=session_id,
    )


async def start_chat_tool_call(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """`chat_tool_calls` row 생성 — **internal/runtime-only**.

    Phase A 의 public 라우터는 본 함수를 호출하지 않는다 (board P2-4).
    agent runtime / rule engine / 내부 평가 서비스가 owner_user_id 를 직접
    명시해 호출한다. owner check 는 호출 측이 이미 마쳤지만 service 단에서도
    한 번 더 확인해 다른 owner 의 session 에 row 가 새지 않게 한다.
    """

    session = await _db_select_session(session_id)
    if session is None or session["user_id"] != owner_user_id:
        raise _not_found("Session not found.", code="SESSION_NOT_FOUND")

    message_id = payload.get("message_id")
    if message_id is not None:
        message = await _db_select_chat_message(message_id)
        if message is None or message["session_id"] != session_id:
            raise _not_found(
                "Referenced chat message not found in this session.",
                code="CHAT_MESSAGE_NOT_FOUND",
            )

    parent_id = payload.get("parent_tool_call_id")
    if parent_id is not None:
        parent = await _db_select_chat_tool_call(parent_id)
        if parent is None or parent["session_id"] != session_id:
            raise _not_found(
                "Parent tool call not found in this session.",
                code="CHAT_TOOL_CALL_PARENT_NOT_FOUND",
            )

    return await _db_insert_chat_tool_call(
        {
            "session_id": session_id,
            "message_id": message_id,
            "parent_tool_call_id": parent_id,
            "user_id": owner_user_id,
            "tool_name": payload["tool_name"],
            "tool_kind": payload["tool_kind"],
            "status": "started",
            "input": dict(payload.get("input") or {}),
            "metadata": dict(payload.get("metadata") or {}),
        },
        session_id=session_id,
    )


async def complete_chat_tool_call(
    *,
    session_id: uuid.UUID,
    tool_call_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """`chat_tool_calls` 라이프사이클 완료 — **internal/runtime-only**.

    public 라우터는 본 함수를 호출하지 않는다 (board P2-4). 외부 client 가
    임의 ``output`` / ``status`` 를 주입해 agent-internal 결과를 위조하는 것을
    막기 위함.
    """

    session = await _db_select_session(session_id)
    if session is None or session["user_id"] != owner_user_id:
        raise _not_found("Session not found.", code="SESSION_NOT_FOUND")

    row = await _db_select_chat_tool_call(tool_call_id)
    if row is None or row["session_id"] != session_id:
        raise _not_found("Tool call not found.", code="CHAT_TOOL_CALL_NOT_FOUND")
    if row["status"] != "started":
        raise _conflict(
            "Tool call already completed.",
            code="CHAT_TOOL_CALL_ALREADY_COMPLETED",
        )

    # DB 비고: tool output 이 UI 로 렌더링되지 않아도 `output` 또는
    # `output_summary` 로 저장 가능해야 한다. 둘 다 None 이어도 허용.
    updated = await _db_complete_chat_tool_call(
        tool_call_id,
        {
            "status": payload["status"],
            "output": (
                dict(payload["output"]) if payload.get("output") is not None else None
            ),
            "output_summary": payload.get("output_summary"),
            "error_code": payload.get("error_code"),
            "error_message": payload.get("error_message"),
            "duration_ms": payload.get("duration_ms"),
        },
        session_id=session_id,
    )
    if updated is None:
        # 사전 status 검사 이후 다른 트랜잭션이 먼저 완료한 race — 같은 409.
        raise _conflict(
            "Tool call already completed.",
            code="CHAT_TOOL_CALL_ALREADY_COMPLETED",
        )
    return updated


# ---------------------------------------------------------------------------
# agent projection / runs (internal/runtime-only) — CMP-DIRECT
# ---------------------------------------------------------------------------


async def find_chat_message_by_lc_id(
    *, session_id: uuid.UUID, lc_message_id: str
) -> dict[str, Any] | None:
    """투영 idempotency — 같은 LC 메시지가 이미 기록됐는지 확인(resume replay)."""

    return await _db_select_chat_message_by_lc_id(session_id, lc_message_id)


async def _db_history_plans(session_id: uuid.UUID) -> list[tuple[datetime, bool]]:
    """Only the times and source types of this session's previous drawings."""
    assets = _FLOORPLAN_ASSETS.c
    async with get_engine().begin() as conn:
        result = await conn.execute(
            sa.select(assets.created_at, assets.object_key)
            .where(assets.session_id == session_id)
            .order_by(assets.created_at, assets.id)
        )
        return [(at, retired_work_plan(key)) for at, key in result]


def _uses_old_plan_policy(row: dict[str, Any]) -> bool:
    metadata = row.get("metadata")
    return row.get("role") == "assistant" and (
        not isinstance(metadata, dict) or metadata.get("plan_policy") != "as_built"
    )


def _is_floorplan_request(component: Any) -> bool:
    if not isinstance(component, dict):
        return False
    if (
        component.get("kind") == "floorplan-request"
        or component.get("type") == "FloorplanRequest"
    ):
        return True
    elements = component.get("elements")
    return isinstance(elements, dict) and any(
        isinstance(node, dict) and node.get("type") == "FloorplanRequest"
        for node in elements.values()
    )


def _current_history(
    rows: list[dict[str, Any]], plans: list[tuple[datetime, bool]]
) -> list[dict[str, Any]]:
    """Keep user questions and unrelated replies. Do not revive an old drawing,
    overlay, judgment or the obsolete lookup card that produced it. History in
    storage is unchanged, even after selection of a replacement drawing.
    """
    if not any(retired for _, retired in plans):
        return rows
    visible = []
    reply_retired = False
    for row in reversed(rows):
        if _uses_old_plan_policy(row):
            at = row["created_at"]
            preceding = next(
                (flag for created, flag in reversed(plans) if created <= at), False
            )
            next_retired = next(
                (flag for created, flag in plans if created > at), False
            )
            components = row.get("ui_components")
            if preceding or (
                next_retired
                and isinstance(components, list)
                and any(_is_floorplan_request(c) for c in components)
            ):
                reply_retired = True
                continue
        # Only group inputs with an actual suppressed reply. An unanswered
        # question or a new turn during recovery remains visible on its own.
        if reply_retired and row.get("role") == "user":
            row = {**row, "reply_retired": True}
        visible.append(row)
        reply_retired = False
    visible.reverse()
    return visible


async def _db_list_chat_messages(
    session_id: uuid.UUID, limit: int, after_id: uuid.UUID | None = None
) -> list[dict[str, Any]]:
    stmt = sa.select(_CHAT_MESSAGES).where(
        _CHAT_MESSAGES.c.session_id == session_id,
        _CHAT_MESSAGES.c.role.in_(("user", "assistant")),
    )
    if after_id is not None:
        # after 커서: 같은 세션의 그 메시지보다 **뒤**만. 커서가 이 세션에 없으면(삭제/타세션)
        # 조건을 무시해 첫 페이지를 준다 — 클라이언트가 빈 결과로 오판하지 않게.
        anchor = (
            sa.select(_CHAT_MESSAGES.c.created_at)
            .where(
                _CHAT_MESSAGES.c.id == after_id,
                _CHAT_MESSAGES.c.session_id == session_id,
            )
            .scalar_subquery()
        )
        # (created_at, id) 전순서로 비교한다 — created_at 만 쓰면 같은 타임스탬프(동시 삽입·
        # 백필)의 뒤 행이 빠지고, 정렬도 동률에서 비결정적이라 페이지 경계에서 행이 샌다.
        stmt = stmt.where(
            sa.or_(
                anchor.is_(None),
                sa.tuple_(_CHAT_MESSAGES.c.created_at, _CHAT_MESSAGES.c.id)
                > sa.tuple_(
                    anchor, sa.literal(after_id, type_=_CHAT_MESSAGES.c.id.type)
                ),
            )
        )
    async with get_engine().begin() as conn:
        rows = (
            await conn.execute(
                stmt.order_by(
                    _CHAT_MESSAGES.c.created_at.asc(), _CHAT_MESSAGES.c.id.asc()
                ).limit(limit)
            )
        ).all()
    return [dict(r._mapping) for r in rows]


async def list_session_chat_messages(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
    limit: int = 200,
    after_message_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """소유 세션의 user/assistant 메시지를 시간순으로 반환(채팅 UI 마운트 복원용).

    런이 끝나면 resume 스트림이 없어 영속된 transcript 를 다시 흘릴 수 없으므로,
    프론트가 마운트 시 이 GET 으로 과거 메시지를 채운다(#load-history-on-mount).
    ``after_message_id`` 를 주면 그 메시지 뒤만 준다 — 다른 탭의 런이 끝나길 기다린 뒤
    새 턴만 합치는 병합 조회가 오래된 순 ``limit`` 페이지에 갇혀 최신 턴을 놓치지 않게
    (#history-after-cursor). 커서가 이 세션에 없으면 첫 페이지를 준다.
    """

    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    # Clients stop when a page is short. Fill the page *after* retiring replies
    # or a later question, current plan or report can disappear on refresh.
    visible: list[dict[str, Any]] = []
    plans = None
    cursor = after_message_id
    while len(visible) < limit:
        # One row of lookahead lets the last input see its own reply across
        # page boundaries. The extra row is processed again with the next page.
        rows = await _db_list_chat_messages(session_id, limit + 1, cursor)
        if plans is None and any(_uses_old_plan_policy(row) for row in rows):
            plans = await _db_history_plans(session_id)
        page = _current_history(rows, plans) if plans else rows
        if len(rows) <= limit:
            visible.extend(page)
            break
        cursor = rows[limit - 1]["id"]
        visible.extend(row for row in page if row["id"] != rows[-1]["id"])
    return visible[:limit]


async def find_chat_tool_call_by_lc_id(
    *, session_id: uuid.UUID, lc_tool_call_id: str
) -> dict[str, Any] | None:
    """투영 idempotency — 같은 LC 툴콜이 이미 기록됐는지 확인(resume replay)."""

    return await _db_select_chat_tool_call_by_lc_id(session_id, lc_tool_call_id)


async def set_session_decision(
    *,
    session_id: uuid.UUID,
    status: str | None = None,
    completion_decision: Any = _UNSET,
) -> dict[str, Any]:
    """세션 상태 머신/FLOW_GUARD 결정 전이 — runtime-only.

    ``completion_decision`` 은 None 자체가 "결정 해제"라서 sentinel 로 미지정과
    구분한다. status 와 completion_decision 중 최소 하나는 줘야 한다.
    """

    values: dict[str, Any] = {}
    if status is not None:
        values["status"] = status
    if completion_decision is not _UNSET:
        values["completion_decision"] = completion_decision
    if not values:
        raise ValueError(
            "set_session_decision 는 status 또는 completion_decision 을 요구한다."
        )

    row = await _db_update_session_fields(session_id, values)
    if row is None:
        raise _not_found("Session not found.", code="SESSION_NOT_FOUND")
    return row


SOL_MODEL = "openai:gpt-6.2-sol"


async def create_agent_run(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    model: str,
    input_summary: dict[str, Any] | None = None,
    owner_is_anonymous: bool = False,
    run_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """`agent_runs` row 생성 — runtime-only. thread_id 는 session_id 와 동일.

    세션당 활성 런 1개(부분 유니크)라 동시 시작은 409 AGENT_RUN_ALREADY_ACTIVE.
    ``run_id`` 를 주면 그 id 로 insert 한다 — 라우터가 스트림 시작 전에 헤더로 노출한
    id 와 generator 안에서 만드는 row 를 일치시키기 위함이다(#pre-stream-orphan).
    """

    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    settings = get_settings()
    if settings.agent_sol_percent and model == settings.agent_model:
        # UUID는 서버가 생성한다. 신규 대화의 분할 비율을 조정해도 진행 중인 대화는
        # 유지하며, 0은 다음 신규 런부터 기존 모델로 일괄 회귀하는 운영 스위치다.
        previous = await _db_last_agent_model(session_id)
        if previous == SOL_MODEL or (
            previous is None and session_id.int % 100 < settings.agent_sol_percent
        ):
            model = SOL_MODEL
    values: dict[str, Any] = {
        "session_id": session_id,
        "user_id": owner_user_id,
        "thread_id": session_id,
        "status": "pending",
        "model": model,
        "input_summary": dict(input_summary or {}),
    }
    if run_id is not None:
        values["id"] = run_id
    try:
        row = await _db_insert_agent_run(values)
    except IntegrityError as exc:
        sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
        if sqlstate == "23503":
            # _resolve_owner_session 성공 후 insert 커밋 전에 세션/유저가 삭제되면
            # 활성-런 유니크가 아니라 FK 위반(23503)이 난다 — 활성 런 복구 경로로
            # 보내지 말고 깔끔히 not-found 로 매핑한다(#unique-only-conflict).
            raise _not_found("Session not found.", code="SESSION_NOT_FOUND") from exc
        if sqlstate not in (None, "23505"):
            # 활성 런 부분 유니크(23505) 외의 무결성 위반은 삼키지 않고 올린다.
            raise
        raise _conflict(
            "An agent run is already active for this session.",
            code="AGENT_RUN_ALREADY_ACTIVE",
        ) from exc
    if row is None:
        # id 충돌(ON CONFLICT DO NOTHING) — 라우터 placeholder 또는 이른 interrupt 의
        # 취소 row 가 같은 id 로 먼저 만들어졌다. 그 row 를 그대로 반환해 멱등 보장한다
        # (취소 row 면 이후 mark_agent_run_running 이 None 을 돌려 런이 멈춘다).
        if run_id is not None:
            existing = await _db_select_agent_run(run_id)
            if existing is not None:
                return existing
        raise _conflict(
            "An agent run is already active for this session.",
            code="AGENT_RUN_ALREADY_ACTIVE",
        )
    return row


async def get_active_agent_run(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
) -> dict[str, Any] | None:
    """세션의 활성(pending/running/awaiting_input/interrupted) 런을 반환(없으면 None).

    라우터가 새 런 시작 전에 빠른 409 판정을 하기 위한 owner-gated 읽기. 최종
    경합은 generator 의 insert 가 부분 유니크로 막는다.
    """

    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    return await _db_select_active_agent_run(session_id)


async def finalize_agent_run(
    *, run_id: uuid.UUID, status: str
) -> dict[str, Any] | None:
    """비-terminal 런만 terminal status 로 마감. 이미 terminal(동시 cancel 등)이면 None."""

    return await _db_finalize_agent_run(run_id, status)


async def mark_agent_run_running(*, run_id: uuid.UUID) -> dict[str, Any] | None:
    """pending 런만 running 으로 표시(+started_at). 이미 cancelled/terminal 이면 None.

    스트림 시작 전에 /interrupt 가 cancelled 로 바꾼 경우, 무조건 UPDATE 가 다시
    running 으로 되살리지 못하게 한다(#startup-overwrite). None 이면 런너가 중단한다.
    """

    return await _db_mark_agent_run_running(run_id)


async def get_agent_run(
    *,
    session_id: uuid.UUID,
    run_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
) -> dict[str, Any]:
    """소유 세션의 런만 반환(아니면 404, 열거 누수 방지)."""

    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    row = await _db_select_agent_run(run_id)
    if row is None or row["session_id"] != session_id:
        raise _not_found("Agent run not found.", code="AGENT_RUN_NOT_FOUND")
    return row


_AGENT_RUN_UPDATABLE: frozenset[str] = frozenset(
    {
        "status",
        "current_step",
        "langsmith_run_id",
        "langsmith_run_url",
        "error_code",
        "error_message",
        "started_at",
        "finished_at",
    }
)


async def update_agent_run(*, run_id: uuid.UUID, **fields: Any) -> dict[str, Any]:
    """런 라이프사이클 필드 UPDATE — runtime-only. 화이트리스트 밖 키는 거부."""

    values = {
        key: value for key, value in fields.items() if key in _AGENT_RUN_UPDATABLE
    }
    unknown = set(fields) - _AGENT_RUN_UPDATABLE
    if unknown:
        raise ValueError(f"update_agent_run: 허용되지 않은 필드 {sorted(unknown)}.")
    if not values:
        raise ValueError("update_agent_run 는 최소 한 개의 갱신 필드를 요구한다.")

    row = await _db_update_agent_run(run_id, values)
    if row is None:
        raise _not_found("Agent run not found.", code="AGENT_RUN_NOT_FOUND")
    return row


async def cancel_agent_run(
    *,
    session_id: uuid.UUID,
    run_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
) -> dict[str, Any]:
    """런을 cancelled 로 전이(소유 세션만). 이미 terminal 이면 그 row 를 그대로 반환.

    조건부 UPDATE 라, interrupt 호출과 자연 종료가 겹쳐도 terminal 상태를 덮어쓰지
    않는다(idempotent).
    """

    try:
        current = await get_agent_run(
            session_id=session_id,
            run_id=run_id,
            owner_user_id=owner_user_id,
            owner_is_anonymous=owner_is_anonymous,
        )
    except ZippinException as exc:
        if getattr(exc, "code", None) != "AGENT_RUN_NOT_FOUND":
            raise
        # run_id 는 헤더로 노출됐지만 start generator 가 아직 row 를 안 만든 창에서의
        # /interrupt — 취소 의도를 cancelled 톰스톤으로 남긴다. generator 의 멱등 create
        # (ON CONFLICT id DO NOTHING)가 이 row 를 받아 mark_running→None→done(cancelled)
        # 로 멈춘다. 톰스톤은 terminal 이라 active 부분유니크를 차지하지 않아 다음 send 를
        # 막지 않고, row 를 미리 만들지 않으므로 pre-stream orphan 도 없다(#early-interrupt).
        tombstone = await _db_insert_agent_run(
            {
                "id": run_id,
                "session_id": session_id,
                "user_id": owner_user_id,
                "thread_id": session_id,
                "status": "cancelled",
                "model": get_settings().agent_model,
                "finished_at": _now(),
            }
        )
        if tombstone is not None:
            return tombstone
        # 그새 generator 가 같은 id 로 만들었다(ON CONFLICT→None) — 정상 취소 경로로.
        current = await get_agent_run(
            session_id=session_id,
            run_id=run_id,
            owner_user_id=owner_user_id,
            owner_is_anonymous=owner_is_anonymous,
        )
    row = await _db_cancel_agent_run(run_id)
    if row is None:
        # 이미 terminal(race) — 최신 row 를 다시 읽어 반환.
        refreshed = await _db_select_agent_run(run_id)
        return refreshed or current
    return row


async def claim_resumable_agent_run(
    *,
    session_id: uuid.UUID,
    run_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
) -> dict[str, Any]:
    """resume 시작 전 resumable 런을 원자적으로 점유한다(동시 resume race 방지).

    소유 세션의 런만(아니면 404). resumable 상태가 아니거나 이미 running 이면 409.
    """

    await _resolve_owner_session(
        session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    existing = await _db_select_agent_run(run_id)
    if existing is None or existing["session_id"] != session_id:
        raise _not_found("Agent run not found.", code="AGENT_RUN_NOT_FOUND")
    row = await _db_claim_resumable_agent_run(run_id)
    if row is None:
        raise _conflict(
            "Run is not resumable or already running.",
            code="AGENT_RUN_NOT_RESUMABLE",
        )
    return row


async def _db_append_pending_ui(
    run_id: uuid.UUID,
    components: list[dict[str, Any]],
    snapshot: dict[str, Any] | None,
) -> None:
    # read-modify-write(한 트랜잭션) — 한 런의 emit 은 그래프 실행상 순차라 안전.
    async with get_engine().begin() as conn:
        sel = (
            await conn.execute(
                sa.select(_AGENT_RUNS.c.pending_ui).where(_AGENT_RUNS.c.id == run_id)
            )
        ).one_or_none()
        if sel is None:
            return
        merged = list(sel.pending_ui or []) + list(components or [])
        values: dict[str, Any] = {"pending_ui": merged, "updated_at": sa.func.now()}
        if snapshot is not None:
            values["pending_judgment_snapshot"] = snapshot
        await conn.execute(
            sa.update(_AGENT_RUNS).where(_AGENT_RUNS.c.id == run_id).values(**values)
        )


async def _db_take_pending_ui(
    run_id: uuid.UUID,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    # read + clear(한 트랜잭션) — drain 후 비워 stale carry-over 를 막는다.
    async with get_engine().begin() as conn:
        sel = (
            await conn.execute(
                sa.select(
                    _AGENT_RUNS.c.pending_ui,
                    _AGENT_RUNS.c.pending_judgment_snapshot,
                ).where(_AGENT_RUNS.c.id == run_id)
            )
        ).one_or_none()
        if sel is None:
            return [], None
        await conn.execute(
            sa.update(_AGENT_RUNS)
            .where(_AGENT_RUNS.c.id == run_id)
            .values(
                pending_ui=[],
                pending_judgment_snapshot=None,
                updated_at=sa.func.now(),
            )
        )
    return list(sel.pending_ui or []), sel.pending_judgment_snapshot


async def append_pending_ui(
    *,
    run_id: uuid.UUID,
    components: list[dict[str, Any]],
    snapshot: dict[str, Any] | None = None,
) -> None:
    """A2UI 버퍼를 런에 내구적으로 누적한다(resume 생존용). runtime-only."""

    await _db_append_pending_ui(run_id, components, snapshot)


async def take_pending_ui(
    *, run_id: uuid.UUID
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """런의 내구 A2UI 버퍼를 읽고 비운다(메시지 투영 시 drain). runtime-only."""

    return await _db_take_pending_ui(run_id)


async def _db_set_run_analysis_inputs(
    run_id: uuid.UUID, payload: dict[str, Any]
) -> None:
    async with get_engine().begin() as conn:
        await conn.execute(
            sa.update(_AGENT_RUNS)
            .where(_AGENT_RUNS.c.id == run_id)
            .values(analysis_inputs=payload, updated_at=sa.func.now())
        )


async def _db_get_run_analysis_inputs(
    run_id: uuid.UUID,
) -> dict[str, Any] | None:
    async with get_engine().connect() as conn:
        sel = (
            await conn.execute(
                sa.select(_AGENT_RUNS.c.analysis_inputs).where(
                    _AGENT_RUNS.c.id == run_id
                )
            )
        ).one_or_none()
    if sel is None:
        return None
    return sel.analysis_inputs


def _to_uuid(value: Any) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


async def set_run_analysis_inputs(
    *,
    run_id: uuid.UUID,
    asset_id: uuid.UUID | None,
    address_id: uuid.UUID | None,
) -> None:
    """분석 시작 지문을 런에 내구적으로 기록한다(resume 생존용). runtime-only.

    첫 분석 도구(segment_floorplan)가 부른다. resume 로 RunContext 가 새로 생겨도
    런너가 이 값을 복원해 verdict 영속을 분석-입력 기준으로 유지한다.
    """

    await _db_set_run_analysis_inputs(
        run_id,
        {
            "asset_id": str(asset_id) if asset_id is not None else None,
            "address_id": str(address_id) if address_id is not None else None,
        },
    )


async def get_run_analysis_inputs(
    *, run_id: uuid.UUID
) -> tuple[uuid.UUID | None, uuid.UUID | None] | None:
    """런에 내구적으로 기록된 분석 시작 지문을 복원한다(없으면 None). runtime-only."""

    payload = await _db_get_run_analysis_inputs(run_id)
    if not payload:
        return None
    return _to_uuid(payload.get("asset_id")), _to_uuid(payload.get("address_id"))


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))
