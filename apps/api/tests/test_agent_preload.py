"""번들 로드는 모델 요청, 고객 데이터 접근 및 API 부팅을 막지 않는다."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src import main
from src.agent import checkpointer, graph


async def test_preload_does_not_build_a_model_or_connect(monkeypatch):
    model = Mock(side_effect=AssertionError("no model"))
    store = AsyncMock(side_effect=AssertionError("no connection"))
    monkeypatch.setattr(graph, "_build_model", model)
    monkeypatch.setattr(checkpointer, "get_checkpointer", store)
    logger = Mock()
    monkeypatch.setattr(graph, "get_logger", lambda name: logger)
    await graph.warm_agent_libraries()
    model.assert_not_called()
    store.assert_not_called()
    logger.warning.assert_not_called()
    assert logger.info.call_args.args == ("agent_libraries_ready",)
    assert logger.info.call_args.kwargs["duration_ms"] >= 0


async def test_import_failure_is_best_effort_and_private(monkeypatch):
    logger = Mock()
    monkeypatch.setattr(graph, "get_logger", lambda name: logger)
    monkeypatch.setattr(
        graph, "_load_agent_libraries", Mock(side_effect=ImportError("internal"))
    )
    await graph.warm_agent_libraries()
    logger.warning.assert_called_once_with(
        "agent_preload_failed", error_type="ImportError"
    )
    logger.info.assert_not_called()


@pytest.mark.parametrize(
    "enabled, test_mode, schema, warm",
    [
        (True, False, True, True),
        (False, False, True, False),
        (True, True, True, False),
        (True, False, False, False),
    ],
)
async def test_preload_only_for_ready_workers_and_does_not_block_requests(
    monkeypatch, enabled, test_mode, schema, warm
):
    started = asyncio.Event()
    finished = asyncio.Event()

    async def preload():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    app = SimpleNamespace(state=SimpleNamespace())
    settings = SimpleNamespace(
        app_env="test", api_version="test", agent_enabled=enabled, test_mode=test_mode
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "configure_logging", lambda: None)
    monkeypatch.setattr(checkpointer, "verify_schema", AsyncMock(return_value=schema))
    monkeypatch.setattr(graph, "warm_agent_libraries", preload)
    for fn in (
        "close_oauth_state_store",
        "close_phone_verification_store",
        "dispose_engines",
    ):
        monkeypatch.setattr(main, fn, AsyncMock())
    async with asyncio.timeout(2):
        async with main._lifespan(app):
            await asyncio.sleep(0)
            assert started.is_set() is warm
            assert not finished.is_set()
    assert finished.is_set() is warm
