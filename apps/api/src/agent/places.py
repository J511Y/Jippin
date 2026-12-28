"""고른 벽·창호가 도면 어디인지 짧게 부르는 이름("거실·침실 사이", "발코니 쪽").

고를 때의 목록, 질문 카드, 결과 카드, 리포트, 에이전트 답변이 **같은 이름**을 쓰도록
서버 한 곳에서 계산한다. 예전에는 고를 때는 화면이 도형으로 계산한 이름을, 검토 뒤에는
VLM 이 읽은 위치 설명을 보여 줘 같은 벽의 이름이 단계마다 달랐다(#place-name-one-source).

입력은 공통 판단 스키마의 객체(wall_objects/window_objects/space_objects)뿐이다 — 카드를
만들 때도, 저장된 세션을 읽을 때도 같은 객체에서 계산하므로 두 시점의 이름이 어긋나지
않는다. 판정이 아니라 위치 안내다.
"""

from __future__ import annotations

import math
from typing import Any

#: 이름으로 쓰지 않는 공간 라벨. 고객에게 "기타 공간 쪽"은 자리를 알려 주지 못한다.
_UNNAMED_SPACES = frozenset({"기타 공간"})

#: 벽이 공간에 '닿았다'고 보는 거리 — 도면 대각선 길이에 대한 비율.
_REACH_RATIO = 0.015

Point = tuple[float, float]


def _points(coords: Any) -> list[Point]:
    """계약 MaskCoord[{x,y}] → [(x, y)]. 숫자가 아닌 점은 버린다."""
    out: list[Point] = []
    if not isinstance(coords, list):
        return out
    for c in coords:
        if not isinstance(c, dict):
            continue
        x, y = c.get("x"), c.get("y")
        if (
            type(x) in (int, float)
            and type(y) in (int, float)
            and math.isfinite(x)
            and math.isfinite(y)
        ):
            out.append((float(x), float(y)))
    return out


def _bounds(pts: list[Point]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _inside(poly: list[Point], x: float, y: float) -> bool:
    inside = False
    j = len(poly) - 1
    for i, (xi, yi) in enumerate(poly):
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _within(poly: list[Point], x: float, y: float, reach: float) -> bool:
    """점이 도형 안이거나 도형 테두리에서 reach 안쪽인지."""
    if _inside(poly, x, y):
        return True
    j = len(poly) - 1
    for i, (px, py) in enumerate(poly):
        ax, ay = poly[j]
        dx, dy = px - ax, py - ay
        squared = dx * dx + dy * dy
        t = (
            max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / squared))
            if squared
            else 0.0
        )
        if math.hypot(x - ax - t * dx, y - ay - t * dy) <= reach:
            return True
        j = i
    return False


def _name(
    pts: list[Point],
    spaces: list[tuple[str, list[Point], tuple[float, float, float, float]]],
    frame: tuple[float, float, float, float],
) -> str:
    fx0, fy0, fx1, fy1 = frame
    width, height = fx1 - fx0, fy1 - fy0
    reach = math.hypot(width, height) * _REACH_RATIO
    x0, y0, x1, y1 = _bounds(pts)
    rooms: dict[str, int] = {}
    for label, poly, (sx0, sy0, sx1, sy1) in spaces:
        # 상자가 reach 밖이면 어떤 점도 닿지 않는다 — 점마다 거리를 재지 않는다.
        if x1 < sx0 - reach or x0 > sx1 + reach or y1 < sy0 - reach or y0 > sy1 + reach:
            continue
        touches = sum(1 for x, y in pts if _within(poly, x, y, reach))
        if touches:
            rooms[label] = max(rooms.get(label, 0), touches)
    # 많이 닿은 순서. 같으면 도면에서 먼저 읽힌 공간이 앞선다(dict 삽입 순서 + 안정 정렬).
    names = [n for n, _ in sorted(rooms.items(), key=lambda kv: -kv[1])][:2]
    if len(names) == 2:
        return f"{names[0]}·{names[1]} 사이"
    if len(names) == 1:
        return f"{names[0]} 쪽"

    cx = ((x0 + x1) / 2 - fx0) / width if width else 0.5
    cy = ((y0 + y1) / 2 - fy0) / height if height else 0.5
    side = "왼쪽" if cx < 1 / 3 else "오른쪽" if cx > 2 / 3 else ""
    level = "위" if cy < 1 / 3 else "아래" if cy > 2 / 3 else ""
    if not side and not level:
        return "도면 가운데"
    if side:
        return f"도면 {side}{' ' + level if level else ''}"
    return f"도면 {level}쪽"


def place_names(
    judgment: Any, only: set[str] | frozenset[str] | None = None
) -> dict[str, str]:
    """벽·창호 id → 위치 이름. ``only`` 를 주면 그 id 만 계산한다.

    같은 id 가 벽과 창호 양쪽에 있으면(어느 쪽인지 모호) 이름을 붙이지 않는다.
    """

    if not isinstance(judgment, dict):
        return {}
    targets: dict[str, list[Point]] = {}
    twice: set[str] = set()
    everything: list[Point] = []
    for key in ("wall_objects", "window_objects"):
        for obj in judgment.get(key) or []:
            if not isinstance(obj, dict) or not isinstance(obj.get("id"), str):
                continue
            pts = _points(obj.get("coords"))
            if len(pts) < 2:
                continue
            everything.extend(pts)
            if obj["id"] in targets:
                twice.add(obj["id"])
            targets[obj["id"]] = pts
    spaces: list[tuple[str, list[Point], tuple[float, float, float, float]]] = []
    for obj in judgment.get("space_objects") or []:
        if not isinstance(obj, dict):
            continue
        pts = _points(obj.get("mask_coords"))
        if len(pts) < 3:
            continue
        everything.extend(pts)
        label = obj.get("label")
        if isinstance(label, str) and label.strip() and label not in _UNNAMED_SPACES:
            spaces.append((label.strip(), pts, _bounds(pts)))
    if not targets:
        return {}
    frame = _bounds(everything)
    return {
        rid: _name(pts, spaces, frame)
        for rid, pts in targets.items()
        if rid not in twice and (only is None or rid in only)
    }
