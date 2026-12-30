"""Единая точка материализации host-файлов из SQLite.

Источник истины — SQLite; host-скрипты читают материализованные файлы.
Список materializers намеренно собран в одном месте, чтобы не забывать
новые файлы при старте панели и восстановлении из бэкапа.
"""
from __future__ import annotations

from typing import Any


def materialize_vpn_host_files(*, strict: bool = False) -> dict[str, Any]:
    from app import vpn_lists, vpn_registry, vpn_settings

    results: dict[str, Any] = {}
    errors: dict[str, str] = {}
    materializers = (
        ("vpn_settings", vpn_settings.materialize),
        ("vpn_lists", vpn_lists.materialize),
        ("vpn_sources", vpn_registry.materialize_source_contents),
    )
    for name, fn in materializers:
        try:
            results[name] = fn()
        except Exception as exc:  # noqa: BLE001 - strict контролирует вызывающий
            errors[name] = str(exc)
            if strict:
                raise RuntimeError(f"{name}: {exc}") from exc
    if errors:
        results["errors"] = errors
    return results
