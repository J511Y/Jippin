"""답변에 섞인 다른 문자 체계의 글자 걸러내기 — 순수 모듈.

모델이 한국어 답변 끝에 키릴·말라얄람·아르메니아 문자가 뒤섞인 구절을 붙이는 일이
운영에서 확인됐다(2026-12). 프롬프트로는 막지 못했으므로 내보내는 글을 서버가 한 번 더
본다. 모델 출력은 신뢰하지 않는다.

- 한글·라틴 문자·한자·숫자·문장부호·기호는 그대로 둔다. 고객이 이번 질문에 쓴 문자
  체계도 그대로 둔다(고객이 러시아어로 물으면 러시아어로 답할 수 있다).
- 답변의 대부분을 차지하는 문자 체계는 그 언어로 쓴 답변으로 보고 건드리지 않는다.
- 그 밖의 문자가 섞인 줄은 그 글자 **앞에서 온전히 끝난 문장까지만** 남기고 줄의 나머지를
  버린다. 글자만 지우면 "철거하면 안 돼요"에서 부정어만 빠지는 식으로 뜻이 뒤집힌 문장이
  남을 수 있어서다. 문장이 어디서 끝났는지 확실하지 않으면(목록 번호 "1.", 약어 "Tel.",
  따옴표·괄호 안) 줄을 통째로 뺀다. 빠진 만큼 답이 짧아질 뿐 틀린 안내는 남지 않는다.
- 손대지 않은 줄은 공백·들여쓰기까지 그대로 둔다.

라틴 문자로 섞여 나온 다른 언어 낱말은 정상 영문 표기와 가릴 수 없어 걸러내지 않는다.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

# 남는 글이 없을 때 대신 보여 주는 안내.
FALLBACK = (
    "답변 일부가 제대로 표시되지 않아 지웠어요. 같은 질문을 한 번 더 보내 주세요."
)

_HANGUL = "HANGUL"
_KANA = "KANA"
# 유니코드 글자 이름의 첫 낱말로 문자 체계를 가린다(파이썬 표준 라이브러리에는 문자 체계
# 속성이 없다). 아래 이름으로 시작하는 글자는 한국어 답변에 정상으로 쓰인다.
_ALWAYS = frozenset(
    {_HANGUL, "LATIN", "CJK", "KANGXI", "IDEOGRAPHIC", "MICRO", "FEMININE", "MASCULINE"}
)
# 단위·수식에 낱자로 쓰이는 글자(Φ100 배관, μm). 두 글자 이상 이어지면 낱말로 본다.
_SYMBOL_WHEN_ALONE = frozenset({"GREEK"})
# 한국어로 물은 고객에게 다른 언어로 답했다고 보려면 그 문자가 이만큼은 쓰여야 한다.
_LANGUAGE_MIN_LETTERS = 20

_TERMINATORS = frozenset(".!?…。？！")
# 마침표 뒤에 붙어 있어도 문장이 끝난 것으로 보는 글자(굵게·기울임 닫기).
_EMPHASIS = frozenset("*_~`")
# 마침표 바로 앞에 올 수 있는 닫는 글자. 숫자("1.")·라틴 문자("Tel.") 뒤의 점은 문장 끝이
# 아닐 수 있어 세지 않는다.
_BEFORE_END = frozenset(")]”’\"'」』") | _EMPHASIS
_PAIRS = {"(": ")", "[": "]", "“": "”", "‘": "’", "「": "」", "『": "』"}
_EMPHASIS_MARKERS = ("**", "~~", "`")


@lru_cache(maxsize=4096)
def script_of(char: str) -> str:
    """글자의 문자 체계 이름. 늘 허용하는 글자·글자가 아닌 것은 빈 문자열.

    글자(L)만 본다. 결합 부호(M)는 같은 문자 체계의 글자 뒤에만 붙으므로 글자로 충분하고,
    부호까지 보면 이모지에 붙는 보이지 않는 선택 부호("⚠️", "1️⃣")가 다른 문자로 잡힌다.
    위첨자·장음 부호 같은 꾸밈 글자(Lm)도 홀로는 문자 체계를 말해 주지 않아 보지 않는다.
    """

    category = unicodedata.category(char)
    if category[0] != "L" or category == "Lm":
        return ""
    code = ord(char)
    # 글자꼴 기호(ℓ, Ω)와 수식용 글자는 단위·기호로 쓰인다.
    if 0x2100 <= code <= 0x214F or 0x1D400 <= code <= 0x1D7FF:
        return ""
    words = unicodedata.name(char, "").split(" ")
    script = words[0]
    if script in ("FULLWIDTH", "HALFWIDTH") and len(words) > 1:
        script = words[1]
    if script.startswith(("HIRAGANA", "KATAKANA")):
        script = _KANA  # 일본어 답변 하나가 문자 체계 셋으로 갈리지 않게 한다.
    return "" if script in _ALWAYS else script


@lru_cache(maxsize=4096)
def _is_hangul(char: str) -> bool:
    return unicodedata.name(char, "").startswith(_HANGUL)


def _is_latin(char: str) -> bool:
    return char.isascii() and char.isalpha()


@dataclass(frozen=True)
class Guard:
    """이번 답변에서 허용할 문자 체계. 고객의 이번 질문으로 정한다."""

    # 고객이 질문에 쓴 (한글·라틴 문자 말고) 문자 체계.
    allowed: frozenset[str] = frozenset()
    # 고객이 한국어로 물었다 — 다른 문자 체계는 답변을 압도할 때만 그 언어의 답으로 본다.
    korean: bool = True

    @property
    def factor(self) -> int:
        return 2 if self.korean else 1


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


def _wrong(text: str, guard: Guard) -> tuple[list[int], frozenset[str]]:
    """잘못 섞인 글자의 위치와 그 문자 체계. 답변의 언어인 문자 체계는 뺀다."""

    stray = _stray(text, guard.allowed)
    if not stray:
        return [], frozenset()
    counts = Counter(script for _, script in stray)
    base = max(
        sum(1 for char in text if _is_hangul(char)),
        sum(1 for char in text if _is_latin(char)),
    )
    # 한글·라틴 문자보다 많이 쓰인 문자 체계는 그 언어로 쓴 답변이다. 한국어로 물은
    # 고객에게는 기준을 높인다 — 짧은 한국어 답에 붙은 긴 잡음을 답변의 언어로 보지 않게.
    floor = guard.factor * base
    if guard.korean:
        floor = max(floor, _LANGUAGE_MIN_LETTERS)
    wrong = frozenset(script for script, count in counts.items() if count < floor)
    return [index for index, script in stray if script in wrong], wrong


def _trails_sentence(char: str) -> bool:
    """마침표 뒤에 붙는 꾸밈(굵게 닫기, 이모지와 그 선택 부호)."""

    return char in _EMPHASIS or unicodedata.category(char) in (
        "So",
        "Sk",
        "Mn",
        "Me",
        "Cf",
    )


def _sentence_ends(line: str, limit: int) -> list[int]:
    """``line[:limit]`` 안에서 문장이 온전히 끝난 자리들.

    한글이나 닫는 글자 뒤의 마침표류이고, 그 뒤가 공백이거나 곧바로 잘못 섞인 글자일
    때만 센다. 따옴표·괄호가 닫히며 끝난 자리("…됩니다.” 라고")는 더 큰 문장 안일 수 있어
    세지 않는다.
    """

    ends: list[int] = []
    index = 0
    while index < limit:
        if line[index] not in _TERMINATORS:
            index += 1
            continue
        start = index
        while index < limit and line[index] in _TERMINATORS:
            index += 1
        while index < limit and _trails_sentence(line[index]):
            index += 1
        if start == 0 or not (index == limit or line[index].isspace()):
            continue
        before = line[start - 1]
        if _is_hangul(before) or before in _BEFORE_END:
            ends.append(index)
    return ends


def _unclosed(kept: str) -> int | None:
    """열린 채 끝난 괄호·따옴표의 자리(가장 앞). 없으면 None."""

    stack: list[tuple[str, int]] = []
    quote: int | None = None
    for index, char in enumerate(kept):
        if char in _PAIRS:
            stack.append((_PAIRS[char], index))
        elif stack and char == stack[-1][0]:
            stack.pop()
        elif char == '"':
            quote = index if quote is None else None
    opened = [index for _, index in stack]
    if quote is not None:
        opened.append(quote)
    return min(opened) if opened else None


def _substantial(kept: str) -> bool:
    """목록 번호·머리표만 남은 조각("가.", "1단계.")이 아닌지."""

    letters = sum(1 for char in kept if _is_hangul(char))
    words = sum(1 for word in kept.split() if any(_is_hangul(c) for c in word))
    return letters >= 4 or words >= 2


def _keep_before(line: str, first: int) -> str:
    """잘못 섞인 글자(``first``) 앞에서 온전히 끝난 문장까지. 없으면 빈 문자열."""

    if line.lstrip().startswith("|"):
        return ""  # 표의 행은 중간에서 자르지 않는다.
    ends = _sentence_ends(line, first)
    while ends:
        kept = line[: ends[-1]]
        opener = _unclosed(kept)
        if opener is None:
            if not _substantial(kept):
                return ""
            kept = kept.rstrip()
            for marker in _EMPHASIS_MARKERS:
                if kept.count(marker) % 2:
                    kept += marker  # 굵게가 열린 채 잘렸으면 닫는다.
            return kept
        # 괄호·따옴표가 열린 채 끝났다 — 그것이 열리기 전에 끝난 문장까지만 남긴다.
        ends = [end for end in ends if end <= opener]
    return ""


def clean(text: str, guard: Guard | None = None) -> tuple[str, frozenset[str]]:
    """잘못 섞인 문자가 든 부분을 뺀 글과, 걸러낸 문자 체계 이름을 돌려준다.

    걸러낼 것이 없으면 받은 글을 그대로 돌려준다. 걸러낼 때도 손대지 않은 줄은 공백까지
    그대로 둔다.
    """

    bad, wrong = _wrong(text, guard or Guard())
    if not bad:
        return text, frozenset()
    out: list[str] = []
    dropped = False
    offset = 0
    cursor = 0
    for line in text.split("\n"):
        end = offset + len(line)
        while cursor < len(bad) and bad[cursor] < offset:
            cursor += 1
        hit = cursor < len(bad) and bad[cursor] < end
        first = bad[cursor] - offset if hit else -1
        offset = end + 1
        if not hit:
            blank = not line.strip()
            if blank and dropped and (not out or not out[-1].strip()):
                continue  # 줄을 뺀 자리에 빈 줄이 겹치지 않게 한다.
            out.append(line)
            if not blank:
                dropped = False
            continue
        kept = _keep_before(line, first)
        if kept:
            out.append(kept)
            dropped = False
        else:
            dropped = True
    return "\n".join(out).strip(), wrong


class StreamFilter:
    """스트리밍 토큰에서 잘못 섞인 문자부터 그 줄 끝까지를 가린다.

    토큰은 답변이 끝나기 전에 화면에 나가므로 지금까지 온 글만 보고 정한다. 끝난 답변은
    ``clean`` 으로 다시 걸러 메시지로 보내고, 화면은 그 메시지로 바꿔 그린다.
    """

    def __init__(self, guard: Guard | None = None) -> None:
        self._guard = guard or Guard()
        self.reset()

    def reset(self) -> None:
        self._hangul = 0
        self._latin = 0
        self._counts: Counter[str] = Counter()
        self._hiding = False
        self._held = ""  # 낱자로는 허용하는 글자 — 다음 글자를 보고 정한다.

    def feed(self, delta: str) -> str:
        out: list[str] = []
        for char in delta:
            if self._hiding:
                if char == "\n":
                    self._hiding = False
                    out.append(char)
                continue
            script = script_of(char)
            if self._held:
                held, self._held = self._held, ""
                if script and script == script_of(held):
                    self._hiding = True
                    continue
                out.append(held)
            if not script or script in self._guard.allowed:
                self._hangul += _is_hangul(char)
                self._latin += _is_latin(char)
                out.append(char)
            elif not self._guard.korean and self._counts[script] >= max(
                self._hangul, self._latin
            ):
                # 한글 없는 질문에 지금까지 이 문자가 한글·라틴 문자보다 많다 — 그 언어로
                # 쓰는 답일 수 있어 끝난 뒤에 가린다. 한국어로 물은 고객에게는 답 첫머리의
                # 잡음도 잠깐이라도 보이지 않게 바로 가린다(다른 언어의 답은 끝난 뒤 한꺼번에
                # 보인다).
                self._counts[script] += 1
                out.append(char)
            elif script in _SYMBOL_WHEN_ALONE:
                self._held = char
            else:
                self._hiding = True
        return "".join(out)
