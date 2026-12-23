"""고객 안내 지식 검색 — 에이전트가 절차·비용·서류·용어 질문에 근거를 두고 답하게 한다.

두 출처를 한 번에 찾는다.

- 집핀 공개 FAQ: DB ``faqs`` 의 공개 행. ``/faq`` 페이지와 같은 내용이라 FAQ 를 고치면
  답변도 따라간다.
- 서비스 안내 지식: ``service_knowledge.json``. 워크 저장소의 채널톡 도큐먼트 FAQ 미러
  (``docs/채널톡-ALF-지식-QA.md``)를 이 화면에 맞게 옮긴 것이다. 채널 전용 표현(신청
  페이지 주소, 상담 채팅 첨부)은 빼고 사실만 남겼다. 원고가 바뀌면 이 파일도 맞춘다.

검색은 글자 두 개 단위(bigram) 겹침에 드문 조각일수록 무게를 주는 방식이다. 형태소
분석기 없이도 "사용승인 안 받으면요?" 같은 구어·오타 섞인 질문을 등록된 질문에 맞춘다.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..logging import get_logger

log = get_logger("zippin.agent.knowledge")

MAX_RESULTS = 4
MAX_ANSWER_CHARS = 1400
# 이 점수 아래는 우연히 겹친 조각으로 본다(테스트의 실제 문의 문장으로 맞춘 값).
MIN_SCORE = 0.2
_FAQ_TTL_SECONDS = 600.0

# 고객이 섞어 쓰는 말을 등록된 표현으로 맞춘다(채널톡 지침의 오타·구어 대응과 같은 목록).
_SYNONYMS = (
    ("사용승인", "사용검사"),
    ("사용허가", "사용검사"),
    ("베란다", "발코니"),
    ("방화글라스", "방화유리"),
    ("행여가", "행위허가"),
    ("샷시", "샤시"),
    ("새시", "샤시"),
    ("섀시", "샤시"),
)

_DATA_PATH = Path(__file__).with_name("service_knowledge.json")


@dataclass(frozen=True)
class Entry:
    key: str
    source: str  # "service" | "faq"
    question: str
    answer: str
    variants: tuple[str, ...] = ()
    note: str = ""
    link: str = ""


def _grams(text: str) -> frozenset[str]:
    folded = unicodedata.normalize("NFC", text).casefold()
    for said, canonical in _SYNONYMS:
        folded = folded.replace(said, canonical)
    compact = re.sub(r"[\W_]+", "", folded)
    if len(compact) < 2:
        return frozenset({compact}) if compact else frozenset()
    return frozenset(compact[i : i + 2] for i in range(len(compact) - 1))


@dataclass
class Index:
    """항목 목록으로 만든 검색 색인. 출처가 바뀌면 새로 만든다."""

    entries: list[Entry]
    _titles: list[tuple[frozenset[str], ...]] = field(default_factory=list, repr=False)
    _bodies: list[frozenset[str]] = field(default_factory=list, repr=False)
    _idf: dict[str, float] = field(default_factory=dict, repr=False)
    _rare: float = field(default=1.0, repr=False)

    def __post_init__(self) -> None:
        self._titles = [
            tuple(_grams(title) for title in (entry.question, *entry.variants))
            for entry in self.entries
        ]
        self._bodies = [_grams(entry.answer) for entry in self.entries]
        seen: dict[str, int] = {}
        for titles, body in zip(self._titles, self._bodies, strict=True):
            for gram in frozenset().union(body, *titles):
                seen[gram] = seen.get(gram, 0) + 1
        total = max(len(self.entries), 1)
        self._idf = {gram: math.log(1 + total / count) for gram, count in seen.items()}
        self._rare = math.log(1 + total)

    def _weight(self, grams: frozenset[str]) -> float:
        return sum(self._idf.get(gram, self._rare) for gram in grams)

    def search(self, query: str, *, limit: int = MAX_RESULTS) -> list[Entry]:
        asked = _grams(query)
        asked_weight = self._weight(asked)
        if not asked_weight:
            return []
        scored: list[tuple[float, int]] = []
        for position, (titles, body) in enumerate(
            zip(self._titles, self._bodies, strict=True)
        ):
            best = 0.0
            for title in titles:
                title_weight = self._weight(title)
                if not title_weight:
                    continue
                shared = self._weight(asked & title)
                # 짧은 질문은 서로 닮은 정도로, 상황을 길게 쓴 질문은 등록 질문이 그
                # 안에 얼마나 들어 있는지로 본다.
                best = max(
                    best,
                    2 * shared / (asked_weight + title_weight),
                    0.85 * shared / title_weight if len(title) >= 4 else 0.0,
                )
            score = best + 0.3 * self._weight(asked & body) / asked_weight
            if score >= MIN_SCORE:
                scored.append((score, position))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [self.entries[position] for _, position in scored[:limit]]


def service_entries() -> list[Entry]:
    raw = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    return [
        Entry(
            key=item["id"],
            source="service",
            question=item["question"],
            answer=item["answer"],
            variants=tuple(item.get("variants") or ()),
            note=item.get("note", ""),
        )
        for item in raw["entries"]
    ]


def faq_entries(rows: list[dict[str, Any]]) -> list[Entry]:
    entries: list[Entry] = []
    for row in rows:
        question = str(row.get("question") or "").strip()
        answer = str(row.get("answer") or "").strip()
        if not question or not answer:
            continue
        if len(answer) > MAX_ANSWER_CHARS:
            answer = answer[:MAX_ANSWER_CHARS].rstrip() + " …"
        entries.append(
            Entry(
                key=f"faq-{row.get('id')}",
                source="faq",
                question=question,
                answer=answer,
                link=f"/faq/{row['id']}" if row.get("id") is not None else "",
            )
        )
    return entries


_cached: tuple[float, Index] | None = None
_lock = asyncio.Lock()


async def current_index() -> Index:
    """서비스 지식 + 공개 FAQ 색인. FAQ 는 10분마다 다시 읽는다.

    FAQ 를 읽지 못해도 서비스 지식만으로 답한다 — 지식 조회가 대화를 막지 않게.
    """

    global _cached
    now = time.monotonic()
    if _cached and now - _cached[0] < _FAQ_TTL_SECONDS:
        return _cached[1]
    async with _lock:
        if _cached and now - _cached[0] < _FAQ_TTL_SECONDS:
            return _cached[1]
        from ..services import faq as faq_service

        try:
            rows = await faq_service.list_published_faqs()
        except Exception as exc:  # noqa: BLE001 — 어떤 DB 오류든 서비스 지식으로 물러난다.
            log.warning("agent_knowledge_faq_unavailable", error=type(exc).__name__)
            if _cached:
                return _cached[1]
            return Index(service_entries())
        index = Index([*faq_entries(rows), *service_entries()])
        _cached = (now, index)
        return index


def reset_cache() -> None:
    global _cached
    _cached = None


async def search(query: str) -> dict[str, Any]:
    """도구가 모델에 돌려주는 모양으로 찾은 안내를 낸다."""

    found = (await current_index()).search(query)
    if not found:
        return {
            "ok": True,
            "results": [],
            "guidance": (
                "등록된 안내에서 찾지 못했어요. 금액·기간·조건을 지어내지 말고 아는 범위의 "
                "일반 설명만 하거나, 담당자 상담으로 확인할 수 있다고 안내하세요."
            ),
        }
    results = []
    for entry in found:
        item = {
            "source": "집핀 FAQ" if entry.source == "faq" else "서비스 안내",
            "question": entry.question,
            "answer": entry.answer,
        }
        if entry.note:
            item["note"] = entry.note
        if entry.link:
            item["link"] = entry.link
        results.append(item)
    return {"ok": True, "results": results}
