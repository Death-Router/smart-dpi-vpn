#!/usr/bin/env python3
"""Поднять WEB_VERSION в app/version.py по правилам docs/VERSIONING.md.

    python3 scripts/bump_version.py patch   # правки UI / исправление багов
    python3 scripts/bump_version.py minor   # новый функционал
    python3 scripts/bump_version.py major   # добавление/удаление модулей
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_PATH = ROOT / "app" / "version.py"
RE_VERSION = re.compile(r'^(WEB_VERSION = )"(\d+)\.(\d+)\.(\d+)"$', re.M)


def bump(version: str, kind: str) -> str:
    major, minor, patch = (int(part) for part in version.split("."))
    if kind == "major":
        return f"{major + 1}.0.0"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    if kind == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"неизвестный тип изменения: {kind!r} (major|minor|patch)")


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in ("major", "minor", "patch"):
        print("использование: bump_version.py major|minor|patch", file=sys.stderr)
        return 2
    text = VERSION_PATH.read_text(encoding="utf-8")
    match = RE_VERSION.search(text)
    if not match:
        print("WEB_VERSION не найден в app/version.py", file=sys.stderr)
        return 1
    old = ".".join(match.group(i) for i in (2, 3, 4))
    new = bump(old, argv[1])
    text = text[:match.start(2)] + new + text[match.end(4):]
    VERSION_PATH.write_text(text, encoding="utf-8", newline="\n")
    print(f"{old} -> {new}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
