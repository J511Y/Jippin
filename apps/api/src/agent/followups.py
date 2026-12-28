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

from . import internal_terms, script_guard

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


def sanitize(raw: Any, *, asked: str = "", minimum: int = MIN_QUESTIONS) -> list[str]:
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
            or internal_terms.find(text)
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
    return questions if len(questions) >= minimum else []


# 모델이 추천 질문을 적지 않았거나 하나만 통과했을 때 채우는 질문. 모두 등록된 안내로
# 답할 수 있는 것만 둔다. (주제어, 질문) — 주제어가 고객 질문이나 방금 한 답변에 나오면
# 이미 다룬 주제로 보고 건너뛴다.
_FALLBACK_POOL: tuple[tuple[tuple[str, ...], str], ...] = (
    (("행위허가", "허가"), "행위허가는 어떻게 받나요?"),
    (("비용", "금액", "얼마", "견적"), "비용은 얼마나 드나요?"),
    (("기간", "걸리", "며칠"), "기간은 얼마나 걸리나요?"),
    (("서류", "준비"), "어떤 서류를 준비해야 하나요?"),
    (("동의서", "동의"), "입주민 동의서는 꼭 필요한가요?"),
)
# 이보다 짧은 답변은 설명이 아니라 짧은 확인·안내로 보고 채우지 않는다.
_FALLBACK_MIN_ANSWER_CHARS = 60


def complete(raw: Any, *, asked: str = "", answer: str = "") -> list[str]:
    """모델이 적은 질문을 검증하고, 모자라면 기본 질문으로 2~3개를 채운다.

    추천 질문이 어떤 대화에는 나오고 어떤 대화에는 안 나오던 원인은 두 가지였다 — 모델이
    표식 줄을 빼먹거나, 적은 질문이 검증(30자·서식)에 걸려 2개에 못 미치는 경우. 설명하는
    답변 뒤에는 늘 보이도록 서버가 채운다. 채울 수 없으면 빈 목록이다.
    """

    own = sanitize(raw, asked=asked, minimum=1)
    if len(own) >= MIN_QUESTIONS:
        return own
    if (
        len(answer.strip()) < _FALLBACK_MIN_ANSWER_CHARS
        or answer == script_guard.FALLBACK
    ):
        return []
    covered = asked + "\n" + answer + "\n" + "\n".join(own)
    seen = {_key(asked), *(_key(q) for q in own)}
    for topics, question in _FALLBACK_POOL:
        if len(own) == MAX_QUESTIONS:
            break
        if any(topic in covered for topic in topics) or _key(question) in seen:
            continue
        own.append(question)
    return own if len(own) >= MIN_QUESTIONS else []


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
