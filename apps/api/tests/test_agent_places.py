"""고른 곳의 위치 이름 — 고를 때와 검토 뒤에 같은 이름을 쓴다(#place-name-one-source)."""

from __future__ import annotations

from src.agent import review
from src.agent.places import place_names
from src.agent.tools.segmentation import build_overlay_spec


def _box(x0: float, y0: float, x1: float, y1: float) -> list[float]:
    return [x0, y0, x1, y0, x1, y1, x0, y1]


# 거실(왼쪽)과 침실(오른쪽) 사이에 벽 하나, 발코니 쪽에 창 하나, 아무 공간에도 닿지 않는
# 벽 하나. 기타 공간은 이름으로 쓰지 않는다.
_REGIONS = [
    {
        "region_id": "living",
        "class_name": "space_living_room",
        "polygon": _box(0, 0, 400, 400),
    },
    {
        "region_id": "bed",
        "class_name": "space_bedroom",
        "polygon": _box(420, 0, 800, 400),
    },
    {
        "region_id": "balcony",
        "class_name": "space_balcony",
        "polygon": _box(0, 600, 400, 800),
    },
    {
        "region_id": "etc",
        "class_name": "space_other",
        "polygon": _box(900, 900, 1000, 1000),
    },
    {
        "region_id": "w1",
        "class_name": "wall_nonbearing",
        "polygon": _box(400, 0, 420, 400),
    },
    {
        "region_id": "w2",
        "class_name": "wall_other",
        "polygon": _box(880, 880, 890, 1000),
    },
    {"region_id": "win", "class_name": "window", "polygon": _box(100, 590, 300, 600)},
    {"region_id": "door", "class_name": "door", "polygon": _box(500, 500, 520, 520)},
]


def _judgment(**extra):
    from src.agent.tools.segmentation import build_judgment_objects

    walls, spaces, windows = build_judgment_objects(_REGIONS)
    return {
        "wall_objects": walls,
        "space_objects": spaces,
        "window_objects": windows,
        **extra,
    }


def test_names_come_from_the_rooms_a_wall_touches() -> None:
    names = place_names(_judgment())
    assert names["w1"] in ("거실·침실 사이", "침실·거실 사이")
    assert names["win"] == "발코니 쪽"
    # 기타 공간에만 닿은 벽은 방 이름 대신 도면 안의 자리로 부른다.
    assert names["w2"] == "도면 오른쪽 아래"
    assert "door" not in names


def test_the_pick_list_and_the_result_screens_get_the_same_name() -> None:
    spec = build_overlay_spec(
        asset_id="a", image={"width": 1000, "height": 1000}, regions=_REGIONS
    )
    card = {
        r["region_id"]: r.get("place")
        for r in spec["elements"]["ov"]["props"]["regions"]
    }
    js = _judgment(selected_walls=["w1", "w2"], selected_windows=["win"])
    evidence = review.selected_evidence(js)
    for rid in ("w1", "w2", "win"):
        assert card[rid] and evidence[rid]["place"] == card[rid]
    # 고를 수 없는 공간·문에는 이름을 싣지 않는다.
    assert card["living"] is None and card["door"] is None


def test_the_picked_name_wins_over_the_model_reading_everywhere() -> None:
    js = _judgment(
        selected_walls=["w1"],
        vlm_supplement={
            "confidence": 0.9,
            "is_floorplan": True,
            "region_assessments": [
                {
                    "region_id": "w1",
                    "kind": "wall",
                    "location": "상부 중앙의 실내 칸막이",
                }
            ],
        },
    )
    item = review.selected_evidence(js)["w1"]
    assert item["place"] in ("거실·침실 사이", "침실·거실 사이")

    from src.agent.session_context import build_session_state_context

    text = build_session_state_context(
        {
            "id": "s",
            "status": "collecting_info",
            "selected_floorplan_asset_id": "a",
            "judgment_schema": js,
        },
        None,
    )
    assert f"고객 화면의 위치 이름: {item['place']}" in text


def test_only_the_asked_ids_are_named() -> None:
    assert set(place_names(_judgment(), {"w1"})) == {"w1"}
    assert place_names({"wall_objects": "broken"}) == {}
    assert place_names(None) == {}


def test_the_card_marks_walls_that_would_end_in_an_expert_check() -> None:
    """고르면 보류될 비내력벽 후보를 카드가 미리 표시한다 — 판정 조건과 같은 벽이다."""

    w1 = next(r for r in _REGIONS if r["region_id"] == "w1")
    assert w1["class_name"] == "wall_nonbearing"
    supplement = {
        "confidence": 0.9,
        "is_floorplan": True,
        "region_assessments": [
            {"region_id": "w1", "kind": "wall", "assessment": "UNCERTAIN"}
        ],
    }

    def marked(sup: dict | None) -> set[str]:
        spec = build_overlay_spec(
            asset_id="a",
            image={"width": 1000, "height": 1000},
            regions=_REGIONS,
            supplement=sup,
        )
        return {
            r["region_id"]
            for r in spec["elements"]["ov"]["props"]["regions"]
            if r.get("needs_expert")
        }

    assert marked(supplement) == {"w1"}
    assert marked(None) == set()
    # 표시된 벽을 고르면 실제로 보류되고, 표시되지 않은 판정은 그대로다.
    js = _judgment(selected_walls=["w1"], vlm_supplement=supplement)
    assert review.expert_check_walls(js) == {"w1"}
    assert review.derive_wall_type(js) is None
    assert (
        review.derive_wall_type(_judgment(selected_walls=["w1"])) == "NON_LOAD_BEARING"
    )


def test_a_reshown_card_gets_the_marks_of_the_current_reading() -> None:
    """옛 카드를 다시 띄울 때 표시를 현재 판독으로 다시 매긴다 — 붙이고, 낡은 표시는 뗀다."""

    from src.agent.tools.segmentation import stamp_expert_hints

    saved = [
        {"region_id": "w1", "class_name": "wall_nonbearing"},
        {"region_id": "w2", "class_name": "wall_unknown", "needs_expert": True},
    ]
    doubt = {
        "region_assessments": [
            {"region_id": "w1", "kind": "wall", "assessment": "LOAD_BEARING"}
        ]
    }
    out = stamp_expert_hints(saved, _judgment(vlm_supplement=doubt))
    assert [r.get("needs_expert") for r in out] == [True, None]
    assert "needs_expert" not in saved[0]  # 저장된 카드는 건드리지 않는다
    cleared = stamp_expert_hints(out, _judgment())
    assert all("needs_expert" not in r for r in cleared)


def test_the_pdf_plan_draws_a_doubted_candidate_as_an_uncertain_wall() -> None:
    from src.services import report_overlay
    from tests.test_report_pdf import _png

    js = _judgment(
        vlm_supplement={
            "region_assessments": [
                {"region_id": "w1", "kind": "wall", "assessment": "UNCERTAIN"}
            ]
        }
    )
    js["wall_objects"] = [w for w in js["wall_objects"] if w["id"] == "w1"]
    js["window_objects"] = []

    def colors(judgment: dict) -> str:
        return report_overlay.build_overlay(
            image_bytes=_png(1000, 1000),
            content_type="image/png",
            judgment_schema=judgment,
            entries=[],
        )["svg"]

    green = report_overlay._tone_stroke("NON_LOAD_BEARING")
    assert green not in colors(js)
    assert green in colors({**js, "vlm_supplement": None})
