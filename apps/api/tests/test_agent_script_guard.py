"""답변에 섞인 다른 문자 체계의 글자 — 운영 세션에서 실제로 나온 문장으로 잠근다.

2026-12 운영 답변: "아래에서 우리 집 주소를 선택해 주세요. адрес തിരഞ്ഞെടումը?"
(키릴·말라얄람·아르메니아 문자가 한 구절에 뒤섞임). 프롬프트 지시로는 막지 못했다.
"""

from __future__ import annotations

import json
import time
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
S = "адрес"


@pytest.fixture
def fake(monkeypatch) -> FakeMainFlowDb:
    return install_main_flow_fake(monkeypatch)


def test_production_sentence_loses_only_the_garbled_part() -> None:
    cleaned, removed = script_guard.clean(GARBLED)
    assert cleaned == CLEAN
    assert removed == {"CYRILLIC", "MALAYALAM", "ARMENIAN"}


def test_line_is_cut_before_the_stray_letter_so_meaning_cannot_flip() -> None:
    # 글자만 지우면 "이 벽은 철거하면 돼요."가 남는다 — 뜻이 뒤집힌 안내는 내보내지 않는다.
    # 잘못 섞인 글자 뒤는 믿지 않고, 그 앞에서 온전히 끝난 문장까지만 남긴다.
    text = (
        "이 벽은 내력벽 후보예요. 이 벽은 철거하면 нельзя 돼요. 전문가 확인이 필요해요."
    )
    assert script_guard.clean(text)[0] == "이 벽은 내력벽 후보예요."
    # 인용문 뒤의 부정("…라고 단정할 수는 없어요")이 빠진 문장을 남기지 않는다.
    assert (
        script_guard.clean(f"“철거해도 됩니다.” 라고 단정할 수는 없어요 {S}.")[0] == ""
    )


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
        # 위첨자·장음 부호 같은 꾸밈 글자는 홀로 문자 체계를 말해 주지 않는다.
        "xⁿ 은 거듭제곱이에요. ˇ 표시와 ー 는 그대로예요.",
    ],
)
def test_ordinary_korean_answers_are_returned_untouched(text: str) -> None:
    assert script_guard.clean(text) == (text, frozenset())
    stream = script_guard.StreamFilter()
    assert "".join(stream.feed(char) for char in text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 목록 번호·머리표·약어·날짜의 점은 문장 끝이 아니다 — 조각을 남기지 않는다.
        (f"**1. 도면 준비** {S}\n평면도를 준비해요.", "평면도를 준비해요."),
        (f"### 1. 도면 {S}\n평면도를 준비해요.", "평면도를 준비해요."),
        (f"가. 도면 {S}\n나. 동의서", "나. 동의서"),
        (f"Q. 확장도 되나요?\nA. 네, 가능해요 {S}", "Q. 확장도 되나요?"),
        (f"1단계. 도면 {S}\n2단계. 동의서", "2단계. 동의서"),
        (f"2026. 12. 24. 까지 {S} 접수해 주세요.", ""),
        (f"대표 전화(Tel. 02-749-7405 {S})로 연락해 주세요.", ""),
        (f"1. 도면 {S}. 관리사무소에서 받을 수 있어요.\n2. 동의서", "2. 동의서"),
        (
            "준비할 것:\n1. 도면 адрес\n2. 동의서\n- 사진 ภาษาไทย\n- 계약서",
            "준비할 것:\n2. 동의서\n- 계약서",
        ),
        # 굵게·괄호·따옴표가 열린 채 끝나지 않는다.
        (
            f"**이 벽은 내력벽이에요. 철거하면 {S} 안 돼요.** 다음 문장이에요.",
            "**이 벽은 내력벽이에요.**",
        ),
        (
            f"철거할 수 있어요. (단, 내력벽이면 안 돼요. {S} 확인하세요.) 끝이에요.",
            "철거할 수 있어요.",
        ),
        (f"상담원이 “가능해요. {S} 하지만 확인이 필요해요.”라고 했어요.", ""),
        (f"**중요 {S}.** 다음 문장이에요.", ""),
        # 이모지로 끝난 문장, 공백 없이 붙은 잡음.
        (f"안녕하세요!😊 주소를 {S} 선택해 주세요.", "안녕하세요!😊"),
        (f"주소를 선택해 주세요.{S}", "주소를 선택해 주세요."),
        # 표의 행은 중간에서 자르지 않는다.
        (
            f"| 항목 | 내용 |\n|---|---|\n| 가능해요. {S} | 네 |\n| 비용 | 33만원 |",
            "| 항목 | 내용 |\n|---|---|\n| 비용 | 33만원 |",
        ),
        # 줄을 뺀 자리에 빈 줄이 겹치지 않는다.
        (
            f"문단 하나예요.\n\n{S} 문단\n\n문단 셋이에요.",
            "문단 하나예요.\n\n문단 셋이에요.",
        ),
        # 낱자 기호는 두고, 낱말로 이어진 그리스 문자는 거른다. 반각 가나도 거른다.
        ("주소 διεύθυνση 를 골라 주세요. 다음이에요.", ""),
        ("주소를 선택해 주세요. ｱﾄﾞﾚｽ ｾﾝﾀｸ?", "주소를 선택해 주세요."),
    ],
)
def test_no_fragment_or_open_markup_is_left_behind(text: str, expected: str) -> None:
    assert script_guard.clean(text)[0] == expected


def test_untouched_lines_keep_their_indentation_and_line_breaks() -> None:
    nested = "1. 준비\n   - 평면도\n   - 단면도\n2. 신청\n    - 구청 방문"
    assert script_guard.clean(f"{nested}\n\n{S} 끝.")[0] == nested
    # 마크다운 줄바꿈(줄 끝 공백 두 칸)도 그대로 둔다.
    assert script_guard.clean(f"첫째 줄  \n둘째 줄  \n{S} 셋째 줄")[0] == (
        "첫째 줄  \n둘째 줄"
    )


def test_customer_language_is_respected() -> None:
    russian = (
        "Да, это возможно. Нужно разрешение (행위허가). "
        "Потом подайте заявление в районную администрацию."
    )
    asked_in_russian = script_guard.guard_for("Можно ли снести стену?")
    assert script_guard.clean(russian, asked_in_russian) == (russian, frozenset())
    # 고객이 직접 쓴 낱말을 되받아 설명하는 답.
    quoted = "'ремонт'는 러시아어로 수리를 뜻해요."
    assert (
        script_guard.clean(quoted, script_guard.guard_for("'ремонт'이 뭐예요?"))[0]
        == quoted
    )
    # 한글이 없는 질문(영어·버튼)에는 언어를 알 수 없다 — 답변을 이루는 문자는 두고
    # 그보다 적게 섞인 문자만 거른다.
    no_hangul = script_guard.guard_for("ok")
    assert script_guard.clean(russian, no_hangul)[0] == russian
    assert script_guard.clean(GARBLED, no_hangul)[0] == CLEAN
    english = f"You need a permit before removing the wall. {S} തിരഞ്ഞെടുക്കുക"
    assert script_guard.has_stray(english)
    assert S not in script_guard.clean(english, no_hangul)[0]


def test_foreign_answer_is_not_wiped_by_a_korean_address_or_kana() -> None:
    # 러시아어로 대화하던 고객이 주소만 한글로 보냈다 — 답변을 지우고 "다시 보내 주세요"를
    # 되풀이하지 않는다.
    russian = (
        "Да, это возможно. Нужно разрешение (행위허가). "
        "Потом подайте заявление в районную администрацию."
    )
    address = script_guard.guard_for("송파구 올림픽로 435 파크리오 101동 1502호")
    assert script_guard.clean(russian, address) == (russian, frozenset())
    # 다만 한국어로 물은 고객에게는 답 첫머리의 잡음도 스트리밍으로 내보내지 않는다.
    assert script_guard.StreamFilter(address).feed("адрес выберите?") == ""
    no_hangul = script_guard.StreamFilter(script_guard.guard_for("ok"))
    assert "".join(no_hangul.feed(char) for char in russian) == russian
    # 짧은 한국어 답에 붙은 잡음은 답변의 언어로 보지 않는다.
    assert script_guard.clean(GARBLED, address)[0] == CLEAN
    # 히라가나·가타카나·장음 부호는 한 문자 체계다.
    japanese = "はい、可能です。ただしリフォームの前に行為許可(행위허가)が必要です。"
    for question in ("壁を撤去できますか?", "ベランダの壁を撤去できますか?"):
        guard = script_guard.guard_for(question)
        assert script_guard.clean(japanese, guard) == (japanese, frozenset())


def test_long_runs_do_not_stall_the_event_loop() -> None:
    started = time.perf_counter()
    for text in (
        "가" + "." * 40000 + "가 " + S,
        "가" + " " * 40000 + "나\n" + S,
        "이 벽은 내력벽이에요. " * 3000 + S,
    ):
        script_guard.clean(text)
    assert time.perf_counter() - started < 2


def test_stream_hides_from_the_stray_letter_to_the_line_end() -> None:
    stream = script_guard.StreamFilter()
    text = GARBLED + " 다음 안내예요.\n둘째 줄 адрес\n셋째 줄이에요."
    shown = "".join(stream.feed(text[i : i + 3]) for i in range(0, len(text), 3))
    assert shown == CLEAN + " \n둘째 줄 \n셋째 줄이에요."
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


class _Agent:
    def __init__(self, content: str) -> None:
        self._content = content

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None):
        return _aiter(
            [
                (
                    "messages",
                    (SimpleNamespace(content=self._content, tool_calls=None), {}),
                ),
                ("updates", {"agent": {"messages": [_answer(self._content)]}}),
            ]
        )


async def _run(fake: FakeMainFlowDb, content: str, *, ui: list[dict[str, Any]]):
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    run = await main_flow.create_agent_run(
        session_id=session["id"], owner_user_id=owner, model="openai:gpt-5.6-luna"
    )
    if ui:
        await main_flow.append_pending_ui(
            run_id=run["id"], components=ui, snapshot=None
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
            user_message="주소 찾아 주세요", agent=_Agent(content)
        )
    ]
    stored = [
        row
        for row in fake.chat_messages.values()
        if row["session_id"] == session["id"] and row["role"] == "assistant"
    ]
    return "".join(frames), stored


async def test_runner_stores_and_sends_only_the_cleaned_answer(
    fake: FakeMainFlowDb,
) -> None:
    sent, stored = await _run(fake, GARBLED, ui=[])
    assert "адрес" not in sent and "തി" not in sent
    assert [row["content"] for row in stored] == [CLEAN]


async def test_card_stands_in_for_a_fully_garbled_answer(
    fake: FakeMainFlowDb,
) -> None:
    # 쓸 수 있는 카드 위에 "같은 질문을 한 번 더 보내 주세요"를 얹지 않는다.
    sent, stored = await _run(fake, "адрес выберите?", ui=[{"kind": "result"}])
    assert "адрес" not in sent
    assert json.dumps(script_guard.FALLBACK)[1:-1] not in sent
    assert script_guard.FALLBACK not in sent
    (row,) = stored
    assert row["content"] == ""
    assert row["ui_components"] == [{"kind": "result"}]
