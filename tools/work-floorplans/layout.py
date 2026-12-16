"""Render a new, text-free schematic from local predictions. No source pixels."""

import json
import math
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw

from plan_bounds import crop_box
from work import digest

VERSION = "confirmed573v4-layout1"
COLORS = {
    "wall_reinforced_concrete": "#25364a",
    "wall_nonbearing": "#25364a",
    "wall_other": "#25364a",
    "wall_unknown": "#25364a",
    "door": "#8a9baa",
    "window": "#638ab2",
}


def geometry(result):
    size = (result["image"]["width"], result["image"]["height"])
    left, top, right, bottom = crop_box(result, size, 75)
    width, height = right - left, bottom - top
    if (
        min(width, height) < 500
        or max(width, height) > 4096
        or max(width, height) / min(width, height) > 3
    ):
        raise ValueError("unusual bounds")
    counts = Counter()
    regions = []
    for item in result["predictions"]:
        cls = item["class_name"]
        if cls not in COLORS:
            continue
        score = item["score"]
        if not isinstance(score, (int, float)) or not 0 <= score <= 1:
            raise ValueError("score")
        x, y, w, h = item["bbox"]
        poly = item["polygon"]
        if not 6 <= len(poly) <= 8192 or max(w, h) < 12:
            raise ValueError("invalid structure")
        region = {
            "class_name": cls,
            "bbox": [x - left, y - top, w, h],
            "polygon": [v - (top if i % 2 else left) for i, v in enumerate(poly)],
            "score": round(score, 5),
            "requires_hitl": True,
            "touches_tile_border": item.get("touches_tile_border") is True,
        }
        if type(item.get("tile_index")) is int:
            region["tile_index"] = item["tile_index"]
        counts["wall" if cls.startswith("wall_") else cls] += 1
        regions.append(region)
    if (
        not 8 <= counts["wall"] <= 350
        or counts["door"] < 2
        or counts["window"] < 2
        or len(regions) > 500
        or sum(p["score"] >= 0.8 for p in regions) < math.ceil(len(regions) * 0.5)
    ):
        raise ValueError("insufficient evidence")
    return {"image": {"width": width, "height": height}, "predictions": regions}


def render(data):
    size = data["image"]["width"], data["image"]["height"]
    crop_box(data, size, 0)
    if max(size) > 4096 or len(data["predictions"]) > 500:
        raise ValueError("layout budget")
    canvas = Image.new("RGB", size, "white")
    pen = ImageDraw.Draw(canvas)
    for row in data["predictions"]:
        # Only class geometry is drawn. No metadata, labels, image crops or OCR.
        pen.polygon(row["polygon"], fill=COLORS[row["class_name"]])
    ink = 1 - canvas.convert("L").histogram()[255] / (canvas.width * canvas.height)
    if not 0.015 <= ink <= 0.35:
        raise ValueError("unexpected density")
    return canvas


def load_layout(folder: Path, raw: bytes):
    key = digest(raw)
    path = folder / (key + ".json")
    if not path.is_file():
        return None
    record = json.loads(path.read_bytes())
    if record["source_sha256"] != key or record["version"] != VERSION:
        raise ValueError("outdated layout")
    if record.get("held"):
        return None
    # Rebuild the allowlist even for cached derivatives.
    data = geometry(record["result"])
    return render(data), data
