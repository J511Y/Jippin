"""세션 상태 스냅샷 빌더 테스트 — CMP-DIRECT.

build_session_state_context 가 '이미 확보된 사실'만 한국어 블록으로 정리하는지
(선택/도면/주소/판단값), 빈 세션엔 None 인지 검증한다.
"""

from __future__ import annotations

import pytest

from src.agent.session_context import build_session_state_context


def test_none_when_empty() -> None:
    assert build_session_state_context(None, None) is None
    assert build_session_state_context({"judgment_schema": {}}, None) is None


def test_consultation_offer_is_not_a_receipt() -> None:
    session = {"completion_decision": "HOLD_OR_HANDOFF"}
    ctx = build_session_state_context(session, None)
    assert ctx and "접수 여부를 알 수 없음" in ctx and "접수된 기록" not in ctx

    ctx = build_session_state_context({**session, "status": "handoff"}, None)
    assert ctx and "접수된 기록" in ctx and "알 수 없음" not in ctx
    assert "HOLD_OR_HANDOFF" not in ctx


def test_includes_address_and_floor() -> None:
    ctx = build_session_state_context(
        {"judgment_schema": {}},
        {
            "road_address": "서울 강서구 양천로 400-12",
            "apartment_name": "더리브골드타워",
            "unit_ho": "612호",
            "floor_no": 6,
        },
    )
    assert ctx is not None
    assert "확정 주소" in ctx and "양천로 400-12" in ctx and "612호" in ctx
    assert "층수 6" in ctx
    assert "다시 묻지" in ctx


@pytest.mark.parametrize(
    "extra,known,needed",
    [
        ({}, "", "동, 호수 또는 라인"),
        ({"building_dong": "106동"}, "106동", "호수 또는 라인"),
        ({"building_identity": {"unit_line": "4"}}, "04라인", "동"),
        ({"unit_ho": "1504호"}, "1504호 04라인", "동"),
        (
            {
                "building_dong": "106",
                "unit_ho": "104호",
                "building_identity": {"unit_line": "01"},
            },
            "106동 104호 04라인",
            "",
        ),
        (
            {"building_dong": "제0106동", "building_identity": {"unit_line": "4라인"}},
            "106동 04라인",
            "정확한 호수",
        ),
        (
            {"building_dong": "A", "building_identity": {"unit_line": "12"}},
            "A동 12라인",
            "정확한 호수",
        ),
        (
            {
                "building_dong": "A동",
                "unit_ho": "04",
                "building_identity": {"unit_line": "04"},
            },
            "A동",
            "호수 또는 라인",
        ),
    ],
)
def test_session_names_confirmed_units_and_asks_only_for_missing_fields(
    extra, known, needed
):
    ctx = build_session_state_context({}, {"road_address": "예시로 106", **extra})
    assert ctx and "확정 주소: «예시로 106»" in ctx
    if known:
        assert f"확인한 세대 정보 «{known}»" in ctx
    else:
        assert "확인한 세대 정보" not in ctx
    assert "라인만 확인됨" not in ctx and "01라인" not in ctx
    if needed == "정확한 호수":
        assert "도면 조회 가능" in ctx and "정확한 호수 필요" in ctx
        assert "호수를 추측하지 말 것" in ctx and "도면 조회 전" not in ctx
    elif needed:
        assert f"더 필요한 정보는 {needed}." in ctx and "도면 조회 가능" not in ctx
    else:
        assert "도면 조회 전" not in ctx and "정확한 호수 필요" not in ctx


def test_jibun_line_allows_search_but_needs_both_road_and_unit_for_register():
    addr = {
        "jibun_address": "예시동 106",
        "building_dong": "101동",
        "building_identity": {"unit_line": "03"},
    }
    ctx = build_session_state_context({}, addr)
    assert ctx and "101동 03라인" in ctx and "도로명주소와 정확한 호수 필요" in ctx
    ctx = build_session_state_context({}, {**addr, "unit_ho": "502"})
    assert (
        ctx
        and "101동 502호 02라인" in ctx
        and "도로명주소 필요" in ctx
        and "03라인" not in ctx
    )


@pytest.mark.parametrize("status", ["starting", "querying", "needs_input", "failed"])
def test_bound_job_gives_action_without_revealing_id_or_reusing_an_old_address(status):
    from src.services.report_content import address_fingerprint

    addr = {"road_address": "테스트로 1", "building_dong": "106", "unit_ho": "1504"}
    job = "00000000-0000-0000-0000-000000000001"
    req = {"status": status, "address_fingerprint": address_fingerprint(addr)}
    if status != "starting":
        req["home_check_id"] = job
    session = {"judgment_schema": {"register_request": req}}
    ctx = build_session_state_context(session, addr)
    assert ctx and job not in ctx and "리포트 보류" in ctx
    if status in ("starting", "querying"):
        assert "대장 조회 진행 중" in ctx and "대장 도구를 호출하지 말 것" in ctx
        assert "다시 조회" not in ctx
    else:
        assert "대장 확인 미완료" in ctx and "다시 조회" in ctx
    ctx = build_session_state_context(session, {**addr, "unit_ho": "1505"})
    assert ctx and "대장 조회 진행 중" not in ctx and "대장 확인 미완료" not in ctx


def test_fee_uses_issued_building_only_and_marks_unknowns_separately():
    from src.services.report_content import address_fingerprint

    address = {"road_address": "테스트로 1", "building_dong": "101", "unit_ho": "1203"}
    request = {
        "home_check_id": "00000000-0000-0000-0000-000000000001",
        "address_fingerprint": address_fingerprint(address),
        "status": "completed",
    }
    for count, text in [
        (119, "165,000원"),
        (120, "220,000원"),
        (300, "별도 견적"),
        (None, "별도 견적"),
    ]:
        session = {
            "judgment_schema": {
                "register_request": request,
                "register_supplement": {
                    **request,
                    "household_source": "issued_heading_pdf",
                    "dong_households": count,
                },
            }
        }
        ctx = build_session_state_context(session, address)
        assert ctx and text in ctx and "전유부 미확인" in ctx
        assert "위반 표시 False" not in ctx


def test_floorplan_analyzed_counts_and_priority() -> None:
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [
                {"id": "pred:1", "wall_type": "NON_LOAD_BEARING"},
                {"id": "pred:2", "wall_type": "NON_LOAD_BEARING"},
                {"id": "pred:3", "wall_type": "LOAD_BEARING"},
            ]
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "비내력벽 후보 2곳" in ctx and "내력벽 후보 1곳" in ctx
    # 도면 우선 + 재요청 금지 지침.
    assert "도면을 다시" in ctx and "도면 기준으로 진행" in ctx


def test_floorplan_unknown_wall_counts_and_guidance() -> None:
    # 미확정 벽(UNKNOWN)은 스냅샷에 별도 카운트 + 단정 금지 지침으로 노출된다.
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [
                {"id": "pred:1", "wall_type": "NON_LOAD_BEARING"},
                {"id": "pred:2", "wall_type": "UNKNOWN"},
            ]
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "미확정 벽 1곳" in ctx
    assert "단정하지 말고" in ctx


def test_selected_unknown_wall_flags_confirmation() -> None:
    # 선택에 UNKNOWN 이 섞이면 '모두 비내력벽 후보' 대신 확인 필요 노트가 붙는다.
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [
                {"id": "pred:5", "wall_type": "NON_LOAD_BEARING"},
                {"id": "pred:9", "wall_type": "UNKNOWN"},
            ],
            "selected_walls": ["pred:5", "pred:9"],
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "모두 비내력벽 후보" not in ctx
    assert "미확정 벽 포함" in ctx and "단정 금지" in ctx


def test_selected_walls_surface_to_agent() -> None:
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [
                {"id": "pred:5", "wall_type": "NON_LOAD_BEARING"},
                {"id": "pred:9", "wall_type": "NON_LOAD_BEARING"},
            ],
            "selected_walls": ["pred:5", "pred:9"],
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "직접 선택한 벽: 2곳" in ctx
    assert "pred:5" in ctx and "pred:9" in ctx
    assert "모두 비내력벽 후보" in ctx
    assert "선택을 모른다고 하지 말 것" in ctx


def test_selected_windows_surface_with_boundary_delegation() -> None:
    # 창호 선택은 개수·region_id 와 함께 경계 판단(window_demolition_boundary) 위임
    # 지침을 싣는다 — 에이전트가 외기/발코니-실 경계를 판단해 룰 평가로 넘기게.
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [{"id": "pred:1", "wall_type": "NON_LOAD_BEARING"}],
            "window_objects": [{"id": "pred:7"}, {"id": "pred:8"}],
            "selected_windows": ["pred:7"],
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "창호 2곳" in ctx  # 분석된 창호 수가 평면도 라인에 실린다
    assert "직접 선택한 창호: 1곳" in ctx
    assert "pred:7" in ctx
    assert "전문가 확인 필요" in ctx


def test_floorplan_no_candidates_requests_reupload() -> None:
    # #floorplan-reupload-exception: 분석은 끝났지만(wall_objects 키 존재) 벽·창호 후보가
    # 0 이면 '분석 진행/대기'가 아니라 재업로드 예외 안내를 준다 — 운영에서 벽이 하나도
    # 안 잡힌 도면(wall_objects=[]) 이 "다시 요청 금지"로 굳어 사용자가 갇히던 케이스.
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [],
            "space_objects": [{"id": "pred:25", "type": "ETC"}],
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "emit_floorplan_request" in ctx
    assert "다른" in ctx and "평면도" in ctx
    assert "분석 진행/대기" not in ctx
    assert "검토를 이어갈 수 없다" in ctx
    # 재요청 카드의 reason 에 "예시처럼 단위세대 평면도를" 담도록 안내한다 — 부동산 앱의
    # 간이 평면도를 올려 벽이 안 잡히던 운영 케이스(2a79ab4b·bd6a0163).
    assert "단위세대 평면도" in ctx
    assert "reason" in ctx


def test_floorplan_windows_only_still_reviewable() -> None:
    # 벽 후보 0 이어도 창호가 있으면 창호 철거 검토는 가능 — 재업로드 예외가 아니라
    # 분석 완료 카운트로 안내한다.
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [],
            "window_objects": [{"id": "win:1"}],
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "창호 1곳" in ctx
    assert "창호만 선택 가능" in ctx
    assert "벽 철거 문의에 창호 선택을 권하지" in ctx
    assert "emit_floorplan_request" not in ctx


def test_work_plan_bearing_only_does_not_ask_for_selection_or_an_upload() -> None:
    ctx = build_session_state_context(
        {
            "work_attached": True,
            "selected_floorplan_asset_id": "asset-1",
            "judgment_schema": {
                "wall_objects": [{"id": "rc", "wall_type": "LOAD_BEARING"}],
                "window_objects": [],
            },
        },
        None,
    )
    assert ctx and "선택 가능한 대상 없음" in ctx
    assert "전문가 확인" in ctx and "선택·재첨부 요청과 리포트 생성을 보류" in ctx
    assert "위치 선택은 가능" not in ctx and "emit_floorplan_request" not in ctx


def test_floorplan_attached_without_analysis_stays_pending() -> None:
    # 분석 전(wall_objects 키 자체가 없음)엔 종전대로 '분석 진행/대기' + 재요청 금지.
    session = {"selected_floorplan_asset_id": "asset-1", "judgment_schema": {}}
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "분석 진행/대기" in ctx
    assert "emit_floorplan_request" not in ctx


def test_known_judgment_values_listed() -> None:
    session = {
        "judgment_schema": {
            "judgment_values": {
                "floor_count": 6,
                "has_sprinkler": None,
                "stairwell_count": 2,
            }
        }
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "이미 수집된 판단값" in ctx
    assert "floor_count" in ctx and "stairwell_count" in ctx
    # None 값은 제외.
    assert "has_sprinkler" not in ctx


# --- region_assessments 반영 (#region-assessments) --------------------------


def _vlm(assessments: list[dict]) -> dict:
    return {
        "provider": "OPENAI",
        "model": "m",
        "notes": [],
        "reclassifications": [],
        "confidence": 0.9,
        "region_assessments": assessments,
    }


def test_selected_walls_carry_location_and_vlm_opinion() -> None:
    # 선택 벽마다 분석 분류 + VLM 위치/의견/근거가 한 줄씩 실리고, 되풀이 금지 규칙이 붙는다.
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [
                {"id": "pred:5", "wall_type": "NON_LOAD_BEARING"},
                {"id": "pred:9", "wall_type": "NON_LOAD_BEARING"},
            ],
            "selected_walls": ["pred:5", "pred:9"],
            "vlm_supplement": _vlm(
                [
                    {
                        "region_id": "pred:5",
                        "kind": "wall",
                        "location": "거실과 침실1 사이",
                        "assessment": "NON_LOAD_BEARING",
                        "reason": "얇은 단선 벽체",
                    }
                ]
            ),
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "pred:5 — 분석 분류: 비내력벽 후보 / VLM 위치: «거실과 침실1 사이»" in ctx
    assert "VLM 의견: 비내력 추정" in ctx and "근거: «얇은 단선 벽체»" in ctx
    assert "pred:9 — 분석 분류: 비내력벽 후보 / VLM 위치/의견: 없음" in ctx
    assert "되풀이하지 말고" in ctx
    assert "두 근거가 일치하면" in ctx


def test_selected_wall_conflict_between_segmentation_and_vlm_is_flagged() -> None:
    # 분류는 비내력 후보인데 VLM 이 내력/미확정으로 보면 '어긋남' 지침이 붙는다(단정 금지).
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [{"id": "pred:5", "wall_type": "NON_LOAD_BEARING"}],
            "selected_walls": ["pred:5"],
            "vlm_supplement": _vlm(
                [
                    {
                        "region_id": "pred:5",
                        "kind": "wall",
                        "location": "PS 옆 짧은 벽",
                        "assessment": "LOAD_BEARING",
                        "reason": "두꺼운 해칭",
                    }
                ]
            ),
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "VLM 의견: 내력 추정(주의)" in ctx
    assert "어긋나는 벽이 있다" in ctx


def test_analyzed_floorplan_lists_region_locations_for_orientation() -> None:
    # 선택 전에도 어느 영역이 어디인지 안내할 수 있게 선택 가능 영역의 위치를 나열한다.
    # 내력벽(선택 불가)은 제외, 창호는 경계 판정 라벨과 함께.
    session = {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [
                {"id": "pred:1", "wall_type": "NON_LOAD_BEARING"},
                {"id": "pred:2", "wall_type": "LOAD_BEARING"},
            ],
            "window_objects": [{"id": "pred:7"}],
            "vlm_supplement": _vlm(
                [
                    {
                        "region_id": "pred:1",
                        "kind": "wall",
                        "location": "거실과 침실1 사이",
                        "assessment": "NON_LOAD_BEARING",
                    },
                    {
                        "region_id": "pred:2",
                        "kind": "wall",
                        "location": "외곽 벽",
                        "assessment": "LOAD_BEARING",
                    },
                    {
                        "region_id": "pred:7",
                        "kind": "window",
                        "location": "거실과 발코니 사이",
                        "assessment": "BALCONY_BOUNDARY",
                    },
                ]
            ),
        },
    }
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "선택 가능한 영역의 도면상 위치" in ctx
    assert "pred:1=«거실과 침실1 사이»(비내력벽 후보)" in ctx
    assert "pred:7=«거실과 발코니 사이»(창호, 발코니-실내 사이 경계 창(분합창))" in ctx
    assert "pred:2=" not in ctx


def _window_session(assessments: dict[str, str]) -> dict:
    return {
        "selected_floorplan_asset_id": "asset-1",
        "judgment_schema": {
            "wall_objects": [],
            "window_objects": [{"id": "pred:7"}, {"id": "pred:8"}],
            "selected_windows": ["pred:7", "pred:8"],
            "vlm_supplement": _vlm(
                [
                    {
                        "region_id": rid,
                        "kind": "window",
                        "location": f"{rid} 위치",
                        "assessment": a,
                    }
                    for rid, a in assessments.items()
                ]
            ),
        },
    }


def test_selected_windows_all_boundary_skips_question() -> None:
    ctx = build_session_state_context(
        _window_session({"pred:7": "BALCONY_BOUNDARY", "pred:8": "BALCONY_BOUNDARY"}),
        None,
    )
    assert ctx is not None
    assert "다시 묻지 말고" in ctx
    assert "고객이 위치를 확인" in ctx
    assert "pred:7 — 분석 분류: 창호 / VLM 위치: «pred:7 위치»" in ctx


def test_selected_windows_exterior_warns_and_offers_reshow() -> None:
    ctx = build_session_state_context(
        _window_session({"pred:7": "EXTERIOR", "pred:8": "BALCONY_BOUNDARY"}), None
    )
    assert ctx is not None
    assert "외기와 직접 닿는 바깥 창" in ctx
    assert "show_floorplan_overlay" in ctx


def test_selected_windows_uncertain_asks_only_that_window() -> None:
    ctx = build_session_state_context(
        _window_session({"pred:7": "BALCONY_BOUNDARY", "pred:8": "UNCERTAIN"}), None
    )
    assert ctx is not None
    assert "고객이 위치를 확인하기 전까지 판단 보류" in ctx


def test_selected_windows_low_confidence_asks_user() -> None:
    # 저신뢰 분석이면 VLM 경계 판정이 있어도 자동 반영되지 않으므로 사용자에게 확인한다.
    session = _window_session(
        {"pred:7": "BALCONY_BOUNDARY", "pred:8": "BALCONY_BOUNDARY"}
    )
    session["judgment_schema"]["vlm_supplement"]["confidence"] = 0.3
    ctx = build_session_state_context(session, None)
    assert ctx is not None
    assert "분석 신뢰도가 낮아" in ctx
    assert "BALCONY_BOUNDARY 를 자동 반영" not in ctx
    assert "pred:7 위치" not in ctx and "발코니-실내 사이" not in ctx


def _work_selection() -> dict:
    from src.agent.tools.segmentation import build_judgment_objects

    # 좌우로 긴 벽의 경계 상자 중점은 가운데지만 실제 카드의 꼭짓점 평균은 왼쪽이다.
    walls, spaces, windows = build_judgment_objects(
        [
            {
                "region_id": "w1",
                "class_name": "wall_nonbearing",
                "polygon": [60, 25, 750, 25, 60, 75],
            },
            {
                "region_id": "w2",
                "class_name": "wall_other",
                "polygon": [550, 255, 650, 255, 650, 375],
            },
            {
                "region_id": "p1",
                "class_name": "window",
                "polygon": [1070, 524, 1200, 524, 1200, 600, 1070, 600],
            },
        ]
    )
    return {
        "selected_floorplan_asset_id": "active-asset",
        "work_attached": True,
        "work_plan_size": (1200, 600),
        "judgment_schema": {
            "wall_objects": walls,
            "space_objects": spaces,
            "window_objects": windows,
            "selected_walls": ["w1"],
            "selected_windows": ["p1"],
        },
    }


def test_selected_pins_follow_the_card_without_room_masks() -> None:
    session = _work_selection()
    assert not session["judgment_schema"]["space_objects"]
    ctx = build_session_state_context(session, None)
    assert ctx and ctx.count("선택 핀") == 2
    assert "w1 — 분석 분류: 비내력벽 후보 / 선택 핀(도면 전체 기준): 왼쪽 위" in ctx
    assert "p1 — 분석 분류: 창호 / 선택 핀(도면 전체 기준): 오른쪽 아래" in ctx
    assert "중앙" not in ctx and "w2" not in ctx and "1070" not in ctx
    assert "전문가 확인 필요" in ctx
    session["judgment_schema"]["selected_walls"] = ["w2"]
    ctx = build_session_state_context(session, None)
    assert ctx and "미확정 벽 / 선택 핀(도면 전체 기준): 중앙" in ctx
    assert "왼쪽 위" not in ctx and "단정 금지" in ctx


@pytest.mark.parametrize("confidence", [None, 0.2, True, 0.9])
def test_pin_never_promotes_a_weak_observation_or_hides_a_conflict(confidence) -> None:
    session = _work_selection()
    session["judgment_schema"]["vlm_supplement"] = {
        **_vlm(
            [
                {
                    "region_id": "w1",
                    "kind": "wall",
                    "location": "주방 옆",
                    "reason": "해칭",
                    "assessment": "LOAD_BEARING",
                }
            ]
        ),
        "notes": ["방 전체 관찰"],
        "confidence": confidence,
    }
    ctx = build_session_state_context(session, None)
    assert ctx and "어긋나는 벽이 있다" in ctx
    assert "오른쪽 아래" in ctx
    if confidence == 0.9:
        assert "VLM 위치: «주방 옆»" in ctx and "왼쪽 위" not in ctx
        assert "«방 전체 관찰»" in ctx and "내력 추정(주의)" in ctx
    else:
        assert "왼쪽 위" in ctx and "전문가 확인" in ctx
        assert all(value not in ctx for value in ("주방 옆", "해칭", "방 전체 관찰"))


@pytest.mark.parametrize(
    "changes",
    [
        {"work_attached": False},
        {"selected_floorplan_asset_id": None},
        {"floorplan_needs_refresh": True},
        {"work_plan_size": None},
        {"work_plan_size": (1200, 0)},
        {"work_plan_size": (1200,)},
        {"work_plan_size": (1200, True)},
        {"work_plan_size": ("1200", 600)},
    ],
)
def test_pins_require_an_active_work_image_and_its_dimensions(changes) -> None:
    ctx = build_session_state_context({**_work_selection(), **changes}, None)
    assert ctx and "선택 핀" not in ctx


@pytest.mark.parametrize(
    "bad",
    [
        [],
        None,
        ["wrong"],
        [(0, 0), (50, 50)],
        [(0, 0), (20, 20), (40, 40)],
        [(0, 0), (1, 0), (1, 1)],
        [(10, 50), (100, 50), (1201, 55)],
        [(10, 50), (100, 50), (70, -1)],
        [(10, 50), (100, 50), (True, 70)],
        [(10, 50), (100, 50), ("40", 70)],
        [(10, 50), (100, 50), (float("nan"), 70)],
        [(10, 50), (100, 50), (40, float("inf"))],
    ],
)
def test_invalid_geometry_skips_only_the_affected_pin(bad) -> None:
    session = _work_selection()
    if bad and isinstance(bad[0], tuple):
        bad = [{"x": x, "y": y} for x, y in bad]
    session["judgment_schema"]["wall_objects"][0]["coords"] = bad
    ctx = build_session_state_context(session, None)
    assert ctx and ctx.count("선택 핀") == 1 and "오른쪽 아래" in ctx


def test_stale_mixed_and_unselectable_ids_have_no_pin() -> None:
    session = _work_selection()
    j = session["judgment_schema"]
    j["selected_walls"] = ["missing", "w1", "w2", "p1"]
    j["wall_objects"][0]["wall_type"] = "LOAD_BEARING"
    j["window_objects"].append({**j["window_objects"][0], "id": "w2"})
    j["vlm_supplement"] = _vlm(
        [{"region_id": "w2", "kind": "wall", "location": "현관"}]
    )
    ctx = build_session_state_context(session, None)
    assert ctx and "선택 핀" not in ctx and "현관" not in ctx


def test_merged_wall_has_no_arbitrary_room_name_but_retains_warning() -> None:
    from src.agent.tools.vlm import remap_region_assessments

    session = _work_selection()
    parts = [
        {
            "region_id": "a",
            "kind": "wall",
            "location": "주방",
            "assessment": "NON_LOAD_BEARING",
            "reason": "주방 옆",
        },
        {
            "region_id": "b",
            "kind": "wall",
            "location": "현관",
            "assessment": "LOAD_BEARING",
            "reason": "현관 옆",
        },
    ]
    merged = remap_region_assessments(
        parts, [{"region_id": "w1", "member_ids": ["a", "b"]}]
    )
    session["judgment_schema"]["vlm_supplement"] = _vlm(merged)
    ctx = build_session_state_context(session, None)
    assert ctx and "주방" not in ctx and "현관" not in ctx
    assert "왼쪽 위" in ctx and "어긋나는 벽이 있다" in ctx
    assert "내력 추정(주의)" in ctx
