"""Статус служб и инфраструктурных индикаторов smart-dpi-vpn.

Один запрос отдаёт состояние всех служб, которыми управляет проект:
zapret2 (обход DPI), amneziawg + vpn-smart.timer (Smart VPN),
dnsmasq / systemd-resolved / nftables (зависимости), плюс производные
индикаторы: туннель, nft-таблица, DoT, сама панель.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone

ALLOWED_ACTIONS = ("start", "stop", "restart")

# Единый список: порядок и группировка задают вид панели.
UNITS: tuple[dict, ...] = (
    {
        "unit": "zapret2",
        "label": "zapret2",
        "group": "Обход DPI",
        "desc": "дурение DPI (nfqws2)",
        "actions": ALLOWED_ACTIONS,
    },
    {
        "unit": "amneziawg",
        "label": "Туннель Amnezia",
        "group": "Smart VPN",
        "desc": "AmneziaWG, интерфейс awg0",
        "actions": ALLOWED_ACTIONS,
    },
    {
        "unit": "vpn-smart.timer",
        "label": "TSPU-детектор",
        "group": "Smart VPN",
        "desc": "таймер, цикл 30 с",
        "actions": ALLOWED_ACTIONS,
    },
    {
        "unit": "vless-client",
        "label": "VLESS",
        "group": "Smart VPN",
        "desc": "sing-box, TUN vless0",
        "actions": ALLOWED_ACTIONS,
    },
    {
        "unit": "dnsmasq",
        "label": "dnsmasq",
        "group": "Сеть и DNS",
        "desc": "DNS для LAN",
        "actions": ("restart",),
    },
    {
        "unit": "systemd-resolved",
        "label": "systemd-resolved",
        "group": "Сеть и DNS",
        "desc": "DoT-клиент (TLS:853)",
        "actions": ("restart",),
    },
    {
        "unit": "nftables",
        "label": "nftables",
        "group": "Сеть и DNS",
        "desc": "правила awg_split",
        "actions": ("restart",),
    },
)

UNITS_BY_NAME = {item["unit"]: item for item in UNITS}

_STATE_LABELS = {
    "active": "работает",
    "inactive": "остановлена",
    "failed": "ошибка",
    "activating": "запускается",
    "deactivating": "останавливается",
    "unknown": "неизвестно",
}

_UNIT_RE = re.compile(r"^[A-Za-z0-9@_.:-]+$")


class ServicesError(RuntimeError):
    """Ошибка чтения/управления службами."""


@dataclass
class ServicesMonitor:
    run_host: object  # control.run_host(tool, args, timeout=None)
    xray_status: object | None = None  # callable -> dict (XrayManager.indicator)

    # --- чтение -----------------------------------------------------------

    def status(self) -> dict:
        groups: list[dict] = []
        index: dict[str, dict] = {}

        for item in UNITS:
            entry = self._unit_status(item)
            group = entry.pop("group")
            if group not in index:
                index[group] = {"name": group, "items": []}
                groups.append(index[group])
            index[group]["items"].append(entry)

        return {
            "groups": groups,
            "indicators": self._indicators(),
            "preset": self._preset_info(),
            "vless": self._vless_info(),
            "checked_at": _now(),
        }

    def _preset_info(self) -> dict:
        """Активный пресет zapret2 (set/name) для строки статуса."""
        try:
            from app.presets import SET_TITLES, get_active

            active = get_active()
        except Exception:  # noqa: BLE001 - пресет не критичен для статуса
            return {"id": None, "name": None, "set": None}
        if not active:
            return {"id": None, "name": None, "set": None}
        set_id, _, name = active.partition("/")
        return {
            "id": active,
            "name": name or active,
            "set": SET_TITLES.get(set_id, set_id) or set_id,
        }

    def _vless_info(self) -> dict:
        """Краткая сводка VLESS-транспорта для ячейки метаданных."""
        if self.xray_status is None:
            return {}
        try:
            info = self.xray_status() or {}
        except Exception:  # noqa: BLE001
            return {}
        country = info.get("active_country") or {}
        probe = info.get("probe") or {}
        health = info.get("health") or {}
        return {
            "transport": info.get("transport"),
            "active_name": info.get("active_name"),
            "country": country.get("name"),
            "flag": country.get("flag") or "",
            "ping": info.get("active_ping"),
            "probe_ok": probe.get("ok"),
            "fails": health.get("fails") or 0,
            "failover_enabled": bool(health.get("enabled")),
            "last_failover": health.get("last_failover"),
        }

    def _unit_status(self, item: dict) -> dict:
        props = self._show(item["unit"])
        state = props.get("ActiveState") or "unknown"
        return {
            "unit": item["unit"],
            "label": item["label"],
            "desc": item["desc"],
            "group": item["group"],
            "actions": list(item["actions"]),
            "state": state,
            "state_label": _STATE_LABELS.get(state, state),
            "sub_state": props.get("SubState") or None,
            "enabled": props.get("UnitFileState") or None,
            "since": props.get("ActiveEnterTimestamp") or None,
            "ok": state == "active",
        }

    def _show(self, unit: str) -> dict:
        proc = self._run(
            "systemctl",
            [
                "show",
                "-p",
                "ActiveState",
                "-p",
                "SubState",
                "-p",
                "UnitFileState",
                "-p",
                "ActiveEnterTimestamp",
                "--",
                unit,
            ],
        )
        if proc is None or proc.returncode != 0:
            return {}
        props: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key.strip()] = value.strip()
        return props

    def _indicators(self) -> list[dict]:
        items = [self._tunnel_indicator()]
        xray = self._xray_indicator()
        if xray is not None:
            items.append(xray)
        items.extend(
            [
                self._nft_indicator(),
                self._dot_indicator(),
                {
                    "key": "panel",
                    "label": "Панель управления",
                    "ok": True,
                    "detail": "отвечает",
                },
            ]
        )
        return items

    def _transport(self) -> str:
        """Активный транспорт туннеля: awg (AmneziaWG) или vless."""
        if self.xray_status is None:
            return "awg"
        try:
            info = self.xray_status() or {}
        except Exception:  # noqa: BLE001 - без статуса считаем AWG
            return "awg"
        return "vless" if info.get("transport") == "vless" else "awg"

    def _tunnel_indicator(self) -> dict:
        if self._transport() == "vless":
            return self._vless_tunnel_indicator()
        return self._awg_tunnel_indicator()

    def _vless_tunnel_indicator(self) -> dict:
        """Туннель VLESS: юнит и TUN подняты, дальше — страна и скорость."""
        proc = self._run("systemctl", ["is-active", "vless-client"])
        active = bool(proc is not None and (proc.stdout or "").strip() == "active")
        link = self._run("ip", ["link", "show", "vless0"])
        if not active or link is None or link.returncode != 0:
            return {"key": "tunnel", "label": "Туннель VLESS", "ok": False,
                    "detail": "нет соединения"}
        try:
            info = self.xray_status() or {}
        except Exception:  # noqa: BLE001
            info = {}
        country = info.get("active_country") or {}
        where = ((country.get("flag") or "") + " " + (country.get("name") or "")).strip() \
            or (info.get("active_name") or "")
        speed = info.get("active_speed")
        bits = [where] if where else []
        if isinstance(speed, (int, float)):
            bits.append(f"{speed:g} Мбит/с")
        return {"key": "tunnel", "label": "Туннель VLESS", "ok": True,
                "detail": " · ".join(bits) or "активен"}

    def _awg_tunnel_indicator(self) -> dict:
        def down() -> dict:
            # Если туннеля нет — никаких цифр handshake: «его нет».
            return {"key": "tunnel", "label": "Туннель Amnezia", "ok": False,
                    "detail": "нет соединения"}

        proc = self._run("awg", ["show", "awg0", "latest-handshakes"])
        if proc is None or proc.returncode != 0:
            return down()
        handshake = 0
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1].isdigit():
                handshake = int(parts[-1])
                break
        if handshake <= 0:
            return down()
        age = max(0, int(time.time()) - handshake)
        if age >= 180:
            return down()
        return {"key": "tunnel", "label": "Туннель Amnezia", "ok": True,
                "detail": f"handshake {age} с назад"}

    def _xray_indicator(self) -> dict | None:
        """Строка про XRAY: активен ли, какой сервер, проходит ли трафик."""
        if self.xray_status is None:
            return None
        try:
            info = self.xray_status() or {}
        except Exception:  # noqa: BLE001 - индикатор не должен ронять статус
            return {"key": "xray", "label": "XRAY", "ok": False,
                    "detail": "статус недоступен"}
        if info.get("transport") != "vless":
            return {"key": "xray", "label": "XRAY", "ok": None,
                    "detail": "не используется"}
        active = info.get("active_name")
        country = info.get("active_country") or {}
        where = (
            ((country.get("flag") or "") + " " + country["name"]).strip()
            if country.get("name")
            else (active or "")
        )
        ping = info.get("active_ping")
        ping_suffix = f" · {ping} мс" if isinstance(ping, int) else ""
        probe = info.get("probe") or {}
        if probe.get("ok") is True:
            return {"key": "xray", "label": "XRAY", "ok": True,
                    "detail": (f"активен: {where}{ping_suffix}"
                               if where else "активен")}
        if probe.get("ok") is False:
            return {"key": "xray", "label": "XRAY", "ok": False,
                    "detail": (f"нет соединения: {where}"
                               if where else "нет соединения")}
        return {"key": "xray", "label": "XRAY", "ok": True,
                "detail": (f"активен: {where}{ping_suffix}"
                           if where else "активен (по ссылке)")}

    def _nft_indicator(self) -> dict:
        proc = self._run("nft", ["list", "table", "inet", "awg_split"])
        ok = bool(proc is not None and proc.returncode == 0)
        return {
            "key": "nft",
            "label": "Маршрутизация (nft)",
            "ok": ok,
            "detail": "table inet awg_split" if ok else "таблица отсутствует",
        }

    def _dot_indicator(self) -> dict:
        proc = self._run("resolvectl", ["status"])
        text = (proc.stdout or "") if proc is not None else ""
        ok = "+DNSOverTLS" in text
        return {
            "key": "dot",
            "label": "DNS-over-TLS",
            "ok": ok,
            "detail": "включён" if ok else "не активен",
        }

    # --- действия ---------------------------------------------------------

    def action(self, unit: str, action: str) -> dict:
        if unit not in UNITS_BY_NAME:
            raise ServicesError(f"Служба не под управлением панели: {unit!r}")
        if action not in ALLOWED_ACTIONS:
            raise ServicesError(f"Недопустимое действие: {action!r}")
        if action not in UNITS_BY_NAME[unit]["actions"]:
            raise ServicesError(f"Действие {action!r} недоступно для {unit}")
        if not _UNIT_RE.match(unit):
            raise ServicesError("Некорректное имя службы")

        proc = self._run("systemctl", [action, "--", unit], timeout=45)
        if proc is None or proc.returncode != 0:
            detail = ""
            if proc is not None:
                detail = (proc.stderr or proc.stdout or "").strip()
            raise ServicesError(detail or f"systemctl {action} {unit} не удался")

        time.sleep(0.2)
        entry = self._unit_status(UNITS_BY_NAME[unit])
        entry.pop("group", None)
        return {"ok": True, "action": action, "unit": unit,
                "state": entry.get("state"), "checked_at": _now()}

    # --- низкий уровень ----------------------------------------------------

    def _run(self, tool: str, args: list[str], timeout: float | None = None):
        try:
            return self.run_host(tool, args, timeout=timeout)
        except Exception:
            return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
