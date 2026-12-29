"""답변에 섞인 내부 식별자 걸러내기 — 순수 모듈.

운영에서 고객에게 "ENSURE_ATTACHMENT 카드를 이용해 주세요."라는 문장이 나갔다(2026-12).
그 이름은 코드 어디에도 없다 — 모델이 도구 결과의 키와 오류 코드 모양을 흉내 내 지어낸
것이다. 프롬프트의 금지 규칙만으로는 막지 못했으므로 내보내는 글을 서버가 한 번 더 본다.
모델 출력은 신뢰하지 않는다.

걸러내는 것:

- 밑줄로 이은 대문자 낱말(``ENSURE_ATTACHMENT``, ``HOLD_OR_HANDOFF``) — 도구·카드·상태
  이름의 모양이다. 실제로 있는 이름인지와 상관없이 고객 안내에 쓸 일이 없다.
- 등록된 도구·카드·내부 필드 이름(``segment_floorplan``, ``FloorplanRequest``,
  ``selected_walls`` …).

식별자가 든 **문장**을 통째로 뺀다. 이름만 지우면 "카드를 이용해 주세요"처럼 무엇을 가리키는지
모를 문장이 남는다. 빠진 만큼 답이 짧아질 뿐 틀린 안내는 남지 않는다. 코드 블록 안도 같은
기준으로 본다(이 서비스의 답변에 코드가 나올 일이 없다).
"""

from __future__ import annotations

import re

# 밑줄로 이은 대문자 낱말. 숫자만 이어진 조각("A_1")도 포함한다.
_CAPS_SNAKE = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"

# 모델이 볼 수 있는 내부 이름. 도구 이름은 tools.TOOL_KINDS, 판단값 이름은 rule_engine 에서
# 가져와 합친다(_known). 여기에는 그 밖의 것만 적는다.
_EXTRA_NAMES = frozenset(
    {
        # deepagents 기본 도구
        "write_todos",
        "write_file",
        "read_file",
        "edit_file",
        # 카드 종류
        "FloorplanRequest",
        "FloorplanOverlay",
        "FloorplanConfirm",
        "AddressCandidates",
        "JudgmentSummary",
        "ConsultationHandoff",
        # 도구 결과·세션 상태에 나오는 키
        "selected_walls",
        "selected_windows",
        "wall_objects",
        "window_objects",
        "wall_type",
        "region_id",
        "judgment_values",
        "judgment_snapshot",
        "floorplan_card",
        "floorplan_guidance",
        "overlay_emitted",
        "unit_required",
        "auto_retried",
        "analysis_low_confidence",
        "error_code",
        "completion_decision",
        "wall_nonbearing",
        "wall_reinforced_concrete",
        "wall_other",
        "wall_unknown",
    }
)

_pattern: re.Pattern[str] | None = None


def _known() -> re.Pattern[str]:
    global _pattern
    if _pattern is None:
        from ..services import rule_engine
        from .tools import TOOL_KINDS

        names = (
            set(_EXTRA_NAMES)
            | set(TOOL_KINDS)
            | {n for n in rule_engine.JUDGMENT_VALUE_FIELDS if "_" in n}
            | {n for n in rule_engine.CONTEXT_FIELDS if "_" in n}
        )
        alternatives = "|".join(sorted(map(re.escape, names), key=len, reverse=True))
        _pattern = re.compile(
            rf"(?<![A-Za-z0-9_])(?:{_CAPS_SNAKE}|{alternatives})(?![A-Za-z0-9_])"
        )
    return _pattern


def find(text: str) -> list[str]:
    """글에 든 내부 식별자(나온 순서, 중복 포함)."""

    return _known().findall(text)


# 문장 끝: 마침표류 뒤 공백. 줄 안에서만 가른다.
_SENTENCE_GAP = re.compile(r"(?<=[.!?…。？！])[ \t]+")
# 목록 머리표·번호 — 문장을 뺀 뒤 이것만 남으면 줄을 버린다.
_BULLET_ONLY = re.compile(r"^[ \t]*(?:[-*+•]|[0-9]+[.)])?[ \t]*$")


def clean(text: str) -> tuple[str, list[str]]:
    """내부 식별자가 든 문장을 뺀 글과, 걸러낸 식별자 목록을 돌려준다.

    걸러낼 것이 없으면 받은 글을 그대로 돌려준다.
    """

    found = find(text)
    if not found:
        return text, []
    out: list[str] = []
    dropped = False
    for line in text.split("\n"):
        if not _known().search(line):
            blank = not line.strip()
            if blank and dropped and (not out or not out[-1].strip()):
                continue  # 줄을 뺀 자리에 빈 줄이 겹치지 않게 한다.
            out.append(line)
            if not blank:
                dropped = False
            continue
        kept = " ".join(
            part for part in _SENTENCE_GAP.split(line) if not _known().search(part)
        )
        if _BULLET_ONLY.match(kept):
            dropped = True
            continue
        indent = line[: len(line) - len(line.lstrip(" \t"))]
        out.append(kept if kept.startswith(indent) else indent + kept)
        dropped = False
    return "\n".join(out).strip(), found


class StreamFilter:
    """스트리밍 토큰에서 내부 식별자부터 그 줄 끝까지를 가린다.

    식별자는 토큰 여러 개에 걸쳐 올 수 있어(``ENSURE_ATT`` + ``ACHMENT``), 영문·숫자·밑줄이
    이어지는 동안은 내보내지 않고 모았다가 그 낱말이 끝난 뒤에 정한다. 끝난 답변은
    ``clean`` 으로 다시 걸러 메시지로 보내고, 화면은 그 메시지로 바꿔 그린다 — 그래서
    답변 맨 끝에 모아 둔 낱말은 토큰으로 내보내지 않아도 된다.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._word = ""
        self._hiding = False

    def feed(self, delta: str) -> str:
        out: list[str] = []
        for char in delta:
            if self._hiding:
                if char == "\n":
                    self._hiding = False
                    out.append(char)
                continue
            if char.isascii() and (char.isalnum() or char == "_"):
                self._word += char
                continue
            word, self._word = self._word, ""
            if word and _known().fullmatch(word):
                self._hiding = char != "\n"
                if char == "\n":
                    out.append(char)
                continue
            out.append(word + char)
        return "".join(out)
