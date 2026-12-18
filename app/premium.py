"""Amnezia Premium: ключ активации и состояние подписки для панели.

Ключ (vpn://) хранится на хосте в /etc/amnezia/premium/activation.key (600).
Панель только пишет/читает файл через монтирование /host и запускает
host-скрипт premium_fetch.py для проверки через gateway.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from app.countries import ru_name

_KEY_RE = re.compile(r"^vpn://[A-Za-z0-9_\-+/=]+$")
_MAX_KEY = 8192
TOOL = "/usr/local/sbin/premium_fetch.py"
HOST_KEY = "/etc/amnezia/premium/activation.key"
HOST_TMP = "/var/lib/zapret2/premium.key.tmp"
_CACHE_TTL = 60.0
# Стоп-кран: если провайдер ограничил аккаунт (или идёт разбирательство),
# файл freeze запрещает ЛЮБЫЕ обращения к закрытому API Amnezia — панель
# и серверы не должны даже пытаться запрашивать account/config.
FREEZE_REL = "var/lib/amnezia/premium/freeze"


class PremiumError(RuntimeError):
    """Ключ не принят или gateway недоступен."""


class PremiumManager:
    def __init__(self, control, host_root: Path, tool: str = TOOL) -> None:
        self.control = control
        self.host_root = Path(host_root)
        self.tool = tool
        self.key_path = self.host_root / "etc/amnezia/premium/activation.key"
        self.tmp_path = self.host_root / "var/lib/zapret2/premium.key.tmp"
        self._lock = threading.Lock()
        self._cache: dict | None = None
        self._cache_at = 0.0

    @property
    def configured(self) -> bool:
        return self.key_path.is_file()

    def _run(self, host_key_path: str) -> dict:
        frozen = self._freeze_error()
        if frozen:
            raise PremiumError(frozen)
        try:
            proc = self.control.run_host(
                "python3", [self.tool, "--key", host_key_path, "account", "--json"], timeout=60
            )
        except Exception as exc:  # noqa: BLE001
            raise PremiumError(f"не удалось запустить проверку ключа: {exc}") from exc
        out = (proc.stdout or "").strip()
        try:
            data = json.loads(out)
        except (ValueError, TypeError) as exc:
            detail = (proc.stderr or out or "").strip()[-300:]
            raise PremiumError(detail or "gateway вернул неожиданный ответ") from exc
        if proc.returncode != 0 or not data.get("ok"):
            message = str(data.get("message") or data.get("status") or "").strip()
            raise PremiumError(message or "gateway отклонил ключ")
        countries = [
            {**item, "name": ru_name(item.get("code") or "", item.get("name") or "")}
            for item in (data.get("countries") or [])
        ]
        countries.sort(key=lambda item: item["name"].casefold())
        return {
            "devices": data.get("devices"),
            "max_devices": data.get("max_devices"),
            "subscription_end": data.get("subscription_end"),
            "slots": data.get("slots") or [],
            "countries": countries,
        }

    def account(self, refresh: bool = False) -> dict:
        if not self.configured:
            raise PremiumError("ключ Amnezia Premium не задан")
        frozen = self._freeze_error()
        if frozen:
            raise PremiumError(frozen)
        now = time.monotonic()
        with self._lock:
            if not refresh and self._cache is not None and now - self._cache_at < _CACHE_TTL:
                return self._cache
        data = self._run(HOST_KEY)
        with self._lock:
            self._cache = data
            self._cache_at = time.monotonic()
        return data

    def _freeze_reason(self) -> str:
        try:
            return (self.host_root / FREEZE_REL).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _freeze_error(self) -> str | None:
        reason = self._freeze_reason()
        if reason:
            return "Amnezia Premium: запросы к API отключены (freeze). " + reason
        return None

    def save_key(self, text: str) -> dict:
        raw = (text or "").strip()
        frozen = self._freeze_error()
        if frozen:
            raise PremiumError(frozen)
        if not raw:
            raise PremiumError("ключ не задан")
        if len(raw) > _MAX_KEY:
            raise PremiumError("ключ слишком длинный")
        if not _KEY_RE.match(raw):
            raise PremiumError("ожидается ключ вида vpn://…")
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.key_path.parent, 0o700)
        except OSError:
            pass
        self.tmp_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(self.tmp_path, "w", encoding="utf-8") as handle:
                handle.write(raw + "\n")
            os.chmod(self.tmp_path, 0o600)
            data = self._run(HOST_TMP)
            os.replace(self.tmp_path, self.key_path)
            os.chmod(self.key_path, 0o600)
        finally:
            try:
                self.tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        with self._lock:
            self._cache = data
            self._cache_at = time.monotonic()
        return data

    def status(self, refresh: bool = False) -> dict:
        payload: dict = {"configured": self.configured, "account": None, "error": None}
        if not self.configured:
            return payload
        try:
            payload["account"] = self.account(refresh=refresh)
        except PremiumError as exc:
            payload["error"] = str(exc)
        return payload


