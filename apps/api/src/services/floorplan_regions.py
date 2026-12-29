"""Normalize repeated copies while preserving conflicting detections for validation."""

from typing import Any


def distinct_regions(items: list[Any], id_key: str) -> list[Any]:
    first: dict[str, Any] = {}
    unique = []
    for item in items:
        key = item.get(id_key) if isinstance(item, dict) else None
        if isinstance(key, str):
            if key in first and first[key] == item:
                continue
            first.setdefault(key, item)
        unique.append(item)
    return unique


def expert_check_walls(judgment_schema: dict[str, Any]) -> set[str]:
    """비내력벽 후보 가운데 도면 판독이 달리 봐서, 고르면 전문가 확인으로 보류될 벽의 id.

    ``agent.review.derive_wall_type`` 이 None 으로 강등하는 조건과 같은 판정이다. 고르기
    화면과 리포트 도면이 이 벽들을 미확정 벽으로 보여 주는 데 쓴다(#hold-hint) — 같은 벽이
    화면마다 다른 색으로 보이면 안 된다(COLOR_SYSTEM §4.2). 판정 기준은 바꾸지 않는다.
    """

    walls = judgment_schema.get("wall_objects")
    supplement = judgment_schema.get("vlm_supplement")
    items = (
        supplement.get("region_assessments") if isinstance(supplement, dict) else None
    )
    if not isinstance(walls, list) or not isinstance(items, list):
        return set()
    doubted = {
        a["region_id"]
        for a in items
        if isinstance(a, dict)
        and isinstance(a.get("region_id"), str)
        and a.get("assessment") in ("LOAD_BEARING", "UNCERTAIN")
    }
    return {
        w["id"]
        for w in walls
        if isinstance(w, dict)
        and isinstance(w.get("id"), str)
        and w.get("wall_type") == "NON_LOAD_BEARING"
        and w["id"] in doubted
    }
