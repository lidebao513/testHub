"""PW-4 批次 B：AI 上下文成本基线与预探索快照复用（纯函数、零行为变化）。

口径说明（诚实基线，不虚构精确值）：
- browser-use 0.10.1 的 ``Agent.run()`` 每步把完整 DOM 作为输入重发，
  本模块**不**hook 其内部消息管线，因此不宣称能测到「每步 DOM token 占比」；
- 本模块度量的是**预探索快照裁剪率**与**每步 token 均值**，以及基于
  ``chars/4`` 的粗估占比（明确标注 ``estimate_method``），为批次 C 是否
  改造驱动层提供决策数据；
- ``build_snapshot_index`` 把预探索结果整理成精简索引，供后续按需读快照复用。
"""

from __future__ import annotations

from typing import Any

_CHARS_PER_TOKEN = 4


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(0.0, round(float(value), 4))
    except (TypeError, ValueError):
        return None


def build_context_metrics(
    usage: dict | None,
    pre_explore: dict | None,
    steps: int | None = None,
) -> dict:
    """由现有用量与预探索摘要构造上下文成本基线；缺字段时安全降级为 None。"""
    usage = usage if isinstance(usage, dict) else {}
    pre_explore = pre_explore if isinstance(pre_explore, dict) else {}

    prompt_tokens = _as_int(usage.get("prompt_tokens"))
    completion_tokens = _as_int(usage.get("completion_tokens"))
    step_count = _as_int(steps if steps is not None else usage.get("steps"))
    raw_elements = _as_int(pre_explore.get("raw_element_count"))
    kept_elements = _as_int(pre_explore.get("count"))
    snapshot_chars = _as_int(pre_explore.get("snapshot_chars"))

    tokens_per_step = None
    if prompt_tokens is not None and step_count:
        tokens_per_step = _as_float(prompt_tokens / step_count)

    reduction_ratio = None
    if raw_elements and kept_elements is not None and kept_elements <= raw_elements:
        reduction_ratio = _as_float(1 - kept_elements / raw_elements)

    estimated_tokens = _as_float(snapshot_chars / _CHARS_PER_TOKEN) if snapshot_chars else None
    estimated_share = None
    if estimated_tokens and prompt_tokens:
        estimated_share = _as_float(min(1.0, estimated_tokens / prompt_tokens))

    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "steps": step_count,
        "tokens_per_step": tokens_per_step,
        "pre_explore_raw_elements": raw_elements,
        "pre_explore_kept_elements": kept_elements,
        "pre_explore_reduction_ratio": reduction_ratio,
        "pre_explore_snapshot_chars": snapshot_chars,
        "estimated_pre_explore_tokens": estimated_tokens,
        "estimated_pre_explore_token_share": estimated_share,
        "estimate_method": f"chars/{_CHARS_PER_TOKEN}",
    }


def build_snapshot_index(pre_explore: dict | None) -> list[dict]:
    """把预探索元素清单转为精简索引，供按需读快照复用（本批仅生成，不接执行链）。"""
    pre_explore = pre_explore if isinstance(pre_explore, dict) else {}
    elements = pre_explore.get("elements")
    if not isinstance(elements, list):
        return []
    index: list[dict] = []
    for item in elements:
        if not isinstance(item, dict):
            continue
        index.append(
            {
                "index": item.get("index"),
                "label": item.get("label"),
                "tag": item.get("tag"),
                "selector": item.get("selector"),
            }
        )
    return index


_MAX_INDEX_ITEMS = 15
_MAX_LABEL_CHARS = 40
_MAX_SELECTOR_CHARS = 80


def render_snapshot_index(index: list[dict] | None, max_items: int = _MAX_INDEX_ITEMS) -> str:
    """把精简索引渲染为可注入 prompt 的「按需读快照」块；无索引返回空串。

    与批次 B 的 ``build_snapshot_index`` 配套：只渲染已裁剪的索引，
    不触碰 browser-use 0.10.1 的 DOM 消息管线。
    """
    if not isinstance(index, list) or not index:
        return ""
    try:
        limit = min(int(max_items), 50)
    except (TypeError, ValueError):
        limit = _MAX_INDEX_ITEMS
    if limit <= 0:
        return ""

    lines: list[str] = []
    for item in index[:limit]:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        label = " ".join(str(item.get("label") or "").split())[:_MAX_LABEL_CHARS]
        tag = str(item.get("tag") or "").strip()
        selector = " ".join(str(item.get("selector") or "").split())[:_MAX_SELECTOR_CHARS]
        if idx is None and not label and not selector:
            continue
        head = f"[{idx}]" if idx is not None else "[-]"
        parts = [head]
        if label:
            parts.append(f'"{label}"')
        if tag:
            parts.append(f"<{tag}>")
        if selector:
            parts.append(f"selector={selector}")
        lines.append(" ".join(parts))
    if not lines:
        return ""
    return (
        "\n\nPRE-EXPLORED ELEMENT INDEX (use on demand; prefer these selectors"
        " over re-reading the full DOM):\n" + "\n".join(lines)
    )
