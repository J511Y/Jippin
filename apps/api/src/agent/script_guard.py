"""답변에 섞인 다른 문자 체계의 글자 걸러내기 — 순수 모듈.

모델이 한국어 답변 끝에 키릴·말라얄람·아르메니아 문자가 뒤섞인 구절을 붙이는 일이
운영에서 확인됐다(2026-12). 프롬프트로는 막지 못했으므로 내보내는 글을 서버가 한 번 더
본다. 모델 출력은 신뢰하지 않는다.

- 한글·라틴 문자·한자·숫자·문장부호·기호는 그대로 둔다. 고객이 이번 질문에 쓴 문자
  체계도 그대로 둔다(고객이 러시아어로 물으면 러시아어로 답할 수 있다).
- 그 밖의 문자가 섞였으면 그 글자가 든 **문장을 통째로** 뺀다. 글자만 지우면 "철거하면
  안 돼요"에서 부정어만 빠지는 식으로 뜻이 뒤집힌 문장이 남을 수 있어서다. 빠진 만큼
  답이 짧아질 뿐 틀린 안내는 남지 않는다.
- 고객의 이번 질문에 한글이 없으면(영어 질문, 버튼, 다시 연결) 어느 언어로 답할지 알 수
  없으므로, 한글보다 많이 쓰인 문자 체계는 그 언어로 쓴 답변으로 보고 건드리지 않는다.

라틴 문자로 섞여 나온 다른 언어 낱말은 정상 영문 표기와 가릴 수 없어 걸러내지 않는다.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

# 문장을 모두 뺀 뒤 남는 글이 없을 때 대신 보여 주는 안내.
FALLBACK = (
    "답변 일부가 제대로 표시되지 않아 지웠어요. 같은 질문을 한 번 더 보내 주세요."
)

_HANGUL = "HANGUL"
# 유니코드 글자 이름의 첫 낱말로 문자 체계를 가린다(파이썬 표준 라이브러리에는 문자 체계
# 속성이 없다). 아래 이름으로 시작하는 글자는 한국어 답변에 정상으로 쓰인다.
_ALWAYS = frozenset(
    {
        _HANGUL,
        "LATIN",
        "CJK",
        "KANGXI",
        "IDEOGRAPHIC",
        "FULLWIDTH",
        "HALFWIDTH",
        "MODIFIER",
        "MICRO",
        "FEMININE",
        "MASCULINE",
    }
)
# 단위·수식에 낱자로 쓰이는 글자(Φ100 배관, μm). 두 글자 이상 이어지면 낱말로 본다.
_SYMBOL_WHEN_ALONE = frozenset({"GREEK"})

_SENTENCE_END = frozenset(".!?…。？！")
_CLOSERS = frozenset(")\"'”’]*_~")
# 문장 하나: 마침표류 뒤가 공백·글 끝일 때만 끝으로 본다(소수점 "1.5m"·누리집 주소에서
# 끊지 않는다). 줄바꿈도 문장을 끝낸다.
_SENTENCE = re.compile(r"[^\n]*?(?:[.!?…。？！]+[)\"'”’\]*_~]*(?=\s|$)|\n|$)")
# 문장을 빼고 목록 표식("1.", "-")만 남은 줄.
_BARE_MARKER_LINE = re.compile(r"(?m)^[^\S\n]*(?:[-+•]|\d+[.)])[^\S\n]*(?:\n|$)")


@lru_cache(maxsize=4096)
def script_of(char: str) -> str:
    """글자의 문자 체계 이름. 늘 허용하는 글자·글자가 아닌 것은 빈 문자열.

    글자(L)만 본다. 결합 부호(M)는 같은 문자 체계의 글자 뒤에만 붙으므로 글자로 충분하고,
    부호까지 보면 이모지에 붙는 보이지 않는 선택 부호("⚠️", "1️⃣")가 다른 문자로 잡힌다.
    """

    if unicodedata.category(char)[0] != "L":
        return ""
    code = ord(char)
    # 글자꼴 기호(ℓ, Ω)와 수식용 글자는 단위·기호로 쓰인다.
    if 0x2100 <= code <= 0x214F or 0x1D400 <= code <= 0x1D7FF:
        return ""
    name = unicodedata.name(char, "")
    script = name.split(" ", 1)[0] if name else ""
    return "" if script in _ALWAYS else script


@lru_cache(maxsize=4096)
def _is_hangul(char: str) -> bool:
    return unicodedata.name(char, "").startswith(_HANGUL)


@dataclass(frozen=True)
class Guard:
    """이번 답변에서 허용할 문자 체계. 고객의 이번 질문으로 정한다."""

    # 고객이 질문에 쓴 (한글·라틴 문자 말고) 문자 체계.
    allowed: frozenset[str] = frozenset()
    # 고객이 한국어로 물었다 — 다른 문자 체계는 양과 상관없이 잘못 섞인 것으로 본다.
    korean: bool = True


def guard_for(user_message: str) -> Guard:
    return Guard(
        allowed=frozenset(s for char in user_message if (s := script_of(char))),
        korean=any(_is_hangul(char) for char in user_message),
    )


def _stray(text: str, allowed: frozenset[str]) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for index, char in enumerate(text):
        script = script_of(char)
        if not script or script in allowed:
            continue
        if script in _SYMBOL_WHEN_ALONE:
            before = index > 0 and script_of(text[index - 1]) == script
            after = index + 1 < len(text) and script_of(text[index + 1]) == script
            if not before and not after:
                continue
        found.append((index, script))
    return found


def has_stray(text: str, guard: Guard | None = None) -> bool:
    """짧은 한국어 문구(버튼·카드 문장)에 다른 문자 체계의 글자가 섞였는지."""

    return bool(_stray(text, (guard or Guard()).allowed))


def clean(text: str, guard: Guard | None = None) -> tuple[str, frozenset[str]]:
    """잘못 섞인 문자가 든 문장을 뺀 글과, 걸러낸 문자 체계 이름을 돌려준다.

    걸러낼 것이 없으면 받은 글을 그대로 돌려준다(공백도 손대지 않는다).
    """

    guard = guard or Guard()
    stray = _stray(text, guard.allowed)
    if not stray:
        return text, frozenset()
    if guard.korean:
        wrong = frozenset(script for _, script in stray)
    else:
        hangul = sum(1 for char in text if _is_hangul(char))
        counts = Counter(script for _, script in stray)
        wrong = frozenset(script for script, count in counts.items() if count < hangul)
    if not wrong:
        return text, frozenset()
    bad = [index for index, script in stray if script in wrong]
    kept: list[str] = []
    cursor = 0
    for match in _SENTENCE.finditer(text):
        if match.end() == match.start():
            continue
        while cursor < len(bad) and bad[cursor] < match.start():
            cursor += 1
        if cursor < len(bad) and bad[cursor] < match.end():
            # 줄 끝에서 끝난 문장을 빼도 줄 구분은 남긴다(문단·목록이 붙지 않게).
            if match.group().endswith("\n") and kept and not kept[-1].endswith("\n"):
                kept.append("\n")
            continue
        kept.append(match.group())
    cleaned = _BARE_MARKER_LINE.sub("", "".join(kept))
    cleaned = re.sub(r"[^\S\n]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = re.sub(r"[^\S\n]{2,}", " ", cleaned)
    return cleaned.strip(), wrong


class StreamFilter:
    """스트리밍 토큰에서 잘못 섞인 문자부터 그 문장 끝까지를 가린다.

    토큰은 문장이 끝나기 전에 화면에 나가므로 문장 앞부분은 이미 보였을 수 있다. 끝난
    답변은 ``clean`` 으로 다시 걸러 메시지로 보내고, 화면은 그 메시지로 바꿔 그린다.
    """

    def __init__(self, guard: Guard | None = None) -> None:
        self._guard = guard or Guard()
        self.reset()

    def reset(self) -> None:
        self._hangul = 0
        self._hiding = False
        self._ending = False
        self._held = ""  # 낱자로는 허용하는 글자 — 다음 글자를 보고 정한다.

    def feed(self, delta: str) -> str:
        out: list[str] = []
        for char in delta:
            if self._hiding:
                if char == "\n":
                    self._hiding = False
                    out.append(char)
                elif char in _SENTENCE_END:
                    self._ending = True
                elif self._ending and char.isspace():
                    self._hiding = False
                elif not (self._ending and char in _CLOSERS):
                    self._ending = False
                continue
            script = script_of(char)
            if self._held:
                held, self._held = self._held, ""
                if script and script == script_of(held):
                    self._hide()
                    continue
                out.append(held)
            if not script or script in self._guard.allowed:
                self._hangul += _is_hangul(char)
                out.append(char)
            elif not self._guard.korean and self._hangul < 2:
                # 한글 없이 시작한 답변 — 다른 언어로 쓰는 답일 수 있어 끝난 뒤에 가린다.
                out.append(char)
            elif script in _SYMBOL_WHEN_ALONE:
                self._held = char
            else:
                self._hide()
        return "".join(out)

    def _hide(self) -> None:
        self._hiding = True
        self._ending = False
