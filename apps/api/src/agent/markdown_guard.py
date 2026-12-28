"""굵게 표시가 별표 그대로 보이는 자리 고치기 — 순수 모듈.

마크다운(CommonMark)은 ``**`` 가 문장부호와 글자 사이에 끼면 굵게로 읽지 않는다.
``**"확장 가능"**이라고`` 는 닫는 ``**`` 앞이 따옴표, 뒤가 한글이라 별표가 그대로 화면에
나온다. 한국어는 조사가 바로 붙어서 이 모양이 자주 생긴다. 프롬프트로 줄이되, 남는 것은
문장부호를 굵게 밖으로 옮겨 고친다(``"**확장 가능**"이라고``). 글자는 바꾸지 않는다.
"""

from __future__ import annotations

import re
import unicodedata

_BOLD = re.compile(r"\*\*([^*\n]+?)\*\*")


def _punct(char: str) -> bool:
    return unicodedata.category(char)[0] in ("P", "S")


def _word(char: str) -> bool:
    return unicodedata.category(char)[0] in ("L", "N")


def fix_bold(text: str) -> str:
    """굵게로 읽히지 않는 ``**…**`` 의 가장자리 문장부호를 밖으로 옮긴다."""

    if "**" not in text:
        return text

    def repl(match: re.Match[str]) -> str:
        inner = match.group(1)
        if inner != inner.strip() or not inner:
            return match.group(0)  # 공백으로 시작·끝나는 것은 굵게가 아니다.
        before = text[match.start() - 1] if match.start() else " "
        after = text[match.end()] if match.end() < len(text) else " "
        broken = (_punct(inner[0]) and _word(before)) or (
            _punct(inner[-1]) and _word(after)
        )
        if not broken:
            return match.group(0)
        # 따옴표·괄호는 짝이 맞게 양쪽 문장부호를 함께 밖으로 옮긴다.
        lead = trail = ""
        while inner and _punct(inner[0]):
            lead, inner = lead + inner[0], inner[1:]
        while inner and _punct(inner[-1]):
            trail, inner = inner[-1] + trail, inner[:-1]
        if not inner or inner != inner.strip():
            return lead + inner + trail
        return f"{lead}**{inner}**{trail}"

    return _BOLD.sub(repl, text)
