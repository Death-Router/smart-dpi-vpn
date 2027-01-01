#!/usr/bin/env python3
"""vpn-core — VPN-ядро Smart-DPI-VPN (этап B).

Читает события retry-relay, ведёт списки VPN-целей и управляет nft-сетами:
  * learned-домены (TTL 6 ч) и IP-only цели (TTL 1 ч), лимит 40;
  * возврат домена на прямой канал после 3 успешных direct-проб (через zapret);
  * «безнадёжные» домены (TTL 24 ч) — только если туннель жив;
  * ручные списки (manual-domains.txt / manual-ips.txt / manual-hopeless.txt);
  * /var/lib/smart-dpi-vpn/vpn/domains.txt — домены для tunnel-first в relay;
  * /var/lib/smart-dpi-vpn/vpn/hopeless.txt — домены, которые relay не пробует;
  * nft set vpn_learned_ip (IP-only learned + ручные IP), set vpn_endpoints
    (endpoint'ы XRAY/AWG) и nozapret (endpoint'ы исключены из дурения).

Запускается таймером vpn-core.timer (10 с). Источник истины состояния —
SQLite (vpn_core_targets/vpn_core_runtime); state.json — только fallback
до миграции schema v10 и в файловых тестах.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_COMMON_DIR = Path(__file__).resolve().parent.parent / "vpn-common"
if _COMMON_DIR.is_dir() and str(_COMMON_DIR) not in sys.path:
    sys.path.insert(0, str(_COMMON_DIR))
from sdv_host_common import (  # noqa: E402
    atomic_write,
    range_number,
    read_lines,
    read_settings_json,
    state_lock,
)

LOG = logging.getLogger("vpn-core")
SKIP_SUFFIXES = (
    "googlevideo.com", "ggpht.com", "ytimg.com", "gstatic.com",
    "googleusercontent.com", "googleapis.com", "akamaized.net", "akamai.net",
    "akamaihd.net", "network-lc.ru", "yandex-net.ru",
    "rambler.ru", "ad-tech.ru", "ru",
)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class CoreConfig:
    vpn_dir: str = "/var/lib/smart-dpi-vpn/vpn"
    events_file: str = "/run/retry-relay/events.jsonl"
    state_file: str = ""
    db_path: str = ""
    domains_file: str = ""
    hopeless_file: str = ""
    manual_domains_file: str = ""
    manual_ips_file: str = ""
    vless_dir: str = "/var/lib/smart-dpi-vpn/vless"
    awg_endpoint_file: str = "/var/lib/smart-dpi-vpn/endpoint"
    wan_if: str = ""
    split_env: str = "/etc/smart-dpi-vpn/split.env"
    nft_bin: str = "nft"
    nft_table: str = "awg_split"
    zapret_table: str = "zapret2"
    domain_ttl: int = 21600
    ip_ttl: int = 3600
    hopeless_ttl: int = 86400
    ok_n: int = 3
    max_targets: int = 40
    probe_interval: int = 30
    probe_batch: int = 5
    probe_timeout: int = 6
    socks: str = "127.0.0.1:10809"
    health_url: str = "https://www.telegram.org/"
    probe_returns: bool = False  # возврат — по direct_ok от relay; curl-пробы опционально
    # Пороги классификации relay: не учим/не хороним по одному событию.
    # learned — после N подтверждённых tunnel_ok подряд (direct_ok сбрасывает);
    # hopeless — после N both_fail подряд при живом туннеле (direct_ok сбрасывает).
    relay_learn_n: int = 2
    relay_hopeless_n: int = 3
    # L4-детектор (перенесён из vpn-smart): UDP/QUIC 443, pure IP, возврат/hopeless
    l4_enabled: bool = True
    l4_cycle_sec: int = 30
    l4_fail_n: int = 2
    l4_bare_fail_n: int = 5
    l4_ok_n: int = 3
    l4_hopeless_n: int = 3
    l4_probe_timeout: int = 8
    skip_suffixes: tuple[str, ...] = SKIP_SUFFIXES
    # GeoIP-исключения: авто-learned домены/IP, находящиеся в этих странах,
    # не учатся и не попадают в hopeless (список ISO-кодов из настроек).
    skip_countries: tuple[str, ...] = ()
    geoip_update_days: int = 7
    dns_query_log: str = "/var/log/dnsmasq-queries.log"
    settings_file: str = ""
    manual_hopeless_file: str = ""
    legacy_manual_hopeless_file: str = "/etc/amnezia/hopeless.txt"
    dnsmasq_conf: str = "/etc/dnsmasq.conf"
    # 5353 занят avahi-daemon (mDNS) на Ubuntu — берём свободный 5354
    dns_proxy_server: str = "127.0.0.1#5354"
    dns_reload: bool = True
    policy_ctl: str = "/usr/local/sbin/vpn-policy-ctl.sh"

    def __post_init__(self) -> None:
        d = Path(self.vpn_dir)
        if not self.state_file:
            self.state_file = str(d / "state.json")
        if not self.domains_file:
            self.domains_file = str(d / "domains.txt")
        if not self.hopeless_file:
            self.hopeless_file = str(d / "hopeless.txt")
        if not self.manual_domains_file:
            self.manual_domains_file = str(d / "manual-domains.txt")
        if not self.manual_ips_file:
            self.manual_ips_file = str(d / "manual-ips.txt")
        if not self.manual_hopeless_file:
            self.manual_hopeless_file = str(d / "manual-hopeless.txt")
        if not self.settings_file:
            self.settings_file = str(d / "settings.json")

    @classmethod
    def from_env(cls) -> "CoreConfig":
        e = os.environ
        cfg = cls(
            vpn_dir=e.get("VPN_CORE_VPN_DIR", "/var/lib/smart-dpi-vpn/vpn"),
            db_path=e.get("VPN_CORE_DB", "/var/lib/zapret2/zapret2.sqlite3"),
            events_file=e.get("VPN_CORE_EVENTS", "/run/retry-relay/events.jsonl"),
            vless_dir=e.get("VPN_CORE_VLESS_DIR", "/var/lib/smart-dpi-vpn/vless"),
            awg_endpoint_file=e.get("VPN_CORE_AWG_ENDPOINT", "/var/lib/smart-dpi-vpn/endpoint"),
            split_env=e.get("VPN_CORE_SPLIT_ENV", "/etc/smart-dpi-vpn/split.env"),
            nft_bin=e.get("VPN_CORE_NFT_BIN", "nft"),
            wan_if=e.get("VPN_CORE_WAN_IF", ""),
            domain_ttl=_env_int("VPN_CORE_DOMAIN_TTL", 21600),
            ip_ttl=_env_int("VPN_CORE_IP_TTL", 3600),
            hopeless_ttl=_env_int("VPN_CORE_HOPELESS_TTL", 86400),
            ok_n=_env_int("VPN_CORE_OK_N", 3),
            max_targets=_env_int("VPN_CORE_MAX_TARGETS", 40),
            probe_interval=_env_int("VPN_CORE_PROBE_INTERVAL", 30),
            probe_batch=_env_int("VPN_CORE_PROBE_BATCH", 5),
            probe_returns=_env_bool("VPN_CORE_PROBE_RETURNS", False),
            relay_learn_n=_env_int("VPN_CORE_RELAY_LEARN_N", 2),
            relay_hopeless_n=_env_int("VPN_CORE_RELAY_HOPELESS_N", 3),
            l4_enabled=_env_bool("VPN_CORE_L4_ENABLED", True),
            l4_cycle_sec=_env_int("VPN_CORE_L4_CYCLE", 30),
            l4_fail_n=_env_int("VPN_CORE_L4_FAIL_N", 2),
            l4_bare_fail_n=_env_int("VPN_CORE_L4_BARE_FAIL_N", 5),
            l4_ok_n=_env_int("VPN_CORE_L4_OK_N", 3),
            l4_hopeless_n=_env_int("VPN_CORE_L4_HOPELESS_N", 3),
            dns_query_log=e.get("VPN_CORE_DNS_QUERY_LOG", "/var/log/dnsmasq-queries.log"),
            socks=e.get("VPN_CORE_SOCKS", "127.0.0.1:10809"),
            health_url=e.get("VPN_CORE_HEALTH_URL", "https://www.telegram.org/"),
            settings_file=e.get("VPN_CORE_SETTINGS", ""),
            manual_hopeless_file=e.get("VPN_CORE_MANUAL_HOPELESS", ""),
            legacy_manual_hopeless_file=e.get(
                "VPN_CORE_LEGACY_MANUAL_HOPELESS", "/etc/amnezia/hopeless.txt"
            ),
            dnsmasq_conf=e.get("VPN_CORE_DNSMASQ_CONF", "/etc/dnsmasq.conf"),
            dns_reload=_env_bool("VPN_CORE_DNS_RELOAD", True),
            policy_ctl=e.get("VPN_CORE_POLICY_CTL", "/usr/local/sbin/vpn-policy-ctl.sh"),
        )
        if not cfg.wan_if:
            try:
                for line in Path(cfg.split_env).read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("WAN_IF="):
                        cfg.wan_if = line.split("=", 1)[1].strip().strip('"')
            except OSError:
                pass
        return cfg


_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)


def is_valid_domain(value: str | None) -> bool:
    return bool(value and _DOMAIN_RE.match(value))


def norm_domain(value: str) -> str:
    d = (value or "").strip().strip(".").lower()
    return d if is_valid_domain(d) else ""


def is_ignored(domain: str, suffixes: Iterable[str] = SKIP_SUFFIXES) -> bool:
    d = norm_domain(domain)
    if not d:
        return False
    return any(d == s or d.endswith("." + s) for s in suffixes)


class VpnCore:
    def __init__(self, cfg: CoreConfig) -> None:
        self.cfg = cfg
        self.state = self._load_state()
        self.notes: list[str] = []
        self._geo_cache: tuple[tuple[str, ...], list] | None = None

    # --- состояние ------------------------------------------------------

    def _defaults(self) -> dict[str, Any]:
        return {
            "version": 1, "events_offset": 0, "learned": {}, "learned_ips": {},
            "hopeless": {}, "endpoints_added": [], "last_run": 0,
            "l4": {"cand": {}, "last_cycle": 0},
            "pending_learn": {}, "pending_hopeless": {},
        }

    def _normalize_state(self, raw: Any) -> dict:
        state = self._defaults()
        if isinstance(raw, dict):
            state.update(raw)
        for key in ("learned", "learned_ips", "hopeless", "pending_learn", "pending_hopeless"):
            if not isinstance(state.get(key), dict):
                state[key] = {}
        if not isinstance(state.get("l4"), dict):
            state["l4"] = {"cand": {}, "last_cycle": 0}
        state["l4"].setdefault("cand", {})
        state["l4"].setdefault("last_cycle", 0)
        if not isinstance(state.get("endpoints_added"), list):
            state["endpoints_added"] = []
        return state

    def _db_connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.cfg.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        return conn

    def _db_status(self) -> str:
        """ready | absent | error.

        absent — БД ещё не мигрирована/не создана (можно файловый fallback);
        error — БД есть, но временно недоступна: fallback на state.json запрещён,
        иначе ядро разойдётся с SQLite.
        """
        if not self.cfg.db_path or not Path(self.cfg.db_path).is_file():
            return "absent"
        try:
            conn = self._db_connect()
        except sqlite3.Error:
            return "error"
        try:
            names = {
                str(row["name"])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name IN ('vpn_core_targets', 'vpn_core_runtime')"
                )
            }
            if len(names) < 2:
                return "absent"
            row = conn.execute(
                "SELECT value_json FROM vpn_core_runtime WHERE key = 'storage'"
            ).fetchone()
            if row is None:
                return "absent"
            try:
                marker = json.loads(str(row["value_json"]))
            except (ValueError, TypeError):
                return "error"
            return "ready" if marker == "sqlite" else "absent"
        except sqlite3.Error:
            return "error"
        finally:
            conn.close()

    def _db_ready(self) -> bool:
        return self._db_status() == "ready"

    def _load_state_from_db(self) -> dict:
        conn = self._db_connect()
        try:
            data: dict[str, Any] = {}
            for row in conn.execute("SELECT key, value_json FROM vpn_core_runtime"):
                key = str(row["key"])
                if key == "storage":
                    continue
                try:
                    data[key] = json.loads(str(row["value_json"]))
                except (ValueError, TypeError):
                    continue
            learned: dict[str, dict[str, Any]] = {}
            learned_ips: dict[str, dict[str, Any]] = {}
            hopeless: dict[str, int] = {}
            for row in conn.execute(
                "SELECT kind, value, ts, oks, last_probe, source, vf, ips_json, expires_at "
                "FROM vpn_core_targets"
            ):
                kind = str(row["kind"])
                value = str(row["value"])
                if kind == "learned_domain":
                    entry: dict[str, Any] = {
                        "ts": int(row["ts"] or 0),
                        "oks": int(row["oks"] or 0),
                        "last_probe": int(row["last_probe"] or 0),
                    }
                    if row["source"]:
                        entry["source"] = str(row["source"])
                    if int(row["vf"] or 0):
                        entry["vf"] = int(row["vf"])
                    try:
                        ips = json.loads(str(row["ips_json"] or "[]"))
                    except ValueError:
                        ips = []
                    if isinstance(ips, list) and ips:
                        entry["ips"] = ips
                    learned[value] = entry
                elif kind == "learned_ip":
                    entry = {"ts": int(row["ts"] or 0), "oks": int(row["oks"] or 0)}
                    if row["source"]:
                        entry["source"] = str(row["source"])
                    learned_ips[value] = entry
                elif kind == "hopeless":
                    hopeless[value] = int(row["expires_at"] or 0)
            data["learned"] = learned
            data["learned_ips"] = learned_ips
            data["hopeless"] = hopeless
            return self._normalize_state(data)
        finally:
            conn.close()

    def _load_state(self) -> dict:
        status = self._db_status()
        if status in ("ready", "error"):
            self.storage = "sqlite"
        if status == "ready":
            return self._load_state_from_db()
        if status == "error":
            raise RuntimeError("SQLite state недоступно — файловый fallback запрещён")
        self.storage = "file"
        try:
            data = json.loads(Path(self.cfg.state_file).read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return self._normalize_state(data)
        except (OSError, ValueError):
            pass
        return self._normalize_state({})

    def _save_state_db(self) -> None:
        conn = self._db_connect()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        def _num(value: Any) -> int:
            try:
                return int(value)
            except (TypeError, ValueError):
                return 0

        def _text(value: Any) -> str:
            return str(value or "")

        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM vpn_core_targets")
            sql = (
                "INSERT INTO vpn_core_targets"
                "(kind, value, ts, oks, last_probe, source, vf, ips_json, expires_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            )
            for value, raw in (self.state.get("learned") or {}).items():
                entry = raw if isinstance(raw, dict) else {}
                ips = entry.get("ips")
                conn.execute(sql, (
                    "learned_domain", str(value),
                    _num(entry.get("ts")), _num(entry.get("oks")),
                    _num(entry.get("last_probe")), _text(entry.get("source")),
                    _num(entry.get("vf")),
                    json.dumps(ips if isinstance(ips, list) else [], ensure_ascii=False),
                    0, now,
                ))
            for value, raw in (self.state.get("learned_ips") or {}).items():
                entry = raw if isinstance(raw, dict) else {}
                conn.execute(sql, (
                    "learned_ip", str(value),
                    _num(entry.get("ts")), _num(entry.get("oks")), 0,
                    _text(entry.get("source")), 0, "[]", 0, now,
                ))
            for value, raw in (self.state.get("hopeless") or {}).items():
                conn.execute(sql, (
                    "hopeless", str(value), 0, 0, 0, "", 0, "[]", _num(raw), now,
                ))
            conn.execute("DELETE FROM vpn_core_runtime")
            for key, value in self.state.items():
                if key in ("learned", "learned_ips", "hopeless", "storage"):
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO vpn_core_runtime(key, value_json, updated_at)"
                    " VALUES (?, ?, ?)",
                    (str(key), json.dumps(value, ensure_ascii=False, sort_keys=True), now),
                )
            conn.execute(
                "INSERT OR REPLACE INTO vpn_core_runtime(key, value_json, updated_at)"
                " VALUES ('storage', ?, ?)",
                (json.dumps("sqlite"), now),
            )
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def save_state(self) -> None:
        if getattr(self, "storage", "file") == "sqlite":
            self._save_state_db()
            return
        text = json.dumps(self.state, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        atomic_write(self.cfg.state_file, text)

    # --- события relay --------------------------------------------------

    def read_events(self) -> list[dict]:
        try:
            raw = Path(self.cfg.events_file).read_bytes()
        except OSError:
            return []
        offset = int(self.state.get("events_offset", 0) or 0)
        if offset < 0 or offset > len(raw):
            offset = 0  # файл пересоздан/ротирован
        events: list[dict] = []
        consumed = 0
        for line in raw[offset:].splitlines(keepends=True):
            if not line.endswith(b"\n"):
                break  # недописанная строка — в следующий цикл
            consumed += len(line)
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                rec = json.loads(text)
            except ValueError:
                continue
            if isinstance(rec, dict):
                events.append(rec)
        self.state["events_offset"] = offset + consumed
        return events

    # --- GeoIP-исключения: RU/BY/KZ и т.п. не учим и не гоним через VPN ---

    def _geo_dir(self) -> Path:
        return Path(self.cfg.vpn_dir) / "geo"

    def geo_status(self) -> dict:
        try:
            data = json.loads((self._geo_dir() / "status.json").read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {"enabled": bool(self.cfg.skip_countries), "codes": list(self.cfg.skip_countries),
                "countries": {}, "total_networks": 0, "updated_at": None}

    def geo_sync(self, force: bool = False) -> dict:
        """Скачать/обновить country CIDR-зоны (ipdeny.com) для skip_countries."""
        codes = [c for c in (self.cfg.skip_countries or ()) if isinstance(c, str) and len(c) == 2 and c.isalpha()]
        codes = list(dict.fromkeys(c.lower() for c in codes))[:50]
        gdir = self._geo_dir()
        status_path = gdir / "status.json"
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
            if not isinstance(status, dict):
                status = {}
        except (OSError, ValueError):
            status = {}
        countries_raw = status.get("countries")
        countries: dict[str, Any] = countries_raw if isinstance(countries_raw, dict) else {}
        max_age = max(1, int(self.cfg.geoip_update_days or 7)) * 86400
        now_i = int(time.time())
        for cc in codes:
            fp = gdir / f"{cc}.zone"
            try:
                age = now_i - fp.stat().st_mtime
            except OSError:
                age = 10 ** 12
            if not force and age <= max_age and fp.exists():
                continue
            prev_raw = countries.get(cc)
            prev: dict[str, Any] = prev_raw if isinstance(prev_raw, dict) else {}
            if not force and age > max_age and prev.get("error") and now_i - int(prev.get("attempted_at") or 0) < 3600:
                continue
            try:
                gdir.mkdir(parents=True, exist_ok=True)
                url = f"https://www.ipdeny.com/ipblocks/data/aggregated/{cc}-aggregated.zone"
                req = urllib.request.Request(url, headers={"User-Agent": "smart-dpi-vpn/1.0"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                nets: list[str] = []
                for line in raw.splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    try:
                        nets.append(str(ipaddress.ip_network(line, strict=False)))
                    except ValueError:
                        continue
                if not nets:
                    raise ValueError("пустой список сетей")
                tmpz = fp.with_name(fp.name + ".tmp")
                tmpz.write_text("\n".join(nets) + "\n", encoding="utf-8")
                os.replace(tmpz, fp)
                countries[cc] = {"networks": len(nets), "updated_at": now_i, "attempted_at": now_i, "error": None}
                self.notes.append(f"GeoIP: {cc.upper()} — {len(nets)} сетей")
            except Exception as exc:  # noqa: BLE001 - сеть/источник могут быть недоступны
                prev_raw = countries.get(cc)
                prev_err: dict[str, Any] = prev_raw if isinstance(prev_raw, dict) else {}
                countries[cc] = {
                    "networks": int(prev_err.get("networks") or 0),
                    "updated_at": prev_err.get("updated_at"),
                    "attempted_at": now_i,
                    "error": str(exc)[:200],
                }
                self.notes.append(f"GeoIP: не удалось обновить {cc}: {str(exc)[:120]}")
        status = {
            "enabled": bool(codes), "codes": codes, "countries": countries,
            "total_networks": sum(int(v.get("networks") or 0) for v in countries.values() if isinstance(v, dict)),
            "updated_at": now_i,
        }
        try:
            gdir.mkdir(parents=True, exist_ok=True)
            tmp = gdir / "status.json.tmp"
            tmp.write_text(json.dumps(status, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, status_path)
        except OSError:
            pass
        self._geo_cache = None
        return status

    def _geo_nets(self) -> list:
        codes = tuple(c for c in (self.cfg.skip_countries or ()) if isinstance(c, str))
        cache = getattr(self, "_geo_cache", None)
        if isinstance(cache, tuple) and len(cache) == 2 and cache[0] == codes:
            return cache[1]
        nets: list = []
        for cc in codes:
            try:
                text = (self._geo_dir() / f"{cc}.zone").read_text(encoding="utf-8")
            except OSError:
                continue
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    net = ipaddress.ip_network(line, strict=False)
                except ValueError:
                    continue
                if net.version == 4:
                    nets.append(net)
        self._geo_cache = (codes, nets)
        return nets

    def geo_excluded(self, ip: str) -> bool:
        """True, если IPv4 входит в GeoIP-исключения (RU/BY/KZ/...)."""
        if not ip:
            return False
        try:
            obj = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if obj.version != 4:
            return False
        return any(obj in net for net in self._geo_nets())

    def process_events(self, events: list[dict], now: int, tunnel_healthy: bool) -> None:
        learned = self.state["learned"]
        learned_ips = self.state["learned_ips"]
        hopeless = self.state["hopeless"]
        pending_learn = self.state.setdefault("pending_learn", {})
        pending_hopeless = self.state.setdefault("pending_hopeless", {})
        # чистим мусорные/невалидные ключи, оставшиеся от старых версий
        for store in (learned, hopeless):
            for key in list(store):
                if not is_valid_domain(key):
                    store.pop(key, None)
        for store in (pending_learn, pending_hopeless):
            for key in list(store):
                if is_valid_domain(key):
                    continue
                try:
                    ipaddress.ip_address(key)
                except ValueError:
                    store.pop(key, None)
        # старые «кандидаты» не копим
        for store in (pending_learn, pending_hopeless):
            for key in list(store):
                if now - int((store.get(key) or {}).get("ts", 0)) > 3600:
                    store.pop(key, None)
        learn_n = max(1, int(self.cfg.relay_learn_n or 1))
        hopeless_n = max(1, int(self.cfg.relay_hopeless_n or 1))
        new_fail: list[str] = []
        for ev in events:
            name = ev.get("event")
            domain = norm_domain(str(ev.get("domain") or ""))
            dst = str(ev.get("dst") or "")
            ip = dst.rsplit(":", 1)[0] if ":" in dst else dst
            try:
                ipaddress.ip_address(ip)
            except ValueError:
                ip = ""
            # geo-исключение (по IP dst) и skip_suffixes (по домену) — разные
            # причины; обе запрещают и learn, и hopeless, но чистят свои записи.
            geo_skip = bool(ip and self.geo_excluded(ip))
            domain_skip = bool(domain and is_ignored(domain, self.cfg.skip_suffixes))
            skip = geo_skip or domain_skip
            if name in ("tunnel_ok", "tunnel_first_ok"):
                if skip:
                    # исключённые из VPN не учим; уже выученное/похороненное снимаем
                    pending_learn.pop(domain or ip, None)
                    pending_hopeless.pop(domain or ip, None)
                    if domain:
                        learned.pop(domain, None)
                        hopeless.pop(domain, None)
                    if geo_skip and ip:
                        learned_ips.pop(ip, None)
                    continue
                if domain and domain not in learned:
                    # учим только после learn_n подтверждённых успехов через
                    # туннель; direct_ok ниже сбрасывает кандидата
                    pend = pending_learn.get(domain) or {"n": 0, "ts": now}
                    pend["n"] = int(pend.get("n", 0)) + 1
                    pend["ts"] = now
                    pending_learn[domain] = pend
                    if pend["n"] >= learn_n:
                        learned[domain] = {"ts": now, "oks": 0, "last_probe": now}
                        pending_learn.pop(domain, None)
                elif domain:
                    entry = learned[domain]
                    entry["ts"] = now
                elif ip and ip not in learned_ips:
                    pend = pending_learn.get(ip) or {"n": 0, "ts": now}
                    pend["n"] = int(pend.get("n", 0)) + 1
                    pend["ts"] = now
                    pending_learn[ip] = pend
                    if pend["n"] >= learn_n:
                        learned_ips[ip] = {"ts": now, "oks": 0}
                        pending_learn.pop(ip, None)
                elif ip:
                    entry = learned_ips[ip]
                    entry["ts"] = now
                if domain:
                    hopeless.pop(domain, None)
                    pending_hopeless.pop(domain, None)
                elif ip:
                    hopeless.pop(ip, None)
                    pending_hopeless.pop(ip, None)
            elif name == "both_fail":
                if not domain:
                    continue
                if skip:
                    # geo/skip-домены не хороним и не копим как кандидатов
                    pending_learn.pop(domain, None)
                    pending_hopeless.pop(domain, None)
                    learned.pop(domain, None)
                    hopeless.pop(domain, None)
                else:
                    new_fail.append(domain)
            elif name == "direct_ok":
                # сайт открылся напрямую: сбрасываем кандидатов в learned/hopeless
                if domain:
                    pending_learn.pop(domain, None)
                    pending_hopeless.pop(domain, None)
                if ip:
                    pending_learn.pop(ip, None)
                    pending_hopeless.pop(ip, None)
                if domain and domain in learned:
                    learned[domain]["oks"] = int(learned[domain].get("oks", 0)) + 1
                    if learned[domain]["oks"] >= self.cfg.ok_n:
                        learned.pop(domain, None)
                elif ip and ip in learned_ips:
                    learned_ips[ip]["oks"] = int(learned_ips[ip].get("oks", 0)) + 1
                    if learned_ips[ip]["oks"] >= self.cfg.ok_n:
                        learned_ips.pop(ip, None)
            elif name == "fallback_direct_ok":
                if domain:
                    pending_learn.pop(domain, None)
                    pending_hopeless.pop(domain, None)
                if ip:
                    pending_learn.pop(ip, None)
                    pending_hopeless.pop(ip, None)
        if new_fail and tunnel_healthy:
            for domain in new_fail:
                pend = pending_hopeless.get(domain) or {"n": 0, "ts": now}
                pend["n"] = int(pend.get("n", 0)) + 1
                pend["ts"] = now
                pending_hopeless[domain] = pend
                pending_learn.pop(domain, None)
                if pend["n"] >= hopeless_n:
                    hopeless[domain] = now + self.cfg.hopeless_ttl
                    # «безнадёжный» не может одновременно быть VPN-целью:
                    # иначе relay закрывал бы соединение по hopeless_skip,
                    # хотя домен всё ещё в domains.txt (tunnel-first)
                    learned.pop(domain, None)
                    pending_hopeless.pop(domain, None)
        elif new_fail:
            self.notes.append(f"both_fail без пометки hopeless (туннель нездоров): {len(new_fail)}")

    # --- TTL / возврат --------------------------------------------------

    def probe_direct(self, domain: str) -> bool | None:
        if not self.cfg.wan_if:
            return None
        cmd = ["curl", "-s", "-o", "/dev/null", "-m", str(self.cfg.probe_timeout),
               "--interface", self.cfg.wan_if, f"https://{domain}/"]
        try:
            return subprocess.run(cmd, timeout=self.cfg.probe_timeout + 3,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return None

    def probe_tunnel(self) -> bool:
        if not self.cfg.socks:
            return False
        cmd = ["curl", "-s", "-o", "/dev/null", "-m", "6",
               "--socks5-hostname", self.cfg.socks, self.cfg.health_url]
        try:
            return subprocess.run(cmd, timeout=9, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    # --- L4-детектор (перенесён из vpn-smart): UDP/QUIC 443 + pure IP --------

    @staticmethod
    def _is_private_ip(ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return True
        return bool(addr.is_private or addr.is_loopback or addr.is_link_local
                    or addr.is_multicast or addr.is_reserved)

    def l4_sample_ips(self) -> list[str]:
        """dst IP из conntrack: UDP 443 в состоянии UNREPLIED."""
        try:
            out = subprocess.run(["conntrack", "-L", "-p", "udp"], capture_output=True,
                                 text=True, timeout=10, errors="replace").stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
        ips: set[str] = set()
        for line in out.splitlines():
            if "UNREPLIED" not in line:
                continue
            m_dst = re.search(r"dst=(\d+\.\d+\.\d+\.\d+)", line)
            m_port = re.search(r"dport=(\d+)", line)
            if not m_dst or not m_port or int(m_port.group(1)) != 443:
                continue
            ip = m_dst.group(1)
            if not self._is_private_ip(ip):
                ips.add(ip)
        return sorted(ips)

    def l4_dns_map(self) -> dict[str, str]:
        """ip → домен из журнала DNS-запросов dnsmasq (файл, затем journal)."""
        out = ""
        try:
            size = os.path.getsize(self.cfg.dns_query_log)
            with open(self.cfg.dns_query_log, "rb") as fh:
                fh.seek(max(0, size - 512 * 1024))
                out = fh.read().decode("utf-8", errors="replace")
        except OSError:
            out = ""
        if not out:
            try:
                out = subprocess.run(
                    ["journalctl", "-u", "dnsmasq", "--since", "-15 min", "--no-pager"],
                    capture_output=True, text=True, timeout=15, errors="replace",
                ).stdout
            except (OSError, subprocess.TimeoutExpired):
                return {}
        mapping: dict[str, str] = {}
        for line in out.splitlines():
            m = re.search(r"(\S+)\s+is\s+(\d+\.\d+\.\d+\.\d+)\s*$", line)
            if m:
                domain = norm_domain(m.group(1))
                if domain:
                    mapping[m.group(2)] = domain
        return mapping

    def l4_resolve(self, domain: str) -> list[str]:
        try:
            out = subprocess.run(
                ["dig", "+short", "+time=3", "+tries=1", "@127.0.0.1", domain, "A"],
                capture_output=True, text=True, timeout=8, errors="replace",
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
        ips = []
        for token in out.split():
            if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", token) and not self._is_private_ip(token):
                ips.append(token)
        return sorted(set(ips))

    def l4_probe(self, domain: str) -> tuple[bool, bool]:
        """(direct_ok, vpn_ok): проба через WAN (zapret-путь) и через socks туннеля."""
        timeout = max(1, int(self.cfg.l4_probe_timeout))

        def run(cmd: list[str]) -> bool:
            try:
                return subprocess.run(cmd, timeout=timeout + 2, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False

        direct_cmd = ["curl", "-s", "-o", "/dev/null", "-m", str(timeout)]
        if self.cfg.wan_if:
            direct_cmd += ["--interface", self.cfg.wan_if]
        direct_cmd.append(f"https://{domain}/")
        direct_ok = run(direct_cmd)
        vpn_ok = False
        if self.cfg.socks:
            vpn_ok = run(["curl", "-s", "-o", "/dev/null", "-m", str(timeout),
                          "--socks5-hostname", self.cfg.socks, f"https://{domain}/"])
        return direct_ok, vpn_ok

    def _l4_remove_domain(self, domain: str) -> None:
        entry = self.state["learned"].pop(domain, None)
        if not entry:
            return
        for ip in entry.get("ips") or []:
            ip_entry = self.state["learned_ips"].get(ip)
            if isinstance(ip_entry, dict) and ip_entry.get("source") == "l4":
                self.state["learned_ips"].pop(ip, None)

    def l4_cycle(self, now: int) -> None:
        """Перенесённый L4-детектор: UDP/QUIC 443 без ответа → кандидаты →
        пробы direct/VPN → learned (домен + IP) или pure IP; возврат ×3 и
        hopeless ×3; цикл 30 с (как у vpn-smart)."""
        if not self.cfg.l4_enabled:
            return
        l4 = self.state.get("l4")
        if not isinstance(l4, dict):
            l4 = {"cand": {}, "last_cycle": 0}
            self.state["l4"] = l4
        if now - int(l4.get("last_cycle") or 0) < self.cfg.l4_cycle_sec:
            return
        l4["last_cycle"] = now
        sample = set(self.l4_sample_ips())
        endpoints = set(self.collect_endpoints(now))
        cand: dict[str, int] = {
            ip: int(c) for ip, c in (l4.get("cand") or {}).items() if ip in sample
        }
        for ip in sample:
            if ip in endpoints:
                continue
            cand[ip] = cand.get(ip, 0) + 1
        l4["cand"] = cand
        if not cand:
            self._l4_return_probes(now, set())
            return
        dnsmap = self.l4_dns_map()
        pending: dict[str, list[str]] = {}
        for ip, count in list(cand.items()):
            if self.geo_excluded(ip):
                cand.pop(ip, None)
                continue
            domain = dnsmap.get(ip)
            if domain:
                if is_ignored(domain, self.cfg.skip_suffixes) or domain in self.state["hopeless"]:
                    cand.pop(ip, None)
                    continue
                if domain in self.state["learned"]:
                    cand.pop(ip, None)
                    continue
                if count < self.cfg.l4_fail_n:
                    continue
                pending.setdefault(domain, []).append(ip)
            else:
                if count < self.cfg.l4_bare_fail_n:
                    continue
                if ip in self.state["learned_ips"]:
                    cand.pop(ip, None)
                    continue
                self.state["learned_ips"][ip] = {"ts": now, "source": "l4"}
                cand.pop(ip, None)
                self.notes.append(
                    f"L4: {ip} — UDP/QUIC 443 без ответа {count} циклов → IP в VPN (TTL {self.cfg.ip_ttl}с)"
                )
        added: set[str] = set()
        for domain, ips in pending.items():
            direct_ok, vpn_ok = self.l4_probe(domain)
            if direct_ok:
                for ip in ips:
                    cand.pop(ip, None)
                continue
            if vpn_ok:
                resolved = self.l4_resolve(domain) or sorted(ips)
                resolved = [x for x in resolved if not self.geo_excluded(x)]
                if not resolved:
                    for ip in ips:
                        cand.pop(ip, None)
                    continue
                self.state["learned"][domain] = {
                    "ts": now, "oks": 0, "last_probe": now,
                    "source": "l4", "ips": resolved,
                }
                for ip in resolved:
                    self.state["learned_ips"][ip] = {"ts": now, "source": "l4"}
                for ip in ips:
                    cand.pop(ip, None)
                added.add(domain)
                self.notes.append(
                    f"L4: {domain} — UDP/QUIC без ответа напрямую, через VPN доступен → VPN"
                )
            else:
                self.state["hopeless"][domain] = now + self.cfg.hopeless_ttl
                for ip in ips:
                    cand.pop(ip, None)
                self.notes.append(
                    f"L4: {domain} — недоступен ни напрямую, ни через VPN → безнадёжные"
                )
        l4["cand"] = cand
        self._l4_return_probes(now, added)

    def _l4_return_probes(self, now: int, skip: set[str]) -> None:
        """Возврат/безнадёжные для L4-доменов: пробы direct+VPN раз в цикл."""
        for domain in list(self.state["learned"]):
            if domain in skip:
                continue
            entry = self.state["learned"].get(domain)
            if not isinstance(entry, dict) or entry.get("source") != "l4":
                continue
            direct_ok, vpn_ok = self.l4_probe(domain)
            entry["oks"] = int(entry.get("oks", 0)) + 1 if direct_ok else 0
            entry["vf"] = 0 if vpn_ok else int(entry.get("vf", 0)) + 1
            if entry["oks"] >= self.cfg.l4_ok_n:
                self._l4_remove_domain(domain)
                self.notes.append(
                    f"L4: {domain} снова доступен напрямую {self.cfg.l4_ok_n}x — возврат в zapret"
                )
            elif entry["vf"] >= self.cfg.l4_hopeless_n:
                self._l4_remove_domain(domain)
                self.state["hopeless"][domain] = now + self.cfg.hopeless_ttl
                self.notes.append(
                    f"L4: {domain} перестал работать через VPN {self.cfg.l4_hopeless_n}x → безнадёжные"
                )

    def purge_and_probe(self, now: int) -> None:
        learned = self.state["learned"]
        learned_ips = self.state["learned_ips"]
        hopeless = self.state["hopeless"]
        for ip in list(learned_ips):
            if self.geo_excluded(ip):
                learned_ips.pop(ip, None)
        for d in list(learned):
            if now - int(learned[d].get("ts", now)) > self.cfg.domain_ttl:
                learned.pop(d, None)
                self.notes.append(f"TTL: снят домен {d}")
        for ip in list(learned_ips):
            if now - int(learned_ips[ip].get("ts", now)) > self.cfg.ip_ttl:
                learned_ips.pop(ip, None)
                self.notes.append(f"TTL: снят IP {ip}")
        for d in list(hopeless):
            if int(hopeless[d]) <= now:
                hopeless.pop(d, None)
        # лимит целей
        while len(learned) + len(learned_ips) > self.cfg.max_targets:
            cand = [(int(learned[d].get("ts", 0)), "d", d) for d in learned]
            cand += [(int(learned_ips[i].get("ts", 0)), "i", i) for i in learned_ips]
            if not cand:
                break
            _, kind, key = min(cand)
            (learned if kind == "d" else learned_ips).pop(key, None)
            self.notes.append(f"лимит {self.cfg.max_targets}: вытеснен {key}")
        # возврат: direct-пробы по learned-доменам порциями
        if not self.cfg.probe_returns:
            return
        due = [d for d, e in learned.items()
               if now - int(e.get("last_probe", 0) or 0) >= self.cfg.probe_interval]
        due.sort(key=lambda d: int(learned[d].get("last_probe", 0) or 0))
        for d in due[: self.cfg.probe_batch]:
            res = self.probe_direct(d)
            if res is None:
                break  # пробы недоступны (нет WAN_IF) — не трогаем oks
            e = learned.get(d)
            if e is None:
                continue
            e["last_probe"] = now
            if res:
                e["oks"] = int(e.get("oks", 0)) + 1
                if e["oks"] >= self.cfg.ok_n:
                    learned.pop(d, None)
                    self.notes.append(f"возврат: {d} доступен напрямую {self.cfg.ok_n}x")
            else:
                e["oks"] = 0

    # --- endpoints ------------------------------------------------------

    def collect_endpoints(self, now: int | None = None) -> list[str]:
        ips: set[str] = set()
        hosts: set[str] = set()

        def add(value: Any) -> None:
            value = str(value or "").strip()
            if not value:
                return
            try:
                ips.add(str(ipaddress.ip_address(value)))
                return
            except ValueError:
                pass
            host = value.rstrip(".").lower()
            if host and " " not in host:
                hosts.add(host)

        vdir = Path(self.cfg.vless_dir)
        for name in ("link-meta.json",):
            try:
                data = json.loads((vdir / name).read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    add(data.get("server"))
            except (OSError, ValueError):
                pass
        try:
            ob = json.loads((vdir / "outbound.json").read_text(encoding="utf-8"))
            if isinstance(ob, dict):
                add(ob.get("server"))
                for out in ob.get("outbounds", []) or []:
                    if isinstance(out, dict):
                        add(out.get("server"))
        except (OSError, ValueError):
            pass
        try:
            sub = json.loads((vdir / "subscription.json").read_text(encoding="utf-8"))
            for entry in (sub.get("entries") or []) if isinstance(sub, dict) else []:
                if isinstance(entry, dict):
                    add(entry.get("server"))
        except (OSError, ValueError):
            pass
        try:
            add(Path(self.cfg.awg_endpoint_file).read_text(encoding="utf-8").strip().split()[0])
        except (OSError, IndexError):
            pass

        # Hysteria2/VLESS могут иметь в outbound.json не IP, а домен (eu125.cdn77.icu).
        # Без его A-записей endpoint не попадал в vpn_endpoints/nozapret, и первые
        # пакеты нового подключения забирал nfqws2 — проверка трафика падала.
        # Резолвим с кэшем в state, чтобы не дёргать DNS каждые 10 секунд.
        ts = int(time.time() if now is None else now)
        cache = self.state.get("endpoint_dns")
        if not isinstance(cache, dict):
            cache = {}
        for host in sorted(hosts):
            prev_raw = cache.get(host)
            prev: dict[str, Any] = prev_raw if isinstance(prev_raw, dict) else {}
            targets: list[str] = []
            fresh = int(prev.get("expires") or 0) > ts
            if fresh:
                targets = [str(ip) for ip in (prev.get("ips") or [])]
            else:
                try:
                    infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
                except OSError:
                    infos = []
                for info in infos:
                    try:
                        targets.append(str(ipaddress.ip_address(info[4][0])))
                    except (ValueError, IndexError, TypeError):
                        continue
                targets = sorted(set(targets))
                if not targets and isinstance(prev_raw, dict):
                    # DNS временно не ответил — не теряем ранее известный адрес.
                    targets = [str(ip) for ip in (prev.get("ips") or [])]
                cache[host] = {"ips": targets, "expires": ts + (300 if targets else 30)}
            for ip in targets:
                try:
                    ips.add(str(ipaddress.ip_address(ip)))
                except ValueError:
                    pass
        for host in list(cache):
            if host not in hosts:
                cache.pop(host, None)
        self.state["endpoint_dns"] = cache
        return sorted(ips, key=lambda x: ipaddress.ip_address(x))

    # --- nft ------------------------------------------------------------

    def _run_nft(self, args: list[str], script: str | None = None) -> bool:
        cmd = [self.cfg.nft_bin] + args
        try:
            res = subprocess.run(cmd, input=script, text=True, timeout=15,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return res.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _has_set(self, table: str, name: str) -> bool:
        return self._run_nft(["list", "set", "inet", table, name])

    def sync_nft(self, now: int) -> None:
        cfg = self.cfg
        # 1) IP-only learned + ручные IP
        learned_ips = [ip for ip in self.state["learned_ips"] if not self.geo_excluded(ip)]
        ips = sorted(set(learned_ips) | set(read_lines(cfg.manual_ips_file)))
        valid = []
        for ip in ips:
            try:
                valid.append(str(ipaddress.ip_address(ip)))
            except ValueError:
                pass
        if self._has_set(cfg.nft_table, "vpn_learned_ip"):
            script = "flush set inet %s vpn_learned_ip\n" % cfg.nft_table
            if valid:
                script += "add element inet %s vpn_learned_ip { %s }\n" % (cfg.nft_table, ", ".join(valid))
            if not self._run_nft(["-f", "-"], script):
                self.notes.append("nft: не удалось обновить vpn_learned_ip")
        # 2) endpoints туннелей: set + nozapret
        endpoints = self.collect_endpoints(now)
        if self._has_set(cfg.nft_table, "vpn_endpoints"):
            script = "flush set inet %s vpn_endpoints\n" % cfg.nft_table
            if endpoints:
                script += "add element inet %s vpn_endpoints { %s }\n" % (cfg.nft_table, ", ".join(endpoints))
            self._run_nft(["-f", "-"], script)
        if endpoints and self._has_set(cfg.zapret_table, "nozapret"):
            for ip in endpoints:
                self._run_nft(["add", "element", "inet", cfg.zapret_table, "nozapret", "{", ip, "}"])
        # запомнить endpoint'ы для диагностики
        prev = set(self.state.get("endpoints_added") or [])
        if set(endpoints) != prev:
            self.state["endpoints_added"] = endpoints

    # --- вывод списков --------------------------------------------------

    def _manual_hopeless_lines(self) -> list[str]:
        paths = [self.cfg.manual_hopeless_file]
        legacy = self.cfg.legacy_manual_hopeless_file
        if legacy and legacy != self.cfg.manual_hopeless_file:
            paths.append(legacy)
        for path in paths:
            if not path or not Path(path).exists():
                continue
            return read_lines(path)
        return []

    def write_lists(self, now: int) -> list[str]:
        manual_domains = [norm_domain(x) for x in read_lines(self.cfg.manual_domains_file)]
        learned_domains = [d for d in self.state["learned"] if is_valid_domain(d)]
        domains = sorted(set(learned_domains) | set(d for d in manual_domains if d))
        text = "".join(d + "\n" for d in domains)
        if atomic_write(self.cfg.domains_file, text):
            self.notes.append(f"domains.txt обновлён ({len(domains)})")
        hopeless = sorted(
            {d for d, exp in self.state["hopeless"].items()
             if is_valid_domain(d) and int(exp) > now}
            | {d for d in (norm_domain(x) for x in self._manual_hopeless_lines()) if d}
        )
        if atomic_write(self.cfg.hopeless_file, "".join(d + "\n" for d in hopeless)):
            self.notes.append(f"hopeless.txt обновлён ({len(hopeless)})")
        return domains

    # --- настройки / DNS ------------------------------------------------

    def load_settings(self) -> dict:
        data: dict[str, Any] = {"fail_policy": "closed", "dns_mode": "direct"}
        raw = read_settings_json(self.cfg.settings_file)
        if not raw:
            return data
        if raw.get("fail_policy") in ("closed", "open"):
            data["fail_policy"] = raw["fail_policy"]
        if raw.get("dns_mode") in ("direct", "vpn_for_targets"):
            data["dns_mode"] = raw["dns_mode"]
        for key, lo, hi in (
            ("relay_learn_n", 1, 5),
            ("relay_hopeless_n", 1, 5),
            ("ok_n", 1, 10),
            ("domain_ttl", 600, 604800),
            ("ip_ttl", 300, 86400),
            ("hopeless_ttl", 600, 604800),
            ("max_targets", 5, 500),
            ("l4_cycle_sec", 10, 300),
            ("l4_fail_n", 1, 10),
            ("l4_bare_fail_n", 1, 20),
            ("l4_ok_n", 1, 10),
            ("l4_hopeless_n", 1, 10),
            ("l4_probe_timeout", 1, 30),
            ("probe_batch", 1, 50),
            ("probe_timeout", 1, 30),
        ):
            if key in raw:
                value = range_number(raw[key], lo, hi, integer=True)
                if value is not None:
                    data[key] = value
        for key in ("l4_enabled", "probe_returns"):
            if key in raw:
                val = raw[key]
                if isinstance(val, bool):
                    data[key] = val
                elif isinstance(val, str) and val.strip().lower() in (
                    "1", "true", "yes", "on", "0", "false", "no", "off",
                ):
                    data[key] = val.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(raw.get("health_url"), str) and raw["health_url"].startswith(
            ("http://", "https://")
        ):
            data["health_url"] = raw["health_url"].strip()
        if isinstance(raw.get("skip_suffixes"), list):
            doms = []
            for item in raw["skip_suffixes"]:
                dom = str(item or "").strip().lower().lstrip(".")
                if dom and len(dom) <= 200 and all(c.isalnum() or c in ".-_" for c in dom):
                    doms.append(dom)
            data["skip_suffixes"] = doms[:200]
        if isinstance(raw.get("skip_countries"), list):
            codes: list[str] = []
            for item in raw["skip_countries"]:
                code = str(item or "").strip().lower()
                if len(code) == 2 and code.isalpha() and code not in codes:
                    codes.append(code)
            data["skip_countries"] = codes[:50]
        if "geoip_update_days" in raw:
            days = range_number(raw["geoip_update_days"], 1, 90, integer=True)
            if days is not None:
                data["geoip_update_days"] = days
        return data

    def _dns_block(self, domains: list[str]) -> str:
        if not domains:
            return ""
        lines = ["# >>> vpn-core dns >>>"]
        lines += [f"server=/{d}/{self.cfg.dns_proxy_server}" for d in domains]
        lines.append("# <<< vpn-core dns <<<")
        return "\n".join(lines) + "\n"

    def apply_dns(self, domains: list[str], settings: dict) -> None:
        """Управлять блоком server=/domain/127.0.0.1#5354 в /etc/dnsmasq.conf."""
        conf = Path(self.cfg.dnsmasq_conf)
        try:
            old = conf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        import re
        base = re.sub(r"\n?# >>> vpn-core dns >>>.*?# <<< vpn-core dns <<<\n?", "\n", old, flags=re.S)
        base = base.rstrip("\n") + "\n"
        block = ""
        if settings.get("dns_mode") == "vpn_for_targets" and domains:
            block = "\n" + self._dns_block(domains)
        new = base + block
        if new == old:
            return
        tmp = conf.with_name(conf.name + ".vpncore.tmp")
        try:
            tmp.write_text(new, encoding="utf-8")
            os.replace(tmp, conf)
        except OSError:
            self.notes.append("dnsmasq: не удалось записать конфиг")
            return
        if block:
            self.notes.append(f"dnsmasq: DNS для {len(domains)} VPN-доменов → {self.cfg.dns_proxy_server}")
        else:
            self.notes.append("dnsmasq: блок VPN-доменов убран (dns_mode=direct)")
        if self.cfg.dns_reload:
            for cmd in (["systemctl", "reload", "dnsmasq"], ["systemctl", "restart", "dnsmasq"]):
                try:
                    if subprocess.run(cmd, timeout=10, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL).returncode == 0:
                        break
                except (OSError, subprocess.TimeoutExpired):
                    pass

    # --- цикл -----------------------------------------------------------

    def run(self, now: int | None = None, tunnel_healthy: bool | None = None,
            dry_run: bool = False) -> dict:
        """Цикл ядра под общим файловым замком состояния.

        state перечитывается с диска под замком: пока шёл прошлый цикл или
        пока панель удаляла/очищала записи, state.json мог измениться."""
        with state_lock(self.cfg.state_file):
            self.state = self._load_state()
            return self._run_cycle(now, tunnel_healthy, dry_run)

    def _run_cycle(self, now: int | None = None, tunnel_healthy: bool | None = None,
                   dry_run: bool = False) -> dict:
        now = int(time.time()) if now is None else int(now)
        self.notes = []
        settings = self.load_settings()
        for key in ("relay_learn_n", "relay_hopeless_n", "ok_n",
                    "domain_ttl", "ip_ttl", "hopeless_ttl", "max_targets",
                    "l4_cycle_sec", "l4_fail_n", "l4_bare_fail_n", "l4_ok_n",
                    "l4_hopeless_n", "l4_probe_timeout", "probe_batch", "probe_timeout"):
            if key in settings:
                try:
                    setattr(self.cfg, key, int(settings[key]))
                except (TypeError, ValueError):
                    pass
        for key in ("l4_enabled", "probe_returns"):
            if key in settings:
                setattr(self.cfg, key, bool(settings[key]))
        if "health_url" in settings:
            self.cfg.health_url = str(settings["health_url"])
        if "skip_suffixes" in settings:
            self.cfg.skip_suffixes = tuple(settings["skip_suffixes"])
        if "skip_countries" in settings:
            self.cfg.skip_countries = tuple(settings["skip_countries"])
        if "geoip_update_days" in settings:
            self.cfg.geoip_update_days = int(settings["geoip_update_days"])
        self.geo_sync()
        self._geo_cache = None
        events = self.read_events()
        need_health = any(e.get("event") == "both_fail" and e.get("domain") for e in events)
        if tunnel_healthy is None:
            tunnel_healthy = self.probe_tunnel() if need_health else False
        self.process_events(events, now, tunnel_healthy)
        self.l4_cycle(now)
        self.purge_and_probe(now)
        domains = self.write_lists(now)
        self.apply_dns(domains, settings)
        if not dry_run:
            self.sync_nft(now)
            if self.cfg.policy_ctl and os.path.exists(self.cfg.policy_ctl):
                try:
                    subprocess.run([self.cfg.policy_ctl, "apply"], timeout=15,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        self.state["last_run"] = now
        self.save_state()
        return {
            "events": len(events),
            "learned_domains": len(self.state["learned"]),
            "learned_ips": len(self.state["learned_ips"]),
            "hopeless": len(self.state["hopeless"]),
            "notes": list(self.notes),
        }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="VPN-ядро: списки/события relay/nft-сеты")
    p.add_argument("--dry-run", action="store_true", help="не менять nft (списки пишутся)")
    p.add_argument("--no-probe-returns", action="store_true", help="не делать direct-пробы")
    p.add_argument("--probe-returns", action="store_true", help="включить curl direct-пробы (возврат)")
    p.add_argument("--events", default="")
    p.add_argument("--geo-refresh", action="store_true", help="принудительно обновить GeoIP-базы и выйти")
    p.add_argument("--vpn-dir", default="")
    p.add_argument("--nft-bin", default="")
    p.add_argument("--verbose", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = CoreConfig.from_env()
    if args.events:
        cfg.events_file = args.events
    if args.vpn_dir:
        cfg.vpn_dir = args.vpn_dir
        cfg.state_file = cfg.domains_file = cfg.hopeless_file = ""
        cfg.manual_domains_file = cfg.manual_ips_file = cfg.manual_hopeless_file = ""
        cfg.db_path = ""
        cfg.__post_init__()
    if args.nft_bin:
        cfg.nft_bin = args.nft_bin
    if args.no_probe_returns:
        cfg.probe_returns = False
    if args.probe_returns:
        cfg.probe_returns = True
    core = VpnCore(cfg)
    if args.geo_refresh:
        st = core.geo_sync(force=True)
        print(json.dumps(st, ensure_ascii=False))
        return 0 if all(not (v or {}).get("error") for v in (st.get("countries") or {}).values()) else 1
    res = core.run(dry_run=args.dry_run)
    for note in res["notes"]:
        LOG.info("%s", note)
    LOG.info("итог: events=%s learned=%s ips=%s hopeless=%s",
             res["events"], res["learned_domains"], res["learned_ips"], res["hopeless"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
