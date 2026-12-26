"""Единый источник версии панели.

WEB_VERSION — SemVer MAJOR.MINOR.PATCH; правила и оценка — docs/VERSIONING.md:
  PATCH  — правки UI, исправления багов, мелкие правки кода;
  MINOR  — новый функционал в существующих модулях (API/ядро/протоколы);
  MAJOR  — добавление/удаление модулей проекта, кардинальные изменения.
Версия поднимается в том же коммите, что и изменение.
APP_REVISION — короткий git-хэш, зашивается при сборке образа
(`--build-arg APP_REVISION=...`); на чистой сборке без git — "unknown".
"""

from __future__ import annotations

import os

WEB_VERSION = "8.7.11"


def revision() -> str:
    value = (os.getenv("APP_REVISION") or "").strip()
    if not value or value == "unknown":
        return value
    # Обновление из GitHub-архива пишет в APP_REVISION полный sha; в шапке
    # и отчётах достаточно короткого хэша (git-стиль, 7 символов).
    return value[:7]








