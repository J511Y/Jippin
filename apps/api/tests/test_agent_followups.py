"""이어서 물을 질문 — 에이전트가 만들고 서버가 검증해 그 답변에만 붙인다."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from src.agent import followups
from src.agent.projection import AssistantMessage, ToolStart
from src.agent.prompts import SYSTEM_PROMPT
from src.agent.runner import AgentRunner, ContinueTurn, translate_stream
from src.agent.tools import SILENT_TOOLS, TOOL_KINDS, RunContext, build_tools
from src.schemas.agent import AgentMessageItem
from src.services import main_flow, session_activity
from tests._main_flow_db_fake import FakeMainFlowDb, install_main_flow_fake

QUESTIONS = ["어떤 도면을 준비하면 되나요?", "행위허가는 어떻게 받나요?"]


@pytest.fixture
def fake(monkeypatch) -> FakeMainFlowDb:
    return install_main_flow_fake(monkeypatch)


# --- 검증 ---------------------------------------------------------------------


def test_sanitize_keeps_two_to_three_short_plain_questions() -> None:
    raw = [
        "  어떤 도면을   준비하면 되나요? ",
        "어떤 도면을 준비하면 되나요?",  # 중복
        "행위허가는 어떻게 받나요?",
        "비용은 얼마나 드나요?",
        "공사 기간은 얼마나 걸리나요?",  # 네 번째는 버린다
    ]
    assert followups.sanitize(raw) == [
        "어떤 도면을 준비하면 되나요?",
        "행위허가는 어떻게 받나요?",
        "비용은 얼마나 드나요?",
    ]


@pytest.mark.parametrize(
    "bad",
    [
        "자세한 건 https://example.com 에서 볼 수 있나요?",
        "www.example.com 은 뭔가요?",
        "**행위허가**는 어떻게 받나요?",
        "[링크](x) 어떻게 받나요?",
        "- 행위허가는 어떻게 받나요?",
        "1. 행위허가는 어떻게 받나요?",
        "행위허가는\n어떻게 받나요?",
        "What documents do I need?",
        "가" * 31,
        "",
        "   ",
        None,
        3,
        {"q": "행위허가는 어떻게 받나요?"},
    ],
)
def test_sanitize_drops_unsafe_or_malformed_items(bad: Any) -> None:
    assert followups.sanitize([bad, *QUESTIONS]) == QUESTIONS
    # 하나만 남으면 아무것도 보여 주지 않는다.
    assert followups.sanitize([bad, QUESTIONS[0]]) == []


def test_sanitize_rejects_non_lists_and_the_question_just_asked() -> None:
    assert followups.sanitize("행위허가는 어떻게 받나요?") == []
    assert followups.sanitize(None) == []
    assert followups.sanitize({"questions": QUESTIONS}) == []
    assert followups.sanitize(QUESTIONS, asked="행위허가는 어떻게 받나요") == []
    third = "비용은 얼마나 드나요?"
    assert followups.sanitize([*QUESTIONS, third], asked=QUESTIONS[1]) == [
        QUESTIONS[0],
        third,
    ]
    assert len(max(QUESTIONS, key=len)) <= followups.MAX_LENGTH


def test_allowed_after_plain_answers_only() -> None:
    assert followups.allowed_after("비내력벽은 철거할 수 있어요.", [])
    assert not followups.allowed_after("어느 벽을 철거하시나요?", [])
    assert not followups.allowed_after("어느 벽인가요？ ", None)
    assert not followups.allowed_after("아래에서 골라 주세요.", [{"type": "X"}])
    assert not followups.allowed_after("  ", [])


# --- 표식 줄 ------------------------------------------------------------------


def test_split_marker_takes_trailing_lines_off_the_answer() -> None:
    body = "비내력벽은 철거할 수 있어요.\n\n- 다만 허가가 필요해요."
    text = f"{body}\n\n§ {QUESTIONS[0]}\n  § {QUESTIONS[1]}\n"
    assert followups.split_marker(text) == (body, QUESTIONS)
    # 한 줄에 | 로 이어 적어도 받는다.
    assert followups.split_marker(f"{body}\n§ {' | '.join(QUESTIONS)}") == (
        body,
        QUESTIONS,
    )
    # 줄 처음이 아닌 § 와 표식 없는 답변은 건드리지 않는다.
    assert followups.split_marker("건축법 § 11 을 봐요.") == (
        "건축법 § 11 을 봐요.",
        [],
    )
    assert followups.split_marker(body) == (body, [])


def test_marker_filter_hides_the_tail_across_token_boundaries() -> None:
    hide = followups.MarkerFilter()
    deltas = ["철거할 수 ", "있어요.\n", "\n ", "§ 행위허가는", " 어떻게 받나요?\n§ 또"]
    assert "".join(hide.feed(d) for d in deltas) == "철거할 수 있어요.\n\n "
    hide.reset()
    assert hide.feed("법 § 11") == "법 § 11"


# --- 도구 등록 ----------------------------------------------------------------


async def _tools(fake: FakeMainFlowDb, message: str = "") -> dict[str, Any]:
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    run = await main_flow.create_agent_run(
        session_id=session["id"], owner_user_id=owner, model="openai:gpt-5.6-luna"
    )
    ctx = RunContext()
    ctx.user_message = message
    tools = build_tools(
        session_id=session["id"],
        run_id=run["id"],
        owner_user_id=owner,
        owner_is_anonymous=False,
        run_context=ctx,
        settings=SimpleNamespace(work_floorplan_enabled=True),
    )
    return {t.name: t for t in tools}


async def test_tool_validates_and_ends_the_turn_without_a_card(
    fake: FakeMainFlowDb,
) -> None:
    tools = await _tools(fake, message=QUESTIONS[0])
    tool = tools[followups.TOOL_NAME]
    # 실행 뒤 모델을 다시 부르지 않는다(턴당 LLM 호출 1회).
    assert tool.return_direct is True
    assert await tool.ainvoke({"questions": [*QUESTIONS, "비용은 얼마나 드나요?"]}) == {
        "ok": True,
        "accepted": 2,  # 방금 한 질문은 제외
    }
    assert await tool.ainvoke({"questions": ["https://a.b 인가요?"]}) == {
        "ok": False,
        "error_code": "FOLLOWUPS_REJECTED",
    }
    # 카드(A2UI) 버퍼를 건드리지 않는다.
    assert not any(run.get("pending_ui") for run in fake.agent_runs.values())


def test_tool_is_registered_but_never_a_customer_visible_step() -> None:
    assert TOOL_KINDS[followups.TOOL_NAME] == "render"
    assert followups.TOOL_NAME in SILENT_TOOLS
    assert followups.TOOL_NAME not in session_activity.LABELS
    assert followups.TOOL_NAME in SYSTEM_PROMPT


# --- 스트림 번역 --------------------------------------------------------------


def _ai(text: str, *calls: dict[str, Any], msg_id: str = "ai1") -> SimpleNamespace:
    return SimpleNamespace(content=text, tool_calls=list(calls), id=msg_id, type="ai")


def _suggest(questions: Any = None, call_id: str = "fu1") -> dict[str, Any]:
    return {
        "id": call_id,
        "name": followups.TOOL_NAME,
        "args": {"questions": QUESTIONS if questions is None else questions},
    }


def _tool_result(call_id: str = "fu1") -> SimpleNamespace:
    return SimpleNamespace(
        tool_call_id=call_id,
        content=json.dumps({"ok": True, "accepted": 2}),
        status="success",
        artifact=None,
    )


async def _aiter(items: list[Any]):
    for item in items:
        yield item


async def _signals(*messages: Any) -> list[Any]:
    chunks = [("updates", {"agent": {"messages": [m]}}) for m in messages]
    return [s async for s in translate_stream(_aiter(chunks), tool_kinds=TOOL_KINDS)]


async def test_translate_attaches_questions_to_the_answer_in_the_same_response() -> (
    None
):
    signals = await _signals(_ai("비내력벽은 철거할 수 있어요.", _suggest()))
    assert [type(s) for s in signals] == [ToolStart, AssistantMessage]
    assert signals[0].tool_kind == "render"
    assert signals[1].suggested_questions == QUESTIONS


async def test_translate_continues_when_called_without_an_answer_or_with_other_tools() -> (
    None
):
    alone = await _signals(_ai("", _suggest()))
    assert [type(s) for s in alone] == [ToolStart, ContinueTurn]

    other = {"id": "tc1", "name": "search_address", "args": {"keyword": "가상"}}
    mixed = await _signals(_ai("찾아볼게요.", other, _suggest()))
    assert [type(s) for s in mixed] == [
        ToolStart,
        ToolStart,
        AssistantMessage,
        ContinueTurn,
    ]
    assert mixed[2].suggested_questions == []

    plain = await _signals(_ai("비내력벽은 철거할 수 있어요."))
    assert [type(s) for s in plain] == [AssistantMessage]
    assert plain[0].suggested_questions == []


async def test_translate_reads_questions_from_marker_lines_and_hides_tokens() -> None:
    answer = "비내력벽은 철거할 수 있어요."
    text = f"{answer}\n\n§ {QUESTIONS[0]}\n§ {QUESTIONS[1]}"
    chunks = [
        ("messages", (SimpleNamespace(content=part, type="ai", tool_calls=[]), {}))
        for part in (answer, "\n\n§ ", QUESTIONS[0])
    ] + [("updates", {"agent": {"messages": [_ai(text)]}})]
    signals = [s async for s in translate_stream(_aiter(chunks), tool_kinds=TOOL_KINDS)]
    assert [getattr(s, "delta", None) for s in signals[:-1]] == [answer, "\n\n"]
    assert isinstance(signals[-1], AssistantMessage)
    assert signals[-1].content == answer
    assert signals[-1].suggested_questions == QUESTIONS


async def test_runner_attaches_marker_questions_without_a_tool_call(
    fake: FakeMainFlowDb,
) -> None:
    answer = "비내력벽은 철거할 수 있어요."
    text = f"{answer}\n\n§ {QUESTIONS[0]}\n§ {QUESTIONS[1]}"
    agent = _FakeAgent([("updates", {"agent": {"messages": [_ai(text)]}})])
    session_id, owner, events, _ = await _run(fake, agent)

    messages = [data for ev, data in events if ev == "message"]
    assert messages[0]["content"] == answer
    assert messages[0]["suggested_questions"] == QUESTIONS
    assert not fake.chat_tool_calls
    history = await _history(session_id, owner)
    assert history[-1].content == answer
    assert history[-1].suggested_questions == QUESTIONS


# --- 런너: SSE + 영속 + 복원 ---------------------------------------------------


class _FakeAgent:
    def __init__(self, *passes: list[Any]) -> None:
        self._passes = list(passes)
        self.inputs: list[Any] = []

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None):
        self.inputs.append(payload)
        return _aiter(self._passes.pop(0))


def _parse(frames: list[str]) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for frame in frames:
        if frame.startswith(":"):
            continue
        lines = frame.strip().split("\n")
        events.append(
            (lines[0][len("event: ") :], json.loads(lines[1][len("data: ") :]))
        )
    return events


async def _run(
    fake: FakeMainFlowDb, agent: Any, user_message: str = "벽을 철거해도 되나요"
) -> tuple[uuid.UUID, uuid.UUID, list[tuple[str, dict[str, Any]]], AgentRunner]:
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    run = await main_flow.create_agent_run(
        session_id=session["id"], owner_user_id=owner, model="openai:gpt-5.6-luna"
    )
    runner = AgentRunner(
        session_id=session["id"],
        owner_user_id=owner,
        owner_is_anonymous=False,
        run_id=run["id"],
    )
    frames = [f async for f in runner.stream(user_message=user_message, agent=agent)]
    return session["id"], owner, _parse(frames), runner


def _turn(message: Any, call_id: str = "fu1") -> list[Any]:
    return [
        ("updates", {"agent": {"messages": [message]}}),
        ("updates", {"tools": {"messages": [_tool_result(call_id)]}}),
    ]


async def _history(session_id: uuid.UUID, owner: uuid.UUID) -> list[AgentMessageItem]:
    rows = await main_flow.list_session_chat_messages(
        session_id=session_id, owner_user_id=owner
    )
    return [AgentMessageItem.model_validate(row) for row in rows]


async def test_runner_sends_persists_and_restores_questions(
    fake: FakeMainFlowDb,
) -> None:
    answer = "비내력벽은 철거할 수 있어요."
    agent = _FakeAgent(_turn(_ai(answer, _suggest())))
    session_id, owner, events, _ = await _run(fake, agent)

    # 그래프는 한 번만 돈다. 추천 질문 도구는 진행 단계로 알리지 않는다.
    assert len(agent.inputs) == 1
    assert not [data for ev, data in events if ev == "tool_step"]
    messages = [data for ev, data in events if ev == "message"]
    assert len(messages) == 1
    assert messages[0]["content"] == answer
    assert messages[0]["suggested_questions"] == QUESTIONS
    assert messages[0]["ui_components"] == []
    assert messages[0]["schema_version"] == "1.1.0"
    assert events[-1] == ("done", {**events[-1][1], "run_status": "succeeded"})

    # 메시지 metadata 에 함께 저장된다(DB 스키마 변경 없음).
    saved = [r for r in fake.chat_messages.values() if r["role"] == "assistant"]
    assert saved[0]["metadata"][followups.METADATA_KEY] == QUESTIONS
    # 원장에는 남되 인자 값은 저장하지 않는다. 지난 작업 목록에는 나오지 않는다.
    calls = list(fake.chat_tool_calls.values())
    assert [c["tool_name"] for c in calls] == [followups.TOOL_NAME]
    assert calls[0]["input"] == {"questions": "[redacted]"}
    assert calls[0]["status"] == "succeeded"

    # 새로고침 복원: 같은 질문이 그 답변에 붙어 돌아온다. 사용자 행에는 없다.
    history = await _history(session_id, owner)
    assert [(m.role, m.suggested_questions) for m in history] == [
        ("user", []),
        ("assistant", QUESTIONS),
    ]


async def test_restore_ignores_client_supplied_or_tampered_metadata(
    fake: FakeMainFlowDb,
) -> None:
    session_id, owner, _, _ = await _run(
        fake, _FakeAgent([("updates", {"agent": {"messages": [_ai("안내예요.")]}})])
    )
    for row in fake.chat_messages.values():
        row["metadata"] = {
            **row["metadata"],
            followups.METADATA_KEY: (
                QUESTIONS
                if row["role"] == "user"
                else ["https://evil.example 가 볼까요?", QUESTIONS[0]]
            ),
        }
    assert [m.suggested_questions for m in await _history(session_id, owner)] == [
        [],
        [],
    ]


@pytest.mark.parametrize("case", ["card", "asks_back", "invalid", "handoff"])
async def test_runner_drops_questions_when_something_else_is_in_the_way(
    fake: FakeMainFlowDb, monkeypatch, case: str
) -> None:
    text = "어느 벽을 철거하시나요?" if case == "asks_back" else "안내해 드릴게요."
    questions = ["https://a.b 인가요?"] if case == "invalid" else None
    agent = _FakeAgent(_turn(_ai(text, _suggest(questions))))

    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=False, judgment_schema_version=None
    )
    run = await main_flow.create_agent_run(
        session_id=session["id"], owner_user_id=owner, model="openai:gpt-5.6-luna"
    )
    runner = AgentRunner(
        session_id=session["id"],
        owner_user_id=owner,
        owner_is_anonymous=False,
        run_id=run["id"],
    )
    if case == "card":
        runner._run_context.pending_ui_components.append({"type": "Notice"})
    if case == "handoff":
        runner._run_context.handoff_requested = True
    events = _parse([f async for f in runner.stream(user_message="질문", agent=agent)])

    message = next(data for ev, data in events if ev == "message")
    assert "suggested_questions" not in message
    saved = [r for r in fake.chat_messages.values() if r["role"] == "assistant"]
    assert followups.METADATA_KEY not in saved[0]["metadata"]
    assert len(agent.inputs) == 1


async def test_runner_continues_once_when_the_tool_ended_the_turn_without_an_answer(
    fake: FakeMainFlowDb,
) -> None:
    answer = "비내력벽은 철거할 수 있어요."
    agent = _FakeAgent(
        _turn(_ai("", _suggest(), msg_id="ai1")),
        _turn(_ai(answer, _suggest(call_id="fu2"), msg_id="ai2"), "fu2"),
    )
    _, _, events, _ = await _run(fake, agent)

    # 두 번째는 새 사용자 턴 없이 같은 대화를 이어 돌린다.
    assert agent.inputs[1] == {"messages": []}
    messages = [data for ev, data in events if ev == "message"]
    assert [m["content"] for m in messages] == [answer]
    assert messages[0]["suggested_questions"] == QUESTIONS
    assert events[-1][1]["run_status"] == "succeeded"
    users = [r for r in fake.chat_messages.values() if r["role"] == "user"]
    assert len(users) == 1


async def test_runner_never_loops_when_the_model_keeps_skipping_the_answer(
    fake: FakeMainFlowDb,
) -> None:
    agent = _FakeAgent(
        _turn(_ai("", _suggest(), msg_id="ai1")),
        _turn(_ai("", _suggest(call_id="fu2"), msg_id="ai2"), "fu2"),
    )
    _, _, events, _ = await _run(fake, agent)
    assert len(agent.inputs) == 2
    assert not [data for ev, data in events if ev == "message"]
    assert events[-1][1]["run_status"] == "succeeded"


# --- 실제 그래프: 도구 실행 뒤 모델을 다시 부르지 않는다 ------------------------


def _scripted_model(replies: list[Any], seen: list[int]) -> Any:
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.outputs import ChatGeneration, ChatResult

    class Scripted(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "scripted"

        def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
            return self

        def _generate(
            self, messages: Any, stop: Any = None, run_manager: Any = None, **kw: Any
        ) -> ChatResult:
            seen.append(len(messages))
            return ChatResult(generations=[ChatGeneration(message=replies.pop(0))])

    return Scripted()


@pytest.mark.parametrize("answer_first", [True, False])
async def test_real_graph_makes_one_model_call_per_plain_answer(
    fake: FakeMainFlowDb, answer_first: bool
) -> None:
    from deepagents import create_deep_agent
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver

    answer = "비내력벽은 철거할 수 있어요."

    def call(call_id: str) -> dict[str, Any]:
        return {**_suggest(call_id=call_id), "type": "tool_call"}

    replies = (
        [AIMessage(content=answer, tool_calls=[call("fu1")])]
        if answer_first
        else [
            AIMessage(content="", tool_calls=[call("fu1")]),
            AIMessage(content=answer, tool_calls=[call("fu2")]),
        ]
    )
    expected_calls = len(replies)
    seen: list[int] = []
    tools = await _tools(fake)
    agent = create_deep_agent(
        tools=list(tools.values()),
        instructions="test",
        model=_scripted_model(replies, seen),
        checkpointer=InMemorySaver(),
    )
    _, _, events, _ = await _run(fake, agent)

    # 본문과 함께 호출하면 모델 호출은 한 번. 본문 없이 호출했을 때만 한 번 더 돈다.
    assert len(seen) == expected_calls
    messages = [data for ev, data in events if ev == "message"]
    assert [m["content"] for m in messages] == [answer]
    assert messages[0]["suggested_questions"] == QUESTIONS
    assert not [data for ev, data in events if ev == "tool_step"]
    assert events[-1][1]["run_status"] == "succeeded"
