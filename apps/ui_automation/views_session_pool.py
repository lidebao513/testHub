"""HTTP 侧命名会话池运维端点（任务 #583）。

- ``GET  /api/ui-automation/session-pool/stats/``：只读查看当前 worker 的池状态
- ``POST /api/ui-automation/session-pool/stop/``：回收指定 alias 或全部会话（管理员）

边界（与 3b-3 池设计一致）：池只属于当前进程。两个端点都只反映/命中处理该
请求的那个 worker，**不跨 Django worker，也不触达 Celery worker**；跨进程登录态
仍走 SessionRegistry 的 state 文件。响应统一带 ``scope=current_worker``。

安全要点：
- 回收是破坏性运维操作，仅管理员（is_staff / is_superuser）可用；stats 普通登录用户可读。
- **未知 alias 绝不透传给 pool.stop()**：``_stop_async`` 对不存在的 alias 会走
  ``else`` 分支停掉全部会话，因此这里先按 stats 做存在性检查，拼错的 alias 只返回 no-op。
- busy 会话默认拒绝回收（409），管理员显式 ``force=true`` 才强停。
- 凭据不出接口：stats 只含 busy/idle_seconds/has_state；日志只记 alias 与操作人。
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar

from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .session_pool import PoolError, get_pool, pool_enabled
from .session_registry import SessionRegistryError, validate_alias

logger = logging.getLogger(__name__)

_SCOPE = "current_worker"


class IsSessionPoolAdmin(BasePermission):
    """运维回收仅限管理员（is_staff 或 is_superuser）。"""

    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and (getattr(user, "is_staff", False) or getattr(user, "is_superuser", False))
        )


def _no_op(reason: str, *, enabled: bool) -> Response:
    return Response(
        {
            "ok": True,
            "stopped": [],
            "pool_enabled": enabled,
            "scope": _SCOPE,
            "reason": reason,
        }
    )


class SessionPoolStatsView(APIView):
    """只读查看当前 worker 的池状态；普通登录用户可读。"""

    permission_classes: ClassVar[list] = [IsAuthenticated]

    def get(self, request) -> Response:
        if not pool_enabled():
            return Response(
                {
                    "ok": True,
                    "pool_enabled": False,
                    "stats": {},
                    "scope": _SCOPE,
                }
            )
        try:
            stats: dict[str, Any] = get_pool().stats()
        except PoolError:
            stats = {}
        return Response({"ok": True, "pool_enabled": True, "stats": stats, "scope": _SCOPE})


class SessionPoolStopView(APIView):
    """回收指定 alias 或全部会话；仅管理员可用。"""

    permission_classes: ClassVar[list] = [IsAuthenticated, IsSessionPoolAdmin]

    def post(self, request) -> Response:
        body = request.data if isinstance(request.data, dict) else {}
        alias = body.get("alias")
        all_flag = body.get("all", False)
        force = body.get("force", False)

        if not isinstance(all_flag, bool) or not isinstance(force, bool):
            return Response({"ok": False, "error": "all 与 force 必须是布尔值"}, status=400)
        if alias is not None and all_flag:
            return Response({"ok": False, "error": "alias 与 all 互斥"}, status=400)
        if alias is None and not all_flag:
            return Response({"ok": False, "error": "必须提供 alias 或 all=true"}, status=400)

        # 池未启用：no-op，且刻意不调用 get_pool()（避免创建空池 + loop 线程）
        if not pool_enabled():
            return _no_op("pool_disabled", enabled=False)

        if alias is not None:
            try:
                alias = validate_alias(alias)
            except SessionRegistryError as exc:
                return Response({"ok": False, "error": str(exc)}, status=400)

        try:
            pool = get_pool()
            stats = pool.stats()
        except PoolError as exc:
            return Response({"ok": False, "error": str(exc), "scope": _SCOPE}, status=503)

        # 关键守护：未知 alias 绝不透传给 pool.stop()（否则会误停全部会话）
        if alias is not None and alias not in stats:
            return _no_op("alias_not_found", enabled=True)

        busy = [name for name, s in stats.items() if s.get("busy")]
        if busy and not force:
            return Response(
                {
                    "ok": False,
                    "error": "会话正在执行任务，需 force=true 才能强停",
                    "busy_aliases": busy,
                    "scope": _SCOPE,
                },
                status=409,
            )

        stopped = [alias] if alias is not None else list(stats.keys())
        try:
            pool.stop(alias)
        except PoolError as exc:
            return Response({"ok": False, "error": str(exc), "scope": _SCOPE}, status=503)

        logger.info(
            "命名会话池运维回收 alias=%s all=%s force=%s operator=%s",
            alias,
            all_flag,
            force,
            getattr(request.user, "username", "?"),
        )
        return Response(
            {
                "ok": True,
                "stopped": stopped,
                "all": all_flag,
                "force": force,
                "pool_enabled": True,
                "scope": _SCOPE,
            }
        )
