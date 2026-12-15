"""PW-3b 3b-3：进程内 BrowserSession 池守护测试。

不启动真实浏览器：用 FakeSession 覆盖 create/reuse/TTL/LRU/异常/stop/
alias 隔离与登录态归档；真实浏览器的 keep_alive 连续两次 run 属真机 PoC，
不在此单测里伪装通过。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from apps.ui_automation import ai_agent, session_pool, session_registry


@dataclass
class FakeProfile:
    keep_alive: bool = False

    def model_copy(self, update=None):
        return replace(self, **(update or {}))


class FakeSession:
    def __init__(self, profile, on_kill=None):
        self.profile = profile
        self.kills = 0
        self.on_kill = on_kill

    async def kill(self):
        self.kills += 1
        # 模拟 browser-use BrowserSession.kill() 最后写回 storage_state 的行为。
        if self.on_kill is not None:
            self.on_kill()


@pytest.fixture
def make_pool():
    pools = []

    def _make(on_kill=None):
        sessions = []

        def factory(profile):
            session = FakeSession(profile, on_kill=on_kill)
            sessions.append(session)
            return session

        pool = session_pool.BrowserSessionPool(session_factory=factory)
        pools.append(pool)
        return pool, sessions

    yield _make
    for pool in pools:
        pool.close()


def _profile_factory(state_path: Path | None = None):
    def factory(alias):
        return FakeProfile(), state_path

    return factory


async def _echo(session):
    return id(session)


def test_config_defaults_are_off(monkeypatch):
    monkeypatch.delenv("UI_SESSION_POOL_ENABLED", raising=False)
    assert session_pool.pool_enabled() is False
    monkeypatch.setenv("UI_SESSION_POOL_ENABLED", "TRUE")
    assert session_pool.pool_enabled() is True


def test_same_alias_reuses_session(make_pool):
    pool, sessions = make_pool()
    first = pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    second = pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    assert len(sessions) == 1
    assert first == second
    assert sessions[0].profile.keep_alive is True
    assert pool.stats()["admin"]["busy"] is False


def test_different_aliases_are_isolated(make_pool):
    pool, sessions = make_pool()
    admin = pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    user = pool.run_sync("user", _echo, profile_factory=_profile_factory())
    assert len(sessions) == 2
    assert admin != user
    assert set(pool.stats()) == {"admin", "user"}


def test_busy_alias_degrades_instead_of_sharing(make_pool):
    pool, sessions = make_pool()
    started = threading.Event()
    release = threading.Event()
    results = []

    async def blocker(session):
        started.set()
        await asyncio.to_thread(release.wait, 3)
        return id(session)

    worker = threading.Thread(
        target=lambda: results.append(
            pool.run_sync("admin", blocker, profile_factory=_profile_factory())
        ),
        daemon=True,
    )
    worker.start()
    assert started.wait(timeout=3)
    with pytest.raises(session_pool.PoolError):
        pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    release.set()
    worker.join(timeout=3)
    assert len(results) == 1
    assert len(sessions) == 1


def test_idle_ttl_evicts(monkeypatch, make_pool):
    monkeypatch.setattr(session_pool, "idle_ttl_seconds", lambda: -1)
    pool, sessions = make_pool()
    pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    assert len(sessions) == 2
    assert sessions[0].kills == 1


def test_lru_evicts_oldest_when_max_reached(monkeypatch, make_pool):
    monkeypatch.setattr(session_pool, "max_size", lambda: 2)
    pool, sessions = make_pool()
    pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    pool.run_sync("user", _echo, profile_factory=_profile_factory())
    pool.run_sync("guest", _echo, profile_factory=_profile_factory())
    assert len(sessions) == 3
    assert sessions[0].kills == 1
    assert set(pool.stats()) == {"user", "guest"}


def test_exception_keeps_session_reusable(make_pool):
    pool, sessions = make_pool()

    async def boom(session):
        raise ValueError("task failed")

    with pytest.raises(ValueError, match="task failed"):
        pool.run_sync("admin", boom, profile_factory=_profile_factory())
    again = pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    assert len(sessions) == 1
    assert again == id(sessions[0])
    assert sessions[0].kills == 0


def test_stop_alias_and_stop_all(make_pool):
    pool, sessions = make_pool()
    pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    pool.run_sync("user", _echo, profile_factory=_profile_factory())
    pool.stop("admin")
    assert sessions[0].kills == 1
    assert set(pool.stats()) == {"user"}
    pool.stop()
    assert sessions[1].kills == 1
    assert pool.stats() == {}


def test_stop_unknown_alias_is_noop_and_does_not_stop_all(make_pool):
    """底层 _stop_async 安全语义：未知 alias 不能落入「停全部」分支。"""
    pool, sessions = make_pool()
    pool.run_sync("admin", _echo, profile_factory=_profile_factory())
    pool.run_sync("user", _echo, profile_factory=_profile_factory())

    # 拼错的 alias 必须 no-op：既不 kill 任何会话，也不改池内容。
    pool.stop("does-not-exist")
    assert [s.kills for s in sessions] == [0, 0]
    assert set(pool.stats()) == {"admin", "user"}

    # 确认 stop(None) 仍能停全部，没被上面的守护误伤。
    pool.stop()
    assert [s.kills for s in sessions] == [1, 1]
    assert pool.stats() == {}


def test_persist_archives_state_on_eviction(make_pool, monkeypatch, tmp_path):
    monkeypatch.setenv("UI_SESSION_ALIAS_ENABLED", "true")
    monkeypatch.setenv("UI_SESSION_STATE_DIR", str(tmp_path))
    pool, _ = make_pool()
    registry = session_registry.SessionRegistry(tmp_path)
    runtime_path = registry.prepare_runtime_state("admin", {"cookies": [], "origins": []})

    async def write_state(session):
        runtime_path.write_text(
            json.dumps({"cookies": [{"name": "fake"}], "origins": []}),
            encoding="utf-8",
        )
        return "ok"

    result = pool.run_sync(
        "admin",
        write_state,
        profile_factory=_profile_factory(runtime_path),
        persist=True,
    )
    assert result == "ok"
    pool.stop("admin")
    saved = registry.load("admin")
    assert saved == {"cookies": [{"name": "fake"}], "origins": []}
    assert not runtime_path.exists()


def test_evict_archives_kill_time_writeback_and_leaves_no_runtime(make_pool, monkeypatch, tmp_path):
    """守护 582 真机暴露的顺序缺陷：kill 会写回 state，必须先 kill 再归档+清理。

    若 _evict 先清理再 kill，kill 阶段写回的 Cookie 会重新生成 runtime 文件，
    既丢失最新登录态，又留下含真实 Cookie 的残留。此测试让 FakeSession.kill()
    写入一条新 Cookie，断言它被归档到正式 state 且 runtime 文件最终消失。
    """
    monkeypatch.setenv("UI_SESSION_ALIAS_ENABLED", "true")
    monkeypatch.setenv("UI_SESSION_STATE_DIR", str(tmp_path))
    registry = session_registry.SessionRegistry(tmp_path)
    runtime_path = registry.prepare_runtime_state("admin", {"cookies": [], "origins": []})

    def on_kill():
        # 模拟 kill() 内 SaveStorageStateEvent 把最新 Cookie 写回 runtime 路径。
        runtime_path.write_text(
            json.dumps({"cookies": [{"name": "refresh_token", "value": "v"}], "origins": []}),
            encoding="utf-8",
        )

    pool, sessions = make_pool(on_kill=on_kill)
    pool.run_sync("admin", _echo, profile_factory=_profile_factory(runtime_path), persist=True)
    assert sessions[0].kills == 0
    pool.stop("admin")

    assert sessions[0].kills == 1
    saved = registry.load("admin")
    assert saved == {"cookies": [{"name": "refresh_token", "value": "v"}], "origins": []}
    assert not runtime_path.exists(), "kill 写回的 runtime 文件必须在归档后清理干净"


def test_profile_creation_failure_degrades(make_pool):
    pool, sessions = make_pool()

    def broken_factory(alias):
        raise RuntimeError("no profile")

    with pytest.raises(session_pool.PoolError):
        pool.run_sync("admin", _echo, profile_factory=broken_factory)
    assert sessions == []


def test_pool_loop_eventbus_is_not_stopped():
    bus = type(
        "Bus",
        (),
        {
            "_is_running": True,
            "stopped": False,
            "stop": lambda self, timeout=None: setattr(self, "stopped", True),
        },
    )()

    async def main():
        loop = asyncio.get_running_loop()
        loop._testhub_pool_loop = True
        loop._eventbus_instances = {bus}
        return await ai_agent._run_with_eventbus_cleanup(asyncio.sleep(0, result="done"))

    assert asyncio.run(main()) == "done"
    assert bus.stopped is False


def test_pool_is_process_local(monkeypatch, make_pool):
    """多进程边界：池实例不共享 state，只共享磁盘上的 alias registry。"""
    pool_a, sessions_a = make_pool()
    pool_b, sessions_b = make_pool()
    pool_a.run_sync("admin", _echo, profile_factory=_profile_factory())
    pool_b.run_sync("admin", _echo, profile_factory=_profile_factory())
    assert len(sessions_a) == 1
    assert len(sessions_b) == 1
    assert sessions_a[0] is not sessions_b[0]


def test_pool_startup_time_is_bounded(make_pool):
    started = time.monotonic()
    pool, _ = make_pool()
    assert time.monotonic() - started < 3
    assert pool.stats() == {}
