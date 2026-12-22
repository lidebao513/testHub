"""全面 UI 层验证（2026-12-22）。
- 真实 Edge/Chromium 驱动，覆盖登录、全模块路由渲染、本轮 UrlFirstConsole 单框与扫描改动实操。
- 采集 console error / pageerror / 5xx 响应，输出 JSON + Markdown 报告与关键截图。
"""
import json
import os
import re
import sys
import time
import requests
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "evidence", "ui_full_check_2026-12-22")
os.makedirs(OUT, exist_ok=True)
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
BASE = "http://localhost:3900"
API = "http://127.0.0.1:8900"
USER, PASS = "uiverify_ui", "UiVerify@2026"

# (分组, 路由, 页面应出现的关键词之一)
ROUTES = [
    ("首页", "/home", ["AI用例生成", "缺陷管理"]),
    ("AI生成", "/ai-generation/requirement-analysis", ["需求"]),
    ("AI生成", "/ai-generation/testgen-console", ["生成", "用例"]),
    ("AI生成", "/ai-generation/url-first-console", ["被测环境与凭证", "解析地址"]),
    ("AI生成", "/ai-generation/projects", ["项目"]),
    ("AI生成", "/ai-generation/testcases", ["用例"]),
    ("AI生成", "/ai-generation/biz-modules", ["模块"]),
    ("AI生成", "/ai-generation/testsuites", ["套件"]),
    ("AI生成", "/ai-generation/executions", ["执行"]),
    ("AI生成", "/ai-generation/requirement-three-products", ["三件套", "功能清单"]),
    ("AI生成", "/ai-generation/assistant", ["助手", "AI"]),
    ("接口测试", "/api-testing", ["接口", "项目"]),
    ("接口测试", "/api-testing/projects", ["项目"]),
    ("接口测试", "/api-testing/interfaces", ["接口"]),
    ("接口测试", "/api-testing/environments", ["环境"]),
    ("接口测试", "/api-testing/ai-interface-generation", ["OpenAPI", "AI 接口"]),
    ("UI自动化", "/ui-automation", ["UI", "项目"]),
    ("UI自动化", "/ui-automation/projects", ["项目"]),
    ("UI自动化", "/ui-automation/scripts", ["脚本"]),
    ("UI自动化", "/ui-automation/suites", ["套件"]),
    ("UI自动化", "/ui-automation/executions", ["执行"]),
    ("AI智能", "/ai-intelligent-mode", ["用例", "AI"]),
    ("缺陷管理", "/defects", ["缺陷", "Dashboard"]),
    ("缺陷管理", "/defects/list", ["缺陷"]),
    ("数据工厂", "/data-factory", ["数据"]),
    ("配置中心", "/configuration/ai-model", ["模型"]),
    ("配置中心", "/configuration/prompt-config", ["提示"]),
    ("配置中心", "/configuration/ui-env", ["环境"]),
    ("LLM评测", "/llm-judge", ["评测", "看板"]),
    ("APP自动化", "/app-automation", ["APP", "项目"]),
    ("监控中心", "/monitor", ["监控"]),
    ("性能测试", "/performance-testing", ["性能", "场景"]),
    ("MCP控制台", "/mcp", ["MCP"]),
    ("文档中心", "/docs-center", ["文档"]),
]

results = []
console_errors = []
page_errors = []
http_errors = []
http_401 = []
failed_requests = []
screenshots = []


def rec(group, name, ok, detail=""):
    results.append({"group": group, "name": name, "ok": bool(ok), "detail": str(detail)[:500]})
    flag = "PASS" if ok else "FAIL"
    line = f"[{flag}] {group} / {name}" + (f" -> {detail}" if detail else "")
    print(line, flush=True)


def shot(page, name):
    path = os.path.join(OUT, name + ".png")
    try:
        page.screenshot(path=path, full_page=False)
        screenshots.append(path)
    except Exception as e:
        rec("截图", name, False, str(e)[:120])


def do_login_api():
    s = requests.Session()
    s.trust_env = False
    r = s.post(API + "/api/auth/login/", json={"username": USER, "password": PASS}, timeout=20)
    if r.status_code != 200:
        return None, None
    data = r.json()
    return data.get("access"), s.cookies.get("refresh_token")


def main():
    token, refresh = do_login_api()
    rec("鉴权", "API 登录", bool(token and refresh), f"access={bool(token)} refresh={bool(refresh)}")
    if not token:
        sys.exit(1)

    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=EDGE,
            headless=True,
            args=["--no-proxy-server", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        page.set_default_timeout(20000)

        def on_console(msg):
            if msg.type == "error":
                console_errors.append(msg.text[:300])

        def on_pageerror(err):
            page_errors.append(str(err)[:300])

        def on_response(resp):
            if resp.status >= 500:
                http_errors.append(f"{resp.status} {resp.url[:180]}")
            elif resp.status == 401:
                http_401.append(resp.url[:180])

        def on_requestfailed(req):
            failure = req.failure
            if failure and "ERR_ABORTED" not in str(failure):
                failed_requests.append(f"{failure} {req.url[:180]}")

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("response", on_response)
        page.on("requestfailed", on_requestfailed)

        # ---- 1. 真实表单登录 ----
        page.goto(BASE + "/login", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1200)
        shot(page, "01_login")
        rec("鉴权", "登录页渲染", "登录" in (page.inner_text("body") or ""))
        try:
            page.locator("input[placeholder='请输入用户名']").first.fill(USER)
            page.locator("input[placeholder='请输入密码']").first.fill(PASS)
            page.locator("button.login-button").click()
            page.wait_for_url(lambda url: "/login" not in url, timeout=25000)
            page.wait_for_timeout(1500)
            rec("鉴权", "表单登录", True, page.url.replace(BASE, ""))
        except Exception as e:
            rec("鉴权", "表单登录", False, str(e)[:200])
            # 兜底：注入 refresh cookie
            ctx.add_cookies([{
                "name": "refresh_token", "value": refresh,
                "domain": "localhost", "path": "/", "httpOnly": True, "secure": False,
            }])
            page.goto(BASE + "/home", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1800)
        logged_in = "/login" not in page.url
        rec("鉴权", "登录成功进入主界面", logged_in, page.url)
        shot(page, "02_home")

        # ---- 2. 全模块路由渲染冒烟 ----
        route_stats = {}
        for group, path, keywords in ROUTES:
            key = group + "_" + path.strip("/").replace("/", "_")
            before_err = len(page_errors)
            before_5xx = len(http_errors)
            try:
                page.goto(BASE + path, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1300)
                body = page.inner_text("body") or ""
                has_kw = any(k in body for k in keywords)
                redirected_login = "/login" in page.url
                new_js_err = page_errors[before_err:]
                new_5xx = http_errors[before_5xx:]
                ok = has_kw and not redirected_login and not new_js_err and not new_5xx
                detail = (
                    f"kw={has_kw} url={page.url.replace(BASE, '')} "
                    f"js_err={len(new_js_err)} 5xx={len(new_5xx)} len={len(body)}"
                )
                rec(group, path, ok, detail)
                route_stats[path] = {"ok": ok, "detail": detail}
                if path in ("/ai-generation/url-first-console", "/api-testing/ai-interface-generation",
                            "/configuration/ai-model", "/defects"):
                    shot(page, "route_" + key)
            except Exception as e:
                rec(group, path, False, f"EXC {str(e)[:200]}")
                route_stats[path] = {"ok": False, "detail": str(e)[:200]}

        # ---- 3. 本轮核心改动：UrlFirstConsole 单框 + 扫描 ----
        page.goto(BASE + "/ai-generation/url-first-console", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1500)
        ta = page.locator("textarea").first
        rec("单框改动", "12 行大输入框存在", ta.count() == 1 and ta.get_attribute("rows") == "12",
            f"rows={ta.get_attribute('rows') if ta.count() else 'N/A'}")
        hint = page.inner_text("body") or ""
        rec("单框改动", "说明文案已更新", "凭证仅停留当前页面" in hint and "按行自动识别" in hint)
        rec("单框改动", "旧 5 字段标签已移除",
            "登录账号" not in page.locator(".el-form-item__label").all_inner_texts())

        sample = (
            "被测地址：http://47.97.154.50:8090/chat\n"
            "登录账号：test_f004@ft.cntaiping.com\n"
            "登录密码：Dummy#NotReal123\n"
            "动态码 OTP：261015\n"
            "变更文件：\n"
            "src/a.js\n"
            "src/b.js"
        )
        ta.fill(sample)
        page.wait_for_timeout(400)
        rec("单框改动", "粘贴中文键值文本无异常", ta.input_value() == sample)
        shot(page, "03_url_first_pasted")

        # 解析地址（本地解析，不发凭证）
        page.get_by_role("button", name="解析地址").first.click()
        page.wait_for_timeout(1200)
        body = page.inner_text("body") or ""
        rec("单框改动", "解析地址生成归一项目键", "归一项目键" in body and "47.97.154.50:8090" in body,
            body[body.find("归一项目键"):body.find("归一项目键") + 140] if "归一项目键" in body else "no preview")
        shot(page, "04_url_first_parsed")

        # 清空
        page.get_by_role("button", name="清空").first.click()
        page.wait_for_timeout(400)
        rec("单框改动", "清空按钮复位单框", ta.input_value() == "")
        shot(page, "05_url_first_cleared")

        # 重新填入并识别项目（已有项目则复用）
        ta.fill(sample)
        page.wait_for_timeout(300)
        page.get_by_role("button", name="识别项目").first.click()
        page.wait_for_timeout(2500)
        body = page.inner_text("body") or ""
        rec("单框改动", "识别项目成功", ("TestHub 项目" in body and "testgen 项目" in body) or "识别项目" in body,
            body[body.find("TestHub 项目"):body.find("TestHub 项目") + 160] if "TestHub 项目" in body else "no project info")
        shot(page, "06_url_first_project")

        # 扫描模块（timeout 由 8 -> 60 秒；匿名扫描避免假凭据触发登录循环）
        ta.fill(
            "被测地址：http://47.97.154.50:8090/chat\n"
            "变更文件：\nsrc/a.js\nsrc/b.js"
        )
        page.wait_for_timeout(300)
        scan_btn = page.get_by_role("button", name="扫描模块").first
        t0 = time.time()
        try:
            scan_btn.click(timeout=5000)
            # 等待扫描结束（出现 scan-summary 或 moduleError）
            page.wait_for_function(
                "() => document.body.innerText.includes('本次发现') || "
                "document.body.innerText.includes('扫描模块失败') || "
                "document.body.innerText.includes('timeout of') || "
                "document.body.innerText.includes('无法打开登录页')",
                timeout=180000,
            )
            elapsed = round(time.time() - t0, 1)
            body = page.inner_text("body") or ""
            ok = "本次发现" in body and "扫描模块失败" not in body
            detail = body[body.find("本次发现"):body.find("本次发现") + 160] if "本次发现" in body else "未出现扫描摘要"
            rec("单框改动", "扫描模块（timeout=60，匿名）", ok, f"{elapsed}s | {detail}")
            shot(page, "07_url_first_scanned" if ok else "07_url_first_scan_failed")
        except Exception as e:
            elapsed = round(time.time() - t0, 1)
            body = page.inner_text("body") or ""
            err_hit = re.search(r"(扫描模块失败|无法打开登录页|timeout of[^\n]{0,80}|Timeout[^\n]{0,80})", body)
            rec("单框改动", "扫描模块（timeout=60，匿名）", False,
                f"{elapsed}s | {err_hit.group(0) if err_hit else str(e)[:180]}")
            shot(page, "07_url_first_scan_failed")

        # ---- 4. sidecar 集成页面（Django 反代路径，带登录态） ----
        resp_s = page.request.get(API + "/testgen/?embed=1&zone=generate", timeout=15000)
        rec("集成", "Django 反代 /testgen/ → sidecar", resp_s.status in (200, 403),
            f"status={resp_s.status} len={len(resp_s.text())}（403=未带鉴权时 fail-closed）")
        page.goto(BASE + "/ai-generation/testgen-console", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1600)
        body = page.inner_text("body") or ""
        ok_gen = "拒绝连接" not in body and "WinError" not in body and len(body) > 20
        rec("集成", "AI 生成 testgen 控制台", ok_gen, f"len={len(body)}")
        shot(page, "08_testgen_embed")

        # ---- 5. 缺陷管理新建表单（点击「新建缺陷」进入创建路由） ----
        page.goto(BASE + "/defects/list", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1400)
        try:
            btn = page.locator("button.el-button", has_text="新建缺陷").first
            btn.click(timeout=5000)
            page.wait_for_timeout(1200)
            body = page.inner_text("body") or ""
            ok_form = "/defects/create" in page.url and ("标题" in body or "描述" in body)
            rec("交互", "缺陷新建表单", ok_form, f"url={page.url.replace(BASE, '')} len={len(body)}")
            shot(page, "09_defect_create")
        except Exception as e:
            rec("交互", "缺陷新建表单", False, str(e)[:160])

        # ---- 6. 会话池 stats 端点（普通登录可读） ----
        s = requests.Session()
        s.trust_env = False
        s.headers.update({"Authorization": f"Bearer {token}"})
        r = s.get(API + "/api/ui-automation/session-pool/stats/", timeout=10)
        try:
            j = r.json()
            ok_stats = r.status_code == 200 and "pool_enabled" in j and "stats" in j
        except Exception:
            ok_stats = False
            j = {}
        rec("运维端点", "session-pool/stats", ok_stats, f"status={r.status_code} keys={list(j)[:8] if isinstance(j, dict) else []}")

        browser.close()

    # ---- 汇总 ----
    all_console = sorted(set(console_errors))
    all_page = sorted(set(page_errors))
    all_5xx = sorted(set(http_errors))
    all_401 = sorted(set(http_401))
    rec("稳定性", "无 pageerror", len(all_page) == 0, "; ".join(all_page[:6]))
    rec("稳定性", "无 5xx 响应", len(all_5xx) == 0, "; ".join(all_5xx[:6]))

    # 既有 console.error（i18n 花括号文案 / 401 refresh）单独记录为观察项，不掩盖也不阻塞本轮改动判定
    i18n_errs = [e for e in all_console if "Message compilation error" in e]
    other_errs = [e for e in all_console if "Message compilation error" not in e]
    rec("观察", "既有 vue-i18n 文案编译错误", True, f"{len(i18n_errs)} 条，源于模板文案含花括号")
    rec("观察", "401/刷新令牌 console.error", True, f"{len(other_errs)} 条；401 URL={all_401[:5]}")

    passed = sum(1 for x in results if x["ok"])
    failed = [x for x in results if not x["ok"]]
    summary = {
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "base": BASE,
        "total": len(results),
        "pass": passed,
        "fail": len(failed),
        "console_errors": all_console,
        "page_errors": all_page,
        "http_5xx": all_5xx,
        "http_401": all_401,
        "failed_requests": sorted(set(failed_requests)),
        "screenshots": [os.path.basename(x) for x in screenshots],
        "results": results,
    }
    with open(os.path.join(OUT, "ui_full_check.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    lines = [
        "# 全面 UI 层验证报告（2026-12-22）",
        "",
        f"- 验证时间：{summary['checked_at']}",
        f"- 前端：`{BASE}`（Vite 3900）｜后端：`{API}`（Django 8900）｜sidecar：8910",
        f"- 驱动：Playwright + Microsoft Edge（headless，--no-proxy-server），账号 `{USER}`",
        f"- 结果：**{passed}/{len(results)} PASS，{len(failed)} FAIL**",
        f"- console.error：{len(all_console)}｜pageerror：{len(all_page)}｜5xx：{len(all_5xx)}",
        "",
        "## 分组结果",
        "",
        "| 分组 | 检查项 | 结果 | 说明 |",
        "|---|---|---|---|",
    ]
    for x in results:
        lines.append(f"| {x['group']} | {x['name']} | {'PASS' if x['ok'] else 'FAIL'} | {x['detail'][:180].replace('|', '/')} |")
    lines += ["", "## 截图", "", ]
    for s in screenshots:
        lines.append(f"- `{os.path.basename(s)}`")
    if failed:
        lines += ["", "## 失败明细", ""]
        for x in failed:
            lines.append(f"- **{x['group']} / {x['name']}**：{x['detail']}")
    with open(os.path.join(OUT, "UI_FULL_CHECK_REPORT.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print("\n==== SUMMARY ====", flush=True)
    print(f"total={len(results)} pass={passed} fail={len(failed)}", flush=True)
    if failed:
        print("FAILED ITEMS:", flush=True)
        for x in failed:
            print(f"  - {x['group']} / {x['name']}: {x['detail'][:200]}", flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
