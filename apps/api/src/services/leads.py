"""상담 리드(consultation leads) 서비스 (CMP-DIRECT).

DB-backed 다 — Phase A skeleton 의 in-memory store(``main_flow``)와 달리 실
``consultation_leads`` / ``consultation_lead_attachments`` row 에 INSERT 한다. DB write
는 기존 ``middleware/request_log`` 와 동일하게 ``get_engine().begin()`` 경로를 쓴다.

비고:

- 비회원(익명 Supabase 세션)도 리드를 만들 수 있다. ``user_id`` 는 nullable 이며 익명
  여부는 ``is_anonymous`` 로 보존한다.
- 첨부 object_path 는 ``<auth.uid()>/<file>`` 규약이다(Storage RLS owner-folder).
  서비스단에서 첫 폴더가 호출자 ``user_id`` 와 일치하는지 검증해 타인 오브젝트가
  리드에 기록되는 것을 막는다.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import main_flow
from ..config import get_settings
from ..db import get_engine
from ..errors import ZippinException
from ..logging import log_http_call
from ..models import ConsultationLead, ConsultationLeadAttachment, HomeCheck

# consultation_leads 로 그대로 들어가는 컬럼 화이트리스트(서비스/인증 제어 컬럼 제외).
_LEAD_FIELDS: tuple[str, ...] = (
    "source_form",
    "applicant_kind",
    "applicant_name",
    "applicant_phone",
    "road_addr_part1",
    "road_addr_part2",
    "road_addr_detail",
    "expansion_location",
    "ownership_status",
    "construction_start_date",
    "construction_end_date",
    "inflow_source",
    "message",
)


def _bad_request(message: str, code: str) -> ZippinException:
    return ZippinException(message, code=code, http_status=422)


def session_address_display(addr: dict[str, Any] | None) -> str | None:
    """세션 주소 row 를 표시용 한 줄 주소로 환산한다(상담 리드 road_addr_part1·카드 prefill).

    도로명/지번이 있으면 그대로, 없으면 아파트명+동+호로 폴백한다 — 사전검토는
    아파트명만으로도 주소를 확정할 수 있어(``confirm_address_impl``), 도로명이 없는
    세션에서 만든 상담 리드의 주소가 공란이 되던 문제를 막는다(0019).
    """

    if not isinstance(addr, dict):
        return None
    for key in ("road_address", "jibun_address"):
        value = (addr.get(key) or "").strip()
        if value:
            return value
    parts = [
        str(addr[key]).strip()
        for key in ("apartment_name", "building_dong", "unit_ho")
        if addr.get(key)
    ]
    joined = " ".join(part for part in parts if part)
    return joined or None


async def _resolve_precheck_session(
    *, session_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[uuid.UUID | None, str | None]:
    """사전검토 세션 귀속을 해석한다(본인 세션일 때만).

    ``(linked_session_id, address_fallback)`` 를 돌린다 — 타인/부재 세션 id 는 무시해
    (IDOR/오귀속 방지) ``(None, None)`` 이다. address_fallback 은 세션 확정 주소(도로명/
    지번, 없으면 아파트명+동+호)로, 호출자가 road_addr_part1 이 비어 있을 때만 채운다.
    조회 실패는 연결만 생략하고 상담 접수 자체를 막지 않는다(best-effort).
    """

    try:
        session = await main_flow._db_select_session(session_id)
    except Exception:  # noqa: BLE001 - 세션 조회 실패는 연결을 생략(상담 접수는 진행)
        return None, None
    if session is None or session.get("user_id") != user_id:
        return None, None
    try:
        display = session_address_display(
            await main_flow.get_session_address(session_id)
        )
    except Exception:  # noqa: BLE001 - 주소 폴백 실패는 연결만 남기고 진행
        display = None
    return session_id, (display[:255] if display else None)


def _strip_upload_uuid_prefix(file_name: str) -> str:
    """업로드 키 규약 ``<uuid>-<원본파일명>`` 에서 표시용 원본 파일명을 복원한다."""

    if len(file_name) > 37 and file_name[36] == "-":
        try:
            uuid.UUID(file_name[:36])
        except ValueError:
            return file_name
        return file_name[37:] or file_name
    return file_name


async def _attachment_already_linked(bucket: str, object_path: str) -> bool:
    """(bucket, object_path)가 이미 어떤 리드에든 첨부돼 있는지 확인한다.

    ``uq_consultation_lead_attachments_bucket_object_path`` 는 리드별이 아니라 **전역**
    유니크라, 같은 세션에서 상담을 두 번 신청하면 두 번째 자동 첨부가 INSERT 무결성
    오류로 리드 생성 자체를 롤백시킨다 — 사전 존재 확인으로 회피한다.
    """

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.select(ConsultationLeadAttachment.id)
                .where(
                    ConsultationLeadAttachment.bucket == bucket,
                    ConsultationLeadAttachment.object_path == object_path,
                )
                .limit(1)
            )
        ).first()
    return row is not None


async def _session_floorplan_attachment(
    session_id: uuid.UUID,
) -> tuple[dict[str, Any] | None, uuid.UUID | None]:
    """세션에 첨부된 도면 asset 을 리드 첨부 row 값으로 환산한다(best-effort).

    사전검토 대화 중 업로드된 도면(sessions.selected_floorplan_asset_id)은 상담 인입
    폼(QuickPrecheckConsultForm)이 첨부를 싣지 않아 리드에 연결되지 않았다 — 어드민이
    도면 없이 상담을 받던 문제의 서버측 보정. 첨부 row 는 자산의 원 버킷
    (session-floorplans)을 그대로 가리키며 복사하지 않는다(어드민 서명은 row 의 bucket
    기준이라 그대로 동작). 조회/중복확인 실패는 첨부만 생략하고 상담 접수를 막지
    않는다 — 확인 못 한 채 밀어 넣으면 전역 유니크 위반이 리드 INSERT 를 통째로
    굴리기(롤백) 때문이다.

    반환은 ``(attachment | None, 읽은 selected asset id | None)`` — 두 값이 **같은
    읽기**에서 나온다. 호출자의 도면 지문 검증(#judgment-cta-revalidate)이 이 asset id
    를 쓰면, 별도 선행 조회와 첨부 조회 사이에 교체가 끼는 check-then-attach TOCTOU
    창이 없다(스캔 게이트/중복 등으로 첨부만 생략된 경우에도 검증은 가능).
    """

    try:
        asset = await main_flow._db_select_selected_floorplan_asset(session_id)
    except Exception:  # noqa: BLE001 - 자동 첨부 실패는 상담 접수를 막지 않는다
        return None, None
    if not asset:
        return None, None
    asset_id = asset.get("id")
    # 스캔 경계 — 세그멘테이션 분석 게이트(#scan-gate)와 동일한 **허용목록**:
    # clean/not_required 는 항상, pending 은 설정(agent_allow_unscanned_floorplans,
    # 스캐너 미가동 환경 기본 허용)이 켜져 있을 때만 인계한다. infected/failed 는 항상
    # 제외 — 어드민 리드 상세가 첨부를 서명·렌더하므로 거부된 오브젝트가 관리자
    # 브라우저에 로드되는 걸 막는다. (pending→infected 사후 전이는 어드민이 서명
    # 시점에 자산 스캔 상태를 재확인해 이중 방어한다.)
    scan_status = str(asset.get("scan_status") or "")
    allow_unscanned = bool(
        getattr(get_settings(), "agent_allow_unscanned_floorplans", False)
    )
    if not (
        scan_status in ("clean", "not_required")
        or (scan_status == "pending" and allow_unscanned)
    ):
        return None, asset_id
    object_key = str(asset.get("object_key") or "").strip()
    bucket = str(asset.get("bucket") or "").strip()
    if not object_key or not bucket:
        return None, asset_id
    try:
        if await _attachment_already_linked(bucket, object_key):
            return None, asset_id
    except Exception:  # noqa: BLE001 - 확인 불가면 보수적으로 생략(무결성 롤백 방지)
        return None, asset_id
    return {
        "bucket": bucket,
        "object_path": object_key,
        "file_name": _strip_upload_uuid_prefix(object_key.rsplit("/", 1)[-1]),
        "content_type": asset.get("content_type"),
        "byte_size": asset.get("byte_size"),
    }, asset_id


def _validate_attachments(
    attachments: list[dict[str, Any]],
    *,
    user_id: uuid.UUID,
    default_bucket: str,
) -> list[dict[str, Any]]:
    """첨부를 검증·정규화한다. owner-folder 규약 위반은 422."""

    normalized: list[dict[str, Any]] = []
    for item in attachments:
        object_path = str(item.get("object_path") or "").strip()
        if not object_path:
            raise _bad_request(
                "첨부 object_path 가 비어 있습니다.",
                code="LEAD_ATTACHMENT_INVALID",
            )
        # Storage owner-folder 규약: 경로 첫 세그먼트가 업로더 uid 여야 한다.
        first_segment = object_path.split("/", 1)[0]
        if first_segment != str(user_id):
            raise _bad_request(
                "첨부 경로가 신청자 소유 폴더가 아닙니다.",
                code="LEAD_ATTACHMENT_OWNER_MISMATCH",
            )
        normalized.append(
            {
                "bucket": (item.get("bucket") or default_bucket),
                "object_path": object_path,
                "file_name": item.get("file_name"),
                "content_type": item.get("content_type"),
                "byte_size": item.get("byte_size"),
            }
        )
    return normalized


async def _insert_lead(
    lead_values: dict[str, Any],
    attachments: list[dict[str, Any]],
) -> dict[str, Any]:
    """단일 트랜잭션으로 lead + attachments INSERT. 테스트 monkeypatch seam.

    반환은 ``LeadResponse`` 가 ``from_attributes`` 로 읽을 수 있는 dict 다.
    """

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.insert(ConsultationLead)
                .values(**lead_values)
                .returning(
                    ConsultationLead.id,
                    ConsultationLead.source_form,
                    ConsultationLead.status,
                    ConsultationLead.created_at,
                )
            )
        ).one()
        lead_id = row.id
        delivered = []
        if attachments:
            # (bucket, object_path) 는 **전역** 유니크다 — 같은 세션의 동시 상담 제출이
            # 사전 존재 확인(TOCTOU)을 둘 다 통과해도, 충돌 row 만 조용히 건너뛰고
            # 리드 INSERT 는 살린다(ON CONFLICT DO NOTHING). 첨부 키는 업로드 시점
            # uuid prefix 라 정상 흐름에서 충돌은 재제출/자동인계 케이스뿐이다.
            inserted = await conn.execute(
                pg_insert(ConsultationLeadAttachment)
                .on_conflict_do_nothing()
                .returning(
                    ConsultationLeadAttachment.id, ConsultationLeadAttachment.file_name
                ),
                [{"lead_id": lead_id, **att} for att in attachments],
            )
            delivered = [dict(item) for item in inserted.mappings()]
    return {
        "attachments": delivered,
        "id": row.id,
        "source_form": row.source_form,
        "status": row.status,
        "created_at": row.created_at,
    }


async def create_lead(
    *,
    user_id: uuid.UUID,
    is_anonymous: bool,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """리드 한 건을 생성한다. ``payload`` 는 ``LeadCreateRequest.model_dump()``."""

    settings = get_settings()
    lead_values: dict[str, Any] = {field: payload.get(field) for field in _LEAD_FIELDS}
    lead_values["user_id"] = user_id
    lead_values["is_anonymous"] = is_anonymous

    # 사전검토 세션 귀속 — **precheck_session 인입만** 본인 세션이면 session_id 를 연결하고,
    # 주소가 비어 있으면 세션 확정 주소(아파트명 포함)로 폴백해 상담 메뉴 주소 공란을
    # 막는다(0019). source_form 게이트가 없으면 일반 폼(main_page/lead_page)이 owned
    # session_id 만 실어 보내도 precheck 귀속·handoff 퍼널을 오염시킨다(리뷰 지적).
    session_id = payload.get("session_id")
    if session_id is not None and payload.get("source_form") == "precheck_session":
        linked_session_id, address_fallback = await _resolve_precheck_session(
            session_id=session_id, user_id=user_id
        )
        if linked_session_id is not None:
            lead_values["session_id"] = linked_session_id
            if (
                address_fallback
                and not (lead_values.get("road_addr_part1") or "").strip()
            ):
                lead_values["road_addr_part1"] = address_fallback

    attachments = _validate_attachments(
        list(payload.get("attachments") or []),
        user_id=user_id,
        default_bucket=settings.lead_floorplan_bucket,
    )
    # 세션 귀속 리드는 세션에 선택된 도면을 자동 첨부한다 — 대화 중 업로드한 도면이
    # 상담/어드민으로 이어지게(#session-floorplan-carryover). 클라이언트가 같은 파일을
    # 이미 실었으면 중복 첨부하지 않는다.
    expected_asset = payload.get("expected_floorplan_asset_id")
    if lead_values.get("session_id") is not None:
        auto, session_asset_id = await _session_floorplan_attachment(
            lead_values["session_id"]
        )
        # 결과 카드 유래 상담의 도면 지문 검증(#judgment-cta-revalidate 서버측 마무리) —
        # **첨부 결정에 쓴 같은 읽기**의 asset 과 카드 스탬프를 대조한다. 별도 선행
        # 조회로 검사하면 그 읽기와 첨부 읽기 사이에 교체가 끼는 check-then-attach
        # TOCTOU 창이 생긴다(리뷰 지적). 여기서 통과한 직후 교체가 커밋돼도 리드는
        # 스탬프된 도면(=검증한 읽기)의 첨부로 남아 '옛 결론 + 새 도면' 혼합은 없다.
        # 읽기 실패(session_asset_id=None)는 첨부와 같이 fail-open — 접수를 막지 않는다.
        if (
            expected_asset is not None
            and session_asset_id is not None
            and session_asset_id != expected_asset
        ):
            raise ZippinException(
                "Selected floorplan changed since this result was issued.",
                code="LEAD_FLOORPLAN_STALE",
                http_status=409,
            )
        # 선택 지문 검증(#judgment-selection-stamp 의 서버측 마무리): 결과 카드가 근거한
        # 벽/창호 선택과 세션의 **현재** 선택이 다르면 그 결과의 verdict 는 이미 무효
        # (재선택이 rule_eval_result 를 지움)다 — 폼이 열린 뒤 재선택된 경우처럼 웹 게이트
        # 가 놓치는 경로를 여기서 막는다. 세션 읽기 실패/필드 부재는 fail-open.
        expected_key = payload.get("expected_selection_key")
        if isinstance(expected_key, str):
            try:
                session_row = await main_flow._db_select_session(
                    lead_values["session_id"]
                )
            except Exception:  # noqa: BLE001 - 조회 실패는 접수를 막지 않는다
                session_row = None
            js = session_row.get("judgment_schema") if session_row else None
            if isinstance(js, dict) and (
                main_flow.judgment_selection_key(
                    js, session_row.get("rule_evaluated_at") if session_row else None
                )
                != expected_key
            ):
                raise ZippinException(
                    "Selected walls/windows changed since this result was issued.",
                    code="LEAD_SELECTION_STALE",
                    http_status=409,
                )
        if auto is not None and not any(
            att["bucket"] == auto["bucket"]
            and att["object_path"] == auto["object_path"]
            for att in attachments
        ):
            attachments.append(auto)
    row = await _insert_lead(lead_values, attachments)
    # 사전검토 세션에서 온 상담이면 그 세션을 handoff(상담 전환)로 전진(best-effort).
    if lead_values.get("session_id") is not None:
        await main_flow.advance_session_status(
            session_id=lead_values["session_id"],
            target="handoff",
            reason="consultation_submitted",
        )
    # 우리집 체크 인입이면 원천 잡에 귀속 연결(소유자 본인 잡만, best-effort).
    home_check_id = payload.get("home_check_id")
    if home_check_id:
        await _link_home_check(
            home_check_id=home_check_id, lead_id=row["id"], user_id=user_id
        )
    return row


async def _link_home_check(
    *, home_check_id: uuid.UUID, lead_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    """우리집 체크 잡(home_checks)에 생성된 상담 리드를 연결한다.

    소유자(user_id) 본인의 잡만 갱신한다 — 타인 잡은 조용히 무시(IDOR 방지). 연결 실패가
    상담 접수 자체를 막지 않도록 별도 트랜잭션의 best-effort 다.
    """

    async with get_engine().begin() as conn:
        await conn.execute(
            sa.update(HomeCheck)
            .where(HomeCheck.id == home_check_id, HomeCheck.user_id == user_id)
            .values(consultation_lead_id=lead_id)
        )


async def reassign_leads_owner(
    *, from_user_id: uuid.UUID, to_user_id: uuid.UUID
) -> int:
    """익명 user 의 리드를 영구 계정으로 이관한다(이메일 가입 시 anonymous claim).

    호출자(라우터)는 ``from_user_id`` 소유권을 익명 Supabase 토큰으로 검증한 뒤에만
    호출해야 한다. 이관된 행 수를 반환한다.
    """

    if from_user_id == to_user_id:
        return 0
    async with get_engine().begin() as conn:
        result = await conn.execute(
            sa.update(ConsultationLead)
            .where(ConsultationLead.user_id == from_user_id)
            .values(user_id=to_user_id, is_anonymous=False)
        )
    return result.rowcount or 0


async def list_leads_for_user(*, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """본인(user_id)이 신청한 상담 리드를 최신순으로 조회한다(마이페이지 상담 현황)."""

    async with get_engine().begin() as conn:
        rows = (
            await conn.execute(
                sa.select(
                    ConsultationLead.id,
                    ConsultationLead.source_form,
                    ConsultationLead.status,
                    ConsultationLead.applicant_name,
                    ConsultationLead.road_addr_part1,
                    ConsultationLead.road_addr_part2,
                    ConsultationLead.expansion_location,
                    ConsultationLead.created_at,
                )
                .where(ConsultationLead.user_id == user_id)
                .order_by(ConsultationLead.created_at.desc())
                .limit(100)
            )
        ).all()
    return [dict(row._mapping) for row in rows]


async def get_lead_contact(*, lead_id: uuid.UUID) -> dict[str, Any] | None:
    """알림톡 발송용 최소 연락 정보(이름/전화번호)만 조회한다 — 그 외 PII 는 읽지 않는다."""

    async with get_engine().begin() as conn:
        row = (
            await conn.execute(
                sa.select(
                    ConsultationLead.id,
                    ConsultationLead.applicant_name,
                    ConsultationLead.applicant_phone,
                ).where(ConsultationLead.id == lead_id)
            )
        ).first()
    return dict(row._mapping) if row else None


# ---------------------------------------------------------------------------
# 도로명주소 검색 프록시 (business.juso.go.kr addrLinkApi.do)
# ---------------------------------------------------------------------------


def _normalize_juso_item(juso: dict[str, Any]) -> dict[str, Any]:
    return {
        "road_addr": juso.get("roadAddr") or "",
        "road_addr_part1": juso.get("roadAddrPart1") or "",
        "road_addr_part2": juso.get("roadAddrPart2") or "",
        "jibun_addr": juso.get("jibunAddr") or None,
        "zip_no": juso.get("zipNo") or None,
        "bd_nm": juso.get("bdNm") or None,
        "si_nm": juso.get("siNm") or None,
        "sgg_nm": juso.get("sggNm") or None,
        "emd_nm": juso.get("emdNm") or None,
        # 같은 단지 이름이 여러 줄로 나올 때 가려 볼 수 있는 값: 그 주소에 속한 동 목록
        # (예: "101동, 102동")과 공동주택 여부.
        "det_bd_nm": (juso.get("detBdNmList") or "").strip() or None,
        "is_apartment": juso.get("bdKdcd") == "1",
    }


#: 건물 이름으로 찾을 때 한 번에 받아 다시 줄 세우는 후보 수(도로명주소 API 상한 100).
_BUILDING_RANK_WINDOW = 50


def rank_building_matches(
    items: list[dict[str, Any]], keyword: str
) -> list[dict[str, Any]]:
    """건물 이름이 검색어와 맞는 후보를 앞으로 올린다(같은 등급 안의 순서는 그대로).

    도로명주소 API 는 "은마"를 도로 이름 "은마길"과도 맞춰, 아파트를 찾는 사람에게
    다른 도시의 도로 주소가 먼저 나온다. 건물 이름이 검색어를 담은 공동주택 →
    건물 이름이 검색어를 담은 그 밖의 건물 → 나머지 순으로 둔다. 도로명·지번으로 찾은
    경우에는 건물 이름이 맞는 후보가 없어 순서가 바뀌지 않는다.
    """

    tokens = [t for t in keyword.split() if len(t) >= 2]
    whole = "".join(keyword.split())
    if len(whole) < 2:
        return items

    def tier(item: dict[str, Any]) -> int:
        name = "".join(str(item.get("bd_nm") or "").split())
        if not name or not (whole in name or any(t in name for t in tokens)):
            return 2
        return 0 if item.get("is_apartment") else 1

    return sorted(items, key=tier)


async def search_addresses(
    *,
    keyword: str,
    page: int = 1,
    per_page: int = 10,
    http_client: httpx.AsyncClient | None = None,
    prefer_buildings: bool = False,
) -> dict[str, Any]:
    """도로명주소 API 를 프록시한다. 승인키는 서버측에만 둔다.

    ``prefer_buildings`` 면 앞쪽 후보를 넉넉히 받아 건물 이름이 맞는 것을 앞세운다
    (rank_building_matches). 다시 줄 세운 범위 안의 쪽은 모두 같은 줄에서 잘라 주므로, 쪽을
    넘겨도 밀려난 주소가 빠지거나 앞세운 주소가 다시 나오지 않는다. 그 범위 뒤의 쪽은 API
    순서 그대로다.
    """

    settings = get_settings()
    if not settings.juso_confm_key:
        raise ZippinException(
            "도로명주소 API 승인키가 설정되지 않았습니다.",
            code="JUSO_CONFM_KEY_MISSING",
            http_status=503,
        )

    keyword = (keyword or "").strip()
    if not keyword:
        raise _bad_request("검색어를 입력해 주세요.", code="ADDRESS_KEYWORD_REQUIRED")

    # 다시 줄 세우는 범위는 쪽 크기의 배수로 맞춘다 — 범위 안팎의 쪽 경계가 어긋나지 않게.
    window = max(per_page, _BUILDING_RANK_WINDOW // per_page * per_page)
    rerank = prefer_buildings and page * per_page <= window
    fetch = window if rerank else per_page
    params = {
        "confmKey": settings.juso_confm_key,
        "currentPage": "1" if rerank else str(page),
        "countPerPage": str(fetch),
        "keyword": keyword,
        "resultType": "json",
    }

    async def _run(client: httpx.AsyncClient) -> httpx.Response:
        return await client.get(settings.juso_api_url, params=params)

    async def _do() -> httpx.Response:
        if http_client is not None:
            return await _run(http_client)
        async with httpx.AsyncClient(timeout=10.0) as client:
            return await _run(client)

    try:
        # 검색어(keyword)는 PII 가 될 수 있으므로 로깅하지 않는다 — status/소요시간만 남긴다.
        response = await log_http_call("juso", "search_addresses", _do)
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ZippinException(
            "도로명주소 API 호출에 실패했습니다.",
            code="JUSO_API_UNAVAILABLE",
            http_status=502,
        ) from exc

    results = body.get("results") or {}
    common = results.get("common") or {}
    error_code = common.get("errorCode")
    if error_code not in (None, "0"):
        raise ZippinException(
            common.get("errorMessage") or "도로명주소 검색에 실패했습니다.",
            code="JUSO_API_ERROR",
            http_status=502,
            details={"juso_error_code": error_code},
        )

    items = [_normalize_juso_item(j) for j in results.get("juso") or []]
    if rerank:
        start = (page - 1) * per_page
        items = rank_building_matches(items, keyword)[start : start + per_page]
    return {
        "total_count": int(common.get("totalCount") or 0),
        "page": page,
        "per_page": per_page,
        "items": items,
    }
