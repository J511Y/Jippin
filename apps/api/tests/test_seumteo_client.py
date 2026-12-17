"""SeumteoBuildingRegisterClient — 워커 응답 매핑 + 오류 승격 (ADR-0009).

워커 HTTP 는 fake 로 주입한다(외부 호출 없음). 결과 dataclass·예외가 CODEF 와 동형인지
확인해 home_check 무변경 계약을 지킨다.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.services import home_check
from src.services.codef.types import (
    CodefAuthError,
    CodefInvalidInput,
    CodefNeedsUserInput,
    CodefNotFound,
    CodefUpstreamError,
)
from src.services.seumteo import (
    BuildingRegisterQuery,
    ExclusivePartResult,
    SeumteoBuildingRegisterClient,
)


class _Settings:
    seumteo_worker_url = "http://worker.flycast"
    seumteo_worker_job_url = "http://worker.internal:8080"
    seumteo_worker_token = "t0ken"
    seumteo_worker_timeout_seconds = 30
    seumteo_worker_warmup_timeout_seconds = 2
    seumteo_worker_warmup_poll_seconds = 0.01
    codef_breaker_error_threshold = 5
    codef_breaker_window_seconds = 300
    codef_breaker_open_seconds = 600


class _FakeResponse:
    def __init__(self, status_code: int, body: dict) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body

    @property
    def is_success(self) -> bool:
        return 200 <= self.status_code < 300


class _FakeHttp:
    """httpx.AsyncClient 대역 — post 호출을 기록하고 큐에서 응답을 돌려준다."""

    def __init__(
        self,
        responses: list[_FakeResponse],
        health_responses: list[_FakeResponse] | None = None,
        ready_responses: list[_FakeResponse] | None = None,
    ) -> None:
        self._responses = list(responses)
        self._health_responses = list(health_responses or [])
        self._ready_responses = list(ready_responses or [])
        self.calls: list[dict] = []
        self.health_calls: list[dict] = []
        self.ready_calls: list[dict] = []

    async def get(self, url, *, headers=None, timeout=None):
        self.health_calls.append({"url": url, "headers": headers, "timeout": timeout})
        if self._health_responses:
            return self._health_responses.pop(0)
        return _FakeResponse(200, {"ok": True, "browser": True})

    async def post(self, url, *, json=None, headers=None, timeout=None):  # noqa: A002
        if url.endswith("/readyz"):
            self.ready_calls.append(
                {"url": url, "json": json, "headers": headers, "timeout": timeout}
            )
            if self._ready_responses:
                return self._ready_responses.pop(0)
            return _FakeResponse(
                200, {"ok": True, "browser": True, "authenticated": True}
            )
        self.calls.append({"url": url, "json": json, "headers": headers})
        return self._responses.pop(0)


def _client(responses, *, health_responses=None, ready_responses=None):
    http = _FakeHttp(responses, health_responses, ready_responses)
    client = SeumteoBuildingRegisterClient(
        _Settings(), redis_client=None, http_client=http
    )
    return client, http


_EXCLUSIVE_OK = {
    "ok": True,
    "register_kind": "exclusive",
    "comm_unique_no": "102011442",
    "road_addr": "서울특별시 영등포구 여의대방로43나길 25",
    "jibun_addr": "서울특별시 영등포구 신길동 897-1 삼환아파트",
    "addr_dong": "104동",
    "addr_ho": "504호",
    "violation_status": "위반건축물",
    "owned": [{"resType": "0", "resArea": "84.84", "resUseType": "공동주택"}],
    "change_list": [{"resChangeDate": "2020.01.01", "resChangeReason": "표시변경"}],
    "price_list": [],
    "original_pdf_base64": "JVBERi0xLjQK",
    "extraction": {"violation_source": "report_text", "report_text_len": 1234},
}

_HEADING_OK = {
    "ok": True,
    "register_kind": "heading",
    "comm_unique_no": "1020129529",
    "violation_status": None,
    "detail_list": [{"resType": "주용도", "resContents": "공동주택(아파트)"}],
    "building_status_list": [],
    "change_list": [],
    "original_pdf_base64": "JVBERi0xLjQK",
}


async def test_fetch_exclusive_maps_result():
    client, http = _client([_FakeResponse(200, _EXCLUSIVE_OK)])
    q = BuildingRegisterQuery(
        road_addr="서울특별시 영등포구 여의대방로43나길 25", dong="104동", ho="504호"
    )
    result = await client.fetch_exclusive_part(q)

    assert isinstance(result, ExclusivePartResult)
    assert result.violation_status == "위반건축물"
    assert result.comm_unique_no == "102011442"
    assert result.owned[0]["resArea"] == "84.84"
    assert result.change_list[0]["resChangeReason"] == "표시변경"
    assert result.original_pdf_base64 == "JVBERi0xLjQK"

    # 요청 payload/헤더 확인
    call = http.calls[0]
    assert call["url"] == "http://worker.internal:8080/jobs/building-register"
    assert call["json"]["register_kind"] == "exclusive"
    assert call["json"]["road_addr"] == "서울특별시 영등포구 여의대방로43나길 25"
    assert call["json"]["dong"] == "104동"
    assert "dong_absent" not in call["json"]
    assert call["json"]["ho"] == "504호"
    assert call["headers"]["Authorization"] == "Bearer t0ken"
    assert len(call["headers"]["X-Jippin-Trace-Id"]) == 16
    assert int(call["headers"]["X-Jippin-Trace-Id"], 16) >= 0
    assert http.health_calls[0]["url"] == "http://worker.flycast/healthz"
    assert http.ready_calls[0]["url"] == "http://worker.flycast/readyz"
    assert http.ready_calls[0]["headers"]["Authorization"] == "Bearer t0ken"


async def test_fetch_heading_maps_result():
    client, _ = _client([_FakeResponse(200, _HEADING_OK)])
    q = BuildingRegisterQuery(
        road_addr="서울특별시 영등포구 여의대방로43나길 25", dong="104동", ho=""
    )
    result = await client.fetch_building_heading(q)

    assert result.violation_status is None
    assert result.detail_list[0]["resContents"] == "공동주택(아파트)"
    assert result.comm_unique_no == "1020129529"


async def test_falls_back_to_worker_url_when_job_url_is_not_configured():
    settings = _Settings()
    settings.seumteo_worker_job_url = None
    http = _FakeHttp([_FakeResponse(200, _EXCLUSIVE_OK)])
    client = SeumteoBuildingRegisterClient(
        settings, redis_client=None, http_client=http
    )
    query = BuildingRegisterQuery(
        road_addr="서울시 어딘가 1", dong="101동", ho="1001호"
    )

    await client.fetch_exclusive_part(query)

    assert http.calls[0]["url"] == "http://worker.flycast/jobs/building-register"


@pytest.mark.parametrize(
    "category,exc",
    [
        ("not_found", CodefNotFound),
        ("auth", CodefAuthError),
        ("invalid", CodefInvalidInput),
        ("upstream", CodefUpstreamError),
    ],
)
async def test_error_category_maps_to_exception(category, exc):
    body = {"ok": False, "category": category, "message": "실패"}
    client, _ = _client([_FakeResponse(200, body)])
    q = BuildingRegisterQuery(road_addr="서울시 어딘가 1", dong="1동", ho="1호")
    with pytest.raises(exc):
        await client.fetch_exclusive_part(q)


async def test_empty_road_addr_is_invalid():
    client, _ = _client([])
    q = BuildingRegisterQuery(road_addr="   ", dong="", ho="")
    with pytest.raises(CodefInvalidInput):
        await client.fetch_exclusive_part(q)


async def test_http_500_is_upstream():
    client, _ = _client([_FakeResponse(500, {})])
    q = BuildingRegisterQuery(road_addr="서울시 어딘가 1", dong="1동", ho="1호")
    with pytest.raises(CodefUpstreamError):
        await client.fetch_exclusive_part(q)


async def test_worker_token_401_is_upstream_not_auth():
    # 워커 토큰 401 = 인프라 오류 → upstream(계정 auth 아님, 서킷 오트립 방지).
    client, _ = _client([_FakeResponse(401, {})])
    q = BuildingRegisterQuery(road_addr="서울시 어딘가 1", dong="1동", ho="1호")
    with pytest.raises(CodefUpstreamError):
        await client.fetch_exclusive_part(q)


async def test_needs_input_normalizes_options():
    # 워커가 여분 키가 섞인 후보를 줘도 계약 shape {value,label,area?} 로 정규화한다.
    body = {
        "ok": False,
        "category": "needs_input",
        "message": "동을 선택해 주세요.",
        "field": "dong",
        "options": [
            {"value": "1020129529", "label": "104동", "area": None, "junk": "x"},
            {"label": "값없음"},  # value 없음 → 버려짐
        ],
    }
    client, _ = _client([_FakeResponse(200, body)])
    q = BuildingRegisterQuery(road_addr="서울시 어딘가 1", dong="104", ho="504호")
    with pytest.raises(CodefNeedsUserInput) as ei:
        await client.fetch_exclusive_part(q)
    exc = ei.value
    assert exc.kind == "dong_ho"
    assert exc.field == "dong"
    assert exc.resume_token  # 토큰 발급됨
    assert exc.options == [{"value": "1020129529", "label": "104동", "area": None}]


async def test_warmup_retries_flycast_until_browser_is_ready():
    client, http = _client(
        [],
        health_responses=[
            _FakeResponse(503, {"ok": False, "browser": False}),
            _FakeResponse(200, {"ok": True, "browser": True}),
        ],
    )

    await client.warmup()

    assert len(http.health_calls) == 2
    assert all(
        call["url"] == "http://worker.flycast/healthz" for call in http.health_calls
    )
    assert len(http.ready_calls) == 1
    assert http.ready_calls[0]["url"] == "http://worker.flycast/readyz"


async def test_warmup_retries_until_login_session_is_ready():
    client, http = _client(
        [],
        ready_responses=[
            _FakeResponse(503, {"ok": False, "browser": True, "authenticated": False}),
            _FakeResponse(200, {"ok": True, "browser": True, "authenticated": True}),
        ],
    )

    await client.warmup()

    assert len(http.health_calls) == 1
    assert len(http.ready_calls) == 2


async def test_warmup_allows_legacy_worker_during_worker_first_rollout():
    client, http = _client([], ready_responses=[_FakeResponse(404, {})])

    await client.warmup()

    assert len(http.ready_calls) == 1


async def test_warmup_worker_token_401_fails_without_retry():
    client, http = _client([], ready_responses=[_FakeResponse(401, {})])

    with pytest.raises(CodefUpstreamError):
        await client.warmup()

    assert len(http.ready_calls) == 1


async def test_warmup_login_failure_stops_to_protect_account():
    client, http = _client(
        [],
        ready_responses=[
            _FakeResponse(
                503,
                {
                    "ok": False,
                    "browser": True,
                    "authenticated": False,
                    "category": "auth",
                },
            )
        ],
    )

    with pytest.raises(CodefAuthError):
        await client.warmup()

    assert len(http.ready_calls) == 1


# ---------------------------------------------------------------------------
# 통합 잡(fetch_bundle) — 봉투 매핑 + 구 워커 404 순차 폴백.
# ---------------------------------------------------------------------------
_BUNDLE_OK = {"exclusive": _EXCLUSIVE_OK, "heading": _HEADING_OK}


@pytest.mark.parametrize("bundle", [True, False])
async def test_explicit_single_building_survives_transport(monkeypatch, bundle):
    exclusive = {**_EXCLUSIVE_OK, "addr_dong": None, "addr_ho": "1203호"}
    bodies = (
        [{"exclusive": exclusive, "heading": _HEADING_OK}]
        if bundle
        else [exclusive, _HEADING_OK]
    )
    client, http = _client([_FakeResponse(200, body) for body in bodies])
    settings = SimpleNamespace(seumteo_enabled=True, seumteo_bundle_enabled=bundle)
    monkeypatch.setattr(home_check, "get_settings", lambda: settings)
    monkeypatch.setattr(home_check, "_new_client", lambda: client)

    async def process(_id, **factories):
        if bundle:
            await factories["bundle_factory"]()
        else:
            await factories["exclusive_factory"]()
            await factories["heading_factory"]()

    monkeypatch.setattr(home_check, "_process", process)
    await home_check.run_home_check(
        home_check_id=uuid4(),
        road_addr="서울특별시 예시구 예시로 121",
        jibun_addr="서울특별시 예시구 가상동 2",
        dong="",
        ho="1203",
        dong_absent=True,
    )
    assert len(http.calls) == len(bodies)
    for call in http.calls:
        assert call["json"]["dong_absent"] is True
        assert call["json"]["dong"] == ""
        assert call["json"]["ho"] == "1203"


async def test_explicit_single_building_does_not_fall_back_to_codef(monkeypatch):
    fail = AsyncMock()
    monkeypatch.setattr(home_check, "fail_pending_check", fail)
    monkeypatch.setattr(
        home_check, "get_settings", lambda: SimpleNamespace(seumteo_enabled=False)
    )
    monkeypatch.setattr(
        home_check, "_new_client", lambda: pytest.fail("unexpected request")
    )
    job = uuid4()
    await home_check.run_home_check(
        home_check_id=job,
        road_addr="서울특별시 예시구 예시로 121",
        jibun_addr=None,
        dong="",
        ho="1203",
        dong_absent=True,
    )
    fail.assert_awaited_once_with(job)


async def test_fetch_bundle_maps_both_envelopes():
    client, http = _client([_FakeResponse(200, _BUNDLE_OK)])
    q = BuildingRegisterQuery(
        road_addr="서울특별시 영등포구 여의대방로43나길 25", dong="104동", ho="504호"
    )

    exclusive, heading, heading_error = await client.fetch_bundle(q)

    assert exclusive.violation_status == "위반건축물"
    assert heading is not None and heading.comm_unique_no == "1020129529"
    assert heading_error is False
    call = http.calls[0]
    assert call["url"] == "http://worker.internal:8080/jobs/building-register-bundle"
    assert "register_kind" not in call["json"]
    assert call["headers"]["Authorization"] == "Bearer t0ken"


async def test_fetch_bundle_heading_error_becomes_flag():
    body = {
        "exclusive": _EXCLUSIVE_OK,
        "heading": {"ok": False, "category": "upstream", "message": "표제부 실패"},
    }
    client, _ = _client([_FakeResponse(200, body)])
    q = BuildingRegisterQuery(road_addr="서울시 어딘가 1", dong="1동", ho="1호")

    exclusive, heading, heading_error = await client.fetch_bundle(q)

    assert exclusive.comm_unique_no == "102011442"
    assert heading is None
    assert heading_error is True


async def test_fetch_bundle_exclusive_error_raises():
    body = {
        "exclusive": {"ok": False, "category": "not_found", "message": "못 찾음"},
        "heading": {"ok": False, "category": "not_found", "message": "못 찾음"},
    }
    client, _ = _client([_FakeResponse(200, body)])
    q = BuildingRegisterQuery(road_addr="서울시 어딘가 1", dong="1동", ho="1호")

    with pytest.raises(CodefNotFound):
        await client.fetch_bundle(q)


async def test_fetch_bundle_needs_input_saves_resume_token():
    body = {
        "exclusive": {
            "ok": False,
            "category": "needs_input",
            "message": "동을 선택해 주세요.",
            "field": "dong",
            "options": [{"value": "1", "label": "104동"}],
        },
        "heading": {
            "ok": False,
            "category": "needs_input",
            "message": "동을 선택해 주세요.",
            "field": "dong",
        },
    }
    client, _ = _client([_FakeResponse(200, body)])
    q = BuildingRegisterQuery(road_addr="서울시 어딘가 1", dong="104", ho="504호")

    with pytest.raises(CodefNeedsUserInput) as ei:
        await client.fetch_bundle(q)

    assert ei.value.field == "dong"
    assert ei.value.resume_token


async def test_fetch_bundle_falls_back_to_sequential_on_404():
    # 구 워커(bundle 엔드포인트 없음) → 단건 2회 순차 호출로 내부 폴백.
    client, http = _client(
        [
            _FakeResponse(404, {}),
            _FakeResponse(200, _EXCLUSIVE_OK),
            _FakeResponse(200, _HEADING_OK),
        ]
    )
    q = BuildingRegisterQuery(road_addr="서울시 어딘가 1", dong="1동", ho="1호")

    exclusive, heading, heading_error = await client.fetch_bundle(q)

    assert exclusive.comm_unique_no == "102011442"
    assert heading is not None
    assert heading_error is False
    assert http.calls[0]["url"].endswith("/jobs/building-register-bundle")
    assert http.calls[1]["json"]["register_kind"] == "exclusive"
    assert http.calls[2]["json"]["register_kind"] == "heading"


async def test_fetch_bundle_sequential_fallback_swallows_heading_error():
    client, _ = _client(
        [
            _FakeResponse(404, {}),
            _FakeResponse(200, _EXCLUSIVE_OK),
            _FakeResponse(200, {"ok": False, "category": "upstream", "message": "x"}),
        ]
    )
    q = BuildingRegisterQuery(road_addr="서울시 어딘가 1", dong="1동", ho="1호")

    exclusive, heading, heading_error = await client.fetch_bundle(q)

    assert exclusive.comm_unique_no == "102011442"
    assert heading is None
    assert heading_error is True


# ---------------------------------------------------------------------------
# 지번 보강(#jibun-first) — 도로명만 받은 요청에 지번을 채워 워커로 보낸다.
# ---------------------------------------------------------------------------
_ROAD = "서울특별시 영등포구 여의대방로43나길 25"
_JIBUN = "서울특별시 영등포구 신길동 897-1 삼환아파트"


def _client_with_lookup(responses, lookup):
    http = _FakeHttp(responses)
    client = SeumteoBuildingRegisterClient(
        _Settings(), redis_client=None, http_client=http, jibun_lookup=lookup
    )
    return client, http


async def test_bundle_enriches_missing_jibun_from_road_address():
    asked: list[str] = []

    async def _lookup(road: str) -> str | None:
        asked.append(road)
        return _JIBUN

    client, http = _client_with_lookup([_FakeResponse(200, _BUNDLE_OK)], _lookup)
    await client.fetch_bundle(
        BuildingRegisterQuery(road_addr=_ROAD, dong="104동", ho="504호")
    )

    assert asked == [_ROAD]
    payload = http.calls[0]["json"]
    assert payload["jibun_addr"] == _JIBUN
    # 사용자 입력 도로명은 그대로 보낸다(워커 폴백·접수 매칭용).
    assert payload["road_addr"] == _ROAD


async def test_caller_supplied_jibun_is_not_overwritten():
    async def _lookup(_road: str) -> str | None:
        raise AssertionError("지번이 이미 있으면 조회하지 않는다")

    client, http = _client_with_lookup([_FakeResponse(200, _EXCLUSIVE_OK)], _lookup)
    q = BuildingRegisterQuery(
        road_addr=_ROAD, dong="104동", ho="504호", jibun_addr="원래 지번 1"
    )
    await client.fetch_exclusive_part(q)

    assert http.calls[0]["json"]["jibun_addr"] == "원래 지번 1"


async def test_jibun_lookup_failure_falls_back_to_road_only():
    async def _lookup(_road: str) -> str | None:
        raise RuntimeError("juso down")

    client, http = _client_with_lookup([_FakeResponse(200, _EXCLUSIVE_OK)], _lookup)
    await client.fetch_exclusive_part(
        BuildingRegisterQuery(road_addr=_ROAD, dong="104동", ho="504호")
    )

    assert http.calls[0]["json"]["jibun_addr"] is None


async def test_needs_input_resume_ctx_keeps_enriched_jibun():
    """needs_input 재개 ctx 에 보강된 지번을 저장한다 — 재조회도 지번 우선으로 간다."""

    async def _lookup(_road: str) -> str | None:
        return _JIBUN

    needs = {
        "ok": False,
        "category": "needs_input",
        "message": "호 선택",
        "field": "ho",
    }
    client, _ = _client_with_lookup([_FakeResponse(200, needs)], _lookup)
    saved: list[BuildingRegisterQuery] = []

    async def _save_resume(query, field):
        saved.append(query)
        return "tok"

    client._save_resume = _save_resume  # type: ignore[method-assign]
    with pytest.raises(CodefNeedsUserInput):
        await client.fetch_exclusive_part(
            BuildingRegisterQuery(road_addr=_ROAD, dong="104동", ho="")
        )

    assert saved[0].jibun_addr == _JIBUN


def test_default_lookup_disabled_without_juso_key():
    client = SeumteoBuildingRegisterClient(
        _Settings(), redis_client=None, http_client=None
    )
    assert client._jibun_lookup is None
