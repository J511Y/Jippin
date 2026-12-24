"""Address parts that the resident actually provided. A line never supplies a unit."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_ROAD = re.compile(
    r"[가-힣]{2,12}(?: [가-힣A-Za-z0-9·.ㆍ-]{1,40}){0,4}"
    r" [가-힣A-Za-z0-9·.ㆍ-]{1,48}(?:로|길) [0-9]{1,6}(?:-[0-9]{1,6})?"
)


def selectable_road(road: object) -> bool:
    """The picker and the server accept the same complete road address."""
    return isinstance(road, str) and len(road) <= 200 and bool(_ROAD.fullmatch(road))


def normalize(value: str | None) -> str:
    return unicodedata.normalize("NFC", value).strip() if isinstance(value, str) else ""


def dong_number(value: str | None) -> str | None:
    name = re.sub(r"\s+", "", normalize(value)).upper()
    name = re.sub(r"^제(?=[0-9])", "", name).removesuffix("동")
    if not re.fullmatch(
        r"(?:[0-9]{1,5}|[A-Z가-힣]{1,2}|[A-Z][0-9]{1,4}|[0-9]{1,4}[A-Z])", name
    ):
        return None
    if name in {"미정", "모름", "없음", "단지", "아파트", "건물"}:
        return None
    return name.lstrip("0") or None


def unit_number(value: str | None) -> str | None:
    number = normalize(value).removesuffix("호").strip()
    if re.fullmatch(r"[0-9]{3,5}", number) and int(number) >= 101 and int(number) % 100:
        return str(int(number))
    return None


def line_number(value: str | None) -> str | None:
    line = normalize(value).removesuffix("라인").strip()
    if re.fullmatch(r"[0-9]{1,2}", line) and int(line):
        return line.zfill(2)
    return None


def supplied_unit(text: str, value: str | None, suffix: str) -> bool:
    """Only literal, unambiguous units in the resident's own turn may change the unit."""
    parse = dong_number if suffix == "동" else unit_number
    target = parse(value)
    if not target:
        return False
    # A unit mentioned for comparison is not an instruction to change home.
    if re.search(
        r"예시|예를\s*들|가령|다른\s*(?:집|동|세대|호수)|(?:옆|윗|아랫|이웃)\s*집|[?？]",
        normalize(text),
    ):
        return False
    # A district ending in 동 (e.g. 역삼동) is not a building designation.
    pattern = (
        r"(?:제?\s*[0-9A-Za-z]{1,5}|(?<![가-힣])[가-힣])"
        if suffix == "동"
        else r"[0-9]{3,5}"
    )
    found = {
        parse(x)
        for x in re.findall(
            r"(?<![0-9A-Za-z])(" + pattern + r")\s*" + suffix, normalize(text), re.I
        )
        if parse(x)
    }
    return found == {target}


def explicit_line(address: dict[str, Any]) -> str | None:
    identity = address.get("building_identity")
    return (
        line_number(identity.get("unit_line")) if isinstance(identity, dict) else None
    )


def line(address: dict[str, Any]) -> str | None:
    unit = unit_number(address.get("unit_ho"))
    return unit[-2:] if unit else explicit_line(address)


def has_address(address: dict[str, Any]) -> bool:
    return any(normalize(address.get(k)) for k in ("road_address", "jibun_address"))


def dong_absent(address: dict[str, Any]) -> bool:
    """Only an explicit resident choice can identify a building without a dong."""
    identity = address.get("building_identity")
    return (
        isinstance(identity, dict)
        and identity.get("dong_absent") is True
        and address.get("building_dong") in (None, "")
    )


def register_skipped(address: dict[str, Any]) -> bool:
    """Only an explicit resident choice lets a review go on without a register."""
    identity = address.get("building_identity")
    return isinstance(identity, dict) and identity.get("register_skipped") is True


def has_building(address: dict[str, Any]) -> bool:
    identity = address.get("building_identity")
    if isinstance(identity, dict) and "dong_absent" in identity:
        # Do not let a malformed flag turn an empty dong into a wildcard.
        return dong_absent(address) and selectable_road(address.get("road_address"))
    return bool(dong_number(address.get("building_dong")))


def can_search(address: dict[str, Any]) -> bool:
    if not has_address(address) or not has_building(address):
        return False
    if address.get("unit_ho") and not unit_number(address["unit_ho"]):
        return False
    return bool(line(address))


def can_issue(address: dict[str, Any]) -> bool:
    return bool(
        normalize(address.get("road_address"))
        and has_building(address)
        and unit_number(address.get("unit_ho"))
    )
