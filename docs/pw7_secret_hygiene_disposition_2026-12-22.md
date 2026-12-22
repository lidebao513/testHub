# PW-7 密钥卫生扩展 · 正式关闭确认

> 结论：**Closed as Covered（已覆盖，不补代码）**，2026-12-22 经用户授权「按推荐处理」正式关闭。
> 对应任务：#584 P2 PW-7 剩余项盘点与收尾。
> 原始定义：`docs/pw_skill_series_plan_2026-11-26.md` 第 153–155 行；盘点证据：`.workbuddy/memory/2026-12-15.md`「584：PW-7 密钥卫生扩展盘点」。

## 1. 原始诉求与逐项核对

| PW-7 原始项 | 当前状态 | 证据 |
|---|---|---|
| ① secret 扫描覆盖 `storage_state` / `session-state` / Cookie 字段 | **已覆盖** | CI `secret-scan`（`.github/workflows/ci.yml:126-132`）已纳入 `storage_state*.json`、`session-state*.json`；假路径正向命中 3/3；PR #55 CI 5/5 全绿 |
| ② `.gitignore` 排除会话状态目录 | **已覆盖** | `.gitignore:137-142` 四种命名均 ignored |
| ③ 测试夹具使用假 Cookie | **已覆盖** | `test_session_registry.py` 使用 `FAKE_COOKIE_VALUE_NOT_REAL_123`，注释明确符合 PW-7 |
| ④ git 跟踪项零真实凭据 | **已核验** | `git ls-files` 跟踪项零命中真实凭据 |

## 2. 不扩展的边界与理由

- **截图二进制不做文本扫描**：截图属二进制，覆盖其内容需 OCR，超出 `check_secrets.py` 文本扫描职责，强加只会抬高误报率；凭据卫生由「不入库 + 假 Cookie 夹具 + runtime state 先 kill 后归档清理」共同保障（见 PR #53 `_evict` 顺序修复）。
- **JWT 规则 + KEY_ASSIGN 已覆盖 Cookie 中的凭据**：无需单独增加 Cookie 字段规则。
- 该结论与 2026-11-25 对 PW-7「secret 扫描覆盖 Cookie/截图」的判断一致。

## 3. 关闭结论与复开条件

**正式关闭，不新增代码、不改 CI 规则。**

仅当出现以下任一情况时复开：
1. CI `secret-scan` 不再覆盖 `storage_state*.json` / `session-state*.json`；
2. 出现真实会话状态文件被 `git add` 跟踪的安全事件；
3. 引入新的二进制凭据载体且需要入库扫描。

## 4. 自测/核验摘要

| 检查 | 结果 |
|---|---|
| CI secret-scan 假路径正向命中 | 3/3 PASS |
| `.gitignore` 四种会话状态命名 | 全部 ignored |
| 测试夹具假 Cookie | `FAKE_COOKIE_VALUE_NOT_REAL_123` |
| git 跟踪项真实凭据 | 0 命中 |
| PR #55 CI | 5/5 全绿 |

---

以上为正式关闭确认，无代码改动。
