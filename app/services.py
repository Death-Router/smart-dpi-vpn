"""Статус служб и инфраструктурных индикаторов smart-dpi-vpn.

Один запрос отдаёт состояние всех служб, которыми управляет проект:
zapret2 (обход DPI), amneziawg / vless-client / vpn-core.timer (Smart VPN),
smart-dns / dnsmasq / systemd-resolved / nftables (сеть и DNS), плюс
производные индикаторы: туннель, nft-таблица, DNS, сама панель.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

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
        "label": "AmneziaWG",
        "group": "Smart VPN",
        "desc": "amneziawg-go, TUN awg0",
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
        "desc": "DNS для LAN (→ resolved)",
        "actions": ("restart",),
    },
    {
        "unit": "systemd-resolved",
        "label": "systemd-resolved",
        "group": "Сеть и DNS",
        "desc": "DNS stub → SmartDNS",
        "actions": ("restart",),
    },
    {
        "unit": "smart-dns",
        "label": "SmartDNS",
        "group": "Сеть и DNS",
        "desc": "DNS-ядро (127.0.0.1:5300)",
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

# Новый вид панели (rows / VPN-ядро) показывает юниты вне старого списка
# групп — управлять ими тоже нужно, иначе «Старт» у Retry-перехвата падает
# с «Служба не под управлением панели».
EXTRA_UNITS: tuple[dict, ...] = (
    {
        "unit": "retry-relay",
        "label": "Retry-перехват",
        "group": "Smart VPN",
        "desc": "прозрачный retry TCP 80/443",
        "actions": ALLOWED_ACTIONS,
    },
    {
        "unit": "vpn-core.timer",
        "label": "VPN-ядро",
        "group": "Smart VPN",
        "desc": "таймер 10 с",
        "actions": ("restart",),
    },
    {
        "unit": "vpn-dns-proxy",
        "label": "VPN DNS-прокси",
        "group": "Smart VPN",
        "desc": "DNS для vpn_for_targets",
        "actions": ALLOWED_ACTIONS,
    },
)

UNITS_BY_NAME = {item["unit"]: item for item in (*UNITS, *EXTRA_UNITS)}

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
    run_host: Callable[..., object]  # control.run_host(tool, args, timeout=None)
    xray_status: Callable[[], dict] | None = None  # XrayManager.indicator
    settings_loader: Callable[[], dict] | None = None
    lists_loader: Callable[[], dict] | None = None

    def _settings(self) -> dict:
        try:
            if self.settings_loader is not None:
                data = self.settings_loader()
            else:
                from app import vpn_settings

                data = vpn_settings.load_settings()
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001 - индикаторы не должны падать
            return {}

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
            "rows": self._main_rows(),
            "vpn_core": self._vpn_core(),
            "bottom_indicators": self._bottom_indicators(),
            "checked_at": _now(),
        }

    def _preset_info(self) -> dict:
        """Активный пресет zapret2 (set/name) для строки статуса."""
        try:
            from app import db_store
            from app.presets import SET_TITLES

            if db_store.enabled():
                active = db_store.get_active()
            else:
                from app.presets import get_active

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
            "speed": info.get("active_speed"),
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

    def _status_for(self, unit: str, label: str, desc: str,
                    actions: tuple[str, ...] = ALLOWED_ACTIONS,
                    group: str = "") -> dict:
        """Статус произвольного юнита (в т.ч. не входящего в UNITS)."""
        return self._unit_status({
            "unit": unit, "label": label, "desc": desc,
            "group": group, "actions": actions,
        })

    # --- новый вид панели: 3 строки, VPN-ядро, нижние индикаторы -----------

    def _read_host_json(self, path: str) -> dict:
        proc = self._run("cat", [path])
        if proc is None or proc.returncode != 0:
            return {}
        try:
            data = json.loads(proc.stdout or "{}")
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _read_host_text(self, path: str) -> str:
        proc = self._run("cat", [path])
        return (proc.stdout or "") if proc is not None and proc.returncode == 0 else ""

    def _retry_info(self) -> dict:
        stats = self._read_host_json("/run/retry-relay/status.json")
        watchdog = self._read_host_json("/run/retry-relay-watchdog/state.json")
        nft = self._run("nft", ["list", "table", "inet", "retry_relay"])
        intercept = bool(nft is not None and nft.returncode == 0)
        return {"stats": stats, "watchdog": watchdog, "intercept": intercept}

    def _main_rows(self) -> list[dict]:
        preset = self._preset_info()
        zap = self._status_for("zapret2", "Zapret2", "DPI-обход (nfqws2)")
        if preset.get("name"):
            zap["desc"] = f"DPI-обход · {preset['name']}"
        zap["preset"] = preset.get("name") or ""

        vless = self._status_for("vless-client", "VPN-туннель",
                                 "VLESS · sing-box, TUN vless0")
        awg = self._status_for("amneziawg", "VPN-туннель",
                               "AmneziaWG · TUN awg0")
        transport = self._transport()
        vpn_row = vless if transport == "vless" else awg
        vpn_row["id"] = "vpn-tunnel"
        vpn_row["label"] = "VPN-туннель"
        vpn_row["transport"] = transport
        vpn_row["desc"] = ("VLESS · sing-box, TUN vless0" if transport == "vless"
                           else "AmneziaWG · TUN awg0")
        vpn_row["alternatives"] = [
            {"id": "vless", "label": "VLESS", "state": vless["state"],
             "state_label": vless["state_label"]},
            {"id": "awg", "label": "AmneziaWG", "state": awg["state"],
             "state_label": awg["state_label"]},
        ]

        retry = self._status_for("retry-relay", "Retry-перехват",
                                 "прозрачный retry TCP 80/443")
        r = self._retry_info()
        st = r["stats"]
        wd = r["watchdog"]
        retry["id"] = "retry-relay"
        retry["label"] = "Retry-перехват"
        retry["intercept"] = r["intercept"]
        retry["stats"] = st
        retry["watchdog"] = wd
        retry["retry_ok"] = int(st.get("tunnel_ok") or 0) + int(st.get("tunnel_first_ok") or 0)
        retry["direct_ok"] = int(st.get("direct_ok") or 0)
        retry["both_fail"] = int(st.get("both_fail") or 0)
        retry["connections"] = int(st.get("connections") or 0)
        if retry["state"] != "active":
            retry["desc"] = "сервис остановлен"
        elif r["intercept"]:
            retry["desc"] = (
                f"перехват вкл · {retry['connections']} соед. · "
                f"retry {retry['retry_ok']} · fail {retry['both_fail']}"
            )
        elif wd.get("auto_off"):
            retry["desc"] = "перехват снят watchdog"
        else:
            retry["desc"] = "перехват выключен"
        return [zap, vpn_row, retry]

    def _vpn_core(self) -> dict:
        transport = self._transport()
        vless = self._status_for("vless-client", "VLESS", "sing-box · TUN vless0")
        awg = self._status_for("amneziawg", "AmneziaWG", "свои конфиги · TUN awg0")
        timer = self._status_for("vpn-core.timer", "VPN-ядро", "таймер 10 с",
                                 actions=("restart",))
        info = self._vless_info()
        geo = ((info.get("flag") or "") + " " + (info.get("country") or "")).strip()
        bits = []
        if info.get("active_name"):
            bits.append(geo + " · " + str(info["active_name"]) if geo else str(info["active_name"]))
        if isinstance(info.get("ping"), (int, float)):
            bits.append(f"{info['ping']} мс")
        if isinstance(info.get("speed"), (int, float)):
            bits.append(f"{info['speed']:g} Мбит/с")
        if info.get("probe_ok") is True:
            bits.append("соединение ок")
        elif info.get("probe_ok") is False:
            bits.append("нет соединения")
        if transport == "vless":
            vless_detail = " · ".join(bits) or "активен"
        else:
            vless_detail = "не используется (активен AmneziaWG)"
        vless.update({"protocol": "vless", "role": "основной",
                      "active": transport == "vless", "detail": vless_detail})
        awg_detail = ("свои конфиги" if transport == "awg"
                      else "свои конфиги · AmneziaWG")
        awg.update({"protocol": "awg", "role": "резерв",
                    "active": transport == "awg", "detail": awg_detail})

        counts: dict[str, int] | None = None
        if self.lists_loader is not None:
            # SQLite — источник истины: при ошибке не подсовываем устаревший
            # state.json, а показываем нули.
            counts = {"learned": 0, "learned_ips": 0, "hopeless": 0}
            try:
                loaded = self.lists_loader() or {}
                raw_counts = loaded.get("counts") if isinstance(loaded, dict) else None
                if isinstance(raw_counts, dict):
                    counts = {
                        "learned": int(raw_counts.get("learned") or 0),
                        "learned_ips": int(raw_counts.get("learned_ips") or 0),
                        "hopeless": int(raw_counts.get("hopeless") or 0),
                    }
            except Exception:  # noqa: BLE001 - индикатор не должен ломать статус
                pass
        if counts is None:
            state = self._read_host_json("/var/lib/smart-dpi-vpn/vpn/state.json")
            learned_raw = state.get("learned")
            learned: dict = learned_raw if isinstance(learned_raw, dict) else {}
            learned_ips_raw = state.get("learned_ips")
            learned_ips: dict = learned_ips_raw if isinstance(learned_ips_raw, dict) else {}
            hopeless_raw = state.get("hopeless")
            hopeless: dict = hopeless_raw if isinstance(hopeless_raw, dict) else {}
            counts = {
                "learned": len(learned),
                "learned_ips": len(learned_ips),
                "hopeless": len(hopeless),
            }
        settings = self._settings()
        policy = self._read_host_json("/var/lib/smart-dpi-vpn/vpn/policy-state.json")
        fail_policy = settings.get("fail_policy")
        if fail_policy not in ("closed", "open"):
            fail_policy = "closed"
        dns_mode = settings.get("dns_mode")
        if dns_mode not in ("direct", "vpn_for_targets"):
            dns_mode = "direct"
        return {
            "timer": timer,
            "protocols": [vless, awg],
            "active": transport,
            "lists": counts,
            "fail_policy": fail_policy,
            "dns_mode": dns_mode,
            "hold": bool(policy.get("hold")),
            "tunnel_healthy": policy.get("healthy"),
        }

    def _wan_indicator(self) -> dict:
        env = self._read_host_text("/etc/smart-dpi-vpn/split.env")
        wan_if = wan_gw = ""
        for line in env.splitlines():
            line = line.strip()
            if line.startswith("WAN_IF="):
                wan_if = line.split("=", 1)[1].strip().strip('"')
            elif line.startswith("WAN_GW="):
                wan_gw = line.split("=", 1)[1].strip().strip('"')
        if not wan_gw and not wan_if:
            return {"key": "wan", "label": "WAN", "ok": None, "detail": "нет данных"}
        # PPPoE/point-to-point: шлюза нет, проверяем доступность через WAN_IF.
        target = wan_gw or "1.1.1.1"
        args = ["-c", "1", "-W", "2"]
        if wan_if:
            args += ["-I", wan_if]
        args.append(target)
        proc = self._run("ping", args)
        ok = bool(proc is not None and proc.returncode == 0)
        if wan_gw:
            detail = f"шлюз {wan_gw} доступен" if ok else f"шлюз {wan_gw} недоступен"
        else:
            detail = (f"WAN {wan_if}: {target} доступен" if ok
                      else f"WAN {wan_if}: {target} недоступен")
        return {
            "key": "wan", "label": "WAN", "ok": ok,
            "detail": detail,
        }

    def _dns_state(self) -> dict:
        """Состояние DNS: активный профиль SmartDNS или legacy resolved/DoT."""
        proc = self._run("systemctl", ["is-active", "smart-dns"])
        smart_active = bool(
            proc is not None
            and proc.returncode == 0
            and (proc.stdout or "").strip() == "active"
        )
        labels = {"udp": "UDP", "tcp": "TCP", "dot": "DoT",
                  "doh": "DoH", "doq": "DoQ", "doh3": "DoH3"}
        encrypted = {"dot", "doh", "doq", "doh3"}
        if smart_active:
            protocol = ""
            name = ""
            from app import db_store
            if db_store.dns_registry_ready():
                active_profile = db_store.dns_active_profile()
                if active_profile:
                    protocol = str(active_profile.get("protocol") or "dot").lower()
                    name = str(active_profile.get("name") or "")
            if protocol:
                label = labels.get(protocol, protocol.upper())
                detail = f"{label} · {name}" if name else label
                ok = protocol in encrypted
            else:
                detail = "SmartDNS активен"
                ok = True
            return {
                "engine": "smartdns", "ok": ok, "protocol": protocol,
                "label": labels.get(protocol, protocol.upper()), "name": name,
                "detail": detail, "encrypted": ok,
            }
        proc = self._run("resolvectl", ["status"])
        text = (proc.stdout or "") if proc is not None else ""
        legacy_dot = "+DNSOverTLS" in text
        return {
            "engine": "resolved", "ok": legacy_dot, "protocol": "dot" if legacy_dot else "",
            "label": "DoT" if legacy_dot else "",
            "detail": "DoT вкл (resolved)" if legacy_dot else "DoT не активен",
            "encrypted": legacy_dot,
        }

    def _bottom_indicators(self) -> list[dict]:
        settings = self._settings()
        dns_mode = settings.get("dns_mode")
        if dns_mode not in ("direct", "vpn_for_targets"):
            dns_mode = "direct"
        dns_state = self._dns_state()
        dns_on = bool(dns_state.get("ok"))
        domains = [x for x in self._read_host_text("/var/lib/smart-dpi-vpn/vpn/domains.txt").splitlines() if x.strip()]
        if dns_mode == "vpn_for_targets":
            dns_detail = dns_state["detail"] + (
                f" · через VPN: {len(domains)} дом." if domains else " · через VPN (список пуст)"
            )
        else:
            dns_detail = dns_state["detail"] + " · напрямую"
        dns_item = {"key": "dns", "label": "DNS", "ok": dns_on, "detail": dns_detail}

        policy = self._read_host_json("/var/lib/smart-dpi-vpn/vpn/policy-state.json")
        fail_policy = settings.get("fail_policy")
        if fail_policy not in ("closed", "open"):
            fail_policy = "closed"
        hold = bool(policy.get("hold"))
        hold_item: dict
        if fail_policy == "open":
            hold_item = {"key": "hold", "label": "Удержание", "ok": None,
                         "detail": "fail-open · трафик не удерживается"}
        elif hold:
            hold_item = {"key": "hold", "label": "Удержание", "ok": False,
                         "detail": "fail-closed · трафик удержан (туннель недоступен)"}
        else:
            hold_item = {"key": "hold", "label": "Удержание", "ok": True,
                         "detail": "fail-closed · удержания нет"}
        return [
            dns_item,
            hold_item,
            self._wan_indicator(),
            {"key": "panel", "label": "Панель", "ok": True, "detail": "отвечает"},
        ]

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
        if self.xray_status is None:
            info = {}
        else:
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
            return {"key": "tunnel", "label": "Туннель AmneziaWG", "ok": False,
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
        return {"key": "tunnel", "label": "Туннель AmneziaWG", "ok": True,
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
        state = self._dns_state()
        return {
            "key": "dot",
            "label": "DNS-over-TLS",
            "ok": bool(state.get("ok")),
            "detail": state.get("detail") or ("включён" if state.get("ok") else "не активен"),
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

    def _run(self, tool: str, args: list[str], timeout: float | None = None) -> Any:
        try:
            return self.run_host(tool, args, timeout=timeout)
        except Exception:
            return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
