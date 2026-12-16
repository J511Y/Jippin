"""사전검토 PDF 리포트 발부 (CMP-DIRECT, REPORT PDF).

세션에 영속된 룰 판정(rule-eval-result) · 견적 · 도면 분석을 모아 **디자인된 A4
PDF 리포트**를 만들고 Supabase Storage 에 보관한 뒤 단기 서명 URL 을 돌려준다.

파이프라인: 컨텍스트 조립 → Jinja2(``report_pdf.html.j2``) 렌더 → WeasyPrint(HTML→
PDF) → ``session_report_bucket`` 업로드(upsert) → 서명 URL. 콘텐츠 정본은
``report_content``(고정 안내) · ``estimate``(견적) · ``report_overlay``(도면 SVG).

WeasyPrint 는 시스템 라이브러리(pango/cairo)에 의존하므로 **지연 임포트**한다 —
라이브러리가 없는 환경(로컬 Windows 등)에서도 컨텍스트 조립/검증은 가능하게 둔다.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import anyio

from ..config import Settings, get_settings
from ..errors import ZippinException
from ..logging import get_logger
from . import estimate as estimate_svc
from . import main_flow, report_content, report_overlay, storage

logger = get_logger("zippin.report_pdf")

_TEMPLATE_DIR = Path(__file__).parent / "report_templates"
_TEMPLATE_NAME = "report_pdf.html.j2"

#: 기본 공개 웹 오리진 — public_web_origin 미설정 시 절대 링크용 폴백.
_DEFAULT_WEB_ORIGIN = "https://jippin.ai"


@lru_cache(maxsize=1)
def _jinja_env() -> Any:
    """Jinja2 환경(자동 이스케이프). 템플릿 로더는 report_templates 디렉터리."""

    import jinja2

    return jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=jinja2.select_autoescape(["html", "j2"]),
    )


def _won(amount: int) -> str:
    return f"{amount:,}원"


def _amount_text(item: dict[str, Any]) -> str:
    """견적 항목 1줄의 금액 문구 — page.tsx 의 amountText 와 동일 규칙.

    계약 EstimateItem(1.1.0): 정액(min==max)은 단일 금액, 전제 기반은 min~max 범위,
    금액 미산정은 '별도 견적'.
    """

    amount_min = item.get("amount_min")
    amount_max = item.get("amount_max")
    if isinstance(amount_min, int):
        if isinstance(amount_max, int) and amount_max > amount_min:
            return f"{_won(amount_min)}~{_won(amount_max)}"
        return _won(amount_min)
    unit_amount = item.get("unit_amount")
    if isinstance(unit_amount, int):
        unit = item.get("unit")
        suffix = ""
        if isinstance(unit, str) and unit:
            # "원/m" → " / m"
            cleaned = unit[2:] if unit.startswith("원/") else unit
            suffix = f" / {cleaned}"
        return f"{_won(unit_amount)}{suffix}~"
    return "별도 견적"


def _estimate_view(
    estimate_dict: dict[str, Any] | None, *, origin: str
) -> dict[str, Any] | None:
    """compute_estimate 결과(계약 1.1.0) → 템플릿용 견적 뷰(금액 문구·합계 범위·전제)."""

    if not isinstance(estimate_dict, dict):
        return None
    raw_items = estimate_dict.get("items")
    items: list[dict[str, Any]] = []
    for it in raw_items if isinstance(raw_items, list) else []:
        if not isinstance(it, dict):
            continue
        items.append(
            {
                "label": it.get("label", ""),
                "amount_text": _amount_text(it),
                "note": it.get("note"),
            }
        )
    if not items:
        return None

    # 합계는 계약 total_range(전제 기반 min~max)를 그대로 표기한다. 산정 항목이 없어
    # 0~0 이면 표기하지 않는다(현장 견적 항목만 있는 케이스).
    total = estimate_dict.get("total_range")
    total_text: str | None = None
    if isinstance(total, dict):
        tmin = total.get("min")
        tmax = total.get("max")
        if isinstance(tmin, int) and isinstance(tmax, int) and tmax > 0:
            base = f"{_won(tmin)}~{_won(tmax)}" if tmax > tmin else _won(tmin)
            suffix = (
                " (별도 견적 제외)"
                if estimate_dict.get("consultation_required")
                else ""
            )
            total_text = f"{base}{suffix}"

    assumptions = [
        a for a in (estimate_dict.get("assumptions") or []) if isinstance(a, str) and a
    ]

    # 견적의 source_url 은 상대경로("/faq?category=cost")일 수 있어 절대화한다.
    source_url = estimate_dict.get("source_url")
    if isinstance(source_url, str) and source_url.startswith("/"):
        source_url = f"{origin.rstrip('/')}{source_url}"

    return {
        "items": items,
        "total_text": total_text,
        "partial": bool(estimate_dict.get("consultation_required")),
        "vat_included": estimate_dict.get("vat_included") is True,
        "assumptions": assumptions,
        "disclaimer": estimate_dict.get("disclaimer"),
        "source_url": source_url,
    }


def _address_line(address: dict[str, Any] | None) -> str | None:
    """주소 dict → 사람이 읽는 한 줄. 없으면 None."""

    if not isinstance(address, dict):
        return None
    base = address.get("road_address") or address.get("jibun_address")
    parts: list[str] = []
    if isinstance(base, str) and base:
        parts.append(base)
    apt = address.get("apartment_name")
    if isinstance(apt, str) and apt and apt not in (base or ""):
        parts.append(apt)
    dong = address.get("building_dong")
    if isinstance(dong, str) and dong:
        parts.append(dong if dong.endswith("동") else f"{dong}동")
    ho = address.get("unit_ho")
    if isinstance(ho, str) and ho:
        parts.append(ho if ho.endswith("호") else f"{ho}호")
    line = " ".join(parts).strip()
    return line or None


def _report_id(session_id: uuid.UUID) -> str:
    return "JP-" + session_id.hex[:6].upper()


#: 발급일 표기는 운영/사용자 기준 한국 시간(UTC 00:00~08:59 가 전날로 찍히지 않게).
_KST = ZoneInfo("Asia/Seoul")


def _generated_at_kr(now: datetime) -> str:
    kst = now.astimezone(_KST)
    return f"{kst.year}년 {kst.month}월 {kst.day}일"


def _build_context(
    *,
    session_id: uuid.UUID,
    rule_eval_result: dict[str, Any],
    estimate_dict: dict[str, Any] | None,
    address: dict[str, Any] | None,
    judgment_schema: dict[str, Any],
    overlay: dict[str, Any],
    origin: str,
    now: datetime,
) -> dict[str, Any]:
    """템플릿 ``report`` 컨텍스트 조립 — 모든 섹션 데이터를 한 객체로."""

    facilities = report_content.facility_views(rule_eval_result)
    # 법령 근거(FR-REPORT-009 — 모든 화면 노출) + 추가 확인 체크리스트(1.1.0) + 룰셋
    # 버전(RULE-003 추적 키). 과거 영속 판정(1.0.0)엔 additional_checks 가 없다 — 빈 목록.
    legal_basis = [
        b
        for b in (rule_eval_result.get("legal_basis") or [])
        if isinstance(b, dict) and (b.get("statute") or b.get("summary"))
    ]
    checks = rule_eval_result.get("additional_checks")
    additional_checks = list(checks) if isinstance(checks, list) else []
    # 건축물대장 확인 사실(위반 여부·행위허가 이력)을 같은 목록에 잇는다 — 대화에서
    # 확인된 대장 사실이 PDF 에도 도달하게(#register-supplement-persist). 주소 지문
    # (내용 기반)이 다르면(주소 변경) 옛 건물 이력은 붙이지 않는다.
    additional_checks += report_content.register_check_notes(
        judgment_schema, current_address=address
    )
    # 웹 리포트처럼 공백과 중복만 제거하고 확인할 항목의 순서는 유지한다.
    additional_checks = list(
        dict.fromkeys(
            c.strip() for c in additional_checks if isinstance(c, str) and c.strip()
        )
    )
    ruleset_version = rule_eval_result.get("ruleset_version")
    verdict = report_content.verdict_view(rule_eval_result)
    # 판정별 섹션 게이팅(2026-09 디자인 감사) — 고정 안내를 판정과 무관하게 전부 싣지
    # 않는다. '철거 어려움'(DENY) 리포트에 공사 일정·견적이 실리면 결론과 모순되고,
    # '추가 확인 필요'(HOLD) 는 아직 진행 단계가 아니라 일정을 보여주지 않는다.
    #   - 진행 일정·예상 견적: ALLOW·WARN 만(운영 estimate.compute_estimate 의
    #     _ESTIMABLE_VERDICTS 와 동일 — HOLD 는 견적 자체가 산출되지 않는다).
    show_schedule = verdict["code"] in ("ALLOW", "WARN")
    show_estimate = show_schedule
    return {
        "report": {
            "generated_at_kr": _generated_at_kr(now),
            "report_id": _report_id(session_id),
            "address_line": _address_line(address),
            "verdict": verdict,
            "additional_checks": additional_checks,
            "overlay": overlay,
            "wall_edu": report_content.WALL_EDU,
            "wall_caveat": report_content.WALL_CAVEAT,
            "facilities": facilities,
            "facilities_empty_note": (
                None if facilities else report_content.FACILITIES_EMPTY_NOTE
            ),
            "estimate": (
                _estimate_view(estimate_dict, origin=origin) if show_estimate else None
            ),
            "legal_basis": legal_basis,
            "ruleset_version": (
                ruleset_version if isinstance(ruleset_version, str) else None
            ),
            "schedule": report_content.SCHEDULE if show_schedule else None,
            "consultation": report_content.consultation_view(origin),
            "legal_notice": report_content.LEGAL_NOTICE,
        }
    }


def render_html(context: dict[str, Any]) -> str:
    """컨텍스트 → HTML 문자열(Jinja2). WeasyPrint 없이도 검증 가능."""

    return _jinja_env().get_template(_TEMPLATE_NAME).render(**context)


def _html_to_pdf(html: str) -> bytes:
    """HTML → PDF 바이트(WeasyPrint). 시스템 라이브러리 미설치면 임포트에서 실패."""

    from weasyprint import HTML  # 지연 임포트 — pango/cairo 의존.

    return HTML(string=html).write_pdf()


def _render_pdf(context: dict[str, Any]) -> bytes:
    """Jinja 렌더 + WeasyPrint(둘 다 동기·블로킹). 호출자는 to_thread 로 감싸
    이벤트 루프를 막지 않는다(도면 포함 렌더는 수백 ms~초가 걸릴 수 있음)."""

    return _html_to_pdf(render_html(context))


def _origin(settings: Settings) -> str:
    return settings.public_web_origin or _DEFAULT_WEB_ORIGIN


async def _load_floorplan_image(
    settings: Settings,
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool,
) -> tuple[bytes | None, str | None]:
    """세션에 선택된 도면 asset 의 원본 바이트+content_type. 없거나 실패면 (None, None)."""

    try:
        asset = await main_flow.get_selected_floorplan_asset(
            session_id=session_id,
            owner_user_id=owner_user_id,
            owner_is_anonymous=owner_is_anonymous,
        )
    except Exception:  # noqa: BLE001 — 도면 부재는 치명 아님(오버레이만 degrade).
        return None, None
    if not isinstance(asset, dict):
        return None, None
    bucket = asset.get("bucket")
    object_key = asset.get("object_key")
    if not (isinstance(bucket, str) and isinstance(object_key, str)):
        return None, None
    image_bytes = await storage.download_object(
        settings, bucket=bucket, object_path=object_key
    )
    content_type = asset.get("content_type")
    return image_bytes, content_type if isinstance(content_type, str) else None


async def generate_session_report_pdf(
    *,
    session_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    owner_is_anonymous: bool = False,
) -> dict[str, Any]:
    """PDF 리포트를 생성·보관하고 다운로드용 서명 URL 번들을 반환한다.

    판정 미준비면 ``main_flow.get_session_report`` 가 404 REPORT_NOT_READY 를 던진다.
    Storage 미설정/업로드/서명 실패는 명시적 ZippinException 으로 변환한다.
    """

    settings = get_settings()
    origin = _origin(settings)

    # 1) 리포트 번들(판정 정본). 판정 없으면 여기서 404.
    data = await main_flow.get_session_report(
        session_id=session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    session = data["session"]
    address = data["address"]
    rule_eval_result = session["rule_eval_result"]
    judgment_schema = session.get("judgment_schema") or {}
    estimate_dict = estimate_svc.compute_estimate(
        rule_eval_result,
        heading_households=report_content.heading_households(judgment_schema, address),
    )

    # 2) 도면 오버레이(있으면). 도면 부재/해석 실패는 degrade.
    image_bytes, content_type = await _load_floorplan_image(
        settings,
        session_id=session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    entries = report_overlay.selected_wall_entries(judgment_schema)
    overlay = report_overlay.build_overlay(
        image_bytes=image_bytes,
        content_type=content_type,
        judgment_schema=judgment_schema,
        entries=entries,
    )

    # 3) 컨텍스트 → HTML → PDF.
    now = datetime.now(timezone.utc)
    context = _build_context(
        session_id=session_id,
        rule_eval_result=rule_eval_result,
        estimate_dict=estimate_dict,
        address=address,
        judgment_schema=judgment_schema,
        overlay=overlay,
        origin=origin,
        now=now,
    )
    try:
        # 동기·블로킹 렌더(Jinja+WeasyPrint)는 워커 스레드로 — 이벤트 루프 head-of-line
        # 블로킹 방지.
        pdf_bytes = await anyio.to_thread.run_sync(_render_pdf, context)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "report_pdf_render_failed", session_id=str(session_id), error=str(exc)
        )
        raise ZippinException(
            "리포트 PDF 생성에 실패했습니다. 잠시 후 다시 시도해 주세요.",
            code="REPORT_PDF_RENDER_FAILED",
            http_status=502,
        ) from exc

    # 4) Storage 보관 + 서명 URL. 발급마다 타임스탬프로 새 객체를 만들어 이미 발급된
    #    서명 URL 이 재발급으로 덮어쓰이지 않게 한다(링크 수명 동안 불변).
    bucket = settings.session_report_bucket
    object_path = f"{session_id}/ai-precheck-report-{now:%Y%m%dT%H%M%SZ}.pdf"
    uploaded = await storage.upload_object(
        settings,
        bucket=bucket,
        object_path=object_path,
        content=pdf_bytes,
        content_type="application/pdf",
        operation="upload_session_report_pdf",
    )
    if not uploaded:
        raise ZippinException(
            "리포트 PDF 저장에 실패했습니다.",
            code="REPORT_PDF_STORAGE_FAILED",
            http_status=502,
        )
    url = await storage.sign_object_url(
        settings,
        bucket=bucket,
        object_path=object_path,
        expires_in=3600,
        operation="sign_session_report_pdf",
    )
    if not url:
        raise ZippinException(
            "리포트 PDF 다운로드 링크 발급에 실패했습니다.",
            code="REPORT_PDF_SIGN_FAILED",
            http_status=502,
        )

    return {
        "url": url,
        "report_id": _report_id(session_id),
        "byte_size": len(pdf_bytes),
        "generated_at": now,
        "expires_in": 3600,
    }
