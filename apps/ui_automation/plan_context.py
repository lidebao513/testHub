"""PW-6 批次 C：Plan 阶段显性化（需求三件套 → UI 执行链，纯增量、不含 Heal）。

显式串接已落地的 P0-1 需求三件套（功能清单 / 界面元素描述 / 已解决澄清项），
作为执行前的目标背景注入；不自动修复用例，也不改断言来源纪律。
所有 ORM 读取均非阻断：无溯源或异常时返回空字典，既有行为零变化。
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

_MAX_FUNCTIONS = 12
_MAX_UI_ITEMS = 12
_MAX_CLARIFICATIONS = 6
_MAX_TEXT_CHARS = 120
_DOC_TAG_RE = re.compile(r"\bdoc:(\d+)\b")


def _short_text(value, limit: int = _MAX_TEXT_CHARS) -> str:
    return " ".join(str(value or "").split())[:limit]


def build_plan_context(document_id) -> dict:
    """读取需求三件套，构造精简 Plan 上下文；无数据或异常返回空字典（非阻断）。"""
    try:
        doc_id = int(document_id)
    except (TypeError, ValueError):
        return {}

    try:
        from apps.requirement_analysis.models import (
            ClarificationItem,
            FunctionalInventory,
            RequirementDocument,
            UIElementDescription,
        )

        document = RequirementDocument.objects.filter(id=doc_id).first()
        if document is None:
            return {}
        functional = list(
            FunctionalInventory.objects.filter(document_id=doc_id).order_by("seq")[:_MAX_FUNCTIONS]
        )
        ui_items = list(
            UIElementDescription.objects.filter(document_id=doc_id).order_by("id")[:_MAX_UI_ITEMS]
        )
        clarifications = list(
            ClarificationItem.objects.filter(
                document_id=doc_id, status__in=["answered", "resolved"]
            ).order_by("-updated_at")[:_MAX_CLARIFICATIONS]
        )
        return {
            "document_id": doc_id,
            "title": _short_text(document.title, 100),
            "functional_items": [
                {
                    "seq": item.seq,
                    "name": _short_text(item.name, 80),
                    "summary": _short_text(item.summary),
                }
                for item in functional
            ],
            "ui_items": [
                {
                    "page": _short_text(item.page, 60),
                    "element": _short_text(item.element, 60),
                    "desc": _short_text(item.desc),
                    "interaction": _short_text(item.interaction),
                }
                for item in ui_items
            ],
            "clarifications": [
                {"question": _short_text(item.question), "answer": _short_text(item.answer)}
                for item in clarifications
            ],
        }
    except Exception as exc:  # noqa: BLE001 - 三件套读取失败必须降级，不阻断执行
        logger.warning("Plan 上下文读取失败（不影响执行）: %s", exc)
        return {}


def _document_id_from_case_text(ai_case) -> int | None:
    for attr in ("description", "task_description"):
        text = getattr(ai_case, attr, None) or ""
        match = _DOC_TAG_RE.search(str(text))
        if match:
            return int(match.group(1))
    return None


def _document_id_from_bridge_tags(source_ref: str) -> int | None:
    tag = source_ref.strip()
    if not tag.startswith("tg:"):
        tag = f"tg:{tag}"
    try:
        from apps.testcases.models import TestCase

        # tags 是 JSONField：先按文本粗筛，再在 Python 侧精确匹配，避免 SQLite 不支持 JSON contains。
        for row in TestCase.objects.filter(tags__icontains=tag).only("tags"):
            tags = row.tags or []
            if tag not in tags:
                continue
            for item in tags:
                match = _DOC_TAG_RE.fullmatch(str(item))
                if match:
                    return int(match.group(1))
    except Exception as exc:  # noqa: BLE001 - 溯源反查失败必须降级，不阻断执行
        logger.warning("Plan 上下文溯源反查失败（不影响执行）: %s", exc)
    return None


def plan_context_from_case(ai_case) -> dict:
    """由 AICase 溯源信息自动反查需求三件套；不可溯源返回空字典。"""
    if ai_case is None:
        return {}
    source_ref = str(getattr(ai_case, "source_ref", None) or "").strip()
    doc_id = _document_id_from_bridge_tags(source_ref) if source_ref else None
    if doc_id is None:
        doc_id = _document_id_from_case_text(ai_case)
    return build_plan_context(doc_id) if doc_id is not None else {}


def render_plan_block(plan_context: dict | None) -> str:
    """把 Plan 上下文渲染为精简 prompt 块；空上下文返回空串。"""
    if not isinstance(plan_context, dict) or not plan_context:
        return ""
    lines = ["\n\nPLAN CONTEXT (requirement three-products; target background only):"]
    title = _short_text(plan_context.get("title"), 100)
    if title:
        lines.append(f"Document: {title}")
    functional = plan_context.get("functional_items")
    if isinstance(functional, list) and functional:
        lines.append("Functional inventory:")
        for item in functional[:_MAX_FUNCTIONS]:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"- {item.get('seq', '')}. {_short_text(item.get('name'), 80)}: "
                f"{_short_text(item.get('summary'))}"
            )
    ui_items = plan_context.get("ui_items")
    if isinstance(ui_items, list) and ui_items:
        lines.append("UI elements:")
        for item in ui_items[:_MAX_UI_ITEMS]:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"- {_short_text(item.get('page'), 60)} / {_short_text(item.get('element'), 60)}: "
                f"{_short_text(item.get('desc'))}"
            )
    clarifications = plan_context.get("clarifications")
    if isinstance(clarifications, list) and clarifications:
        lines.append("Resolved clarifications:")
        for item in clarifications[:_MAX_CLARIFICATIONS]:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"- Q: {_short_text(item.get('question'))} -> A: {_short_text(item.get('answer'))}"
            )
    if len(lines) == 1:
        return ""
    lines.append("Do NOT modify test cases or assertions based on this background.")
    return "\n".join(lines)
