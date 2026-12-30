#!/usr/bin/env python3
"""dns-config — реестр DNS-серверов и активный upstream через SmartDNS.

Запускается панелью через run_host от root. Подкоманды:

  status                  — JSON: состояние policy routing, движка SmartDNS и
                            сохранённых DNS-настроек;
  init                    — инициализация при установке/обновлении: выбрать
                            активный профиль, собрать конфиг SmartDNS и
                            переключить systemd-resolved на 127.0.0.1:5300;
  list                    — реестр DNS-серверов (плитки) + состояние движка;
  set PROTOCOL SERVER...  — применить набор серверов без записи в реестр;
  add NAME PROTOCOL SERVER... — добавить профиль (UDP/TCP/DoT/DoH/DoQ/DoH3);
  activate ID             — применить профиль через SmartDNS (с проверкой и
                            откатом при ошибке);
  delete ID               — удалить резервный профиль;
  check ID                — проверить профиль выбранным протоколом.

Активный upstream обслуживает SmartDNS на 127.0.0.1:5300 (UDP+TCP).
dnsmasq остаётся DNS-сервером LAN, systemd-resolved (глобальный DNS)
переключается на SmartDNS, поэтому LAN, хост и Docker используют один
резолвер с выбранным протоколом. Policy routing (ip rule 0x100 и table 100)
после смены DNS проверяется и при необходимости восстанавливается.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import ipaddress
import json
import os
import random
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

SPLIT_ENV = Path(os.getenv("SPLIT_ENV_FILE", "/etc/amnezia/split.env"))
TRANSPORT_FILE = Path(os.getenv("VPN_TRANSPORT_FILE", "/var/lib/amnezia/vpn/transport"))
RESOLV_RUN = Path(os.getenv("RESOLV_RUN_FILE", "/run/systemd/resolve/resolv.conf"))
NETPLAN_DIR = Path(os.getenv("NETPLAN_DIR", "/etc/netplan"))
BACKUP_DIR = Path(os.getenv("DNS_BACKUP_DIR", "/var/backups/amnezia-split"))
VLESS_ROUTE_UP = os.getenv("VLESS_ROUTE_UP", "/usr/local/sbin/vless-route-up.sh")
NETPLAN_BIN = os.getenv("NETPLAN_BIN", "/usr/sbin/netplan")
RESOLVECTL_BIN = os.getenv("RESOLVECTL_BIN", "resolvectl")
IP_BIN = os.getenv("IP_BIN", "ip")
SYSTEMCTL_BIN = os.getenv("SYSTEMCTL_BIN", "systemctl")
# Реестр DNS-серверов хранится в общей SQLite-БД панели (schema v6+).
# SERVERS_FILE оставлен только как источник одноразовой миграции старого JSON.
ZAPRET_DATA_ROOT = Path(os.getenv("ZAPRET_DATA_ROOT", "/var/lib/zapret2"))
DB_PATH = Path(os.getenv("DNS_DB_PATH", os.getenv(
    "ZAPRET_DB_PATH", str(ZAPRET_DATA_ROOT / "zapret2.sqlite3"))))
SERVERS_FILE = Path(os.getenv("DNS_SERVERS_FILE", "/var/lib/amnezia/vpn/dns-servers.json"))
DNS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS dns_servers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    protocol TEXT NOT NULL,
    servers_json TEXT NOT NULL,
    host_ip TEXT NOT NULL DEFAULT '',
    pins_json TEXT NOT NULL DEFAULT '[]',
    dnssec INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL DEFAULT 0,
    last_check_json TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

SMARTDNS_BIN = Path(os.getenv("SMARTDNS_BIN", "/opt/smartdns/smartdns"))
SMARTDNS_CONF = Path(os.getenv("SMARTDNS_CONF", "/etc/smart-dns/smartdns.conf"))
SMARTDNS_DROPIN = Path(
    os.getenv("SMARTDNS_DROPIN", "/etc/systemd/resolved.conf.d/90-smart-dns.conf")
)
SMARTDNS_SERVICE = os.getenv("SMARTDNS_SERVICE", "smart-dns")
SMARTDNS_LISTEN_HOST = os.getenv("SMARTDNS_LISTEN_HOST", "127.0.0.1")
SMARTDNS_LISTEN_PORT = int(os.getenv("SMARTDNS_LISTEN_PORT", "5300"))
SMARTDNS_READY_TIMEOUT = float(os.getenv("SMARTDNS_READY_TIMEOUT", "10"))
SMARTDNS_BOOTSTRAP = ("1.1.1.1", "8.8.8.8")
PROBE_TIMEOUT = float(os.getenv("DNS_PROBE_TIMEOUT", "7"))

MAX_SERVERS = 4

PROTOCOL_ALIASES = {
    "udp": "udp",
    "tcp": "tcp",
    "dot": "dot",
    "tls": "dot",
    "doh": "doh",
    "https": "doh",
    "doq": "doq",
    "quic": "doq",
    "doh3": "doh3",
    "http3": "doh3",
    "h3": "doh3",
}
PROTOCOL_ORDER = ("udp", "tcp", "dot", "doh", "doq", "doh3")
PROTOCOL_LABELS = {
    "udp": "UDP",
    "tcp": "TCP",
    "dot": "DoT",
    "doh": "DoH",
    "doq": "DoQ",
    "doh3": "DoH3",
}
DEFAULT_PORTS = {"udp": 53, "tcp": 53, "dot": 853, "doq": 853, "doh": 443, "doh3": 443}

DEFAULT_PROFILES = (
    ("Яндекс DNS", ["77.88.8.8", "77.88.8.1"]),
    ("Cloudflare DNS", ["1.1.1.1", "1.0.0.1"]),
    ("Google DNS", ["8.8.8.8", "8.8.4.4"]),
    ("Quad9", ["9.9.9.9", "149.112.112.112"]),
)
KNOWN_NAMES = {
    "77.88.8.8": "Яндекс DNS",
    "1.1.1.1": "Cloudflare DNS",
    "8.8.8.8": "Google DNS",
    "9.9.9.9": "Quad9",
    "208.67.222.222": "OpenDNS",
    "dns.google": "Google DNS",
    "cloudflare-dns.com": "Cloudflare DNS",
    "mozilla.cloudflare-dns.com": "Cloudflare DNS",
    "dns.quad9.net": "Quad9",
    "dns.adguard-dns.com": "AdGuard DNS",
    "dns.yandex.com": "Яндекс DNS",
    "common.dot.dns.yandex.net": "Яндекс DNS",
}

_HOST_RE = re.compile(
    r"^(?=.{1,253}$)"
    r"([A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?)"
    r"(\.([A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?))*\.?$"
)


class DnsConfigError(RuntimeError):
    """Ошибка валидации или применения DNS-настроек."""


def _run(cmd: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(cmd, 1, "", str(exc))


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


# --- протоколы и валидация адресов -----------------------------------------

def normalize_protocol(value: str | None) -> str:
    proto = PROTOCOL_ALIASES.get(str(value or "").strip().lower())
    if not proto:
        raise DnsConfigError(
            "неизвестный протокол DNS: "
            f"{value!r} (допустимо: {', '.join(PROTOCOL_ORDER)})"
        )
    return proto


def _validate_ip(text: str) -> str:
    try:
        addr = ipaddress.ip_address(text)
    except ValueError as exc:
        raise DnsConfigError(f"некорректный IP-адрес DNS: {text}") from exc
    if addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_link_local:
        raise DnsConfigError(
            f"недопустимый DNS-адрес (loopback/0.0.0.0/multicast/link-local): {addr}"
        )
    return str(addr)


def _validate_host(text: str) -> str:
    if not text or "%" in text or len(text) > 253:
        raise DnsConfigError(f"некорректный адрес DNS-сервера: {text!r}")
    try:
        ipaddress.ip_address(text)
    except ValueError:
        pass
    else:
        # Похоже на IP (включая IPv6) — валидируем именно как IP, чтобы
        # loopback/0.0.0.0 не прошли как «hostname» из цифр и точек.
        return _validate_ip(text)
    host = text.strip().rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        raise DnsConfigError(f"недопустимый DNS-адрес (localhost): {text}")
    if not _HOST_RE.match(host):
        raise DnsConfigError(f"некорректный адрес DNS-сервера: {text}")
    return host


def _parse_port(text: str, default: int) -> int:
    if not text:
        return default
    if not re.fullmatch(r"[0-9]{1,5}", text):
        raise DnsConfigError(f"некорректный порт DNS-сервера: {text!r}")
    port = int(text)
    if not (1 <= port <= 65535):
        raise DnsConfigError(f"некорректный порт DNS-сервера: {port}")
    return port


def _format_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _format_hostport(protocol: str, host: str, port: int) -> str:
    default = DEFAULT_PORTS[protocol]
    if ":" in host:
        return f"[{host}]:{port}"
    return host if port == default else f"{host}:{port}"


def _parse_hostport(text: str, default_port: int, label: str) -> tuple[str, int]:
    text = text.strip()
    if not text or any(ch.isspace() for ch in text):
        raise DnsConfigError(f"некорректный {label}-сервер: {text!r}")
    port: int
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise DnsConfigError(f"некорректный {label}-сервер: {text!r}")
        host_text = text[1:end]
        rest = text[end + 1:]
        if rest.startswith(":"):
            port = _parse_port(rest[1:], default_port)
        elif rest:
            raise DnsConfigError(f"некорректный {label}-сервер: {text!r}")
        else:
            port = default_port
    elif text.count(":") == 1:
        host_text, port_text = text.split(":", 1)
        port = _parse_port(port_text, default_port)
    elif text.count(":") > 1:
        # голый IPv6 без порта
        host_text = text
        port = default_port
    else:
        host_text = text
        port = default_port
    return host_text, port


def _parse_url(text: str, protocol: str) -> str:
    raw = text.strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise DnsConfigError(f"некорректный {PROTOCOL_LABELS[protocol]}-адрес: {text!r}")
    if raw.startswith("h3://"):
        raw = "https://" + raw[len("h3://"):]
    elif raw.startswith("doh3://"):
        raw = "https://" + raw[len("doh3://"):]
    elif "://" not in raw:
        raw = "https://" + raw
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() != "https":
        raise DnsConfigError(
            f"для {PROTOCOL_LABELS[protocol]} нужен https://-адрес: {text!r}"
        )
    if parsed.username is not None or parsed.password is not None:
        raise DnsConfigError("в URL DNS-сервера не допускаются логин/пароль")
    if parsed.fragment:
        raise DnsConfigError("в URL DNS-сервера не допускается #fragment")
    if not parsed.hostname:
        raise DnsConfigError(f"не указан хост в адресе DNS: {text!r}")
    host = _validate_host(parsed.hostname)
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise DnsConfigError(f"некорректный порт DNS-сервера: {text!r}") from exc
    if not (1 <= port <= 65535):
        raise DnsConfigError(f"некорректный порт DNS-сервера: {text!r}")
    path = parsed.path or "/dns-query"
    if not path.startswith("/"):
        path = "/" + path
    if not path:
        path = "/dns-query"
    netloc = _format_host(host)
    if port != 443:
        netloc += f":{port}"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"https://{netloc}{path}{query}"


def normalize_endpoint(raw: str, protocol: str) -> str:
    protocol = normalize_protocol(protocol)
    text = (raw or "").strip()
    if not text:
        raise DnsConfigError("пустой адрес DNS-сервера")
    if len(text) > 1024:
        raise DnsConfigError("слишком длинный адрес DNS-сервера")
    if protocol in ("doh", "doh3"):
        return _parse_url(text, protocol)
    label = PROTOCOL_LABELS[protocol]
    if "://" in text:
        scheme, rest = text.split("://", 1)
        allowed = {
            "udp": ("udp",),
            "tcp": ("tcp",),
            "dot": ("tls", "dot"),
            "doq": ("quic", "doq"),
        }[protocol]
        if scheme.lower() not in allowed:
            raise DnsConfigError(
                f"схема {scheme}:// не подходит для протокола {label}: {raw!r}"
            )
        text = rest
    host_text, port = _parse_hostport(text, DEFAULT_PORTS[protocol], label)
    if protocol in ("udp", "tcp"):
        host = _validate_ip(host_text)
    else:
        host = _validate_host(host_text)
    if ":" in host and port == DEFAULT_PORTS[protocol]:
        return host
    return _format_hostport(protocol, host, port)


def validate_endpoints(protocol: str, values: list[str]) -> list[str]:
    protocol = normalize_protocol(protocol)
    if not values:
        raise DnsConfigError("укажите хотя бы один DNS-сервер")
    if len(values) > MAX_SERVERS:
        raise DnsConfigError(f"слишком много DNS-серверов (максимум {MAX_SERVERS})")
    result: list[str] = []
    for raw in values:
        norm = normalize_endpoint(str(raw), protocol)
        if norm not in result:
            result.append(norm)
    if not result:
        raise DnsConfigError("укажите хотя бы один DNS-сервер")
    return result


def validate_servers(values: list[str]) -> list[str]:
    """Совместимая проверка списка IP-адресов (UDP/TCP)."""
    return validate_endpoints("udp", values)


def normalize_host_ip(raw: str | None, protocol: str) -> str:
    """IP-адрес (и необязательный порт) для подключения к URL/hostname серверу."""
    protocol = normalize_protocol(protocol)
    text = str(raw or "").strip()
    if not text:
        return ""
    if protocol in ("udp", "tcp"):
        raise DnsConfigError(
            f"для {PROTOCOL_LABELS[protocol]} IP и порт указываются прямо в адресе сервера"
        )
    if "://" in text or any(ch.isspace() for ch in text):
        raise DnsConfigError(f"IP-адрес сервера без схемы и пробелов: {raw!r}")
    host_text, port = _parse_hostport(text, 0, "IP-адрес")
    ip = _validate_ip(host_text)
    if port == 0:
        return ip
    return f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"


def normalize_pin(raw: str) -> str:
    """Нормализовать SPKI pin (SHA-256) в base64 для SmartDNS -spki-pin."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.lower().startswith("sha256:"):
        text = text[7:].strip()
    if re.fullmatch(r"[0-9a-fA-F]{64}", text):
        data = bytes.fromhex(text)
    else:
        candidate = text.replace("-", "+").replace("_", "/")
        candidate += "=" * (-len(candidate) % 4)
        if not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", candidate):
            raise DnsConfigError(
                "некорректный хеш SPKI: нужен SHA-256 в base64 или 64 hex-символа"
            )
        try:
            data = base64.b64decode(candidate, validate=True)
        except Exception as exc:  # noqa: BLE001 - любая ошибка base64
            raise DnsConfigError(
                "некорректный хеш SPKI: нужен SHA-256 в base64 или 64 hex-символа"
            ) from exc
        if len(data) != 32:
            raise DnsConfigError("некорректный хеш SPKI: SHA-256 должен быть 32 байта")
    return base64.b64encode(data).decode("ascii")


def normalize_test_domain(value: str | None) -> str:
    text = str(value or "").strip().rstrip(".")
    if not text:
        return "example.com"
    host = _validate_host(text)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise DnsConfigError("тестовый домен должен быть доменным именем, а не IP-адресом")


def normalize_pins(
    values: list[str] | tuple[str, ...] | str | None,
    protocol: str,
) -> list[str]:
    proto = normalize_protocol(protocol)
    if values is None:
        return []
    if isinstance(values, str):
        raw_list = re.split(r"[\s,;]+", values.strip()) if values.strip() else []
    else:
        raw_list = [str(v) for v in values]
    result: list[str] = []
    for raw in raw_list:
        pin = normalize_pin(raw)
        if pin and pin not in result:
            result.append(pin)
    if result and proto in ("udp", "tcp"):
        raise DnsConfigError(
            "SPKI (Hashes) применим только к шифрованным протоколам "
            f"(DoT/DoH/DoQ/DoH3), не к {PROTOCOL_LABELS[proto]}"
        )
    if len(result) > 8:
        raise DnsConfigError("слишком много хешей SPKI (максимум 8)")
    return result


def _endpoint_hostport(endpoint: str, protocol: str) -> tuple[str, int]:
    if protocol in ("doh", "doh3"):
        parsed = urllib.parse.urlsplit(endpoint)
        return str(parsed.hostname or ""), int(parsed.port or 443)
    host_text, port = _parse_hostport(endpoint, DEFAULT_PORTS[protocol], PROTOCOL_LABELS[protocol])
    return host_text, port


def _endpoint_host(endpoint: str, protocol: str) -> str:
    host, _port = _endpoint_hostport(endpoint, protocol)
    return host


def _endpoint_config_line(
    protocol: str,
    endpoint: str,
    *,
    host_ip: str = "",
    pins: list[str] | tuple[str, ...] = (),
) -> str:
    protocol = normalize_protocol(protocol)
    ip_override = ""
    if protocol in ("doh", "doh3"):
        target = endpoint
        if host_ip:
            ip_text, ip_port = _parse_hostport(host_ip, 0, "IP-адрес")
            ip_override = ip_text
            parsed = urllib.parse.urlsplit(endpoint)
            port = ip_port or int(parsed.port or 443)
            netloc = _format_host(str(parsed.hostname or ""))
            if port != 443:
                netloc += f":{port}"
            target = urllib.parse.urlunsplit((
                "https", netloc, parsed.path or "/dns-query", parsed.query, "",
            ))
        cmd = "server-https" if protocol == "doh" else "server-http3"
        line = f"{cmd} {target}"
    else:
        host, port = _endpoint_hostport(endpoint, protocol)
        if host_ip:
            ip_text, ip_port = _parse_hostport(host_ip, 0, "IP-адрес")
            ip_override = ip_text
            if ip_port:
                port = ip_port
        target = _format_hostport(protocol, host, port)
        cmd = {
            "udp": "server",
            "tcp": "server-tcp",
            "dot": "server-tls",
            "doq": "server-quic",
        }[protocol]
        line = f"{cmd} {target}"
    if ip_override:
        line += f" -host-ip {ip_override}"
    for pin in pins:
        line += f" -spki-pin {pin}"
    return line


def render_smartdns_config(
    protocol: str,
    servers: list[str],
    *,
    host_ip: str = "",
    pins: list[str] | tuple[str, ...] = (),
    bind_host: str = SMARTDNS_LISTEN_HOST,
    bind_port: int = SMARTDNS_LISTEN_PORT,
    bootstrap: tuple[str, ...] = SMARTDNS_BOOTSTRAP,
    header: bool = True,
) -> str:
    protocol = normalize_protocol(protocol)
    host_ip = normalize_host_ip(host_ip, protocol)
    pin_list = normalize_pins(list(pins), protocol)
    lines: list[str] = []
    if header:
        lines.append("# Сгенерировано smart-dpi-vpn dns-config.py — не редактировать вручную")
        lines.append(
            f"# активный профиль: {PROTOCOL_LABELS[protocol]} · {', '.join(servers)}"
        )
    lines.extend([
        f"bind {bind_host}:{bind_port}",
        f"bind-tcp {bind_host}:{bind_port}",
        "speed-check-mode none",
        "dualstack-ip-selection no",
        "cache-size 0",
        "cache-persist no",
        "log-level warn",
        "log-console yes",
    ])
    for item in bootstrap:
        lines.append(f"server {item} -bootstrap-dns -exclude-default-group")
    for server in servers:
        lines.append(
            _endpoint_config_line(protocol, server, host_ip=host_ip, pins=pin_list)
        )
    return "\n".join(lines) + "\n"


# --- systemd-resolved / policy routing -------------------------------------

def read_transport() -> str:
    try:
        return (
            TRANSPORT_FILE.read_text(encoding="utf-8", errors="replace").strip().lower()
            or "awg"
        )
    except OSError:
        return "awg"


def detect_wan() -> str:
    wan = ""
    try:
        for line in SPLIT_ENV.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("WAN_IF="):
                value = line.split("=", 1)[1].split("#", 1)[0].strip().strip("'\"")
                if value:
                    wan = value
    except OSError:
        wan = ""
    if not wan:
        proc = _run([IP_BIN, "route", "show", "default"])
        m = re.search(r"\bdev\s+(\S+)", proc.stdout or "")
        if m:
            wan = m.group(1)
    if not wan or not re.fullmatch(r"[A-Za-z0-9_.@:-]{1,32}", wan):
        raise DnsConfigError("не удалось определить WAN-интерфейс")
    return wan


def detect_lan() -> str:
    """LAN-интерфейс из split.env (пусто, если не задан/некорректен)."""
    try:
        for line in SPLIT_ENV.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("LAN_IF="):
                value = line.split("=", 1)[1].split("#", 1)[0].strip().strip("'\"")
                if value and re.fullmatch(r"[A-Za-z0-9_.@:-]{1,32}", value):
                    return value
    except OSError:
        pass
    return ""


def read_upstream() -> list[str]:
    for path in (RESOLV_RUN, Path("/etc/resolv.conf")):
        servers: list[str] = []
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            stripped = line.strip()
            if not stripped.startswith("nameserver "):
                continue
            value = stripped.split(None, 1)[1].strip()
            try:
                addr = ipaddress.ip_address(value)
            except ValueError:
                continue
            if addr.is_loopback or addr.is_unspecified:
                continue
            norm = str(addr)
            if norm not in servers:
                servers.append(norm)
        if servers:
            return servers
    return []


def netplan_get_dns(wan: str) -> list[str]:
    proc = _run([NETPLAN_BIN, "get", f"ethernets.{wan}.nameservers.addresses"])
    if proc.returncode != 0:
        return []
    servers: list[str] = []
    for line in (proc.stdout or "").splitlines():
        item = line.strip()
        if not item.startswith("- "):
            continue
        value = item[2:].strip().strip("'\"")
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            continue
        norm = str(addr)
        if norm not in servers:
            servers.append(norm)
    return servers


def netplan_set_dns(wan: str, servers: list[str]) -> None:
    key = f"ethernets.{wan}.nameservers.addresses"
    proc = _run([NETPLAN_BIN, "set", f"{key}=NULL"])
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
        raise DnsConfigError(f"не удалось очистить DNS в netplan: {detail or proc.returncode}")
    if not servers:
        return
    value = "[" + ", ".join(f'"{ip}"' for ip in servers) + "]"
    proc = _run([NETPLAN_BIN, "set", f"{key}={value}"])
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
        raise DnsConfigError(f"не удалось записать DNS в netplan: {detail or proc.returncode}")


def backup_netplan() -> str:
    try:
        dest = BACKUP_DIR / f"netplan-dns-{time.strftime('%Y%m%d-%H%M%S')}"
        dest.mkdir(parents=True, exist_ok=True)
        os.chmod(dest, 0o700)
        for src in sorted(NETPLAN_DIR.glob("*.yaml")):
            shutil.copy2(src, dest / src.name)
            os.chmod(dest / src.name, 0o600)
        return str(dest)
    except OSError:
        return ""


def policy_state(transport: str) -> dict[str, Any]:
    rule = _run([IP_BIN, "rule", "show"])
    rule_ok = "fwmark 0x100/0x100 lookup 100" in (rule.stdout or "")
    iface = "vless0" if transport == "vless" else ("awg0" if transport == "awg" else "")
    iface_ok = True
    if iface:
        iface_ok = _run([IP_BIN, "link", "show", iface]).returncode == 0
    route = _run([IP_BIN, "route", "show", "table", "100"])
    route_ok = any(
        line.strip().startswith("default")
        for line in (route.stdout or "").splitlines()
    )
    ok = rule_ok and (route_ok or not iface_ok)
    return {
        "rule_ok": rule_ok,
        "route_ok": route_ok,
        "iface": iface,
        "iface_ok": iface_ok,
        "ok": ok,
    }


def ensure_policy(transport: str) -> dict[str, Any]:
    """Проверить policy routing после смены DNS и восстановить при необходимости."""
    before = policy_state(transport)
    actions: list[str] = []
    if not before["ok"]:
        if Path(VLESS_ROUTE_UP).is_file():
            proc = _run([VLESS_ROUTE_UP], timeout=20.0)
            if proc.returncode == 0:
                actions.append("vless-route-up")
        state = policy_state(transport)
        if not state["rule_ok"]:
            proc = _run([
                IP_BIN, "rule", "add", "pref", "100",
                "fwmark", "0x100/0x100", "lookup", "100",
            ])
            if proc.returncode == 0:
                actions.append("rule-add")
        state = policy_state(transport)
        if state["iface"] and state["iface_ok"] and not state["route_ok"]:
            proc = _run([
                IP_BIN, "route", "replace", "default", "dev", state["iface"],
                "table", "100",
            ])
            if proc.returncode == 0:
                actions.append("route-replace")
    after = policy_state(transport)
    return {
        "policy": after,
        "actions": actions,
        "restored": bool(actions) and not before["ok"] and bool(after["ok"]),
    }


def _resolved_dot() -> str:
    value = "no"
    paths = [Path("/etc/systemd/resolved.conf")]
    dropin_dir = Path("/etc/systemd/resolved.conf.d")
    if dropin_dir.is_dir():
        paths.extend(sorted(dropin_dir.glob("*.conf")))
    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("DNSOverTLS="):
                value = stripped.split("=", 1)[1].strip() or "no"
    return value


# --- SmartDNS engine --------------------------------------------------------

def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _write_text(path: Path, text: str, mode: int = 0o644) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{random.randrange(1 << 30)}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError as exc:
        raise DnsConfigError(f"не удалось записать {path}: {exc}") from exc


def smartdns_installed() -> bool:
    return SMARTDNS_BIN.is_file()


def smartdns_version() -> str:
    if not smartdns_installed():
        return ""
    proc = _run([str(SMARTDNS_BIN), "-v"], timeout=5.0)
    text = (proc.stdout or proc.stderr or "").strip()
    line = text.splitlines()[0].strip() if text else ""
    m = re.match(r"smartdns\s+(\S+)", line, re.IGNORECASE)
    return m.group(1) if m else line[:80]


def smartdns_is_active() -> bool:
    if not smartdns_installed():
        return False
    proc = _run([SYSTEMCTL_BIN, "is-active", SMARTDNS_SERVICE], timeout=10.0)
    return (proc.stdout or "").strip() == "active"


def smartdns_info() -> dict[str, Any]:
    return {
        "name": "smartdns",
        "installed": smartdns_installed(),
        "active": smartdns_is_active(),
        "version": smartdns_version(),
        "listen": f"{SMARTDNS_LISTEN_HOST}:{SMARTDNS_LISTEN_PORT}",
        "config": str(SMARTDNS_CONF),
    }


def _dropin_content() -> str:
    return (
        "[Resolve]\n"
        f"DNS={SMARTDNS_LISTEN_HOST}:{SMARTDNS_LISTEN_PORT}\n"
        "DNSOverTLS=no\n"
    )


def _send_probe_query(
    host: str,
    port: int,
    timeout: float = 0.5,
    *,
    domain: str = "example.com",
) -> tuple[int, list[str], int] | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(max(0.05, timeout))
        started = time.monotonic()
        sock.sendto(_dns_query_packet(domain), (host, port))
        data, _ = sock.recvfrom(4096)
        ms = int(round((time.monotonic() - started) * 1000))
        rcode, ips = _parse_dns_response(data)
        return rcode, ips, ms
    except (OSError, ValueError):
        return None
    finally:
        sock.close()


def _wait_smartdns_ready(timeout: float | None = None) -> bool:
    deadline = time.monotonic() + (SMARTDNS_READY_TIMEOUT if timeout is None else timeout)
    while time.monotonic() < deadline:
        res = _send_probe_query(
            SMARTDNS_LISTEN_HOST, SMARTDNS_LISTEN_PORT,
            timeout=min(0.5, max(0.05, deadline - time.monotonic())),
        )
        if res is not None:
            rcode, ips, _ms = res
            if (
                rcode == 0
                and ips
                and not all(ip in ("0.0.0.0", "::") for ip in ips)
            ):
                return True
        time.sleep(0.15)
    return False


def _free_udp_port() -> int:
    for _ in range(10):
        port = random.randrange(20000, 60000)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            sock.close()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def _probe_via_smartdns(
    protocol: str,
    server: str,
    timeout: float = PROBE_TIMEOUT,
    *,
    host_ip: str = "",
    pins: list[str] | tuple[str, ...] = (),
    test_host: str = "example.com",
) -> dict[str, Any]:
    """Проверить один сервер через временный экземпляр SmartDNS."""
    test_host = normalize_test_domain(test_host)
    if not smartdns_installed():
        return {"status": "no_engine", "ms": None}
    port = _free_udp_port()
    cfg = render_smartdns_config(
        protocol,
        [server],
        host_ip=host_ip,
        pins=list(pins),
        bind_host="127.0.0.1",
        bind_port=port,
        header=False,
    )
    tmpdir = tempfile.mkdtemp(prefix="sdv-dns-probe-")
    cfg_path = Path(tmpdir) / "smartdns.conf"
    proc: subprocess.Popen[bytes] | None = None
    last_status = "timeout"
    last_ms: int | None = None
    try:
        cfg_path.write_text(cfg, encoding="utf-8")
        proc = subprocess.Popen(
            [str(SMARTDNS_BIN), "-f", "-c", str(cfg_path), "-p", "-"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + max(1.0, timeout)
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return {"status": "error", "ms": None}
            res = _send_probe_query(
                "127.0.0.1",
                port,
                timeout=min(0.5, max(0.05, deadline - time.monotonic())),
                domain=test_host,
            )
            if res is not None:
                rcode, ips, ms = res
                if (
                    rcode == 0
                    and ips
                    and not all(ip in ("0.0.0.0", "::") for ip in ips)
                ):
                    return {"status": "ok", "ms": ms}
                if rcode == 0:
                    last_status, last_ms = "nodata", ms
                elif rcode == 2:
                    last_status, last_ms = "servfail", ms
                elif rcode == 3:
                    last_status, last_ms = "nxdomain", ms
                elif rcode == 5:
                    last_status, last_ms = "refused", ms
                else:
                    last_status, last_ms = f"rcode{rcode}", ms
                # SERVFAIL/nodata могут быть до готовности upstream (bootstrap
                # DoH-хоста), поэтому пробуем до общего дедлайна.
            time.sleep(0.1)
        return {"status": last_status, "ms": last_ms}
    except OSError:
        return {"status": "error", "ms": None}
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
            except OSError:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)


# --- DNS wire-format (для проверки ответов) ---------------------------------

def _dns_query_packet(domain: str = "example.com") -> bytes:
    qname = b"".join(
        bytes([len(part)]) + part.encode("ascii")
        for part in domain.strip(".").split(".")
    ) + b"\0"
    return (
        struct.pack(">HHHHHH", random.randrange(0, 65536), 0x0100, 1, 0, 0, 0)
        + qname
        + struct.pack(">HH", 1, 1)
    )


def _skip_dns_name(data: bytes, off: int) -> int:
    while off < len(data):
        length = data[off]
        if length == 0:
            return off + 1
        if length & 0xC0 == 0xC0:
            return off + 2
        off += 1 + length
    raise ValueError("bad dns name")


def _parse_dns_response(data: bytes) -> tuple[int, list[str]]:
    if len(data) < 12:
        raise ValueError("short dns response")
    rcode = data[3] & 0x0F
    qd, an = struct.unpack(">HH", data[4:8])
    off = 12
    for _ in range(qd):
        off = _skip_dns_name(data, off) + 4
    ips: list[str] = []
    for _ in range(an):
        off = _skip_dns_name(data, off)
        if off + 10 > len(data):
            break
        typ, _cls, _ttl, rdlen = struct.unpack(">HHIH", data[off:off + 10])
        off += 10
        rdata = data[off:off + rdlen]
        if typ == 1 and rdlen == 4:
            ips.append(socket.inet_ntoa(rdata))
        elif typ == 28 and rdlen == 16:
            ips.append(socket.inet_ntop(socket.AF_INET6, rdata))
        off += rdlen
    return rcode, ips


def _parse_dns_answer(data: bytes) -> tuple[int, int]:
    rcode, ips = _parse_dns_response(data)
    return rcode, len(ips)


def probe_server(
    protocol: str,
    server: str,
    timeout: float | None = None,
    *,
    host_ip: str = "",
    pins: list[str] | tuple[str, ...] = (),
    test_host: str = "example.com",
) -> dict[str, Any]:
    protocol = normalize_protocol(protocol)
    limit = PROBE_TIMEOUT if timeout is None else timeout
    test_domain = normalize_test_domain(test_host)
    res = _probe_via_smartdns(
        protocol, server, limit, host_ip=host_ip, pins=pins,
        test_host=test_domain,
    )
    return {
        "ip": server,
        "server": server,
        "protocol": protocol,
        "protocol_label": PROTOCOL_LABELS[protocol],
        "ok": res.get("status") == "ok",
        "status": res.get("status"),
        "ms": res.get("ms"),
    }


def probe_profile(
    protocol: str,
    servers: list[str],
    timeout: float | None = None,
    *,
    host_ip: str = "",
    pins: list[str] | tuple[str, ...] | None = None,
    test_host: str = "example.com",
) -> dict[str, Any]:
    protocol = normalize_protocol(protocol)
    servers = validate_endpoints(protocol, servers)
    host_ip = normalize_host_ip(host_ip, protocol)
    pin_list = normalize_pins(pins, protocol)
    test_domain = normalize_test_domain(test_host)
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=max(1, min(4, len(servers)))
    ) as pool:
        results = list(pool.map(
            lambda s: probe_server(
                protocol, s, timeout=timeout, host_ip=host_ip, pins=pin_list,
                test_host=test_domain,
            ),
            servers,
        ))
    healthy = [r for r in results if r.get("ok")]
    ms_values = [int(r["ms"]) for r in results if isinstance(r.get("ms"), int)]
    return {
        "at": int(time.time()),
        "protocol": protocol,
        "protocol_label": PROTOCOL_LABELS[protocol],
        "host_ip": host_ip,
        "pins": pin_list,
        "test_host": test_domain,
        "ok": bool(results) and len(healthy) == len(results),
        "partial": bool(healthy) and len(healthy) < len(results),
        "ms": min(ms_values) if ms_values else None,
        "results": results,
    }


# --- реестр DNS-серверов ----------------------------------------------------

def _profile_id(
    protocol: str,
    servers: list[str],
    host_ip: str = "",
    pins: list[str] | tuple[str, ...] = (),
) -> str:
    payload = protocol + "|" + ",".join(sorted(servers))
    if host_ip:
        payload += "|ip=" + host_ip
    if pins:
        payload += "|pin=" + ",".join(sorted(pins))
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:10]
    return f"dns-{digest}"


def _guess_name(protocol: str, servers: list[str]) -> str:
    for server in servers:
        host = _endpoint_host(server, protocol)
        if host in KNOWN_NAMES:
            return KNOWN_NAMES[host]
        if host in ("localhost",):
            continue
    host = _endpoint_host(servers[0], protocol) if servers else "?"
    return f"DNS {host}"


def _normalize_stored_entry(raw: dict[str, Any]) -> dict[str, Any]:
    protocol = normalize_protocol(str(raw.get("protocol") or "dot"))
    raw_servers = raw.get("servers")
    if not isinstance(raw_servers, list) or not raw_servers:
        raw_servers = raw.get("ips") or []
    servers = validate_endpoints(protocol, [str(x) for x in raw_servers])
    host_ip = normalize_host_ip(raw.get("host_ip") or raw.get("ip"), protocol)
    raw_pins = raw.get("pins")
    if raw_pins is None:
        raw_pins = raw.get("hashes")
    pins = normalize_pins(raw_pins, protocol)
    cert_ok = raw.get("dnssec")
    dnssec = bool(cert_ok) if isinstance(cert_ok, bool) else False
    kind = raw.get("id")
    entry_id = (
        str(kind) if isinstance(kind, str) and kind
        else _profile_id(protocol, servers, host_ip, pins)
    )
    name_raw = raw.get("name")
    name = str(name_raw).strip() if isinstance(name_raw, str) else ""
    if not name:
        name = _guess_name(protocol, servers)
    last_check = raw.get("last_check")
    return {
        "id": entry_id,
        "name": name,
        "protocol": protocol,
        "servers": servers,
        "host_ip": host_ip,
        "pins": pins,
        "dnssec": dnssec,
        "created_at": int(raw.get("created_at") or 0),
        "last_check": last_check if isinstance(last_check, dict) else None,
    }


def _db_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def _db_connect() -> sqlite3.Connection:
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(DB_PATH), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        names = {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name IN ('dns_servers', 'app_state')"
            )
        }
        if len(names) < 2:
            conn.executescript(DNS_SCHEMA_SQL)
        return conn
    except (OSError, sqlite3.Error) as exc:
        raise DnsConfigError(f"не удалось открыть БД DNS: {exc}") from exc


def _seed_servers_data() -> dict[str, Any]:
    now = int(time.time())
    seeded: list[dict[str, Any]] = []
    for name, ips in DEFAULT_PROFILES:
        try:
            norm = validate_endpoints("dot", list(ips))
        except DnsConfigError:
            continue
        seeded.append({
            "id": _profile_id("dot", norm),
            "name": name,
            "protocol": "dot",
            "servers": norm,
            "host_ip": "",
            "pins": [],
            "dnssec": False,
            "created_at": now,
            "last_check": None,
        })
    return {"version": 2, "servers": seeded}


def _read_legacy_servers_file() -> dict[str, Any]:
    data: dict[str, Any] = {}
    try:
        raw = json.loads(SERVERS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if not isinstance(raw, dict) or not isinstance(raw.get("servers"), list):
        return data
    entries: list[dict[str, Any]] = []
    for item in raw["servers"]:
        if not isinstance(item, dict):
            continue
        try:
            entries.append(_normalize_stored_entry(item))
        except DnsConfigError:
            continue
    if entries:
        data = {"version": 2, "servers": entries}
        active_id = raw.get("active_id")
        if isinstance(active_id, str) and any(e["id"] == active_id for e in entries):
            data["active_id"] = active_id
    return data


def _read_db_servers(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute(
        """
        SELECT id, name, protocol, servers_json, host_ip, pins_json,
               dnssec, created_at, last_check_json
        FROM dns_servers ORDER BY sort_order, id
        """
    ).fetchall()
    entries: list[dict[str, Any]] = []
    for row in rows:
        try:
            raw = {
                "id": row["id"],
                "name": row["name"],
                "protocol": row["protocol"],
                "servers": json.loads(row["servers_json"] or "[]"),
                "host_ip": row["host_ip"] or "",
                "pins": json.loads(row["pins_json"] or "[]"),
                "dnssec": bool(row["dnssec"]),
                "created_at": int(row["created_at"] or 0),
                "last_check": (
                    json.loads(row["last_check_json"])
                    if row["last_check_json"] else None
                ),
            }
        except (TypeError, ValueError):
            continue
        try:
            entries.append(_normalize_stored_entry(raw))
        except DnsConfigError:
            continue
    if not entries:
        return {"version": 2, "servers": []}
    data: dict[str, Any] = {"version": 2, "servers": entries}
    row = conn.execute(
        "SELECT value FROM app_state WHERE key = 'dns_active_id'"
    ).fetchone()
    active_id = row["value"] if row is not None else None
    if isinstance(active_id, str) and any(e["id"] == active_id for e in entries):
        data["active_id"] = active_id
    return data


def _write_db_servers(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    now = _db_now()
    entries = [e for e in (data.get("servers") or []) if isinstance(e, dict)]
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            ids: list[str] = []
            for position, entry in enumerate(entries):
                entry_id = str(entry.get("id") or "")
                if not entry_id:
                    continue
                ids.append(entry_id)
                last_check = entry.get("last_check")
                conn.execute(
                    """
                    INSERT INTO dns_servers(
                        id, name, protocol, servers_json, host_ip, pins_json,
                        dnssec, sort_order, created_at, last_check_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name = excluded.name,
                        protocol = excluded.protocol,
                        servers_json = excluded.servers_json,
                        host_ip = excluded.host_ip,
                        pins_json = excluded.pins_json,
                        dnssec = excluded.dnssec,
                        sort_order = excluded.sort_order,
                        created_at = excluded.created_at,
                        last_check_json = excluded.last_check_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        entry_id,
                        str(entry.get("name") or entry_id),
                        str(entry.get("protocol") or "dot"),
                        json.dumps(entry.get("servers") or [], ensure_ascii=False),
                        str(entry.get("host_ip") or ""),
                        json.dumps(entry.get("pins") or [], ensure_ascii=False),
                        1 if entry.get("dnssec") else 0,
                        position,
                        int(entry.get("created_at") or 0),
                        json.dumps(last_check, ensure_ascii=False)
                        if isinstance(last_check, dict) else None,
                        now,
                    ),
                )
            if ids:
                marks = ",".join("?" for _ in ids)
                conn.execute(
                    f"DELETE FROM dns_servers WHERE id NOT IN ({marks})", ids
                )
            else:
                conn.execute("DELETE FROM dns_servers")
            active_id = data.get("active_id")
            if isinstance(active_id, str) and active_id in ids:
                conn.execute(
                    """
                    INSERT INTO app_state(key, value, updated_at)
                    VALUES ('dns_active_id', ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (active_id, now),
                )
            else:
                conn.execute("DELETE FROM app_state WHERE key = 'dns_active_id'")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    except sqlite3.Error as exc:
        raise DnsConfigError(f"не удалось сохранить реестр DNS: {exc}") from exc


def _load_servers() -> dict[str, Any]:
    conn = _db_connect()
    try:
        data = _read_db_servers(conn)
    finally:
        conn.close()
    if not data.get("servers"):
        legacy = _read_legacy_servers_file()
        data = legacy if legacy.get("servers") else _seed_servers_data()
        _save_servers(data)
    return data


def _save_servers(data: dict[str, Any]) -> None:
    conn = _db_connect()
    try:
        _write_db_servers(conn, data)
    finally:
        conn.close()


def _entry_from_legacy_ips(values: list[str]) -> dict[str, Any] | None:
    try:
        servers = validate_endpoints("dot", values)
    except DnsConfigError:
        return None
    return {
        "id": _profile_id("dot", servers),
        "name": _guess_name("dot", servers),
        "protocol": "dot",
        "servers": servers,
        "host_ip": "",
        "pins": [],
        "dnssec": False,
        "created_at": int(time.time()),
        "last_check": None,
    }


def _resolve_active_entry(data: dict[str, Any]) -> dict[str, Any] | None:
    entries = data.get("servers") or []
    by_id = {e.get("id"): e for e in entries}
    active_id = data.get("active_id")
    if isinstance(active_id, str) and active_id in by_id:
        return by_id[active_id]
    # Миграция старого состояния: активный определялся по netplan/resolved.
    try:
        legacy = netplan_get_dns(detect_wan()) or read_upstream()
    except DnsConfigError:
        legacy = []
    if not legacy:
        return None
    try:
        legacy_norm = validate_endpoints("dot", list(legacy))
    except DnsConfigError:
        return None
    for entry in entries:
        if (
            entry.get("protocol") == "dot"
            and sorted(entry.get("servers") or []) == sorted(legacy_norm)
        ):
            return entry
    new_entry = _entry_from_legacy_ips(list(legacy))
    if new_entry is None:
        return None
    entries.append(new_entry)
    data["servers"] = entries
    return new_entry


def _ip_literals(protocol: str, servers: list[str]) -> list[str]:
    result: list[str] = []
    for server in servers:
        host = _endpoint_host(server, protocol)
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            continue
        norm = str(addr)
        if norm not in result:
            result.append(norm)
    return result


# --- применение профиля через SmartDNS -------------------------------------

def _restore_smartdns(old_conf: str | None) -> None:
    if old_conf is None:
        _run([SYSTEMCTL_BIN, "stop", SMARTDNS_SERVICE], timeout=20.0)
        try:
            SMARTDNS_CONF.unlink(missing_ok=True)
        except OSError:
            pass
        return
    _write_text(SMARTDNS_CONF, old_conf)
    _run([SYSTEMCTL_BIN, "restart", SMARTDNS_SERVICE], timeout=20.0)


def apply_profile(entry: dict[str, Any]) -> dict[str, Any]:
    """Применить профиль (протокол + серверы) через SmartDNS и resolved."""
    protocol = normalize_protocol(entry.get("protocol"))
    servers = validate_endpoints(protocol, list(entry.get("servers") or []))
    host_ip = normalize_host_ip(entry.get("host_ip"), protocol)
    pins = normalize_pins(entry.get("pins"), protocol)
    if not smartdns_installed():
        raise DnsConfigError(
            f"SmartDNS не установлен: нет {SMARTDNS_BIN} "
            "(установите: packaging/scripts/install-smartdns.sh)"
        )
    if not _is_root():
        raise DnsConfigError("нужен root")

    wan = detect_wan()
    lan = detect_lan()
    if lan == wan:
        lan = ""
    transport = read_transport()
    old_conf = _read_text(SMARTDNS_CONF)
    desired_conf = render_smartdns_config(
        protocol, servers, host_ip=host_ip, pins=pins
    )
    old_dropin = _read_text(SMARTDNS_DROPIN)
    old_configured = netplan_get_dns(wan)
    old_lan_configured = netplan_get_dns(lan) if lan else []
    old_dot = _resolved_dot()
    backup = backup_netplan()
    warnings: list[str] = []

    def rollback() -> None:
        # Возвращаем всё, что могли изменить: SmartDNS, resolved drop-in,
        # netplan и runtime-настройки resolved.
        try:
            _restore_smartdns(old_conf)
        except Exception:  # noqa: BLE001 - откат best effort
            pass
        try:
            if old_dropin is None:
                SMARTDNS_DROPIN.unlink(missing_ok=True)
            else:
                _write_text(SMARTDNS_DROPIN, old_dropin)
        except Exception:  # noqa: BLE001
            pass
        try:
            netplan_set_dns(wan, old_configured)
            if old_configured:
                _run([RESOLVECTL_BIN, "dns", wan, *old_configured], timeout=15.0)
            else:
                _run([RESOLVECTL_BIN, "revert", wan], timeout=10.0)
            if old_dot in ("yes", "no"):
                _run([RESOLVECTL_BIN, "dnsovertls", wan, old_dot], timeout=10.0)
            if lan:
                if old_lan_configured:
                    netplan_set_dns(lan, old_lan_configured)
                    _run([RESOLVECTL_BIN, "dns", lan, *old_lan_configured], timeout=15.0)
                    _run([RESOLVECTL_BIN, "default-route", lan, "yes"], timeout=10.0)
                else:
                    _run([RESOLVECTL_BIN, "dns", lan, ""], timeout=10.0)
                    _run([RESOLVECTL_BIN, "default-route", lan, "false"], timeout=10.0)
            _run([RESOLVECTL_BIN, "flush-caches"], timeout=10.0)
            _run([SYSTEMCTL_BIN, "restart", "dnsmasq"], timeout=20.0)
        except Exception:  # noqa: BLE001
            pass

    try:
        need_restart = old_conf != desired_conf or not smartdns_is_active()
        if need_restart:
            _write_text(SMARTDNS_CONF, desired_conf)
            proc = _run([SYSTEMCTL_BIN, "restart", SMARTDNS_SERVICE], timeout=25.0)
            if proc.returncode != 0:
                detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
                raise DnsConfigError(
                    f"SmartDNS не запустился: {detail or proc.returncode}"
                )
            if not _wait_smartdns_ready():
                raise DnsConfigError(
                    "SmartDNS не отвечает с выбранным DNS-сервером "
                    f"({PROTOCOL_LABELS[protocol]}); настройки не изменены"
                )
        else:
            if not _wait_smartdns_ready():
                raise DnsConfigError("SmartDNS не отвечает; настройки не изменены")

        dropin = _dropin_content()
        if old_dropin != dropin:
            _write_text(SMARTDNS_DROPIN, dropin)
        if old_configured:
            netplan_set_dns(wan, [])
        # LAN-интерфейс не должен отдавать systemd-resolved публичный DNS
        # (8.8.8.8/1.1.1.1 из netplan могут быть закрыты DPI): иначе resolved
        # шлёт часть запросов мимо SmartDNS и они зависают.
        if lan:
            if old_lan_configured:
                try:
                    netplan_set_dns(lan, [])
                except DnsConfigError as exc:
                    warnings.append(f"DNS LAN ({lan}) в netplan не очищен: {exc}")
            for cmd in (
                ["dns", lan, ""],
                ["domain", lan, ""],
                ["default-route", lan, "false"],
            ):
                proc = _run([RESOLVECTL_BIN, *cmd], timeout=10.0)
                if proc.returncode != 0:
                    warnings.append(
                        f"resolvectl {cmd[0]} для {lan} не сработал"
                    )

        listen = f"{SMARTDNS_LISTEN_HOST}:{SMARTDNS_LISTEN_PORT}"
        proc = _run([RESOLVECTL_BIN, "dns", wan, listen], timeout=15.0)
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
            raise DnsConfigError(f"resolvectl dns не сработал: {detail or proc.returncode}")
        proc = _run([RESOLVECTL_BIN, "dnsovertls", wan, "no"], timeout=10.0)
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
            raise DnsConfigError(
                f"resolvectl dnsovertls не сработал: {detail or proc.returncode}"
            )
        _run([RESOLVECTL_BIN, "flush-caches"], timeout=10.0)
        dnsmasq = _run([SYSTEMCTL_BIN, "restart", "dnsmasq"], timeout=20.0)
        if dnsmasq.returncode != 0:
            warnings.append("dnsmasq не перезапустился (кэш DNS может быть старым)")
        enforced = ensure_policy(transport)
        if not enforced["policy"]["ok"]:
            raise DnsConfigError(
                "policy routing (ip rule 0x100 / table 100) не восстановлен после смены DNS"
            )
    except Exception:
        rollback()
        raise

    policy = enforced["policy"]
    restored = bool(enforced["restored"])
    label = PROTOCOL_LABELS[protocol]
    name = str(entry.get("name") or entry.get("id") or "DNS")
    message = f"DNS применён: {name} ({label}) · {', '.join(servers)}"
    if restored:
        message += " · policy routing восстановлен (" + ", ".join(enforced["actions"]) + ")"
    else:
        message += " · policy routing в порядке"
    return {
        "ok": True,
        "servers": servers,
        "protocol": protocol,
        "protocol_label": label,
        "host_ip": host_ip,
        "pins": pins,
        "wan_if": wan,
        "transport": transport,
        "backup": backup,
        "policy": policy,
        "policy_actions": enforced["actions"],
        "policy_restored": restored,
        "warnings": warnings,
        "message": message,
    }


def apply_servers(
    protocol: str,
    values: list[str],
    *,
    host_ip: str = "",
    pins: list[str] | None = None,
) -> dict[str, Any]:
    protocol = normalize_protocol(protocol)
    servers = validate_endpoints(protocol, values)
    host_ip = normalize_host_ip(host_ip, protocol)
    pin_list = normalize_pins(pins, protocol)
    entry = {
        "id": _profile_id(protocol, servers, host_ip, pin_list),
        "name": _guess_name(protocol, servers),
        "protocol": protocol,
        "servers": servers,
        "host_ip": host_ip,
        "pins": pin_list,
    }
    return apply_profile(entry)


# --- состояние и payload ----------------------------------------------------

def get_status() -> dict[str, Any]:
    wan = detect_wan()
    transport = read_transport()
    return {
        "ok": True,
        "wan_if": wan,
        "transport": transport,
        "upstream": read_upstream(),
        "configured": netplan_get_dns(wan),
        "dns_over_tls": _resolved_dot(),
        "policy": policy_state(transport),
        "engine": smartdns_info(),
    }


def _payload(data: dict[str, Any] | None = None) -> dict[str, Any]:
    status = get_status()
    if data is None:
        data = _load_servers()
    active_entry = _resolve_active_entry(data)
    active_id = active_entry.get("id") if active_entry else None
    if active_id and data.get("active_id") != active_id:
        data["active_id"] = active_id
        _save_servers(data)
    tiles = []
    for entry in data.get("servers") or []:
        protocol = normalize_protocol(entry.get("protocol"))
        servers = list(entry.get("servers") or [])
        active = bool(active_id) and entry.get("id") == active_id
        tiles.append({
            "id": entry.get("id"),
            "name": entry.get("name") or _guess_name(protocol, servers),
            "protocol": protocol,
            "protocol_label": PROTOCOL_LABELS[protocol],
            "servers": servers,
            "host_ip": entry.get("host_ip") or "",
            "pins": list(entry.get("pins") or []),
            "dnssec": bool(entry.get("dnssec")),
            "ips": _ip_literals(protocol, servers),
            "active": active,
            "created_at": int(entry.get("created_at") or 0),
            "last_check": entry.get("last_check"),
        })
    return {
        "ok": True,
        "servers": tiles,
        "active_id": active_id,
        "counts": {
            "total": len(tiles),
            "active": 1 if active_id else 0,
            "reserve": len(tiles) - (1 if active_id else 0),
        },
        "upstream": status["upstream"],
        "configured": status["configured"],
        "dns_over_tls": status["dns_over_tls"],
        "policy": status["policy"],
        "engine": status["engine"],
        "wan_if": status["wan_if"],
        "transport": status["transport"],
    }


def list_profiles() -> dict[str, Any]:
    return _payload()


def add_profile(
    name: str,
    protocol: str,
    values: list[str],
    *,
    host_ip: str = "",
    pins: list[str] | None = None,
    dnssec: bool = False,
) -> dict[str, Any]:
    proto = normalize_protocol(protocol)
    servers = validate_endpoints(proto, values)
    host_ip = normalize_host_ip(host_ip, proto)
    pin_list = normalize_pins(pins, proto)
    clean_name = " ".join(str(name or "").split())[:64].strip(" -")
    if not clean_name:
        clean_name = _guess_name(proto, servers)
    data = _load_servers()
    for s in data.get("servers") or []:
        if (
            s.get("protocol") == proto
            and sorted(s.get("servers") or []) == sorted(servers)
            and (s.get("host_ip") or "") == host_ip
            and sorted(s.get("pins") or []) == sorted(pin_list)
        ):
            raise DnsConfigError("DNS с такими адресами уже добавлен")
    entry = {
        "id": _profile_id(proto, servers, host_ip, pin_list),
        "name": clean_name,
        "protocol": proto,
        "servers": servers,
        "host_ip": host_ip,
        "pins": pin_list,
        "dnssec": bool(dnssec),
        "created_at": int(time.time()),
        "last_check": None,
    }
    data.setdefault("servers", []).append(entry)
    _save_servers(data)
    payload = _payload(data)
    payload["message"] = (
        f"DNS-сервер «{clean_name}» добавлен ({PROTOCOL_LABELS[proto]})"
    )
    return payload


# --- импорт списков DNS из сети (sdns:// stamps, YogaDNS / DNSCrypt) ---------

STAMP_PROTOCOLS = {
    0x00: ("udp", "UDP"),
    0x01: ("dnscrypt", "DNSCrypt"),
    0x02: ("doh", "DoH"),
    0x03: ("dot", "DoT"),
    0x04: ("doq", "DoQ"),
    0x05: ("odoh", "ODoH"),
    0x81: ("dnscrypt_relay", "DNSCrypt relay"),
    0x85: ("odoh_relay", "ODoH relay"),
}


def _decode_stamp(text: str) -> bytes:
    raw = str(text or "").strip()
    if not raw.startswith("sdns://"):
        raise DnsConfigError("DNS stamp должен начинаться с sdns://")
    payload = raw[len("sdns://"):].strip()
    if not payload:
        raise DnsConfigError("пустой DNS stamp")
    if not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", payload):
        raise DnsConfigError("некорректный base64url в DNS stamp")
    padded = payload + "=" * (-len(payload) % 4)
    try:
        data = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise DnsConfigError("не удалось декодировать DNS stamp") from exc
    if len(data) < 9:
        raise DnsConfigError("слишком короткий DNS stamp")
    return data


def _stamp_lp(data: bytes, pos: int, label: str) -> tuple[bytes, int]:
    if pos >= len(data):
        raise DnsConfigError(f"DNS stamp оборван ({label})")
    length = data[pos]
    pos += 1
    if pos + length > len(data):
        raise DnsConfigError(f"DNS stamp оборван ({label})")
    return data[pos:pos + length], pos + length


def _stamp_vlp(data: bytes, pos: int, label: str) -> tuple[list[bytes], int]:
    values: list[bytes] = []
    while True:
        if pos >= len(data):
            raise DnsConfigError(f"DNS stamp оборван ({label})")
        marker = data[pos]
        pos += 1
        length = marker & 0x7F
        if pos + length > len(data):
            raise DnsConfigError(f"DNS stamp оборван ({label})")
        if length:
            values.append(data[pos:pos + length])
        pos += length
        if not (marker & 0x80):
            break
    return values, pos


def _stamp_str(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DnsConfigError("DNS stamp содержит некорректный UTF-8") from exc


def parse_dns_stamp(text: str) -> dict[str, Any]:
    data = _decode_stamp(text)
    protocol_id = data[0]
    props = int.from_bytes(data[1:9], "little")
    pos = 9
    out: dict[str, Any] = {
        "protocol_id": protocol_id,
        "props": props,
        "dnssec": bool(props & 1),
        "addr": "",
        "hostname": "",
        "path": "",
        "hashes": [],
        "bootstrap": [],
    }
    if protocol_id in (0x00, 0x81):
        raw, pos = _stamp_lp(data, pos, "addr")
        out["addr"] = _stamp_str(raw)
    elif protocol_id == 0x01:
        raw, pos = _stamp_lp(data, pos, "addr")
        out["addr"] = _stamp_str(raw)
        _stamp_lp(data, pos, "public_key")
        # providerName — не нужен для отображения
    elif protocol_id in (0x02, 0x03, 0x04, 0x85):
        raw, pos = _stamp_lp(data, pos, "addr")
        out["addr"] = _stamp_str(raw)
        hashes, pos = _stamp_vlp(data, pos, "hashes")
        out["hashes"] = [base64.b64encode(h).decode("ascii") for h in hashes if len(h) == 32]
        raw, pos = _stamp_lp(data, pos, "hostname")
        out["hostname"] = _stamp_str(raw)
        if protocol_id in (0x02, 0x85):
            raw, pos = _stamp_lp(data, pos, "path")
            out["path"] = _stamp_str(raw)
        if pos < len(data):
            try:
                bootstrap, pos = _stamp_vlp(data, pos, "bootstrap")
                out["bootstrap"] = [_stamp_str(x) for x in bootstrap if x]
            except DnsConfigError:
                pass
    elif protocol_id == 0x05:
        raw, pos = _stamp_lp(data, pos, "hostname")
        out["hostname"] = _stamp_str(raw)
        raw, pos = _stamp_lp(data, pos, "path")
        out["path"] = _stamp_str(raw)
    return out


def _stamp_candidate(name: str, parsed: dict[str, Any], source: str) -> dict[str, Any]:
    protocol = ""
    label = ""
    proto_id = int(parsed.get("protocol_id", -1))
    supported = False
    reason = ""
    servers: list[str] = []
    host_ip = ""
    address = ""
    if proto_id in STAMP_PROTOCOLS:
        protocol, label = STAMP_PROTOCOLS[proto_id]
    else:
        label = f"protocol 0x{proto_id:02x}"
    try:
        if proto_id == 0x00:
            addr = str(parsed.get("addr") or "").strip()
            if not addr:
                raise DnsConfigError("в stamp не указан адрес")
            servers = validate_endpoints("udp", [addr])
            address = servers[0]
            supported = True
        elif proto_id == 0x02:
            hostname = str(parsed.get("hostname") or "").strip()
            addr = str(parsed.get("addr") or "").strip()
            path = str(parsed.get("path") or "/dns-query").strip() or "/dns-query"
            if not path.startswith("/"):
                path = "/" + path
            if hostname:
                url = f"https://{hostname}{path}"
                servers = validate_endpoints("doh", [url])
                host_ip = normalize_host_ip(addr, "doh") if addr else ""
            elif addr:
                ip_port = normalize_host_ip(addr, "doh")
                servers = validate_endpoints("doh", [f"https://{ip_port}{path}"])
            else:
                raise DnsConfigError("в DoH stamp нет hostname/addr")
            address = servers[0]
            supported = True
        elif proto_id in (0x03, 0x04):
            proto = "dot" if proto_id == 0x03 else "doq"
            hostname = str(parsed.get("hostname") or "").strip()
            addr = str(parsed.get("addr") or "").strip()
            if hostname:
                servers = validate_endpoints(proto, [hostname])
                host_ip = normalize_host_ip(addr, proto) if addr else ""
            elif addr:
                servers = validate_endpoints(proto, [addr])
            else:
                raise DnsConfigError("в stamp нет hostname/addr")
            address = servers[0]
            supported = True
        elif proto_id in (0x01, 0x05, 0x81, 0x85):
            if proto_id == 0x01:
                reason = "DNSCrypt не поддерживается SmartDNS"
                address = str(parsed.get("addr") or "")
            elif proto_id == 0x05:
                reason = "ODoH не поддерживается SmartDNS"
                address = str(parsed.get("hostname") or "") + str(parsed.get("path") or "")
            elif proto_id == 0x81:
                reason = "DNSCrypt relay не поддерживается SmartDNS"
                address = str(parsed.get("addr") or "")
            else:
                reason = "ODoH relay не поддерживается SmartDNS"
                address = str(parsed.get("hostname") or "") or str(parsed.get("addr") or "")
        else:
            reason = f"неизвестный протокол stamp 0x{proto_id:02x}"
    except DnsConfigError as exc:
        supported = False
        reason = str(exc)
        if not address:
            address = str(parsed.get("hostname") or "") or str(parsed.get("addr") or "")
    return {
        "name": name,
        "protocol": protocol,
        "protocol_label": label or (PROTOCOL_LABELS.get(protocol, "") if protocol else ""),
        "servers": servers,
        "host_ip": host_ip,
        "pins": [],
        "dnssec": bool(parsed.get("dnssec")),
        "address": address,
        "source": source,
        "supported": supported,
        "reason": reason,
    }


def parse_resolvers_md(text: str, source: str = "") -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    current_name = ""
    for line in text.splitlines():
        stripped = line.strip().lstrip("\ufeff").strip()
        if stripped.startswith("## "):
            current_name = stripped[3:].strip()
            continue
        if not stripped.startswith("sdns://"):
            continue
        stamp = stripped.split()[0]
        name = current_name or f"DNS #{len(items) + 1}"
        current_name = ""
        try:
            parsed = parse_dns_stamp(stamp)
        except DnsConfigError as exc:
            items.append({
                "name": name,
                "protocol": "",
                "protocol_label": "?",
                "servers": [],
                "host_ip": "",
                "pins": [],
                "dnssec": False,
                "address": stamp[:64],
                "source": source,
                "supported": False,
                "reason": str(exc),
            })
            continue
        items.append(_stamp_candidate(name, parsed, source))
    return items


def _fetch_text(url: str, timeout: float = 30.0) -> str:
    text = str(url or "").strip()
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise DnsConfigError(f"некорректный URL списка DNS: {url!r}")
    base = [
        "curl", "-fsSL", "--proto", "=https,http",
        "--connect-timeout", "6", "--max-time", str(int(timeout)),
        "--max-filesize", str(2 * 1024 * 1024),
    ]
    proc = _run([*base, text], timeout=timeout + 5.0)
    if proc.returncode != 0:
        proc = _run(
            [*base, "--socks5-hostname", "127.0.0.1:10809", text],
            timeout=timeout + 5.0,
        )
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-200:]
        raise DnsConfigError(f"не удалось скачать {text}: {detail or proc.returncode}")
    out = proc.stdout or ""
    if len(out.encode("utf-8", "replace")) > 2 * 1024 * 1024:
        raise DnsConfigError(f"список слишком большой: {text}")
    return out


def fetch_dns_lists(urls: list[str]) -> dict[str, Any]:
    clean_urls: list[str] = []
    for raw in urls or []:
        url = str(raw or "").strip()
        if not url:
            continue
        if len(url) > 2048:
            raise DnsConfigError("слишком длинный URL списка DNS")
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise DnsConfigError(f"некорректный URL списка DNS: {url!r}")
        if url not in clean_urls:
            clean_urls.append(url)
    if not clean_urls:
        raise DnsConfigError("укажите хотя бы один URL списка DNS")
    if len(clean_urls) > 10:
        raise DnsConfigError("слишком много URL (максимум 10)")
    items: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    sources: list[dict[str, Any]] = []
    for url in clean_urls:
        source_info: dict[str, Any] = {
            "url": url, "ok": False, "error": "", "total": 0,
            "supported": 0, "unsupported": 0,
        }
        try:
            text = _fetch_text(url)
            parsed_items = parse_resolvers_md(text, url)
            if not parsed_items:
                raise DnsConfigError("в списке не найдено записей sdns://")
        except DnsConfigError as exc:
            source_info["error"] = str(exc)
            sources.append(source_info)
            continue
        for item in parsed_items:
            key = (
                item.get("name"), item.get("protocol"),
                tuple(item.get("servers") or []), item.get("host_ip"),
            )
            if key in seen:
                continue
            seen.add(key)
            items.append(item)
        source_info.update({
            "ok": True,
            "total": len(parsed_items),
            "supported": sum(1 for x in parsed_items if x.get("supported")),
            "unsupported": sum(1 for x in parsed_items if not x.get("supported")),
        })
        sources.append(source_info)
    return {
        "ok": True,
        "items": items,
        "sources": sources,
        "totals": {
            "total": len(items),
            "supported": sum(1 for x in items if x.get("supported")),
            "unsupported": sum(1 for x in items if not x.get("supported")),
        },
    }


def probe_draft(
    protocol: str,
    values: list[str],
    *,
    host_ip: str = "",
    pins: list[str] | None = None,
    test_host: str = "example.com",
) -> dict[str, Any]:
    """Проверить черновик DNS-сервера (кнопка «Проверить» в форме добавления)."""
    proto = normalize_protocol(protocol)
    servers = validate_endpoints(proto, values)
    host_ip = normalize_host_ip(host_ip, proto)
    pin_list = normalize_pins(pins, proto)
    check = probe_profile(
        proto, servers, host_ip=host_ip, pins=pin_list, test_host=test_host
    )
    return {"ok": True, "check": check}


def _merge_apply_result(payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    for key in ("message", "policy", "policy_restored", "policy_actions",
                "warnings", "backup", "host_ip", "pins", "protocol",
                "protocol_label"):
        if key in result:
            payload[key] = result[key]
    return payload


def action_profile(action: str, profile_id: str) -> dict[str, Any]:
    data = _load_servers()
    entry = next((s for s in data.get("servers") or [] if s.get("id") == profile_id), None)
    if entry is None:
        raise DnsConfigError(f"DNS-сервер не найден: {profile_id}")
    if action == "activate":
        result = apply_profile(entry)
        data["active_id"] = entry["id"]
        _save_servers(data)
        payload = _payload(data)
        return _merge_apply_result(payload, result)
    if action == "delete":
        current = _payload(data)
        if profile_id == current.get("active_id"):
            raise DnsConfigError("нельзя удалить активный DNS — сначала подключите другой")
        data["servers"] = [s for s in data.get("servers") or [] if s.get("id") != profile_id]
        _save_servers(data)
        payload = _payload(data)
        payload["message"] = f"DNS-сервер «{entry.get('name') or profile_id}» удалён"
        return payload
    if action == "check":
        check = probe_profile(
            str(entry.get("protocol") or "dot"),
            list(entry.get("servers") or []),
            host_ip=str(entry.get("host_ip") or ""),
            pins=list(entry.get("pins") or []),
        )
        entry["last_check"] = check
        _save_servers(data)
        payload = _payload(data)
        payload["check"] = check
        if check.get("ok"):
            verdict = "OK"
        elif check.get("partial"):
            verdict = "частично"
        else:
            verdict = "ошибка"
        payload["message"] = f"Проверка DNS ({PROTOCOL_LABELS[str(entry.get('protocol'))]}): {verdict}"
        return payload
    raise DnsConfigError(f"неизвестное действие: {action}")


def check_unchecked_profiles() -> dict[str, Any]:
    """Проверить только профили без last_check (автопроверка при входе в DNS)."""
    data = _load_servers()
    entries = list(data.get("servers") or [])
    missing = [entry for entry in entries if not entry.get("last_check")]
    if missing:
        def run_one(entry: dict[str, Any]) -> None:
            protocol = normalize_protocol(entry.get("protocol") or "dot")
            entry["last_check"] = probe_profile(
                protocol,
                list(entry.get("servers") or []),
                host_ip=str(entry.get("host_ip") or ""),
                pins=list(entry.get("pins") or []),
            )

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(4, len(missing))
        ) as pool:
            list(pool.map(run_one, missing))
        _save_servers(data)
    payload = _payload(data)
    payload["checked"] = len(missing)
    payload["message"] = (
        f"Автопроверка DNS: проверено {len(missing)}"
        if missing else "Автопроверка DNS: непроверенных нет"
    )
    return payload


def init_engine() -> dict[str, Any]:
    data = _load_servers()
    entry = _resolve_active_entry(data)
    if entry is None:
        entries = data.get("servers") or []
        if not entries:
            raise DnsConfigError("в реестре нет DNS-серверов")
        entry = entries[0]
    data["active_id"] = entry["id"]
    _save_servers(data)
    result = apply_profile(entry)
    payload = _payload(data)
    return _merge_apply_result(payload, result)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DNS-серверы и SmartDNS для Smart VPN")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="состояние policy routing и SmartDNS")
    sub.add_parser("init", help="инициализировать SmartDNS активным профилем")
    sub.add_parser("list", help="список DNS-серверов (плитки)")
    sub.add_parser("check-unchecked",
                   help="проверить только профили без результата проверки")
    set_parser = sub.add_parser("set", help="применить DNS-серверы без записи в реестр")
    set_parser.add_argument("protocol")
    set_parser.add_argument("servers", nargs="+")
    set_parser.add_argument("--host-ip", default="", help="IP-адрес сервера (и порт)")
    set_parser.add_argument("--pin", action="append", default=[],
                            help="SPKI pin SHA-256 (можно несколько)")
    add_parser = sub.add_parser("add", help="добавить DNS-сервер в реестр")
    add_parser.add_argument("name")
    add_parser.add_argument("protocol")
    add_parser.add_argument("servers", nargs="+")
    add_parser.add_argument("--host-ip", default="", help="IP-адрес сервера (и порт)")
    add_parser.add_argument("--pin", action="append", default=[],
                            help="SPKI pin SHA-256 (можно несколько)")
    add_parser.add_argument("--dnssec", action="store_true",
                            help="сервер поддерживает DNSSEC (флаг профиля)")
    probe_parser = sub.add_parser("probe", help="проверить DNS-сервер без добавления")
    probe_parser.add_argument("--host-ip", default="", help="IP-адрес сервера (и порт)")
    probe_parser.add_argument("--pin", action="append", default=[],
                              help="SPKI pin SHA-256 (можно несколько)")
    probe_parser.add_argument("--test-domain", default="example.com",
                              help="домен для проверочного запроса (по умолчанию example.com)")
    probe_parser.add_argument("protocol")
    probe_parser.add_argument("servers", nargs="+")
    fetch_parser = sub.add_parser("fetch-list", help="загрузить список DNS из сети")
    fetch_parser.add_argument("urls", nargs="+")
    for action in ("activate", "delete", "check"):
        act_parser = sub.add_parser(action, help=f"действие «{action}» с DNS-сервером")
        act_parser.add_argument("id")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "status":
            data = get_status()
        elif args.cmd == "init":
            data = init_engine()
        elif args.cmd == "list":
            data = list_profiles()
        elif args.cmd == "check-unchecked":
            data = check_unchecked_profiles()
        elif args.cmd == "set":
            data = apply_servers(
                args.protocol, args.servers,
                host_ip=args.host_ip, pins=args.pin,
            )
        elif args.cmd == "add":
            data = add_profile(
                args.name, args.protocol, args.servers,
                host_ip=args.host_ip, pins=args.pin, dnssec=args.dnssec,
            )
        elif args.cmd == "probe":
            data = probe_draft(
                args.protocol, args.servers,
                host_ip=args.host_ip, pins=args.pin,
                test_host=args.test_domain,
            )
        elif args.cmd == "fetch-list":
            data = fetch_dns_lists(args.urls)
        else:
            data = action_profile(args.cmd, args.id)
    except DnsConfigError as exc:
        print(json.dumps({"ok": False, "error": str(exc), "kind": "bad"}, ensure_ascii=False))
        return 1
    except Exception as exc:  # noqa: BLE001 - отдаём причину в UI
        print(json.dumps({"ok": False, "error": f"dns-config: {exc}", "kind": "error"},
                         ensure_ascii=False))
        return 1
    print(json.dumps(data, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
