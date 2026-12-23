"""워크의 고객 공개 지역 준비사항 조회 — 지자체마다 다른 행위허가·사용검사 조건.

워크가 관리하는 지자체 특이사항 가운데 **고객 공개로 표시한 항목만** 받는다(워크 03 문서
C12-3, ``POST /api/jippin/district-guide``). 보내는 것은 행정구역(시도·시군구·읍면동)뿐이다.
세션 주소든 고객이 말한 지역이든 행정구역 이름으로 읽힌 조각만 남기고, 도로명·번지·건물·
동·호와 사용자 식별자는 보내지 않는다. 행정구역을 읽지 못하면 워크를 부르지 않는다.

워크에 닿지 못해도 대화는 이어진다. 그때는 지역 조건을 말하지 않도록 모델에 알린다.
"""

from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING, Any

import httpx

from ..logging import get_logger

if TYPE_CHECKING:
    from ..config import Settings

log = get_logger("zippin.work_guide")

_PATH = "/api/jippin/district-guide"
_TIMEOUT = httpx.Timeout(6.0, connect=3.0)
_TTL_SECONDS = 600.0
_CACHE_LIMIT = 256
_MAX_ITEMS = 30
_MAX_TEXT = 400

_SIDO_SUFFIXES = ("특별시", "광역시", "특별자치시", "특별자치도", "도")
_SIDO_SHORT = frozenset(
    "서울 부산 대구 인천 광주 대전 울산 세종 경기 강원 충북 충남 전북 전남 경북 경남 제주".split()
)
# 구를 둔 시. 고객은 "수원 영통구"처럼 '시'를 떼고 말한다 — 이 이름들만 '시'를 붙여 읽는다.
_CITIES_WITH_GU = frozenset(
    "수원 성남 안양 부천 안산 고양 용인 화성 청주 천안 전주 포항 창원".split()
)
_UNIT = re.compile(r"[가-힣]+(?:시|군|구)")
# 법정동은 한글로 시작한다 — "101동" 같은 건물 동은 읍면동이 아니다.
_DONG = re.compile(r"[가-힣][가-힣0-9]*(?:읍|면|동|가|리)")

_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def region_of(address: str | None) -> dict[str, str | None] | None:
    """주소 한 줄에서 행정구역만 떼어 낸다. 도로명·번지·건물·동·호는 버린다.

    "경기도 성남시 분당구 정자일로 95" → 경기도 / 성남시 분당구 / (없음)
    "경기도 성남시 분당구 정자동 178-1" → 경기도 / 성남시 분당구 / 정자동
    """

    tokens = (address or "").split()
    if not tokens:
        return None
    first = tokens[0]
    sido = first if first.endswith(_SIDO_SUFFIXES) or first in _SIDO_SHORT else None
    rest = tokens[1:] if sido else tokens
    units: list[str] = []
    for token in rest:
        if len(units) == 2 or not _UNIT.fullmatch(token):
            break
        units.append(token)
    if not sido and not units:
        return None
    following = rest[len(units) :]
    dong = following[0] if following and _DONG.fullmatch(following[0]) else None
    return {"sido": sido, "sigungu": " ".join(units) or None, "eupmyeondong": dong}


def spoken_region(text: str) -> dict[str, str | None] | None:
    """고객이 말한 지역에서 행정구역만 남긴다. 읽지 못하면 None — 그대로 보내지 않는다.

    "수원 영통구 봉영로 100 래미안 203동" → (없음) / 수원시 영통구 / (없음)
    """

    tokens = text.split()
    for index in range(min(2, len(tokens))):
        if tokens[index] in _CITIES_WITH_GU:
            tokens[index] += "시"
    return region_of(" ".join(tokens))


def _unavailable() -> dict[str, Any]:
    return {
        "ok": False,
        "error_code": "WORK_GUIDE_UNAVAILABLE",
        "guidance": (
            "지역별 조건을 지금 확인하지 못했어요. 추정해서 말하지 말고, 지자체마다 요구 서류가 "
            "달라 접수 후 담당자가 그 지역의 준비사항을 확인해 안내한다고 알려 주세요."
        ),
    }


def _shape(data: dict[str, Any]) -> dict[str, Any]:
    region = data.get("region") if isinstance(data.get("region"), str) else None
    items = []
    for raw in data.get("items") or []:
        if not isinstance(raw, dict):
            continue
        stage, text = raw.get("stage"), raw.get("text")
        if not isinstance(stage, str) or not isinstance(text, str) or not text.strip():
            continue
        item = {"stage": stage[:20], "text": text.strip()[:_MAX_TEXT]}
        if isinstance(raw.get("effectiveFrom"), str):
            item["effective_from"] = raw["effectiveFrom"][:10]
        items.append(item)
        if len(items) == _MAX_ITEMS:
            break

    if not region:
        return {
            "ok": True,
            "region": None,
            "available": False,
            "items": [],
            "guidance": "지역을 읽지 못했어요. 고객에게 시·구를 한 번만 물어보세요.",
        }
    if not data.get("available") or not items:
        return {
            "ok": True,
            "region": region,
            "available": False,
            "items": [],
            "guidance": (
                "이 지역은 따로 등록된 고객 안내가 없어요. 조건이 없다고 단정하지 말고 일반 "
                "절차로 안내하되, 지자체마다 요구 서류가 달라 접수 후 담당자가 확인한다고 알려 주세요."
            ),
        }
    shaped: dict[str, Any] = {
        "ok": True,
        "region": region,
        "available": True,
        "items": items,
        "guidance": (
            "아래 항목만 이 지역의 조건으로 말하세요. 지역 이름을 밝히고, 시행일이 있으면 함께 "
            "알려 주세요. 담당 주무관 판단에 따라 추가 서류를 요구할 수 있다는 점을 덧붙입니다."
        ),
    }
    if isinstance(data.get("updatedAt"), str):
        shaped["updated_at"] = data["updatedAt"][:10]
    return shaped


async def district_guide(
    settings: "Settings",
    *,
    site: dict[str, str | None],
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """워크에서 그 지역의 고객 공개 준비사항을 받아 모델에 줄 모양으로 돌려준다.

    ``site`` 는 ``region_of``·``spoken_region`` 이 만든 행정구역이다. 자유 문장은 받지 않는다.
    """

    body: dict[str, Any] = {
        "site": {k: site.get(k) for k in ("sido", "sigungu", "eupmyeondong")}
    }
    key = json.dumps(body, sort_keys=True, ensure_ascii=False)
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < _TTL_SECONDS:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, transport=transport) as client:
            response = await client.post(
                settings.work_guide_url.rstrip("/") + _PATH,
                json=body,
                headers={"Authorization": f"Bearer {settings.work_guide_token}"},
            )
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        log.warning("work_guide_unavailable", error=type(exc).__name__, status=status)
        return _unavailable()
    if not isinstance(data, dict) or data.get("ok") is not True:
        log.warning("work_guide_unexpected_response")
        return _unavailable()
    result = _shape(data)
    if len(_cache) >= _CACHE_LIMIT:
        _cache.clear()
    _cache[key] = (now, result)
    return result


def reset_cache() -> None:
    _cache.clear()
