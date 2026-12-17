"""사전검토 PDF 리포트 발부 — report_content / report_overlay / report_pdf 단위 테스트.

WeasyPrint 시스템 라이브러리가 없는 환경(로컬 Windows/CI)에서도 컨텍스트 조립과
HTML 렌더(Jinja2)까지는 검증한다. 실제 PDF 바이트 생성은 라이브러리가 있을 때만.
"""

from __future__ import annotations

import base64
import io
import uuid
from datetime import datetime, timezone

import pytest
from PIL import Image

from src.services import report_content, report_overlay, report_pdf


# ─────────────────────────── report_content ────────────────────────────────


def _rule(**over):
    base = {
        "verdict": "WARN",
        "permit_required": True,
        "required_facilities": [
            {"code": "FIRE_PANEL", "label": "방화판"},
            {"code": "FIRE_DETECTOR", "label": "화재감지기"},
        ],
        "user_message": "조건부로 가능해요.",
    }
    base.update(over)
    return base


def test_verdict_view_maps_label_tone_and_permit() -> None:
    v = report_content.verdict_view(_rule(verdict="ALLOW"))
    assert v["label"] == "철거 가능성 있음"
    assert v["tone"] == "success"
    assert v["permit_text"] == "행위허가 필요"
    assert v["summary"] == "조건부로 가능해요."


def test_verdict_view_hold_is_permit_undecided() -> None:
    v = report_content.verdict_view(_rule(verdict="HOLD", permit_required=True))
    assert v["tone"] == "info"
    assert "미정" in v["permit_text"]


@pytest.mark.parametrize("raw", [None, "false", 0, 1])
def test_non_boolean_permit_is_not_a_decision(raw: object) -> None:
    assert (
        "미정" in report_content.verdict_view(_rule(permit_required=raw))["permit_text"]
    )
    assert "미정" in report_content.verdict_view({"verdict": "WARN"})["permit_text"]
    assert (
        "불요"
        in report_content.verdict_view(_rule(permit_required=False))["permit_text"]
    )


def test_verdict_view_unknown_verdict_is_neutral() -> None:
    v = report_content.verdict_view(_rule(verdict="???", user_message=None))
    assert v["tone"] == "neutral"
    assert v["summary"] is None


def test_wall_view_known_and_unknown() -> None:
    nlb = report_content.wall_view("NON_LOAD_BEARING")
    assert nlb["tone"] == "success" and "비내력벽" in nlb["label"]
    lb = report_content.wall_view("LOAD_BEARING")
    assert lb["tone"] == "danger"
    unk = report_content.wall_view("WEIRD")
    assert unk["tone"] == "info"  # UNKNOWN 폴백


def test_facility_views_dedup_order_and_label_override() -> None:
    views = report_content.facility_views(
        _rule(
            required_facilities=[
                {"code": "FIRE_PANEL", "label": "맞춤 방화판"},
                {"code": "FIRE_PANEL", "label": "중복"},  # 중복 제거
                {"code": "NOT_A_CODE", "label": "무시"},  # 미지원 코드 무시
                {"code": "FIRE_GLASS"},  # 라벨 없으면 기본값
            ]
        )
    )
    codes = [v["code"] for v in views]
    assert codes == ["FIRE_PANEL", "FIRE_GLASS"]
    assert views[0]["label"] == "맞춤 방화판"  # 룰 라벨 우선
    assert views[1]["label"] == "방화유리 설치"  # 기본 라벨
    assert views[0]["points"] and isinstance(views[0]["points"], list)


def test_facility_views_empty() -> None:
    assert report_content.facility_views(_rule(required_facilities=[])) == []


def test_consultation_and_faq_urls() -> None:
    c = report_content.consultation_view("https://jippin.ai/")
    assert c["url"] == "https://jippin.ai/leads/new"
    assert c["site"] == "jippin.ai"
    assert report_content.faq_cost_url("https://jippin.ai") == (
        "https://jippin.ai/faq?category=cost"
    )


def test_schedule_is_three_steps() -> None:
    assert [s["step"] for s in report_content.SCHEDULE] == [
        "STEP 1",
        "STEP 2",
        "STEP 3",
    ]


# ─────────────────────────── report_overlay ────────────────────────────────


def test_circled_numbers() -> None:
    assert report_overlay.circled(1) == "①"
    assert report_overlay.circled(3) == "③"
    assert report_overlay.circled(99) == "(99)"


def test_selected_wall_entries_preserve_order_and_type() -> None:
    judgment = {
        "selected_walls": ["w2", "w1"],
        "wall_objects": [
            {"id": "w1", "wall_type": "NON_LOAD_BEARING"},
            {"id": "w2", "wall_type": "LOAD_BEARING"},
        ],
    }
    entries = report_overlay.selected_wall_entries(judgment)
    assert [e["id"] for e in entries] == ["w2", "w1"]
    assert [e["index"] for e in entries] == [1, 2]
    assert entries[0]["wall_type"] == "LOAD_BEARING"


def test_selected_wall_entries_unknown_when_missing() -> None:
    entries = report_overlay.selected_wall_entries(
        {"selected_walls": ["ghost"], "wall_objects": []}
    )
    assert entries == [
        {"index": 1, "id": "ghost", "kind": "wall", "wall_type": "UNKNOWN"}
    ]


def test_selected_entries_include_windows_after_walls() -> None:
    # 창호 선택은 벽 다음 연속 순번으로 붙는다(kind='window', 톤 키 WINDOW).
    judgment = {
        "selected_walls": ["w1"],
        "wall_objects": [{"id": "w1", "wall_type": "NON_LOAD_BEARING"}],
        "selected_windows": ["win1"],
        "window_objects": [{"id": "win1"}],
    }
    entries = report_overlay.selected_wall_entries(judgment)
    assert [(e["index"], e["id"], e["kind"]) for e in entries] == [
        (1, "w1", "wall"),
        (2, "win1", "window"),
    ]
    assert entries[1]["wall_type"] == "WINDOW"


def test_build_overlay_degrades_without_image() -> None:
    ov = report_overlay.build_overlay(
        image_bytes=None, content_type=None, judgment_schema={}, entries=[]
    )
    assert ov["available"] is False
    assert ov["svg"] is None
    assert ov["unavailable_reason"]


def _png(width: int = 400, height: int = 300) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, "PNG")
    return buf.getvalue()


def test_build_overlay_renders_svg_with_image_and_badges() -> None:
    judgment = {
        "selected_walls": ["w1"],
        "wall_objects": [
            {
                "id": "w1",
                "wall_type": "NON_LOAD_BEARING",
                "coords": [{"x": 10, "y": 10}, {"x": 200, "y": 10}],
            },
            {
                "id": "w2",
                "wall_type": "LOAD_BEARING",
                "coords": [{"x": 10, "y": 80}, {"x": 200, "y": 80}],
            },
        ],
    }
    entries = report_overlay.selected_wall_entries(judgment)
    ov = report_overlay.build_overlay(
        image_bytes=_png(),
        content_type="image/png",
        judgment_schema=judgment,
        entries=entries,
    )
    assert ov["available"] is True
    svg = ov["svg"]
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert 'viewBox="0 0 400 300"' in svg
    assert "data:image/png;base64," in svg
    assert "polyline" in svg
    # 선택 벽 번호 배지(①=1) 가 텍스트로 들어간다.
    assert ">1</text>" in svg


def test_build_overlay_draws_selected_windows() -> None:
    # 창호-only 선택 세션 — PDF 오버레이에도 선택 창호가 강조(배지)되고, 캡션의 파랑이
    # 창호를 뜻한다(웹 카드와 색 의미 일치, #color-semantics).
    judgment = {
        "selected_windows": ["win1"],
        "window_objects": [
            {"id": "win1", "coords": [{"x": 20, "y": 20}, {"x": 150, "y": 20}]},
            {"id": "win2", "coords": [{"x": 20, "y": 120}, {"x": 150, "y": 120}]},
        ],
        "wall_objects": [],
        "selected_walls": [],
    }
    entries = report_overlay.selected_wall_entries(judgment)
    assert [e["kind"] for e in entries] == ["window"]
    ov = report_overlay.build_overlay(
        image_bytes=_png(),
        content_type="image/png",
        judgment_schema=judgment,
        entries=entries,
    )
    assert ov["available"] is True
    svg = ov["svg"]
    assert "#3C8896" in svg  # 창호 톤(웹 --floorplan-window 와 동일)
    assert ">1</text>" in svg  # 선택 창호 번호 배지
    assert "파랑 = 창호" in ov["caption"]
    assert ov["numbered"] is True
    # 다른 창호(win2)는 선택하지 않았으므로 점선도 설명해야 한다.
    assert ov["legend"] == [{"label": "창호", "color": "#3C8896", "dashed": True}]
    assert "stroke-dasharray" in svg


def test_build_overlay_downsamples_large_image() -> None:
    # 큰 도면은 임베드용 래스터만 축소(viewBox·좌표는 원본 px 유지).
    ov = report_overlay.build_overlay(
        image_bytes=_png(3000, 2200),
        content_type="image/png",
        judgment_schema={"selected_walls": [], "wall_objects": []},
        entries=[],
    )
    assert ov["available"] is True
    svg = ov["svg"]
    assert 'viewBox="0 0 3000 2200"' in svg  # 좌표 정합 — 원본 크기 유지
    assert 'width="3000" height="2200"' in svg
    # 임베드된 PNG 를 디코드해 실제로 ≤1600px 로 줄었는지 확인.
    marker = "data:image/png;base64,"
    start = svg.index(marker) + len(marker)
    end = svg.index('"', start)
    embedded = Image.open(io.BytesIO(base64.b64decode(svg[start:end])))
    assert max(embedded.size) <= 1600


def test_build_overlay_handles_corrupt_image() -> None:
    ov = report_overlay.build_overlay(
        image_bytes=b"not-an-image",
        content_type="image/png",
        judgment_schema={},
        entries=[],
    )
    assert ov["available"] is False
    assert ov["unavailable_reason"]


# ─────────────────────────── report_pdf (assembly) ─────────────────────────


def test_amount_text_variants() -> None:
    # 정액(min==max 또는 max 없음)은 단일 금액, 전제 기반은 min~max 범위 표기.
    assert report_pdf._amount_text({"amount_min": 330_000}) == "330,000원"
    assert (
        report_pdf._amount_text({"amount_min": 120_000, "amount_max": 240_000})
        == "120,000원~240,000원"
    )
    assert (
        report_pdf._amount_text({"unit_amount": 50_000, "unit": "원/m"})
        == "50,000원 / m~"
    )
    assert report_pdf._amount_text({"note": "x"}) == "별도 견적"


def test_estimate_view_absolutizes_source_and_builds_total() -> None:
    # 계약 EstimateResult(1.1.0) shape — total_range 가 합계 표기의 정본.
    est = {
        "items": [
            {"label": "행위허가 대행", "amount_min": 330_000, "amount_max": 330_000},
            {
                "label": "방화판 시공",
                "amount_min": 120_000,
                "amount_max": 240_000,
                "unit_amount": 50_000,
                "unit": "원/m",
            },
            {"label": "화재감지기 설치", "note": "현장 견적"},
        ],
        "total_range": {"currency": "KRW", "min": 450_000, "max": 570_000},
        "assumptions": ["가로 길이 2.4~4.8m 가정"],
        "consultation_required": True,
        "source_url": "/faq?category=cost",
        "disclaimer": "예상 범위예요.",
    }
    view = report_pdf._estimate_view(est, origin="https://jippin.ai")
    assert view is not None
    assert view["items"][0]["amount_text"] == "330,000원"
    assert view["items"][1]["amount_text"] == "120,000원~240,000원"
    assert view["total_text"] == "450,000원~570,000원 (별도 견적 제외)"
    assert view["assumptions"] == ["가로 길이 2.4~4.8m 가정"]
    assert view["source_url"] == "https://jippin.ai/faq?category=cost"


def test_estimate_view_none_when_no_items() -> None:
    assert report_pdf._estimate_view(None, origin="https://jippin.ai") is None
    assert report_pdf._estimate_view({"items": []}, origin="https://x") is None


def test_generated_at_kr_uses_kst() -> None:
    # 2026-06-29 23:30 UTC → KST 2026-06-30 08:30 → 발급일은 6월 30일이어야 한다.
    assert (
        report_pdf._generated_at_kr(datetime(2026, 6, 29, 23, 30, tzinfo=timezone.utc))
        == "2026년 6월 30일"
    )
    # 00:00 UTC → KST 09:00 → 같은 날.
    assert (
        report_pdf._generated_at_kr(datetime(2026, 6, 29, 0, 0, tzinfo=timezone.utc))
        == "2026년 6월 29일"
    )


def test_address_line_composes_with_suffixes() -> None:
    line = report_pdf._address_line(
        {
            "road_address": "서울특별시 강남구 테헤란로 101",
            "apartment_name": "래미안아파트",
            "building_dong": "103",
            "unit_ho": "1201",
        }
    )
    assert line == "서울특별시 강남구 테헤란로 101 래미안아파트 103동 1201호"
    assert report_pdf._address_line(None) is None


def _sample_context() -> dict:
    judgment = {
        "selected_walls": ["w1"],
        "wall_objects": [
            {
                "id": "w1",
                "wall_type": "NON_LOAD_BEARING",
                "coords": [{"x": 10, "y": 10}, {"x": 200, "y": 10}],
            }
        ],
    }
    entries = report_overlay.selected_wall_entries(judgment)
    overlay = report_overlay.build_overlay(
        image_bytes=_png(),
        content_type="image/png",
        judgment_schema=judgment,
        entries=entries,
    )
    return report_pdf._build_context(
        session_id=uuid.UUID("2a4f1c00-0000-4000-8000-000000000000"),
        rule_eval_result=_rule(),
        estimate_dict={
            "items": [{"label": "행위허가 대행", "amount_min": 330_000}],
            "fixed_total_min": 330_000,
            "has_variable_items": False,
            "source_url": "/faq?category=cost",
            "disclaimer": "예상 범위예요.",
        },
        address={"road_address": "서울특별시 강남구 테헤란로 101"},
        judgment_schema=judgment,
        overlay=overlay,
        origin="https://jippin.ai",
        now=datetime(2026, 6, 29, tzinfo=timezone.utc),
    )


def test_build_context_shape() -> None:
    ctx = _sample_context()["report"]
    assert ctx["report_id"] == "JP-2A4F1C"
    assert ctx["generated_at_kr"] == "2026년 6월 29일"
    assert ctx["verdict"]["label"] == "조건부 가능"
    # 벽체 판단은 개별 반복 대신 내력벽/비내력벽 교육 박스로 보여준다.
    assert ctx["wall_edu"] == report_content.WALL_EDU
    assert ctx["wall_caveat"] == report_content.WALL_CAVEAT
    assert [f["code"] for f in ctx["facilities"]] == ["FIRE_PANEL", "FIRE_DETECTOR"]
    assert ctx["facilities_empty_note"] is None
    assert ctx["consultation"]["url"] == "https://jippin.ai/leads/new"
    assert ctx["legal_notice"] == report_content.LEGAL_NOTICE


def test_build_context_empty_facilities_sets_note() -> None:
    ctx = report_pdf._build_context(
        session_id=uuid.uuid4(),
        rule_eval_result=_rule(required_facilities=[]),
        estimate_dict=None,
        address=None,
        judgment_schema={},
        overlay={
            "available": False,
            "svg": None,
            "caption": "",
            "unavailable_reason": "x",
        },
        origin="https://jippin.ai",
        now=datetime(2026, 6, 29, tzinfo=timezone.utc),
    )["report"]
    assert ctx["facilities"] == []
    assert ctx["facilities_empty_note"] == report_content.FACILITIES_EMPTY_NOTE
    assert ctx["estimate"] is None


def test_register_check_notes_from_supplement() -> None:
    # 대화에서 확인한 건축물대장 사실(위반·행위허가 이력)이 리포트 '추가 확인' 문구로
    # 환산된다(#register-supplement-persist, Codex P1).
    notes = report_content.register_check_notes(
        {
            "register_supplement": {
                "is_violation": True,
                "permit_entries": [
                    {
                        "date": "2009-03-17",
                        "reason": "행위허가:거실과(와) 발코니 사이 비내력벽 철거",
                        "source": "전유부",
                    }
                ],
            }
        }
    )
    assert len(notes) == 2
    assert "위반건축물" in notes[0]
    assert "행위허가" in notes[1] and "2009-03-17" in notes[1]
    assert report_content.register_check_notes({}) == []
    assert report_content.register_check_notes(None) == []


def test_register_check_notes_dropped_on_address_change() -> None:
    # 주소 지문 불일치(조회 후 주소 변경 → 다른 건물) — 옛 건물의 위반/이력을 새
    # 리포트에 붙이지 않는다(#register-supplement-address-fingerprint, Codex P1).
    # 지문은 내용 기반이다: session_addresses.id 는 upsert 가 보존하는 안정 ID 라
    # 주소를 고쳐도 안 변한다 — id 비교로는 stale 을 못 거른다.
    old_addr = {"road_address": "서울 강남구 테헤란로 1", "unit_ho": "101호"}
    supplement = {
        "register_supplement": {
            "is_violation": True,
            "address_fingerprint": report_content.address_fingerprint(old_addr),
            "permit_entries": [{"reason": "행위허가:비내력벽 철거"}],
        }
    }
    # 지문 일치 → 노출.
    assert (
        report_content.register_check_notes(supplement, current_address=old_addr) != []
    )
    # 지문 불일치(주소 변경 — row id 가 같아도 내용이 다르면 차단) / 현재 주소 미상 → 차단.
    new_addr = {"road_address": "부산 해운대구 달맞이길 2", "unit_ho": "101호"}
    assert (
        report_content.register_check_notes(supplement, current_address=new_addr) == []
    )
    assert report_content.register_check_notes(supplement) == []


def test_address_fingerprint_normalizes() -> None:
    assert report_content.address_fingerprint(None) == ""
    assert report_content.address_fingerprint({}) == ""
    a = {"road_address": " 서울 강남구 테헤란로 1 ", "unit_ho": "101호"}
    b = {"road_address": "서울 강남구 테헤란로 1", "unit_ho": "101호"}
    assert report_content.address_fingerprint(a) == report_content.address_fingerprint(
        b
    )


def test_build_context_appends_register_notes() -> None:
    ctx = report_pdf._build_context(
        session_id=uuid.uuid4(),
        rule_eval_result=_rule(),
        estimate_dict=None,
        address=None,
        judgment_schema={
            "register_supplement": {
                "is_violation": False,
                "permit_entries": [
                    {
                        "date": "2009-03-17",
                        "reason": "행위허가:비내력벽 철거",
                        "source": "전유부",
                    }
                ],
            }
        },
        overlay={
            "available": False,
            "svg": None,
            "caption": "",
            "unavailable_reason": "x",
        },
        origin="https://jippin.ai",
        now=datetime(2026, 6, 29, tzinfo=timezone.utc),
    )["report"]
    assert any("행위허가" in c for c in ctx["additional_checks"])


def test_pdf_checks_trim_and_deduplicate_without_mutating_input() -> None:
    checks = ["  배관 확인", "", " ", "배관 확인 ", "도면 대조"]
    ctx = report_pdf._build_context(
        session_id=uuid.uuid4(),
        rule_eval_result=_rule(additional_checks=checks),
        estimate_dict=None,
        address=None,
        judgment_schema={},
        overlay={"available": False},
        origin="https://jippin.ai",
        now=datetime(2026, 6, 29, tzinfo=timezone.utc),
    )
    assert ctx["report"]["additional_checks"] == ["배관 확인", "도면 대조"]
    assert len(checks) == 5


def test_pdf_legend_only_includes_drawn_objects_and_keeps_selected_type() -> None:
    html = report_pdf.render_html(_sample_context())
    legend = html.split('class="legend">', 1)[1].split("</div>", 1)[0]
    assert "번호" in legend and "비내력벽 후보" in legend
    assert "창호" not in legend and "미확정 벽" not in legend
    assert report_content.LEGAL_NOTICE in html


def test_render_html_contains_all_sections() -> None:
    html = report_pdf.render_html(_sample_context())
    assert len(html) > 3000
    # 5개 섹션 + 핵심 데이터가 HTML 에 실제로 박혀 있어야 한다.
    assert "AI 사전검토 리포트" in html
    assert "조건부 가능" in html  # 판정 배너
    assert "<svg" in html and "data:image/png;base64," in html  # 도면 오버레이
    assert "내력벽과 비내력벽" in html  # 벽체 교육 박스
    assert "필요 안전시설" in html
    assert "방화판" in html  # 시설 고정 설명
    assert "예상 견적" in html  # 견적 섹션
    assert "진행 일정" in html  # 일정 섹션
    assert "STEP 1" in html  # 일정 스테퍼
    assert "https://jippin.ai/leads/new" in html  # 상담 링크
    assert report_content.LEGAL_NOTICE in html  # 법적 고지


def test_pdf_bytes_when_weasyprint_available() -> None:
    """WeasyPrint 시스템 라이브러리가 있으면 실제 PDF 바이트(%PDF)까지 검증."""

    html = report_pdf.render_html(_sample_context())
    try:
        pdf = report_pdf._html_to_pdf(html)
    except (ImportError, OSError) as exc:  # GTK/pango 미설치 환경은 스킵.
        pytest.skip(f"WeasyPrint unavailable: {exc}")
    assert pdf[:5] == b"%PDF-"
    assert len(pdf) > 1000


# ───────────────── 2026-09 디자인 감사: 판정별 게이팅 · 섹션 번호 ─────────────────


def _ctx_for(verdict: str) -> dict:
    return report_pdf._build_context(
        session_id=uuid.uuid4(),
        rule_eval_result=_rule(verdict=verdict),
        estimate_dict={
            "items": [{"label": "행위허가 대행", "amount_min": 330_000}],
            "fixed_total_min": 330_000,
            "has_variable_items": False,
            "source_url": "/faq?category=cost",
            "disclaimer": "예상 범위예요.",
        },
        address=None,
        judgment_schema={},
        overlay={
            "available": False,
            "svg": None,
            "caption": "",
            "unavailable_reason": "x",
        },
        origin="https://jippin.ai",
        now=datetime(2026, 6, 29, tzinfo=timezone.utc),
    )["report"]


def test_deny_report_omits_schedule_and_estimate() -> None:
    ctx = _ctx_for("DENY")
    assert ctx["schedule"] is None
    assert ctx["estimate"] is None
    html = report_pdf.render_html({"report": ctx})
    assert 'class="sec-title">진행 일정<' not in html
    assert 'class="sec-title">예상 견적<' not in html


def test_hold_report_omits_estimate_and_schedule() -> None:
    # 운영 estimate.compute_estimate 는 ALLOW·WARN 만 산출(_ESTIMABLE_VERDICTS) — HOLD 에
    # 견적을 실으면 웹·PDF 안내와 어긋난다.
    ctx = _ctx_for("HOLD")
    assert ctx["schedule"] is None
    assert ctx["estimate"] is None


def test_allow_and_warn_keep_schedule() -> None:
    assert _ctx_for("ALLOW")["schedule"] == report_content.SCHEDULE
    assert _ctx_for("WARN")["schedule"] == report_content.SCHEDULE


def test_section_numbers_are_consecutive_without_legal_basis() -> None:
    import re

    html = report_pdf.render_html(_sample_context())  # WARN · legal_basis 없음
    nums = [int(n) for n in re.findall(r'class="sec-num">(\d+)<', html)]
    assert nums == list(range(1, len(nums) + 1))
    assert nums == [1, 2, 3, 4]  # 도면 · 요소 · 견적 · 일정


def test_consultation_copy_has_no_absolute_claims() -> None:
    c = report_content.consultation_view("https://jippin.ai")
    assert "100%" not in c["headline"] and "100%" not in c["body"]
