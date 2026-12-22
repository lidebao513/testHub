# 大模型配置迁移指南 · 2026-12-17 批次

> **用途**：把本批次「免费大模型登记册 + 降级链 + 登记日 + 清空历史额度」的**配置**迁移到另一个项目。
> **边界**：目标项目功能代码已完成，本次只动配置（环境变量），不涉及任何功能代码改动。
> **前提**：目标项目已具备 LLM 成本护栏代码（`llm_budget.py`）和校验脚本（`llm_model_registry_check.py`）；若没有，见 [§7](#7-目标项目没有护栏代码怎么办)。

---

## 0. 一页速览（TL;DR）

本次一共改了 **4 件事**，全部是配置层：

| # | 改什么 | 环境变量 | 在哪改 | 值（本批次） |
|---|--------|----------|--------|--------------|
| 1 | 换模型登记册 | `LLM_MODEL_REGISTRY` | 项目 `.env`（+ sidecar `.env`） | 5 个模型，见 [§4](#4-本批次模型清单与逐项检查) |
| 2 | 换文本降级链 | `LLM_MODEL_CHAIN` | 同上 | 按到期升序 5 个模型 |
| 3 | 更新时间戳 | `LLM_MODEL_REGISTRY_SNAPSHOT` | 同上 | `2026-12-17`（登记当天，**不是**每天滚动） |
| 4 | 清空历史额度标记 | 运行脚本 | 命令行 | `--clear-quota` |

---

## 1. 本次变更的四件事（解释）

### 1.1 换登记册模型名
旧批次模型（如 `glm-5.3`、`deepseek-v4.1-flash`、`qwen4-max`）到期/额度耗尽，整批换成新截图里的 5 个模型。**模型名逐字替换**，包括后缀（`deepseek-v4.1-flash-1214` 的 `-1214`、`qwen4-35b-a3b` 的 `-a3b` 都不能省）。

### 1.2 换降级链
`LLM_MODEL_CHAIN` 决定模型不可用时「下一个试谁」。书写顺序**必须按到期日升序**（用完即停：先消耗快过期的）。即使写乱，运行期也会自动重排，但**配置里写对**能避免误读。

### 1.3 更新时间戳
`LLM_MODEL_REGISTRY_SNAPSHOT` 是「你拿到截图、把模型写进配置的那一天」。它是「长期/留空到期」模型的起算基准，**换批次必须更新**。写成今天以后每天滚动是错的——那会导致模型永不过期。

### 1.4 清空历史额度标记
护栏会把「免费额度已耗尽」的模型标记落盘（`AllocationQuota.FreeTierOnly`），之后自动跳过。**换批次后必须清掉旧标记**，否则可能出现「新模型明明有额度却被当成耗尽」。同时建议核对/归零用量账本（见 [§5 步骤 5](#5-更换批次-sop六步)）。

---

## 2. 配置清单（可直接复制）

### 2.1 核心三件套（必改）

把下面三行写进项目的 `.env`（如果项目有 sidecar，如 `services/testgen/.env`，**两处都要写同样的值**）：

```dotenv
LLM_MODEL_REGISTRY=glm-5.4|llm|2027-03-05|on,kimi-k3.1-pro|llm|2027-02-02|on,deepseek-v4.1-flash-1214|llm|2027-03-16|on,decision-model|llm|2027-02-24|off,qwen4-35b-a3b|llm|2027-03-05|on
LLM_MODEL_CHAIN=kimi-k3.1-pro,glm-5.4,qwen4-35b-a3b,deepseek-v4.1-flash-1214
LLM_MODEL_REGISTRY_SNAPSHOT=2026-12-17
```

### 2.2 配套护栏参数（本批次沿用，未改；供对照）

```dotenv
LLM_MODEL_DEFAULT_EXPIRY_DAYS=30      # 到期留空时按「登记日 + 30 天」失效
LLM_EXPIRY_GUARD_MINUTES=60           # 距到期 < 60 分钟提前禁用，避免跨期扣费
LLM_QUOTA_STATE_PATH=                 # 留空 = data/llm_quota_state.json
LLM_BUDGET_ENFORCE=on
LLM_DAILY_TOKEN_BUDGET=300000
```

### 2.3 ⚠️ allowlist 一致性（最容易踩的坑）

如果项目配了 `LLM_MODEL_ALLOWLIST`，它**优先级高于登记册**——门禁只放行白名单内的模型，链上其他模型会被直接拦掉。因此：

> **换了 `LLM_MODEL_CHAIN` / `LLM_MODEL_REGISTRY` 后，必须同步把 `LLM_MODEL_ALLOWLIST` 改成新模型名（或留空）。**

本仓库 sidecar 曾存在未同步隐患：`LLM_MODEL_ALLOWLIST` 一度仍是旧批次 `glm-5.3,deepseek-v4.1-flash,kimi-k3.1-pro,qwen4-max`，会把新链上模型全部拦掉；2026-12-17 已按本批次改为留空。迁移到目标项目时请对照下面二选一：

```dotenv
LLM_MODEL_ALLOWLIST=                  # 推荐：留空，交给登记册 + 付费关键字判定（深链等其它 provider 不受影响）
# 或显式列出全部新模型（逗号分隔，逐字一致）：
# LLM_MODEL_ALLOWLIST=glm-5.4,kimi-k3.1-pro,deepseek-v4.1-flash-1214,qwen4-35b-a3b
```

---

## 3. 字段与格式规范

### 3.1 `LLM_MODEL_REGISTRY` 四段式

```
模型名|类型|到期日|开关, 模型名|类型|到期日|开关, ...
```

| 段 | 含义 | 合法值 / 规则 |
|----|------|---------------|
| ① 模型名 | 调用时传入的模型 ID | 逐字一致，大小写不敏感；含 `-flash-1214`、`-a3b` 等后缀 |
| ② 类型 | 是否可用于文本对话 | `llm / text / chat / language / nlp / multimodal / omni` = 可用；`image / vision / video / audio / embedding / rerank / realtime` = 护栏拒绝 |
| ③ 到期日 | 失效时刻 | `YYYY-MM-DD`（当天 23:59:59 失效）、`YYYY-MM-DD HH:MM`、`YYYY/MM/DD`；**留空**=按登记日 + 30 天推定；**写错按 fail-closed 拒绝** |
| ④ 开关 | 是否参与调用 | `on / 1 / true / yes` 开；`off / 0 / false / no / disabled` 关 |

> 同名重复时按「开启优先 / 先声明优先」去重（防止换批次时旧 `off` 条目把新 `on` 顶掉）。

### 3.2 `LLM_MODEL_CHAIN` 排序规则

- 逗号分隔的模型名列表；
- **按到期日升序**书写（先消耗快过期的）；
- 运行期会自动按到期时刻重排（稳定排序，同到期保持书写顺序），但配置写对便于核对；
- 链上模型若「未登记 / 已耗尽 / 已过期 / 类型不可用」，轮到时护栏自动跳过，不花钱。

### 3.3 `LLM_MODEL_REGISTRY_SNAPSHOT` 语义

- 格式 `YYYY-MM-DD`，含义是**这批模型的登记日**；
- 只影响「到期留空」的模型（从这天起算 30 天）；
- 换截图/换批次时更新为当天；不更新 → 旧批次的起算日被沿用。

---

## 4. 本批次模型清单与逐项检查

**时间检查**（基准日 `2026-12-17`，当前全部未到期）：

| # | 模型名（逐字） | 类型 | 到期日 | 相对 SNAPSHOT | 开关 | 检查结论 |
|---|----------------|------|--------|---------------|------|----------|
| 1 | `glm-5.4` | llm | 2027-03-05 | 登记日 + 78 天 | on | ✅ 名称/日期/类型正确，未到期 |
| 2 | `kimi-k3.1-pro` | llm | 2027-02-02 | 登记日 + 47 天 | on | ✅ 名称/日期/类型正确，未到期 |
| 3 | `deepseek-v4.1-flash-1214` | llm | 2027-03-16 | 登记日 + 89 天 | on | ✅ 注意后缀 `-1214` 不能漏 |
| 4 | `decision-model` | llm | 2027-02-24 | 登记日 + 69 天 | **off** | ⚠️ 2026-12-22 真实调用稳定 400 `url error`（dashscope 兼容网关不可路由）；按「400 参数错误不降级」纪律标 off 并移出链，待确认真实 API model id 再启用 |
| 5 | `qwen4-35b-a3b` | llm | 2027-03-05 | 登记日 + 78 天 | on | ✅ 注意后缀 `-a3b` 不能漏 |

**降级链检查**（2026-12-22 真实调用复核后，应为到期升序）：

| 顺序 | 模型 | 到期日 | 校验 |
|------|------|--------|------|
| 1 | kimi-k3.1-pro | 2027-02-02 | ✅ 最早到期，排第一；真实调用 200（网关不支持 `temperature`，调用层已按模型能力剔除） |
| 2 | glm-5.4 | 2027-03-05 | ✅ 与下一项同日，保持书写顺序；真实调用 200 |
| 3 | qwen4-35b-a3b | 2027-03-05 | ✅ 真实调用 200 |
| 4 | deepseek-v4.1-flash-1214 | 2027-03-16 | ✅ 最晚到期，排最后；真实调用 200 |

> 本批次 5 个登记项均为 `llm` 类型、均未到期；其中 4 个启用模型已通过 dashscope 兼容网关真实调用（200），**链路健康 = 全绿**。`decision-model` 因网关 400 不可路由标 off；若目标项目网关支持该模型，可改回 `on` 并加入链（到期升序第二位）。

---

## 5. 更换批次 SOP（六步）

```
① 登记模型      → 按截图把「名称|类型|到期|开关」写进 LLM_MODEL_REGISTRY
② 写降级链      → LLM_MODEL_CHAIN 按到期升序填模型名
③ 更新时间戳    → LLM_MODEL_REGISTRY_SNAPSHOT = 登记当天（YYYY-MM-DD）
④ 对齐白名单    → LLM_MODEL_ALLOWLIST 同步新模型名或留空（见 §2.3）
⑤ 清空历史      → 运行 --clear-quota，必要时归零用量账本
⑥ 校验验收      → 运行校验脚本，逐项对照 §8 验收清单
```

**步骤 ⑤「清空历史」具体操作：**

```bash
# 清全部额度耗尽标记（换批次推荐）
python scripts/llm_model_registry_check.py --clear-quota

# 或只清单个模型（平台补发额度时用）
python scripts/llm_model_registry_check.py --clear-quota kimi-k3.1-pro
```

- 标记文件默认 `services/testgen/data/llm_quota_state.json`（受 `LLM_QUOTA_STATE_PATH` 控制）；
- 若还要彻底归零用量统计，删/清空 `services/testgen/data/llm_usage.json` 中对应日期的 `by_model` 记录（**会重置日预算统计，谨慎**）；
- 账本文件被 `.gitignore` 排除，不入库。

---

## 6. 校验脚本

脚本：`scripts/llm_model_registry_check.py`（依赖 sidecar venv 的 `python-dotenv` 读 `.env`）。

```bash
# 常规校验：读取 services/testgen/.env，输出每个模型的判定表 + 实际降级链 + 链路健康
python scripts/llm_model_registry_check.py

# 临时只校验一组配置（不改文件）
LLM_MODEL_REGISTRY="a|llm|2027-01-01|on" python scripts/llm_model_registry_check.py

# 清空历史额度标记
python scripts/llm_model_registry_check.py --clear-quota
```

**输出里重点看三行：**

1. `文本可用：N 个` —— 本批次应为 **5**；
2. `实际生效的文本降级链` —— 应与 §4 顺序一致；
3. `✓ 链路健康` —— 应为绿色；若出现 `⚠ 链路告警`，说明有模型名未登记或不可用，回到 §4 核对。

---

## 7. 目标项目没有护栏代码怎么办

本指南假设目标项目已有配套的护栏模块。若目标项目缺这套代码，需要从本仓库移植（属于**功能代码**，不在本次「只改配置」范围，需另行评估）：

| 文件 | 作用 |
|------|------|
| `services/testgen/core/llm_budget.py` | 护栏核心：解析登记册、类型/到期/开关判定、额度标记、降级链排序 |
| `scripts/llm_model_registry_check.py` | 命令行校验 + `--clear-quota` |
| `services/testgen/core/enums.py` 中的 `QuotaState` | 额度状态枚举 |
| `services/testgen/core/errors.py` 中的 `LLMError` | 异常基类 |

> 移植时确保 LLM 调用统一走 `chat_with_fallback`（唯一出口），护栏才生效。

---

## 8. 验收清单

迁移完成后逐条打勾：

- [ ] 两个 `.env` 的 `LLM_MODEL_REGISTRY` 与 §2.1 **逐字一致**（含全部后缀）
- [ ] `LLM_MODEL_CHAIN` 顺序 = §4 降级链顺序
- [ ] `LLM_MODEL_REGISTRY_SNAPSHOT=2026-12-17`
- [ ] `LLM_MODEL_ALLOWLIST` 已同步新模型名或留空（§2.3）
- [ ] 已执行 `--clear-quota` 清空历史额度标记
- [ ] 校验脚本输出：`文本可用 5 个` + 链路顺序正确 + `✓ 链路健康`
- [ ] 每个模型到期日与 §4 表格核对无误（**时间检查**）
- [ ] 每个模型名逐字核对，无漏后缀/无错字（**名称检查**）
- [ ] 配置含敏感信息（API Key）时用占位符，不写入文档/不入库

---

## 9. 常见坑

| 坑 | 后果 | 规避 |
|----|------|------|
| 日期写错（如 `2026-13-45`） | fail-closed，模型被拒 | 严格 `YYYY-MM-DD`，校验脚本复查 |
| 模型名漏后缀 | 模型不在登记册 → 门禁按 allowlist/关键字判定，可能被付费关键字误杀 | 逐字复制，对照 §4 |
| SNAPSHOT 没更新 | 「长期」模型沿用旧起算日 | 换批次必改 |
| 忘记清额度标记 | 新模型被旧「已耗尽」标记跳过 | 步骤 ⑤ |
| allowlist 未同步 | 链上模型被白名单拦掉（本仓库 sidecar 现存此问题） | §2.3 |
| 只改了一处 `.env` | Django 侧与 sidecar 侧配置不一致 | 两处都改 |
| 把真实 API Key 写进文档 | 凭据泄露 | 用 `<你的 API_KEY>` 占位，配置文件 keep in `.gitignore` |

---

## 附录 A · 本批次一句话配置

```
登记日 2026-12-17；5 个 llm 全开全未到期；降级链 kimi(02-02) → decision(02-24) → glm(03-05) → qwen4-a3b(03-05) → deepseek-flash-1214(03-16)；换批次记得 --clear-quota 并把 allowlist 同步。
```
