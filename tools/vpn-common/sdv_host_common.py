"""Общие helpers host-утилит (vpn-core, retry-relay).

Устанавливается рядом с ними в /usr/local/sbin; в дереве исходников
подключается из tools/vpn-common. Содержит только stdlib-функции:
чтение settings.json, числовая валидация, atomic-write, state-lock и
чтение списков строк.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def read_settings_json(path: str | Path | None) -> dict[str, Any]:
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def range_number(
    raw: Any, lo: float, hi: float, *, integer: bool = False,
) -> int | float | None:
    """Вернуть число в пределах [lo, hi] или None (для некорректных значений)."""
    try:
        num = float(raw)
    except (TypeError, ValueError):
        return None
    if num != num or num < lo or num > hi:
        return None
    if integer:
        if abs(num - round(num)) > 1e-9:
            return None
        return int(round(num))
    return num


def read_lines(path: str) -> list[str]:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[str] = []
    for line in text.splitlines():
        value = line.split("#", 1)[0].strip()
        if value:
            out.append(value)
    return out


def atomic_write(path: str, text: str) -> bool:
    """Записать файл, только если содержимое изменилось."""
    p = Path(path)
    try:
        if p.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)
    return True


@contextlib.contextmanager
def state_lock(state_file: str, timeout: float = 60.0) -> Iterator[None]:
    """Межпроцессный замок state.json (state.json.lock, POSIX flock).

    Панель (app/vpn_lists.py) берёт тот же lock, чтобы удаление/очистка
    списка не терялась, если в этот момент идёт тик vpn-core.
    На Windows (dev-округ) fcntl нет — блокировка не действует.
    """
    path = Path(str(state_file) + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as handle:
        try:
            import fcntl
        except ImportError:  # pragma: no cover - Windows dev
            fcntl = None  # type: ignore[assignment]
        if fcntl is not None:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"state.json занят другим процессом (> {timeout:g} с)"
                        ) from None
                    time.sleep(0.05)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
