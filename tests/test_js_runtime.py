"""Runtime-smoke фронтенд-модулей: все 13 classic-скриптов грузятся по порядку в Node VM.

Полноценного DOM нет — используется минимальная заглушка; цель — поймать
ReferenceError/TDZ/SyntaxError при неверном порядке подключения модулей и т.п.
В Python-тестах запускается только если в PATH есть node (в CI ubuntu — есть).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS_DIR = ROOT / "app" / "static" / "js"
SMOKE_JS = Path(__file__).resolve().parent / "js_runtime_smoke.js"


def test_js_modules_load_in_order_in_node_vm():
    node = shutil.which("node")
    if not node:
        pytest.skip("node не найден в PATH")
    proc = subprocess.run(
        [node, str(SMOKE_JS), str(JS_DIR)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for name in ("core.js", "config.js", "strategies.js", "presets.js", "lists.js",
                 "backups.js", "system.js", "vpn-core.js", "vpn-servers.js",
                 "vpn-settings.js", "vpn-targets.js", "upgrades.js", "wire.js"):
        assert f"OK {name}" in proc.stdout, name
