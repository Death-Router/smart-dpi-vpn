"""Стражи декомпозиции app/main.py: роутеры в app/routers/*."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_router_main_context_attributes_exist():
    """Каждый m.<attr> из роутеров должен существовать в app.main.

    Ловит ситуацию, когда ruff удалил из main импорт, который нужен роутерам
    через общий контекст (например vpn_lists_store / vpn_settings_store).
    """
    from app import main

    needed: set[str] = set()
    for path in (ROOT / "app" / "routers").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "m"
            ):
                needed.add(node.attr)
    missing = sorted(name for name in needed if not hasattr(main, name))
    assert missing == [], f"нет в app.main: {missing}"


def test_all_domains_have_routers_and_app_includes_them():
    from app import main

    router_dir = ROOT / "app" / "routers"
    names = {p.stem for p in router_dir.glob("*.py") if p.stem != "__init__"}
    assert names == {
        "awg", "backups", "config", "lists", "presets", "split", "system",
        "updates", "vpn_lists", "vpn_servers", "vpn_settings", "xray",
    }
    # OpenAPI строится и содержит все ключевые домены (пути не изменились).
    paths = main.app.openapi()["paths"]
    for path in ("/api/health", "/api/vpn/servers", "/api/vpn/lists",
                 "/api/presets", "/api/config", "/api/backups", "/api/lists",
                 "/api/xray/health", "/api/upgrades/check", "/api/split/status",
                 "/api/awg/versions", "/api/strategies", "/api/dns/status",
                 "/api/dns/servers", "/api/dns/servers/action",
                 "/api/dns/servers/check-unchecked",
                 "/api/dns/servers/test", "/api/dns/servers/fetch-list",
                 "/api/smartdns/versions",
                 "/api/operations/{op_id}"):
        assert path in paths, path
    # legacy /api/xray/* удалены; добавлены DNS/SmartDNS-эндпоинты
    assert len(paths) == 82
    for removed in ("/api/xray/status", "/api/xray/subscription", "/api/xray/refresh",
                    "/api/xray/switch", "/api/xray/import", "/api/xray/off",
                    "/api/xray/speed", "/api/xray/geo"):
        assert removed not in paths, removed
