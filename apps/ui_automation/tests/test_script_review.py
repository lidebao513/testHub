"""PW-5：AI 生成脚本静态评审门禁守护测试。

覆盖：双语言合格脚本、四类高危规则、warning 不拦、注释不误判、
报告不回显凭据、preview 附报告不阻断、draft 落库拦截、confirmed 零影响。
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.ui_automation.models import TestScript as ScriptModel
from apps.ui_automation.models import UiProject
from apps.ui_automation.script_review import ReviewReport, review_script

pytestmark = pytest.mark.django_db

GENERATE_URL = "/api/ui-automation/scripts/generate/"
SCRIPTS_URL = "/api/ui-automation/test-scripts/"

GOOD_PY = (
    "from playwright.sync_api import sync_playwright\n"
    "with sync_playwright() as p:\n"
    "    browser = p.chromium.launch()\n"
    "    page = browser.new_page()\n"
    "    page.goto('https://example.com')\n"
    "    assert page.title() == 'Example'\n"
    "    browser.close()\n"
)
GOOD_JS = (
    "const { chromium } = require('playwright');\n"
    "(async () => {\n"
    "  const page = await chromium.launch().then(b => b.newPage());\n"
    "  await page.goto('https://example.com');\n"
    "  expect(await page.title()).toBe('Example');\n"
    "})();\n"
)


def _codes(report: ReviewReport) -> set[str]:
    return {f.code for f in report.errors}


class TestScriptReviewer:
    def test_good_python_script_passes(self):
        assert review_script(GOOD_PY, "python").ok is True

    def test_good_javascript_script_passes(self):
        assert review_script(GOOD_JS, "javascript").ok is True

    def test_missing_assertion_blocked(self):
        report = review_script("page.goto('https://example.com')\n", "python")
        assert report.ok is False
        assert "NO_ASSERTION" in _codes(report)

    def test_commented_assertion_does_not_count(self):
        report = review_script(
            "# assert page.title() == 'Example'\npage.goto('https://example.com')\n",
            "python",
        )
        assert "NO_ASSERTION" in _codes(report)

    @pytest.mark.parametrize(
        ("snippet", "expected"),
        [
            ("page.locator('.css-1ab2cd').click()\n", "FLAKY_HASH_CLASS"),
            ("page.mouse.click(120, 340)\n", "FLAKY_RAW_COORDINATE"),
            ("browser_run_code_unsafe('...')\n", "UNSAFE_API"),
            ("os.system('calc')\n", "UNSAFE_API"),
            ("password = 'SuperSecret123'\n", "PLAINTEXT_SECRET"),
        ],
    )
    def test_high_risk_patterns_blocked(self, snippet, expected):
        report = review_script(GOOD_PY + snippet, "python")
        assert report.ok is False
        assert expected in _codes(report)

    def test_masked_secret_not_flagged(self):
        report = review_script(GOOD_PY + "password = 'Su***23'\n", "python")
        assert "PLAINTEXT_SECRET" not in _codes(report)

    def test_warning_does_not_block(self):
        report = review_script(GOOD_PY + "page.wait_for_timeout(1500)\n", "python")
        assert report.ok is True
        assert any(f.code == "BARE_SLEEP" and f.severity == "warning" for f in report.findings)

    def test_report_never_echoes_secret_value(self):
        report = review_script(GOOD_PY + "password = 'SuperSecret123'\n", "python")
        assert "SuperSecret123" not in str(report.to_dict())


def _client():
    user = get_user_model().objects.create(username="sr_user")
    client = APIClient()
    client.force_authenticate(user=user)
    return client, user


def test_generate_preview_attaches_review_without_blocking(monkeypatch):
    def fake_generate(target_url, instruction, language):
        return {
            "content": GOOD_PY + "page.mouse.click(10, 20)\n",
            "steps": [],
            "language": language,
        }

    monkeypatch.setattr("apps.ui_automation.views_script_generate.GENERATE_FN", fake_generate)
    client, user = _client()
    resp = client.post(
        GENERATE_URL,
        {
            "target_url": "https://example.com",
            "project_id": UiProject.objects.create(name="p", owner=user).id,
        },
        format="json",
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "draft"
    assert body["review"]["ok"] is False
    assert "FLAKY_RAW_COORDINATE" in {f["code"] for f in body["review"]["findings"]}


def test_draft_create_blocks_high_risk_script():
    client, user = _client()
    project = UiProject.objects.create(name="p", owner=user)
    resp = client.post(
        SCRIPTS_URL,
        {
            "name": "bad-draft",
            "project": project.id,
            "content": GOOD_PY + "page.mouse.click(10, 20)\n",
            "language": "python",
            "framework": "playwright",
            "script_type": "CODE",
            "status": "draft",
        },
        format="json",
    )
    assert resp.status_code == 400
    assert "FLAKY_RAW_COORDINATE" in str(resp.json()["content"])
    assert ScriptModel.objects.filter(name="bad-draft").exists() is False


def test_draft_create_allows_clean_script():
    client, user = _client()
    project = UiProject.objects.create(name="p", owner=user)
    resp = client.post(
        SCRIPTS_URL,
        {
            "name": "good-draft",
            "project": project.id,
            "content": GOOD_PY,
            "language": "python",
            "framework": "playwright",
            "script_type": "CODE",
            "status": "draft",
        },
        format="json",
    )
    assert resp.status_code == 201
    assert ScriptModel.objects.get(name="good-draft").status == "draft"


def test_manual_confirmed_script_is_not_blocked():
    client, user = _client()
    project = UiProject.objects.create(name="p", owner=user)
    resp = client.post(
        SCRIPTS_URL,
        {
            "name": "manual-script",
            "project": project.id,
            "content": "page.goto('https://example.com')\n",
            "language": "python",
            "framework": "playwright",
            "script_type": "CODE",
            "status": "confirmed",
        },
        format="json",
    )
    assert resp.status_code == 201
    assert ScriptModel.objects.get(name="manual-script").status == "confirmed"
