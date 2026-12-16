"""Bounds for review drafts. Cropping alone never establishes that text is safe."""

from __future__ import annotations

from math import ceil, floor, isfinite


_WALLS = {
    "wall_reinforced_concrete",
    "wall_nonbearing",
    "wall_other",
    "wall_unknown",
}


def _finite(n: object) -> bool:
    return type(n) is int or (type(n) is float and isfinite(n))


def _bounds(row: dict, width: int, height: int) -> tuple[int, int, int, int]:
    # Raw HF boxes are xywh, already offset into the original image. The
    # contour is an approximation and may not cover every pixel in the box.
    box = row.get("bbox")
    polygon = row.get("polygon")
    if box is None and polygon is None:
        raise ValueError("missing geometry")
    left, top, right, bottom = width, height, 0, 0
    if box is not None:
        if not isinstance(box, list) or len(box) != 4 or not all(map(_finite, box)):
            raise ValueError("invalid bounding box")
        x, y, w, h = box
        if not (
            0 <= x < width and 0 <= y < height and 0 < w <= width and 0 < h <= height
        ):
            raise ValueError("invalid box size or origin")
        if x + w > width or y + h > height:
            raise ValueError("box outside image")
        left, top, right, bottom = floor(x), floor(y), ceil(x + w), ceil(y + h)
    if polygon is not None:
        if (
            not isinstance(polygon, list)
            or len(polygon) < 6
            or len(polygon) % 2
            or not all(map(_finite, polygon))
        ):
            raise ValueError("invalid polygon")
        xs, ys = polygon[::2], polygon[1::2]
        if not (0 <= min(xs) < max(xs) <= width and 0 <= min(ys) < max(ys) <= height):
            raise ValueError("degenerate or out-of-image polygon")
        # OpenCV contour vertices are pixel indices. Include the last pixel.
        left, top = min(left, floor(min(xs))), min(top, floor(min(ys)))
        right = max(right, floor(max(xs)) + 1)
        bottom = max(bottom, floor(max(ys)) + 1)
    return left, top, right, bottom


def crop_box(
    result: dict, size: tuple[int, int], margin: int = 50
) -> tuple[int, int, int, int]:
    """Union all architectural detections and pad once, in original pixels.

    Accept raw HF predictions or a successful Jippin SegmentationResult.
    The caller must use exactly the same source and orientation as inference.
    Returns a Pillow crop box with exclusive right/bottom. Reject incomplete
    evidence rather than discarding a malformed outer edge.
    """
    if (
        not isinstance(size, tuple)
        or len(size) != 2
        or any(type(v) is not int or v < 1 for v in size)
        or type(margin) is not int
        or margin < 0
    ):
        raise ValueError("invalid size or margin")
    if (
        not isinstance(result, dict)
        or result.get("ok", True) is not True
        or result.get("error")
        or result.get("error_code")
    ):
        raise ValueError("segmentation failed")
    image = result.get("image")
    if not isinstance(image, dict) or any(
        type(image.get(k)) is not int or image[k] != v
        for k, v in zip(("width", "height"), size, strict=True)
    ):
        raise ValueError("source image dimensions do not match")
    raw = "predictions" in result
    if raw == ("regions" in result) or (not raw and result.get("ok") is not True):
        raise ValueError("ambiguous or missing region list")
    rows = result["predictions" if raw else "regions"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty segmentation")
    notes = result.get("notes", [])
    tiling = result.get("tiling", {})
    if (
        not isinstance(tiling, dict)
        or not isinstance(notes, list)
        or any("truncated_predictions" in str(note) for note in notes)
        or result.get("truncated")
        or any(
            tiling.get(k, len(rows)) != len(rows)
            for k in ("returned_predictions", "deduplicated_predictions")
        )
    ):
        raise ValueError("incomplete segmentation")

    width, height = size
    left, top, right, bottom = width, height, 0, 0
    has_wall = False
    for row in rows:
        label = row.get("class_name") if isinstance(row, dict) else None
        if not isinstance(label, str) or not (
            label in _WALLS or label in {"door", "window"} or label.startswith("space_")
        ):
            raise ValueError("unknown region class")
        has_wall |= label in _WALLS
        x0, y0, x1, y1 = _bounds(row, width, height)
        left, top = min(left, x0), min(top, y0)
        right, bottom = max(right, x1), max(bottom, y1)
    if not has_wall:
        raise ValueError("no walls")
    return (
        max(0, left - margin),
        max(0, top - margin),
        min(width, right + margin),
        min(height, bottom + margin),
    )
