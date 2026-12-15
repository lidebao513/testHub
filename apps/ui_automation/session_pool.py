"""PW-3b 3b-3：进程内 BrowserSession 池（默认关闭，显式 alias 才生效）。

边界（E4 决策）：**池只属于当前进程**。Django 线程与 Celery solo worker
各持有自己的池，不跨进程共享 BrowserSession；跨进程登录态复用仍走
``session_registry`` 的 storage_state 文件（3b-0/3b-2 已落地）。这样既拿到
"同进程长流程免重复登录"的收益，又不引入跨进程锁与 CDP 端口抢占。

启用条件（三者同时满足，缺一即 100% 回退到既有路径）：

1. ``UI_SESSION_POOL_ENABLED`` 显式真值；
2. ``UI_SESSION_ALIAS_ENABLED`` 显式真值且 ``UI_SESSION_STATE_DIR`` 已配置；
3. 调用方传入合法 ``session_alias``。

关键约束：

- 池事件循环是**专用后台线程**，所有 BrowserSession / EventBus 都在该 loop
  上创建和回收；``ai_agent._stop_event_buses()`` 对标记过的 loop 直接跳过，
  避免把池内常驻总线误停。
- profile 强制 ``keep_alive=True``；Agent.run() 结束时 browser-use 只跳过
  kill，不会关闭浏览器。TTL 到期 / LRU 驱逐 / stop 时才 ``kill(force=True)``。
- 异常任务默认不判 session 损坏（可继续复用）；只有显式 stop/驱逐才回收。
  这是 PoC 门禁"异常任务后 session 可用性"的产品语义。
- 登录态只写 ``SessionRegistry`` 管理的 state 文件，绝不进日志/DB。
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import session_registry

logger = logging.getLogger("django")

_TRUE_VALUES = {"1", "true", "yes", "on"}
_DEFAULT_IDLE_TTL = 900
_DEFAULT_MAX_SIZE = 4
_BUS_STOP_TIMEOUT = 2.0


class PoolError(RuntimeError):
    """池能力不可用（忙 / 在池线程内重入），调用方应降级到非池路径。"""


def pool_enabled() -> bool:
    return (os.getenv("UI_SESSION_POOL_ENABLED") or "").strip().lower() in _TRUE_VALUES


def idle_ttl_seconds() -> int:
    raw = (os.getenv("UI_SESSION_POOL_IDLE_TTL") or "").strip()
    try:
        value = int(raw) if raw else _DEFAULT_IDLE_TTL
    except ValueError:
        value = _DEFAULT_IDLE_TTL
    return max(1, value)


def max_size() -> int:
    raw = (os.getenv("UI_SESSION_POOL_MAX_SIZE") or "").strip()
    try:
        value = int(raw) if raw else _DEFAULT_MAX_SIZE
    except ValueError:
        value = _DEFAULT_MAX_SIZE
    return max(1, value)


@dataclass
class _Entry:
    alias: str
    session: Any
    state_path: Path | None
    busy: bool
    last_used: float
    persist: bool = False


ProfileFactory = Callable[[str], tuple[Any, Path | None]]
SessionFactory = Callable[[Any], Any]


class BrowserSessionPool:
    """单进程内按 alias 复用 BrowserSession 的池。"""

    def __init__(self, *, session_factory: SessionFactory | None = None):
        self._entries: dict[str, _Entry] = {}
        self._lock = threading.RLock()
        self._session_factory = session_factory
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self._start_loop()

    # ---------------------------------------------------------------- loop --
    def _start_loop(self) -> None:
        ready = threading.Event()

        def runner() -> None:
            loop = asyncio.new_event_loop()
            # 标记专用 loop：ai_agent 的 EventBus 清理会跳过它。
            loop._testhub_pool_loop = True  # type: ignore[attr-defined]
            asyncio.set_event_loop(loop)
            self._loop = loop
            ready.set()
            try:
                loop.run_forever()
            finally:
                pending = list(asyncio.all_tasks(loop))
                for task in pending:
                    task.cancel()
                if pending:
                    try:
                        loop.run_until_complete(
                            asyncio.wait_for(
                                asyncio.gather(*pending, return_exceptions=True),
                                timeout=_BUS_STOP_TIMEOUT,
                            )
                        )
                    except Exception:  # noqa: BLE001 - 停机清理不能抛
                        logger.warning("命名会话池停机时仍有未结束任务")
                loop.close()

        self._thread = threading.Thread(target=runner, name="testhub-session-pool", daemon=True)
        self._thread.start()
        ready.wait(timeout=5)
        if self._loop is None:
            raise PoolError("命名会话池事件循环启动失败")

    def _submit(self, coro: Any) -> Any:
        if self._closed or self._loop is None:
            raise PoolError("命名会话池已关闭")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            raise PoolError("禁止在池线程内同步重入")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    # -------------------------------------------------------------- public --
    def run_sync(
        self,
        alias: str,
        coro_factory: Callable[[Any], Any],
        *,
        profile_factory: ProfileFactory,
        persist: bool = False,
    ) -> Any:
        """在池 loop 上执行一次任务，返回业务结果。"""
        return self._submit(
            self._run(alias, coro_factory, profile_factory=profile_factory, persist=persist)
        )

    def stop(self, alias: str | None = None) -> None:
        """同步停止 alias（None=全部），用于任务终态或运维清理。"""
        self._submit(self._stop_async(alias))

    def close(self) -> None:
        if self._closed:
            return
        try:
            self.stop()
        except Exception as exc:  # noqa: BLE001 - 关闭时不能把异常抛给调用方
            logger.warning("命名会话池关闭清理失败: %s", type(exc).__name__)
        self._closed = True
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)

    def stats(self) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            return {
                alias: {
                    "busy": entry.busy,
                    "idle_seconds": round(now - entry.last_used, 3),
                    "has_state": bool(entry.state_path),
                }
                for alias, entry in self._entries.items()
            }

    # -------------------------------------------------------------- internal --
    async def _run(
        self,
        alias: str,
        coro_factory: Callable[[Any], Any],
        *,
        profile_factory: ProfileFactory,
        persist: bool,
    ) -> Any:
        entry = await self._acquire(alias, profile_factory)
        if entry is None:
            raise PoolError("命名会话池繁忙，已降级")
        try:
            return await coro_factory(entry.session)
        finally:
            entry.persist = entry.persist or bool(persist)
            await self._release(entry)

    async def _acquire(self, alias: str, profile_factory: ProfileFactory) -> _Entry | None:
        now = time.monotonic()
        await self._evict_expired(now)

        with self._lock:
            existing = self._entries.get(alias)
            if existing is not None:
                if existing.busy:
                    # 同一 alias 串行执行：避免两个任务在同一个 profile 上串味。
                    return None
                existing.busy = True
                existing.last_used = now
                return existing

        if len(self._entries) >= max_size():
            with self._lock:
                victim = min(
                    (e for e in self._entries.values() if not e.busy),
                    key=lambda e: e.last_used,
                    default=None,
                )
            if victim is None:
                return None
            await self._evict(victim)

        try:
            profile, state_path = profile_factory(alias)
            session = self._new_session(profile)
        except Exception as exc:  # noqa: BLE001 - 构造失败降级到非池路径
            logger.warning("命名会话池创建会话失败 alias=%s: %s", alias, type(exc).__name__)
            return None

        entry = _Entry(
            alias=alias,
            session=session,
            state_path=state_path,
            busy=True,
            last_used=now,
        )
        with self._lock:
            self._entries[alias] = entry
        logger.info("命名会话池已创建会话 alias=%s pool_size=%d", alias, len(self._entries))
        return entry

    def _new_session(self, profile: Any) -> Any:
        if hasattr(profile, "model_copy"):
            profile = profile.model_copy(update={"keep_alive": True})
        else:
            profile.keep_alive = True  # type: ignore[attr-defined]
        if self._session_factory is not None:
            return self._session_factory(profile)
        from browser_use.browser.session import BrowserSession

        return BrowserSession(browser_profile=profile)

    async def _release(self, entry: _Entry) -> None:
        with self._lock:
            entry.busy = False
            entry.last_used = time.monotonic()
            current = self._entries.get(entry.alias)
            alive = current is entry
        if not alive:
            await self._evict(entry)

    async def _evict_expired(self, now: float) -> None:
        ttl = idle_ttl_seconds()
        with self._lock:
            expired = [
                entry
                for entry in self._entries.values()
                if not entry.busy and now - entry.last_used >= ttl
            ]
        for entry in expired:
            await self._evict(entry)

    async def _stop_async(self, alias: str | None) -> None:
        with self._lock:
            if alias is not None:
                entry = self._entries.get(alias)
                if entry is None:
                    # 未知 alias 必须是 no-op：若落入「停全部」分支，
                    # 一个拼错的 alias 就会清掉所有人的会话。
                    logger.info("命名会话池忽略未知 alias 回收请求 alias=%s", alias)
                    return
                targets = [entry]
            else:
                targets = list(self._entries.values())
        for entry in targets:
            await self._evict(entry)

    async def _evict(self, entry: _Entry) -> None:
        with self._lock:
            if self._entries.get(entry.alias) is entry:
                self._entries.pop(entry.alias, None)
        # browser-use 的 BrowserSession.kill() 会先 dispatch SaveStorageStateEvent
        # 把最新 Cookie 写回 profile.storage_state 指向的 runtime 路径，再停 watchdog。
        # 因此必须「先 kill 完成最后写回 → 再归档 → 最后清理 runtime」：
        # 若先清理再 kill，kill 阶段的写回会在清理之后重新生成 runtime 文件，
        # 造成含真实 Cookie 的残留（凭据卫生风险）。
        try:
            await entry.session.kill()
        except Exception as exc:  # noqa: BLE001 - 回收失败不污染业务结果
            logger.warning("命名会话池回收失败 alias=%s: %s", entry.alias, type(exc).__name__)
        self._archive_state(entry)
        logger.info("命名会话池已回收会话 alias=%s", entry.alias)

    @staticmethod
    def _archive_state(entry: _Entry) -> None:
        if not entry.persist or entry.state_path is None:
            return
        state_dir = session_registry.configured_state_dir()
        if not state_dir:
            return
        try:
            registry = session_registry.SessionRegistry(state_dir)
            state = registry.read_runtime_state(entry.state_path)
            if state is not None:
                registry.save(entry.alias, state)
        except Exception as exc:  # noqa: BLE001 - 登录态归档失败不能阻断回收
            logger.warning("命名会话池登录态归档失败: %s", type(exc).__name__)
        finally:
            try:
                session_registry.SessionRegistry(state_dir).cleanup_runtime_state(entry.state_path)
            except Exception as exc:  # noqa: BLE001
                logger.warning("命名会话池运行时状态清理失败: %s", type(exc).__name__)


_pool: BrowserSessionPool | None = None
_pool_lock = threading.Lock()


def get_pool() -> BrowserSessionPool:
    global _pool
    with _pool_lock:
        if _pool is None or _pool._closed:
            _pool = BrowserSessionPool()
        return _pool


def reset_pool_for_tests() -> None:
    """仅供测试：关闭并清空单例，避免线程泄漏。"""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
        _pool = None
