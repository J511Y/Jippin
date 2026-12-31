"""방화시설 예상 금액 — 접수 시기별 단가와 반올림."""

from __future__ import annotations

from datetime import date

import pytest

from src.services import pricing


def _amounts(result: dict) -> list[int]:
    return [quote["amount"] for quote in result["quotes"]]


def test_glass_quote_matches_the_published_examples() -> None:
    # 채널톡 테스트 데이터셋 T02·T03 과 같은 값.
    plain = pricing.fire_quote(material="glass", length_m=4.5, on=date(2026, 12, 23))
    assert _amounts(plain) == [643_500, 742_500]
    with_detectors = pricing.fire_quote(
        material="glass", length_m=3.6, detector_count=2, on=date(2026, 12, 23)
    )
    assert _amounts(with_detectors) == [534_800, 614_000]
    assert with_detectors["caveat"].startswith("실측 전 예상 금액")
    assert with_detectors["includes"] == "자재·시공·부가세 포함"


def test_panel_quote_and_period_labels() -> None:
    result = pricing.fire_quote(material="panel", length_m=3, on=date(2026, 12, 31))
    assert _amounts(result) == [150_000, 165_000]
    assert [quote["applies_to"] for quote in result["quotes"]] == [
        "2026년 12월 31일까지 접수",
        "2027년 1월 1일부터 접수",
    ]
    assert [q["applies_to_new_requests_today"] for q in result["quotes"]] == [
        True,
        False,
    ]


def test_new_requests_use_the_new_price_from_2027() -> None:
    result = pricing.fire_quote(material="panel", length_m=3, on=date(2027, 1, 1))
    assert [q["applies_to_new_requests_today"] for q in result["quotes"]] == [
        False,
        True,
    ]


def test_fractional_lengths_round_to_whole_won() -> None:
    result = pricing.fire_quote(
        material="glass", length_m=2.37, with_other_material=True, on=date(2026, 6, 1)
    )
    assert _amounts(result) == [338_910, 391_050]
    assert result["minimum_note"] is None
    assert all(isinstance(amount, int) for amount in _amounts(result))


@pytest.mark.parametrize("length", [0, -1, 4500, 30.01])
def test_length_out_of_range_asks_to_check_the_unit(length: float) -> None:
    result = pricing.fire_quote(material="glass", length_m=length)
    assert result["ok"] is False
    assert result["error_code"] == "LENGTH_OUT_OF_RANGE"
    assert "1000" in result["guidance"]


def test_rejects_unknown_material_and_detector_count() -> None:
    assert pricing.fire_quote(material="door", length_m=3)["ok"] is False  # type: ignore[arg-type]
    assert (
        pricing.fire_quote(material="panel", length_m=3, detector_count=21)[
            "error_code"
        ]
        == "DETECTOR_COUNT_OUT_OF_RANGE"
    )


def test_short_lengths_are_billed_at_the_minimum() -> None:
    # 한 품목만 시공하면 3m 보다 짧아도 3m 요금.
    alone = pricing.fire_quote(material="glass", length_m=2.5, on=date(2027, 1, 1))
    assert _amounts(alone) == [429_000, 495_000]
    assert alone["length_m"] == 2.5
    assert alone["billed_length_m"] == 3.0
    assert "3m" in alone["minimum_note"]
    # 방화판과 방화유리를 함께 시공하면 품목마다 최소 1.5m.
    together = pricing.fire_quote(
        material="panel", length_m=1, with_other_material=True, on=date(2027, 1, 1)
    )
    assert _amounts(together) == [75_000, 82_500]
    assert together["billed_length_m"] == 1.5
    exact = pricing.fire_quote(material="panel", length_m=3, on=date(2027, 1, 1))
    assert exact["minimum_note"] is None
