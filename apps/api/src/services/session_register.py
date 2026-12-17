"""Link an issued register to one confirmed unit, without relying on a second model call."""

from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ..errors import ZippinException
from ..logging import get_logger
from . import home_check, main_flow, report_content, unit_address

log = get_logger("zippin.session_register")
_tasks: set[asyncio.Task[None]] = set()
_STATUS = {
    "querying": "건축물대장을 조회하고 있어요.",
    "needs_input": "건축물대장 조회에 추가 확인이 필요해요.",
    "failed": "건축물대장을 확인하지 못했어요. 동·호수를 확인한 뒤 다시 시도해 주세요.",
    "completed": "건축물대장을 확인했어요.",
}


def current_request(
    js: dict[str, Any], address: dict[str, Any] | None
) -> dict[str, Any] | None:
    req = js.get("register_request")
    if not isinstance(req, dict) or not address or not unit_address.can_issue(address):
        return None
    if req.get("address_fingerprint") != report_content.address_fingerprint(address):
        return None
    status = req.get("status")
    if not isinstance(status, str) or (status != "starting" and status not in _STATUS):
        return None
    if status in ("querying", "needs_input", "completed") or req.get("home_check_id"):
        try:
            uuid.UUID(str(req["home_check_id"]))
        except (KeyError, ValueError):
            return None
    return req


def _matches(address: dict[str, Any] | None, road: Any, dong: Any, ho: Any) -> bool:
    return bool(
        address
        and unit_address.can_issue(address)
        and unit_address.normalize(road)
        == unit_address.normalize(address["road_address"])
        and (
            dong in (None, "")
            if unit_address.dong_absent(address)
            else unit_address.dong_number(dong)
            == unit_address.dong_number(address.get("building_dong"))
        )
        and unit_address.unit_number(ho) == unit_address.unit_number(address["unit_ho"])
    )


def _change_date_key(value: Any) -> tuple[int, int, int]:
    match = re.search(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})", str(value or ""))
    return (int(match[1]), int(match[2]), int(match[3])) if match else (0, 0, 0)


def _history(row: dict[str, Any]) -> list[dict[str, Any]]:
    labels = {"exclusive": "전유부", "heading": "표제부"}
    entries = [
        {
            "date": e.get("date"),
            "reason": e.get("reason"),
            "source": labels.get(str(e.get("source")), "대장"),
        }
        for e in home_check.present_change_history(
            [
                item
                for item in row.get("change_list") or []
                if isinstance(item, dict) and item.get("source") == "exclusive"
            ]
        )
    ]
    return sorted(entries, key=lambda e: _change_date_key(e["date"]))


def _inspection_record(entries: list[dict[str, Any]]) -> str:
    """Describe what this unit's change history documents. A permit alone proves no inspection."""
    mentions = [
        re.sub(r"\s+", "", str(e["reason"]))
        for e in entries
        if "사용검사" in re.sub(r"\s+", "", str(e["reason"]))
    ]
    for text in mentions:
        if not re.search(
            "신청|예정|미완료|미처리|미교부|취소|반려|불가|아님|정정|철회|무효|미필",
            text,
        ) and re.search(r"사용검사(?:를)?(?:완료|처리|합격|필증(?:교부|발급))", text):
            return "completed_entry"
    return "mentioned" if mentions else "no_entry"


def _supplement(row: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    history = _history(row)
    permits = [
        e
        for e in history
        if re.search("행위허가|사용검사", re.sub(r"\s+", "", str(e["reason"] or "")))
    ]
    data: dict[str, Any] = {
        "home_check_id": request["home_check_id"],
        "address_fingerprint": request.get("address_fingerprint"),
        "is_violation": home_check.stored_verdict(row)[0],
        "exclusive_verified": isinstance(row.get("exclusive_violation"), bool)
        and (
            row.get("exclusive_area_m2") is not None
            or bool(row.get("exclusive_use_type"))
            or bool(row.get("exclusive_floor"))
        ),
        "unit_floor": row.get("exclusive_floor"),
        "building_floors": row.get("building_floors"),
        "permit_scope": "exclusive",
        "inspection_record": _inspection_record(permits),
        "permit_entries": permits[-5:],
        "permit_count": len(permits),
        "checked_at": datetime.now(UTC).isoformat(),
    }
    detail = row.get("heading_detail")
    if isinstance(detail, dict) and row.get("heading_comm_unique_no"):
        count = detail.get("dong_households")
        if (
            detail.get("source") == "issued_heading_pdf"
            and type(count) is int
            and count > 0
        ):
            data.update(household_source="issued_heading_pdf", dong_households=count)
    return data


def tool_result(
    request: dict[str, Any], row: dict[str, Any] | None = None
) -> dict[str, Any]:
    status = request["status"]
    if status == "starting":
        status = "querying"
    out: dict[str, Any] = {
        "home_check_id": request.get("home_check_id"),
        "status": status,
        "summary": _STATUS.get(status, _STATUS["failed"]),
    }
    if status == "completed" and row:
        verified = _supplement(row, request)
        permits = verified["permit_count"]
        violation = verified["is_violation"]
        msg = "위반건축물로 표시됨" if violation else "위반건축물 표시 없음"
        if not verified["exclusive_verified"]:
            msg = "전유부 정보가 부족해 확인이 필요해요."
        if permits:
            msg += f", 행위허가 이력 {permits}건"
        out.update(
            violation={
                "is_violation": violation,
                "exclusive": row.get("exclusive_violation"),
            },
            unit_floor=verified["unit_floor"],
            building_floors=verified["building_floors"],
            dong_households=verified.get("dong_households"),
            change_history=_history(row)[-20:],
            permit_entries=verified["permit_entries"],
            summary=f"건축물대장 조회 완료 · {msg}",
        )
    return out


def _expired(req: dict[str, Any]) -> bool:
    try:
        created = datetime.fromisoformat(str(req["started_at"]))
        age = (datetime.now(UTC) - created).total_seconds()
    except (ValueError, KeyError, TypeError):
        return True
    return age > (
        60
        if req.get("status") == "starting"
        else home_check.AGENT_JOB_TTL.total_seconds()
    )


def _mismatch() -> ZippinException:
    return ZippinException(
        "현재 주소와 동·호수를 확인해 주세요.",
        code="REGISTER_ADDRESS_MISMATCH",
        http_status=409,
    )


@dataclass(frozen=True)
class RegisterSession:
    session_id: uuid.UUID
    owner: uuid.UUID
    anonymous: bool

    async def _bind(
        self, old: Any, request: dict[str, Any], detail: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        # Checking both fields under locks prevents a slow job from overwriting
        # either a corrected address or a newer request for the same address.
        return await main_flow.merge_judgment_schema(
            session_id=self.session_id,
            owner_user_id=self.owner,
            owner_is_anonymous=self.anonymous,
            expected_address_fingerprint=request["address_fingerprint"],
            expected_fields={"register_request": old},
            patch={"register_request": request, "register_supplement": detail},
        )

    async def start(
        self, *, road: str, dong: str, ho: str, retry: bool = False
    ) -> dict[str, Any]:
        address = await main_flow.get_session_address(self.session_id)
        if not address or not _matches(address, road, dong, ho):
            raise _mismatch()
        js = await main_flow.get_session_judgment_schema(self.session_id)
        current = current_request(js, address)
        if current and not (retry and current["status"] in ("failed", "needs_input")):
            if current.get("home_check_id"):
                return await self.read(current["home_check_id"])
            if current["status"] != "starting" or not _expired(current):
                return tool_result(current)
        # Register the reservation before creating an external job. Parallel
        # tools and replays cannot both start issuance for the same session.
        starting = {
            "status": "starting",
            "address_fingerprint": report_content.address_fingerprint(address),
            "started_at": datetime.now(UTC).isoformat(),
        }
        await self._bind(js.get("register_request"), starting)
        fields = {
            "road_addr": unit_address.normalize(address["road_address"]),
            "dong": unit_address.dong_number(address.get("building_dong")) or "",
            "ho": unit_address.unit_number(address["unit_ho"]) or "",
        }
        jibun = address.get("jibun_address")
        absent = unit_address.dong_absent(address)
        created_id: uuid.UUID | None = None
        try:
            # A prior blank dong on a general home check has no single-building proof.
            # Replays for this same signed session already returned above.
            job = (
                None
                if absent
                else await home_check.find_reusable_home_check(
                    user_id=self.owner, **fields
                )
            )
            create = job is None or (retry and job.get("status") == "needs_input")
            if create:
                job = await home_check.create_home_check(
                    user_id=self.owner,
                    is_anonymous=self.anonymous,
                    jibun_addr=jibun,
                    **fields,
                )
                created_id = job["id"]
            assert job is not None
            req = {**starting, "home_check_id": str(job["id"]), "status": job["status"]}
            await self._bind(starting, req)
        except Exception:
            # The address may have changed between the insert and the second
            # conditional write. Don't leave an unstarted job available for reuse.
            if created_id is not None:
                await home_check.fail_pending_check(created_id)
            try:
                await self._bind(starting, {**starting, "status": "failed"})
            except ZippinException:
                log.info(
                    "register_reservation_replaced", session_id=str(self.session_id)
                )
            raise
        if create:
            if absent:
                fields["dong_absent"] = True
            task = asyncio.create_task(
                self._run(job["id"], {**fields, "jibun_addr": jibun})
            )
            _tasks.add(task)
            task.add_done_callback(_tasks.discard)
        return tool_result(req)

    async def _run(self, job_id: uuid.UUID, fields: dict[str, Any]) -> None:
        try:
            await home_check.run_home_check(job_id, **fields)
        except Exception:  # noqa: BLE001 - transport/bootstrap failure
            log.warning("register_run_failed", session_id=str(self.session_id))
            await home_check.fail_pending_check(job_id)
        try:
            await self.read(str(job_id))
        except Exception:  # noqa: BLE001 - polling will reconcile or ignore an obsolete job
            log.info("register_sync_deferred", session_id=str(self.session_id))

    async def read(self, job_id: str) -> dict[str, Any]:
        address = await main_flow.get_session_address(self.session_id)
        js = await main_flow.get_session_judgment_schema(self.session_id)
        request = current_request(js, address)
        if not request or request.get("home_check_id") != job_id:
            raise _mismatch()
        row = await home_check.get_home_check_row(
            home_check_id=uuid.UUID(job_id), user_id=self.owner
        )
        if not row:
            await self._reconcile(request, None)
            raise ZippinException(
                "건축물대장 조회를 찾을 수 없어요.",
                code="BUILDING_REGISTER_NOT_FOUND",
                http_status=404,
            )
        if row and not _matches(
            address, row.get("road_addr"), row.get("addr_dong"), row.get("addr_ho")
        ):
            raise _mismatch()
        updated = await self._reconcile(request, row)
        return tool_result(updated, row)

    async def _reconcile(
        self, request: dict[str, Any], row: dict[str, Any] | None
    ) -> dict[str, Any]:
        status = row.get("status") if row else "failed"
        if status not in _STATUS or (
            status in ("querying", "needs_input") and _expired(request)
        ):
            status = "failed"
        if status == request["status"]:
            return request
        updated = {**request, "status": status}
        detail = _supplement(row, updated) if status == "completed" and row else None
        await self._bind(request, updated, detail)
        return updated

    async def refresh(
        self,
        js: dict[str, Any],
        address: dict[str, Any] | None,
        *,
        persist_completed: bool = True,
    ) -> dict[str, Any]:
        """Recover completion across a restart or a reused home-check. Never issue on GET."""
        req = current_request(js, address)
        if (
            req
            and req["status"] == "completed"
            and (js.get("register_supplement") or {}).get("permit_scope") != "exclusive"
        ):
            # Rebuild a truncated legacy summary from the owned issued record.
            # Reading a historic report must not invalidate its saved verdict.
            try:
                row = await home_check.get_home_check_row(
                    home_check_id=uuid.UUID(req["home_check_id"]), user_id=self.owner
                )
                if (
                    row
                    and row.get("status") == "completed"
                    and _matches(
                        address,
                        row.get("road_addr"),
                        row.get("addr_dong"),
                        row.get("addr_ho"),
                    )
                ):
                    detail = _supplement(row, req)
                    if not persist_completed:
                        return {**js, "register_supplement": detail}
                    await main_flow.merge_judgment_schema(
                        session_id=self.session_id,
                        owner_user_id=self.owner,
                        owner_is_anonymous=self.anonymous,
                        expected_address_fingerprint=req["address_fingerprint"],
                        expected_fields={
                            "register_request": req,
                            "register_supplement": js.get("register_supplement"),
                        },
                        patch={"register_supplement": detail},
                    )
                    return await main_flow.get_session_judgment_schema(self.session_id)
            except Exception:
                log.info("register_refresh_deferred", session_id=str(self.session_id))
            return js
        if not req or req["status"] not in ("starting", "querying", "needs_input"):
            return js
        try:
            if req["status"] == "starting":
                if not _expired(req):
                    return js
                await self._bind(req, {**req, "status": "failed"})
            else:
                row = await home_check.get_home_check_row(
                    home_check_id=uuid.UUID(req["home_check_id"]), user_id=self.owner
                )
                if row and not _matches(
                    address,
                    row.get("road_addr"),
                    row.get("addr_dong"),
                    row.get("addr_ho"),
                ):
                    row = None
                if await self._reconcile(req, row) == req:
                    return js
        except Exception:  # noqa: BLE001 - another GET or the background task may have won
            log.info("register_refresh_deferred", session_id=str(self.session_id))
        return await main_flow.get_session_judgment_schema(self.session_id)
