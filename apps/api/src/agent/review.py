"""Pre-report checks backed by saved selections, the issued register and resident choices."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from ..services import report_content, rule_engine, unit_address
from ..services.floorplan_regions import distinct_regions
from ..services.session_register import current_request


def derive_wall_type(judgment_schema: dict[str, Any]) -> str | None:
    """selected_walls + wall_objects 에서 철거 대상 벽 종류를 유도한다.

    사용자가 고른 벽 중 하나라도 내력벽 후보면 보수적으로 LOAD_BEARING(→DENY),
    전부 비내력벽 후보면 NON_LOAD_BEARING. 선택이 없거나 매핑 불가면 None(HOLD 가 묻는다).

    **VLM 영역별 의견과의 충돌**(#region-assessments, Codex P1): 세그멘테이션은 비내력
    후보라 해도 VLM 이 같은 벽을 내력 추정/판단 어려움으로 봤다면 두 근거가 갈린 것이다.
    이때 비내력으로 확정해 ALLOW/WARN 을 영속하면 안 되므로 None(→HOLD, 추가 확인)으로
    강등한다 — 세션 상태 블록이 에이전트에게 주는 '단정 금지' 안내와 룰 판정을 일치시킨다.
    """
    selected = judgment_schema.get("selected_walls")
    walls = judgment_schema.get("wall_objects")
    if not isinstance(selected, list) or not selected or not isinstance(walls, list):
        return None
    by_id = {w.get("id"): w.get("wall_type") for w in walls if isinstance(w, dict)}
    ids = [s for s in selected if isinstance(s, str)]
    types = [by_id.get(s) for s in ids]
    if any(t == "LOAD_BEARING" for t in types):
        return "LOAD_BEARING"
    if types and all(t == "NON_LOAD_BEARING" for t in types):
        if expert_check_walls(judgment_schema) & set(ids):
            return None
        return "NON_LOAD_BEARING"
    return None


def windows_hold_reason(judgment_schema: dict[str, Any]) -> str | None:
    """벽을 빼고 창호만 남겨도 도면 판독 때문에 보류되는 이유(없으면 None).

    ``form`` 이 대장 단계 뒤에 보는 조건과 같다. 대화 안내가 '창호만 다시 제출하면 결과가
    나온다'고 약속하기 전에 확인한다.
    """
    from .tools.vlm import has_trusted_confidence

    vlm = judgment_schema.get("vlm_supplement")
    if not has_trusted_confidence(vlm):
        return "도면만으로 위치를 구분하기 어려워 전문가 확인이 필요해요."
    if ((vlm or {}).get("judgment_hints") or {}).get("fire_zone") is True:
        return "방화구획에 해당하는지 전문가 확인이 필요해요."
    return None


def expert_check_walls(judgment_schema: dict[str, Any]) -> set[str]:
    """비내력벽 후보 가운데 도면 판독이 달리 봐서, 고르면 전문가 확인으로 보류될 벽의 id.

    ``derive_wall_type`` 이 None 으로 강등하는 조건과 같은 판정이다 — 고르기 화면이 이
    벽들을 고르기 **전에** 구분해 보여 주는 데 쓴다(#hold-hint). 판정 기준은 바꾸지 않는다.
    """

    walls = judgment_schema.get("wall_objects")
    if not isinstance(walls, list):
        return set()
    opinions = _region_assessments_by_id(judgment_schema)
    return {
        w["id"]
        for w in walls
        if isinstance(w, dict)
        and isinstance(w.get("id"), str)
        and w.get("wall_type") == "NON_LOAD_BEARING"
        and opinions.get(w["id"]) in ("LOAD_BEARING", "UNCERTAIN")
    }


def held_walls(judgment_schema: dict[str, Any]) -> list[tuple[str, str]]:
    """선택한 벽 가운데 자동 검토를 보류시키는 벽과 그 이유(생활어) 목록.

    ``derive_wall_type`` 이 NON_LOAD_BEARING 을 내지 못하는 원인을 벽 단위로 풀어 쓴
    것이다 — 어느 벽 때문에 보류인지 화면과 에이전트가 짚어 말할 수 있게 한다.
    """

    selected = judgment_schema.get("selected_walls")
    walls = judgment_schema.get("wall_objects")
    if not isinstance(selected, list) or not isinstance(walls, list):
        return []
    by_id = {w.get("id"): w.get("wall_type") for w in walls if isinstance(w, dict)}
    opinions = _region_assessments_by_id(judgment_schema)
    held: list[tuple[str, str]] = []
    for rid in selected:
        if not isinstance(rid, str):
            continue
        kind = by_id.get(rid)
        if kind == "LOAD_BEARING":
            held.append((rid, "내력벽 후보예요"))
        elif kind != "NON_LOAD_BEARING":
            held.append((rid, "도면만으로 구조를 가리기 어려운 미확정 벽이에요"))
        elif opinions.get(rid) in ("LOAD_BEARING", "UNCERTAIN"):
            held.append((rid, "분석 분류와 도면 판독이 서로 달라요"))
    return held


def _region_assessments_by_id(judgment_schema: dict[str, Any]) -> dict[str, str]:
    """vlm_supplement.region_assessments → {region_id: assessment}."""

    supplement = judgment_schema.get("vlm_supplement")
    items = (
        supplement.get("region_assessments") if isinstance(supplement, dict) else None
    )
    if not isinstance(items, list):
        return {}
    return {
        a["region_id"]: str(a.get("assessment") or "")
        for a in items
        if isinstance(a, dict) and isinstance(a.get("region_id"), str)
    }


def vlm_window_boundary(judgment_schema: dict[str, Any]) -> str | None:
    """선택 창호의 VLM 경계 판정(region_assessments)에서 window_demolition_boundary 를
    유도한다(#region-assessments → 룰 자동 보강).

    - 선택 창호 중 하나라도 EXTERIOR 면 EXTERIOR(보수적 — 그 창은 철거 불가, DENY).
    - 전부 BALCONY_BOUNDARY 면 BALCONY_BOUNDARY(발코니 확장 경로).
    - 그 외(UNCERTAIN/평가 없음 포함)면 None — 룰엔진이 HOLD 로 재확인을 요구하고,
      에이전트는 확정되지 않은 창에 대해서만 사용자에게 묻는다.
    - VLM 전체 신뢰도가 **유효한 숫자로 문턱 이상**일 때만 승격한다 — 저신뢰는 물론
      신뢰도가 누락/비정상(None)이어도 None 으로 두어, 측정되지 않은 추측이 HOLD 를
      우회해 확정 판정/오거부가 되지 않게(#low-conf-gate, Codex P1).
    """

    from .tools.vlm import has_trusted_confidence

    selected = judgment_schema.get("selected_windows")
    if not isinstance(selected, list) or not selected:
        return None
    supplement = judgment_schema.get("vlm_supplement")
    if not has_trusted_confidence(supplement if isinstance(supplement, dict) else None):
        return None
    by_id = _region_assessments_by_id(judgment_schema)
    if not by_id:
        return None
    verdicts = [by_id.get(rid) for rid in selected if isinstance(rid, str)]
    if any(v == "EXTERIOR" for v in verdicts):
        return "EXTERIOR"
    if verdicts and all(v == "BALCONY_BOUNDARY" for v in verdicts):
        return "BALCONY_BOUNDARY"
    return None


_EVIDENCE_KEYS = (
    "wall_objects",
    "window_objects",
    "selected_walls",
    "selected_windows",
    "vlm_supplement",
    "register_request",
    "register_supplement",
)
_PARAMS = rule_engine.BASELINE_RULESET.parameters
#: 세대 층으로 받는 최댓값. 국내 주거용 건물의 최고층(80층대)보다 조금 넉넉하게 잡는다.
#: 99·200 같은 입력을 그대로 받으면 고층 전용 질문이 잘못 열린다.
MAX_UNIT_FLOOR = 90
FLOOR_RANGE_MESSAGE = (
    f"층수는 1부터 {MAX_UNIT_FLOOR} 사이 숫자로 입력해 주세요. 지하층이거나 층을 "
    "모르면 ‘잘 모르겠어요’를 골라 주세요."
)
#: 고객이 대장 없이 진행했을 때 판정과 함께 남기는 확인 사항(리포트·PDF·결과 카드 공통).
REGISTER_UNCHECKED_NOTE = (
    "건축물대장을 확인하지 않았어요. 위반건축물 표시와 이 세대의 행위허가·사용검사 "
    "이력을 공사 전에 확인해 주세요."
)
# Unknown answers to these are never facts: the rule engine fills its conservative
# defaults and lists them to confirm. An unknown scope is reviewed as an expansion.
_CONSERVATIVE_QUESTIONS = {"scope", "floor", "sprinkler", "window", "stairs", "escape"}


def _unconfirmed_label(value: str) -> str | None:
    if value == "_unsure":
        return "잘 모르겠어요"
    if value == "_skip":
        return "건너뜀"
    if value.startswith("note:"):
        note = value[5:]
        if note and len(note) <= 160 and note == note.strip() and note.isprintable():
            return note
    return None


def evidence(js: dict[str, Any]) -> dict[str, Any]:
    return {key: js.get(key) for key in _EVIDENCE_KEYS}


def selected_evidence(js: dict[str, Any]) -> dict[str, dict[str, Any]]:
    from .tools.vlm import UNKNOWN_LOCATION, has_trusted_confidence

    supplement = js.get("vlm_supplement")
    opinions = (
        supplement.get("region_assessments")
        if has_trusted_confidence(supplement)
        else []
    )
    result = {}
    from .places import place_names

    picked = {
        s
        for kind in ("wall", "window")
        if _valid_ids(js, kind)
        for s in js.get(f"selected_{kind}s") or []
        if isinstance(s, str)
    }
    places = place_names(js, picked) if picked else {}
    for kind in ("wall", "window"):
        if not _valid_ids(js, kind):
            continue
        selected = js.get(f"selected_{kind}s") or []
        for obj in js.get(f"{kind}_objects") or []:
            if not isinstance(obj, dict) or obj.get("id") not in selected:
                continue
            key = obj["id"]
            item = {}
            score = obj.get("confidence")
            # Older snapshots use zero when no score was measured. A classification
            # corrected by the VLM cannot inherit the original class score.
            if (
                obj.get("source_engine") == "MASK2FORMER"
                and type(score) in (float, int)
                and 0 < score <= 1
            ):
                item["model_score"] = score
            locations = {
                a["location"].strip()
                for a in opinions or []
                if isinstance(a, dict)
                and a.get("region_id") == key
                and isinstance(a.get("location"), str)
                and a["location"].strip()
                and a["location"].strip() != UNKNOWN_LOCATION
            }
            if len(locations) == 1:
                item["model_location"] = locations.pop()[:120]
            # 고를 때 목록에 보였던 이름. 화면은 이것을 먼저 쓴다(#place-name-one-source).
            if key in places:
                item["place"] = places[key]
            if item:
                result[key] = item
    return result


def unit_floor(detail: dict[str, Any]) -> int | None:
    # Do not infer a floor from the unit number or 지상 N층 of the entire building.
    match = re.fullmatch(
        r"(?:지상\s*)?제?\s*([1-9][0-9]{0,2})\s*층?",
        str(detail.get("unit_floor") or "").strip(),
    )
    return int(match[1]) if match else None


def _revision(
    session_id: Any, asset_id: Any, address: dict[str, Any], js: dict[str, Any]
) -> str:
    # The digest prevents accidental application to a different selection. No
    # client facts are trusted by virtue of knowing it. All inputs are re-read.
    data = [
        session_id,
        asset_id,
        report_content.address_fingerprint(address),
        evidence(js),
    ]
    if unit_address.register_skipped(address):
        # 대장 없이 받은 답은 대장을 확인한 검토에 쓰지 않는다(기존 리비전 값은 그대로).
        data.append("register_skipped")
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, default=str).encode()
    ).hexdigest()


def _question(
    key: str, title: str, options: list[tuple[str, str]], **when: str
) -> dict[str, Any]:
    return {
        "key": key,
        "title": title,
        "label": _LABELS[key],
        "when": when,
        "allow_unconfirmed": key in _CONSERVATIVE_QUESTIONS,
        "options": [{"value": v, "label": label} for v, label in options],
    }


def _valid_ids(js: dict[str, Any], kind: str) -> bool:
    selected = js.get(f"selected_{kind}s") or []
    objects = js.get(f"{kind}_objects") or []
    if not isinstance(selected, list) or not isinstance(objects, list):
        return False
    ids = [
        obj.get("id")
        for obj in distinct_regions(objects, "id")
        if isinstance(obj, dict)
    ]
    return all(isinstance(k, str) and k and ids.count(k) == 1 for k in selected)


def form(
    session_id: Any, asset_id: Any, js: dict[str, Any], address: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Show only questions that affect this job. Each condition is also enforced on submit."""
    from .tools.vlm import has_trusted_confidence

    walls, windows = js.get("selected_walls"), js.get("selected_windows")
    if not asset_id or not (walls or windows):
        return None
    if not _valid_ids(js, "wall") or not _valid_ids(js, "window"):
        return {
            "status": "hold",
            "message": "도면에서 검토할 위치를 다시 선택해 주세요.",
        }
    skipped = bool(address) and unit_address.register_skipped(address)
    if not address or not (unit_address.can_issue(address) or skipped):
        return {
            "status": "unit",
            "message": "대장 확인을 위해 도로명주소와 세대 정보를 확인해 주세요.",
        }
    req = current_request(js, address)
    detail = report_content.current_register(js, address)
    if not detail:
        if req and req["status"] in ("starting", "querying"):
            return {
                "status": "pending",
                "message": "건축물대장을 확인한 뒤 다음 항목을 안내할게요.",
            }
        if not skipped:
            return {
                "status": "unit",
                "message": "건축물대장을 확인해야 검토를 이어갈 수 있어요.",
            }
        # The resident chose to go on without a register. Nothing a register
        # would establish (floor, violation, permit history) is assumed.
        detail = {}
    elif not detail.get("exclusive_verified"):
        return {
            "status": "hold",
            "message": "전유부 정보를 확인할 수 없어 전문가 확인이 필요해요.",
        }
    elif detail.get("permit_scope_unverified"):
        return {
            "status": "hold",
            "message": "이 세대 전유부의 공사 이력을 확인해야 해요. 전문가에게 확인을 요청해 주세요.",
        }
    elif detail.get("is_violation"):
        return {
            "status": "hold",
            "message": "전유부에 위반 표시가 있어 전문가 확인이 필요해요.",
        }
    vlm = js.get("vlm_supplement")
    held = None
    wall_hold = False
    if not has_trusted_confidence(vlm):
        held = "도면만으로 위치를 구분하기 어려워 전문가 확인이 필요해요."
    elif walls and derive_wall_type(js) != "NON_LOAD_BEARING":
        held = "선택한 벽의 구조를 전문가와 확인해 주세요."
        wall_hold = True
    elif (vlm.get("judgment_hints") or {}).get("fire_zone") is True:
        held = "방화구획에 해당하는지 전문가 확인이 필요해요."
    if held:
        hold: dict[str, Any] = {"status": "hold", "message": held}
        if wall_hold:
            # 어느 대상이 왜 보류인지 싣는다. 창호를 함께 골랐고 벽만 빼면 검토할 수
            # 있으면 그 방법도 알린다 — 벽 하나의 보류가 창호 답까지 삼키지 않게
            # (#mixed-selection-hold). 화면이 모르는 키는 무시된다.
            located = selected_evidence(js)
            targets = []
            for rid, reason in held_walls(js):
                target = {"kind": "wall", "region_id": rid, "reason": reason}
                place = located.get(rid, {}).get("place") or located.get(rid, {}).get(
                    "model_location"
                )
                if place:
                    target["location"] = place
                targets.append(target)
            hold["held_targets"] = targets
            alone = (
                form(session_id, asset_id, {**js, "selected_walls": []}, address)
                if windows
                else None
            )
            if alone and alone.get("status") == "questions":
                hold["reviewable_targets"] = [
                    {"kind": "window", "region_id": rid}
                    for rid in windows
                    if isinstance(rid, str)
                ]
                places = [t["location"] for t in targets if t.get("location")]
                where = (
                    f"({', '.join(places[:2])})" if len(places) == len(targets) else ""
                )
                hold["message"] = (
                    f"선택한 벽{where}은 구조를 전문가와 확인해야 해요. 함께 고른 창호는 "
                    "이 벽을 선택에서 빼고 다시 제출하면 바로 검토할 수 있어요."
                )
        if not detail:
            # 대장 없이 온 보류다. 화면이 대장을 다시 요구하지 않게 알린다.
            hold["register_unchecked"] = True
        return hold
    questions = []
    boundary = vlm_window_boundary(js) if windows else None
    expansion = {}
    if windows and not boundary:
        questions.append(
            _question(
                "boundary",
                "선택한 창호는 어디에 있나요?",
                [
                    ("inner", "실내와 발코니 사이"),
                    ("outer", "외부와 직접 닿는 창 포함"),
                ],
            )
        )
        expansion = {"boundary": "inner"}
    elif not windows:
        questions.append(
            _question(
                "scope",
                "발코니 확장 공사인가요?",
                [("expand", "발코니 확장"), ("interior", "실내 벽만 철거")],
            )
        )
        expansion = {"scope": "expand"}
    floor = unit_floor(detail)
    if floor is None:
        ask = _question("floor", "집이 몇 층에 있나요?", [], **expansion)
        # 화면이 같은 범위로 입력을 막을 수 있게 싣는다. 제출 때 서버가 다시 확인한다.
        ask["min"], ask["max"] = 1, MAX_UNIT_FLOOR
        questions.append(ask)
    questions.append(
        _question(
            "sprinkler",
            "확장할 발코니 전체에 스프링클러 물이 닿나요?",
            [("yes", "전체에 닿아요"), ("no", "아니요")],
            **expansion,
        )
    )
    questions.append(
        _question(
            "window",
            "발코니 바깥 창은 어떤 형태인가요?",
            [("fixed", "고정창"), ("open", "열리는 창")],
            **expansion,
            sprinkler="no",
            floor_min=str(_PARAMS.fire_spread_guard_min_floor),
        )
    )
    high = {**expansion, "floor_min": str(_PARAMS.evacuation_space_min_floor)}
    questions.append(
        _question(
            "stairs",
            "이용할 수 있는 계단실은 몇 곳인가요?",
            [("one", "한 곳"), ("multiple", "두 곳 이상")],
            **high,
        )
    )
    questions.append(
        _question(
            "escape",
            "대피공간이나 옆집으로 통하는 경량칸막이가 있나요?",
            [("yes", "있어요"), ("no", "없어요")],
            **high,
            stairs="one",
        )
    )
    if floor is not None:
        # 대장으로 층을 아는 집에는 그 층에서 절대 묻지 않을 질문을 보내지 않는다 —
        # 화면의 '질문 n / 최대 m' 이 실제보다 크게 보이지 않게(#question-count).
        questions = [
            q for q in questions if floor >= int(q["when"].get("floor_min", 0))
        ]
    if boundary == "EXTERIOR":
        questions.clear()  # The outer window already determines the window rule.
    if detail.get("permit_count"):
        questions.append(
            _question(
                "history",
                "이 세대 전유부에 적힌 공사와 같은 부위인가요?",
                [("different", "다른 부위예요"), ("same", "같은 부위예요")],
            )
        )
    assessments = _region_assessments_by_id(js)
    return {
        "status": "questions",
        "questions": questions,
        "revision": _revision(session_id, asset_id, address, js),
        "floor": floor,
        "register_unchecked": not detail,
        "extrinsic_window": boundary == "EXTERIOR",
        "drawing_boundary": boundary,
        "unread_window_ids": [rid for rid in (windows or []) if rid not in assessments]
        if not boundary
        else [],
        "uncertain_window_ids": [
            rid for rid in (windows or []) if assessments.get(rid) != "BALCONY_BOUNDARY"
        ]
        if not boundary
        else [],
        "history": [
            str(e.get("reason") or "")[:100]
            for e in (detail.get("permit_entries") or [])[-2:]
        ],
    }


def active(
    question: dict[str, Any], answers: dict[str, str], floor: int | None
) -> bool:
    for key, value in question["when"].items():
        if key == "floor_min":
            if (floor or 0) < int(value):
                return False
        elif answers.get(key) != value:
            return False
    return True


_LABELS = {
    "scope": "공사",
    "boundary": "창호",
    "floor": "세대 층",
    "sprinkler": "스프링클러",
    "window": "바깥 창",
    "stairs": "계단실",
    "escape": "대피공간·경량칸막이",
    "history": "허가 이력",
}


def _checked_choices(
    form_data: dict[str, Any] | None, submission: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The resident's visible reply must match the exact choices, never model-supplied answers."""
    if not form_data or form_data.get("status") != "questions" or not submission:
        return None
    if not form_data["questions"] and form_data.get("drawing_boundary") != "EXTERIOR":
        return None
    answers = submission.get("answers")
    if (
        not isinstance(answers, dict)
        or submission.get("revision") != form_data["revision"]
    ):
        return None
    written = submission.get("written", {})
    if (
        not isinstance(written, dict)
        or written.keys() - answers.keys()
        or any(
            not isinstance(v, str)
            or not v.strip()
            or len(v) > 160
            or not v.isprintable()
            for v in written.values()
        )
    ):
        return None
    choices: dict[str, str] = {}
    parts: list[str] = []
    floor = form_data["floor"]
    for question in form_data["questions"]:
        if not active(question, choices, floor):
            continue
        key = question["key"]
        value = answers.get(key)
        if not isinstance(value, str):
            return None
        unresolved = _unconfirmed_label(value)
        if unresolved:
            label = unresolved
        elif key == "floor":
            if not valid_floor(value):
                return None
            floor = int(value)
            label = f"{floor}층"
        else:
            option = next((o for o in question["options"] if o["value"] == value), None)
            if option is None:
                return None
            label = option["label"]
        original = f" (직접 입력: {written[key]})" if key in written else ""
        parts.append(f"{_LABELS[key]} {label}{original}")
        choices[key] = value
    blocked = any(
        key not in _CONSERVATIVE_QUESTIONS and _unconfirmed_label(value)
        for key, value in choices.items()
    )
    suffix = (
        "\n미확인 답변을 남겨 주세요."
        if blocked
        else "\n이 내용으로 리포트를 만들어 주세요."
    )
    message = submission.get("message")
    valid_messages = {(" · ".join(parts) + suffix).strip()}
    if blocked:
        valid_messages.add(" · ".join(parts) + "\n이 항목을 전문가와 확인하고 싶어요.")
    if answers != choices or message not in valid_messages:
        return None
    return {"choices": choices, "floor": floor}


def valid_floor(value: Any) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[1-9][0-9]{0,2}", value) is not None
        and int(value) <= MAX_UNIT_FLOOR
    )


def submission_error(
    form_data: dict[str, Any] | None, submission: dict[str, Any] | None
) -> str | None:
    """제출이 거절될 때 고객이 고칠 수 있는 입력 오류 안내(없으면 None)."""
    answers = (submission or {}).get("answers")
    if (
        form_data
        and form_data.get("status") == "questions"
        and isinstance(answers, dict)
        and any(q["key"] == "floor" for q in form_data["questions"])
    ):
        floor = answers.get("floor")
        # 범위를 벗어난 층은 조용히 거절하지 않고 무엇을 고치면 되는지 알려 준다.
        if (
            isinstance(floor, str)
            and _unconfirmed_label(floor) is None
            and not valid_floor(floor)
        ):
            return FLOOR_RANGE_MESSAGE
    return None


def required_followup(
    form_data: dict[str, Any] | None, submission: dict[str, Any] | None
) -> str | None:
    parsed = _checked_choices(form_data, submission)
    if parsed:
        for key, value in parsed["choices"].items():
            if key not in _CONSERVATIVE_QUESTIONS and _unconfirmed_label(value):
                return f"{_LABELS[key]} 답변을 남겼어요. 이 항목은 전문가와 함께 확인할 수 있어요."
    return None


def checked_answers(
    form_data: dict[str, Any] | None, submission: dict[str, Any] | None
) -> dict[str, Any] | None:
    parsed = _checked_choices(form_data, submission)
    if parsed is None or form_data is None:
        return None
    choices, floor = parsed["choices"], parsed["floor"]
    if any(
        key not in _CONSERVATIVE_QUESTIONS and _unconfirmed_label(value)
        for key, value in choices.items()
    ):
        return None
    if choices.get("history") == "same" or (
        form_data.get("extrinsic_window") and choices.get("boundary") == "inner"
    ):
        return None
    # Unknown answers remain absent so the rule engine records its conservative
    # assumptions. Free text is preserved in the resident message, never parsed as fact.
    choices = {k: v for k, v in choices.items() if _unconfirmed_label(v) is None}
    # Fields that do not apply are never supplied as resident facts. Without a
    # register the permit history stays unknown.
    values: dict[str, Any] = (
        {} if form_data.get("register_unchecked") else {"permit_history_known": True}
    )
    boundary = form_data.get("drawing_boundary")
    if boundary in ("BALCONY_BOUNDARY", "EXTERIOR"):
        values["window_demolition_boundary"] = boundary
    elif "boundary" in choices:
        values["window_demolition_boundary"] = (
            "BALCONY_BOUNDARY" if choices["boundary"] == "inner" else "EXTERIOR"
        )
    # An unknown scope stays absent (None). Never default it to interior work,
    # which would skip the fire-safety rules of a balcony expansion.
    if "scope" in choices:
        values["balcony_attached"] = choices["scope"] == "expand"
    elif "window_demolition_boundary" in values:
        values["balcony_attached"] = (
            values["window_demolition_boundary"] == "BALCONY_BOUNDARY"
        )
    if floor is not None:
        values["floor_count"] = floor
    if "sprinkler" in choices:
        values["has_sprinkler"] = choices["sprinkler"] == "yes"
    if "window" in choices:
        values["window_form"] = "FIXED" if choices["window"] == "fixed" else "OPENABLE"
    if "stairs" in choices:
        values["stairwell_count"] = (
            1 if choices["stairs"] == "one" else _PARAMS.staircase_exception_min_count
        )
    if "escape" in choices:
        values["has_evacuation_space"] = choices["escape"] == "yes"
    return values
