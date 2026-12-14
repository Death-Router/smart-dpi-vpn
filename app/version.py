"""Единый источник версии панели.

WEB_VERSION растёт при изменении кода панели (app/static, API).
APP_REVISION — короткий git-хэш, зашивается при сборке образа
(`--build-arg APP_REVISION=...`); на чистой сборке без git — "unknown".
"""

from __future__ import annotations

import os

WEB_VERSION = "1.0.29"


def revision() -> str:
    value = (os.getenv("APP_REVISION") or "").strip()
    if not value or value == "unknown":
        return value
    # Обновление из GitHub-архива пишет в APP_REVISION полный sha; в шапке
    # и отчётах достаточно короткого хэша (git-стиль, 7 символов).
    return value[:7]










