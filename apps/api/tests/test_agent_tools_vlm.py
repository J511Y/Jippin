"""AI-002 VLM 문맥 해석 — 파싱/정규화/게이트 테스트 (CMP-DIRECT).

모델 호출(langchain) 없이 순수 로직(_parse_json/_normalize_supplement)과 비활성 게이트를
검증한다. 머지(AI-003)는 test_agent_tools_segmentation 에서 interpret 를 모킹해 검증한다.
"""

from __future__ import annotations

from types import SimpleNamespace

from src.agent.tools import vlm


def test_parse_json_strips_fences_and_noise() -> None:
    assert vlm._parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert vlm._parse_json('앞 텍스트 {"x": 2} 뒤 텍스트') == {"x": 2}
    assert vlm._parse_json("그냥 텍스트") is None
    assert vlm._parse_json([{"text": '{"y": 3}'}]) == {"y": 3}


def test_normalize_hints_keeps_valid_drops_invalid() -> None:
    hints = vlm._normalize_hints(
        {
            "has_sprinkler": True,
            "has_evacuation_space": "yes",  # bool 아님 → None
            "stairwell_count": 2,
            "window_form": "FIXED",
            "fire_zone": False,
            "balcony_attached": False,
            "extra": 1,  # 어휘 밖 → 무시
        }
    )
    assert hints["has_sprinkler"] is True
    assert hints["has_evacuation_space"] is None
    assert hints["stairwell_count"] == 2
    assert hints["window_form"] == "FIXED"
    assert hints["fire_zone"] is False
    assert hints["balcony_attached"] is False
    assert "extra" not in hints


def test_normalize_hints_bad_window_and_count() -> None:
    hints = vlm._normalize_hints({"window_form": "BANANA", "stairwell_count": -1})
    assert hints["window_form"] is None
    assert hints["stairwell_count"] is None


def test_normalize_hints_non_dict() -> None:
    assert vlm._normalize_hints(None) == {}
    assert vlm._normalize_hints("x") == {}


def test_normalize_supplement_filters_invalid() -> None:
    data = {
        "is_floorplan": True,
        "confidence": 0.7,
        "notes": ["관찰1", "", 5, "관찰2"],
        "reclassifications": [
            {
                "object_id": "pred:1",
                "new_label": "wall_reinforced_concrete",
                "reason": "r",
            },
            {"object_id": "pred:99", "new_label": "wall_other"},  # 알 수 없는 id
            {"object_id": "pred:2", "new_label": "BANANA"},  # 어휘 밖 label
        ],
    }
    s = vlm._normalize_supplement(
        data, model="gpt-5.4-mini", valid_ids={"pred:1", "pred:2"}
    )
    assert s["provider"] == "OPENAI"
    assert s["model"] == "gpt-5.4-mini"
    assert s["notes"] == ["관찰1", "관찰2"]  # 빈/비문자 제거
    assert len(s["reclassifications"]) == 1
    assert s["reclassifications"][0]["object_id"] == "pred:1"
    assert s["confidence"] == 0.7
    assert s["is_floorplan"] is True


def test_normalize_supplement_wall_labels_only() -> None:
    # #vlm-wall-only: 교정 라벨은 벽 3종만 — 창/공간으로의 계약 밖 교정(창호가 '확정
    # 비내력벽'으로 선택·평가되는 경로)을 정규화에서 차단한다(Codex P1).
    data = {
        "reclassifications": [
            {"object_id": "pred:1", "new_label": "window"},  # 벽→창 금지
            {"object_id": "pred:1", "new_label": "space_living_room"},  # 벽→공간 금지
            {"object_id": "pred:1", "new_label": "wall_unknown"},  # 벽→벽 허용
        ]
    }
    s = vlm._normalize_supplement(data, model="m", valid_ids={"pred:1"})
    assert [r["new_label"] for r in s["reclassifications"]] == ["wall_unknown"]


def test_normalize_drops_out_of_range_confidence() -> None:
    s = vlm._normalize_supplement(
        {"confidence": 1.5, "notes": [], "reclassifications": []},
        model="m",
        valid_ids=set(),
    )
    assert s["confidence"] is None


def test_is_floorplan_only_explicit_false_rejects() -> None:
    # #explicit-false-only: 명시적 boolean False 만 '평면도 아님'. null/누락/형식오류
    # (불확실)는 True 로 둬, 세그멘테이션이 이미 찾은 유효 도면을 NOT_FLOORPLAN 으로
    # 막지 않는다(bool(None)→False 강등 회귀 방지).
    base = {"notes": [], "reclassifications": []}

    def flag(value: object) -> bool:
        data = dict(base)
        if value is not ...:
            data["is_floorplan"] = value
        return vlm._normalize_supplement(data, model="m", valid_ids=set())[
            "is_floorplan"
        ]

    assert flag(False) is False  # 명시적 거부만 False
    assert flag(True) is True
    assert flag(None) is True  # 불확실 → 통과(과거엔 bool(None)=False 로 오차단)
    assert flag(...) is True  # 키 누락 → 통과
    assert flag("maybe") is True  # 형식오류 → 통과


async def test_interpret_uses_dedicated_vlm_model(monkeypatch) -> None:
    # VLM 은 대화 에이전트(agent_model)와 분리된 vlm_model 로 호출한다(2026-08-19,
    # 기본 gpt-5.6-luna). supplement.model 표기도 실제 호출 모델을 따른다.
    import sys

    captured: dict[str, object] = {}

    class _FakeChat:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

        async def ainvoke(self, messages: object) -> SimpleNamespace:
            return SimpleNamespace(
                content='{"is_floorplan": true, "confidence": 0.9, "notes": [],'
                ' "reclassifications": []}'
            )

    monkeypatch.setitem(
        sys.modules, "langchain_openai", SimpleNamespace(ChatOpenAI=_FakeChat)
    )
    settings = SimpleNamespace(
        vlm_floorplan_enabled=True,
        vlm_model="openai:gpt-5.6-luna",
        agent_model="openai:gpt-5.4-mini",
        openai_api_key="k",
        openai_store_logs=False,
        app_env="test",
        vlm_floorplan_timeout_seconds=5,
    )
    res = await vlm.interpret_floorplan_impl(
        image_url="https://x/y.png",
        regions=[
            {
                "region_id": "pred:1",
                "class_name": "wall_other",
                "polygon": [0, 0, 1, 1, 2, 2],
            }
        ],
        image={"width": 10, "height": 10},
        settings=settings,
    )
    assert captured["model"] == "gpt-5.6-luna"
    assert captured["use_responses_api"] is True
    assert captured["extra_body"] == {"metadata": {"app": "jippin-vlm", "env": "test"}}
    assert res is not None and res["model"] == "gpt-5.6-luna"


async def test_interpret_falls_back_to_agent_model_without_vlm_override(
    monkeypatch,
) -> None:
    # 실제 Settings 기본(vlm_model=None)은 agent_model 로 폴백 — AGENT_MODEL 만 바꾼
    # 롤백도 VLM 에 적용된다. 빈 문자열 compose 주입도 같은 경로다.
    import sys

    captured: dict[str, object] = {}

    class _FakeChat:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

        async def ainvoke(self, messages: object) -> SimpleNamespace:
            return SimpleNamespace(
                content='{"is_floorplan": true, "notes": [], "reclassifications": []}'
            )

    monkeypatch.setitem(
        sys.modules, "langchain_openai", SimpleNamespace(ChatOpenAI=_FakeChat)
    )
    settings = SimpleNamespace(
        vlm_floorplan_enabled=True,
        vlm_model="",  # compose 의 빈 override 경로
        agent_model="openai:gpt-5.4-mini",
        openai_api_key="k",
        openai_store_logs=False,
        app_env="test",
        vlm_floorplan_timeout_seconds=5,
    )
    res = await vlm.interpret_floorplan_impl(
        image_url="https://x/y.png",
        regions=[
            {
                "region_id": "pred:1",
                "class_name": "wall_other",
                "polygon": [0, 0, 1, 1, 2, 2],
            }
        ],
        image={"width": 10, "height": 10},
        settings=settings,
    )
    assert captured["model"] == "gpt-5.4-mini"
    assert res is not None


async def test_interpret_disabled_returns_none() -> None:
    settings = SimpleNamespace(
        vlm_floorplan_enabled=False,
        agent_model="openai:gpt-5.4-mini",
        openai_api_key="k",
        app_env="test",
        vlm_floorplan_timeout_seconds=60,
    )
    res = await vlm.interpret_floorplan_impl(
        image_url="https://x/y.png",
        regions=[
            {
                "region_id": "pred:1",
                "class_name": "wall_other",
                "polygon": [0, 0, 1, 1, 2, 2],
            }
        ],
        image={"width": 10, "height": 10},
        settings=settings,
    )
    assert res is None


async def test_interpret_no_key_returns_none() -> None:
    settings = SimpleNamespace(
        vlm_floorplan_enabled=True,
        agent_model="openai:gpt-5.4-mini",
        openai_api_key=None,  # 키 없음 → degrade
        app_env="test",
        vlm_floorplan_timeout_seconds=60,
    )
    res = await vlm.interpret_floorplan_impl(
        image_url="https://x/y.png",
        regions=[
            {
                "region_id": "pred:1",
                "class_name": "wall_other",
                "polygon": [0, 0, 1, 1, 2, 2],
            }
        ],
        image={"width": 10, "height": 10},
        settings=settings,
    )
    assert res is None


# --- region_assessments (#region-assessments) ------------------------------


def test_normalize_assessments_kind_vocab_and_dedupe() -> None:
    # kind 는 서버가 id 출처로 정하고, kind 별 어휘 밖 assessment 는 UNCERTAIN 으로 강등.
    # 유효 id 밖·중복은 드롭하며 위치가 없는 벽의 판단 보류는 보존한다.
    out = vlm._normalize_assessments(
        [
            {
                "region_id": "pred:3",
                "location": "거실과 침실1 사이",
                "assessment": "non_load_bearing",  # 대소문자 무시
                "reason": "얇은 벽",
            },
            {
                "region_id": "pred:7",
                "location": "거실과 발코니 사이",
                "assessment": "BALCONY_BOUNDARY",
            },
            {
                "region_id": "pred:8",
                "location": "침실2 바깥",
                "assessment": "NON_LOAD_BEARING",  # 창호에 벽 어휘 → UNCERTAIN
            },
            {"region_id": "pred:3", "location": "중복", "assessment": "LOAD_BEARING"},
            {"region_id": "pred:99", "location": "모름", "assessment": "UNCERTAIN"},
            {"region_id": "pred:4", "location": "   ", "assessment": "UNCERTAIN"},
            "garbage",
        ],
        wall_ids={"pred:3", "pred:4"},
        window_ids={"pred:7", "pred:8"},
    )
    assert [a["region_id"] for a in out] == ["pred:3", "pred:7", "pred:8", "pred:4"]
    assert out[0] == {
        "region_id": "pred:3",
        "kind": "wall",
        "location": "거실과 침실1 사이",
        "assessment": "NON_LOAD_BEARING",
        "reason": "얇은 벽",
    }
    assert out[1]["kind"] == "window"
    assert out[1]["assessment"] == "BALCONY_BOUNDARY"
    assert out[1]["reason"] == ""
    assert out[2]["assessment"] == "UNCERTAIN"
    assert out[3]["location"] == vlm.UNKNOWN_LOCATION
    assert out[3]["assessment"] == "UNCERTAIN"


def test_normalize_assessments_non_list() -> None:
    assert vlm._normalize_assessments(None, wall_ids=set(), window_ids=set()) == []
    assert vlm._normalize_assessments("x", wall_ids=set(), window_ids=set()) == []


def test_normalize_supplement_carries_region_assessments() -> None:
    data = {
        "is_floorplan": True,
        "confidence": 0.8,
        "notes": [],
        "reclassifications": [],
        "region_assessments": [
            {
                "region_id": "pred:1",
                "location": "거실과 주방 사이",
                "assessment": "LOAD_BEARING",
                "reason": "두꺼운 해칭",
            },
            {
                "region_id": "pred:7",
                "location": "거실과 발코니 사이",
                "assessment": "EXTERIOR",
                "reason": "x",
            },
        ],
    }
    s = vlm._normalize_supplement(
        data, model="m", valid_ids={"pred:1"}, window_ids={"pred:7"}
    )
    assert [a["assessment"] for a in s["region_assessments"]] == [
        "LOAD_BEARING",
        "EXTERIOR",
    ]
    # window_ids 를 안 넘긴 구 호출 경로도 깨지지 않는다(창호 항목만 드롭).
    s2 = vlm._normalize_supplement(data, model="m", valid_ids={"pred:1"})
    assert [a["region_id"] for a in s2["region_assessments"]] == ["pred:1"]


# --- 최종 id 재매핑 + 저신뢰 판정 (#assessment-remap, #low-conf-gate) --------------


def test_remap_region_assessments_follows_merge_and_clip_provenance() -> None:
    assessments = [
        {
            "region_id": "pred:1",
            "kind": "wall",
            "location": "A",
            "assessment": "UNCERTAIN",
        },
        {
            "region_id": "merged:2",
            "kind": "wall",
            "location": "B",
            "assessment": "LOAD_BEARING",
        },
        {
            "region_id": "pred:7",
            "kind": "window",
            "location": "C",
            "assessment": "EXTERIOR",
        },
        {
            "region_id": "pred:99",
            "kind": "wall",
            "location": "gone",
            "assessment": "UNCERTAIN",
        },
    ]
    regions = [
        {"region_id": "pred:1", "class_name": "wall_nonbearing"},  # 변화 없음
        # 교정 재병합 — 구성원 출처로 대조
        {
            "region_id": "vlm-merged:1",
            "class_name": "wall_reinforced_concrete",
            "member_ids": ["pred:5", "merged:2"],
        },
        # RC 잘라내기 — base id 로 대조
        {"region_id": "pred:7~abc123", "class_name": "window"},
        {"region_id": "pred:8", "class_name": "wall_other"},  # 평가 없음 → 드롭
    ]
    out = vlm.remap_region_assessments(assessments, regions)
    assert [(a["region_id"], a["location"]) for a in out] == [
        ("pred:1", "A"),
        ("vlm-merged:1", "B"),
        ("pred:7~abc123", "C"),
    ]
    assert vlm.remap_region_assessments([], regions) == []


def test_is_low_confidence_threshold() -> None:
    assert vlm.is_low_confidence({"confidence": 0.59}) is True
    assert vlm.is_low_confidence({"confidence": 0.6}) is False
    assert vlm.is_low_confidence({"confidence": None}) is False
    assert vlm.is_low_confidence({"confidence": True}) is False  # bool 은 신뢰도 아님
    assert vlm.is_low_confidence(None) is False


def test_remap_region_assessments_aggregates_conservatively() -> None:
    # 병합 벽의 구성원 의견이 갈리면 첫 일치가 아니라 보수적 합산(내력 > 미확정 > 비내력).
    assessments = [
        {
            "region_id": "pred:1",
            "kind": "wall",
            "location": "A",
            "assessment": "NON_LOAD_BEARING",
            "reason": "r1",
        },
        {
            "region_id": "pred:2",
            "kind": "wall",
            "location": "B",
            "assessment": "LOAD_BEARING",
            "reason": "r2",
        },
        {
            "region_id": "pred:3",
            "kind": "wall",
            "location": "C",
            "assessment": "UNCERTAIN",
            "reason": "",
        },
        {
            "region_id": "w1",
            "kind": "window",
            "location": "W",
            "assessment": "BALCONY_BOUNDARY",
        },
        {
            "region_id": "w2",
            "kind": "window",
            "location": "W2",
            "assessment": "EXTERIOR",
        },
    ]
    regions = [
        {
            "region_id": "vlm-merged:1",
            "class_name": "wall_nonbearing",
            "member_ids": ["pred:1", "pred:2"],
        },
        {
            "region_id": "vlm-merged:2",
            "class_name": "wall_nonbearing",
            "member_ids": ["pred:1", "pred:3"],
        },
        {
            "region_id": "vlm-merged:3",
            "class_name": "window",
            "member_ids": ["w1", "w2"],
        },
    ]
    out = {
        a["region_id"]: a for a in vlm.remap_region_assessments(assessments, regions)
    }
    assert out["vlm-merged:1"]["assessment"] == "LOAD_BEARING"
    assert out["vlm-merged:1"]["location"] == vlm.UNKNOWN_LOCATION
    assert out["vlm-merged:1"]["reason"] == "r1 / r2"
    assert out["vlm-merged:2"]["assessment"] == "UNCERTAIN"
    assert out["vlm-merged:3"]["assessment"] == "EXTERIOR"
    assert out["vlm-merged:3"]["location"] == vlm.UNKNOWN_LOCATION


def test_has_trusted_confidence_requires_valid_number_at_threshold() -> None:
    # 자동 승격은 유효한 숫자 신뢰도가 문턱 이상일 때만 — 누락/None/bool 은 신뢰 불가.
    assert vlm.has_trusted_confidence({"confidence": 0.6}) is True
    assert vlm.has_trusted_confidence({"confidence": 0.59}) is False
    assert vlm.has_trusted_confidence({"confidence": None}) is False
    assert vlm.has_trusted_confidence({}) is False
    assert vlm.has_trusted_confidence({"confidence": True}) is False
    assert vlm.has_trusted_confidence({"confidence": 1.1}) is False
    assert vlm.has_trusted_confidence({"confidence": float("inf")}) is False
    assert vlm.has_trusted_confidence(None) is False


def test_missing_room_names_do_not_erase_conflicts_or_promote_windows() -> None:
    from src.agent.review import derive_wall_type, vlm_window_boundary

    output = vlm._normalize_supplement(
        {
            "confidence": True,
            "region_assessments": [
                {"region_id": "w", "assessment": "LOAD_BEARING"},
                {
                    "region_id": "p",
                    "location": vlm.UNKNOWN_LOCATION,
                    "assessment": "BALCONY_BOUNDARY",
                },
            ],
        },
        model="test",
        valid_ids={"w"},
        window_ids={"p"},
    )
    assert output["confidence"] is None
    assert output["region_assessments"][0]["assessment"] == "LOAD_BEARING"
    js = {
        "wall_objects": [{"id": "w", "wall_type": "NON_LOAD_BEARING"}],
        "selected_walls": ["w"],
        "selected_windows": ["p"],
        "vlm_supplement": {**output, "confidence": 0.95},
    }
    assert derive_wall_type(js) is None
    assert vlm_window_boundary(js) is None
    warning = vlm._normalize_assessments(
        [{"region_id": "p", "assessment": "exterior"}],
        wall_ids=set(),
        window_ids={"p"},
    )
    assert warning[0]["assessment"] == "EXTERIOR"
