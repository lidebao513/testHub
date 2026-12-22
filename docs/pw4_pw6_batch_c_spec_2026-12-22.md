# 批次 C 专项方案：PW-4 按需读快照 + PW-6 Plan 阶段显性化

> 日期：2026-12-22
> 对应任务：#592 P3 批次 C（PW-4 驱动层按需读快照 + PW-6 Plan 阶段显性化）
> 上游决策：`docs/pw4_pw6_pw9_startup_precheck_2026-12-22.md` §4（D3 = 只做 Plan 显性化、放弃完整 Heal）
> 上游基线：PR #56（main `2181f5b`）落地的 `context_metrics.py` 与 `script_review.py`

---

## 0. 结论先行

| 子项 | 原始诉求 | 专项结论 | 落地方式 |
|---|---|---|---|
| **PW-4 驱动层按需读快照** | 改造 `Agent.run()` DOM 消息管线，每步只读必要快照降 Token | **不改造 browser-use 0.10.1 驱动层**；改为自有代码层「预探索精简快照索引按需注入」 | `build_snapshot_index` 正式接入 `_run_pre_explore` → `run_task` prompt（开关门控）→ `get_usage_snapshot` |
| **PW-6 Plan→Generate→Heal 三段固化** | 三段固化 + 用例自愈 | **只做 Plan 阶段显性化**；不做自动 Heal（与 PW-1/PW-2 断言来源纪律冲突） | 需求三件套 → `plan_context` → `run_full_process` → `run_task` prompt + 归因快照 |

**红线（全批遵守）**：零外部契约变更、默认空上下文零行为变化、非阻断（异常只记日志）、不改断言生成与闭环状态机、不新增依赖。

---

## 1. PW-4：为什么不动驱动层

### 1.1 批次 B 基线数据口径

`apps/ui_automation/context_metrics.py` 输出 `tokens_per_step`、`pre_explore_reduction_ratio`、`estimated_pre_explore_token_share`，并明确标注 `estimate_method = chars/4`。它是**粗估基线**，不是每步 DOM 的实测占比；因此不能据此断言「改造驱动层必然收益 X%」。

### 1.2 驱动层证据（browser-use 0.10.1）

| 检查点 | 实际代码 | 结论 |
|---|---|---|
| `BrowserProfile` | `venv/Lib/site-packages/browser_use/browser/profile.py` | 无 `max_dom_*` / `dom_*_limit` / `snapshot` 类原生裁剪开关 |
| `MessageManager.create_state_messages` | `.../agent/message_manager/service.py:291` | 仅 60k 字符硬截断（`MAX_CONTENT_SIZE`），无按需读快照能力 |
| 本仓既有 patch | `ai_base.py:1531-1601` | 已对 `ScreenshotWatchdog` / `DOMWatchdog` 做全局 monkey-patch |

若再 patch `MessageManager` 或 `AgentService` 的每步状态消息构造，会同时影响 #177 预探索、M-cost 统计、PW-1 Skill prompt 与三层断言，回归面大；当前模型额度受限，无法以真机 LLM 回归兜底。

### 1.3 替代落地：精简快照索引按需注入

在**自有代码层**把批次 B 已生成但未接线的 `build_snapshot_index` 用起来：

1. `context_metrics.py` 新增 `render_snapshot_index(index, max_items=15)`：把索引渲染为「序号 / label / tag（若摘要含 selector 则附带）」精简块，限制条数与字符，避免把 prompt 撑大；browser-use 0.10.1 的预探索元素以 `index` 定位，故索引主键是序号。
2. `ai_base.py` `_run_pre_explore`：生成 `self._snapshot_index = build_snapshot_index(self._pre_explore_summary)`（只读、非阻断）。
3. `ai_base.py` `run_task`：仅当 `pre_explore_on` 且索引非空时，在预探索指令块之后注入精简索引块，让模型按需引用已发现的元素而非重复扫整页 DOM。
4. `ai_base.py` `get_usage_snapshot`：新增 `snapshot_index` 字段（只增不改）。

> `UI_PRE_EXPLORE_ENABLED` 默认关闭，因此默认行为零变化；开启后获得可观测的索引注入与成本归因。

### 1.4 复开驱动层改造的条件

满足以下全部条件时再单独评估原生 DOM 管线改造：① 真机采集到 `tokens_per_step` 与每步 DOM 实测占比；② 模型额度可支撑完整回归；③ 明确 `MessageManager` patch 与既有 watchdog patch 的兼容边界。

---

## 2. PW-6：Plan 阶段显性化（不含 Heal）

### 2.1 需求侧三件套与缺口

`apps/requirement_analysis/models.py` 已落地 P0-1「需求三件套」：`FunctionalInventory`（功能清单）、`UIElementDescription`（界面元素描述）、`ClarificationItem`（待澄清项，含 answered/resolved 修订闭环）；`apps/testcases/bridge.py` 已实现三件套 → 测试用例草稿桥接（标签 `doc:<id>`）。

缺口：UI 执行链 `run_full_process` 从 `analyze_task` 直接进 `run_task`，未显式串接需求侧三件套，Plan 阶段隐含且不可观测。

### 2.2 落地设计

新增 `apps/ui_automation/plan_context.py`（纯函数 + 非阻断 ORM 读取）：

| 函数 | 职责 |
|---|---|
| `build_plan_context(document_id)` | 读取三件套，输出 `{document_id, title, functional_items, ui_items, clarifications, truncated}`；每项限长（最多 12 功能 / 12 界面 / 6 已解决澄清，单条 ≤120 字符）；缺文档或异常返回 `{}` |
| `plan_context_from_case(ai_case)` | 从 `AICase.source_ref` (`tg:<id>`) 反查 `TestCase.tags` 中的 `doc:<id>`，或提取描述中的 `doc:<id>`；找不到返回 `{}` |
| `render_plan_block(plan_context)` | 渲染精简「PLAN CONTEXT」prompt 块，并显式声明「仅作目标背景，禁止据此擅改断言或用例」 |

接线（全部为可选增量参数，不改既有返回结构）：

```
views.py (AICase 执行入口)
  └─ plan_context_from_case(ai_case)
       └─ run_full_process_sync(..., plan_context=...)
            └─ BrowserAgent.run_full_process(..., plan_context=...)
                 ├─ self._plan_context = plan_context
                 ├─ analyze_task()                    # Plan 显性化：仍由既定分析器产出 planned_tasks
                 └─ run_task()
                      ├─ final_task 注入 render_plan_block(self._plan_context)
                      └─ 注入 render_snapshot_index(self._snapshot_index)（PW-4）
  └─ get_usage_snapshot() → 新增 plan_context / snapshot_index 字段
```

### 2.3 明确不做

- **不做自动 Heal**：`closed_loop.py` 仅对 `RETRYABLE_VERDICTS={"error"}` 重试基础设施异常，不改用例/断言；PW-1 禁止 Agent 擅改用例，PW-2 要求关键业务禁止改断言。
- **不改 `analysis_callback` 契约**、**不改 `AIExecutionRecord` 表结构**（成本/Plan 归因随 `get_usage_snapshot` 只读输出）。

---

## 3. 验收口径

| 项 | 口径 |
|---|---|
| 单元测试 | `test_context_metrics.py`（含 `render_snapshot_index`）、新增 `test_plan_context.py`、`test_plan_stage_wiring.py` |
| 全量回归 | `apps/ui_automation/tests/` 全绿（基线 572 passed, 1 skipped） |
| 静态检查 | 新增文件 `ruff check` + `format --check` 全绿；历史文件改动行无新增 lint |
| 契约检查 | 所有既有调用方不传新参数时行为完全不变；`get_usage_snapshot` 只增字段 |
| CI | feature → PR → CI 5/5 → squash merge → ff-only 同步 main |

---

## 4. 实施与自测结果（2026-12-22）

| 文件 | 改动 |
|---|---|
| `context_metrics.py` | 新增 `render_snapshot_index`（限 15 条 / label 40 字符 / selector 80 字符，`max_items<=0` 返回空串） |
| `plan_context.py`（新） | `build_plan_context` / `plan_context_from_case` / `render_plan_block`，ORM 读取全部非阻断，三件套限长输出 |
| `ai_base.py` | `_run_pre_explore` 生成 `_snapshot_index`；`run_task` 在开关门控下注入快照索引与 Plan 背景块；`run_full_process` 新增可选 `plan_context`；`get_usage_snapshot` 只增 `snapshot_index` / `plan_context` 两字段 |
| `ai_agent.py` | `run_full_process_sync` 新增可选 `plan_context` 并透传（池化与非池化两条路径均覆盖） |
| `views.py` | AICase 执行入口非阻断构造 `plan_context_from_case(ai_case)` 并透传；ad-hoc 入口不传，零行为变化 |
| `test_context_metrics.py` | 扩展 `render_snapshot_index` 与 `get_usage_snapshot` 新字段断言（9 项） |
| `test_plan_context.py`（新） | 需求三件套读取、open 澄清过滤、溯源反查（bridge tags / 描述 doc 标签）、不可溯源与 ORM 异常降级（14 项） |
| `test_plan_stage_wiring.py`（新） | `run_full_process` 顺序与属性挂接、默认空上下文、`run_full_process_sync` 透传、`_run_pre_explore` 索引生成（4 项） |

| 检查 | 结果 |
|---|---|
| 针对性守护测试 | **27 passed** |
| `apps/ui_automation/tests/` 全量 | **592 passed, 1 skipped**（2 条既有 DeprecationWarning） |
| 新增 5 文件 `ruff check` + `format --check` | 全绿；历史文件改动行无新增 lint |
