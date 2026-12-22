# PW-8（attach 调试）处置决策

> 日期：2026-12-22
> 结论：**正式关闭（Closed as Covered / Won't Do），不新增代码、不单独立项**
> 关联任务：#585 P3 PW-8 处置决策 → 已完成关闭

---

## 1. 原始定义与诉求

来源：`docs/playwright_cli_skills_adoption_and_code_tradeoff_2026-10-20.md` 第 29 行（9 项能力权衡表第 8 项）。

| 字段 | 原始内容 |
|---|---|
| 能力名 | attach 到既有调试会话 |
| 场景 | CI 中 Playwright 失败，Agent 附着排查 |
| 价值 | 真实环境定位、省环境重建 |
| 成本 | 需暴露 attach 入口；调试态管理 |
| 优先级 | 低（进阶） |
| 定位 | 锦上添花 |

在 `docs/pw_skill_series_plan_2026-11-26.md` 中，attach 先被并入 PW-3b 范围，后拆出 3b-1 独立实施；PW-8 作为原始 9 项中的编号保留至本轮作处置决策。

---

## 2. 已落地能力逐项核对

| PW-8 诉求 | 当前落地情况 | 证据 |
|---|---|---|
| 暴露 attach 入口 | **已交付**：`apps/ui_automation/debug_attach.py`，默认关闭（必须显式设 `UI_CDP_URL`），支持 `python -m apps.ui_automation.debug_attach [--json]`；CDP URL 校验 + `safe_cdp_label` 只保留 host:port，日志与错误不泄露 token | PR #48（`feat: 新增只读 CDP attach 调试入口`），main `f21fc24`；CI 5/5 |
| 调试态管理 | **已交付**：`probe_attached_page()` 退出时 `session.stop()` 只 detach、不关闭外部浏览器；3b-2 每 alias 固定 profile + 僵尸清理；3b-3 会话池 `GET/POST /api/ui-automation/session-pool/{stats,stop}/`（管理员 stop、busy 409/force、未知 alias no-op） | PR #49/#50/#52/#53/#54/#55，main `5d40ef0` |
| 真实环境定位 | **已交付**：只读探测读取当前页 title/URL/元素数；DOM 摘要在裸 `BrowserSession.connect()` 下抛 `ValueError` 时降级元素数为 0，不阻断 title/URL；`--json` 输出纯净（root logger stdout handler 改道 stderr） | 真机验收 `ui_verify/evidence/pw3b_attach_2026-11-26/acceptance_summary.json`：**8/8 PASS**（Chrome 151.0.7922.174，CDP 9223，含外部浏览器存活、token 不泄露、默认关闭 rc=2） |
| 插件/驱动层兼容 | **已交付**：3b-1 真机暴露两缺陷已修复（DOM 摘要降级、日志改道时序），PR #50 CI 5/5 | `ui_verify/evidence/pw3b_attach_2026-11-26/`；main `a0ba322` |
| "Agent 附着后继续执行/自愈" | **刻意不做**（见 §3） | `debug_attach.py` 源码守卫 `test_module_has_no_task_execution_entry`：无 `run_task`/`Agent(`/`navigate_to`/`click(`/`fill(` |
| CI 失败自动附着排查 | **不具备底座**：当前 GitHub Actions 为短生命周期 runner，失败即销毁，无持久调试浏览器与 CDP 暴露通道；实现需重做 CI 编排与浏览器驱动层 | `docs/playwright_cli_skills_adoption_and_code_tradeoff_2026-10-20.md` 权衡结论 |

---

## 3. 关闭理由

1. **入口与调试态管理这两个真实成本项已由 3b-1 全额交付并真机验收**，PW-8 的主要价值（真实环境定位、省环境重建）已通过只读 attach 达成。
2. **可写/可执行 attach 与现有架构冲突，且已有更安全的替代路径**：
   - browser-use 0.10.1 无 browser context 隔离，单 Chrome 上 attach 多任务必串味；
   - `agent.run()` 硬编码 start/kill，且每任务 `asyncio.run()` 新 loop + `_stop_event_buses()` 会停掉池内 bus，跨任务存活不可行（见 `.workbuddy/memory/2026-11-26.md` 调研结论）；
   - 对既有调试会话做写操作会污染现场，与"只读排查"诉求相悖。
   - 替代路径：**3b-3 alias 进程内会话池 + 命名会话**（同 alias 复用登录态、CDP 复用、双 alias 身份隔离，真机 20/21 PASS + 修复复验 PASS），需要"继续执行"时走池化路径而非 attach。
3. **CI 失败附着排查属重做驱动层**：需持久调试会话 + CI 现场保留 + CDP 暴露，投入高、收益低（原始定位即"低（进阶）/锦上添花"），与当前受保护 main + 5 项 CI 门禁的节奏不匹配。

**结论**：PW-8 关闭，不补代码、不另立项；后续精力集中在 #586（PW-4~PW-6 / PW-9 启动前置拍板）。

---

## 4. 自测结果（2026-12-22）

| 检查 | 命令 / 来源 | 结果 |
|---|---|---|
| attach 与会话池守护测试 | `venv/Scripts/python.exe -m pytest apps/ui_automation/tests/test_debug_attach.py apps/ui_automation/tests/test_session_pool.py apps/ui_automation/tests/test_session_pool_admin_api.py -q` | **48 passed**（17 + 15 + 16），2 条既有 DeprecationWarning |
| 真机 attach 证据复核 | `ui_verify/evidence/pw3b_attach_2026-11-26/acceptance_summary.json` | **8/8 PASS**，verdict=PASS |
| 业务代码改动 | `git status --short` | **无**（仅新增本决策文档；两份此前的大模型文档仍为 untracked） |

---

## 5. 关闭后的替代操作路径

- **排查既有浏览器现场**：显式设 `UI_CDP_URL=http://127.0.0.1:<port>`，执行 `python -m apps.ui_automation.debug_attach --json` 读取当前页 title/URL；探测结束只 detach，外部浏览器不受影响。
- **需要继续跑自动化 / 复用登录态**：使用 3b-2 命名会话（`UI_SESSION_ALIAS_ENABLED` + `UI_SESSION_STATE_DIR`）或 3b-3 会话池（`UI_SESSION_POOL_ENABLED`，默认关闭），通过 `/api/ui-automation/session-pool/stats/` 与 `stop/` 运维；**不要**把执行链接到 attach 上。

---

## 6. 复开条件（仅当全部成立时重新评估）

1. browser-use 升级后提供真正的 browser context 隔离，或驱动层支持多任务安全共享单 CDP；
2. CI 具备失败现场持久化与受控 CDP 暴露能力（且不扩大凭据面）；
3. 出现明确的真实业务阻塞案例，证明 3b-3 池化路径无法满足而必须 attach 既有会话。

---

## 7. 关联任务状态

| 编号 | 事项 | 状态 |
|---|---|---|
| #584 | PW-7 密钥卫生扩展盘点 | 已完成，证据齐备，建议关闭（待拍板） |
| **#585** | **PW-8 处置决策** | **已完成 → 正式关闭（本文档）** |
| #586 | PW-4~PW-6 / PW-9 系列启动前置 | pending（唯一剩余任务，未拍板） |
