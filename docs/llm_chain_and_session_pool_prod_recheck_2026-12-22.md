# 新链真实额度验证与会话池生产启用前复验（2026-12-22）

> 两项结论：**新链 4 个启用模型真实调用全部 200、链路健康**；**3b-3 双 alias 会话池完整链路真机复验 21/21 PASS**。
> 证据：`ui_verify/evidence/llm_chain_live_check_2026-12-22.json`、`ui_verify/evidence/pw3b_pool_prod_recheck_2026-12-22/acceptance_report.md`。

## 一、新链真实额度验证

### 1.1 真实调用结果（dashscope 兼容网关，真实 key）

| 模型 | 原登记 | 真实调用 | 处置 |
|---|---|---|---|
| `kimi-k3.1-pro` | on | 200（额度充足） | 保留链头；修复 temperature 参数兼容 |
| `decision-model` | on | **400 `url error`**（稳定复现 3 次，网关不可路由） | 登记册改 `off` 并移出链；`400 参数错误不降级`，保留待确认真实 API model id 后重开 |
| `glm-5.4` | on | 200 | 保留 |
| `qwen4-35b-a3b` | on | 200 | 保留 |
| `deepseek-v4.1-flash-1214` | on | 200 | 保留 |

实际生效链（按到期升序、4 个模型）：`kimi-k3.1-pro → glm-5.4 → qwen4-35b-a3b → deepseek-v4.1-flash-1214`。
判定脚本 `scripts/llm_model_registry_check.py` 全绿；`load_settings()` 与 `engine/llm_fallback.chat_with_fallback()` 对 4 个模型逐个真实调用全部成功。

### 1.2 本轮暴露并修复的两处兼容性缺陷

1. **`decision-model` 400 硬阻塞**：在 `services/testgen/.env` 与根 `.env` 中把登记册开关改 `off`、移出 `LLM_MODEL_CHAIN` / `EXPERT_MODEL_CHAIN`；同步更新两份配置/规格文档。
2. **`kimi-k3` 不支持 `temperature`**：
   - `services/testgen/engine/llm_fallback.py` 新增 `_supports_temperature()`，对 `kimi-k3` 系列剔除 `temperature`（400 不降级，否则链头直接判死）；
   - `apps/ui_automation/ai_base.py` 的 `_SPECIAL_MODEL_TEMPERATURE` 新增 `('kimi-k3', None)` 且置于 `('kimi', 1.0)` 之前，`_build_chat_llm()` 在 `temperature is None` 时不传该参数；
   - 两份守护测试新增 `test_kimi_k3_omits_temperature` 与 `test_temperature_kimi_k3_omits_parameter`。

### 1.3 403 FreeTierOnly 自动落盘与顺延

额度状态文件 `services/testgen/data/llm_quota_state.json` 当前为 `{"models": {}}`（无已耗尽标记）。`chat_with_fallback()` 的降级机制（403 + `AllocationQuota.FreeTierOnly` → `mark_quota_exhausted()` 落盘 → `check_call()` 本地跳过并顺延）由 `tests/test_llm_fallback.py`、`tests/test_llm_budget.py` 守护测试覆盖，本轮 48 passed；真实触发需等待某个模型实际耗尽免费额度。

### 1.4 配套数据库配置同步

`AIModelConfig`（`browser_use_text` / `writer` / `reviewer` 三个 active 角色）的 `model_name` 原为旧批次 `qwen4-max,kimi-k1.1-pro,deepseek-v4.1-flash,glm-5.3`，已同步为 4 模型新链。

## 二、会话池生产启用前复验（3b-3 双 alias 完整链路）

环境：真实 Chrome + browser-use 0.10.1 + 真实 LLM（kimi-k3.1-pro）+ 本地前后端（8900/3900）+ `UI_SESSION_POOL_ENABLED=true`。

| 分组 | 检查 | 结果 |
|---|---|---|
| 池化预热 / 复用 / 并发 | 双 alias 真实登录、免登录复用、并发身份不串 | 6/6 PASS |
| CDP 与隔离 | 两 alias warm→reuse CDP 端点与 session_id 完全一致且互不相同 | PASS |
| 回收与归档 | `pool.stop()` 后 entry 清空、正式 state 含 Cookie、runtime 无残留 | PASS |
| 双回退 | 关池开关回退 3b-2 命名会话仍免登录；关 alias 开关回退临时 profile 跳登录页 | 2/2 PASS |
| 凭据卫生 | 6 个 Cookie 值仅扫描不记录；文件 0 命中（11 个）、业务表 0 命中（107 模型/2 行）、截图 2/2 PASS、测试用户清理完成 | PASS |

**总评：21/21 PASS**（`ui_verify/evidence/pw3b_pool_prod_recheck_2026-12-22/acceptance_report.md`）。

> 过程说明：阶段 5 首次运行时浏览器实例偶发挂起（日志 11 分钟无输出、CPU 0）；清理残留 Chrome 后以 `verify_fallback_and_hygiene.py` 单独补跑阶段 5/6 与凭据卫生扫描，合并前 6 轮日志生成完整 21 项结论，全部 PASS。

## 三、生产启用建议

- `UI_SESSION_POOL_ENABLED` 仍**默认关闭**（代码默认值不变，零行为变化）。
- 复验已证明池化链路与回退路径均可用；建议生产按灰度启用：先单 worker / 单 alias 开启，观察 `GET /api/ui-automation/session-pool/stats/` 与归档状态，再扩到多 alias。
- 跨进程登录态仍依赖 `SessionRegistry` state 文件；池是进程内 alias 级会话池，HTTP stop 端点 `scope=current_worker`。

## 四、自测汇总

| 检查 | 结果 |
|---|---|
| 模型登记册判定脚本 | 链路健康（4 个可用 + 1 个 off） |
| `tests/test_llm_fallback.py` + `test_llm_budget.py` + `test_model_registry.py` | 48 passed |
| `apps/ui_automation/tests/test_model_routing.py` + `test_cost_guard.py` | 59 passed |
| `apps/ui_automation/tests/` 全量 | 593 passed, 1 skipped |
| `ruff check` 改动行 / 新增文件 | 全绿 |
| 3b-3 双 alias 真机复验 | 21/21 PASS |
