"""PW-5：AI 生成 Playwright 脚本静态评审门禁（纯静态、零新依赖）。

边界：
- 只评审 AI 生成产物（``status='draft'`` 的脚本），不拦截人工编写脚本；
- 只拦高危项（无断言 / 哈希 class / 裸坐标 / 危险 API / 明文凭据），
  耗时类等待只给 warning，避免过度拦截；
- 只输出规则码、行号、说明，**绝不回显命中的凭据原文**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_SEVERITY_ERROR = "error"
_SEVERITY_WARNING = "warning"

_ASSERT_PY = re.compile(r"(?m)^\s*assert\b|\bexpect\s*\(")
_ASSERT_JS = re.compile(r"\b(?:expect|assert)\s*\(")

# CSS-in-JS 哈希 class：构建号一变即失效，属典型 flaky 定位器。
_HASH_CLASS = re.compile(
    r"(?:css|emotion|sc)-[a-z0-9]{5,}"
    r"|[A-Za-z_][A-Za-z0-9_-]*__[A-Za-z0-9_-]+_[0-9a-f]{6,}"
)
_RAW_COORDINATE = re.compile(
    r"\bmouse\.(?:click|dblclick|move)\s*\(\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?"
)
_UNSAFE_API = re.compile(
    r"\b(?:browser_run_code_unsafe|os\.system|subprocess\.(?:run|Popen|call)|eval\s*\(|exec\s*\()"
)
_SECRET_ASSIGN = re.compile(
    r"(?i)\b(?:password|passwd|pwd|token|secret|api[_-]?key|access[_-]?key|authorization)\b"
    r"\s*[:=]\s*(['\"]?)([^\s'\"&;]{6,})"
)
_BARE_SLEEP = re.compile(r"\b(?:time\.sleep|(?:\w+\.)?wait_for_timeout)\s*\(\s*(\d+)\s*\)")


@dataclass(frozen=True)
class ReviewFinding:
    code: str
    severity: str
    line: int
    message: str

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "line": self.line,
            "message": self.message,
        }


@dataclass(frozen=True)
class ReviewReport:
    ok: bool
    findings: list[ReviewFinding] = field(default_factory=list)

    @property
    def errors(self) -> list[ReviewFinding]:
        return [f for f in self.findings if f.severity == _SEVERITY_ERROR]

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "error_count": len(self.errors),
            "warning_count": len(self.findings) - len(self.errors),
            "findings": [f.to_dict() for f in self.findings],
        }


def _is_comment(line: str, language: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith("#"):
        return True
    if language == "javascript":
        return stripped.startswith(("//", "/*"))
    return False


def _has_assertion(content: str, language: str) -> bool:
    pattern = _ASSERT_JS if language == "javascript" else _ASSERT_PY
    return any(
        not _is_comment(line, language) and pattern.search(line) for line in content.splitlines()
    )


def review_script(content: str, language: str = "python") -> ReviewReport:
    """对生成脚本做静态质量评审；返回报告，不抛异常、不修改脚本。"""
    lang = "javascript" if language == "javascript" else "python"
    findings: list[ReviewFinding] = []

    if not _has_assertion(content, lang):
        findings.append(
            ReviewFinding(
                code="NO_ASSERTION",
                severity=_SEVERITY_ERROR,
                line=0,
                message="脚本缺少断言（python 用 assert，javascript 用 expect/assert）",
            )
        )

    for lineno, line in enumerate(content.splitlines(), start=1):
        if _is_comment(line, lang):
            continue
        if _HASH_CLASS.search(line):
            findings.append(
                ReviewFinding(
                    code="FLAKY_HASH_CLASS",
                    severity=_SEVERITY_ERROR,
                    line=lineno,
                    message="定位器含构建期哈希 class，页面构建后易失效",
                )
            )
        if _RAW_COORDINATE.search(line):
            findings.append(
                ReviewFinding(
                    code="FLAKY_RAW_COORDINATE",
                    severity=_SEVERITY_ERROR,
                    line=lineno,
                    message="使用绝对坐标点击/移动，分辨率或布局变化即失效",
                )
            )
        if _UNSAFE_API.search(line):
            findings.append(
                ReviewFinding(
                    code="UNSAFE_API",
                    severity=_SEVERITY_ERROR,
                    line=lineno,
                    message="包含不安全执行接口，禁止出现在生成脚本中",
                )
            )
        for match in _SECRET_ASSIGN.finditer(line):
            value = match.group(2)
            if "***" in value or "*" * 3 in value:
                continue
            findings.append(
                ReviewFinding(
                    code="PLAINTEXT_SECRET",
                    severity=_SEVERITY_ERROR,
                    line=lineno,
                    message="疑似明文凭据赋值，须改用环境变量或密钥管理",
                )
            )
            break
        sleep_match = _BARE_SLEEP.search(line)
        if sleep_match and int(sleep_match.group(1)) >= 1000:
            findings.append(
                ReviewFinding(
                    code="BARE_SLEEP",
                    severity=_SEVERITY_WARNING,
                    line=lineno,
                    message="存在 ≥1s 固定等待，建议改用显式元素/状态等待",
                )
            )

    return ReviewReport(
        ok=not any(f.severity == _SEVERITY_ERROR for f in findings), findings=findings
    )
