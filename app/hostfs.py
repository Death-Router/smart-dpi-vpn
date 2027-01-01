"""Запись/удаление host-файлов: через host-agent в agent-режиме, иначе локально."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from app.fsutil import atomic_write_bytes

_VPN_PREFIXES = (
    "/host/var/lib/smart-dpi-vpn/vpn/",
    # совместимость этапа 1: старый путь — симлинк на новый
    "/host/var/lib/amnezia/vpn/",
)


def _agent_control() -> Any | None:
    try:
        from app.context import get_context

        control = getattr(get_context(), "control", None)
    except Exception:  # noqa: BLE001 - вне контекста приложения работаем локально
        return None
    if getattr(control, "mode", "") == "agent" and callable(
        getattr(control, "write_host_file", None)
    ):
        return control
    return None


def write_file(path: Path, data: bytes | str, mode: int = 0o600) -> None:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    control = _agent_control()
    if control is not None:
        control.write_host_file(str(path), raw.decode("utf-8"))
        return
    atomic_write_bytes(Path(path), raw, mode=mode)


def delete_file(path: Path) -> None:
    control = _agent_control()
    target = str(path)
    if (
        control is not None
        and target.startswith(_VPN_PREFIXES)
        and callable(getattr(control, "delete_host_file", None))
    ):
        control.delete_host_file(target)
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass
