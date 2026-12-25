"""Запросы к GitHub API с ETag-кэшем и понятной ошибкой лимита.

Анонимный GitHub API отдаёт 60 запросов в час на IP; ответ 304 на запрос
с If-None-Match в лимит не входит. Поэтому ответы кэшируются на диске
вместе с ETag: пока ресурс не менялся, проверка обновлений расходует 0
запросов. С переменной окружения GITHUB_TOKEN лимит — 5000 в час.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_CACHE_DIR = "/var/lib/zapret2/cache/github"
DEFAULT_TOKEN_FILE = "/var/lib/zapret2/managed/github_token"
_ACCEPT = "application/vnd.github+json"
_lock = threading.Lock()


def _cache_path(url: str) -> Path:
    directory = Path(os.environ.get("GITHUB_CACHE_DIR") or DEFAULT_CACHE_DIR)
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
    return directory / f"{digest}.json"


def _read_cache(path: Path) -> tuple[str, object] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or "data" not in data:
        return None
    etag = data.get("etag")
    return (etag if isinstance(etag, str) else ""), data["data"]


def _write_cache(path: Path, etag: str, payload: object) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(
                {"etag": etag, "at": int(time.time()), "data": payload},
                handle,
                ensure_ascii=False,
            )
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        pass


def _token() -> str:
    """Токен из GITHUB_TOKEN или файла github_token (только для чтения)."""
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if token:
        return token
    path = Path(os.environ.get("GITHUB_TOKEN_FILE") or DEFAULT_TOKEN_FILE)
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _rate_limit_message(headers: Any) -> str | None:
    """Текст ошибки для 403/429 лимита; None — это не лимит."""
    if headers is None:
        return None
    remaining = headers.get("x-ratelimit-remaining")
    if remaining is None or str(remaining).strip() != "0":
        return None
    reset_raw = headers.get("x-ratelimit-reset")
    try:
        reset = int(reset_raw or 0)
    except (TypeError, ValueError):
        reset = 0
    if reset > 0:
        when = time.strftime("%H:%M", time.localtime(reset))
        return f"лимит запросов GitHub исчерпан (60/час без токена); сброс в {when}"
    return "лимит запросов GitHub исчерпан; повторите позже"


def request_json(
    url: str,
    *,
    user_agent: str,
    timeout: float,
    error_cls: type[Exception],
    accept: str = _ACCEPT,
    max_bytes: int = 4 * 1024 * 1024,
) -> Any:
    """GET JSON с ETag-кэшем; ошибки оборачиваются в error_cls."""
    path = _cache_path(url)
    cached: tuple[str, object] | None = None
    if path.is_file():
        with _lock:
            cached = _read_cache(path)

    headers = {"User-Agent": user_agent, "Accept": accept}
    token = _token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if cached and cached[0]:
        headers["If-None-Match"] = cached[0]

    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(max_bytes + 1)
            resp_headers = getattr(response, "headers", None)
            etag = (resp_headers.get("ETag") if resp_headers else "") or ""
    except urllib.error.HTTPError as exc:
        if exc.code == 304 and cached is not None:
            return cached[1]
        limit = _rate_limit_message(getattr(exc, "headers", None))
        if limit:
            # лимит исчерпан, но есть прошлый ответ — лучше показать его,
            # чем рисовать «ошибка» у всех компонентов
            if cached is not None:
                return cached[1]
            raise error_cls(limit) from exc
        raise error_cls(f"GitHub недоступен: {exc}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise error_cls(f"GitHub недоступен: {exc}") from exc

    if len(raw) > max_bytes:
        raise error_cls("Ответ GitHub слишком большой")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise error_cls(f"GitHub вернул некорректный ответ: {exc}") from exc

    with _lock:
        _write_cache(path, etag, data)
    return data
