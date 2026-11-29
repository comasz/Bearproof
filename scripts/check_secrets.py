"""Scan tracked, staged and untracked-but-not-ignored files for keys and tokens.

Findings never print the matched value, only the file, line and kind.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PATTERNS: dict[str, re.Pattern[str]] = {
    "OpenAI-style key": re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    "Telegram bot token": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "AWS access key id": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "Private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "Assigned secret": re.compile(
        r"(?i)\b[A-Z0-9_]*(?:API_KEY|TOKEN|SECRET|PASSWORD)[A-Z0-9_]*\s*[=:]\s*"
        r"['\"]?[A-Za-z0-9/+_-]{16,}"
    ),
}


def scan_text(text: str) -> list[tuple[int, str]]:
    """Return (line number, kind) for each suspected secret in the text."""
    findings: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for kind, pattern in PATTERNS.items():
            if pattern.search(line):
                findings.append((number, kind))
    return findings


def candidate_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def main() -> int:
    failed = False
    for name in candidate_files():
        path = Path(name)
        if name.startswith("tests/") or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, kind in scan_text(text):
            failed = True
            print(f"{name}:{number}: possible {kind}")
    if failed:
        print("check-secrets: remove the value and load it from the environment instead.")
        return 1
    print("check-secrets: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
