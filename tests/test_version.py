"""Версионирование: SemVer, правила в docs/VERSIONING.md, скрипт bump_version.py."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_web_version_is_semver_and_documented():
    from app.version import WEB_VERSION
    assert re.fullmatch(r"\d+\.\d+\.\d+", WEB_VERSION)
    doc = (ROOT / "docs" / "VERSIONING.md").read_text(encoding="utf-8")
    for word in ("MAJOR", "MINOR", "PATCH"):
        assert word in doc


def test_bump_version_rules():
    spec = importlib.util.spec_from_file_location(
        "bump_version", ROOT / "scripts" / "bump_version.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.bump("5.7.0", "patch") == "5.7.1"
    assert module.bump("5.7.0", "minor") == "5.8.0"
    assert module.bump("5.7.0", "major") == "6.0.0"
    with pytest.raises(ValueError):
        module.bump("5.7.0", "banana")
