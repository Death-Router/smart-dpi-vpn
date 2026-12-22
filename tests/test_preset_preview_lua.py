"""Предпросмотр пресета не должен исполнять Lua из пресета.

`--lua-init=@…` — это выполнение кода от root в nfqws2. Предпросмотр обязан
быть без побочных эффектов: dry-run остаётся, а проверка Lua — только при
применении/импорте.
"""

import inspect

from app import main
from app.routers import presets as presets_router


class RecordingValidator:
    def __init__(self) -> None:
        self.validate_calls: list[tuple[list[str], list[str]]] = []
        self.lua_calls: list[list[str]] = []

    def validate(self, global_lines, strategy_lines):
        self.validate_calls.append((list(global_lines), list(strategy_lines)))
        return {"ok": True, "skipped": False}

    def validate_lua(self, global_lines):
        self.lua_calls.append(list(global_lines))
        return {"ok": True}


def test_preview_does_not_execute_preset_lua(monkeypatch):
    validator = RecordingValidator()
    monkeypatch.setattr(main, "dry_run", validator)
    monkeypatch.setattr(
        presets_router,
        "read_preset",
        lambda name, set_id=None: {
            "content": "--lua-init=@lua/test.lua\n--filter-tcp=443\n",
            "missing": [],
        },
    )
    monkeypatch.setattr(
        presets_router,
        "convert_preset",
        lambda data, filename: {
            "filename": "test.txt",
            "global_lines": ["--lua-init=@lua/test.lua"],
            "strategies": [{"name": "s1", "lines": ["--filter-tcp=443"]}],
            "ports": [],
            "report": "",
        },
    )

    preview = main._preview_preset("test-preset")

    assert preview["validation_lua"]["skipped"] is True
    assert preview["validation_lua"]["ok"] is True
    # Lua-код пресета не исполнялся
    assert validator.lua_calls == []
    # dry-run (безопасная проверка аргументов) при этом выполняется
    assert validator.validate_calls


def test_apply_still_validates_lua():
    """Lua проверяется при применении — защита не отключена целиком."""
    source = inspect.getsource(main.preset_apply)
    assert "validate_lua=True" in source
