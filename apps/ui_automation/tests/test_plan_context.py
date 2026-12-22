"""PW-6 批次 C：Plan 阶段显性化（需求三件套 → 执行链）守护测试。"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from apps.projects.models import Project
from apps.requirement_analysis.models import (
    ClarificationItem,
    FunctionalInventory,
    RequirementDocument,
    UIElementDescription,
)
from apps.testcases.models import TestCase as DbTestCase
from apps.ui_automation.models import AICase
from apps.ui_automation.plan_context import (
    build_plan_context,
    plan_context_from_case,
    render_plan_block,
)

pytestmark = pytest.mark.django_db


class TestRenderPlanBlock:
    def test_empty_context_returns_empty_string(self):
        assert render_plan_block(None) == ""
        assert render_plan_block({}) == ""
        assert render_plan_block({"document_id": 1}) == ""

    def test_renders_three_products_with_guardrail(self):
        block = render_plan_block(
            {
                "title": "登录需求",
                "functional_items": [{"seq": 1, "name": "登录", "summary": "输入账号密码"}],
                "ui_items": [{"page": "登录页", "element": "提交按钮", "desc": "点击提交"}],
                "clarifications": [{"question": "是否记住我", "answer": "需要"}],
            }
        )
        assert "PLAN CONTEXT" in block
        assert "Document: 登录需求" in block
        assert "Functional inventory:" in block
        assert "UI elements:" in block
        assert "Resolved clarifications:" in block
        assert "Do NOT modify test cases or assertions" in block

    def test_text_is_truncated_to_bounded_length(self):
        block = render_plan_block(
            {"functional_items": [{"seq": 1, "name": "N" * 200, "summary": "S" * 300}]}
        )
        assert "N" * 81 not in block
        assert "S" * 121 not in block


class TestBuildPlanContext:
    def test_reads_three_products_and_skips_open_clarifications(self):
        user = get_user_model().objects.create(username="plan_reader")
        doc = RequirementDocument.objects.create(
            title="需求文档 A",
            file="requirement_docs/a.md",
            document_type="md",
            uploaded_by=user,
        )
        FunctionalInventory.objects.create(document=doc, seq=1, name="查询", summary="按条件查询")
        UIElementDescription.objects.create(
            document=doc, page="查询页", element="搜索框", desc="输入关键字", interaction="回车"
        )
        ClarificationItem.objects.create(document=doc, question="未决问题", status="open")
        ClarificationItem.objects.create(
            document=doc, question="已决问题", answer="按创建时间排序", status="resolved"
        )

        ctx = build_plan_context(doc.id)
        assert ctx["document_id"] == doc.id
        assert ctx["title"] == "需求文档 A"
        assert ctx["functional_items"][0]["name"] == "查询"
        assert ctx["ui_items"][0]["element"] == "搜索框"
        assert len(ctx["clarifications"]) == 1
        assert ctx["clarifications"][0]["question"] == "已决问题"
        assert "未决问题" not in render_plan_block(ctx)

    @pytest.mark.parametrize("bad_id", [None, "", "abc", 999999])
    def test_invalid_or_missing_document_returns_empty(self, bad_id):
        assert build_plan_context(bad_id) == {}

    def test_orm_error_is_non_blocking(self, monkeypatch):
        class _BrokenManager:
            def filter(self, *args, **kwargs):
                raise RuntimeError("db down")

        monkeypatch.setattr(RequirementDocument, "objects", _BrokenManager())
        assert build_plan_context(1) == {}


class TestPlanContextFromCase:
    def test_resolves_document_via_bridge_tags(self):
        user = get_user_model().objects.create(username="plan_case_user")
        project = Project.objects.create(name="plan_project", owner=user)
        doc = RequirementDocument.objects.create(
            title="桥接需求", file="requirement_docs/b.md", document_type="md", uploaded_by=user
        )
        FunctionalInventory.objects.create(document=doc, seq=1, name="桥接功能", summary="说明")
        DbTestCase.objects.create(
            project=project,
            title="1. 桥接功能",
            author=user,
            tags=["bridge", "three-products", "tg:TC-1", f"doc:{doc.id}"],
        )
        case = AICase.objects.create(
            name="ai-case", task_description="执行桥接功能", source_ref="tg:TC-1"
        )

        ctx = plan_context_from_case(case)
        assert ctx["document_id"] == doc.id
        assert ctx["functional_items"][0]["name"] == "桥接功能"

    def test_resolves_document_via_case_description_tag(self):
        user = get_user_model().objects.create(username="plan_desc_user")
        doc = RequirementDocument.objects.create(
            title="描述溯源", file="requirement_docs/c.md", document_type="md", uploaded_by=user
        )
        FunctionalInventory.objects.create(document=doc, seq=1, name="描述功能", summary="说明")
        case = AICase.objects.create(
            name="ai-case-desc",
            description=f"来源需求 doc:{doc.id}",
            task_description="执行描述功能",
        )

        ctx = plan_context_from_case(case)
        assert ctx["document_id"] == doc.id
        assert ctx["functional_items"][0]["name"] == "描述功能"

    @pytest.mark.parametrize("case", [None, "not-a-case"])
    def test_untraceable_case_returns_empty(self, case):
        assert plan_context_from_case(case) == {}

    def test_case_without_source_returns_empty(self):
        case = AICase.objects.create(name="manual-case", task_description="手工任务")
        assert plan_context_from_case(case) == {}
