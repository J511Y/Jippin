"""턴별 작업 내역 — 도구 원장을 대화 이력의 메시지에 귀속한다(#turn-activity)."""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.routers import agent as agent_router
from src.services import session_activity as activity

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def message(role: str, seconds: float) -> dict:
    return {"id": uuid.uuid4(), "role": role, "created_at": at(seconds)}


def step(tool: str, status: str, started: float, ended: float | None = None) -> dict:
    return {
        "id": uuid.uuid4(),
        "tool_name": tool,
        "status": status,
        "started_at": at(started),
        "completed_at": None if ended is None else at(ended),
    }


def owned(result: dict, row: dict) -> list[tuple[str, str]]:
    return [(s["tool"], s["status"]) for s in result.get(row["id"], [])]


def test_failed_steps_stay_with_the_reply_of_their_own_turn():
    # 개발 서버에서 본 세션: 세 턴에 걸쳐 주소 검색·확인, 뒤의 두 확인은 실패.
    ask1, reply1 = message("user", 0), message("assistant", 10)
    ask2, reply2 = message("user", 20), message("assistant", 30)
    ask3, reply3 = message("user", 40), message("assistant", 50)
    steps = [
        step("search_address", "succeeded", 1, 2),
        step("emit_address_candidates", "succeeded", 3, 4),
        step("confirm_address", "succeeded", 5, 6),
        step("confirm_address", "failed", 21, 22),
        step("confirm_address", "failed", 41, 42),
    ]
    result = activity.attach_steps(
        steps, [ask1, reply1, ask2, reply2, ask3, reply3], running=False
    )
    assert owned(result, reply1) == [
        ("search_address", "succeeded"),
        ("emit_address_candidates", "succeeded"),
        ("confirm_address", "succeeded"),
    ]
    assert owned(result, reply2) == [("confirm_address", "failed")]
    assert owned(result, reply3) == [("confirm_address", "failed")]
    assert not any(owned(result, ask) for ask in (ask1, ask2, ask3))
    # 입력·출력·오류 코드는 싣지 않는다.
    assert set(result[reply2["id"]][0]) == {"id", "tool", "status"}


def test_step_belongs_to_the_reply_that_follows_its_completion():
    # 안내 글과 도구 호출이 한 메시지로 오면 안내 글이 도구가 끝나기 전에 저장된다.
    ask, preface, answer = (
        message("user", 0),
        message("assistant", 2),
        message("assistant", 9),
    )
    result = activity.attach_steps(
        [step("segment_floorplan", "succeeded", 1, 8)],
        [ask, preface, answer],
        running=False,
    )
    assert owned(result, preface) == []
    assert owned(result, answer) == [("segment_floorplan", "succeeded")]


def test_turn_without_reply_keeps_finished_work_under_its_input():
    ask1, ask2, reply2 = (
        message("user", 0),
        message("user", 20),
        message("assistant", 30),
    )
    steps = [
        step("search_address", "succeeded", 1, 2),
        step("segment_floorplan", "failed", 3, 9),
        # 끝나지 않은 호출(중지·중단)은 실패로 단정하지 않는다.
        step("evaluate_rules", "started", 10),
        step("confirm_address", "cancelled", 11, 12),
        step("evaluate_rules", "succeeded", 21, 22),
    ]
    result = activity.attach_steps(steps, [ask1, ask2, reply2], running=False)
    assert owned(result, ask1) == [
        ("search_address", "succeeded"),
        ("segment_floorplan", "failed"),
    ]
    assert owned(result, reply2) == [("evaluate_rules", "succeeded")]


def test_running_turn_is_not_attached_until_its_reply_exists():
    ask = message("user", 0)
    steps = [
        step("search_address", "succeeded", 1, 2),
        step("confirm_address", "started", 3),
    ]
    assert activity.attach_steps(steps, [ask], running=True) == {}
    # 런이 답변 없이 끝난 뒤에는 마친 작업만 입력 아래에 남는다.
    done = activity.attach_steps(steps, [ask], running=False)
    assert owned(done, ask) == [("search_address", "succeeded")]


def test_never_completed_call_before_a_reply_is_shown_as_failed():
    ask, reply = message("user", 0), message("assistant", 5)
    result = activity.attach_steps(
        [step("confirm_address", "started", 1)], [ask, reply], running=False
    )
    assert owned(result, reply) == [("confirm_address", "failed")]


def test_steps_before_any_message_are_dropped():
    reply = message("assistant", 5)
    result = activity.attach_steps(
        [step("search_address", "failed", 6, 7)], [reply], running=False
    )
    assert owned(result, reply) == [("search_address", "failed")]
    assert (
        activity.attach_steps(
            [step("search_address", "failed", 1, 2)],
            [message("user", 9)],
            running=False,
        )
        == {}
    )


@pytest.mark.asyncio
async def test_turn_activity_never_blocks_history(monkeypatch):
    sid = uuid.uuid4()
    rows = [{"id": uuid.uuid4()}]
    monkeypatch.setattr(activity, "_turn_rows", AsyncMock(side_effect=RuntimeError))
    assert await activity.turn_activity(sid, rows) == {}
    lookup = AsyncMock(return_value=([], [], False))
    monkeypatch.setattr(activity, "_turn_rows", lookup)
    assert await activity.turn_activity(sid, []) == {}
    lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_message_history_returns_each_turns_steps(monkeypatch):
    sid, uid = uuid.uuid4(), uuid.uuid4()
    ask, reply = message("user", 0), message("assistant", 10)
    rows = [
        {**ask, "content": "우리 집 주소예요.", "ui_components": []},
        {**reply, "content": "주소를 확인하지 못했어요.", "ui_components": []},
    ]
    steps = [
        step("search_address", "succeeded", 1, 2),
        step("confirm_address", "failed", 3, 4),
    ]
    monkeypatch.setattr(
        agent_router.main_flow,
        "list_session_chat_messages",
        AsyncMock(return_value=rows),
    )
    monkeypatch.setattr(
        activity, "_turn_rows", AsyncMock(return_value=(steps, [ask, reply], False))
    )
    response = await agent_router.get_agent_message_history(
        session_id=sid,
        after=None,
        requester=SimpleNamespace(user_id=uid, is_anonymous=True),
    )
    user, assistant = response.model_dump(mode="json")["messages"]
    assert user["activity"] == []
    assert assistant["activity"] == [
        {"id": str(steps[0]["id"]), "tool": "search_address", "status": "succeeded"},
        {"id": str(steps[1]["id"]), "tool": "confirm_address", "status": "failed"},
    ]
    assert "ADDRESS_NOT_CONFIRMED" not in response.model_dump_json()


@pytest.mark.asyncio
async def test_turn_rows_reads_only_this_sessions_ledger(monkeypatch):
    from sqlalchemy.dialects import postgresql

    sid = uuid.uuid4()
    ask, reply = message("user", 0), message("assistant", 10)
    ran = step("confirm_address", "failed", 1, 2)
    seen: list[str] = []

    class Result:
        def __init__(self, rows):
            self.rows = rows

        def mappings(self):
            return self.rows

        def scalar(self):
            return self.rows

    class Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, stmt):
            sql = str(
                stmt.compile(
                    dialect=postgresql.dialect(),
                    compile_kwargs={"literal_binds": True},
                )
            )
            seen.append(sql)
            if "FROM chat_tool_calls" in sql:
                return Result([ran])
            if "FROM chat_messages" in sql:
                return Result([ask, reply])
            return Result(False)

    monkeypatch.setattr(
        activity.main_flow, "get_engine", lambda: SimpleNamespace(connect=Conn)
    )
    assert await activity._turn_rows(sid) == ([ran], [ask, reply], False)
    ledger, messages, runs = seen
    assert f"chat_tool_calls.session_id = '{sid}'" in ledger
    # 화면에서 따로 다시 실행한 행은 어느 턴의 작업도 아니다.
    assert "activity_retry" in ledger
    assert f"chat_messages.session_id = '{sid}'" in messages
    assert "agent_runs.status IN ('pending', 'running')" in runs
