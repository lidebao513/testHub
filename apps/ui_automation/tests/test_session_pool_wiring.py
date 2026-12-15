"""3b-3 接线守护：池开关、alias 开关与降级路径必须真实生效。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import ClassVar

import pytest

from apps.ui_automation import ai_agent, session_pool


class _DummyAgent:
    created: ClassVar[list] = []

    def __init__(self, execution_mode="text", enable_gif=True, case_name=None):
        self.enable_gif = enable_gif
        self.profile_calls = []
        type(self).created.append(self)

    def _create_browser_profile(self, storage_state=None, session_alias=None):
        self.profile_calls.append((storage_state, session_alias))
        return SimpleNamespace(storage_state=storage_state, session_alias=session_alias)

    async def run_full_process(self, *args, **kwargs):
        return kwargs


@pytest.fixture
def dummy_agent(monkeypatch):
    _DummyAgent.created = []
    monkeypatch.setattr(ai_agent, "BrowserAgent", _DummyAgent)
    return _DummyAgent


class _FakePool:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def run_sync(self, alias, coro_factory, *, profile_factory, persist):
        self.calls.append((alias, coro_factory, profile_factory, persist))
        if self.error is not None:
            raise self.error
        return "pooled-result"


def _enable(monkeypatch, tmp_path):
    monkeypatch.setenv("UI_SESSION_POOL_ENABLED", "true")
    monkeypatch.setenv("UI_SESSION_ALIAS_ENABLED", "true")
    monkeypatch.setenv("UI_SESSION_STATE_DIR", str(tmp_path))


def test_pooled_path_passes_session_and_runtime_state(monkeypatch, tmp_path, dummy_agent):
    _enable(monkeypatch, tmp_path)
    fake_pool = _FakePool()
    monkeypatch.setattr(ai_agent.session_pool, "get_pool", lambda: fake_pool)

    result = ai_agent.run_full_process_sync(
        "打开首页",
        session_alias="admin",
        persist_session_state=True,
    )
    assert result == "pooled-result"
    assert len(fake_pool.calls) == 1
    alias, coro_factory, profile_factory, persist = fake_pool.calls[0]
    assert alias == "admin"
    assert persist is True

    profile, state_path = profile_factory("admin")
    assert state_path is not None and state_path.exists()
    assert profile.storage_state == str(state_path)

    sentinel = object()
    kwargs = asyncio.run(coro_factory(sentinel))
    assert kwargs["pooled_session"] is sentinel
    assert kwargs["session_alias"] == "admin"


def test_pool_disabled_uses_original_sync_path(monkeypatch, tmp_path, dummy_agent):
    monkeypatch.delenv("UI_SESSION_POOL_ENABLED", raising=False)
    _enable(monkeypatch, tmp_path)
    monkeypatch.delenv("UI_SESSION_POOL_ENABLED", raising=False)
    seen = {}

    def fake_run_sync(coro):
        seen["coro"] = coro
        coro.close()
        return "sync-result"

    monkeypatch.setattr(ai_agent, "_run_sync", fake_run_sync)
    result = ai_agent.run_full_process_sync("打开首页", session_alias="admin")
    assert result == "sync-result"
    assert "coro" in seen


def test_pool_error_falls_back_without_leaking_coroutine(monkeypatch, tmp_path, dummy_agent):
    _enable(monkeypatch, tmp_path)
    fake_pool = _FakePool(error=session_pool.PoolError("busy"))
    monkeypatch.setattr(ai_agent.session_pool, "get_pool", lambda: fake_pool)
    seen = {}

    def fake_run_sync(coro):
        seen["coro"] = coro
        coro.close()
        return "fallback-result"

    monkeypatch.setattr(ai_agent, "_run_sync", fake_run_sync)
    result = ai_agent.run_full_process_sync("打开首页", session_alias="admin")
    assert result == "fallback-result"
    assert len(fake_pool.calls) == 1
    assert "coro" in seen


def test_invalid_alias_never_enters_pool(monkeypatch, tmp_path, dummy_agent):
    _enable(monkeypatch, tmp_path)
    fake_pool = _FakePool()
    monkeypatch.setattr(ai_agent.session_pool, "get_pool", lambda: fake_pool)

    def fake_run_sync(coro):
        coro.close()
        return "sync-result"

    monkeypatch.setattr(ai_agent, "_run_sync", fake_run_sync)
    ai_agent.run_full_process_sync("打开首页", session_alias="../etc")
    assert fake_pool.calls == []
