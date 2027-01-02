"""Fail if data files, databases, logs or exports are tracked by git."""

from __future__ import annotations

import subprocess
import sys
from pathlib import PurePosixPath

BANNED_SUFFIXES = {
    ".db",
    ".sqlite",
    ".sqlite3",
    ".csv",
    ".parquet",
    ".xls",
    ".xlsx",
    ".log",
    ".dump",
    ".pkl",
}
BANNED_DIRS = {"data", "exports", "cache", "logs"}


def find_banned(paths: list[str]) -> list[str]:
    """Return the paths that look like data files, caches, logs or exports."""
    bad: list[str] = []
    for raw in paths:
        p = PurePosixPath(raw)
        if p.suffix.lower() in BANNED_SUFFIXES or BANNED_DIRS & set(p.parts[:-1]):
            bad.append(raw)
    return bad


def main() -> int:
    out = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True).stdout
    bad = find_banned([line for line in out.splitlines() if line])
    if bad:
        print("These tracked files look like data, databases, logs or exports:")
        for path in bad:
            print(f"  {path}")
        print("Remove them from git. Data never belongs in the repository.")
        return 1
    print("check-data: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
