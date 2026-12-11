"""Проверка и установка обновлений AmneziaWG (awg/awg-quick и amneziawg-go).

Обновление выполняет host-скрипт /usr/local/sbin/awg-update.sh через nsenter:
панель только проверяет версии на GitHub и запускает установку фоном.
"""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

GITHUB_API = "https://api.github.com"
TOOLS_REPO = "amnezia-vpn/amneziawg-tools"
GO_REPO = "amnezia-vpn/amneziawg-go"
TOOLS_ASSET = "ubuntu-22.04-amneziawg-tools.zip"
USER_AGENT = "smart-dpi-vpn/1.0.18"
HOST_ROOT = Path(os.getenv("HOST_ROOT", "/host"))
HOST_SCRIPT = "/usr/local/sbin/awg-update.sh"
SCRIPT_PATH = HOST_ROOT / "usr/local/sbin/awg-update.sh"
LOG_PATH = Path("/var/lib/zapret2/awg-update.log")
MAX_LOG_LINES = 300
_MAX_JSON = 1024 * 1024

_TAG_RE = re.compile(r"^v?\d+(?:\.\d+)+$")
_VERSION_RE = re.compile(r"v?(\d+(?:\.\d+)+)")


class AwgUpdateError(RuntimeError):
    """Не удалось проверить или запустить обновление AmneziaWG."""


def _version_tuple(text: str) -> tuple[int, ...]:
    match = _VERSION_RE.search(text or "")
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def _version_text(text: str) -> str:
    match = _VERSION_RE.search(text or "")
    return match.group(0) if match else ""


def _fetch_json(url: str, timeout: float = 10.0):
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(_MAX_JSON + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AwgUpdateError(f"GitHub недоступен: {exc}") from exc
    if len(raw) > _MAX_JSON:
        raise AwgUpdateError("Ответ GitHub слишком большой")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise AwgUpdateError(f"GitHub вернул некорректный JSON: {exc}") from exc
    return data


def _tools_release() -> dict:
    data = _fetch_json(f"{GITHUB_API}/repos/{TOOLS_REPO}/releases/latest")
    if not isinstance(data, dict):
        raise AwgUpdateError("GitHub вернул неожиданный ответ")
    tag = str(data.get("tag_name") or "").strip()
    if not _TAG_RE.match(tag):
        raise AwgUpdateError(f"Некорректный тег amneziawg-tools: {tag!r}")
    sha = ""
    size = 0
    for asset in data.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == TOOLS_ASSET:
            size = int(asset.get("size") or 0)
            digest = str(asset.get("digest") or "")
            if digest.startswith("sha256:"):
                sha = digest.split(":", 1)[1].lower()
    return {"tag": tag, "sha256": sha, "size": size}


def _go_latest_tag() -> str:
    data = _fetch_json(f"{GITHUB_API}/repos/{GO_REPO}/tags?per_page=30")
    items = data if isinstance(data, list) else []
    tags = [str(item.get("name") or "") for item in items if isinstance(item, dict)]
    tags = [tag for tag in tags if _TAG_RE.match(tag)]
    if not tags:
        raise AwgUpdateError("У amneziawg-go не найдено тегов")
    return max(tags, key=_version_tuple)


def installed_versions(control) -> dict:
    """Версии с хоста: awg и amneziawg-go (пусто, если снять не удалось)."""
    result = {"tools": "", "go": "", "raw": {}, "error": None}
    try:
        tools = control.run_host("awg", ["--version"], timeout=10)
        result["raw"]["awg"] = (tools.stdout or "").strip()
        result["tools"] = _version_text(tools.stdout or "")
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
    try:
        go = control.run_host("amneziawg-go", ["--version"], timeout=10)
        result["raw"]["amneziawg-go"] = (go.stdout or "").strip()
        result["go"] = _version_text(go.stdout or "")
    except Exception as exc:  # noqa: BLE001
        result["error"] = result["error"] or str(exc)
    return result


def check(control) -> dict:
    versions = installed_versions(control)
    tools = _tools_release()
    go_tag = _go_latest_tag()
    return {
        "tools": {
            "installed": versions["tools"],
            "latest": tools["tag"],
            "update_available": _version_tuple(tools["tag"]) > _version_tuple(versions["tools"]),
            "sha256": tools["sha256"],
            "size": tools["size"],
        },
        "go": {
            "installed": versions["go"],
            "latest": go_tag,
            "update_available": _version_tuple(go_tag) > _version_tuple(versions["go"]),
        },
        "raw": versions["raw"],
        "error": versions["error"],
        "script": SCRIPT_PATH.is_file(),
    }


@dataclass
class _State:
    running: bool = False
    started_at: str | None = None
    finished_at: str | None = None
    result: str | None = None
    error: str | None = None
    tags: dict = field(default_factory=dict)


class AwgUpdater:
    def __init__(self, control, log_path: Path = LOG_PATH) -> None:
        self.control = control
        self.log_path = log_path
        self._lock = threading.Lock()
        self._state = _State()

    def _log_tail(self) -> str:
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        return "\n".join(lines[-MAX_LOG_LINES:])

    def status(self) -> dict:
        with self._lock:
            state = _State(**self._state.__dict__)
        return {
            "running": state.running,
            "started_at": state.started_at,
            "finished_at": state.finished_at,
            "result": state.result,
            "error": state.error,
            "tags": state.tags,
            "log": self._log_tail(),
            "script": SCRIPT_PATH.is_file(),
        }

    def start(self, tools_tag: str | None, go_tag: str | None, tools_sha: str | None) -> dict:
        with self._lock:
            if self._state.running:
                raise AwgUpdateError("Обновление уже выполняется")
            if not tools_tag and not go_tag:
                raise AwgUpdateError("Нечего обновлять")
            self._state = _State(
                running=True,
                started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                tags={"tools": tools_tag, "go": go_tag},
            )
        thread = threading.Thread(
            target=self._run, args=(tools_tag, go_tag, tools_sha), daemon=True
        )
        thread.start()
        return {"started": True, **self._state.tags}

    def _run(self, tools_tag: str | None, go_tag: str | None, tools_sha: str | None) -> None:
        args = [HOST_SCRIPT, "install"]
        if tools_tag:
            args += ["--tools-tag", tools_tag]
        if tools_sha:
            args += ["--tools-sha", tools_sha]
        if go_tag:
            args += ["--go-tag", go_tag]
        error = None
        try:
            proc = self.control.run_host("bash", args, timeout=1800)
            if proc.returncode != 0:
                error = (proc.stderr or proc.stdout or "").strip()[-500:] or f"код {proc.returncode}"
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
        with self._lock:
            self._state.running = False
            self._state.finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._state.result = "ok" if error is None else "failed"
            self._state.error = error


