"""PW-4 批次 B：上下文成本基线与预探索快照复用守护测试。"""

from __future__ import annotations

import types

from apps.ui_automation import ai_base
from apps.ui_automation.context_metrics import build_context_metrics, build_snapshot_index


class TestContextMetrics:
    def test_empty_inputs_return_safe_defaults(self):
        metrics = build_context_metrics(None, None)
        assert metrics["prompt_tokens"] is None
        assert metrics["tokens_per_step"] is None
        assert metrics["pre_explore_reduction_ratio"] is None
        assert metrics["estimated_pre_explore_token_share"] is None
        assert metrics["estimate_method"] == "chars/4"

    def test_reduction_ratio_and_tokens_per_step(self):
        metrics = build_context_metrics(
            {"prompt_tokens": 12000, "completion_tokens": 800, "steps": 4},
            {"raw_element_count": 200, "count": 60, "snapshot_chars": 1200},
        )
        assert metrics["tokens_per_step"] == 3000.0
        assert metrics["pre_explore_reduction_ratio"] == 0.7
        assert metrics["estimated_pre_explore_tokens"] == 300.0
        assert metrics["estimated_pre_explore_token_share"] == 0.025

    def test_zero_division_and_invalid_values_are_safe(self):
        metrics = build_context_metrics(
            {"prompt_tokens": 0, "steps": 0},
            {"raw_element_count": 0, "count": 0, "snapshot_chars": "bad"},
        )
        assert metrics["tokens_per_step"] is None
        assert metrics["pre_explore_reduction_ratio"] is None
        assert metrics["estimated_pre_explore_tokens"] is None

    def test_estimated_share_is_capped_at_one(self):
        metrics = build_context_metrics(
            {"prompt_tokens": 10},
            {"snapshot_chars": 4000},
        )
        assert metrics["estimated_pre_explore_token_share"] == 1.0

    def test_snapshot_index_keeps_only_stable_fields(self):
        index = build_snapshot_index(
            {
                "elements": [
                    {
                        "index": 1,
                        "label": "搜索框",
                        "tag": "input",
                        "selector": "#q",
                        "internal": "drop-me",
                    },
                    "not-a-dict",
                ]
            }
        )
        assert index == [{"index": 1, "label": "搜索框", "tag": "input", "selector": "#q"}]

    def test_snapshot_index_handles_missing_elements(self):
        assert build_snapshot_index(None) == []
        assert build_snapshot_index({"elements": None}) == []


def test_get_usage_snapshot_attaches_context_metrics_without_breaking_fields():
    fake = types.SimpleNamespace(
        _usage_snapshot={"prompt_tokens": 8000, "completion_tokens": 500, "steps": 2},
        _pre_explore_summary={
            "url": "https://example.com",
            "title": "Example",
            "count": 30,
            "raw_element_count": 150,
            "snapshot_chars": 800,
            "elements": [],
        },
        routed_model="glm-5.4",
        model_name="glm-5.4",
        routing_info={"tier": "simple"},
    )
    snap = ai_base.BaseBrowserAgent.get_usage_snapshot(fake)
    assert snap["routed_model"] == "glm-5.4"
    assert snap["pre_explore"]["count"] == 30
    assert snap["routing"] == {"tier": "simple"}
    assert snap["context_metrics"]["prompt_tokens"] == 8000
    assert snap["context_metrics"]["tokens_per_step"] == 4000.0
    assert snap["context_metrics"]["pre_explore_reduction_ratio"] == 0.8
