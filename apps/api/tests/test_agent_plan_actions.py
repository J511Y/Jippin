"""도면 버튼은 고객이 선택한 주소와 다음 행동을 그대로 사용한다."""

import uuid
from unittest.mock import AsyncMock

import pytest

from src.agent import runner
from src.agent.plan_actions import CONSULT, START, plan_action
from src.agent.runner import AgentRunner
from src.config import Settings
from src.services import main_flow, work_floorplans
from tests._main_flow_db_fake import install_main_flow_fake
from tests.test_agent_runner import _FakeAgent, _chunks, _parse

ROAD = "서울특별시 강서구 시험로35길 12-1"
NAME = "가상아파트"
TEXT = f"이 주소로 평면도를 찾아 주세요. {ROAD} ({NAME})"
META = {"work_address": {"road_address": ROAD, "apartment_name": NAME}}


@pytest.mark.parametrize(
    "text,metadata",
    [
        (TEXT, None),
        (TEXT.replace("12-1", "12"), META),
        (TEXT, {"work_address": {**META["work_address"], "unit_ho": "101"}}),
        (TEXT, {"work_address": "address"}),
        (TEXT, {"work_address": {"road_address": 123}}),
        (
            "이 주소로 평면도를 찾아 주세요. 서울 시험로",
            {"work_address": {"road_address": "서울 시험로"}},
        ),
        (TEXT + "\n다른 도면을 찾아주세요", META),
        ("도면이 없어요. 어떻게 시작하나요? 비용도 알려주세요.", None),
        (None, META),
    ],
)
def test_never_infer_a_button_from_partial_or_inconsistent_input(text, metadata):
    assert plan_action(text, metadata) is None


def test_button_accepts_an_unnamed_building():
    picked = plan_action(
        f"이 주소로 평면도를 찾아 주세요. {ROAD}",
        {"work_address": {"road_address": ROAD}},
    )
    assert picked and picked.road == ROAD and picked.apartment is None


async def setup_session(monkeypatch, *, enabled=True):
    from langchain_openai import ChatOpenAI
    from langgraph.checkpoint.memory import InMemorySaver

    from src.agent import checkpointer, graph

    memory = InMemorySaver()
    monkeypatch.setattr(
        checkpointer, "get_checkpointer", AsyncMock(return_value=memory)
    )
    model = ChatOpenAI(
        model="offline", api_key="offline", use_responses_api=True, store=False
    )
    monkeypatch.setattr(graph, "_build_model", lambda *a, **kw: model)
    monkeypatch.setattr(
        ChatOpenAI, "_agenerate", AsyncMock(side_effect=AssertionError("no generation"))
    )
    fake = install_main_flow_fake(monkeypatch)
    owner = uuid.uuid4()
    session = await main_flow.create_session(
        user_id=owner, is_anonymous_owner=True, judgment_schema_version=None
    )
    settings = Settings(
        work_floorplan_url="relay://work" if enabled else "",
        work_floorplan_signing_key="s" * 40,
        work_floorplan_token="t" * 40,
    )
    monkeypatch.setattr(runner, "get_settings", lambda: settings)
    monkeypatch.setattr(work_floorplans, "get_settings", lambda: settings)
    monkeypatch.setattr(main_flow, "get_settings", lambda: settings)
    args = dict(session_id=session["id"], owner_user_id=owner, owner_is_anonymous=True)
    return fake, args


async def submit(args, text, metadata=None, **kwargs):
    rid = uuid.uuid4()
    app = AgentRunner(**args, run_id=rid)
    frames = [
        f
        async for f in app.stream(
            user_message=text, metadata=metadata, create_run=True, **kwargs
        )
    ]
    events = _parse(frames)
    assert events[-1][1]["run_status"] == "succeeded", events
    return rid, [m for e, m in events if e == "message"]


async def test_plan_buttons_are_durable_and_do_not_call_model_or_submit_a_lead(
    monkeypatch,
):
    fake, args = await setup_session(monkeypatch)
    sid = args["session_id"]
    _, answers = await submit(args, START)
    assert len(answers) == 1
    assert "지역과 아파트 이름" in answers[0]["content"]
    assert len(answers[0]["content"]) < 65
    fp = answers[0]["ui_components"][0]["elements"]["fp"]
    assert fp["props"]["work_address_revision"] == "needs_address"
    assert not fake.session_addresses
    rid, answers = await submit(args, TEXT, META)
    assert len(answers) == 1
    address = await main_flow.get_session_address(sid)
    assert address["road_address"] == ROAD
    assert address["apartment_name"] == NAME
    assert not address["unit_ho"]
    fp = answers[0]["ui_components"][0]["elements"]["fp"]
    assert fp["props"][
        "work_address_revision"
    ] == "unit:" + work_floorplans.address_revision(address)
    assert ROAD not in str(answers)
    assert "호수 또는 라인" in answers[0]["content"]
    assert len(answers[0]["content"]) < 65
    assert fake.agent_runs[rid]["pending_ui"] == []
    assert fake.agent_runs[rid]["current_step"] == "plan_action"
    _, answers = await submit(args, CONSULT)
    assert len(answers) == 1
    assert "직접 신청해야" in answers[0]["content"]
    assert len(answers[0]["content"]) < 65
    assert len(answers[0]["ui_components"]) == 1
    assert (
        answers[0]["ui_components"][0]["elements"]["ch"]["type"]
        == "ConsultationHandoff"
    )
    assert fake.sessions[sid]["status"] != "handoff"
    graph = await AgentRunner(**args, run_id=rid)._build_agent()
    state = await graph.aget_state({"configurable": {"thread_id": str(sid)}})
    history = state.values["messages"]
    assert not state.next
    assert [msg.type for msg in history] == ["human", "ai"] * 3
    assert [msg.content for msg in history[::2]] == [START, TEXT, CONSULT]
    assert history[-1].content == answers[0]["content"]
    assert "work_address_revision" not in str(history)
    assert "ConsultationHandoff" not in str(history)


async def test_consult_after_receipt_distinguishes_new_request(monkeypatch):
    fake, args = await setup_session(monkeypatch)
    fake.sessions[args["session_id"]]["status"] = "handoff"
    _, answers = await submit(args, CONSULT)
    assert "신청한 기록" in answers[0]["content"]
    assert "다른 내용" in answers[0]["content"]
    assert len(answers[0]["ui_components"]) == 1


@pytest.mark.parametrize("switching", [True, False])
async def test_unit_and_identity_do_not_travel_between_homes(monkeypatch, switching):
    fake, args = await setup_session(monkeypatch)
    await main_flow.upsert_session_address(
        **args,
        payload={
            "road_address": "서울특별시 강서구 이전로 1" if switching else ROAD,
            "apartment_name": NAME,
            "jibun_address": "서울특별시 강서구 가상동 1",
            "unit_ho": "202",
            "building_dong": "101",
            "floor_no": 2,
            "exclusive_area_m2": 84,
            "building_identity": {"label": "prior"},
            "size_type": "84A",
        },
    )
    await submit(args, TEXT, META)
    saved = await main_flow.get_session_address(args["session_id"])
    assert saved["road_address"] == ROAD
    for k in (
        "unit_ho",
        "building_dong",
        "jibun_address",
        "exclusive_area_m2",
        "floor_no",
        "size_type",
        "building_identity",
    ):
        assert bool(saved[k]) is not switching


async def test_reconnect_replays_only_this_card_and_cannot_overwrite_new_address(
    monkeypatch,
):
    fake, args = await setup_session(monkeypatch)
    rid, replies = await submit(args, TEXT, META)
    fake.agent_runs[rid]["status"] = "interrupted"
    await main_flow.upsert_session_address(
        **args, payload={"road_address": "다른 주소"}
    )
    update = AsyncMock(side_effect=AssertionError("must not repeat upsert"))
    monkeypatch.setattr(main_flow, "upsert_session_address", update)
    app = AgentRunner(**args, run_id=rid)
    frames = [f async for f in app.stream(user_message=None, resume=True)]
    assert [m for e, m in _parse(frames) if e == "message"] == replies
    update.assert_not_called()
    graph = await app._build_agent()
    state = await graph.aget_state(
        {"configurable": {"thread_id": str(args["session_id"])}}
    )
    assert [m.content for m in state.values["messages"]] == [
        TEXT,
        replies[0]["content"],
    ]


async def test_already_attached_plan_survives_a_late_pick(monkeypatch):
    fake, args = await setup_session(monkeypatch)
    sid = args["session_id"]
    selected = uuid.uuid4()
    fake.sessions[sid]["selected_floorplan_asset_id"] = selected
    _, answers = await submit(args, TEXT, META)
    assert "이미 도면" in answers[0]["content"]
    assert not answers[0]["ui_components"]
    assert not fake.session_addresses
    assert fake.sessions[sid]["selected_floorplan_asset_id"] == selected


async def test_disabled_feature_keeps_model_path(monkeypatch):
    fake, args = await setup_session(monkeypatch, enabled=False)
    _, answers = await submit(args, TEXT, META, agent=_FakeAgent(_chunks()))
    assert answers[0]["content"] == "분석을 마쳤습니다."
    assert not fake.session_addresses


async def test_button_history_skips_only_inference_reads(monkeypatch):
    fake, args = await setup_session(monkeypatch)
    rid = uuid.uuid4()
    instance = AgentRunner(**args, run_id=rid)
    lookups = {}
    for name in ("get_run_analysis_inputs", "get_owned_session", "get_session_address"):
        lookups[name] = AsyncMock(wraps=getattr(main_flow, name))
        monkeypatch.setattr(main_flow, name, lookups[name])
    await instance._checkpoint_plan_turn(
        user_message=START, reply={"content": "주소를 골라 주세요."}, agent=None
    )
    for lookup in lookups.values():
        lookup.assert_not_awaited()
    graph = await instance._build_agent()
    for lookup in lookups.values():
        lookup.assert_awaited_once()
    state = await graph.aget_state(
        {"configurable": {"thread_id": str(args["session_id"])}}
    )
    assert [item.content for item in state.values["messages"]] == [
        START,
        "주소를 골라 주세요.",
    ]
    assert not state.next
    assert not fake.session_addresses
