"""워크의 고객 공개 지역 준비사항 조회 — 행정구역만 보내고, 받은 항목만 말하게 한다."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from src.config import Settings
from src.services import work_guide
from src.services.work_guide import district_guide, region_of, spoken_region

TOKEN = "t" * 40
SETTINGS = SimpleNamespace(
    work_guide_url="https://work.example.test/", work_guide_token=TOKEN
)


@pytest.fixture(autouse=True)
def _fresh_cache():
    work_guide.reset_cache()
    yield
    work_guide.reset_cache()


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        (
            "경기도 성남시 분당구 정자일로 95",
            {"sido": "경기도", "sigungu": "성남시 분당구", "eupmyeondong": None},
        ),
        (
            "경기도 성남시 분당구 정자동 178-1",
            {"sido": "경기도", "sigungu": "성남시 분당구", "eupmyeondong": "정자동"},
        ),
        (
            "서울특별시 중구 동호로 100",
            {"sido": "서울특별시", "sigungu": "중구", "eupmyeondong": None},
        ),
        (
            "세종특별자치시 한누리대로 2130",
            {"sido": "세종특별자치시", "sigungu": None, "eupmyeondong": None},
        ),
        (
            "경기도 화성시 봉담읍 동화길 51",
            {"sido": "경기도", "sigungu": "화성시", "eupmyeondong": "봉담읍"},
        ),
        ("분당구", {"sido": None, "sigungu": "분당구", "eupmyeondong": None}),
        (
            "성남시 분당구 101동 1001호",
            {"sido": None, "sigungu": "성남시 분당구", "eupmyeondong": None},
        ),
        ("우리 집이요", None),
        ("", None),
        (None, None),
    ],
)
def test_region_of_keeps_only_administrative_units(
    address: str | None, expected: dict[str, Any] | None
) -> None:
    assert region_of(address) == expected


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        ("분당구 101동 1001호", (None, "분당구", None)),
        ("수원시 영통구", (None, "수원시 영통구", None)),
        # 구를 둔 시는 '시'를 떼고 말해도 읽는다.
        ("수원 영통구 봉영로 100 래미안 203동", (None, "수원시 영통구", None)),
        ("경기 성남 분당구 정자동 178-1", ("경기", "성남시 분당구", "정자동")),
        ("포항 남구", (None, "포항시 남구", None)),
        # 구 이름을 접미사 없이 말하면 시까지만 읽는다 — 추측해서 붙이지 않는다.
        ("수원 영통 12-3", (None, "수원시", None)),
        ("서울 강남구 테헤란로 152 강남파이낸스센터", ("서울", "강남구", None)),
    ],
)
def test_spoken_region_keeps_only_administrative_units(
    spoken: str, expected: tuple[str | None, str | None, str | None]
) -> None:
    assert spoken_region(spoken) == dict(
        zip(("sido", "sigungu", "eupmyeondong"), expected, strict=True)
    )


@pytest.mark.parametrize(
    "spoken", ["래미안 퍼스티지", "봉영로 100", "영통", "우리 동네요", "1", ""]
)
def test_spoken_region_sends_nothing_it_cannot_read(spoken: str) -> None:
    assert spoken_region(spoken) is None


def _transport(handler):
    return httpx.MockTransport(handler)


async def test_sends_only_the_region_and_returns_public_items() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "region": "경기도 성남시 분당구",
                "available": True,
                "items": [
                    {
                        "stage": "행위허가",
                        "text": " 매매 중이면 매도인 공사 동의서가 필요합니다. ",
                        "effectiveFrom": "2026-10-14",
                    },
                    {"stage": "사용검사", "text": "", "effectiveFrom": None},
                    "잘못된 항목",
                ],
                "updatedAt": "2026-11-19",
                "needRegion": False,
            },
        )

    site = {"sido": "경기도", "sigungu": "성남시 분당구", "eupmyeondong": None}
    result = await district_guide(SETTINGS, site=site, transport=_transport(handler))

    assert str(seen[0].url) == "https://work.example.test/api/jippin/district-guide"
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(seen[0].content) == {"site": site}

    # 행정구역 세 필드 밖의 값은 넘어온 dict 에 있어도 보내지 않는다.
    work_guide.reset_cache()
    await district_guide(
        SETTINGS,
        site={**site, "roadAddr": "정자일로 95", "unit": "101-1001"},
        transport=_transport(handler),
    )
    assert json.loads(seen[1].content) == {"site": site}
    work_guide.reset_cache()
    seen.clear()
    await district_guide(SETTINGS, site=site, transport=_transport(handler))
    assert result["available"] is True
    assert result["items"] == [
        {
            "stage": "행위허가",
            "text": "매매 중이면 매도인 공사 동의서가 필요합니다.",
            "effective_from": "2026-10-14",
        }
    ]
    assert result["updated_at"] == "2026-11-19"
    assert "아래 항목만" in result["guidance"]

    # 같은 지역은 10분 동안 다시 묻지 않는다.
    await district_guide(SETTINGS, site=site, transport=_transport(handler))
    assert len(seen) == 1


async def test_region_without_public_items_is_not_reported_as_no_conditions() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"ok": True, "region": "강원 춘천시", "available": False, "items": []},
        )

    result = await district_guide(
        SETTINGS, site=region_of("춘천시"), transport=_transport(handler)
    )
    assert result["available"] is False and result["region"] == "강원 춘천시"
    assert "단정하지 말고" in result["guidance"]


async def test_unreadable_region_asks_once() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"ok": True, "region": None, "available": False, "needRegion": True},
        )

    result = await district_guide(
        SETTINGS, site=region_of("친구 집"), transport=_transport(handler)
    )
    assert result["region"] is None
    assert "시·구를 한 번만" in result["guidance"]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json={"ok": False, "code": "UNAUTHORIZED"}),
        httpx.Response(500, text="boom"),
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json={"ok": False}),
        httpx.Response(200, json=["unexpected"]),
    ],
)
async def test_failures_tell_the_model_not_to_guess(response: httpx.Response) -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return response

    for _ in range(2):
        result = await district_guide(
            SETTINGS, site=region_of("분당구"), transport=_transport(handler)
        )
        assert result["ok"] is False
        assert result["error_code"] == "WORK_GUIDE_UNAVAILABLE"
        assert "추정해서 말하지 말고" in result["guidance"]
    # 실패는 캐시하지 않는다 — 워크가 돌아오면 바로 다시 묻는다.
    assert calls == 2


async def test_network_errors_do_not_raise() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    result = await district_guide(
        SETTINGS, site=region_of("분당구"), transport=_transport(handler)
    )
    assert result["ok"] is False


@pytest.mark.parametrize(
    ("url", "token", "env", "enabled"),
    [
        ("https://work.example.test", TOKEN, "production", True),
        ("https://work.example.test", "short", "production", False),
        ("https://work.example.test", "", "production", False),
        ("", TOKEN, "production", False),
        ("http://work.example.test", TOKEN, "production", False),
        ("http://localhost:3000", TOKEN, "development", True),
        ("http://localhost:3000", TOKEN, "production", False),
        ("https://user:pw@work.example.test", TOKEN, "production", False),
        ("https://work.example.test", "t" * 31 + " ", "production", False),
    ],
)
def test_guide_is_enabled_only_with_a_safe_url_and_a_long_token(
    url: str, token: str, env: str, enabled: bool
) -> None:
    settings = Settings(
        _env_file=None, app_env=env, work_guide_url=url, work_guide_token=token
    )
    assert settings.work_guide_enabled is enabled
    assert token not in repr(settings) or not token


def _tools(monkeypatch, *, enabled: bool) -> dict[str, Any]:
    from src.agent.tools import RunContext, build_tools

    settings = SimpleNamespace(
        work_floorplan_enabled=False,
        work_guide_enabled=enabled,
        work_guide_url="https://work.example.test",
        work_guide_token=TOKEN,
    )
    return {
        tool.name: tool
        for tool in build_tools(
            session_id=uuid.uuid4(),
            run_id=uuid.uuid4(),
            owner_user_id=uuid.uuid4(),
            owner_is_anonymous=True,
            run_context=RunContext(),
            settings=settings,
        )
    }


async def test_tool_is_registered_only_when_configured(monkeypatch) -> None:
    from src.agent.prompts import system_prompt
    from src.agent.tools import SILENT_TOOLS, TOOL_KINDS
    from src.services import session_activity

    assert "get_district_guide" not in _tools(monkeypatch, enabled=False)
    assert "get_district_guide" in _tools(monkeypatch, enabled=True)
    assert TOOL_KINDS["get_district_guide"] == "external_api"
    assert "get_district_guide" not in SILENT_TOOLS
    assert session_activity.LABELS["get_district_guide"] == "지역 준비사항 확인"
    assert "get_district_guide" not in system_prompt(work_enabled=False)
    assert "get_district_guide" in system_prompt(
        work_enabled=False, district_guide_enabled=True
    )


async def test_tool_uses_the_session_region_without_the_unit(monkeypatch) -> None:
    from src.services import main_flow

    sent: list[dict[str, Any]] = []

    async def saved_address(_: uuid.UUID) -> dict[str, Any]:
        return {
            "road_address": "경기도 성남시 분당구 정자일로 95",
            "jibun_address": "경기도 성남시 분당구 정자동 178-1",
            "apartment_name": "가나아파트",
            "building_dong": "101동",
            "unit_ho": "1001호",
        }

    async def fake_guide(_settings: Any, **body: Any) -> dict[str, Any]:
        sent.append(body)
        return {"ok": True, "region": "경기도 성남시 분당구", "available": False}

    monkeypatch.setattr(main_flow, "get_session_address", saved_address)
    monkeypatch.setattr(work_guide, "district_guide", fake_guide)
    tool = _tools(monkeypatch, enabled=True)["get_district_guide"]

    await tool.ainvoke({})
    await tool.ainvoke({"region": "수원 영통구 봉영로 100 래미안 203동"})

    assert sent == [
        {
            "site": {
                "sido": "경기도",
                "sigungu": "성남시 분당구",
                "eupmyeondong": "정자동",
            }
        },
        {"site": {"sido": None, "sigungu": "수원시 영통구", "eupmyeondong": None}},
    ]
    leaked = ("178", "정자일로", "1001", "101동", "가나아파트")
    leaked += ("봉영로", "100", "래미안", "203동")
    for body in sent:
        assert not any(word in json.dumps(body, ensure_ascii=False) for word in leaked)


async def test_tool_does_not_send_a_region_it_cannot_read(monkeypatch) -> None:
    async def must_not_call(*_: Any, **__: Any) -> dict[str, Any]:
        raise AssertionError("워크를 부르면 안 된다")

    monkeypatch.setattr(work_guide, "district_guide", must_not_call)
    tool = _tools(monkeypatch, enabled=True)["get_district_guide"]

    result = await tool.ainvoke({"region": "래미안 퍼스티지 203동"})
    assert result["region"] is None
    assert "시·군·구 이름으로 다시" in result["guidance"]


async def test_tool_asks_for_the_region_when_none_is_known(monkeypatch) -> None:
    from src.services import main_flow

    async def no_address(_: uuid.UUID) -> None:
        return None

    async def must_not_call(*_: Any, **__: Any) -> dict[str, Any]:
        raise AssertionError("워크를 부르면 안 된다")

    monkeypatch.setattr(main_flow, "get_session_address", no_address)
    monkeypatch.setattr(work_guide, "district_guide", must_not_call)
    result = await _tools(monkeypatch, enabled=True)["get_district_guide"].ainvoke({})
    assert result["region"] is None and "시·구를 한 번만" in result["guidance"]
