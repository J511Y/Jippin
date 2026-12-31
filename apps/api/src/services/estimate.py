"""사전검토 예상 견적 산출 (REPORT-003, SDD §4.9 REPORT.estimate) — CMP-DIRECT.

룰 판정 결과(rule-eval-result)를 입력으로 사전검토 단계의 **예상 견적 범위**를 산출한다.
법적 판단은 RULE 이, 견적 계산은 본 모듈이 담당해 책임을 분리한다(SDD §4.9).

출력은 ``packages/contracts/schemas/estimate-result.schema.json``(1.1.0) 정본 shape 다 —
필수: schema_version/total_range/assumptions/policy_version/consultation_required,
표시용: items/vat_included/source_url/disclaimer. 현장 치수(방화판 길이 등)가 없는 항목은
**운영 전제(assumptions)** 로 범위를 만들고 그 전제를 결과에 명시한다(SDD §4.9 — 항목
미산정 시 총액 폭이 넓어질 수 있음). 전제조차 둘 수 없는 항목(방화문·감지기)은 합산에서
제외하고 variance_notes + consultation_required=true 로 상담을 권고한다
(PRICING_POLICY_MISSING 경로).

단가 정본은 운영 비용 안내(``/faq?category=cost``)의 단가표다 — 본 모듈의 단가는 그
목록을 미러링한 정책 스냅샷이며, ``policy_version`` 으로 산정 시점을 기록하고
``source_url`` 로 사용자에게 상세를 연결한다. DB·네트워크를 쓰지 않으며, 입력이 견적
비대상(불가/보류)이면 None 을 돌린다.

방화판·방화유리 단가는 접수일로 정한다(``services.pricing``). 사전검토 견적은 아직
의뢰하지 않은 현장의 금액이므로 **견적을 내는 날** 새로 접수하면 적용될 단가를 쓴다.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from .pricing import MIN_BILLED_M, billed_length_m, fire_period

#: estimate-result.schema.json 의 ``schema_version`` const.
ESTIMATE_RESULT_SCHEMA_VERSION = "1.1.0"

#: 워크 consent-billing-tier.ts / prisma/seed.ts, 해당 동 표제부 세대수 기준(VAT 포함).
#: 방화시설 단가가 이보다 나중에 바뀌면 그 시작 월이 정책 버전이 된다.
_BASE_POLICY_MONTH = date(2026, 12, 1)

#: 비용 안내 FAQ — 사용자가 단가 상세를 확인할 정본 링크.
PRICING_SOURCE_URL = "/faq?category=cost"

#: 견적을 내는 판정 — 가능(ALLOW)/조건부(WARN)만. 불가(DENY)·보류(HOLD)는 견적이
#: 무의미하거나 시기상조라 산출하지 않는다.
_ESTIMABLE_VERDICTS: frozenset[str] = frozenset({"ALLOW", "WARN"})

# --- 운영 전제(assumptions) — 치수 미수집 항목의 범위 산정 기준 ----------------
#: 방화판/방화유리 설치 길이 전제(m). 국내 아파트 발코니 창호 가로 폭의 통상 범위 —
#: 침실 발코니(약 2.4m)~대형 거실 발코니(약 4.8m). 현장 실측 전 예비 범위 산정용.
_FIRE_GUARD_LENGTH_MIN_M = 2.4
_FIRE_GUARD_LENGTH_MAX_M = 4.8
# 구간의 상한은 '미만'이다. 300세대 이상은 별도 산정한다.
_CONSENT_TIERS = ((120, 165_000), (180, 220_000), (240, 275_000), (300, 330_000))

_LENGTH_ASSUMPTION = (
    f"방화판·방화유리 길이 {_FIRE_GUARD_LENGTH_MIN_M}~{_FIRE_GUARD_LENGTH_MAX_M}m 기준이에요. "
    f"{MIN_BILLED_M:g}m보다 짧아도 {MIN_BILLED_M:g}m 요금이 적용돼요."
)
_GLASS_OPTION_ASSUMPTION = "합계는 방화판 기준이에요. 방화유리를 선택하면 방화판 금액 대신 방화유리 금액이 들어가요."

#: 방화판 대신 고를 수 있는 방화유리 금액 — 안내용 행이라 합계에 넣지 않는다.
_FIRE_GLASS_OPTION_CODE = "FIRE_GLASS_OPTION"


def _fire_guard_range(unit_price: int) -> tuple[int, int, str]:
    """길이 전제 × m당 단가 → (최소, 최대, 산정 기준). 최소 청구 길이를 적용한다."""

    low = int(unit_price * billed_length_m(_FIRE_GUARD_LENGTH_MIN_M))
    high = int(unit_price * billed_length_m(_FIRE_GUARD_LENGTH_MAX_M))
    basis = (
        f"가로 길이 {_FIRE_GUARD_LENGTH_MIN_M}~{_FIRE_GUARD_LENGTH_MAX_M}m 가정 "
        f"× {unit_price:,}원/m (최소 {MIN_BILLED_M:g}m 요금)"
    )
    return low, high, basis


def consent_fee(dong_households: int | None) -> int | None:
    """발급된 동별 표제부의 세대수에만 적용하는 부가세 포함 구간 정액."""
    if type(dong_households) is not int or dong_households <= 0:
        return None
    return next(
        (price for below, price in _CONSENT_TIERS if dong_households < below), None
    )


def _money_range(min_won: int, max_won: int, basis: str) -> dict[str, Any]:
    """계약 $defs/MoneyRange 1건."""

    return {"currency": "KRW", "min": min_won, "max": max_won, "basis": basis}


def _item(
    code: str,
    label: str,
    *,
    amount_min: int | None = None,
    amount_max: int | None = None,
    unit_amount: int | None = None,
    unit: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """견적 항목 1건 (계약 $defs/EstimateItem). amount 가 모두 None 이면 현장 견적."""

    return {
        "code": code,
        "label": label,
        "amount_min": amount_min,
        "amount_max": amount_max,
        "unit_amount": unit_amount,
        "unit": unit,
        "note": note,
    }


def compute_estimate(
    rule_eval_result: dict[str, Any] | None,
    *,
    heading_households: int | None = None,
    on: date | None = None,
) -> dict[str, Any] | None:
    """rule-eval-result → 예상 견적(EstimateResult 계약 1.1.0). 견적 비대상이면 None.

    /faq?category=cost 단가표 기반:
    - 행위허가 대행(기본 패키지) 330,000원(정액) — permit_required 일 때.
    - 입주민 동의서 대행은 발급 표제부 해당 동의 세대수 구간별 정액.
    - 방화판·방화유리 시공은 m당 단가 × 길이 2.4~4.8m 전제 범위 — FIRE_PANEL /
      FIRE_GLASS 필요 시. 단가는 ``on``(기본 오늘, 한국 시간)에 접수하는 현장의 값이고,
      3m 보다 짧은 길이는 3m 요금으로 본다.
    - 방화판이 필요한 집은 방화유리로 바꿔 시공할 수 있어, 방화유리 금액을 안내용 행
      (FIRE_GLASS_OPTION)으로 함께 싣는다. 합계에는 방화판 금액만 넣는다.
    - 방화문(AUTOMATIC_DOOR_CLOSER)·화재감지기(FIRE_DETECTOR)는 현장/별도 견적
      항목(금액 미산정) — variance_notes + consultation_required=true.
    """

    if not isinstance(rule_eval_result, dict):
        return None
    verdict = rule_eval_result.get("verdict")
    if verdict not in _ESTIMABLE_VERDICTS:
        return None

    price_start, panel_unit, glass_unit = fire_period(on)
    permit_required = bool(rule_eval_result.get("permit_required"))
    facilities = rule_eval_result.get("required_facilities")
    codes = {
        f.get("code")
        for f in (facilities if isinstance(facilities, list) else [])
        if isinstance(f, dict)
    }

    items: list[dict[str, Any]] = []
    assumptions: list[str] = []
    variance_notes: list[str] = []
    named_ranges: dict[str, dict[str, Any]] = {}
    unpriced_labels: list[str] = []

    if permit_required:
        permit_range = _money_range(
            330_000, 330_000, "행위허가 대행 기본 패키지 정액(330,000원)"
        )
        named_ranges["permit_agency_fee_estimate"] = permit_range
        items.append(
            _item(
                "PERMIT_AGENCY",
                "행위허가 대행 (기본 패키지)",
                amount_min=330_000,
                amount_max=330_000,
                note="허가 접수·도면 수정·구조안전확인서·사용검사 신청",
            )
        )
        amount = consent_fee(heading_households)
        note = "표제부에서 해당 동 세대수 확인 필요"
        if type(heading_households) is int and heading_households > 0:
            note = f"표제부 기준 · 해당 동 {heading_households:,}세대"
            if amount is None:
                note += " · 개별 산정"
        if amount is None:
            unpriced_labels.append("입주민 동의서 대행")
        items.append(
            _item(
                "RESIDENT_CONSENT",
                "입주민 동의서 대행",
                amount_min=amount,
                amount_max=amount,
                note=note,
            )
        )

    fire_guard_used = False
    if "FIRE_PANEL" in codes:
        panel_min, panel_max, panel_basis = _fire_guard_range(panel_unit)
        named_ranges["fire_panel_estimate"] = _money_range(
            panel_min, panel_max, panel_basis
        )
        items.append(
            _item(
                "FIRE_PANEL",
                "방화판 시공",
                amount_min=panel_min,
                amount_max=panel_max,
                unit_amount=panel_unit,
                unit="원/m",
                note="실측 후 확정",
            )
        )
        fire_guard_used = True
        if "FIRE_GLASS" not in codes:
            option_min, option_max, option_basis = _fire_guard_range(glass_unit)
            named_ranges["fire_glass_estimate"] = _money_range(
                option_min, option_max, option_basis
            )
            items.append(
                _item(
                    _FIRE_GLASS_OPTION_CODE,
                    "방화유리 시공 (방화판 대신 선택 시)",
                    amount_min=option_min,
                    amount_max=option_max,
                    unit_amount=glass_unit,
                    unit="원/m",
                    note="합계에는 넣지 않았어요 · 실측 후 확정",
                )
            )
    if "FIRE_GLASS" in codes:
        glass_min, glass_max, glass_basis = _fire_guard_range(glass_unit)
        named_ranges["fire_glass_estimate"] = _money_range(
            glass_min, glass_max, glass_basis
        )
        items.append(
            _item(
                "FIRE_GLASS",
                "방화유리 시공",
                amount_min=glass_min,
                amount_max=glass_max,
                unit_amount=glass_unit,
                unit="원/m",
                note="실측 후 확정",
            )
        )
        fire_guard_used = True
    if fire_guard_used:
        assumptions.append(_LENGTH_ASSUMPTION)
    if any(item["code"] == _FIRE_GLASS_OPTION_CODE for item in items):
        assumptions.append(_GLASS_OPTION_ASSUMPTION)

    if "AUTOMATIC_DOOR_CLOSER" in codes:
        items.append(
            _item(
                "FIRE_DOOR",
                "대피공간 방화문",
                note="출입구 자동닫힘 방식",
            )
        )
        unpriced_labels.append("대피공간 방화문")
    if "FIRE_DETECTOR" in codes:
        items.append(
            _item(
                "FIRE_DETECTOR",
                "화재감지기 설치",
                note="설치 개수에 따라 산정",
            )
        )
        unpriced_labels.append("화재감지기")

    if not items:
        return None

    priced = [
        i
        for i in items
        if isinstance(i.get("amount_min"), int) and i["code"] != _FIRE_GLASS_OPTION_CODE
    ]
    total_min = sum(i["amount_min"] for i in priced)
    total_max = sum(
        i["amount_max"] if isinstance(i.get("amount_max"), int) else i["amount_min"]
        for i in priced
    )
    total_basis = (
        f"산정 가능 항목 {len(priced)}건 합산 (전제 기반 범위)"
        if priced
        else "산정 가능한 항목이 없어 범위를 내지 못했어요"
    )

    consultation_required = bool(unpriced_labels) or not priced
    if unpriced_labels:
        variance_notes.append(
            f"{', '.join(unpriced_labels)} 비용은 합계에서 제외했어요."
        )

    return {
        "schema_version": ESTIMATE_RESULT_SCHEMA_VERSION,
        **named_ranges,
        "total_range": _money_range(total_min, total_max, total_basis),
        "assumptions": assumptions,
        "policy_version": max(_BASE_POLICY_MONTH, price_start).strftime("%Y-%m"),
        "variance_notes": variance_notes,
        "consultation_required": consultation_required,
        "items": items,
        "vat_included": True,
        "source_url": PRICING_SOURCE_URL,
        "disclaimer": "현장 조건에 따라 달라질 수 있어요.",
    }
