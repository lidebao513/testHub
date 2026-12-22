# 大模型调用 + 过期/额度降级 · 实现规格

> **用途**：供另一个项目**照此文档自动生成代码**。文档自包含——包含当前真实在用的模型、key、网关、降级链，以及完整行为规格和一份可直接复制的参考实现。
> **来源**：从 `testhub_platform/services/testgen` 的 `engine/llm_fallback.py`、`core/llm_budget.py`、`core/config.py` 逐行核对提炼（2026-12-18）。
> **一句话**：用一个 OpenAI 兼容 SDK，按「降级链顺序」逐个试模型；遇到**到期 / 免费额度耗尽 / 限流 / 网络错误**自动切下一个；401 和参数错误不降级；全程成本护栏 fail-closed。

---

## 0. 怎么用这份文档

1. 把 [§1](#1-当前生产配置照抄) 的 `.env` 写进目标项目（**key 属敏感信息，见 [§7](#7-安全须知)**）。
2. 让 AI 按 [§2](#2-行为规格语言无关) 的规则 + [§3](#3-参考实现单文件可直接落地) 的参考代码，生成目标项目语言版本。
3. 用 [§6](#6-验收清单) 逐条验收。

---

## 1. 当前生产配置（照抄）

来自 `services/testgen/.env`（这是**当前真实在用**的值）：

```dotenv
# ---- 网关与主模型 ----
LLM_ENHANCE=on
LLM_PROVIDER=qwen
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_MODEL=kimi-k3.1-pro
LLM_API_KEY=<从本仓 services/testgen/.env 的 LLM_API_KEY 复制，勿入库>
LLM_TIMEOUT=60

# ---- 文本降级链（按到期升序：用完即停，先消耗快过期的）----
LLM_MODEL_CHAIN=kimi-k3.1-pro,glm-5.4,qwen4-35b-a3b,deepseek-v4.1-flash-1214
EXPERT_MODEL_CHAIN=kimi-k3.1-pro,glm-5.4,qwen4-35b-a3b,deepseek-v4.1-flash-1214

# ---- 模型登记册：模型名|类型|到期日|开关 ----
LLM_MODEL_REGISTRY=glm-5.4|llm|2027-03-05|on,kimi-k3.1-pro|llm|2027-02-02|on,deepseek-v4.1-flash-1214|llm|2027-03-16|on,decision-model|llm|2027-02-24|off,qwen4-35b-a3b|llm|2027-03-05|on
LLM_MODEL_REGISTRY_SNAPSHOT=2026-12-17
LLM_MODEL_DEFAULT_EXPIRY_DAYS=30

# ---- 到期闸与成本护栏 ----
LLM_EXPIRY_GUARD_MINUTES=60
LLM_MODEL_ALLOWLIST=
LLM_ALLOW_PAID_MODEL=off
LLM_BUDGET_ENFORCE=on
LLM_DAILY_TOKEN_BUDGET=300000
LLM_CALL_MAX_INPUT_TOKENS=24000
LLM_CALL_MAX_OUTPUT_TOKENS=4096
LLM_QUOTA_STATE_PATH=
```

**当前链路一览**（2026-12-22 真实调用复核：链上 4 个模型全部 200，链路全绿）：

| 顺序 | 模型名 | 到期日 | 说明 |
|------|--------|--------|------|
| 1 | `kimi-k3.1-pro` | 2027-02-02 | 最早到期，优先消耗（注意是 **k3.1** 不是 k1.1）；网关不支持 `temperature`，参考实现须按模型能力剔除该参数 |
| 2 | `glm-5.4` | 2027-03-05 | 与下一项同日，保持书写顺序 |
| 3 | `qwen4-35b-a3b` | 2027-03-05 | 注意后缀 `-a3b` |
| 4 | `deepseek-v4.1-flash-1214` | 2027-03-16 | 注意后缀 `-1214` |

> `decision-model` 仍留在登记册但标 `off`：dashscope 兼容网关稳定返回 400 `url error`（不可路由），而 400 按规则不降级，故移出链；若目标项目网关支持该模型，可置 `on` 并按到期日（2027-02-24）插入第 2 位。
> `LLM_MODEL=kimi-k3.1-pro` 是没配链时的兜底单模型（也是专家模型缺省值），**实际调用走 `LLM_MODEL_CHAIN` / `EXPERT_MODEL_CHAIN`**，链头为 kimi-k3.1-pro。

---

## 2. 行为规格（语言无关）

### 2.1 调用入口
- 所有 LLM 调用**统一走一个函数**（参考实现里的 `chat_with_fallback`），禁止各调用点自己写降级。
- 用 OpenAI 兼容协议：`POST {base_url}/chat/completions`，即 SDK 的 `client.chat.completions.create(model, messages, temperature)`；对 `kimi-k3` 系列须**剔除 `temperature`**（400 参数错误不降级，见 §3 参考实现）。
- 参数：`channel`（通道标识，用于缓存隔离）、`api_key`、`base_url`、`timeout`、`model`、`model_chain`、`messages`、`temperature`。

### 2.2 调用前护栏（`check_call`，fail-closed）
按顺序检查，任一拒绝即跳过该模型或整链：
1. **allowlist**：配了 `LLM_MODEL_ALLOWLIST` 就只放行清单内模型；留空则按付费关键字（max/plus/pro/2.4t）拦，已登记模型豁免关键字误判。
2. **登记册**：模型在 `LLM_MODEL_REGISTRY` 中时校验三项——类型是否文本可用、开关是否 on、是否到期/临近到期。不在册的模型不强制拦（避免误伤其它 provider）。
3. **额度耗尽标记**：本地已标记"免费额度耗尽"的模型直接跳过。
4. **输入预算**：估算输入 token 超 `LLM_CALL_MAX_INPUT_TOKENS` 拒绝（scope=global，整链停）。
5. **日预算**：当日累计 + 本次估算超 `LLM_DAILY_TOKEN_BUDGET` 拒绝（scope=global，整链停）。

> `scope=model` 只跳过当前模型（继续试链上下一个）；`scope=global` 整链停止（换模型也一样超，继续试就是花钱买失败）。

### 2.3 降级触发规则（调用中）

| 错误类型 | 判定 | 动作 |
|----------|------|------|
| 免费额度耗尽 | HTTP 403/404/429 或文本含 `AllocationQuota.FreeTierOnly` / `quota` / `rate_limit` | **落盘标记**该模型耗尽，切下一个模型（不重试） |
| 瞬时网络错误 | 异常类名含 `APITimeoutError`/`APIConnectionError`/`Timeout`/`ConnectionError`，或文本含 timeout/connection | 同一模型**指数退避重试**（最多 2 次，`min(2^n,8)` 秒），耗尽后切下一个模型 |
| 鉴权失败 | HTTP 401 或文本含 invalid api key / authentication | 同一 key 对所有模型都无效→跳到下一个 **provider**（多账号时）；单 provider 直接判死 |
| 真实错误 | 参数错误等其它 | **不降级**，直接失败 |
| 全部失败 | 链上模型都不可用 | 抛 `all models in chain failed` |

**关键红线**：401 和参数错误**绝不降级**——同一 key 对所有模型都失败，切换无意义。

### 2.4 过期判定

- 到期日 `YYYY-MM-DD` → 当日 23:59:59 失效（当天整天可用，与"剩余 N 天"口径一致）。
- 也支持 `YYYY-MM-DD HH:MM`、`YYYY/MM/DD`、ISO 格式；解析不出 → **fail-closed 拒绝**（钱相关不能拿不准就放行）。
- 到期留空 → 按 `登记日(SNAPSHOT) + 30 天` 推定；`SNAPSHOT` 必须是登记当天固定值，不能每天滚动（否则永不过期）。
- **临近到期闸**：剩余时长 < `LLM_EXPIRY_GUARD_MINUTES`（默认 60 分钟）即提前禁用，避免一次调用跨过到期时刻——跨期部分按量计费不报错只进账单。
- 降级链**按到期时刻升序**排列：先消耗快过期的（用完即停）。运行期即使配置写乱也会重排。

### 2.5 额度耗尽标记（一等信号）
- 百炼 API **不返回**"本次是否免费"，唯一权威信号是额度耗尽 + 用完即停时返回的 403 + `AllocationQuota.FreeTierOnly`。
- 命中一次即落盘标记（默认 `data/llm_quota_state.json` 的 `models` 字段），之后调用前本地直接跳过，不必每次撞墙。
- 换新批次/补发额度后跑 `--clear-quota` 清除标记。
- **不把 429/普通 quota 误判为永久耗尽**（那是可恢复限流）。

### 2.6 最优模型缓存
- 进程内缓存"已验证可用的最优 (provider, model) 下标"，按 `channel` 隔离。
- 但护栏开启时**始终从链头开始**（链已按到期升序，链头最该优先消耗；不可用模型已被护栏本地零成本拦下，不靠缓存规避）。

### 2.7 用量记账
- 每次成功调用把 `usage.prompt_tokens / completion_tokens` 记入 `data/llm_usage.json`（按日累计，用于日预算熔断）。
- 端点不返回 usage 时本地估算（宁可高估不漏记）；记账失败只告警，不阻塞调用返回。

---

## 3. 参考实现（单文件，可直接落地）

> Python 版，仅依赖 `openai>=1.99,<2` + 标准库。**自包含**，不依赖原项目的 `core` 模块，可直接复制或让 AI 照此翻译成其它语言。

```python
# llm_client.py  —— 大模型调用 + 过期/额度降级（自包含参考实现）
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from openai import OpenAI
import httpx


# ---------------- 配置 ----------------
@dataclass
class Settings:
    api_key: str = ""
    base_url: str = ""
    timeout: float = 60
    model: str = ""
    model_chain: list[str] = field(default_factory=list)
    registry: dict[str, dict] = field(default_factory=dict)  # name_lower -> {type, expiry, enabled}
    snapshot: str = ""
    default_expiry_days: int = 30
    guard_minutes: int = 60
    allowlist: list[str] = field(default_factory=list)
    allow_paid: bool = False
    enforce: bool = True
    daily_budget: int = 300000
    max_input_tokens: int = 24000
    max_output_tokens: int = 4096
    quota_path: str = "data/llm_quota_state.json"
    usage_path: str = "data/llm_usage.json"

    @classmethod
    def from_env(cls) -> "Settings":
        split = lambda s: [x.strip() for x in (s or "").split(",") if x.strip()]
        reg: dict[str, dict] = {}
        for part in split(os.getenv("LLM_MODEL_REGISTRY")):
            f = [x.strip() for x in part.split("|")]
            if not f or not f[0]:
                continue
            reg[f[0].lower()] = {
                "type": (f[1] if len(f) > 1 else "") or "llm",
                "expiry": f[2].strip() if len(f) > 2 else "",
                "enabled": (f[3].lower() if len(f) > 3 else "on") not in ("off", "0", "false", "no", "disabled"),
            }
        return cls(
            api_key=os.getenv("LLM_API_KEY", ""),
            base_url=os.getenv("LLM_BASE_URL", ""),
            timeout=float(os.getenv("LLM_TIMEOUT", "60")),
            model=os.getenv("LLM_MODEL", ""),
            model_chain=split(os.getenv("LLM_MODEL_CHAIN")),
            registry=reg,
            snapshot=os.getenv("LLM_MODEL_REGISTRY_SNAPSHOT", ""),
            default_expiry_days=int(os.getenv("LLM_MODEL_DEFAULT_EXPIRY_DAYS", "30")),
            guard_minutes=int(os.getenv("LLM_EXPIRY_GUARD_MINUTES", "60")),
            allowlist=[m.lower() for m in split(os.getenv("LLM_MODEL_ALLOWLIST"))],
            allow_paid=os.getenv("LLM_ALLOW_PAID_MODEL", "off").lower() in ("on", "1", "true", "yes"),
            enforce=os.getenv("LLM_BUDGET_ENFORCE", "on").lower() in ("on", "1", "true", "yes"),
            daily_budget=int(os.getenv("LLM_DAILY_TOKEN_BUDGET", "300000")),
            max_input_tokens=int(os.getenv("LLM_CALL_MAX_INPUT_TOKENS", "24000")),
            max_output_tokens=int(os.getenv("LLM_CALL_MAX_OUTPUT_TOKENS", "4096")),
            quota_path=os.getenv("LLM_QUOTA_STATE_PATH") or "data/llm_quota_state.json",
        )


# ---------------- 到期解析 ----------------
_DT_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M")
_TZ_SUFFIX = re.compile(r"[+-]\d{2}:?\d{2}$")

def parse_expire_at(raw: str) -> datetime | None:
    """到期文本 -> datetime。只写日期按当日 23:59:59；解析不出返回 None（fail-closed）。"""
    s = (raw or "").strip().replace("/", "-")
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1]
    s = _TZ_SUFFIX.sub("", s).strip()
    for fmt in _DT_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return datetime.strptime(s, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
    except ValueError:
        return None

def resolve_expire_at(name: str, raw: str, cfg: Settings) -> tuple[datetime | None, bool]:
    """返回 (到期时刻, 是否应禁用)。留空按 SNAPSHOT + N 天；剩余 < guard 分钟提前禁用。"""
    raw = (raw or "").strip()
    if not raw:
        base = datetime.strptime(cfg.snapshot, "%Y-%m-%d") if cfg.snapshot else datetime.now()
        expire = base + timedelta(days=cfg.default_expiry_days)
        expire = expire.replace(hour=23, minute=59, second=59)
    else:
        expire = parse_expire_at(raw)
        if expire is None:
            return None, True  # 非法日期 -> 拒绝
    remain = (expire - datetime.now()).total_seconds()
    return expire, remain <= 0 or remain < cfg.guard_minutes * 60

def sort_chain_by_expiry(chain: list[str], cfg: Settings) -> list[str]:
    """按到期时刻升序重排（先消耗快过期的）；未登记/无法解析的排最后且保持稳定。"""
    keyed: list[tuple[bool, datetime, int, str]] = []
    for idx, name in enumerate(chain):
        e = cfg.registry.get(name.lower())
        exp = resolve_expire_at(name, e["expiry"], cfg)[0] if e else None
        keyed.append((exp is None, exp or datetime.max, idx, name))
    keyed.sort(key=lambda x: (x[0], x[1], x[2]))
    return [x[3] for x in keyed]


# ---------------- 额度标记 / 用量 ----------------
def _read_json(path: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

def _write_json(path: str, data: dict) -> None:
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass  # 记账失败不阻塞调用

def is_free_tier_exhausted(exc: Exception) -> bool:
    """唯一权威额度耗尽信号：403 + AllocationQuota.FreeTierOnly（不把 429 误判为永久耗尽）。"""
    resp = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(resp, "status_code", None)
    text = " ".join(str(x or "") for x in (
        getattr(exc, "message", ""), getattr(exc, "body", ""),
        getattr(resp, "text", "") if resp is not None else "", exc,
    ))
    if "AllocationQuota.FreeTierOnly" in text:
        return True
    return status == 403 and ("free quota" in text.lower() or "free tier only" in text.lower())

def mark_exhausted(model: str, cfg: Settings) -> None:
    data = _read_json(cfg.quota_path)
    marks = data.get("models") if isinstance(data.get("models"), dict) else {}
    marks[model.lower()] = {"state": "exhausted", "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    data["models"] = marks
    _write_json(cfg.quota_path, data)

def clear_exhausted(cfg: Settings, model: str | None = None) -> None:
    data = _read_json(cfg.quota_path)
    marks = data.get("models") if isinstance(data.get("models"), dict) else {}
    if model is None:
        data["models"] = {}
    else:
        marks.pop(model.lower(), None)
        data["models"] = marks
    _write_json(cfg.quota_path, data)

def quota_exhausted(model: str, cfg: Settings) -> bool:
    marks = _read_json(cfg.quota_path).get("models") or {}
    return (marks.get(model.lower()) or {}).get("state") == "exhausted"

def record_usage(model: str, prompt: int, completion: int, cfg: Settings) -> None:
    data = _read_json(cfg.usage_path)
    day = date.today().isoformat()
    entry = data.get(day) if isinstance(data.get(day), dict) else {"total": 0, "calls": 0}
    entry["total"] = int(entry.get("total", 0)) + prompt + completion
    entry["calls"] = int(entry.get("calls", 0)) + 1
    data[day] = entry
    _write_json(cfg.usage_path, data)


# ---------------- 调用前护栏 ----------------
def check_call(model: str, messages: list[dict], cfg: Settings) -> tuple[bool, str, str]:
    """返回 (allowed, reason, scope)。scope: model=跳过该模型 / global=整链停。"""
    name = model.strip().lower()
    if cfg.allowlist:
        if name not in cfg.allowlist:
            return False, f"{model} 不在 allowlist", "model"
    else:
        paid_hints = ("max", "plus", "pro", "2.4t")
        if not cfg.allow_paid and name not in cfg.registry and any(h in name for h in paid_hints):
            return False, f"{model} 命中付费关键字", "model"

    e = cfg.registry.get(name)
    if e:
        if not e["enabled"]:
            return False, f"{model} 开关=off", "model"
        if e["type"] not in ("llm", "text", "chat", "language", "nlp", "multimodal", "omni"):
            return False, f"{model} 类型={e['type']} 非文本", "model"
        _, blocked = resolve_expire_at(model, e["expiry"], cfg)
        if blocked:
            return False, f"{model} 已到期或临近到期", "model"

    if quota_exhausted(model, cfg):
        return False, f"{model} 免费额度已耗尽", "model"

    est = sum(len(str(m.get("content", ""))) // 2 + 4 for m in messages)
    if est > cfg.max_input_tokens:
        return False, f"输入 {est} token 超上限", "global"
    used = int((_read_json(cfg.usage_path).get(date.today().isoformat()) or {}).get("total", 0))
    if used + est > cfg.daily_budget:
        return False, f"日预算 {used}+{est} 超限", "global"
    return True, "", ""


# ---------------- 错误分类 ----------------
def is_quota_unavailable(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    msg = (str(getattr(exc, "message", "")) + " " + str(exc)).lower()
    return status in (403, 404, 429) or any(h in msg for h in ("freetieronly", "quota", "rate_limit"))

def is_transient(exc: Exception) -> bool:
    name = type(exc).__name__
    msg = (str(getattr(exc, "message", "")) + " " + str(exc)).lower()
    return name in ("APITimeoutError", "APIConnectionError", "Timeout", "ConnectionError", "RemoteProtocolError") \
        or any(h in msg for h in ("timeout", "timed out", "connection", "reset by peer", "broken pipe"))

def is_auth_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    msg = (str(getattr(exc, "message", "")) + " " + str(exc)).lower()
    return status == 401 or "invalid api key" in msg or "authentication" in msg


# ---------------- 统一调用入口 ----------------
class LLMError(Exception):
    pass

_best_index: dict[str, int] = {}  # channel -> 已验证可用的模型下标

def chat_with_fallback(*, channel: str, messages: list[dict], cfg: Settings,
                       temperature: float = 0.2, model_chain: list[str] | None = None) -> Any:
    """按降级链顺序试模型，返回首个成功响应；到期/额度/限流/网络错误自动降级。"""
    chain = list(model_chain or cfg.model_chain or ([cfg.model] if cfg.model else []))
    if cfg.enforce and chain:
        chain = sort_chain_by_expiry(chain, cfg)
    if not chain:
        raise LLMError("未提供可用模型")

    def is_local(url: str) -> bool:
        from urllib.parse import urlparse
        return (urlparse(url).hostname or "").lower() in ("localhost", "127.0.0.1", "::1", "0.0.0.0")

    client = OpenAI(api_key=cfg.api_key, base_url=cfg.base_url,
                    timeout=cfg.timeout, max_retries=0,
                    http_client=httpx.Client(trust_env=not is_local(cfg.base_url)))

    start = _best_index.get(channel, 0) if not cfg.enforce else 0
    order = list(range(start, len(chain))) + list(range(0, start))
    last_err: Exception | None = None

    for idx in order:
        m = chain[idx]
        if cfg.enforce:
            ok, reason, scope = check_call(m, messages, cfg)
            if not ok:
                if scope == "global":
                    raise LLMError(f"护栏拦截整链：{reason}")
                continue  # 跳过该模型
        for attempt in range(3):  # 1 次正常 + 最多 2 次瞬时重试
            try:
                kwargs: dict = {"model": m, "messages": messages}
                if "kimi-k3" not in m.lower():  # dashscope kimi-k3 不支持 temperature
                    kwargs["temperature"] = temperature
                if cfg.enforce:
                    kwargs["max_tokens"] = cfg.max_output_tokens
                resp = client.chat.completions.create(**kwargs)
                _best_index[channel] = idx
                try:
                    u = resp.usage
                    record_usage(m, int(u.prompt_tokens or 0), int(u.completion_tokens or 0), cfg)
                except Exception:
                    pass
                return resp
            except Exception as exc:
                if is_auth_error(exc):
                    raise LLMError(f"鉴权失败（key 无效，不降级）：{type(exc).__name__}") from exc
                if is_quota_unavailable(exc):
                    if is_free_tier_exhausted(exc):
                        mark_exhausted(m, cfg)  # 落盘，后续调用直接跳过
                    last_err = exc
                    break  # 切下一个模型，不重试
                if is_transient(exc):
                    last_err = exc
                    if attempt < 2:
                        time.sleep(min(2 ** attempt, 8))
                        continue
                    break  # 重试耗尽，切下一个模型
                raise LLMError(f"模型 {m} 真实错误（不降级）：{type(exc).__name__}") from exc
    raise LLMError(f"all models in chain failed：{type(last_err).__name__ if last_err else 'unknown'}")
```

---

## 4. 调用示例

```python
from llm_client import Settings, chat_with_fallback

cfg = Settings.from_env()  # 从 .env / 环境变量读取
resp = chat_with_fallback(
    channel="my_channel",                     # 任意标识，用于最优模型缓存隔离
    messages=[{"role": "user", "content": "你好"}],
    cfg=cfg,
)
print(resp.choices[0].message.content)
```

**期望行为**：
1. 首次调用从链头 `kimi-k3.1-pro` 开始（已按到期升序）。
2. 若 kimi 返回 404/额度耗尽 → 本地标记 → 自动切 `glm-5.4`，依次类推。
3. 若某次超时 → 同一模型退避重试 2 次，仍失败才切下一个。
4. 若 key 无效（401）→ 直接报错，**不**遍历整链。
5. 成功后按真实用量记账，下次调用直接命中已验证模型。

---

## 5. 依赖与安装

```bash
pip install "openai>=1.99,<2" httpx python-dotenv
```

- 用 OpenAI 兼容协议，网关是阿里云百炼 `https://dashscope.aliyuncs.com/compatible-mode/v1`。
- 若目标项目在**有透明代理**的环境：本机端点（localhost/127.0.0.1）必须绕过代理（`trust_env=False`），远程端点走代理——参考实现已用 `is_local()` 处理。
- 状态文件 `data/llm_quota_state.json`（额度标记）和 `data/llm_usage.json`（用量账本）需可写，加入 `.gitignore` 不入库。

---

## 6. 验收清单

- [ ] 配置写入目标项目 `.env`，模型名逐字一致（`kimi-k3.1-pro` 是 **k3.1**；`-a3b`、`-1214` 后缀不能漏）
- [ ] 调用走统一入口，各业务点不再各自实现降级
- [ ] 链按到期升序排列（`sort_chain_by_expiry` 生效）
- [ ] 到期判定：`YYYY-MM-DD` 当日 23:59:59 失效；非法日期 fail-closed 拒绝
- [ ] 临近到期闸：剩余 < 60 分钟提前禁用
- [ ] 403/404/429 + 额度关键字 → 降级；`AllocationQuota.FreeTierOnly` → 落盘标记
- [ ] 瞬时网络错误 → 退避重试 2 次后降级
- [ ] 401 / 参数错误 → 不降级，直接报错
- [ ] 护栏：allowlist、登记册三查、额度标记、输入/日预算均生效（fail-closed）
- [ ] 成功调用按 usage 记账，记账失败不阻塞返回
- [ ] 换新批次可执行 `clear_exhausted(cfg)` 清除历史额度标记
- [ ] 端到端跑通：链头失败能自动切到下一个模型并返回结果

---

## 7. 安全须知

- **API key 属敏感凭据**：§1 的 `LLM_API_KEY` 已做占位脱敏，真实值保存在 gitignore 的 `services/testgen/.env`（以及根 `.env`）中，迁移时从环境变量注入。目标项目请**放进 `.env` / 密钥管理服务**，用 `Settings.from_env()` 读取，**绝不硬编码进源码、绝不入库、绝不写日志**。
- key 若曾被提交或外泄，先在百炼控制台轮换，再更新 `.env`。
- `LLM_MODEL_ALLOWLIST` 若配置，必须包含链上全部模型名或留空——否则链上模型会被白名单拦掉（本仓曾踩过这个坑）。
- 成本护栏默认开启（`LLM_BUDGET_ENFORCE=on`），排障时才临时关；关掉后付费模型可能静默产生账单。

---

## 附：与原项目的对应关系

| 文档章节 | 原项目文件 |
|----------|-----------|
| 统一调用 + 降级 | `services/testgen/engine/llm_fallback.py`（`chat_with_fallback`） |
| 护栏 + 到期 + 额度标记 | `services/testgen/core/llm_budget.py`（`check_call` / `resolve_expire_at` / `mark_quota_exhausted`） |
| 配置读取 + 链构建 | `services/testgen/core/config.py`（`load_settings`） |
| Provider 数据模型 | `services/testgen/core/llm_provider.py`（`LLMProvider`） |
| 配置值 | `services/testgen/.env` |
