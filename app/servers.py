"""Серверы Amnezia Premium: список стран, переключение и избранное.

Модель как в приложении: один активный конфиг; переключение выполняет
host-скрипт premium-switch.sh (запасной слот → проверка → установка).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from app.countries import ru_name

_CC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
SWITCH = "/usr/local/sbin/premium-switch.sh"


class ServersError(RuntimeError):
    """Не удалось получить список или переключить сервер."""


class ServersManager:
    def __init__(self, control, premium, host_root: Path) -> None:
        self.control = control
        self.premium = premium
        self.state = Path(host_root) / "var/lib/amnezia/premium"

    # --- состояние --------------------------------------------------------

    def _text(self, name: str) -> str:
        try:
            return (self.state / name).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _list(self, name: str) -> list[str]:
        try:
            lines = (self.state / name).read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]

    def active(self) -> str | None:
        value = self._text("active_country")
        return value or None

    def favorites(self) -> list[str]:
        return self._list("favorites")

    def _statuses(self) -> dict[str, dict]:
        result: dict[str, dict] = {}
        try:
            entries = list(self.state.glob("status-*"))
        except OSError:
            return result
        for path in entries:
            parts = path.read_text(encoding="utf-8").split()
            if len(parts) < 2 or parts[0] not in ("ok", "fail"):
                continue
            try:
                at = int(parts[1])
            except ValueError:
                at = 0
            result[path.name[len("status-"):]] = {"state": parts[0], "at": at}
        return result

    # --- действия ---------------------------------------------------------

    def set_favorite(self, cc: str, favorite: bool) -> dict:
        cc = (cc or "").strip().lower()
        if not _CC_RE.match(cc):
            raise ServersError("Некорректный код страны")
        current = self.favorites()
        if favorite and cc not in current:
            current.append(cc)
        if not favorite:
            current = [item for item in current if item != cc]
        self.state.mkdir(parents=True, exist_ok=True)
        tmp = self.state / "favorites.tmp"
        tmp.write_text("\n".join(current) + ("\n" if current else ""), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.state / "favorites")
        return {"ok": True, "favorites": current}

    def list_servers(self) -> dict:
        try:
            account = self.premium.account()
        except Exception as exc:  # noqa: BLE001
            return {
                "active": self.active(),
                "servers": [],
                "favorites": self.favorites(),
                "error": str(exc),
            }
        statuses = self._statuses()
        favorites = set(self.favorites())
        active = self.active()
        servers = []
        for item in account.get("countries") or []:
            code = item.get("code") or ""
            state = statuses.get(code) or {}
            servers.append({
                "code": code,
                "name": ru_name(code, item.get("name") or code),
                "name_en": item.get("name") or code,
                "protocols": item.get("protocols") or [],
                "status": state.get("state") or "unknown",
                "checked_at": state.get("at"),
                "favorite": code in favorites,
                "active": code == active,
            })
        servers.sort(key=lambda item: item["name"].casefold())
        return {
            "active": active,
            "servers": servers,
            "favorites": self.favorites(),
            "error": None,
        }

    def connect(self, cc: str) -> dict:
        cc = (cc or "").strip().lower()
        if not _CC_RE.match(cc):
            raise ServersError("Некорректный код страны")
        try:
            codes = {item.get("code") for item in (self.premium.account().get("countries") or [])}
        except Exception as exc:  # noqa: BLE001
            raise ServersError(f"нет списка стран: {exc}") from exc
        if cc not in codes:
            raise ServersError(f"страны {cc!r} нет в подписке")
        try:
            proc = self.control.run_host("bash", [SWITCH, cc], timeout=180)
        except Exception as exc:  # noqa: BLE001
            raise ServersError(f"не удалось запустить переключение: {exc}") from exc
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode != 0:
            detail = next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip()), "")
            raise ServersError(detail or f"переключение завершилось с кодом {proc.returncode}")
        return {"ok": True, "active": self.active() or cc, "message": out.splitlines()[-1] if out else cc}

