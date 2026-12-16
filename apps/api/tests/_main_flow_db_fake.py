"""Stateful in-memory fake for the ``main_flow`` DB seams (CMP-DIRECT).

TEST_MODE 에서는 실 DB 에 접속하지 않는다 — ``test_leads_router`` 가
``services.leads._insert_lead`` seam 을 monkeypatch 하는 패턴의 확장으로,
``services.main_flow`` 의 모든 ``_db_*`` seam 을 같은 시그니처의 stateful
fake 로 대체한다. service 레이어의 ownership/검증/merge 로직과 라우터 경로는
실 코드 그대로 실행되고, SQL 트랜잭션 부분만 dict 저장소로 바뀐다.

fake 는 migration 0008 의 server default (status='draft', judgment_schema='{}',
created_at/updated_at/last_activity_at=now()) 와 unique(session_addresses.
session_id) upsert semantics 를 흉내낸다. 반환 dict 는 항상 복사본이다 —
RETURNING 결과가 저장소 live reference 를 노출하지 않는 실 DB 와 같게.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError

from src.services import main_flow

# main_flow 의 seam 이 이름 변경/추가되면 monkeypatch 가 즉시 실패하도록
# 명시적 목록을 유지한다 (drift 가드).
_SEAM_NAMES: tuple[str, ...] = (
    "_db_insert_session",
    "_db_advance_session_status",
    "_db_regress_session_status",
    "_db_merge_judgment_schema",
    "_db_select_session",
    "_db_list_sessions",
    "_db_clear_owner_sessions_expiry",
    "_db_set_session_verdict_if_inputs",
    "_db_clear_session_expiry",
    "_db_select_session_address",
    "_db_upsert_session_address",
    "_db_insert_floorplan_upload",
    "_db_insert_and_link_floorplan_asset",
    "_db_select_selected_floorplan_asset",
    "_db_update_floorplan_asset_dimensions",
    "_db_count_session_floorplan_assets",
    "_db_search_floorplan_catalog",
    "_db_select_candidate_revision_keys",
    "_db_insert_floorplan_candidates",
    "_db_insert_chat_message",
    "_db_select_chat_message",
    "_db_select_chat_tool_call",
    "_db_insert_chat_tool_call",
    "_db_complete_chat_tool_call",
    # agent projection / runs (CMP-DIRECT)
    "_db_select_chat_message_by_lc_id",
    "_db_select_chat_tool_call_by_lc_id",
    "_db_history_plans",
    "_db_list_chat_messages",
    "_db_update_session_fields",
    "_db_insert_agent_run",
    "_db_last_agent_model",
    "_db_select_agent_run",
    "_db_select_active_agent_run",
    "_db_mark_agent_run_running",
    "_db_update_agent_run",
    "_db_cancel_agent_run",
    "_db_finalize_agent_run",
    "_db_claim_resumable_agent_run",
    "_db_append_pending_ui",
    "_db_take_pending_ui",
    "_db_set_run_analysis_inputs",
    "_db_get_run_analysis_inputs",
)

# agent_runs 의 활성(=세션당 1개 부분 유니크) 상태 집합.
_ACTIVE_RUN_STATUSES: frozenset[str] = frozenset(
    {"pending", "running", "awaiting_input", "interrupted"}
)


class _FakeDbError(Exception):
    """psycopg 의 .sqlstate 를 흉내내는 orig — 호출자가 유니크/FK 위반을 구분."""

    def __init__(self, message: str, sqlstate: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def _fake_integrity_error(message: str, sqlstate: str = "23505") -> IntegrityError:
    # 기본 23505(unique_violation) — 활성 런/lc-id 부분 유니크 위반 재현용.
    return IntegrityError(message, None, _FakeDbError(message, sqlstate))


def _now() -> datetime:
    return datetime.now(UTC)


class FakeMainFlowDb:
    """Phase A 테이블의 dict 저장소 — seam 함수와 1:1 메서드."""

    def __init__(self) -> None:
        self.sessions: dict[uuid.UUID, dict[str, Any]] = {}
        self.session_addresses: dict[uuid.UUID, dict[str, Any]] = {}
        self.floorplan_uploads: dict[uuid.UUID, dict[str, Any]] = {}
        self.floorplan_assets: dict[uuid.UUID, dict[str, Any]] = {}
        # 내부 보유 도면 카탈로그(floorplans). 기본 비어 있음(미큐레이션).
        self.floorplans: dict[uuid.UUID, dict[str, Any]] = {}
        # (session_id, lookup_revision, floorplan_id) -> row
        self.floorplan_candidates: dict[
            tuple[uuid.UUID, int, uuid.UUID | None], dict[str, Any]
        ] = {}
        self.chat_messages: dict[uuid.UUID, dict[str, Any]] = {}
        self.chat_tool_calls: dict[uuid.UUID, dict[str, Any]] = {}
        self.agent_runs: dict[uuid.UUID, dict[str, Any]] = {}
        # sessions.status forward-only 전이 이력 (append-only). 각 항목:
        # {session_id, from_status, to_status, reason, run_id, occurred_at}.
        self.session_status_events: list[dict[str, Any]] = []

    # -- helpers ---------------------------------------------------------

    def _touch_session(self, session_id: uuid.UUID) -> None:
        row = self.sessions[session_id]
        now = _now()
        row["last_activity_at"] = now
        row["updated_at"] = now

    # -- sessions --------------------------------------------------------

    async def _db_insert_session(self, values: dict[str, Any]) -> dict[str, Any]:
        now = _now()
        row: dict[str, Any] = {
            "id": uuid.uuid4(),
            "user_id": values["user_id"],
            "status": "draft",
            "address_id": None,
            "selected_floorplan_id": None,
            "selected_floorplan_upload_id": None,
            "selected_floorplan_asset_id": None,
            "judgment_schema": {},
            "judgment_schema_version": values.get("judgment_schema_version"),
            "completion_decision": None,
            "rule_eval_result": None,
            "rule_evaluated_at": None,
            "last_activity_at": now,
            "expires_at": values.get("expires_at"),
            "created_at": now,
            "updated_at": now,
        }
        self.sessions[row["id"]] = row
        self.session_status_events.append(
            {
                "session_id": row["id"],
                "from_status": None,
                "to_status": "draft",
                "reason": "session_created",
                "run_id": None,
                "occurred_at": now,
            }
        )
        return dict(row)

    async def _db_advance_session_status(
        self,
        session_id: uuid.UUID,
        target: str,
        *,
        reason: str | None,
        run_id: uuid.UUID | None,
        only_if_live_selection: bool = False,
        only_if_rule_eval: bool = False,
        only_if_selected_asset: Any = main_flow._UNSET,
    ) -> dict[str, Any] | None:
        """마일스톤 이벤트(단계별 1회) + forward-only status(real seam 미러).

        reference-scope 트리거는 미적용. status 가 이미 더 높아도 마일스톤 이벤트는
        단계별 1회 기록하고(중복 방지), status 는 더 높을 때만 전진한다.
        only_if_live_selection(선택 생존)/only_if_rule_eval(판정 존재)/
        only_if_selected_asset(선택 도면 불변) 가드는 real seam 미러 — 조건 미충족이면
        이벤트·전진 모두 생략.
        """

        rank = {name: i for i, name in enumerate(main_flow.STATUS_ORDER)}
        row = self.sessions.get(session_id)
        if row is None or row["status"] in ("expired", "deleted"):
            return None
        if only_if_live_selection and not main_flow._has_live_selection(
            row.get("judgment_schema")
        ):
            return None
        if only_if_rule_eval and row.get("rule_eval_result") is None:
            return None
        if (
            only_if_selected_asset is not main_flow._UNSET
            and row.get("selected_floorplan_asset_id") != only_if_selected_asset
        ):
            return None
        from_status = row["status"]
        already = any(
            e["session_id"] == session_id and e["to_status"] == target
            for e in self.session_status_events
        )
        if not already:
            self.session_status_events.append(
                {
                    "session_id": session_id,
                    "from_status": from_status,
                    "to_status": target,
                    "reason": reason,
                    "run_id": run_id,
                    "occurred_at": _now(),
                }
            )
        if rank.get(from_status, -1) >= rank[target]:
            return None
        row["status"] = target
        self._touch_session(session_id)
        return dict(row)

    async def _db_regress_session_status(
        self,
        session_id: uuid.UUID,
        target: str,
        *,
        reason: str | None,
        only_if_no_selection: bool = False,
        clear_rule_eval: bool = False,
        only_if_selected_asset: Any = main_flow._UNSET,
    ) -> dict[str, Any] | None:
        """status 명시적 후퇴(재개 전용, real seam 미러) — 재개 이벤트는 매번 기록.

        종료 상태와 handoff 는 건드리지 않고, 현재가 target 이하면 no-op(None).
        only_if_no_selection 이면 현재 judgment_schema 에 살아 있는 선택이 있을 때
        되돌리지 않는다(동시 PATCH 방어). clear_rule_eval 이면 되돌리며 stale 판정도
        함께 비운다. only_if_selected_asset 이 오면 선택 도면이 다를 때 되돌리지
        않는다(real seam 미러).
        """

        rank = {name: i for i, name in enumerate(main_flow.STATUS_ORDER)}
        row = self.sessions.get(session_id)
        if row is None or row["status"] in ("expired", "deleted", "handoff"):
            return None
        from_status = row["status"]
        if rank.get(from_status, -1) <= rank[target]:
            return None
        if only_if_no_selection and main_flow._has_live_selection(
            row.get("judgment_schema")
        ):
            return None
        if (
            only_if_selected_asset is not main_flow._UNSET
            and row.get("selected_floorplan_asset_id") != only_if_selected_asset
        ):
            return None
        self.session_status_events.append(
            {
                "session_id": session_id,
                "from_status": from_status,
                "to_status": target,
                "reason": reason,
                "run_id": None,
                "occurred_at": _now(),
            }
        )
        row["status"] = target
        if clear_rule_eval:
            row["rule_eval_result"] = None
            row["rule_evaluated_at"] = None
        self._touch_session(session_id)
        return dict(row)

    async def _db_merge_judgment_schema(
        self,
        session_id: uuid.UUID,
        *,
        patch: dict[str, Any],
        validate_selection: bool = False,
        expected_asset_id: Any = main_flow._UNSET,
        expected_address_fingerprint: str | None = None,
        expected_fields: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], bool] | str | None:
        """판단스키마 병합 + 원자 선택 검증/프루닝 + rule_eval 무효화(real seam 미러).

        real 은 FOR UPDATE 단일 트랜잭션 — fake 는 단일 스레드라 그대로 순차 수행.
        validate_selection / expected_asset_id 검증 실패는 쓰기 없이 sentinel 반환
        (real 과 동일).
        """

        row = self.sessions.get(session_id)
        if row is None:
            return None
        if (
            expected_asset_id is not main_flow._UNSET
            and row.get("selected_floorplan_asset_id") != expected_asset_id
        ):
            return main_flow._MERGE_INPUT_STALE
        current = row.get("judgment_schema")
        if expected_address_fingerprint is not None:
            addr = await self._db_select_session_address(session_id)
            if (
                main_flow.report_content.address_fingerprint(addr)
                != expected_address_fingerprint
            ):
                return main_flow._MERGE_INPUT_STALE
        if not main_flow._fields_match(current, expected_fields):
            return main_flow._MERGE_INPUT_STALE
        merged: dict[str, Any] = dict(current) if isinstance(current, dict) else {}
        merged.update(patch)
        if validate_selection:
            walls_ok, windows_ok = main_flow._selectable_selection_ids(merged)
            for key, valid_ids in (
                ("selected_walls", walls_ok),
                ("selected_windows", windows_ok),
            ):
                requested = patch.get(key)
                if isinstance(requested, list) and any(
                    rid not in valid_ids for rid in requested
                ):
                    return main_flow._MERGE_SELECTION_STALE
        selection_pruned = False
        if "wall_objects" in patch or "window_objects" in patch:
            selection_pruned = main_flow._prune_selections_inplace(merged)
        row["judgment_schema"] = merged
        if any(
            key in patch
            for key in (
                "selected_walls",
                "wall_objects",
                "selected_windows",
                "window_objects",
                "register_request",
                "register_supplement",
            )
        ):
            row["rule_eval_result"] = None
            row["rule_evaluated_at"] = None
        self._touch_session(session_id)
        return merged, selection_pruned

    async def _db_select_session(self, session_id: uuid.UUID) -> dict[str, Any] | None:
        row = self.sessions.get(session_id)
        return self._visible(row) if row is not None else None

    def _visible(self, row):
        asset = self.floorplan_assets.get(row.get("selected_floorplan_asset_id")) or {}
        return main_flow._visible_session(
            {
                **row,
                "_selected_key": asset.get("object_key"),
                "_selected_width": asset.get("width_px"),
                "_selected_height": asset.get("height_px"),
            }
        )

    async def _db_clear_owner_sessions_expiry(self, owner_user_id: uuid.UUID) -> None:
        for row in self.sessions.values():
            if row["user_id"] == owner_user_id and row.get("expires_at") is not None:
                row["expires_at"] = None
                row["updated_at"] = _now()

    async def _db_list_sessions(
        self, owner_user_id: uuid.UUID, limit: int
    ) -> list[dict[str, Any]]:
        rows = [
            r
            for r in self.sessions.values()
            if r["user_id"] == owner_user_id and r.get("status") != "deleted"
        ]
        rows.sort(key=lambda r: r["last_activity_at"], reverse=True)
        result: list[dict[str, Any]] = []
        for stored in rows[:limit]:
            row = self._visible(stored)
            row["address"] = next(
                (
                    dict(address)
                    for address in self.session_addresses.values()
                    if address["session_id"] == stored["id"]
                ),
                None,
            )
            result.append(row)
        return result

    async def _db_clear_session_expiry(self, session_id: uuid.UUID) -> dict[str, Any]:
        row = self.sessions[session_id]
        row["expires_at"] = None
        row["updated_at"] = _now()
        return dict(row)

    # -- session_addresses -------------------------------------------------

    async def _db_select_session_address(
        self, session_id: uuid.UUID
    ) -> dict[str, Any] | None:
        for row in self.session_addresses.values():
            if row["session_id"] == session_id:
                return dict(row)
        return None

    async def _db_upsert_session_address(
        self,
        address_values: dict[str, Any],
        *,
        session_id: uuid.UUID,
        expected_revision: str | None = None,
    ) -> dict[str, Any]:
        existing = next(
            (
                row
                for row in self.session_addresses.values()
                if row["session_id"] == session_id
            ),
            None,
        )
        if expected_revision is not None:
            from src.services.work_floorplans import address_revision

            if existing is None or address_revision(existing) != expected_revision:
                raise main_flow.stale_work_floorplan()
        location_changed = existing is not None and main_flow.unit_location_changed(
            existing, address_values
        )
        register_changed = existing is not None and (
            main_flow.report_content.address_fingerprint(existing)
            != main_flow.report_content.address_fingerprint(address_values)
        )
        # migration 0016 trg_session_addresses_invalidate_verdict 미러: INSERT(새 주소)는
        # 항상, UPDATE 는 식별 주소 필드가 실제로 바뀔 때만 verdict 를 무효화한다. 같은
        # 주소 재확인(no-op upsert)은 리포트를 떨어뜨리지 않는다(#address-noop-update).
        _ADDRESS_FIELDS = (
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
        if existing is None:
            row: dict[str, Any] = {
                "id": uuid.uuid4(),
                "normalized_at": None,
                "created_at": _now(),
                **address_values,
            }
            self.session_addresses[row["id"]] = row
            address_changed = True
        else:
            # ON CONFLICT (session_id) DO UPDATE — id/created_at/normalized_at
            # 은 보존된다 (set 절 밖).
            merged = {
                key: value
                for key, value in address_values.items()
                if key not in ("session_id", "user_id")
            }
            address_changed = any(
                existing.get(f) != merged.get(f, existing.get(f))
                for f in _ADDRESS_FIELDS
            )
            existing.update(merged)
            row = existing

        session = self.sessions[session_id]
        session["address_id"] = row["id"]
        if register_changed:
            schema = dict(session.get("judgment_schema") or {})
            schema.pop("register_request", None)
            schema.pop("register_supplement", None)
            session["judgment_schema"] = schema
        asset = self.floorplan_assets.get(session.get("selected_floorplan_asset_id"))
        if (
            location_changed
            and asset
            and asset["object_key"].startswith(
                f"{address_values['user_id']}/{session_id}/work/"
            )
        ):
            session["selected_floorplan_asset_id"] = None
            session["judgment_schema"] = {
                k: v
                for k, v in (session["judgment_schema"] or {}).items()
                if k not in main_flow._FLOORPLAN_ANALYSIS_KEYS
                and k != "judgment_values"
            }
            if session["status"] not in {"handoff", "expired", "deleted"}:
                session["status"] = "address_ready"
        # status(draft→address_ready) 전이는 public upsert_session_address 가
        # advance_session_status 로 처리한다(real seam 미러) — 여기선 포인터만.
        if address_changed:
            session["rule_eval_result"] = None
            session["rule_evaluated_at"] = None
            session["completion_decision"] = None
        self._touch_session(session_id)
        return dict(row)

    # -- floorplan_uploads -------------------------------------------------

    async def _db_insert_floorplan_upload(
        self, values: dict[str, Any], *, session_id: uuid.UUID
    ) -> dict[str, Any]:
        now = _now()
        row: dict[str, Any] = {
            "id": uuid.uuid4(),
            "original_asset_id": None,
            "status": "uploaded",
            "created_at": now,
            "updated_at": now,
            **values,
        }
        self.floorplan_uploads[row["id"]] = row
        self._touch_session(session_id)
        return dict(row)

    # -- floorplan_assets --------------------------------------------------

    async def _db_insert_and_link_floorplan_asset(
        self,
        session_id: uuid.UUID,
        asset_values: dict[str, Any],
        *,
        expected_work_address: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """asset insert + 세션 링크(+교체 리셋·배지 재개) 원자 수행(real seam 미러,
        #atomic-asset-link) — 세션이 없으면 asset 을 남기지 않고 404(전체 롤백 미러).
        링크된 적 없는 고아 asset row 가 없어야 floorplan_replaced 파생(row 수)이
        건전하다."""

        session = self.sessions.get(session_id)
        if session is None:
            raise main_flow._not_found("Session not found.", code="SESSION_NOT_FOUND")
        if expected_work_address is not None:
            address = await self._db_select_session_address(session_id)
            if (
                not address
                or self._visible(session).get("selected_floorplan_asset_id")
                or any(address.get(k) != v for k, v in expected_work_address.items())
            ):
                raise main_flow.stale_work_floorplan()
        now = _now()
        asset: dict[str, Any] = {
            "id": uuid.uuid4(),
            "floorplan_id": None,
            "floorplan_upload_id": None,
            "session_id": None,
            "owner_user_id": None,
            "sha256_hex": None,
            "width_px": None,
            "height_px": None,
            "page_count": None,
            "scan_status": "pending",
            "created_at": now,
            "updated_at": now,
            **asset_values,
        }
        self.floorplan_assets[asset["id"]] = asset
        replaced = self._link_session_floorplan_asset(session, asset["id"])
        self._touch_session(session_id)
        return dict(asset), replaced

    def _link_session_floorplan_asset(
        self, row: dict[str, Any], asset_id: uuid.UUID
    ) -> bool:
        """세션 포인터 링크 + 교체 리셋·배지 재개(real seam 의 링크 구간 미러)."""

        prior = row.get("selected_floorplan_asset_id")
        replaced = prior is not None and prior != asset_id
        row["selected_floorplan_asset_id"] = asset_id
        # 단일 소스 불변식(real seam 미러, #single-floorplan-source).
        row["selected_floorplan_id"] = None
        row["selected_floorplan_upload_id"] = None
        if prior != asset_id:
            # 재업로드(다른 asset 에서 갈아타기) — 이전 도면의 분석 산출을 제거한다
            # (real seam 미러, #floorplan-replace-reset). 첫 연결(None→asset)엔 지울
            # 분석이 없다.
            js = row.get("judgment_schema")
            if replaced and isinstance(js, dict):
                row["judgment_schema"] = {
                    k: v
                    for k, v in js.items()
                    if k not in main_flow._FLOORPLAN_ANALYSIS_KEYS
                }
                old = self.floorplan_assets.get(prior) or {}
                if main_flow.retired_work_plan(old.get("object_key")):
                    row["judgment_schema"].pop("judgment_values", None)
            # migration 0016 trg_sessions_invalidate_verdict 미러(포인터 변경).
            row["rule_eval_result"] = None
            row["rule_evaluated_at"] = None
            row["completion_decision"] = None
        if replaced:
            # 배지 재개도 링크와 같은 '트랜잭션'에서(real seam 미러, #atomic-replace-
            # reopen) — 종료/handoff 불변, 현재가 floorplan_selected 이하면 no-op,
            # 재개 이벤트는 매번 기록(_db_regress_session_status 와 같은 규칙).
            rank = {name: i for i, name in enumerate(main_flow.STATUS_ORDER)}
            current = row["status"]
            if (
                current not in ("expired", "deleted", "handoff")
                and rank.get(current, -1) > rank["floorplan_selected"]
            ):
                self.session_status_events.append(
                    {
                        "session_id": row["id"],
                        "from_status": current,
                        "to_status": "floorplan_selected",
                        "reason": "floorplan_replaced",
                        "run_id": None,
                        "occurred_at": _now(),
                    }
                )
                row["status"] = "floorplan_selected"
        return replaced

    async def _db_select_selected_floorplan_asset(
        self, session_id: uuid.UUID
    ) -> dict[str, Any] | None:
        session = self.sessions.get(session_id)
        if session is None:
            return None
        asset_id = session.get("selected_floorplan_asset_id")
        if asset_id is None:
            return None
        row = self.floorplan_assets.get(asset_id)
        return dict(row) if row is not None else None

    async def _db_update_floorplan_asset_dimensions(
        self, asset_id: uuid.UUID, *, width_px: int, height_px: int
    ) -> None:
        row = self.floorplan_assets.get(asset_id)
        if row is not None:
            row["width_px"] = width_px
            row["height_px"] = height_px

    async def _db_count_session_floorplan_assets(self, session_id: uuid.UUID) -> int:
        # 세션의 asset row 수(real seam 미러) — 교체는 삭제 없는 대체라 업로드마다
        # 누적되고, 2개째부터가 곧 교체 이력이다(#legacy-judgment-freshness).
        return sum(
            1 for a in self.floorplan_assets.values() if a["session_id"] == session_id
        )

    async def _db_search_floorplan_catalog(
        self, *, apartment_name: str, building_dong: str | None, limit: int
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in self.floorplans.values():
            if r.get("visibility") != "public_catalog":
                continue
            if r.get("quality_status") != "verified":
                continue
            if apartment_name.lower() not in (r.get("apartment_name") or "").lower():
                continue
            if building_dong and r.get("building_dong") != building_dong:
                continue
            out.append(dict(r))
        return out[:limit]

    # -- floorplan_candidates ----------------------------------------------

    async def _db_select_candidate_revision_keys(
        self, session_id: uuid.UUID, lookup_revision: int
    ) -> tuple[set[uuid.UUID], set[int]]:
        floorplan_ids: set[uuid.UUID] = set()
        ranks: set[int] = set()
        for (sid, rev, fp_id), row in self.floorplan_candidates.items():
            if sid == session_id and rev == lookup_revision:
                if fp_id is not None:
                    floorplan_ids.add(fp_id)
                ranks.add(row["rank"])
        return floorplan_ids, ranks

    async def _db_insert_floorplan_candidates(
        self, rows: list[dict[str, Any]], *, session_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        now = _now()
        saved: list[dict[str, Any]] = []
        for values in rows:
            row: dict[str, Any] = {
                "id": uuid.uuid4(),
                "selected_at": None,
                "rejected_at": None,
                "created_at": now,
                **values,
            }
            key = (row["session_id"], row["lookup_revision"], row["floorplan_id"])
            self.floorplan_candidates[key] = row
            saved.append(dict(row))
        self._touch_session(session_id)
        return saved

    # -- chat_messages -------------------------------------------------------

    async def _db_insert_chat_message(
        self, values: dict[str, Any], *, session_id: uuid.UUID
    ) -> dict[str, Any]:
        # 부분 유니크(session_id, metadata->>'lc_message_id') 백스톱 — resume race.
        lc_id = (values.get("metadata") or {}).get("lc_message_id")
        if lc_id is not None and any(
            r["session_id"] == values["session_id"]
            and (r.get("metadata") or {}).get("lc_message_id") == lc_id
            for r in self.chat_messages.values()
        ):
            raise _fake_integrity_error("duplicate lc_message_id")
        row: dict[str, Any] = {
            "id": uuid.uuid4(),
            "created_at": _now(),
            **values,
        }
        self.chat_messages[row["id"]] = row
        self._touch_session(session_id)
        return dict(row)

    async def _db_select_chat_message(
        self, message_id: uuid.UUID
    ) -> dict[str, Any] | None:
        row = self.chat_messages.get(message_id)
        return dict(row) if row is not None else None

    async def _db_select_chat_message_by_lc_id(
        self, session_id: uuid.UUID, lc_message_id: str
    ) -> dict[str, Any] | None:
        for row in self.chat_messages.values():
            if (
                row["session_id"] == session_id
                and (row.get("metadata") or {}).get("lc_message_id") == lc_message_id
            ):
                return dict(row)
        return None

    async def _db_history_plans(self, session_id):
        return sorted(
            (asset["created_at"], main_flow.retired_work_plan(asset["object_key"]))
            for asset in self.floorplan_assets.values()
            if asset.get("session_id") == session_id
        )

    async def _db_list_chat_messages(
        self, session_id: uuid.UUID, limit: int, after_id: uuid.UUID | None = None
    ) -> list[dict[str, Any]]:
        rows = [
            r
            for r in self.chat_messages.values()
            if r["session_id"] == session_id and r.get("role") in ("user", "assistant")
        ]
        # (created_at, id) 전순서 — 실제 쿼리와 같은 정렬·커서 비교(동률 타임스탬프 포함).
        rows.sort(key=lambda r: (r.get("created_at"), r["id"]))
        if after_id is not None:
            anchor = self.chat_messages.get(after_id)
            if anchor is not None and anchor["session_id"] == session_id:
                cursor = (anchor.get("created_at"), anchor["id"])
                rows = [r for r in rows if (r.get("created_at"), r["id"]) > cursor]
        return [dict(r) for r in rows[:limit]]

    # -- chat_tool_calls -----------------------------------------------------

    async def _db_select_chat_tool_call(
        self, tool_call_id: uuid.UUID
    ) -> dict[str, Any] | None:
        row = self.chat_tool_calls.get(tool_call_id)
        return dict(row) if row is not None else None

    async def _db_select_chat_tool_call_by_lc_id(
        self, session_id: uuid.UUID, lc_tool_call_id: str
    ) -> dict[str, Any] | None:
        for row in self.chat_tool_calls.values():
            if (
                row["session_id"] == session_id
                and (row.get("metadata") or {}).get("lc_tool_call_id")
                == lc_tool_call_id
            ):
                return dict(row)
        return None

    async def _db_insert_chat_tool_call(
        self, values: dict[str, Any], *, session_id: uuid.UUID
    ) -> dict[str, Any]:
        # 부분 유니크(session_id, metadata->>'lc_tool_call_id') 백스톱 — resume race.
        lc_id = (values.get("metadata") or {}).get("lc_tool_call_id")
        if lc_id is not None and any(
            r["session_id"] == values["session_id"]
            and (r.get("metadata") or {}).get("lc_tool_call_id") == lc_id
            for r in self.chat_tool_calls.values()
        ):
            raise _fake_integrity_error("duplicate lc_tool_call_id")
        row: dict[str, Any] = {
            "id": uuid.uuid4(),
            "output": None,
            "output_summary": None,
            "error_code": None,
            "error_message": None,
            "duration_ms": None,
            "started_at": _now(),
            "completed_at": None,
            **values,
        }
        self.chat_tool_calls[row["id"]] = row
        self._touch_session(session_id)
        return dict(row)

    async def _db_complete_chat_tool_call(
        self,
        tool_call_id: uuid.UUID,
        values: dict[str, Any],
        *,
        session_id: uuid.UUID,
    ) -> dict[str, Any] | None:
        row = self.chat_tool_calls.get(tool_call_id)
        # UPDATE ... WHERE id = :id AND status = 'started' 와 동일 semantics.
        if row is None or row["status"] != "started":
            return None
        row.update(values)
        row["completed_at"] = _now()
        self._touch_session(session_id)
        return dict(row)

    # -- sessions (service-field update) ------------------------------------

    async def _db_update_session_fields(
        self, session_id: uuid.UUID, values: dict[str, Any]
    ) -> dict[str, Any] | None:
        row = self.sessions.get(session_id)
        if row is None:
            return None
        # migration 0016 trg_sessions_invalidate_verdict 미러: 입력 포인터가 바뀌면
        # 영속된 verdict 를 무효화한다(#verdict-input-consistency).
        pointer_keys = (
            "address_id",
            "selected_floorplan_id",
            "selected_floorplan_upload_id",
            "selected_floorplan_asset_id",
        )
        pointer_changed = any(
            k in values and values[k] != row.get(k) for k in pointer_keys
        )
        row.update(values)
        if pointer_changed:
            row["rule_eval_result"] = None
            row["rule_evaluated_at"] = None
            row["completion_decision"] = None
        self._touch_session(session_id)
        return dict(row)

    async def _db_set_session_verdict_if_inputs(
        self,
        session_id: uuid.UUID,
        values: dict[str, Any],
        expected_asset_id: Any,
        expected_address_id: Any,
        expected_selected_walls: Any = main_flow._UNSET,
        expected_selected_windows: Any = main_flow._UNSET,
        expected_address_fingerprint: str | None = None,
        expected_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        row = self.sessions.get(session_id)
        if row is None:
            return None
        # _UNSET 인 입력은 검사 생략(main_flow._UNSET 미러).
        if (
            expected_asset_id is not main_flow._UNSET
            and row.get("selected_floorplan_asset_id") != expected_asset_id
        ):
            return None
        if (
            expected_address_id is not main_flow._UNSET
            and row.get("address_id") != expected_address_id
        ):
            return None
        if expected_address_fingerprint is not None:
            addr = await self._db_select_session_address(session_id)
            if (
                main_flow.report_content.address_fingerprint(addr)
                != expected_address_fingerprint
            ):
                return None
        if not main_flow._fields_match(row.get("judgment_schema"), expected_fields):
            return None
        # 평가가 읽은 선택 스냅숏과 현재 저장 선택이 같을 때만 쓴다(real seam 미러,
        # #verdict-selection-fingerprint).
        for expected, key in (
            (expected_selected_walls, "selected_walls"),
            (expected_selected_windows, "selected_windows"),
        ):
            if expected is not main_flow._UNSET and (
                main_flow._stored_selection(row.get("judgment_schema"), key) != expected
            ):
                return None
        row.update(values)
        row["updated_at"] = _now()
        return dict(row)

    # -- agent_runs ----------------------------------------------------------

    async def _db_insert_agent_run(
        self, values: dict[str, Any]
    ) -> dict[str, Any] | None:
        # ON CONFLICT (id) DO NOTHING — 같은 id 가 이미 있으면 None(멱등 재생성).
        run_id = values.get("id")
        if run_id is not None and run_id in self.agent_runs:
            return None
        # 세션당 활성 런 1개 부분 유니크 백스톱.
        if any(
            r["session_id"] == values["session_id"]
            and r["status"] in _ACTIVE_RUN_STATUSES
            for r in self.agent_runs.values()
        ):
            raise _fake_integrity_error("agent run already active for session")
        now = _now()
        row: dict[str, Any] = {
            "id": uuid.uuid4(),
            "status": "pending",
            "current_step": None,
            "langsmith_run_id": None,
            "langsmith_run_url": None,
            "error_code": None,
            "error_message": None,
            "input_summary": {},
            "pending_ui": [],
            "pending_judgment_snapshot": None,
            "analysis_inputs": None,
            "started_at": None,
            "finished_at": None,
            "created_at": now,
            "updated_at": now,
            **values,
        }
        self.agent_runs[row["id"]] = row
        return dict(row)

    async def _db_last_agent_model(self, session_id: uuid.UUID) -> str | None:
        for row in reversed(self.agent_runs.values()):
            if row["session_id"] == session_id and row["started_at"] is not None:
                return row["model"]
        return None

    async def _db_select_agent_run(self, run_id: uuid.UUID) -> dict[str, Any] | None:
        row = self.agent_runs.get(run_id)
        return dict(row) if row is not None else None

    async def _db_update_agent_run(
        self, run_id: uuid.UUID, values: dict[str, Any]
    ) -> dict[str, Any] | None:
        row = self.agent_runs.get(run_id)
        if row is None:
            return None
        row.update(values)
        row["updated_at"] = _now()
        return dict(row)

    async def _db_select_active_agent_run(
        self, session_id: uuid.UUID
    ) -> dict[str, Any] | None:
        rows = [
            row
            for row in self.agent_runs.values()
            if row["session_id"] == session_id and row["status"] in _ACTIVE_RUN_STATUSES
        ]
        if not rows:
            return None
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return dict(rows[0])

    async def _db_mark_agent_run_running(
        self, run_id: uuid.UUID
    ) -> dict[str, Any] | None:
        # 조건부: status == 'pending' → running.
        row = self.agent_runs.get(run_id)
        if row is None or row["status"] != "pending":
            return None
        row["status"] = "running"
        row["started_at"] = _now()
        row["updated_at"] = _now()
        return dict(row)

    async def _db_cancel_agent_run(self, run_id: uuid.UUID) -> dict[str, Any] | None:
        # 조건부: status NOT IN terminal → cancelled.
        row = self.agent_runs.get(run_id)
        if row is None or row["status"] in {"succeeded", "failed", "cancelled"}:
            return None
        row["status"] = "cancelled"
        row["finished_at"] = _now()
        row["updated_at"] = _now()
        return dict(row)

    async def _db_finalize_agent_run(
        self, run_id: uuid.UUID, status: str
    ) -> dict[str, Any] | None:
        # 조건부: status NOT IN terminal → 주어진 terminal status.
        row = self.agent_runs.get(run_id)
        if row is None or row["status"] in {"succeeded", "failed", "cancelled"}:
            return None
        row["status"] = status
        row["finished_at"] = _now()
        row["updated_at"] = _now()
        return dict(row)

    async def _db_claim_resumable_agent_run(
        self, run_id: uuid.UUID
    ) -> dict[str, Any] | None:
        # 조건부 UPDATE: status IN (awaiting_input, interrupted) → running.
        row = self.agent_runs.get(run_id)
        if row is None or row["status"] not in {"awaiting_input", "interrupted"}:
            return None
        row["status"] = "running"
        row["started_at"] = _now()
        row["updated_at"] = _now()
        row["finished_at"] = None
        row["error_code"] = None
        row["error_message"] = None
        return dict(row)

    async def _db_append_pending_ui(
        self,
        run_id: uuid.UUID,
        components: list[dict[str, Any]],
        snapshot: dict[str, Any] | None,
    ) -> None:
        row = self.agent_runs.get(run_id)
        if row is None:
            return
        row["pending_ui"] = list(row.get("pending_ui") or []) + list(components or [])
        if snapshot is not None:
            row["pending_judgment_snapshot"] = snapshot
        row["updated_at"] = _now()

    async def _db_take_pending_ui(
        self, run_id: uuid.UUID
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        row = self.agent_runs.get(run_id)
        if row is None:
            return [], None
        ui = list(row.get("pending_ui") or [])
        snap = row.get("pending_judgment_snapshot")
        row["pending_ui"] = []
        row["pending_judgment_snapshot"] = None
        row["updated_at"] = _now()
        return ui, snap

    async def _db_set_run_analysis_inputs(
        self, run_id: uuid.UUID, payload: dict[str, Any]
    ) -> None:
        row = self.agent_runs.get(run_id)
        if row is None:
            return
        row["analysis_inputs"] = dict(payload)
        row["updated_at"] = _now()

    async def _db_get_run_analysis_inputs(
        self, run_id: uuid.UUID
    ) -> dict[str, Any] | None:
        row = self.agent_runs.get(run_id)
        if row is None:
            return None
        payload = row.get("analysis_inputs")
        return dict(payload) if payload is not None else None


def install_main_flow_fake(monkeypatch) -> FakeMainFlowDb:
    """``main_flow`` 의 모든 ``_db_*`` seam 을 fake 로 대체하고 fake 를 반환."""

    fake = FakeMainFlowDb()
    for name in _SEAM_NAMES:
        # raising=True (default) — main_flow 쪽 seam 이름이 바뀌면 즉시 실패.
        monkeypatch.setattr(main_flow, name, getattr(fake, name))
    return fake
