"""PW-4 / PW-6 批次 C：执行链接线守护测试（只增字段、默认零行为变化）。"""

from __future__ import annotations

import asyncio
import types

from apps.ui_automation import ai_agent, ai_base
from apps.ui_automation.context_metrics import render_snapshot_index
from apps.ui_automation.plan_context import render_plan_block


class _FakeAgent(ai_base.BaseBrowserAgent):
    """绕过真实 LLM/浏览器构造，只验证串接顺序与属性挂接。"""

    def __init__(self):
        self._plan_context = {}
        self._snapshot_index = []
        self.calls: list[str] = []

    async def analyze_task(self, task_description: str):
        self.calls.append("analyze")
        return [{"id": 1, "description": "步骤 1", "status": "pending"}]

    async def run_task(self, *args, **kwargs):
        self.calls.append("run_task")
        return {"ok": True}


def test_run_full_process_attaches_plan_context_before_analysis():
    agent = _FakeAgent()
    ctx = {"title": "需求文档", "functional_items": [{"seq": 1, "name": "登录", "summary": "登录"}]}
    result = asyncio.run(agent.run_full_process("执行登录", plan_context=ctx))
    assert result == {"ok": True}
    assert agent._plan_context == ctx
    assert agent.calls == ["analyze", "run_task"]


def test_run_full_process_defaults_to_empty_plan_context():
    agent = _FakeAgent()
    asyncio.run(agent.run_full_process("执行登录"))
    assert agent._plan_context == {}
    assert agent.calls == ["analyze", "run_task"]


def test_run_full_process_sync_passes_plan_context(monkeypatch):
    captured: dict = {}

    class _SyncStub:
        def __init__(self, *args, **kwargs):
            pass

        def run_full_process(self, *args, **kwargs):
            captured.update(kwargs)

            async def _coro():
                return {"ok": True}

            return _coro()

    monkeypatch.setattr(ai_agent, "BrowserAgent", _SyncStub)
    monkeypatch.setattr(ai_agent, "_run_sync", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(ai_agent.session_pool, "pool_enabled", lambda: False)

    ctx = {"title": "需求文档"}
    assert ai_agent.run_full_process_sync("执行登录", plan_context=ctx) == {"ok": True}
    assert captured["plan_context"] == ctx


def test_run_pre_explore_builds_snapshot_index():
    node = types.SimpleNamespace(
        tag_name="button",
        is_visible=True,
        attributes={"aria-label": "提交"},
        text="提交",
        children=[],
    )
    session = types.SimpleNamespace(
        get_browser_state_summary=lambda include_screenshot=False: _fake_state(node)
    )
    agent_instance = types.SimpleNamespace(browser_session=session)
    fake_agent = types.SimpleNamespace(
        _pre_explore_summary=None,
        _snapshot_index=[],
        _plan_context={"title": "需求"},
    )

    summary = asyncio.run(ai_base.BaseBrowserAgent._run_pre_explore(fake_agent, agent_instance))
    assert summary is not None
    assert summary["raw_element_count"] == 1
    assert fake_agent._snapshot_index == [
        {"index": 8, "label": 'button[提交] "提交"', "tag": "button", "selector": None}
    ]
    block = render_snapshot_index(fake_agent._snapshot_index)
    assert "[8]" in block and 'button[提交] "提交"' in block
    assert "Document: 需求" in render_plan_block(fake_agent._plan_context)


async def _fake_state(node):
    return types.SimpleNamespace(
        url="https://example.com",
        title="Example",
        dom_state=types.SimpleNamespace(selector_map={8: node}),
    )
