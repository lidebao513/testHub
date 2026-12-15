"""#583 HTTP 侧命名会话池运维端点守护测试。

覆盖方案拍板的三项决策：
1. 鉴权：stop 仅管理员，stats 普通登录用户可读；
2. busy 保护：默认 409，force=true 才强停；
3. 误停守护：未知 alias 必须 no-op，绝不透传给 pool.stop()（否则停全部）。

全程 mock get_pool / pool_enabled，不起真实浏览器、不碰真实 Cookie。
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.ui_automation import views_session_pool as views

STATS_URL = "/api/ui-automation/session-pool/stats/"
STOP_URL = "/api/ui-automation/session-pool/stop/"


class FakePool:
    def __init__(self, stats=None, error=None, stop_error=None):
        self._stats = stats if stats is not None else {}
        self._error = error
        self._stop_error = stop_error
        self.stop_calls: list = []

    def stats(self):
        if self._error is not None:
            raise self._error
        return dict(self._stats)

    def stop(self, alias=None):
        if self._stop_error is not None:
            raise self._stop_error
        self.stop_calls.append(alias)


def _client(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user=user)
    return client


@pytest.fixture
def plain_user(db):
    return get_user_model().objects.create(username="pool_plain")


@pytest.fixture
def admin_user(db):
    return get_user_model().objects.create(username="pool_admin", is_staff=True)


@pytest.fixture
def superuser(db):
    return get_user_model().objects.create(username="pool_super", is_superuser=True, is_staff=True)


@pytest.fixture
def pool_enabled(monkeypatch):
    monkeypatch.setattr(views, "pool_enabled", lambda: True)


# ---------------------------------------------------------------- stats --
@pytest.mark.django_db
def test_stats_requires_auth():
    resp = _client().get(STATS_URL)
    assert resp.status_code in (401, 403)


@pytest.mark.django_db
def test_stats_readable_by_plain_user(plain_user, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": False, "idle_seconds": 1.2, "has_state": True}})
    monkeypatch.setattr(views, "pool_enabled", lambda: True)
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client(plain_user).get(STATS_URL)
    assert resp.status_code == 200
    assert resp.data["ok"] is True
    assert resp.data["scope"] == "current_worker"
    assert resp.data["stats"]["admin"]["has_state"] is True
    # 响应绝不回传 Cookie / storage_state 内容
    assert "cookie" not in str(resp.data).lower()
    assert "storage_state" not in str(resp.data).lower()


@pytest.mark.django_db
def test_stats_disabled_does_not_create_pool(plain_user, monkeypatch):
    def _forbidden():
        raise AssertionError("池未启用时不得调用 get_pool()（会创建空池）")

    monkeypatch.setattr(views, "pool_enabled", lambda: False)
    monkeypatch.setattr(views, "get_pool", _forbidden)

    resp = _client(plain_user).get(STATS_URL)
    assert resp.status_code == 200
    assert resp.data["pool_enabled"] is False
    assert resp.data["stats"] == {}


# ----------------------------------------------------------------- stop --
@pytest.mark.django_db
def test_stop_requires_admin(plain_user, pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client(plain_user).post(STOP_URL, {"alias": "admin"}, format="json")
    assert resp.status_code == 403
    assert pool.stop_calls == []


@pytest.mark.django_db
def test_stop_unauthenticated(pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client().post(STOP_URL, {"alias": "admin"}, format="json")
    assert resp.status_code in (401, 403)
    assert pool.stop_calls == []


@pytest.mark.django_db
def test_admin_stops_alias(admin_user, pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": False}, "user": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client(admin_user).post(STOP_URL, {"alias": "admin"}, format="json")
    assert resp.status_code == 200
    assert resp.data["ok"] is True
    assert resp.data["stopped"] == ["admin"]
    assert resp.data["scope"] == "current_worker"
    assert pool.stop_calls == ["admin"]


@pytest.mark.django_db
def test_superuser_stops_alias(superuser, pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client(superuser).post(STOP_URL, {"alias": "admin"}, format="json")
    assert resp.status_code == 200
    assert pool.stop_calls == ["admin"]


@pytest.mark.django_db
def test_unknown_alias_is_noop_not_stop_all(admin_user, pool_enabled, monkeypatch):
    """拼错的 alias 不得触发 pool.stop()：底层会误停全部会话。"""
    pool = FakePool(stats={"admin": {"busy": False}, "user": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client(admin_user).post(STOP_URL, {"alias": "admn"}, format="json")
    assert resp.status_code == 200
    assert resp.data["reason"] == "alias_not_found"
    assert resp.data["stopped"] == []
    assert pool.stop_calls == []


@pytest.mark.django_db
def test_invalid_alias_rejected(admin_user, pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    for bad in ["../etc", "a/b", "", "x" * 65]:
        resp = _client(admin_user).post(STOP_URL, {"alias": bad}, format="json")
        assert resp.status_code == 400
    assert pool.stop_calls == []


@pytest.mark.django_db
def test_busy_alias_requires_force(admin_user, pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": True}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client(admin_user).post(STOP_URL, {"alias": "admin"}, format="json")
    assert resp.status_code == 409
    assert resp.data["busy_aliases"] == ["admin"]
    assert pool.stop_calls == []


@pytest.mark.django_db
def test_force_stops_busy_alias(admin_user, pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": True}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client(admin_user).post(STOP_URL, {"alias": "admin", "force": True}, format="json")
    assert resp.status_code == 200
    assert resp.data["force"] is True
    assert pool.stop_calls == ["admin"]


@pytest.mark.django_db
def test_stop_all(admin_user, pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": False}, "user": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client(admin_user).post(STOP_URL, {"all": True}, format="json")
    assert resp.status_code == 200
    assert set(resp.data["stopped"]) == {"admin", "user"}
    # all → stop(None)
    assert pool.stop_calls == [None]


@pytest.mark.django_db
def test_stop_all_with_busy_requires_force(admin_user, pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": True}, "user": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    resp = _client(admin_user).post(STOP_URL, {"all": True}, format="json")
    assert resp.status_code == 409
    assert pool.stop_calls == []


@pytest.mark.django_db
def test_stop_disabled_is_noop_and_skips_get_pool(admin_user, monkeypatch):
    def _forbidden():
        raise AssertionError("池未启用时不得调用 get_pool()")

    monkeypatch.setattr(views, "pool_enabled", lambda: False)
    monkeypatch.setattr(views, "get_pool", _forbidden)

    resp = _client(admin_user).post(STOP_URL, {"alias": "admin"}, format="json")
    assert resp.status_code == 200
    assert resp.data["reason"] == "pool_disabled"
    assert resp.data["pool_enabled"] is False


@pytest.mark.django_db
def test_stop_bad_params(admin_user, pool_enabled, monkeypatch):
    pool = FakePool(stats={"admin": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)
    client = _client(admin_user)

    # 两个都不给
    assert client.post(STOP_URL, {}, format="json").status_code == 400
    # 两个都给
    assert client.post(STOP_URL, {"alias": "admin", "all": True}, format="json").status_code == 400
    # 非 bool
    assert client.post(STOP_URL, {"all": "yes"}, format="json").status_code == 400
    assert pool.stop_calls == []


@pytest.mark.django_db
def test_stop_logs_alias_not_credentials(admin_user, pool_enabled, monkeypatch, caplog):
    pool = FakePool(stats={"admin": {"busy": False}})
    monkeypatch.setattr(views, "get_pool", lambda: pool)

    with caplog.at_level("INFO", logger=views.logger.name):
        resp = _client(admin_user).post(STOP_URL, {"alias": "admin"}, format="json")

    assert resp.status_code == 200
    log_text = caplog.text
    assert "admin" in log_text
    assert "pool_admin" in log_text  # 操作人
    assert "cookie" not in log_text.lower()
