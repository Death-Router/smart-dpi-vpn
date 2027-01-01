"""Общие константы и мелкие helpers VPN-реестра."""
from __future__ import annotations

import posixpath
import re
import threading
import time
from typing import Any
from urllib.parse import unquote, urlparse

MISSING_RETENTION_DAYS = 14
_LOCK = threading.RLock()
_VLESS_RE = re.compile(r"^vless://[^\s]+@[^\s]+:\d+", re.I)
_URL_RE = re.compile(r"^(?:https?|file)://\S+$", re.I)
# file://-подписки разрешены только для YAML, загруженных панелью.
_FILE_SUB_DIR = "/var/lib/smart-dpi-vpn/vpn/subscriptions/"


def _validate_subscription_url(url: str) -> str:
    url = (url or "").strip()
    if not _URL_RE.match(url):
        raise ValueError("ожидается http(s):// ссылка на подписку")
    if url.lower().startswith("file://"):
        parsed = urlparse(url)
        if parsed.netloc not in ("", "localhost"):
            raise ValueError("file:// подписка допустима только для локального файла роутера")
        path = posixpath.normpath(unquote(parsed.path or ""))
        if not path.startswith(_FILE_SUB_DIR) or path == _FILE_SUB_DIR.rstrip("/"):
            raise ValueError(
                "file:// подписка допустима только из /var/lib/smart-dpi-vpn/vpn/subscriptions/"
            )
        if any(part in ("..", "") for part in path[len(_FILE_SUB_DIR):].split("/")):
            raise ValueError("недопустимый путь file:// подписки")
        if not path.lower().endswith((".yaml", ".yml")):
            raise ValueError("file:// подписка должна быть .yaml/.yml из каталога subscriptions")
    return url


def _now(now: float | None = None) -> int:
    return int(time.time() if now is None else now)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
