"""도메인 도구 실서비스 연결 테스트 — CMP-DIRECT.

search_address(juso)·check_building_register(CODEF)·evaluate_rules(rule_engine) 가
실제 서비스에 연결되고, 실패를 구조화 결과로 degrade 하는지 검증한다. juso/CODEF 는
monkeypatch 로 대체하고, rule_engine 은 순수 함수라 실호출한다.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from src.agent.tools import domain
from src.errors import ZippinException
from src.services import home_check, leads, main_flow, report_content, session_register


async def test_search_address_wraps_results(monkeypatch) -> None:
    async def fake_search(*, keyword: str, **_: object) -> dict[str, object]:
        assert keyword == "테헤란로"
        return {"total_count": 2, "items": [{"road_addr": "A"}, {"road_addr": "B"}]}

    monkeypatch.setattr(leads, "search_addresses", fake_search)
    res = await domain.search_address_impl(keyword="테헤란로")
    assert res["ok"] is True
    assert res["total_count"] == 2
    assert len(res["items"]) == 2


async def test_search_address_degrades_on_service_error(monkeypatch) -> None:
    async def fake_search(*, keyword: str, **_: object) -> dict[str, object]:
        raise ZippinException("키 없음", code="JUSO_CONFM_KEY_MISSING", http_status=503)

    monkeypatch.setattr(leads, "search_addresses", fake_search)
    res = await domain.search_address_impl(keyword="x")
    assert res["ok"] is False
    assert res["error_code"] == "JUSO_CONFM_KEY_MISSING"


def _mock_unit(monkeypatch, *, job_id=None, dong="101", ho="1502", queried=None):
    addr = {
        "road_address": "서울시 강남구 테헤란로 1",
        "building_dong": dong,
        "unit_ho": ho,
    }
    js = {}
    if job_id:
        js["register_request"] = {
            "status": "querying",
            "home_check_id": str(job_id),
            "address_fingerprint": report_content.address_fingerprint(queried or addr),
            "started_at": datetime.now(UTC).isoformat(),
        }

    async def fake_js(_):
        return dict(js)

    async def fake_addr(_):
        return addr

    async def merge(**kw):
        assert kw["expected_fields"]["register_request"] == js.get("register_request")
        assert kw["expected_address_fingerprint"] == report_content.address_fingerprint(
            addr
        )
        js.update(kw["patch"])
        return dict(js)

    async def pending(**_):
        return {
            "road_addr": addr["road_address"],
            "addr_dong": dong,
            "addr_ho": ho,
            "status": "querying",
        }

    monkeypatch.setattr(main_flow, "get_session_judgment_schema", fake_js)
    monkeypatch.setattr(main_flow, "get_session_address", fake_addr)
    monkeypatch.setattr(main_flow, "merge_judgment_schema", merge)
    monkeypatch.setattr(home_check, "get_home_check_row", pending)
    return js


async def test_check_building_register_starts_background_job(monkeypatch) -> None:
    # CODEF 는 느리고 취소-취약하므로 잡만 만들고 처리는 백그라운드로 돌린다.
    job_id = uuid.uuid4()
    owner = uuid.uuid4()
    ran: dict[str, object] = {}

    async def fake_create(**_: object) -> dict[str, object]:
        return {"id": job_id, "status": "querying"}

    async def fake_run(_id: uuid.UUID, **__: object) -> None:
        ran["id"] = _id

    async def no_reuse(**_: object) -> None:
        return None

    monkeypatch.setattr(home_check, "find_reusable_home_check", no_reuse)
    monkeypatch.setattr(home_check, "create_home_check", fake_create)
    monkeypatch.setattr(home_check, "run_home_check", fake_run)

    _mock_unit(monkeypatch)
    res = await domain.check_building_register_impl(
        session_id=uuid.uuid4(),
        owner_user_id=owner,
        owner_is_anonymous=False,
        road_addr="서울시 강남구 테헤란로 1",
        dong="101",
        ho="1502",
    )
    assert res["ok"] is True
    assert res["status"] == "querying"
    assert res["home_check_id"] == str(job_id)
    # 백그라운드 태스크가 실행되도록 한 틱 양보.
    await asyncio.sleep(0)
    assert ran.get("id") == job_id


async def test_check_building_register_reuses_active_job(monkeypatch) -> None:
    # #codef-idempotent: 같은 입력으로 진행 중 잡이 있으면 재사용(중복 생성/run 없음).
    job_id = uuid.uuid4()
    created = False

    async def reuse(**_: object) -> dict[str, object]:
        return {"id": job_id, "status": "querying"}

    async def fake_create(**_: object) -> dict[str, object]:
        nonlocal created
        created = True
        return {"id": uuid.uuid4(), "status": "querying"}

    async def fake_run(_id: uuid.UUID, **__: object) -> None:
        raise AssertionError("재사용 시 새 run 을 띄우면 안 된다")

    monkeypatch.setattr(home_check, "find_reusable_home_check", reuse)
    monkeypatch.setattr(home_check, "create_home_check", fake_create)
    monkeypatch.setattr(home_check, "run_home_check", fake_run)

    _mock_unit(monkeypatch)
    res = await domain.check_building_register_impl(
        session_id=uuid.uuid4(),
        owner_user_id=uuid.uuid4(),
        owner_is_anonymous=False,
        road_addr="서울시 강남구 테헤란로 1",
        dong="101",
        ho="1502",
    )
    assert res["ok"] is True
    assert res["home_check_id"] == str(job_id)
    assert created is False
    await asyncio.sleep(0)


async def test_check_building_register_degrades_on_codef_error(monkeypatch) -> None:
    async def no_reuse(**_: object) -> None:
        return None

    async def fake_create(**_: object) -> dict[str, object]:
        raise ZippinException("점검중", code="UPSTREAM_UNAVAILABLE", http_status=502)

    monkeypatch.setattr(home_check, "find_reusable_home_check", no_reuse)
    monkeypatch.setattr(home_check, "create_home_check", fake_create)
    _mock_unit(monkeypatch)
    res = await domain.check_building_register_impl(
        session_id=uuid.uuid4(),
        owner_user_id=uuid.uuid4(),
        owner_is_anonymous=False,
        road_addr="서울시 강남구 테헤란로 1",
        dong="101",
        ho="1502",
    )
    assert res["ok"] is False
    assert res["error_code"] == "UPSTREAM_UNAVAILABLE"


async def test_get_building_register_bad_and_missing_id(monkeypatch) -> None:
    res = await domain.get_building_register_impl(
        session_id=uuid.uuid4(), owner_user_id=uuid.uuid4(), home_check_id="not-a-uuid"
    )
    assert res["ok"] is False
    assert res["error_code"] == "BUILDING_REGISTER_BAD_ID"

    async def none_row(**_: object) -> None:
        return None

    job_id = uuid.uuid4()
    _mock_unit(monkeypatch, job_id=job_id)
    monkeypatch.setattr(home_check, "get_home_check_row", none_row)
    res = await domain.get_building_register_impl(
        session_id=uuid.uuid4(), owner_user_id=uuid.uuid4(), home_check_id=str(job_id)
    )
    assert res["ok"] is False
    assert res["error_code"] == "BUILDING_REGISTER_NOT_FOUND"


async def test_get_building_register_pending_returns_status_only(monkeypatch) -> None:
    job_id = uuid.uuid4()
    _mock_unit(monkeypatch, job_id=job_id)
    res = await domain.get_building_register_impl(
        session_id=uuid.uuid4(), owner_user_id=uuid.uuid4(), home_check_id=str(job_id)
    )
    assert res["ok"] is True
    assert res["status"] == "querying"
    assert "change_history" not in res


async def test_get_building_register_completed_returns_permit_history(
    monkeypatch,
) -> None:
    # 완료된 잡은 위반 여부 + 변동/행위허가 이력을 돌려준다 — "거실-발코니 비내력벽 철거
    # 행위허가" 같은 이력이 에이전트 판단 근거로 도달해야 한다(#register-readback).
    # 저장 순서(전유부 전체→표제부 전체)와 무관하게 날짜 정렬 후 최근 이력을 남기고,
    # 핵심은 세션 judgment_schema.register_supplement 로 영속한다(Codex P1/P2).
    async def completed_row(**_: object) -> dict[str, object]:
        return {
            "status": "completed",
            "violation": False,
            "exclusive_violation": False,
            "heading_violation": False,
            "building_floors": "지상 15층",
            "exclusive_floor": "3층",
            # 조회 잡이 실행된 주소 — 세션 주소와 동일 세대(접미사 유무 혼재 표기).
            "road_addr": "서울시 강남구 테헤란로 1",
            "addr_dong": "802",
            "addr_ho": "1406",
            "change_list": [
                {
                    "date": "2009-03-17",
                    "reason": "행위허가:거실과(와) 발코니 사이 비내력벽 철거",
                    "source": "exclusive",
                },
                {
                    "date": "2018-05-01",
                    "reason": "표시변경(용도변경)",
                    "source": "heading",
                },
                {"date": "1998-11-02", "reason": "신규작성(신축)", "source": "heading"},
            ],
        }

    merged: dict[str, object] = {}
    address_row = {
        "road_address": "서울시 강남구 테헤란로 1",
        "apartment_name": "장미마을",
        "building_dong": "802동",
        "unit_ho": "1406호",
    }

    async def fake_merge(**kwargs: object) -> dict[str, object]:
        merged.update(kwargs)
        return {}

    async def fake_address(sid: uuid.UUID) -> dict[str, object]:
        return address_row

    job_id = uuid.uuid4()
    _mock_unit(monkeypatch, job_id=job_id, queried=address_row, dong="802", ho="1406")
    monkeypatch.setattr(home_check, "get_home_check_row", completed_row)
    monkeypatch.setattr(main_flow, "merge_judgment_schema", fake_merge)
    monkeypatch.setattr(main_flow, "get_session_address", fake_address)
    session_id = uuid.uuid4()
    res = await domain.get_building_register_impl(
        owner_user_id=uuid.uuid4(),
        home_check_id=str(job_id),
        session_id=session_id,
    )
    assert res["ok"] is True
    assert res["status"] == "completed"
    assert res["violation"]["is_violation"] is False
    # 표제부 위반 여부는 판정하지 않으므로 에이전트에도 넘기지 않는다.
    assert "heading" not in res["violation"]
    assert res["unit_floor"] == "3층"
    # 날짜 오름차순 정렬 — 소스(전유부/표제부) 저장 순서가 아니라 시간순.
    dates = [e["date"] for e in res["change_history"]]
    assert dates == sorted(dates)
    reasons = [e["reason"] for e in res["change_history"]]
    assert any("행위허가" in r and "비내력벽" in r for r in reasons)
    # 전유부/표제부 라벨로 환산돼 내부 enum(exclusive/heading)이 노출되지 않는다.
    assert {e["source"] for e in res["change_history"]} <= {"전유부", "표제부", "대장"}
    assert "행위허가 이력 1건" in res["summary"]
    # register_supplement 영속 — 리포트(웹/PDF)가 읽는 세션 상태로 전달됐다.
    assert merged["session_id"] == session_id
    patch = merged["patch"]
    assert patch["register_supplement"]["is_violation"] is False
    assert patch["register_supplement"]["unit_floor"] == "3층"
    # 내용 기반 주소 지문 — 주소 변경 시 리포트 조립이 stale supplement 를 걸러내는
    # 근거(session_addresses.id 는 upsert 가 보존해 지문으로 못 쓴다).
    from src.services import report_content

    assert patch["register_supplement"][
        "address_fingerprint"
    ] == report_content.address_fingerprint(address_row)
    assert patch["register_supplement"]["address_fingerprint"] != ""
    assert any(
        "행위허가" in str(e.get("reason"))
        for e in patch["register_supplement"]["permit_entries"]
    )


async def test_get_building_register_ignores_legacy_heading_violation(
    monkeypatch,
) -> None:
    # 표제부 때문에 위반으로 저장된 과거 행 — 에이전트에는 전유부 기준으로 넘긴다.
    async def completed_row(**_: object) -> dict[str, object]:
        return {
            "road_addr": "서울시 강남구 테헤란로 1",
            "addr_dong": "101",
            "addr_ho": "1502",
            "exclusive_floor": "3층",
            "status": "completed",
            "violation": True,
            "exclusive_violation": False,
            "heading_violation": True,
            "change_list": [],
        }

    job_id = uuid.uuid4()
    _mock_unit(monkeypatch, job_id=job_id)
    monkeypatch.setattr(home_check, "get_home_check_row", completed_row)
    res = await domain.get_building_register_impl(
        session_id=uuid.uuid4(),
        owner_user_id=uuid.uuid4(),
        home_check_id=str(job_id),
    )
    assert res["ok"] is True
    assert res["violation"] == {"is_violation": False, "exclusive": False}
    assert "위반건축물 표시 없음" in res["summary"]


async def test_get_building_register_skips_persist_on_address_change(
    monkeypatch,
) -> None:
    # 조회가 도는 사이 세션 주소가 바뀌면(row 주소 ≠ 현재 주소) supplement 를 영속하지
    # 않는다 — 옛 건물 결과에 새 주소 지문이 찍히는 레이스 차단(Codex 5R P1).
    async def completed_row(**_: object) -> dict[str, object]:
        return {
            "status": "completed",
            "violation": True,
            "road_addr": "서울시 강남구 테헤란로 1",
            "addr_dong": "802",
            "addr_ho": "1406",
            "change_list": [],
        }

    async def fake_merge(**kwargs: object) -> dict[str, object]:
        raise AssertionError("주소 불일치면 영속까지 가면 안 된다")

    async def changed_address(sid: uuid.UUID) -> dict[str, object]:
        return {"road_address": "부산 해운대구 달맞이길 2", "unit_ho": "1406호"}

    job_id = uuid.uuid4()
    _mock_unit(monkeypatch, job_id=job_id)
    monkeypatch.setattr(home_check, "get_home_check_row", completed_row)
    monkeypatch.setattr(main_flow, "merge_judgment_schema", fake_merge)
    monkeypatch.setattr(main_flow, "get_session_address", changed_address)
    res = await domain.get_building_register_impl(
        owner_user_id=uuid.uuid4(),
        home_check_id=str(job_id),
        session_id=uuid.uuid4(),
    )
    # 옛 주소 이력이 모델에게도 새 세대 결과로 전달되지 않아야 한다.
    assert res["ok"] is False
    assert res["error_code"] == "REGISTER_ADDRESS_MISMATCH"
    assert "violation" not in res


def test_change_date_key_handles_unpadded_dates() -> None:
    # 구 워커의 무패딩 표기("2024.9.30")는 문자열 정렬이 깨진다 — (연,월,일) 파싱 키로
    # 시간순을 보장한다. 파싱 불가는 가장 오래된 것으로.
    assert session_register._change_date_key(
        "2024.9.30"
    ) < session_register._change_date_key("2024.10.01")
    assert session_register._change_date_key("2011.5.20") == (2011, 5, 20)
    assert session_register._change_date_key("2009-03-17") == (2009, 3, 17)
    assert session_register._change_date_key(None) == (0, 0, 0)
    assert session_register._change_date_key("이하여백") == (0, 0, 0)


async def test_confirm_address_sanitizes_non_domain_exception(monkeypatch) -> None:
    # #sanitize-tool-message: 비-도메인 예외의 str(exc)(주소·SQL·URL 가능)를 노출하지 않고
    # 안정적 문구만 반환한다. message 는 runner 가 output_summary 로 승격해 영속하므로.
    secret = "강남구 테헤란로 99, password=hunter2"

    async def boom(**_: object) -> dict[str, object]:
        raise RuntimeError(secret)

    monkeypatch.setattr(main_flow, "upsert_session_address", boom)
    res = await domain.confirm_address_impl(
        session_id=uuid.uuid4(),
        owner_user_id=uuid.uuid4(),
        owner_is_anonymous=False,
        road_address="강남구 테헤란로 99",
    )
    assert res["ok"] is False
    assert res["error_code"] == "ADDRESS_UPSERT_FAILED"
    assert secret not in res["message"]
    assert "hunter2" not in res["message"]


async def test_confirm_address_accepts_apartment_only(monkeypatch) -> None:
    # #address-apt-identity: 도로명/지번 없이 아파트명+동+호 만으로도 주소를 확정·저장한다
    # (building_identity 로 구성). 과거엔 INSUFFICIENT_ADDRESS_DATA 로 거절돼 아파트명조차
    # 저장 못 했다 — 보유 도면 검색·세션 주소 컨텍스트가 막히던 문제.
    from tests._main_flow_db_fake import install_main_flow_fake

    fake = install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    session_id = session["id"]
    res = await domain.confirm_address_impl(
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
        apartment_name="장미마을",
        building_dong="802동",
        unit_ho="1406호",
    )
    assert res["ok"] is True
    assert res["address"]["apartment_name"] == "장미마을"
    # 세션 주소가 실제로 저장됐고, building_identity 로 충분성 통과.
    saved = next(
        r for r in fake.session_addresses.values() if r["session_id"] == session_id
    )
    assert saved["apartment_name"] == "장미마을"
    assert saved["building_identity"]["apartment_name"] == "장미마을"
    assert saved["building_identity"]["unit_ho"] == "1406호"


async def _session_for_rules(monkeypatch) -> tuple[uuid.UUID, object]:
    from tests._main_flow_db_fake import install_main_flow_fake

    fake = install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    return session["id"], fake


async def test_evaluate_rules_load_bearing_denies(monkeypatch) -> None:
    session_id, fake = await _session_for_rules(monkeypatch)
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={
            "wall_type": "LOAD_BEARING",
            "floor_count": 5,
            "has_sprinkler": True,
            "has_evacuation_space": True,
            "stairwell_count": 2,
            "window_form": "FIXED",
            "fire_zone": False,
        },
    )
    assert res["ok"] is True
    assert res["result"]["verdict"] == "DENY"
    assert res["result"]["schema_version"]
    # 판정이 세션에 영속돼 리포트 정본이 된다(#session-verdict). status 는 건드리지
    # 않는다(asset-only 세션의 report_ready 전이를 reference-scope 트리거가 막으므로).
    assert fake.sessions[session_id]["rule_eval_result"]["verdict"] == "DENY"
    assert fake.sessions[session_id]["rule_evaluated_at"] is not None


async def test_evaluate_rules_minimal_input_is_conservative_warn(monkeypatch) -> None:
    # v2: 벽 종류만 알고 나머지 안전 변수가 미확인(발코니 확장 여부도 미상)이면 HOLD 가
    # 아니라 보수적 가정 + 미확인 caveat → WARN(리포트 생성). 벽 종류만 HOLD 사유다.
    session_id, _fake = await _session_for_rules(monkeypatch)
    res = await domain.evaluate_rules_impl(
        session_id=session_id, judgment_values={"wall_type": "NON_LOAD_BEARING"}
    )
    assert res["ok"] is True
    assert res["result"]["verdict"] == "WARN"


def test_apply_vlm_hints_fills_missing_respects_llm() -> None:
    from src.services import rule_engine

    clean = {"has_sprinkler": True}  # LLM 이 직접 준 값
    js = {
        "vlm_supplement": {
            "judgment_hints": {
                "has_sprinkler": False,  # LLM 우선 → 무시
                "stairwell_count": 2,  # 채움
                "balcony_attached": False,  # 채움
                "window_form": None,  # None → 안 채움
            }
        }
    }
    accepted = set(rule_engine.JUDGMENT_VALUE_FIELDS) | set(rule_engine.CONTEXT_FIELDS)
    filled = domain._apply_vlm_hints(clean, js, accepted)
    assert clean["has_sprinkler"] is True  # LLM 값 보존
    assert clean["stairwell_count"] == 2
    assert clean["balcony_attached"] is False
    assert "window_form" not in clean
    assert set(filled) == {"stairwell_count", "balcony_attached"}


async def test_evaluate_rules_uses_vlm_hints_interior(monkeypatch) -> None:
    # VLM 힌트 balcony_attached=False(실내 가벽) + 선택으로 유도된 NON_LOAD_BEARING →
    # 발코니 확장 화재안전 룰 미적용 → ALLOW, 시설 0. 사용자에게 안전 변수를 안 물어도 됨.
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_walls": ["pred:1"],
        "wall_objects": [{"id": "pred:1", "wall_type": "NON_LOAD_BEARING"}],
        "vlm_supplement": {"judgment_hints": {"balcony_attached": False}},
    }
    res = await domain.evaluate_rules_impl(session_id=session_id, judgment_values={})
    assert res["ok"] is True
    assert res["result"]["verdict"] == "ALLOW"
    assert res["result"]["required_facilities"] == []


async def test_evaluate_rules_drops_unknown_keys(monkeypatch) -> None:
    # 계약 밖 key 는 hard-fail(RULE_INPUT_INVALID) 대신 조용히 드롭하고 평가를 진행한다 —
    # LLM 이 여분 key 를 넘겨 평가가 통째로 '실패'하는 걸 막는다. 남은 필수값이 없으면 HOLD.
    session_id, _fake = await _session_for_rules(monkeypatch)
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={"unknown_key": 1, "floor_count": 3, "has_sprinkler": True},
    )
    assert res["ok"] is True  # 실패가 아니라 정상 평가
    assert res["result"]["verdict"] == "HOLD"  # wall_type 등 미수집 → HOLD


async def test_evaluate_rules_derives_wall_type_from_selection(monkeypatch) -> None:
    # wall_type 을 안 넘겨도 selected_walls(비내력 후보)에서 서버가 자동 유도한다.
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_walls": ["pred:1"],
        "wall_objects": [{"id": "pred:1", "wall_type": "NON_LOAD_BEARING"}],
    }
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={
            "floor_count": 3,
            "has_sprinkler": True,
            "has_evacuation_space": True,
            "stairwell_count": 2,
            "window_form": "FIXED",
            "fire_zone": False,
        },
    )
    assert res["ok"] is True
    # wall_type=NON_LOAD_BEARING 으로 채워져 DENY 가 아니라 가능성 계열.
    assert res["result"]["verdict"] in ("ALLOW", "WARN")


async def test_evaluate_rules_unknown_selection_discards_model_wall_type(
    monkeypatch,
) -> None:
    # 구조 불확실 벽(UNKNOWN)이 선택에 섞여 유도가 실패하면, 모델이 넘긴
    # wall_type=NON_LOAD_BEARING 으로 HOLD 를 우회하지 못한다(#wall-unknown-hold,
    # Codex P1).
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_walls": ["pred:1", "pred:2"],
        "wall_objects": [
            {"id": "pred:1", "wall_type": "NON_LOAD_BEARING"},
            {"id": "pred:2", "wall_type": "UNKNOWN"},
        ],
    }
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={
            "wall_type": "NON_LOAD_BEARING",  # 모델의 근거 없는 단정 — 버려야 함
            "floor_count": 3,
            "has_sprinkler": True,
            "has_evacuation_space": True,
            "stairwell_count": 2,
            "window_form": "FIXED",
            "fire_zone": False,
        },
    )
    assert res["ok"] is True
    assert res["result"]["verdict"] == "HOLD"


async def test_evaluate_rules_window_only_boundary_flow(monkeypatch) -> None:
    # 창호만 고른 세션(#window-only-target) — 벽 종류 미상 HOLD 를 건너뛰고 창호
    # 경계(R-WINDOW-01)를 본다. 경계 미상이면 HOLD(재확인), LLM 이 경계를 판단해
    # BALCONY_BOUNDARY 로 넘기면 발코니 확장 경로로 평가된다.
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_windows": ["pred:7"],
        "window_objects": [{"id": "pred:7"}],
    }
    res = await domain.evaluate_rules_impl(session_id=session_id, judgment_values={})
    assert res["ok"] is True
    assert res["result"]["verdict"] == "HOLD"
    assert all("내력벽" not in c for c in res["result"].get("additional_checks", []))

    res2 = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={
            "window_demolition_boundary": "BALCONY_BOUNDARY",
            "floor_count": 3,
            "has_sprinkler": False,
            "has_evacuation_space": True,
            "stairwell_count": 1,
            "window_form": "OPENABLE",
            "fire_zone": False,
        },
    )
    assert res2["ok"] is True
    assert res2["result"]["verdict"] in ("ALLOW", "WARN")
    # 창호-only 선택도 분석+선택 요건을 충족해 판정이 영속된다(#require-analyzed-selection).
    assert fake.sessions[session_id]["rule_eval_result"] is not None


async def test_evaluate_rules_window_only_discards_model_wall_type(monkeypatch) -> None:
    # 창호-only 세션에서 모델이 (검토와 무관한 벽의) wall_type=LOAD_BEARING 을 넘겨도
    # 내력벽 철거로 오판·DENY 되지 않아야 한다 — 벽 선택이 없으면 모델 wall_type 을 버리고
    # 창호 경계로만 판단한다(#window-only-target, Codex P2).
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_windows": ["pred:7"],
        "window_objects": [{"id": "pred:7"}],
    }
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={
            "wall_type": "LOAD_BEARING",  # 무관한 벽 — 창호 경로가 격리해야 함
            "window_demolition_boundary": "BALCONY_BOUNDARY",
            "floor_count": 3,
            "has_sprinkler": False,
            "has_evacuation_space": True,
            "stairwell_count": 1,
            "window_form": "OPENABLE",
            "fire_zone": False,
        },
    )
    assert res["ok"] is True
    assert res["result"]["verdict"] != "DENY"


async def test_evaluate_rules_window_exterior_denies(monkeypatch) -> None:
    # 외기 직접 접촉 최외곽 창호 → DENY (LLM 이 EXTERIOR 로 판단해 넘긴 경우).
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_windows": ["pred:7"],
        "window_objects": [{"id": "pred:7"}],
    }
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={"window_demolition_boundary": "EXTERIOR"},
    )
    assert res["ok"] is True
    assert res["result"]["verdict"] == "DENY"


async def test_evaluate_rules_uses_analysis_fingerprint(monkeypatch) -> None:
    # #analysis-input-fingerprint: 분석 시작 지문(run_context)이 현재 세션 입력과 다르면
    # (분석 도중 도면 교체) verdict 를 영속하지 않는다.
    from tests._main_flow_db_fake import install_main_flow_fake

    fake = install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    session_id = session["id"]
    a1 = await main_flow.create_floorplan_asset(
        session_id=session_id,
        owner_user_id=owner,
        payload={
            "bucket": "session-floorplans",
            "object_key": f"{owner}/{session_id}/a1.png",
            "content_type": "image/png",
            "byte_size": 10,
        },
    )
    ctx = domain.RunContext()
    ctx.analysis_inputs = (a1["id"], None)  # 분석은 a1 기준으로 시작됨
    # 분석 도중 a2 로 교체.
    await main_flow.create_floorplan_asset(
        session_id=session_id,
        owner_user_id=owner,
        payload={
            "bucket": "session-floorplans",
            "object_key": f"{owner}/{session_id}/a2.png",
            "content_type": "image/png",
            "byte_size": 10,
        },
    )
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={"wall_type": "NON_LOAD_BEARING"},
        run_context=ctx,
    )
    assert not res["ok"] and "result" not in res
    # 그러나 입력이 분석 시작 지문과 달라져 stale 판정은 영속되지 않는다.
    assert fake.sessions[session_id]["rule_eval_result"] is None


async def test_agent_selection_alone_is_not_a_report(monkeypatch) -> None:
    # 선택 기록만 있고 현재 도면·주소·대장·답이 없으면 결과를 만들지 않는다.
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_walls": ["pred:1"],
        "wall_objects": [{"id": "pred:1", "wall_type": "LOAD_BEARING"}],
    }
    ctx = domain.RunContext()  # analysis_inputs 미설정(None)
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={"floor_count": 5},
        run_context=ctx,
    )
    assert res["ok"] is False and res["error_code"] == "REVIEW_INCOMPLETE"
    assert fake.sessions[session_id]["rule_eval_result"] is None


async def test_evaluate_rules_agent_cross_turn_no_analysis_skips_persist(
    monkeypatch,
) -> None:
    # 분석과 선택이 모두 없으면 모델이 준 판단값만으로 판정을 반환하지 않는다.
    session_id, fake = await _session_for_rules(monkeypatch)
    ctx = domain.RunContext()
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={"wall_type": "NON_LOAD_BEARING", "balcony_attached": False},
        run_context=ctx,
    )
    assert res["ok"] is False and "result" not in res
    assert fake.sessions[session_id]["rule_eval_result"] is None  # 영속 안 됨


async def test_legacy_stale_selection_cannot_advance_or_persist_verdict(
    monkeypatch,
) -> None:
    # 구 web 번들은 409 SELECTION_STALE 를 무시하고 "선택 완료" 채팅을 보낼 수 있다.
    # 서버는 stale 선택을 원자적으로 거절하고, 모델이 이어서 비내력 판정을 주장해도
    # 분석 객체+실제 저장 선택이 없으므로 상태/판정을 전진시키지 않는다.
    session_id, fake = await _session_for_rules(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    fake.sessions[session_id]["status"] = "awaiting_overlay"
    fake.sessions[session_id]["judgment_schema"] = {
        "wall_objects": [{"id": "new:1", "wall_type": "NON_LOAD_BEARING"}]
    }

    with pytest.raises(ZippinException) as exc:
        await main_flow.merge_judgment_schema(
            session_id=session_id,
            owner_user_id=owner,
            owner_is_anonymous=False,
            patch={"selected_walls": ["stale:1"]},
            validate_selection=True,
        )
    assert exc.value.code == "SELECTION_STALE"
    assert "selected_walls" not in fake.sessions[session_id]["judgment_schema"]
    assert fake.sessions[session_id]["status"] == "awaiting_overlay"

    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={
            "wall_type": "NON_LOAD_BEARING",
            "wall_demolition_target": True,
        },
        run_context=domain.RunContext(),
    )
    assert res["ok"] is False and "result" not in res
    assert fake.sessions[session_id]["rule_eval_result"] is None
    assert fake.sessions[session_id]["status"] == "awaiting_overlay"


async def test_merge_judgment_schema_clears_stale_verdict(monkeypatch) -> None:
    # #stale-verdict-on-input-change: selected_walls/wall_objects 가 바뀌면 그 입력으로
    # 계산된 기존 rule_eval_result 를 비운다(옛 판정이 새 맥락에서 rule-backed 로 보이지 않게).
    from tests._main_flow_db_fake import install_main_flow_fake

    fake = install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    sid = session["id"]
    fake.sessions[sid]["rule_eval_result"] = {"verdict": "ALLOW"}
    fake.sessions[sid]["rule_evaluated_at"] = "2026-06-26T00:00:00Z"

    await main_flow.merge_judgment_schema(
        session_id=sid,
        owner_user_id=owner,
        owner_is_anonymous=False,
        patch={"selected_walls": ["pred:2"]},
    )
    assert fake.sessions[sid]["rule_eval_result"] is None
    assert fake.sessions[sid]["rule_evaluated_at"] is None


async def test_merge_judgment_schema_keeps_verdict_for_non_input_patch(
    monkeypatch,
) -> None:
    # vlm_supplement 등 '입력'이 아닌 키만 바뀌면 verdict 를 유지한다.
    from tests._main_flow_db_fake import install_main_flow_fake

    fake = install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    sid = session["id"]
    fake.sessions[sid]["rule_eval_result"] = {"verdict": "ALLOW"}

    await main_flow.merge_judgment_schema(
        session_id=sid,
        owner_user_id=owner,
        owner_is_anonymous=False,
        patch={"vlm_supplement": {"notes": []}},
    )
    assert fake.sessions[sid]["rule_eval_result"] == {"verdict": "ALLOW"}


async def test_emit_ui_component_accumulates_across_calls(monkeypatch) -> None:
    # #multi-emit: 한 턴에 여러 번 호출하면 메모리·내구 버퍼 모두에 누적.
    from tests._main_flow_db_fake import install_main_flow_fake

    fake = install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    run = await main_flow.create_agent_run(
        session_id=session["id"], owner_user_id=owner, model="openai:gpt-5.4-mini"
    )
    ctx = domain.RunContext()
    await domain.emit_ui_component_impl(
        run_context=ctx, run_id=run["id"], components=[{"kind": "result"}]
    )
    await domain.emit_ui_component_impl(
        run_context=ctx,
        run_id=run["id"],
        components=[{"kind": "cta"}],
        judgment_snapshot={"v": 1},
    )
    ui, snapshot = ctx.drain_ui()
    assert [c["kind"] for c in ui] == ["result", "cta"]
    assert snapshot == {"v": 1}
    # 내구 버퍼에도 동일하게 누적되어 resume 에서 살아남는다.
    assert [c["kind"] for c in fake.agent_runs[run["id"]]["pending_ui"]] == [
        "result",
        "cta",
    ]
    assert fake.agent_runs[run["id"]]["pending_judgment_snapshot"] == {"v": 1}


async def _session_run_ctx(monkeypatch):
    from tests._main_flow_db_fake import install_main_flow_fake

    fake = install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    run = await main_flow.create_agent_run(
        session_id=session["id"], owner_user_id=owner, model="openai:gpt-5.4-mini"
    )
    return session["id"], run["id"], fake, domain.RunContext()


async def test_judgment_summary_uses_rule_verdict_when_present(monkeypatch) -> None:
    # 룰엔진 판정이 영속돼 있으면 그 verdict 가 카드 decision 의 정본(LLM 인자 무시).
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    fake.sessions[session_id]["rule_eval_result"] = {"verdict": "DENY"}
    await domain.emit_judgment_summary_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        decision="conditional",  # LLM 이 conditional 이라 우겨도
        title="t",
        summary="s",
    )
    ui, _snap = ctx.drain_ui()
    props = ui[0]["elements"]["j"]["props"]
    assert props["decision"] == "not_possible"  # DENY → not_possible 로 교정
    assert props["rule_backed"] is True


async def test_judgment_summary_rejects_llm_only_without_rule(monkeypatch) -> None:
    session_id, run_id, _fake, ctx = await _session_run_ctx(monkeypatch)
    result = await domain.emit_judgment_summary_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        decision="conditional",
        title="t",
        summary="s",
    )
    ui, _snap = ctx.drain_ui()
    assert not ui and result["error_code"] == "REPORT_NOT_READY"


async def test_handoff_emits_consultation_card(monkeypatch) -> None:
    # HOLD_OR_HANDOFF → 상담 인입 카드 자동 방출(reason 머리말 + 확정 주소 prefill).
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    fake.session_addresses[uuid.uuid4()] = {
        "id": uuid.uuid4(),
        "session_id": session_id,
        "road_address": "서울특별시 강남구 테헤란로 1",
    }
    res = await domain.set_completion_decision_impl(
        session_id=session_id,
        completion_decision="HOLD_OR_HANDOFF",
        reason="자동으로 확인이 어려워 전문가가 봐 드릴게요.",
        run_context=ctx,
        run_id=run_id,
    )
    assert res["ok"] is True
    assert res["handoff_emitted"] is True
    ui, _snap = ctx.drain_ui()
    props = ui[0]["elements"]["ch"]["props"]
    assert ui[0]["elements"]["ch"]["type"] == "ConsultationHandoff"
    assert props["reason"] == "자동으로 확인이 어려워 전문가가 봐 드릴게요."
    assert props["prefill_address"] == "서울특별시 강남구 테헤란로 1"
    assert props["from_session"] == str(session_id)


async def test_same_turn_handoff_shows_one_form(monkeypatch) -> None:
    session_id, run_id, _, ctx = await _session_run_ctx(monkeypatch)
    for repeat in (False, True):
        outcome = await domain.set_completion_decision_impl(
            session_id=session_id,
            completion_decision="HOLD_OR_HANDOFF",
            run_context=ctx,
            run_id=run_id,
        )
        assert outcome.get("duplicate", False) is repeat
        assert outcome["handoff_emitted"]
    assert len(ctx.drain_ui()[0]) == 1


async def test_handoff_prefill_falls_back_to_apartment(monkeypatch) -> None:
    # 도로명/지번이 없고 아파트명+동+호만 있는 세션도 prefill_address 가 채워져야 한다
    # (상담 리드 주소 공란 방지, 0019).
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    fake.session_addresses[session_id] = {
        "id": uuid.uuid4(),
        "session_id": session_id,
        "road_address": None,
        "jibun_address": None,
        "apartment_name": "장미마을",
        "building_dong": "802동",
        "unit_ho": "1406호",
    }
    res = await domain.set_completion_decision_impl(
        session_id=session_id,
        completion_decision="HOLD_OR_HANDOFF",
        run_context=ctx,
        run_id=run_id,
    )
    assert res["handoff_emitted"] is True
    ui, _snap = ctx.drain_ui()
    props = ui[0]["elements"]["ch"]["props"]
    assert props["prefill_address"] == "장미마을 802동 1406호"


async def test_non_handoff_decision_emits_no_card(monkeypatch) -> None:
    # ASK_MORE 등 일반 결정은 카드를 방출하지 않는다(상담 인입은 handoff 전용).
    session_id, run_id, _fake, ctx = await _session_run_ctx(monkeypatch)
    res = await domain.set_completion_decision_impl(
        session_id=session_id,
        completion_decision="ASK_MORE",
        run_context=ctx,
        run_id=run_id,
    )
    assert res["ok"] is True
    assert res.get("handoff_emitted") is False
    ui, _snap = ctx.drain_ui()
    assert ui == []


async def test_emit_floorplan_request_stamps_prior_asset(monkeypatch) -> None:
    # #floorplan-request-prior-asset: 카드엔 발행 시점의 선택 asset 이 스탬프된다 —
    # 도면 없으면 None, 재요청이면 그 시점 asset id. 프론트는 이 값으로 "이 카드 이후
    # 새 asset 이 붙었는가"를 판정해 재업로드 카드가 즉시 '첨부 완료'로 잠기지 않는다.
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]

    await domain.emit_floorplan_request_impl(
        run_context=ctx, run_id=run_id, session_id=session_id, reason="첫 요청"
    )
    asset = await main_flow.create_floorplan_asset(
        session_id=session_id,
        owner_user_id=owner,
        payload={
            "bucket": "session-floorplans",
            "object_key": f"{owner}/{session_id}/a1.png",
            "content_type": "image/png",
            "byte_size": 10,
        },
    )
    await domain.emit_floorplan_request_impl(
        run_context=ctx, run_id=run_id, session_id=session_id, reason="재요청"
    )

    ui, _snap = ctx.drain_ui()
    first, second = (spec["elements"]["fp"]["props"] for spec in ui)
    assert first["prior_asset_id"] is None
    assert second["prior_asset_id"] == str(asset["id"])
    assert second["reason"] == "재요청"


async def test_emit_floorplan_request_prefers_analysis_fingerprint(
    monkeypatch,
) -> None:
    # 방출 직전 다른 탭이 도면을 교체해도, 카드는 **이 턴 분석이 실제로 본 asset**
    # (재요청의 원인)을 prior 로 가리킨다 — 살아 있는 현재값을 스탬프하면 방금 올라온
    # 새 도면(B)에 대해 열린 폼이 떠 B 가 분석 없이 또 교체될 수 있다.
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]

    async def attach(name: str):
        return await main_flow.create_floorplan_asset(
            session_id=session_id,
            owner_user_id=owner,
            payload={
                "bucket": "session-floorplans",
                "object_key": f"{owner}/{session_id}/{name}",
                "content_type": "image/png",
                "byte_size": 10,
            },
        )

    a1 = await attach("a1.png")
    ctx.analysis_inputs = (a1["id"], None)  # 이 턴 분석이 본 asset = a1.
    await attach("b.png")  # 방출 직전 교체.

    await domain.emit_floorplan_request_impl(
        run_context=ctx, run_id=run_id, session_id=session_id, reason="재요청"
    )
    ui, _snap = ctx.drain_ui()
    assert ui[0]["elements"]["fp"]["props"]["prior_asset_id"] == str(a1["id"])


async def test_judgment_summary_stamps_source_asset(monkeypatch) -> None:
    # #judgment-asset-stamp: 결과 카드에 유래 도면 asset 을 실어, 교체 뒤 프론트가
    # '이전 도면 기준 결과'로 표시하고 상담 CTA 를 막을 수 있게 한다.
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    asset = await main_flow.create_floorplan_asset(
        session_id=session_id,
        owner_user_id=owner,
        payload={
            "bucket": "session-floorplans",
            "object_key": f"{owner}/{session_id}/a.png",
            "content_type": "image/png",
            "byte_size": 10,
        },
    )
    fake.sessions[session_id]["rule_eval_result"] = {"verdict": "WARN"}
    res = await domain.emit_judgment_summary_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        decision="conditional",
        title="검토 결과",
        summary="요약",
    )
    assert res["ok"] is True
    ui, _snap = ctx.drain_ui()
    assert ui[0]["elements"]["j"]["props"]["asset_id"] == str(asset["id"])


async def test_emit_floorplan_request_survives_stamp_failure(monkeypatch) -> None:
    # 스탬프 조회 실패는 카드 방출을 막지 않는다 — prior_asset_id 없이(구 카드와 같은
    # 보수적 동작) 방출된다.
    session_id, run_id, _fake, ctx = await _session_run_ctx(monkeypatch)

    async def boom(_sid):
        raise RuntimeError("db down")

    monkeypatch.setattr(main_flow, "get_session_inputs", boom)
    res = await domain.emit_floorplan_request_impl(
        run_context=ctx, run_id=run_id, session_id=session_id, reason="요청"
    )
    assert res["ok"] is True
    ui, _snap = ctx.drain_ui()
    assert "prior_asset_id" not in ui[0]["elements"]["fp"]["props"]


# --- VLM 창호 경계 자동 반영 + 오버레이 재제공 (#region-assessments, #overlay-reshow) ----


def _assessment(rid: str, assessment: str, kind: str = "window") -> dict[str, Any]:
    return {
        "region_id": rid,
        "kind": kind,
        "location": f"{rid} 위치",
        "assessment": assessment,
        "reason": "",
    }


def test_vlm_window_boundary_derivation() -> None:
    def js(sel: list[str], items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "selected_windows": sel,
            "vlm_supplement": {"confidence": 0.9, "region_assessments": items},
        }

    assert domain._vlm_window_boundary({}) is None
    assert (
        domain._vlm_window_boundary(
            js(["w1", "w2"], [_assessment("w1", "BALCONY_BOUNDARY")])
        )
        is None
    )  # 하나라도 평가 없음 → 미확인
    assert (
        domain._vlm_window_boundary(
            js(
                ["w1", "w2"],
                [
                    _assessment("w1", "BALCONY_BOUNDARY"),
                    _assessment("w2", "BALCONY_BOUNDARY"),
                ],
            )
        )
        == "BALCONY_BOUNDARY"
    )
    assert (
        domain._vlm_window_boundary(
            js(
                ["w1", "w2"],
                [_assessment("w1", "BALCONY_BOUNDARY"), _assessment("w2", "EXTERIOR")],
            )
        )
        == "EXTERIOR"
    )  # 외기 창 포함 → 보수적으로 EXTERIOR
    assert (
        domain._vlm_window_boundary(js(["w1"], [_assessment("w1", "UNCERTAIN")]))
        is None
    )


async def test_evaluate_rules_autofills_window_boundary_from_vlm(monkeypatch) -> None:
    # LLM 이 경계를 안 넘겨도 VLM 판정이 전부 경계 창이면 서버가 BALCONY_BOUNDARY 로 채워
    # HOLD(재확인) 대신 발코니 확장 경로로 평가한다 — 사용자 재질문 없이 결론.
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_windows": ["pred:7", "pred:8"],
        "window_objects": [{"id": "pred:7"}, {"id": "pred:8"}],
        "vlm_supplement": {
            "confidence": 0.9,
            "region_assessments": [
                _assessment("pred:7", "BALCONY_BOUNDARY"),
                _assessment("pred:8", "BALCONY_BOUNDARY"),
            ],
        },
    }
    res = await domain.evaluate_rules_impl(
        session_id=session_id, judgment_values={"floor_count": 16}
    )
    assert res["ok"] is True
    assert res["result"]["verdict"] != "HOLD"
    assert not any("창호가 바깥 공기" in r for r in res["result"].get("reasons", []))


async def test_evaluate_rules_llm_boundary_overrides_vlm(monkeypatch) -> None:
    # 사용자가 "둘 다 내부 분합창"이라 정정해 LLM 이 BALCONY_BOUNDARY 를 넘기면 VLM 의
    # EXTERIOR 판정보다 우선한다(LLM 전달값 > VLM).
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_windows": ["pred:7"],
        "window_objects": [{"id": "pred:7"}],
        "vlm_supplement": {
            "confidence": 0.9,
            "region_assessments": [_assessment("pred:7", "EXTERIOR")],
        },
    }
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={
            "window_demolition_boundary": "BALCONY_BOUNDARY",
            "floor_count": 16,
        },
    )
    assert res["ok"] is True
    assert res["result"]["verdict"] != "DENY"

    res2 = await domain.evaluate_rules_impl(
        session_id=session_id, judgment_values={"floor_count": 16}
    )
    assert res2["result"]["verdict"] == "DENY"  # LLM 값 없으면 VLM EXTERIOR 반영


def _overlay_spec(asset_id: str, region_id: str = "pred:1") -> dict[str, Any]:
    return {
        "root": "ov",
        "elements": {
            "ov": {
                "type": "FloorplanOverlay",
                "props": {
                    "asset_id": asset_id,
                    "image": {"width": 100, "height": 100},
                    "regions": [
                        {
                            "region_id": region_id,
                            "class_name": "wall_nonbearing",
                            "polygon": [10, 10, 20, 10, 20, 20],
                        }
                    ],
                    "vocab_version": 4,
                },
            }
        },
    }


async def _attach_asset(session_id, owner, name: str = "a1.png"):
    return await main_flow.create_floorplan_asset(
        session_id=session_id,
        owner_user_id=owner,
        payload={
            "bucket": "session-floorplans",
            "object_key": f"{owner}/{session_id}/{name}",
            "content_type": "image/png",
            "byte_size": 10,
        },
    )


async def test_show_overlay_requires_floorplan_and_analysis(monkeypatch) -> None:
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    res = await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
    )
    assert res["ok"] is False and res["error_code"] == "OVERLAY_NO_FLOORPLAN"

    await _attach_asset(session_id, owner)
    res = await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
    )
    assert res["ok"] is False and res["error_code"] == "OVERLAY_NO_ANALYSIS"
    assert ctx.pending_ui_components == []


async def test_show_overlay_reemits_latest_card_for_current_asset(monkeypatch) -> None:
    # 분석 시점에 방출된 카드(chat_messages.ui_components)를 **현재 asset 기준**으로 찾아
    # reason 만 얹어 재방출한다 — 옛 도면의 카드는 건너뛰고, 재분석은 하지 않는다.
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    old = await _attach_asset(session_id, owner, "old.png")
    await main_flow.append_internal_chat_message(
        session_id=session_id,
        role="assistant",
        content="옛 카드",
        ui_components=[_overlay_spec(str(old["id"]), "pred:9")],
    )
    new = await _attach_asset(session_id, owner, "new.png")
    await main_flow.append_internal_chat_message(
        session_id=session_id,
        role="assistant",
        content="새 카드",
        ui_components=[_overlay_spec(str(new["id"]), "pred:1")],
    )
    await main_flow.append_internal_chat_message(
        session_id=session_id, role="assistant", content="결과 안내", ui_components=[]
    )
    fake.sessions[session_id]["judgment_schema"] = {
        # 카드(pred:1, 폴리곤 10,10…)와 기하·분류가 같은 현재 판단객체 → 카드 재사용.
        "wall_objects": [
            {
                "id": "pred:1",
                "wall_type": "NON_LOAD_BEARING",
                "coords": [{"x": 10, "y": 10}, {"x": 20, "y": 10}, {"x": 20, "y": 20}],
            }
        ],
        "selected_walls": ["pred:1"],
    }

    res = await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
        reason="거실 날개벽을 골라 주세요",
    )
    assert res["ok"] is True and res["overlay_emitted"] is True
    ui, _snap = ctx.drain_ui()
    props = ui[0]["elements"]["ov"]["props"]
    assert props["asset_id"] == str(new["id"])
    assert props["regions"][0]["region_id"] == "pred:1"
    assert props["reason"] == "거실 날개벽을 골라 주세요"
    assert props["vocab_version"] == 4


async def test_show_overlay_rebuilds_from_judgment_objects_when_no_card(
    monkeypatch,
) -> None:
    # 카드 이력이 없으면(영속 실패·정리 등) 판단객체 coords 로 재구성해 띄운다 — 기본
    # reason 이 붙고 wall_type 은 오버레이 어휘로 역매핑된다.
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    await _attach_asset(session_id, owner)
    fake.sessions[session_id]["judgment_schema"] = {
        "wall_objects": [
            {
                "id": "pred:1",
                "wall_type": "NON_LOAD_BEARING",
                "coords": [{"x": 10, "y": 10}, {"x": 20, "y": 10}, {"x": 20, "y": 20}],
            },
            {
                "id": "pred:2",
                "wall_type": "LOAD_BEARING",
                "coords": [{"x": 30, "y": 30}, {"x": 40, "y": 30}, {"x": 40, "y": 40}],
            },
            {"id": "pred:3", "wall_type": "UNKNOWN", "coords": [{"x": 1, "y": 1}]},
        ],
        "window_objects": [
            {
                "id": "pred:7",
                "coords": [{"x": 50, "y": 50}, {"x": 60, "y": 50}, {"x": 60, "y": 60}],
            }
        ],
    }
    res = await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
    )
    assert res["ok"] is True
    ui, _snap = ctx.drain_ui()
    props = ui[0]["elements"]["ov"]["props"]
    by_id = {r["region_id"]: r["class_name"] for r in props["regions"]}
    assert by_id == {
        "pred:1": "wall_nonbearing",
        "pred:2": "wall_reinforced_concrete",
        "pred:7": "window",
    }  # pred:3 은 좌표 부족으로 드롭
    assert props["reason"]


# --- Codex round-1 회귀 (#region-assessments 충돌·저신뢰 게이트·카드 검증·선택 지문) ----


def test_derive_wall_type_holds_on_vlm_conflict() -> None:
    # 세그멘테이션은 비내력 후보인데 VLM 이 내력 추정/판단 어려움이면 None(→HOLD) —
    # 두 근거가 갈린 벽을 비내력으로 확정해 ALLOW/WARN 을 영속하지 않는다.
    base = {
        "wall_objects": [
            {"id": "w1", "wall_type": "NON_LOAD_BEARING"},
            {"id": "w2", "wall_type": "NON_LOAD_BEARING"},
        ],
        "selected_walls": ["w1", "w2"],
    }
    assert domain._derive_wall_type(base) == "NON_LOAD_BEARING"
    for opinion in ("LOAD_BEARING", "UNCERTAIN"):
        js = {
            **base,
            "vlm_supplement": {
                "confidence": 0.9,
                "region_assessments": [_assessment("w2", opinion, kind="wall")],
            },
        }
        assert domain._derive_wall_type(js) is None
    agree = {
        **base,
        "vlm_supplement": {
            "confidence": 0.9,
            "region_assessments": [
                _assessment("w1", "NON_LOAD_BEARING", kind="wall"),
                _assessment("w2", "NON_LOAD_BEARING", kind="wall"),
            ],
        },
    }
    assert domain._derive_wall_type(agree) == "NON_LOAD_BEARING"


async def test_evaluate_rules_holds_when_vlm_disputes_nonbearing(monkeypatch) -> None:
    session_id, fake = await _session_for_rules(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "wall_objects": [{"id": "w1", "wall_type": "NON_LOAD_BEARING"}],
        "selected_walls": ["w1"],
        "vlm_supplement": {
            "confidence": 0.9,
            "region_assessments": [_assessment("w1", "LOAD_BEARING", kind="wall")],
        },
    }
    res = await domain.evaluate_rules_impl(
        session_id=session_id,
        judgment_values={"wall_type": "NON_LOAD_BEARING", "balcony_attached": False},
    )
    assert res["ok"] is True
    assert res["result"]["verdict"] == "HOLD"


def test_vlm_window_boundary_ignored_when_low_confidence() -> None:
    js = {
        "selected_windows": ["w1"],
        "vlm_supplement": {
            "confidence": 0.4,
            "region_assessments": [_assessment("w1", "BALCONY_BOUNDARY")],
        },
    }
    assert domain._vlm_window_boundary(js) is None
    js["vlm_supplement"]["confidence"] = 0.6
    assert domain._vlm_window_boundary(js) == "BALCONY_BOUNDARY"
    js["vlm_supplement"]["confidence"] = None  # 미측정 → 승격 금지(Codex P1)
    assert domain._vlm_window_boundary(js) is None


def test_selection_key_sorted_and_stable() -> None:
    assert domain.selection_key({}) == "|#"
    assert (
        domain.selection_key(
            {"selected_walls": ["b", "a", 3], "selected_windows": ["w"]}
        )
        == "a,b|w#"
    )


async def test_judgment_summary_stamps_selection_key(monkeypatch) -> None:
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    fake.sessions[session_id]["judgment_schema"] = {
        "selected_walls": ["pred:2", "pred:1"],
        "selected_windows": [],
    }
    fake.sessions[session_id]["rule_eval_result"] = {"verdict": "WARN"}
    await domain.emit_judgment_summary_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        decision="conditional",
        title="t",
        summary="s",
    )
    ui, _snap = ctx.drain_ui()
    assert ui[0]["elements"]["j"]["props"]["selection_key"] == "pred:1,pred:2|#"


async def test_show_overlay_rebuilds_when_card_regions_mismatch(monkeypatch) -> None:
    # 같은 asset 의 재분석 결과가 카드로 투영되지 못한 경우 — 옛 카드의 선택 가능 id 가
    # 현재 판단객체와 다르면 재사용하지 않고 판단객체로 재구성한다(Codex P2).
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    asset = await _attach_asset(session_id, owner)
    await main_flow.append_internal_chat_message(
        session_id=session_id,
        role="assistant",
        content="옛 분석 카드",
        ui_components=[_overlay_spec(str(asset["id"]), "pred:9")],
    )
    fake.sessions[session_id]["judgment_schema"] = {
        "wall_objects": [
            {
                "id": "merged:1",
                "wall_type": "NON_LOAD_BEARING",
                "coords": [{"x": 10, "y": 10}, {"x": 20, "y": 10}, {"x": 20, "y": 20}],
            }
        ],
    }
    res = await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
    )
    assert res["ok"] is True
    ui, _snap = ctx.drain_ui()
    ids = [r["region_id"] for r in ui[0]["elements"]["ov"]["props"]["regions"]]
    assert ids == ["merged:1"]


# --- Codex round-2 회귀 (카드 기하 검증 · 자산 치수 복구) ---------------------------


async def test_show_overlay_rebuilds_when_card_geometry_or_class_differs(
    monkeypatch,
) -> None:
    # 같은 id 라도 폴리곤이나 분류(wall_other↔wall_nonbearing)가 현재 판단객체와 다르면
    # 옛 카드를 재사용하지 않는다(Codex P2 — id 집합만 비교하던 구멍).
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    asset = await _attach_asset(session_id, owner)
    await main_flow.append_internal_chat_message(
        session_id=session_id,
        role="assistant",
        content="옛 분석 카드",
        ui_components=[_overlay_spec(str(asset["id"]), "pred:1")],  # 폴리곤 10,10…
    )
    fake.sessions[session_id]["judgment_schema"] = {
        "wall_objects": [
            {
                "id": "pred:1",
                "wall_type": "NON_LOAD_BEARING",
                "coords": [{"x": 10, "y": 10}, {"x": 25, "y": 10}, {"x": 25, "y": 20}],
            }
        ],
    }
    res = await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
    )
    assert res["ok"] is True
    ui, _snap = ctx.drain_ui()
    region = ui[0]["elements"]["ov"]["props"]["regions"][0]
    assert region["polygon"] == [10.0, 10.0, 25.0, 10.0, 25.0, 20.0]  # 재구성본

    # 분류만 다른 경우(카드는 비내력, 판단객체는 미확정)도 재구성한다.
    fake.sessions[session_id]["judgment_schema"]["wall_objects"][0].update(
        {
            "wall_type": "UNKNOWN",
            "coords": [{"x": 10, "y": 10}, {"x": 20, "y": 10}, {"x": 20, "y": 20}],
        }
    )
    await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
    )
    ui, _snap = ctx.drain_ui()
    assert (
        ui[0]["elements"]["ov"]["props"]["regions"][0]["class_name"] == "wall_unknown"
    )


async def test_show_overlay_reuses_card_when_identical(monkeypatch) -> None:
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    asset = await _attach_asset(session_id, owner)
    spec = _overlay_spec(str(asset["id"]), "pred:1")
    spec["elements"]["ov"]["props"]["regions"][0]["score"] = 0.9
    await main_flow.append_internal_chat_message(
        session_id=session_id, role="assistant", content="카드", ui_components=[spec]
    )
    fake.sessions[session_id]["judgment_schema"] = {
        "wall_objects": [
            {
                "id": "pred:1",
                "wall_type": "NON_LOAD_BEARING",
                "coords": [{"x": 10, "y": 10}, {"x": 20, "y": 10}, {"x": 20, "y": 20}],
            }
        ],
    }
    await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
    )
    ui, _snap = ctx.drain_ui()
    assert ui[0]["elements"]["ov"]["props"]["regions"][0]["score"] == 0.9  # 원본 카드


async def test_show_overlay_rebuild_uses_persisted_asset_dimensions(
    monkeypatch,
) -> None:
    # 카드 이력이 없을 때 재구성은 asset 에 영속된 원본 이미지 크기를 좌표계로 쓴다
    # (#asset-dimensions) — 폴리곤 bbox 추정으로 이미지와 어긋나지 않게.
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    asset = await _attach_asset(session_id, owner)
    await main_flow.set_floorplan_asset_dimensions(
        asset_id=asset["id"], width_px=1200, height_px=900
    )
    fake.sessions[session_id]["judgment_schema"] = {
        "wall_objects": [
            {
                "id": "pred:1",
                "wall_type": "NON_LOAD_BEARING",
                "coords": [{"x": 10, "y": 10}, {"x": 20, "y": 10}, {"x": 20, "y": 20}],
            }
        ],
    }
    await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
    )
    ui, _snap = ctx.drain_ui()
    assert ui[0]["elements"]["ov"]["props"]["image"] == {"width": 1200, "height": 900}


# --- Codex round-3 회귀 (verdict 리비전 스탬프 · 신뢰도 미측정 · 내력벽-only 카드) ---------


def test_selection_key_includes_verdict_revision() -> None:
    from datetime import UTC, datetime

    ts = datetime(2026, 9, 3, 2, 0, 0, tzinfo=UTC)
    key = main_flow.judgment_selection_key({"selected_walls": ["w1"]}, ts)
    assert key == f"w1|#{int(ts.timestamp() * 1000)}"
    assert main_flow.judgment_selection_key({"selected_walls": ["w1"]}, None) == "w1|#"
    assert main_flow.verdict_revision("2026-09-03") is None  # 문자열은 리비전 아님


async def test_judgment_summary_key_changes_when_verdict_cleared(monkeypatch) -> None:
    # 같은 선택 id 로 재분석돼 verdict 가 지워지면(merge 가 rule_evaluated_at 을 비움)
    # 지문이 달라져 옛 결과 카드가 통과하지 않는다(Codex P1).
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    await _attach_asset(session_id, owner)
    fake.sessions[session_id]["judgment_schema"] = {
        "wall_objects": [{"id": "w1", "wall_type": "NON_LOAD_BEARING"}],
        "selected_walls": ["w1"],
    }
    await main_flow.set_session_verdict(
        session_id=session_id,
        rule_eval_result={"verdict": "WARN"},
        expected_asset_id=fake.sessions[session_id]["selected_floorplan_asset_id"],
        expected_address_id=None,
        expected_selected_walls=["w1"],
        expected_selected_windows=[],
    )
    stamped = await main_flow.get_session_selection_key(session_id)
    assert stamped is not None and not stamped.endswith("#")
    await domain.emit_judgment_summary_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        decision="conditional",
        title="t",
        summary="s",
    )
    ui, _snap = ctx.drain_ui()
    assert ui[0]["elements"]["j"]["props"]["selection_key"] == stamped

    # 같은 선택 id 로 재분석 → verdict 소거 → 라이브 지문이 달라진다.
    await main_flow.merge_judgment_schema(
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
        patch={"wall_objects": [{"id": "w1", "wall_type": "UNKNOWN"}]},
    )
    live = await main_flow.get_session_selection_key(session_id)
    assert live != stamped and live is not None and live.endswith("#")


async def test_show_overlay_rejects_load_bearing_only_analysis(monkeypatch) -> None:
    # 내력벽만 잡힌 분석은 카드에 고를 수 있는 영역·제출 버튼이 없다 — 성공으로 돌리면
    # 에이전트가 '골라 달라'고 하는데 사용자는 이어갈 수 없다(Codex P2).
    session_id, run_id, fake, ctx = await _session_run_ctx(monkeypatch)
    owner = fake.sessions[session_id]["user_id"]
    await _attach_asset(session_id, owner)
    fake.sessions[session_id]["judgment_schema"] = {
        "wall_objects": [
            {
                "id": "w1",
                "wall_type": "LOAD_BEARING",
                "coords": [{"x": 10, "y": 10}, {"x": 20, "y": 10}, {"x": 20, "y": 20}],
            }
        ],
        "window_objects": [],
    }
    res = await domain.show_floorplan_overlay_impl(
        run_context=ctx,
        run_id=run_id,
        session_id=session_id,
        owner_user_id=owner,
        owner_is_anonymous=False,
    )
    assert res["ok"] is False and res["error_code"] == "OVERLAY_NO_ANALYSIS"
    assert ctx.pending_ui_components == []
