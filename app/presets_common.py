"""Общие исключения и ленивый прокси на фасад app.presets."""

from __future__ import annotations

from typing import Any

LOCAL_SET = "local"


class PresetError(RuntimeError):
    """Ошибка работы с пресетом."""


class PresetNotFound(PresetError):
    """Пресет не найден."""


class _FacadeProxy:
    """Динамический доступ к атрибутам app.presets.

    Подмодули presets_* не импортируют фасад на уровне модуля (цикл), но
    обращения к настройкам и функциям идут через фасад, чтобы monkeypatch
    атрибутов app.presets продолжал работать.
    """

    def __getattr__(self, name: str) -> Any:
        from app import presets

        return getattr(presets, name)


facade = _FacadeProxy()
