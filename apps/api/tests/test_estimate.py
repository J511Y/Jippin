"""예상 견적 산출(REPORT-003) 테스트 — services.estimate.compute_estimate.

출력은 estimate-result.schema.json(1.1.0) 계약 정본 shape 다 — 생성된 pydantic 모델
(zippin_contracts.estimate_result)로 캐노니컬 검증한다(MEMORY: contracts 스키마가
인터페이스 정본).
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

from src.services.estimate import compute_estimate

_REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO_ROOT / "packages" / "contracts" / "python"))
from zippin_contracts.estimate_result import EstimateResult  # noqa: E402


def _rule_result(
    *, verdict: str, permit_required: bool, facility_codes: list[str]
) -> dict:
    return {
        "verdict": verdict,
        "permit_required": permit_required,
        "required_facilities": [{"code": c, "label": c} for c in facility_codes],
    }


def test_allow_with_permit_and_fire_panel_matches_contract() -> None:
    est = compute_estimate(
        _rule_result(
            verdict="ALLOW", permit_required=True, facility_codes=["FIRE_PANEL"]
        ),
        heading_households=76,
        on=date(2026, 12, 31),
    )
    assert est is not None
    EstimateResult.model_validate(est)  # 계약 정본 shape 검증

    codes = [i["code"] for i in est["items"]]
    assert codes == [
        "PERMIT_AGENCY",
        "RESIDENT_CONSENT",
        "FIRE_PANEL",
        "FIRE_GLASS_OPTION",
    ]
    # 동의서 단가 165,000원 + 방화판 150~240k(2.4m 도 최소 3m 요금) + 행위허가 330k.
    # 방화유리 선택 행은 안내용이라 합계에 들어가지 않는다.
    assert est["total_range"]["min"] == 330_000 + 165_000 + 150_000
    assert est["total_range"]["max"] == 330_000 + 165_000 + 240_000
    assert est["total_range"]["currency"] == "KRW"
    # 계약 명명 필드 — 행위허가/방화판 MoneyRange.
    assert est["permit_agency_fee_estimate"]["min"] == 330_000
    assert est["fire_panel_estimate"] == {
        "currency": "KRW",
        "min": 150_000,
        "max": 240_000,
        "basis": "가로 길이 2.4~4.8m 가정 × 50,000원/m (최소 3m 요금)",
    }
    # 방화판 대신 방화유리로 시공할 때의 금액을 함께 보여 준다.
    option = est["items"][3]
    assert option["label"] == "방화유리 시공 (방화판 대신 선택 시)"
    assert option["unit_amount"] == 143_000
    assert option["amount_min"] == 143_000 * 3
    assert option["amount_max"] == int(143_000 * 4.8)
    assert est["fire_glass_estimate"]["min"] == 143_000 * 3
    assert any("방화유리를 선택하면" in a for a in est["assumptions"])
    assert any("3m 요금" in a for a in est["assumptions"])
    # 길이 전제가 assumptions 로 명시된다.
    assert any("2.4" in a for a in est["assumptions"])
    # 미산정 항목이 없으므로 상담 필수는 아니다.
    assert est["consultation_required"] is False
    assert est["policy_version"] == "2026-12"
    assert est["source_url"] == "/faq?category=cost"
    assert est["vat_included"] is True


def test_warn_is_estimable() -> None:
    est = compute_estimate(
        _rule_result(verdict="WARN", permit_required=True, facility_codes=[])
    )
    assert est is not None
    EstimateResult.model_validate(est)
    assert est["total_range"]["min"] == est["total_range"]["max"] == 330_000
    assert est["consultation_required"] is True
    assert "표제부" in est["items"][1]["note"]


@pytest.mark.parametrize(
    "households, cost",
    [
        (1, 165_000),
        (119, 165_000),
        (120, 220_000),
        (179, 220_000),
        (180, 275_000),
        (239, 275_000),
        (240, 330_000),
        (299, 330_000),
        (300, None),
        (1000, None),
        (None, None),
        (0, None),
        (-1, None),
        (True, None),
        ("101", None),
        (121.5, None),
    ],
)
def test_consent_heading_tiers(households, cost):
    est = compute_estimate(
        _rule_result(verdict="ALLOW", permit_required=True, facility_codes=[]),
        heading_households=households,
    )
    assert est
    EstimateResult.model_validate(est)
    item = est["items"][1]
    assert item["amount_min"] == item["amount_max"] == cost
    assert "표제부" in item["note"]
    assert (
        est["total_range"]["min"] == est["total_range"]["max"] == 330_000 + (cost or 0)
    )
    assert est["consultation_required"] == (cost is None)


def test_fire_glass_range_and_unpriced_items_require_consultation() -> None:
    est = compute_estimate(
        _rule_result(
            verdict="ALLOW",
            permit_required=True,
            facility_codes=["FIRE_GLASS", "AUTOMATIC_DOOR_CLOSER", "FIRE_DETECTOR"],
        ),
        on=date(2026, 12, 31),
    )
    assert est is not None
    EstimateResult.model_validate(est)
    by_code = {i["code"]: i for i in est["items"]}
    # 방화유리는 m당 143,000원 — 길이 전제(2.4~4.8m)로 범위 산정.
    assert by_code["FIRE_GLASS"]["unit_amount"] == 143_000
    assert by_code["FIRE_GLASS"]["amount_min"] == 143_000 * 3  # 최소 3m 요금
    assert by_code["FIRE_GLASS"]["amount_max"] == int(143_000 * 4.8)
    assert est["fire_glass_estimate"]["min"] == 143_000 * 3
    # 방화유리가 필수인 집에는 선택 행을 따로 두지 않는다.
    assert "FIRE_GLASS_OPTION" not in by_code
    assert not any("방화유리를 선택하면" in a for a in est["assumptions"])
    # 방화문·화재감지기는 현장/별도 견적(금액 미산정) → 합산 제외 + 상담 권고.
    for code in ("FIRE_DOOR", "FIRE_DETECTOR"):
        assert by_code[code]["amount_min"] is None
        assert by_code[code]["unit_amount"] is None
    assert est["consultation_required"] is True
    assert est["variance_notes"]
    # 미산정 항목은 total_range 에 포함되지 않는다.
    assert est["total_range"]["max"] == 330_000 + int(143_000 * 4.8)


def test_deny_returns_none() -> None:
    assert (
        compute_estimate(
            _rule_result(verdict="DENY", permit_required=True, facility_codes=[])
        )
        is None
    )


def test_hold_returns_none() -> None:
    assert (
        compute_estimate(
            _rule_result(verdict="HOLD", permit_required=False, facility_codes=[])
        )
        is None
    )


def test_no_permit_no_facilities_returns_none() -> None:
    # 가능 판정이지만 행위허가도 시설도 없으면 견적 항목이 없어 None.
    assert (
        compute_estimate(
            _rule_result(verdict="ALLOW", permit_required=False, facility_codes=[])
        )
        is None
    )


def test_malformed_input_returns_none() -> None:
    assert compute_estimate(None) is None
    assert compute_estimate({}) is None
    assert compute_estimate({"verdict": "ALLOW"}) is None  # permit 없음 → 항목 0


def test_fire_unit_prices_follow_the_day_the_estimate_is_made() -> None:
    # 2027-01-01 접수분부터 방화판 55,000원/m, 방화유리 165,000원/m.
    est = compute_estimate(
        _rule_result(
            verdict="ALLOW",
            permit_required=False,
            facility_codes=["FIRE_PANEL", "FIRE_GLASS"],
        ),
        on=date(2027, 1, 1),
    )
    assert est is not None
    EstimateResult.model_validate(est)
    by_code = {i["code"]: i for i in est["items"]}
    assert by_code["FIRE_PANEL"]["unit_amount"] == 55_000
    assert by_code["FIRE_GLASS"]["unit_amount"] == 165_000
    assert est["fire_panel_estimate"]["min"] == 55_000 * 3
    assert "× 55,000원/m" in est["fire_panel_estimate"]["basis"]
    assert est["fire_glass_estimate"]["max"] == int(165_000 * 4.8)
    assert "× 165,000원/m" in est["fire_glass_estimate"]["basis"]
    # 둘 다 필수로 나온 판정이면 둘 다 합계에 들어간다.
    assert est["total_range"]["min"] == 55_000 * 3 + 165_000 * 3
    assert est["policy_version"] == "2027-01"
