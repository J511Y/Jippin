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
