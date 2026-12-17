"""Phase A 사전검토 세션/주소 라우터 skeleton (CMP-609).

비회원 사전검토는 Supabase Anonymous Sign-In 토큰으로 진입하므로 본 라우터의
모든 엔드포인트는 ``require_supabase_request_user`` (anonymous OK) 를 쓴다.
``user_id`` 는 Supabase ``sub`` 클레임 (= ``auth.users.id``) 에서 직접 온다.
legacy ``x-jippin-anon-id`` 헤더는 받지 않는다.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Path

from ..agent import review
from ..agent.warmup import maybe_warm_segmentation
from ..auth.request_token import RequestUser, require_supabase_request_user
from ..config import get_settings
from ..logging import get_logger
from ..schemas.sessions import (
    SessionAddressInput,
    SessionAddressResponse,
    SessionCreateRequest,
    SessionReportPdfResponse,
    SessionReportResponse,
    SessionResponse,
    WrittenReviewAnswer,
)
from ..services import estimate, main_flow, report_content, report_pdf
from ..services.floorplan_regions import distinct_regions
from ..services.session_register import RegisterSession, current_request

logger = get_logger("zippin.sessions")
router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.post("", response_model=SessionResponse, status_code=201)
async def create_session(
    payload: SessionCreateRequest,
    requester: RequestUser = Depends(require_supabase_request_user),
) -> SessionResponse:
    # 사전검토 세션 시작 = 도면 추론(HF) 엔드포인트 웨이크업 핑 — scale-to-zero
    # 콜드스타트(~26초)를 사용자가 도면 제출 시점에 겪지 않게 미리 깨운다.
    # fire-and-forget + 절대 raise 하지 않으므로 세션 생성 흐름을 막지 않는다.
    maybe_warm_segmentation(get_settings())
    row = await main_flow.create_session(
        user_id=requester.user_id,
        is_anonymous_owner=requester.is_anonymous,
        judgment_schema_version=payload.judgment_schema_version,
    )
    logger.info(
        "session_created",
        session_id=str(row["id"]),
        is_anonymous_owner=requester.is_anonymous,
    )
    return SessionResponse.model_validate(row)


@router.get("", response_model=list[SessionResponse])
async def list_sessions(
    requester: RequestUser = Depends(require_supabase_request_user),
) -> list[SessionResponse]:
    # 본인 소유 세션만 최신 활동순으로(목록 화면 복원용).
    rows = await main_flow.list_owned_sessions(
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
    )
    return [SessionResponse.model_validate(row) for row in rows]


@router.get("/{session_id}", response_model=SessionResponse)
async def get_session(
    session_id: uuid.UUID = Path(...),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> SessionResponse:
    # 단건 GET 은 표시 파생 필드(floorplan_replaced)까지 붙는 view 를 쓴다 — 레거시
    # 결과 카드의 상담 CTA 신선도 판정 재료(#legacy-judgment-freshness).
    row = await main_flow.get_owned_session_view(
        session_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
    )
    js = row.get("judgment_schema") or {}
    address = row.get("address")
    if js.get("register_request"):
        js = await RegisterSession(
            session_id, requester.user_id, requester.is_anonymous
        ).refresh(js, address, persist_completed=row.get("rule_eval_result") is None)
        row["judgment_schema"] = js
    if row.get("selected_floorplan_asset_id"):
        row["selected_region_evidence"] = review.selected_evidence(js)
    req = current_request(js, address)
    if req:
        status = req["status"]
        detail = report_content.current_register(js, address)
        row["register_state"] = {
            "status": "querying" if status == "starting" else status,
            "unit_floor": detail.get("unit_floor") if detail else None,
            "dong_households": report_content.heading_households(js, address),
            "is_violation": detail.get("is_violation") if detail else None,
            "permit_count": detail.get("permit_count") if detail else None,
            "inspection_record": detail.get("inspection_record") if detail else None,
            "verified": bool(detail and detail.get("exclusive_verified")),
        }
    if row.get("rule_eval_result") is None:
        row["review_form"] = review.form(
            session_id, row.get("selected_floorplan_asset_id"), js, address
        )
    # Keep the revision tied to the persisted evidence, but display identical
    # legacy detections once. The selection ID and original pixels are preserved.
    row["judgment_schema"] = {
        **js,
        **{
            key: distinct_regions(js[key], "id")
            for key in ("wall_objects", "window_objects")
            if isinstance(js.get(key), list)
        },
    }
    return SessionResponse.model_validate(row)


@router.put(
    "/{session_id}/address",
    response_model=SessionAddressResponse,
    status_code=200,
)
async def upsert_session_address(
    payload: SessionAddressInput,
    session_id: uuid.UUID = Path(...),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> SessionAddressResponse:
    # ``exclude_unset=True`` 로 client 가 명시한 key 만 service 단으로 넘겨
    # partial upsert 가 기존 ``session_addresses`` row 의 값을 ``None`` 으로
    # 덮어쓰지 않게 한다 (board P2-1).
    row = await main_flow.upsert_session_address(
        session_id=session_id,
        owner_user_id=requester.user_id,
        payload=payload.model_dump(exclude_unset=True),
        owner_is_anonymous=requester.is_anonymous,
    )
    logger.info(
        "session_address_upserted",
        session_id=str(session_id),
        address_id=str(row["id"]),
    )
    return SessionAddressResponse.model_validate(row)


@router.get("/{session_id}/report", response_model=SessionReportResponse)
async def get_session_report(
    session_id: uuid.UUID = Path(...),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> SessionReportResponse:
    # 리포트 정본은 sessions.rule_eval_result(에이전트 evaluate_rules 영속). 없으면
    # main_flow 가 404 REPORT_NOT_READY 를 던진다 — 가짜 판정을 만들지 않는다.
    data = await main_flow.get_session_report(
        session_id=session_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
    )
    session = data["session"]
    address = data["address"]
    rule_eval_result = session["rule_eval_result"]
    # 건축물대장 확인 사실(register_supplement)을 응답 시점에 additional_checks 로
    # 잇는다 — 영속 계약(rule_eval_result)은 그대로 두고 표시만 보강한다
    # (#register-supplement-persist). PDF(report_pdf._build_context)와 동일 로직.
    # 주소 지문(내용 기반)이 다르면(조회 후 주소 변경) 옛 건물 이력은 붙이지 않는다.
    register_notes = report_content.register_check_notes(
        session.get("judgment_schema"),
        current_address=address,
    )
    if register_notes and isinstance(rule_eval_result, dict):
        rule_eval_result = dict(rule_eval_result)
        rule_eval_result["additional_checks"] = [
            *(rule_eval_result.get("additional_checks") or []),
            *register_notes,
        ]
    return SessionReportResponse(
        session_id=session["id"],
        status=session["status"],
        rule_eval_result=rule_eval_result,
        evaluated_at=session.get("rule_evaluated_at"),
        address=(
            SessionAddressResponse.model_validate(address)
            if address is not None
            else None
        ),
        # 예상 견적(REPORT-003) — 판정에서 파생, 견적 비대상이면 None.
        estimate=estimate.compute_estimate(
            rule_eval_result,
            heading_households=report_content.heading_households(
                session.get("judgment_schema"), address
            ),
        ),
    )


@router.post("/{session_id}/report/pdf", response_model=SessionReportPdfResponse)
async def issue_session_report_pdf(
    session_id: uuid.UUID = Path(...),
    requester: RequestUser = Depends(require_supabase_request_user),
) -> SessionReportPdfResponse:
    """디자인된 PDF 리포트를 발부(생성·보관)하고 단기 서명 다운로드 URL 을 반환한다.

    판정 정본(``sessions.rule_eval_result``)이 없으면 report_pdf 가 위임한
    main_flow 가 404 REPORT_NOT_READY 를 던진다 — 가짜 판정을 만들지 않는다.
    """

    result = await report_pdf.generate_session_report_pdf(
        session_id=session_id,
        owner_user_id=requester.user_id,
        owner_is_anonymous=requester.is_anonymous,
    )
    return SessionReportPdfResponse(**result)


@router.post("/{session_id}/review/answer")
async def resolve_written_review(
    session_id: uuid.UUID,
    payload: WrittenReviewAnswer,
    requester: RequestUser = Depends(require_supabase_request_user),
) -> dict[str, str | None]:
    from ..agent.written_answers import resolve
    from ..errors import ZippinException

    session = await get_session(session_id, requester)
    form = session.review_form or {}
    question = next(
        (q for q in form.get("questions", []) if q["key"] == payload.key), None
    )
    if not question or payload.revision != form.get("revision"):
        raise ZippinException(
            "검토 항목이 바뀌었어요. 현재 질문을 확인해 주세요.",
            code="REVIEW_STALE",
            http_status=409,
        )
    return {"value": await resolve(question, payload.note)}
