"""Fill missing VLM observations for the regions the resident actually selected."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from ..config import get_settings
from ..services import main_flow, storage
from ..services.floorplan_regions import distinct_regions
from . import review
from .tools import vlm
from .tools.segmentation import scan_allows_analysis


def missing_regions(js: dict[str, Any]) -> list[dict[str, Any]]:
    supplement = js.get("vlm_supplement")
    if (
        not vlm.has_trusted_confidence(supplement)
        or supplement.get("is_floorplan") is False
    ):
        return []
    assessed = {
        a.get("region_id")
        for a in supplement.get("region_assessments") or []
        if isinstance(a, dict)
    }
    regions = []
    for kind in ("wall", "window"):
        if not review._valid_ids(js, kind):
            return []
        selected = set(js.get(f"selected_{kind}s") or []) - assessed
        for item in distinct_regions(js.get(f"{kind}_objects") or [], "id"):
            if not isinstance(item, dict) or item.get("id") not in selected:
                continue
            points = item.get("coords") or []
            if len(points) < 3 or not all(
                isinstance(pt, dict)
                and all(type(pt.get(axis)) in (int, float) for axis in ("x", "y"))
                for pt in points
            ):
                continue
            label = (
                {
                    "LOAD_BEARING": "wall_reinforced_concrete",
                    "NON_LOAD_BEARING": "wall_nonbearing",
                }.get(item.get("wall_type"), "wall_unknown")
                if kind == "wall"
                else "window"
            )
            regions.append(
                {
                    "class_name": label,
                    "selected_focus": True,
                    "region_id": item["id"],
                    "polygon": [pt[axis] for pt in points for axis in ("x", "y")],
                }
            )
    return regions


async def complete_selected_regions(
    session: dict[str, Any],
    session_id: UUID,
    owner_user_id: UUID,
    owner_is_anonymous: bool,
) -> None:
    js = session.get("judgment_schema") or {}
    regions = missing_regions(js)
    if (
        not regions
        or session.get("rule_eval_result")
        or session.get("floorplan_needs_refresh")
    ):
        return
    args = dict(
        session_id=session_id,
        owner_user_id=owner_user_id,
        owner_is_anonymous=owner_is_anonymous,
    )
    asset = await main_flow.get_selected_floorplan_asset(**args)
    settings = get_settings()
    if (
        not asset
        or asset["id"] != session.get("selected_floorplan_asset_id")
        or main_flow.retired_work_plan(asset.get("object_key"))
        or not scan_allows_analysis(asset, settings)
    ):
        return
    width, height = asset.get("width_px"), asset.get("height_px")
    if not width or not height or width <= 0 or height <= 0:
        return
    url = await storage.sign_object_url(
        settings,
        bucket=asset["bucket"],
        object_path=asset["object_key"],
        operation="sign_selected_regions",
    )
    if not url:
        return
    result = await vlm.interpret_floorplan_impl(
        image_url=url,
        image={"width": width, "height": height},
        regions=regions,
        settings=settings,
        user_context="이번에 선택한 영역만 확인하세요. 창 양옆의 공간과 외기 경계를 직접 확인하고, 보이지 않으면 UNCERTAIN으로 남기세요.",
    )
    if (
        not vlm.has_trusted_confidence(result)
        or result.get("is_floorplan") is not True
        or not result.get("region_assessments")
    ):
        return
    previous = js["vlm_supplement"]
    combined = {
        **previous,
        "region_assessments": [
            *(previous.get("region_assessments") or []),
            *result["region_assessments"],
        ],
    }
    await main_flow.merge_judgment_schema(
        **args,
        expected_asset_id=asset["id"],
        expected_fields={
            k: js.get(k)
            for k in (
                "wall_objects",
                "window_objects",
                "selected_walls",
                "selected_windows",
                "vlm_supplement",
            )
        },
        patch={"vlm_supplement": combined},
    )
