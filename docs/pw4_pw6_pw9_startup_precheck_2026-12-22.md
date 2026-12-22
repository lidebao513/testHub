# PW-4 / PW-5 / PW-6 / PW-9 启动前置方案

> 日期：2026-12-22
> 对应任务：#586 P3 PW-4~PW-6 / PW-9 系列启动前置
> 性质：启动前置调研与决策建议；D1/D2 已于同日拍板并完成批次 A/B 实施与自测，D3/D4 决策归档（见 §4–§5）
> 原始定义来源：`docs/playwright_cli_skills_adoption_and_code_tradeoff_2026-10-20.md` §1（第 25–30 行）、`docs/optimization_batches_2026-10-20.md`（第 65–70 行）

---

## 0. 结论先行（建议决策）

| 项 | 原始预期收益 / 优先级 | 前置核查结论 | 建议决策 |
|---|---|---|---|
| **PW-4 快照式上下文降 Token** | 降本明显、改造成本可控 / 中 | **关键发现：browser-use 0.10.1 `BrowserProfile` 无原生 DOM/快照裁剪开关**；本仓已有预探索截断 + 日 token 预算 + 模型分级路由，但 `Agent.run()` 每步仍全量 DOM 重发 | **分两步**：先做低成本「token 基线度量 + 预探索快照复用」（批次 B）；真改执行链 DOM 管线另出专项方案，不跟本批 |
| **PW-5 AI 生成代码评审门禁** | 拦 flaky 定位器、缺断言 / 中 | 落点明确（`views_script_generate.py` preview → `TestScript` draft 落库）；现有 CI 5 项 + testgen 八环**均不覆盖生成脚本质量** | **建议首选启动（批次 A）**：纯静态评审器接入生成/落库前置，不接 CI 八门禁，低成本高确定收益 |
| **PW-6 Plan→Generate→Heal 三段固化** | 用例自愈、降低维护成本 / 中 | `UI_TEST_SKILL.md` 三段是「观察→执行→核验」，Heal 明确未实现；`closed_loop.py` 仅 `RETRYABLE_VERDICTS={"error"}` 重试基础设施异常 | **不做完整 Heal**：与 PW-2 断言来源纪律和 PW-1「禁止擅改用例/断言」直接冲突；如要做只做「Plan 阶段显性化」，另拍 |
| **PW-9 CLI 作为 MCP 备选** | 少一层集成 / 低（可选） | 已有 `pw_mcp_client.py`（含 `_default_cli_js`）、`mcp_runner.py`、`services/testgen/cli/main.py`、`debug_attach.py`、5 个 manage command | **建议关闭（评估即结论）**：CLI 已作为 MCP 内部备选与调试入口存在，无独立用户价值 |

**推荐编排**：批次 A（PW-5）→ 批次 B（PW-4 低成本部分）→ 批次 C（PW-4 驱动层 / PW-6 Plan 另拍）；PW-9 直接关闭归档。

---

## 1. 逐项现状核对（代码证据）

### 1.1 PW-4 快照式上下文降 Token

| 维度 | 现状 | 证据 |
|---|---|---|
| 已有降本措施 | 预探索摘要裁剪：`_PRE_EXPLORE_MAX_TEXT=40`、`_PRE_EXPLORE_MAX_ELEMENTS=60`、`_PRE_EXPLORE_RENDER_LIMIT`；噪声元素过滤 | `apps/ui_automation/ai_base.py:643-644,710-798` |
| 已有成本护栏 | `llm_budget.load_settings()` 日 token 预算、失败即拒跑；token 用量回调统计与成本归因；#178 模型分级路由 simple→flash / complex→strong | `ai_base.py:823-846,1667-1710,1876-1930,1987-1994`；`agents` 路由逻辑见 `ai_base.py:2006-2013` |
| 未覆盖的缺口 | `Agent.run()` 执行链每步把完整 DOM 作为输入重发（代码注释明确）；`browser_use/browser/profile.py` 中无 `max_dom_*` / `dom_*_limit` / `snapshot` 类原生配置 | `ai_base.py:1987-1989`；`venv/Lib/site-packages/browser_use/browser/profile.py`（仅 trace 的 DOM snapshots 字样） |
| 改造风险 | `ai_base.py` 已对 `ScreenshotWatchdog`、`DOMWatchdog` 做全局 monkey-patch（`:1531-1601`），再叠加 DOM 消息管线改造会影响 #177 预探索、M-cost 统计、PW-1 Skill prompt，回归面大 | `ai_base.py:1531-1601` |

**前置判断**：原文「改造成本可控」的假设在 0.10.1 版本下不成立。若目标是真降执行链 token，必须先做 token 基线度量（确认每步 DOM 占比），再评估是否值得改驱动层。

### 1.2 PW-5 AI 生成代码评审门禁

| 维度 | 现状 | 证据 |
|---|---|---|
| 产物入口 | `POST /ui-automation/scripts/generate`，支持 `python` / `javascript`，产物为 preview 不落库；前端确认后由 `TestScript` 创建接口以 `status='draft'` 落库（两段式） | `apps/ui_automation/views_script_generate.py:1-12,58-125`；`apps/ui_automation/views.py:608-629` |
| 已有防线 | `is_safe_target_url`（云元数据/内网私有段拦截）、`_mask_secret_in_text` 生成前后凭据打码、禁用 `browser_run_code_unsafe` | `views_script_generate.py:6-11,39-55,86-110`；`pw_mcp_client.py:87` |
| 缺口 | 无针对生成脚本的静态质量评审：flaky 定位器（哈希 class、裸坐标、`nth-child` 脆弱链）、缺断言、裸 `sleep`、明文凭据 | 现有 CI `.github/workflows/ci.yml`（PR 标题 / django-tests / frontend-lint / secret-scan）+ `testgen-gate.yml`（八环，仅 `services/testgen`）均无此环 |

**前置判断**：落点清晰、可纯静态实现，不需要动 CI 八门禁；建议作为首个启动批次。

### 1.3 PW-6 Plan→Generate→Heal 三段固化

| 维度 | 现状 | 证据 |
|---|---|---|
| Skill 纪律 | `UI_TEST_SKILL.md` 已定义三段「观察 → 执行 → 核验」，并**明确声明不支持自动修复用例（Heal 未实现）**，失败只产出诊断建议 | `apps/ui_automation/skills/UI_TEST_SKILL.md:5-7` |
| 闭环编排 | #183 `ClosedLoopOrchestrator` 状态机 `PENDING→DISPATCHED→EXECUTED→ASSERTED→REFLOWED→终态`，仅 `RETRYABLE_VERDICTS={"error"}` 重试基础设施异常，不改用例/断言 | `apps/ui_automation/closed_loop.py:106-191,240-303` |
| Plan 阶段 | 需求侧三件套（P0-1）已存在，但未与 UI 执行链显式串接为 Plan 阶段 | `docs/optimization_batches_2026-10-20.md:27` 及已完成的 P0-1 需求三件套 |

**前置判断**：完整 Heal 与 PW-2 断言来源纪律（关键业务禁止改断言）和 PW-1 纪律文本冲突；若强做，需先定义「允许 Heal 改什么、禁止改什么」的白名单策略，属高成本决策，不建议直接启动。

### 1.4 PW-9 CLI 作为 MCP 备选

| 维度 | 现状 | 证据 |
|---|---|---|
| MCP 客户端 | `PlaywrightMcpClient`、`generate_script`、`_default_cli_js`（CLI 兜底）、`mcp_runner.start_case_execution` | `apps/ui_automation/pw_mcp_client.py:163,257,286,316`；`mcp_runner.py:218` |
| 现有 CLI | `services/testgen/cli/main.py`、`apps/ui_automation/debug_attach.py`（只读 attach CLI）、5 个 manage command（含 `run_smoke_patrol`） | `apps/core/management/commands/` |
| 原始定位 | 「先评估再决定，不急」，低（可选） | `docs/playwright_cli_skills_adoption_and_code_tradeoff_2026-10-20.md:30` |

**前置判断**：评估已完成，CLI 能力以 MCP 内部备选形态存在，独立 CLI 与 `debug_attach` / `testgen cli` 重叠，建议直接关闭。

---

## 2. 关键冲突与前置风险

1. **PW-6 Heal × PW-2 断言来源纪律**：PW-2 的护栏要求关键业务禁止 Agent 改断言，非关键改动须记录来源与 diff（`docs/pw_skill_series_plan_2026-11-26.md:15`）；Heal 天然倾向改定位器/断言，二者须先定策略边界，否则会制造假阳性。
2. **PW-4 驱动层改动 × 既有 monkey-patch**：`ai_base.py` 已全局 patch watchdog 与 `ChatOpenAI`，叠加 DOM 上下文裁剪会放大回归面；且 browser-use 0.10.1 无原生开关，不可期待"改配置即可"。
3. **PW-5 双语言评审**：生成脚本支持 `python` / `javascript`，静态评审须覆盖两种语法，且保持只增不改现有 `status='draft'` 契约，避免破坏前端预览/确认流程。
4. **资源约束**：当前模型额度已多次耗尽（12-15 qwen4-max free quota 用尽），真机 LLM 回归不可作为批次 A 的唯一起码条件；应以针对性单测 + 静态负面样例为主。

---

## 3. 建议分批路线

| 批次 | 内容 | 前置依赖 | 验收口径 |
|---|---|---|---|
| **A（推荐先做，P2）** | PW-5 生成代码静态评审门禁：新增独立评审模块（纯静态、无新依赖），接入 `ScriptGenerateView` preview 与 `TestScript` draft 落库前；只拦高危项（无断言、哈希 class/裸坐标、凭据明文、危险 API），输出可读理由，不改 `draft` 契约 | 无 | 针对性单测（正/负样例）+ `test_script_generate.py` 回归 + ruff |
| **B（可选，P3）** | PW-4 低成本部分：token/DOM 占比基线度量（复用现有 `TokenUsageCounter`），预探索快照复用增强，形成实测降本数据 | 无 | 同页面前后 token 对比 + `test_cost_guard.py` 全绿 |
| **C（需再拍板）** | PW-4 驱动层按需读快照；PW-6 Plan 阶段显性化（不含 Heal） | 批次 B 实测数据 + PW-2 策略边界 | 另出专项方案后再实施 |
| **关闭** | PW-9 CLI 备选（评估即结论） | 无 | 决策归档，不补代码 |

---

## 4. 决策结果与实施记录（2026-12-22 拍板）

| # | 决策点 | 结果 | 落地情况 |
|---|---|---|---|
| D1 | 批次 A（PW-5 静态评审门禁） | **启动** | ✅ 已实施，见 §5.1 |
| D2 | 批次 B（PW-4 低成本基线度量 + 预探索增强） | **启动** | ✅ 已实施，见 §5.2 |
| D3 | PW-6 三段固化 | **只做 Plan 显性化，放弃完整 Heal**（归属批次 C，另出专项方案） | 决策已定，未实施 |
| D4 | PW-9 CLI 备选 | **正式关闭（评估即结论）**，与 PW-8 同样归档 | 决策已定，不补代码 |

---

## 5. 已实施批次与自测结果

### 5.1 批次 A：PW-5 生成代码静态评审门禁

| 文件 | 改动 |
|---|---|
| `apps/ui_automation/script_review.py`（新） | 纯静态评审器 `review_script(content, language)`，零新依赖；拦 `NO_ASSERTION` / `FLAKY_HASH_CLASS` / `FLAKY_RAW_COORDINATE` / `UNSAFE_API` / `PLAINTEXT_SECRET`，`BARE_SLEEP`（≥1s）仅 warning；报告不含凭据明文 |
| `apps/ui_automation/views_script_generate.py` | preview 响应附加 `review` 字段，不阻断人工复核；记录高危规则码日志 |
| `apps/ui_automation/views.py` | `TestScriptViewSet.perform_create` 仅对 `status='draft'` 的 AI 草稿落库前拦截高危项；人工脚本默认 `status='confirmed'` 零行为变化，不改 `draft` 契约 |
| `apps/ui_automation/tests/test_script_review.py`（新） | 16 项守护测试（双语言、四类高危、warning、注释、脱敏、preview、draft 拦截/放行、confirmed 放行） |
| `apps/ui_automation/tests/test_script_generate.py` | 草稿态往返测试的占位脚本补 1 条断言以符合新门禁口径（保留原验证意图） |

### 5.2 批次 B：PW-4 低成本上下文度量与快照复用

| 文件 | 改动 |
|---|---|
| `apps/ui_automation/context_metrics.py`（新） | `build_context_metrics` 输出 `tokens_per_step`、预探索裁剪率、快照字符数与 `chars/4` 粗估占比（明确标注 `estimate_method`，不虚称实测每步 DOM 占比）；`build_snapshot_index` 输出精简索引供批次 C 按需读快照复用 |
| `apps/ui_automation/ai_base.py` | `_run_pre_explore` 摘要增 `raw_element_count` / `snapshot_chars`；`get_usage_snapshot` 增 `context_metrics` 字段（只增不改） |
| `apps/ui_automation/tests/test_context_metrics.py`（新） | 7 项守护测试（空值、裁剪率、零除保护、占比封顶、快照索引、usage 集成） |

### 5.3 自测汇总

| 检查 | 结果 |
|---|---|
| 启动前置基线体检（实施前） | 98 passed |
| 批次 A（新增评审 + 脚本生成回归） | 27 passed |
| 批次 B（上下文度量 + 成本护栏） | 17 passed |
| `apps/ui_automation/tests/` 全量回归 | **572 passed, 1 skipped**（2 条既有 DeprecationWarning） |
| 新增 4 文件 `ruff check` + `ruff format --check` | 全绿；历史文件改动行无新增 lint 问题 |
| 业务代码提交 | 未提交（按仓库约定，待授权走 feature → PR） |

---

## 6. 后续任务表

| 优先级 | 编号 | 事项 | 状态 | 未做项 |
|---|---|---|---|---|
| P3 | #586-3 | 批次 C：PW-4 驱动层按需读快照 + PW-6 Plan 阶段显性化 | 待专项方案 | 基于批次 B 基线数据评估是否改 browser-use 消息管线；Plan 阶段显式串接需求侧三件套；不含自动 Heal |
| P3 | #586-4 | PW-9 关闭归档 | 已完成决策 | 仅留痕，不补代码 |
| P3 | #584 | PW-7 密钥卫生扩展关闭确认 | 待拍板 | 盘点已完成，建议正式关闭不补代码 |
| P3 | — | 本批代码提交流程 | 待授权 | feature 分支 → commit → PR → CI 5/5 → squash merge → ff-only 同步 main |
