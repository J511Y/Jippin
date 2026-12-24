"""답변에 섞인 다른 문자 체계의 글자 — 운영 세션에서 실제로 나온 문장으로 잠근다.

2026-12 운영 답변: "아래에서 우리 집 주소를 선택해 주세요. адрес തിരഞ്ഞെടումը?"
(키릴·말라얄람·아르메니아 문자가 한 구절에 뒤섞임). 프롬프트 지시로는 막지 못했다.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from src.agent import followups, script_guard
from src.agent.projection import AssistantMessage
from src.agent.runner import AgentRunner, TokenSignal, translate_stream
from src.services import main_flow
from tests._main_flow_db_fake import FakeMainFlowDb, install_main_flow_fake

GARBLED = "아래에서 우리 집 주소를 선택해 주세요. адрес തിരഞ്ഞെടումը?"
CLEAN = "아래에서 우리 집 주소를 선택해 주세요."


@pytest.fixture
def fake(monkeypatch) -> FakeMainFlowDb:
    return install_main_flow_fake(monkeypatch)


def test_production_sentence_loses_only_the_garbled_part() -> None:
    cleaned, removed = script_guard.clean(GARBLED)
    assert cleaned == CLEAN
    assert removed == {"CYRILLIC", "MALAYALAM", "ARMENIAN"}


def test_whole_sentence_goes_so_a_lost_word_cannot_flip_the_meaning() -> None:
    # 글자만 지우면 "이 벽은 철거하면 돼요."가 남는다 — 뜻이 뒤집힌 안내는 내보내지 않는다.
    text = (
        "이 벽은 내력벽 후보예요. 이 벽은 철거하면 нельзя 돼요. 전문가 확인이 필요해요."
    )
    cleaned, _ = script_guard.clean(text)
    assert cleaned == "이 벽은 내력벽 후보예요. 전문가 확인이 필요해요."


@pytest.mark.parametrize(
    "text",
    [
        "창 길이 1.5m 기준으로 330,000원(부가세 포함)이에요.",
        "세움터(www.eais.go.kr)에서 건축물현황도를 발급할 수 있어요.",
        "Φ100 배관과 20㎡ 발코니, 내력벽(耐力壁)을 확인해요. ① 창호 ② 벽",
        "You need a permit (행위허가) before removing the wall.",
        "**중요**: 확인 전에는 철거하지 마세요 🙂\n\n- 도면\n- 동의서",
        # 이모지에 붙는 보이지 않는 선택 부호·키캡 부호는 다른 문자가 아니다.
        "⚠️ 확인 전에는 철거하지 마세요. 1️⃣ 도면 2️⃣ 동의서 ✔️ 준비 끝이에요.",
        "㈜신한이너텍, 20㎡, 3ℓ, 5µm, No. 3, 1½ 배예요.",
    ],
)
def test_ordinary_korean_answers_are_returned_untouched(text: str) -> None:
    assert script_guard.clean(text) == (text, frozenset())
    stream = script_guard.StreamFilter()
    assert "".join(stream.feed(char) for char in text) == text


def test_list_item_and_bold_sentence_leave_no_debris() -> None:
    listed = "준비할 것:\n1. 도면 адрес\n2. 동의서\n- 사진 ภาษาไทย\n- 계약서"
    assert script_guard.clean(listed)[0] == "준비할 것:\n2. 동의서\n- 계약서"
    assert (
        script_guard.clean("**중요 адрес.** 다음 문장이에요.")[0] == "다음 문장이에요."
    )
    # 낱자 기호는 두고, 낱말로 이어진 그리스 문자는 거른다.
    assert (
        script_guard.clean("주소 διεύθυνση 를 골라 주세요. 다음이에요.")[0]
        == "다음이에요."
    )


def test_customer_language_is_respected() -> None:
    russian = "Да, это возможно. Нужно разрешение (행위허가)."
    asked_in_russian = script_guard.guard_for("Можно ли снести стену?")
    assert script_guard.clean(russian, asked_in_russian) == (russian, frozenset())
    # 고객이 직접 쓴 낱말을 되받아 설명하는 답.
    quoted = "'ремонт'는 러시아어로 수리를 뜻해요."
    assert (
        script_guard.clean(quoted, script_guard.guard_for("'ремонт'이 뭐예요?"))[0]
        == quoted
    )
    # 한글이 없는 질문(영어·버튼)에는 언어를 알 수 없다 — 한글보다 적게 섞인 문자만 거른다.
    no_hangul = script_guard.guard_for("ok")
    assert script_guard.clean(russian, no_hangul)[0] == russian
    assert script_guard.clean(GARBLED, no_hangul)[0] == CLEAN


def test_stream_hides_from_the_stray_letter_to_the_sentence_end() -> None:
    stream = script_guard.StreamFilter()
    text = GARBLED + " 다음 안내예요.\n둘째 줄 адрес\n셋째 줄이에요."
    shown = "".join(stream.feed(text[i : i + 3]) for i in range(0, len(text), 3))
    assert shown == CLEAN + " 다음 안내예요.\n둘째 줄 \n셋째 줄이에요."
    stream.reset()
    assert stream.feed("새 답변이에요.") == "새 답변이에요."


def test_followup_buttons_reject_stray_scripts() -> None:
    assert followups.sanitize(
        ["행위허가는 어떻게 받나요?", "주소 адрес 는요?", "비용은 얼마나 드나요?"]
    ) == ["행위허가는 어떻게 받나요?", "비용은 얼마나 드나요?"]


async def _aiter(items: list[Any]):
    for item in items:
        yield item


def _answer(content: str, **extra: Any) -> SimpleNamespace:
    return SimpleNamespace(
        content=content,
        tool_calls=extra.pop("tool_calls", []),
        id="ai1",
        type="ai",
        **extra,
    )


async def test_translate_stream_cleans_tokens_and_the_final_message() -> None:
    chunks = [
        ("messages", (SimpleNamespace(content=GARBLED[:24], tool_calls=None), {})),
        ("messages", (SimpleNamespace(content=GARBLED[24:], tool_calls=None), {})),
        (
            "updates",
            {"agent": {"messages": [_answer(GARBLED + "\n\n§ 비용은 얼마나 드나요?")]}},
        ),
    ]
    signals = [s async for s in translate_stream(_aiter(chunks), tool_kinds={})]
    tokens = "".join(s.delta for s in signals if isinstance(s, TokenSignal))
    assert tokens.strip() == CLEAN
    (message,) = [s for s in signals if isinstance(s, AssistantMessage)]
    assert message.content == CLEAN
    assert message.suggested_questions == ["비용은 얼마나 드나요?"]


async def test_fully_garbled_final_answer_asks_the_customer_to_resend() -> None:
    garbled = "адрес выберите?\n\n§ 비용은 얼마나 드나요?\n§ 기간은 얼마나 걸리나요?"
    chunks = [("updates", {"agent": {"messages": [_answer(garbled)]}})]
    signals = [s async for s in translate_stream(_aiter(chunks), tool_kinds={})]
    (message,) = [s for s in signals if isinstance(s, AssistantMessage)]
    assert message.content == script_guard.FALLBACK
    # 답이 지워졌는데 이어 물을 질문만 남지 않는다.
    assert message.suggested_questions == []
    assert not script_guard.has_stray(script_guard.FALLBACK)


async def test_garbled_text_beside_a_tool_call_is_dropped_without_a_placeholder() -> (
    None
):
    call = {"id": "tc1", "name": "search_address", "args": {"query": "파크리오"}}
    chunks = [
        (
            "updates",
            {"agent": {"messages": [_answer("адрес выберите?", tool_calls=[call])]}},
        )
    ]
    signals = [s async for s in translate_stream(_aiter(chunks), tool_kinds={})]
    assert not [s for s in signals if isinstance(s, AssistantMessage)]


async def test_runner_stores_and_sends_only_the_cleaned_answer(
    fake: FakeMainFlowDb,
) -> None:
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    run = await main_flow.create_agent_run(
        session_id=session["id"], owner_user_id=owner, model="openai:gpt-5.6-luna"
    )

    class _Agent:
        def astream(self, payload: Any, config: Any = None, stream_mode: Any = None):
            return _aiter(
                [
                    (
                        "messages",
                        (SimpleNamespace(content=GARBLED, tool_calls=None), {}),
                    ),
                    ("updates", {"agent": {"messages": [_answer(GARBLED)]}}),
                ]
            )

    runner = AgentRunner(
        session_id=session["id"],
        owner_user_id=owner,
        owner_is_anonymous=False,
        run_id=run["id"],
    )
    frames = [
        frame
        async for frame in runner.stream(
            user_message="주소 찾아 주세요", agent=_Agent()
        )
    ]
    sent = "".join(frames)
    assert "адрес" not in sent and "തി" not in sent
    stored = [
        row["content"]
        for row in fake.chat_messages.values()
        if row["session_id"] == session["id"] and row["role"] == "assistant"
    ]
    assert stored == [CLEAN]
