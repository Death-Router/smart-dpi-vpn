"""Runtime-smoke и юнит-тесты ES-модулей фронтенда (Node, dynamic import).

js_runtime_smoke.js: все 13 модулей импортируются как ES-модули — ловим
SyntaxError/ошибки связывания import-export/ReferenceError/TDZ.
js_unit_tests.js: поведенческие тесты чистых функций (fmt*, vpnServerSearchText,
vpnSourceCaption, encodeBasicAuth) и рендеров на DOM-заглушке.
В Python-тестах запускается только если в PATH есть node (в CI ubuntu — есть)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS_DIR = ROOT / "app" / "static" / "js"
SMOKE_JS = Path(__file__).resolve().parent / "js_runtime_smoke.js"
UNIT_JS = Path(__file__).resolve().parent / "js_unit_tests.js"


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


def test_js_pure_functions_and_render_status_in_node_vm():
    node = shutil.which("node")
    if not node:
        pytest.skip("node не найден в PATH")
    proc = subprocess.run(
        [node, str(UNIT_JS), str(JS_DIR)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ALL OK" in proc.stdout, proc.stdout + proc.stderr
    assert "FAIL" not in proc.stdout, proc.stdout
