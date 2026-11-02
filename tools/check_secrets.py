"""提交前密钥扫描：防止把 AI key / 配对 token / 私钥误提交。

用法：
  py tools/check_secrets.py            # 扫工作区里已被 git 跟踪的文件
  py tools/check_secrets.py --history  # 连历史提交一起扫（发布到公开仓库前跑一次）
退出码非 0 表示发现可疑内容。
"""
from __future__ import annotations

import re
import subprocess
import sys

PATTERNS = [
    ("AI key (sk-)", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}")),
    ("api_key 赋值", re.compile(r"api[_-]?key\s*[:=]\s*['\"][^'\"]{12,}['\"]", re.I)),
    ("Bearer token", re.compile(r"Bearer\s+[A-Za-z0-9_\-\.]{24,}")),
    ("私钥块", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("长期配对 token", re.compile(r"\"token\"\s*:\s*\"[A-Za-z0-9_\-]{32,}\"")),
]

SKIP_SUFFIX = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".apk", ".exe", ".zip",
    ".gz", ".pyc", ".dll", ".pyd", ".so", ".dylib", ".woff", ".woff2", ".ttf",
)
SKIP_PATH = (
    "tests/vectors/",
    "tests/fixtures/",
    "mobile_app/test/fixtures/",
    "mobile_app/build/",
    "build/",
    "dist/",
)
# 测试夹具里用 TESTTOKEN / FAKE / DUMMY 这类假值，不算泄露。
FAKE_HINTS = ("testtoken", "fake", "dummy", "example", "placeholder", "xxxx")


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"], capture_output=True, text=True, check=True
    ).stdout
    return [line for line in out.splitlines() if line.strip()]


def looks_binary(path: str) -> bool:
    return path.lower().endswith(SKIP_SUFFIX)


def scan_text(name: str, text: str, hits: list[str]) -> None:
    for label, pattern in PATTERNS:
        for match in pattern.finditer(text):
            value = match.group(0)
            if any(hint in value.lower() for hint in FAKE_HINTS):
                continue
            line = text.count("\n", 0, match.start()) + 1
            snippet = value[:24].replace("\n", " ")
            hits.append(f"{name}:{line}  {label}  {snippet}…")


def main() -> int:
    history = "--history" in sys.argv
    hits: list[str] = []

    if history:
        log = subprocess.run(
            ["git", "log", "--all", "-p"],
            capture_output=True,
            text=True,
            errors="replace",
        ).stdout
        scan_text("<history>", log, hits)
    else:
        for path in tracked_files():
            if looks_binary(path) or any(path.startswith(p) for p in SKIP_PATH):
                continue
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    scan_text(path, handle.read(), hits)
            except OSError:
                continue

    if hits:
        print(f"发现 {len(hits)} 处可疑内容：\n")
        for hit in hits[:60]:
            print("  " + hit)
        print("\n把真实密钥换成占位符，或确认环境变量/系统凭据（DPAPI、钥匙串）里存。")
        return 1
    print("未发现可疑密钥。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
