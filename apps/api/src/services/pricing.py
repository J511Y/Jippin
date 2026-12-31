"""방화시설 예상 금액 — 창 길이로 계산하는 표준 단가(부가세 포함).

단가는 현장을 의뢰한(접수한) 날짜로 정한다. 시공일이 아니다. 값의 정본은 워크의 청구
기본 단가와 채널톡 도큐먼트 FAQ 단가표이고, 여기는 그 사본이다 — 단가가 바뀌면
``agent/service_knowledge.json`` 의 단가 문구와 함께 고친다.

시공은 최소 3m 요금이다 — 3m 보다 짧아도 3m 로 계산한다. 방화판과 방화유리를 한 현장에
함께 시공하면 두 길이를 합쳐 3m 를 보므로 품목마다 최소가 1.5m 로 낮아진다(홈페이지
``lib/pricing.ts`` 의 예상 금액 계산기와 같은 규칙).

모델이 직접 셈하면 틀릴 수 있어 계산은 이 모듈이 한다.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

Material = Literal["panel", "glass"]

_KST = ZoneInfo("Asia/Seoul")
DETECTOR_UNIT = 10_000
MAX_LENGTH_M = 30.0
MAX_DETECTORS = 20
#: 시공 최소 청구 길이(m). 한 품목만 시공할 때와 두 품목을 함께 시공할 때.
MIN_BILLED_M = 3.0
MIN_BILLED_COMBINED_M = 1.5

# (접수 시작일, 방화판 m당, 방화유리 m당). 뒤로 갈수록 최근 단가.
_PERIODS: tuple[tuple[date, int, int], ...] = (
    (date(2000, 1, 1), 50_000, 143_000),
    (date(2027, 1, 1), 55_000, 165_000),
)
_LABELS = {"panel": "방화판", "glass": "방화유리"}


def today_kst() -> date:
    return datetime.now(_KST).date()


def fire_period(on: date | None = None) -> tuple[date, int, int]:
    """그 날 새로 접수하는 현장에 적용되는 (단가 시작일, 방화판 m당, 방화유리 m당)."""

    day = on or today_kst()
    return max((period for period in _PERIODS if period[0] <= day), key=lambda p: p[0])


def billed_length_m(length_m: float, *, with_other_material: bool = False) -> float:
    """요금을 매기는 길이 — 최소 청구 길이보다 짧으면 최소 길이."""

    minimum = MIN_BILLED_COMBINED_M if with_other_material else MIN_BILLED_M
    return max(minimum, length_m)


def _applies(index: int) -> str:
    start = _PERIODS[index][0]
    if index + 1 < len(_PERIODS):
        last = _PERIODS[index + 1][0]
        end = date.fromordinal(last.toordinal() - 1)
        return f"{end.year}년 {end.month}월 {end.day}일까지 접수"
    return f"{start.year}년 {start.month}월 {start.day}일부터 접수"


def fire_quote(
    *,
    material: Material,
    length_m: float,
    detector_count: int = 0,
    with_other_material: bool = False,
    on: date | None = None,
) -> dict[str, Any]:
    """창 길이(m) × 단가 + 감지기. 접수 시기별 금액을 모두 돌려준다.

    ``with_other_material`` 은 같은 현장에 다른 품목(방화판↔방화유리)도 함께 시공하는지.
    """

    if material not in _LABELS:
        return {"ok": False, "error_code": "UNKNOWN_MATERIAL"}
    if not 0 < length_m <= MAX_LENGTH_M:
        return {
            "ok": False,
            "error_code": "LENGTH_OUT_OF_RANGE",
            "guidance": (
                "창 길이를 m 단위로 다시 확인하세요. mm 로 들었다면 1000 으로 나눕니다"
                "(4500 → 4.5). 길이를 모르면 총액을 말하지 말고 길이를 물어보세요."
            ),
        }
    if not 0 <= detector_count <= MAX_DETECTORS:
        return {"ok": False, "error_code": "DETECTOR_COUNT_OUT_OF_RANGE"}

    day = on or today_kst()
    current = max(i for i, period in enumerate(_PERIODS) if period[0] <= day)
    billed_m = billed_length_m(length_m, with_other_material=with_other_material)
    length = Decimal(str(billed_m))
    quotes = []
    for index, (_, panel, glass) in enumerate(_PERIODS):
        unit = panel if material == "panel" else glass
        installed = int((length * unit).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        quotes.append(
            {
                "applies_to": _applies(index),
                "unit_price_per_m": unit,
                "amount": installed + detector_count * DETECTOR_UNIT,
                "applies_to_new_requests_today": index == current,
            }
        )
    return {
        "ok": True,
        "material": _LABELS[material],
        "length_m": float(length_m),
        "billed_length_m": float(length),
        "minimum_note": (
            f"최소 {billed_m:g}m 요금이 적용돼 {billed_m:g}m 로 계산했어요."
            if billed_m > length_m
            else None
        ),
        "detector_count": detector_count,
        "detector_unit_price": DETECTOR_UNIT,
        "quotes": quotes,
        "includes": "자재·시공·부가세 포함",
        "caveat": "실측 전 예상 금액이라 실측 결과에 따라 달라질 수 있어요.",
        "basis": "단가는 시공일이 아니라 현장을 의뢰한 날짜로 정해요.",
    }
