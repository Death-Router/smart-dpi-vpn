"""Единый источник версии панели.

WEB_VERSION растёт при изменении кода панели (app/static, API).
APP_REVISION — короткий git-хэш, зашивается при сборке образа
(`--build-arg APP_REVISION=...`); на чистой сборке без git — "unknown".
"""

from __future__ import annotations

import os

WEB_VERSION = "1.0.29"


def revision() -> str:
    return (os.getenv("APP_REVISION") or "").strip()










