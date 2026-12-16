import pytest
from plan_bounds import crop_box

SIZE = (1200, 900)
IMAGE = {"width": SIZE[0], "height": SIZE[1]}
WALL = {"class_name": "wall_other", "bbox": [300, 200, 110, 12]}


def test_raw_union_includes_tile_fragments_and_balcony():
    raw = {
        "image": IMAGE,
        "predictions": [
            WALL,
            {
                "class_name": "wall_nonbearing",
                "bbox": [409, 200, 300, 12],
                "tile_index": 2,
                "touches_tile_border": True,
            },
            {"class_name": "wall_reinforced_concrete", "bbox": [280, 210, 20, 300]},
            {"class_name": "window", "bbox": [240, 150, 70, 10]},
            {"class_name": "door", "bbox": [712, 204, 10, 30]},
            {
                "class_name": "space_balcony",
                "polygon": [120, 410, 350, 410, 350, 670, 120, 670],
            },
        ],
        "tiling": {
            "raw_predictions": 8,
            "deduplicated_predictions": 6,
            "returned_predictions": 6,
        },
    }
    assert crop_box(raw, SIZE) == (70, 100, 772, 721)


def test_normalized_polygon_and_clamping():
    data = {
        "image": IMAGE,
        "ok": True,
        "regions": [
            {
                "class_name": "wall_unknown",
                "polygon": [1, 40, 1190, 30, 1190, 880, 1, 880],
            }
        ],
    }
    assert crop_box(data, SIZE) == (0, 0, *SIZE)
    assert crop_box(data, SIZE, 0) == (1, 30, 1191, 881)


def test_bbox_outside_approximation_rounds_outwards():
    row = dict(WALL, bbox=[120.5, 24.1, 80, 50], polygon=[121, 25, 198, 25, 198, 70])
    assert crop_box({"image": IMAGE, "predictions": [row]}, SIZE, 0) == (
        120,
        24,
        201,
        75,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"ok": False},
        {"error_code": "SEGMENTATION_BAD_RESPONSE"},
        {"error": "unavailable"},
        {"image": {"width": 900, "height": 1200}},
        {"predictions": []},
        {"tiling": {"returned_predictions": 1, "deduplicated_predictions": 3}},
        {"notes": ["truncated_predictions: 12"]},
        {"predictions": [dict(WALL, class_name="space_balcony")]},
        {"predictions": [WALL, dict(WALL, bbox=[500, 20, 999, 2])]},
        {"predictions": [dict(WALL, bbox=[10, 20, 0, 20])]},
        {"predictions": [dict(WALL, bbox=[10, 20, True, 20])]},
        {"predictions": [dict(WALL, bbox=[float("nan"), 2, 14, 4])]},
        {"predictions": [WALL, dict(WALL, polygon=[0, 4, 10, 4, 8])]},
        {"predictions": [dict(WALL, polygon=[1, 1, 20, 3, 10, float("inf")])]},
        {"predictions": [dict(WALL, class_name="text")]},
        {"regions": [WALL]},
    ],
)
def test_reject_partial_or_invalid_result(change):
    with pytest.raises(ValueError):
        crop_box({"image": IMAGE, "predictions": [WALL], **change}, SIZE)


@pytest.mark.parametrize("margin", [-2, False, 2.5])
def test_invalid_margin(margin):
    with pytest.raises(ValueError):
        crop_box({"image": IMAGE, "predictions": [WALL]}, SIZE, margin)
