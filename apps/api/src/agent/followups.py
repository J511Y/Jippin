"""이어서 물을 질문(추천 질문) 검증 — 순수 모듈.

에이전트가 답변 끝에 표식 줄(``§ 질문``)로 적은 질문을 서버가 본문에서 떼어 걸러 그
답변 메시지에만 붙인다. 모델이 글과 도구 호출을 한 응답에 함께 내는 일이 드물어
표식 줄이 기본 경로이고, ``suggest_followups`` 도구는 예비 경로로만 남긴다. 카드로 그리지 않는다(카드는 다른 화면 분기의 기준).
모델 출력은 신뢰하지 않는다 — 개수·길이·서식·링크를 여기서 한 번 더 확인한다.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from . import script_guard

TOOL_NAME = "suggest_followups"
METADATA_KEY = "suggested_questions"
MIN_QUESTIONS = 2
MAX_QUESTIONS = 3
MAX_LENGTH = 30
# 답변 끝 추천 질문 줄의 표식. 한 글자라 스트리밍 중에도 조각나지 않는다.
MARKER = "§"
_MARKER_LINE = re.compile(r"(?:^|\n)[ \t]*" + MARKER)

# 링크·마크다운·원시 데이터처럼 보이는 문장은 버튼 문구로 쓰지 않는다.
_UNSAFE = re.compile(
    r"https?:|www\.|[*_`#\[\]<>{}|~\\]|^\s*(?:[-+•]|[0-9]+[.)])\s", re.I
)
_HANGUL = re.compile(r"[가-힣]")


def _key(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()


def sanitize(raw: Any, *, asked: str = "") -> list[str]:
    """검증을 통과한 질문 2~3개를 돌려준다. 모자라면 빈 목록(아무것도 보여 주지 않는다)."""

    if not isinstance(raw, (list, tuple)):
        return []
    seen = {_key(asked)} if asked.strip() else set()
    questions: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = unicodedata.normalize("NFC", item).strip()
        if (
            not text
            or len(text) > MAX_LENGTH
            or not text.isprintable()
            or _UNSAFE.search(text)
            or not _HANGUL.search(text)
            or script_guard.has_stray(text)
        ):
            continue
        text = re.sub(r"\s+", " ", text)
        key = _key(text)
        # 방금 고객이 한 질문과 같은 문장, 서로 겹치는 문장은 한 번만.
        if not key or key in seen:
            continue
        seen.add(key)
        questions.append(text)
        if len(questions) == MAX_QUESTIONS:
            break
    return questions if len(questions) >= MIN_QUESTIONS else []


def split_marker(text: str) -> tuple[str, list[str]]:
    """본문과 표식 줄의 질문(검증 전)을 가른다. 표식이 없으면 본문 그대로."""

    found = _MARKER_LINE.search(text)
    if not found:
        return text, []
    questions = [
        part.strip()
        for line in text[found.start() :].splitlines()
        for part in line.strip().lstrip(MARKER).split("|")
        if part.strip()
    ]
    return text[: found.start()].rstrip(), questions


class MarkerFilter:
    """스트리밍 토큰에서 표식 줄부터 뒤를 가린다(응답 하나 단위, reset 으로 초기화)."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._hidden = False
        self._line_start = True

    def feed(self, delta: str) -> str:
        if self._hidden:
            return ""
        for index, char in enumerate(delta):
            if char == MARKER and self._line_start:
                self._hidden = True
                return delta[:index]
            if char == "\n":
                self._line_start = True
            elif char not in " \t":
                self._line_start = False
        return delta


def from_metadata(metadata: Any) -> list[str]:
    """저장된 메시지 metadata 에서 추천 질문을 읽는다(읽을 때도 다시 검증)."""

    if not isinstance(metadata, dict):
        return []
    return sanitize(metadata.get(METADATA_KEY))


def allowed_after(content: str, ui_components: list[Any] | None) -> bool:
    """카드가 함께 뜨거나 답변이 고객에게 되묻는 질문으로 끝나면 붙이지 않는다."""

    return (
        bool(content.strip())
        and not ui_components
        and not re.search(r"[?？]\s*$", content)
    )
