#!/usr/bin/env python3
"""Ограниченный host-agent для панели smart-dpi-vpn.

Работает как root на хосте и принимает JSON-запросы через Unix-сокет.
Панель запускается в непривилегированном контейнере без pid:host и без
монтирования всего корня: агент выполняет только явно разрешённые команды
и запись unit-файлов zapret2 по фиксированному списку.
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import re
import shutil
import signal
import socketserver
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

MAX_REQUEST = 2 * 1024 * 1024
MAX_TIMEOUT = 1800.0
DEFAULT_SOCKET = "/run/sdv-agent/agent.sock"
ENV_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

_UNIT_RE = re.compile(r"^[A-Za-z0-9@_.:-]{1,128}$")
_IFACE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,32}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,253}$")
_URL_RE = re.compile(r"^https?://[^\s\x00-\x1f]{8,2048}$")
_VERSION_RE = re.compile(r"^v?\d+(?:\.\d+)+$")
_TAG_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")

ALLOWED_UNITS = frozenset({
    "zapret2", "zapret2.service",
    "zapret2-list-update.service", "zapret2-list-update.timer",
    "amneziawg", "amneziawg.service",
    "vless-client", "vless-client.service",
    "retry-relay", "retry-relay.service",
    "vpn-core", "vpn-core.service", "vpn-core.timer",
    "vpn-dns-proxy", "vpn-dns-proxy.service",
    "smart-dns", "smart-dns.service",
    "dnsmasq", "dnsmasq.service",
    "systemd-resolved", "systemd-resolved.service",
    "nftables", "nftables.service",
    "docker", "docker.service",
    "smart-dpi-project-update", "smart-dpi-project-update.service",
    "smart-dpi-agent", "smart-dpi-agent.service",
})

CAT_PATHS = frozenset({
    "/run/retry-relay/status.json",
    "/run/retry-relay-watchdog/state.json",
    "/var/lib/smart-dpi-vpn/vpn/state.json",
    "/var/lib/smart-dpi-vpn/vpn/policy-state.json",
    "/var/lib/smart-dpi-vpn/vpn/domains.txt",
    "/etc/smart-dpi-vpn/split.env",
    "/opt/smartdns/VERSION",
    # совместимость этапа 1: старые пути — симлинки на новые
    "/var/lib/amnezia/vpn/state.json",
    "/var/lib/amnezia/vpn/policy-state.json",
    "/var/lib/amnezia/vpn/domains.txt",
    "/etc/amnezia/split.env",
})

UNIT_FILES = frozenset({
    "zapret2.service",
    "zapret2-list-update.service",
    "zapret2-list-update.timer",
})
UNIT_DIRS = (Path("/etc/systemd/system"), Path("/usr/lib/systemd/system"))
WRITE_HOST_PATHS = frozenset({
    "/etc/smart-dpi-vpn/hopeless.txt",
    "/etc/smart-dpi-vpn/awg/awg0.conf",
    "/var/lib/smart-dpi-vpn/vless/health.json",
    "/var/lib/smart-dpi-vpn/vless/active",
    # совместимость этапа 1
    "/etc/amnezia/hopeless.txt",
    "/etc/amnezia/amneziawg/awg0.conf",
    "/var/lib/amnezia/vless/health.json",
    "/var/lib/amnezia/vless/active",
})
WRITE_HOST_MODES = {
    "/etc/smart-dpi-vpn/hopeless.txt": 0o600,
    "/etc/smart-dpi-vpn/awg/awg0.conf": 0o600,
    "/var/lib/smart-dpi-vpn/vless/health.json": 0o600,
    "/var/lib/smart-dpi-vpn/vless/active": 0o644,
    "/var/lib/smart-dpi-vpn/vpn/state.json": 0o644,
    "/etc/amnezia/hopeless.txt": 0o600,
    "/etc/amnezia/amneziawg/awg0.conf": 0o600,
    "/var/lib/amnezia/vless/health.json": 0o600,
    "/var/lib/amnezia/vless/active": 0o644,
}
_VPN_ROOT_RE = r"/(?:var/lib/smart-dpi-vpn|var/lib/amnezia)"
_VPN_WRITE_RE = re.compile(
    rf"^{_VPN_ROOT_RE}/vpn/(?:"
    r"settings\.json|manual-domains\.txt|manual-ips\.txt|manual-hopeless\.txt|state\.json|"
    r"ping_list\.json|transport|[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.tmp"
    r")$"
)
_VPN_SUB_RE = re.compile(
    rf"^{_VPN_ROOT_RE}/vpn/subscriptions/[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}\.(?:yaml|yml)$"
)
_VPN_AWG_RE = re.compile(
    rf"^{_VPN_ROOT_RE}/vpn/awg/[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}\.conf$"
)
BACKUP_DIR = Path("/var/backups/zapret2")
ZAPRET_DB_PATH = Path("/var/lib/zapret2/zapret2.sqlite3")
ZAPRET_INSTALL_DIR = Path("/opt/zapret2")
ZAPRET_UPDATE_ROOT = Path("/var/lib/zapret2/update")
_ZAPRET_TREE_BACKUP_RE = re.compile(
    r"^zapret2\.(?:old|failed)\.\d{8}-\d{6}(?:-\d+)?$"
)

BASH_C_SCRIPTS = frozenset({
    (
        "systemctl stop retry-relay.service 2>/dev/null || true; "
        "systemctl stop vpn-core.timer vpn-core.service 2>/dev/null || true; "
        "nft delete table inet retry_relay 2>/dev/null || true; "
        "nft delete table inet vpn_hold 2>/dev/null || true; true"
    ),
    (
        "systemctl start vpn-core.timer 2>/dev/null || true; "
        "systemctl restart retry-relay.service 2>/dev/null || true"
    ),
    (
        "systemctl is-active --quiet retry-relay && "
        "ss -lnt 2>/dev/null | grep -q ':11080 ' && echo up || echo down"
    ),
    (
        "[ -f /var/lib/smart-dpi-vpn/retry-relay/intercept.enabled ] && "
        "/usr/local/sbin/retry-relay-nft.sh apply >/dev/null 2>&1 && "
        "nft list table inet retry_relay >/dev/null 2>&1 && echo on || echo off"
    ),
    (
        "[ -f /var/lib/amnezia/retry-relay/intercept.enabled ] && "
        "/usr/local/sbin/retry-relay-nft.sh apply >/dev/null 2>&1 && "
        "nft list table inet retry_relay >/dev/null 2>&1 && echo on || echo off"
    ),
    (
        "systemctl enable amneziawg >/dev/null 2>&1 || true; "
        "systemctl restart amneziawg"
    ),
    (
        "awg show awg0 latest-handshakes 2>/dev/null | "
        "awk '{print $NF}' | sort -n | tail -1"
    ),
})

_ALLOWED_INSTALL_SH = frozenset({
    "/usr/local/sbin/install.sh",
    "/opt/smart-dpi-vpn.src/packaging/install.sh",
    "/root/smart-dpi-vpn/packaging/install.sh",
})


class AgentPolicyError(RuntimeError):
    """Запрос не разрешён политикой агента."""


def _safe_text(value: Any, label: str, limit: int = 4096) -> str:
    if not isinstance(value, str):
        raise AgentPolicyError(f"{label}: ожидается строка")
    if len(value) > limit or "\x00" in value:
        raise AgentPolicyError(f"{label}: недопустимое значение")
    return value


def _arg_list(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > 128:
        raise AgentPolicyError("args: ожидается список строк")
    return [_safe_text(item, "arg", 4096) for item in value]


_LEGACY_VPN_SUB_PREFIXES = (
    "/var/lib/smart-dpi-vpn/vpn/subscriptions/",
    "/var/lib/amnezia/vpn/subscriptions/",
)
_LEGACY_VLESS_VPN_PREFIXES = (
    "/var/lib/smart-dpi-vpn/vless/",
    "/var/lib/smart-dpi-vpn/vpn/",
    "/var/lib/amnezia/vless/",
    "/var/lib/amnezia/vpn/",
)
_LEGACY_VPN_DIR_PREFIXES = (
    "/var/lib/smart-dpi-vpn/vpn/",
    "/var/lib/amnezia/vpn/",
)


def _valid_path(path: str, prefixes: tuple[str, ...]) -> bool:
    if "\x00" in path or ".." in path.split("/"):
        return False
    return any(path.startswith(prefix) for prefix in prefixes)


def _valid_subscription_source(source: str) -> bool:
    if _URL_RE.match(source):
        return True
    if source.startswith("file://"):
        return _valid_path(
            source[len("file://"):],
            _LEGACY_VPN_SUB_PREFIXES,
        )
    return _valid_path(
        source, _LEGACY_VPN_SUB_PREFIXES
    )


def _validate_systemctl(args: list[str]) -> list[str]:
    if args == ["daemon-reload"]:
        return ["systemctl", "daemon-reload"]
    if not args:
        raise AgentPolicyError("systemctl: пустые аргументы")
    action = args[0]
    if action == "show":
        allowed_props = {
            "ActiveState", "SubState", "UnitFileState", "ActiveEnterTimestamp",
        }
        if len(args) < 5 or "--" not in args:
            raise AgentPolicyError("systemctl show: неверный формат")
        sep = args.index("--")
        if sep != len(args) - 2 or len(args[sep + 1]) == 0:
            raise AgentPolicyError("systemctl show: неверный юнит")
        unit = args[-1]
        if unit not in ALLOWED_UNITS:
            raise AgentPolicyError(f"systemctl: юнит запрещён: {unit!r}")
        props = args[1:sep]
        if len(props) % 2:
            raise AgentPolicyError("systemctl show: неверные свойства")
        for index in range(0, len(props), 2):
            if props[index] != "-p" or props[index + 1] not in allowed_props:
                raise AgentPolicyError("systemctl show: свойство запрещено")
        return ["systemctl", *args]
    if action in {"start", "stop", "restart", "enable", "disable", "is-active",
                  "is-enabled", "reset-failed"}:
        rest = args[1:]
        if rest and rest[0] == "--":
            rest = rest[1:]
        quiet = False
        if rest and rest[0] == "--quiet" and action in {"is-active", "is-enabled"}:
            quiet = True
            rest = rest[1:]
        if len(rest) != 1 or rest[0] not in ALLOWED_UNITS:
            raise AgentPolicyError(f"systemctl {action}: неверный юнит")
        if action in {"is-active", "is-enabled"} and not quiet and rest[0] not in ALLOWED_UNITS:
            raise AgentPolicyError("systemctl: неверный юнит")
        return ["systemctl", *args]
    raise AgentPolicyError(f"systemctl: действие запрещено: {action!r}")


def _validate_journalctl(args: list[str]) -> list[str]:
    if len(args) == 7 and args[0] == "-u" and args[2] == "-n" \
            and args[4:] == ["--no-pager", "--output=short-iso", "-q"]:
        unit = args[1]
        if unit not in ALLOWED_UNITS or not args[3].isdigit():
            raise AgentPolicyError("journalctl: неверные аргументы")
        if not 1 <= int(args[3]) <= 2000:
            raise AgentPolicyError("journalctl: неверное число строк")
        return ["journalctl", *args]
    if len(args) == 7 and args[:2] == ["-t", "smart-vpn"] and args[2] == "-n" \
            and args[4:] == ["--no-pager", "--output=short", "-q"]:
        if not args[3].isdigit() or not 1 <= int(args[3]) <= 2000:
            raise AgentPolicyError("journalctl: неверное число строк")
        return ["journalctl", *args]
    raise AgentPolicyError("journalctl: команда запрещена")


def _validate_curl(args: list[str]) -> list[str]:
    if not args:
        raise AgentPolicyError("curl: пустые аргументы")
    urls: list[str] = []
    saw_config = False
    saw_output = False
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-s", "-4", "-sS", "-L"}:
            index += 1
            continue
        if arg in {"-o", "-m", "-w", "--socks5-hostname", "--interface", "-A", "-K", "-D"}:
            if index + 1 >= len(args):
                raise AgentPolicyError(f"curl: {arg} без значения")
            value = args[index + 1]
            if arg == "-o":
                if value != "/dev/null":
                    raise AgentPolicyError("curl: запись разрешена только в /dev/null")
                saw_output = True
            elif arg == "-m":
                if not value.isdigit() or not 1 <= int(value) <= 600:
                    raise AgentPolicyError("curl: неверный таймаут")
            elif arg == "-w":
                if value not in {"%{http_code}", "%{speed_download}"}:
                    raise AgentPolicyError("curl: неверный формат вывода")
            elif arg == "--socks5-hostname":
                if value != "127.0.0.1:10809":
                    raise AgentPolicyError("curl: разрешён только локальный SOCKS")
            elif arg == "--interface":
                if value not in {"awg0", "vless0"}:
                    raise AgentPolicyError("curl: неверный интерфейс")
            elif arg == "-A":
                if value != "vless-tool/1":
                    raise AgentPolicyError("curl: неверный User-Agent")
            elif arg == "-K":
                if not _valid_path(value, _LEGACY_VPN_DIR_PREFIXES):
                    raise AgentPolicyError("curl: конфиг вне разрешённого каталога")
                saw_config = True
            elif arg == "-D":
                if value != "-":
                    raise AgentPolicyError("curl: заголовки только в stdout")
            index += 2
            continue
        if arg.startswith("http://") or arg.startswith("https://"):
            if not _URL_RE.match(arg):
                raise AgentPolicyError("curl: неверный URL")
            urls.append(arg)
            index += 1
            continue
        raise AgentPolicyError(f"curl: аргумент запрещён: {arg!r}")
    if not saw_output:
        raise AgentPolicyError("curl: требуется -o /dev/null")
    if not urls and not saw_config:
        raise AgentPolicyError("curl: нет URL/конфига")
    if urls and saw_config:
        raise AgentPolicyError("curl: нельзя одновременно URL и -K")
    return ["curl", *args]


def _validate_python(args: list[str]) -> list[str]:
    if not args:
        raise AgentPolicyError("python3: нет скрипта")
    script, rest = args[0], args[1:]
    if script == "/usr/local/sbin/vless-tool.py":
        if not rest:
            raise AgentPolicyError("vless-tool: нет подкоманды")
        sub, tail = rest[0], rest[1:]
        if sub == "geo-ip":
            if len(tail) != 1 or not _HOST_RE.match(tail[0]) or tail[0].startswith("-"):
                raise AgentPolicyError("vless-tool geo-ip: неверный host")
            return ["/usr/bin/python3", script, sub, *tail]
        if sub == "ping":
            if not tail or not _valid_path(
                tail[0], _LEGACY_VLESS_VPN_PREFIXES
            ):
                raise AgentPolicyError("vless-tool ping: неверный путь")
            if not tail[0].endswith(".json"):
                raise AgentPolicyError("vless-tool ping: ожидается .json")
            i = 1
            while i < len(tail):
                opt = tail[i]
                if opt == "--json":
                    i += 1
                    continue
                if opt in {"--timeout", "--hy2-timeout", "--gap", "--limit",
                           "--concurrency"} and i + 1 < len(tail):
                    value = tail[i + 1]
                    if not re.fullmatch(r"\d+(?:\.\d+)?", value):
                        raise AgentPolicyError("vless-tool ping: неверное число")
                    i += 2
                    continue
                raise AgentPolicyError(f"vless-tool ping: аргумент запрещён: {opt!r}")
            return ["/usr/bin/python3", script, sub, *tail]
        if sub == "sub":
            if not tail:
                raise AgentPolicyError("vless-tool sub: нет источника")
            source = tail[0]
            if not (
                _valid_subscription_source(source)
                or (_valid_path(source, _LEGACY_VPN_DIR_PREFIXES)
                    and source.endswith((".txt", ".url", ".tmp", ".yaml", ".json")))
            ):
                raise AgentPolicyError("vless-tool sub: неверный источник")
            i = 1
            while i < len(tail):
                opt = tail[i]
                if opt == "--list":
                    i += 1
                    continue
                if opt == "--hwid" and i + 1 < len(tail):
                    hwid = tail[i + 1]
                    if len(hwid) > 128 or any(ch in hwid for ch in "\r\n\x00"):
                        raise AgentPolicyError("vless-tool sub: неверный HWID")
                    i += 2
                    continue
                raise AgentPolicyError(f"vless-tool sub: аргумент запрещён: {opt!r}")
            return ["/usr/bin/python3", script, sub, *tail]
        raise AgentPolicyError(f"vless-tool: подкоманда запрещена: {sub!r}")
    if script == "/usr/local/sbin/dns-config.py":
        if not rest or rest[0] not in {
            "list", "status", "check-unchecked", "add", "probe",
            "fetch-list", "activate", "delete", "check", "set",
        }:
            raise AgentPolicyError("dns-config: подкоманда запрещена")
        for value in rest:
            if len(value) > 2048 or "\r" in value or "\n" in value:
                raise AgentPolicyError("dns-config: недопустимый аргумент")
        return ["/usr/bin/python3", script, *rest]
    if script == "/usr/local/sbin/dns-monitor.py":
        if rest != ["--json"]:
            raise AgentPolicyError("dns-monitor: разрешён только --json")
        return ["/usr/bin/python3", script, *rest]
    if script == "/usr/local/sbin/vpn-core.py":
        if rest not in ([], ["--geo-refresh"]):
            raise AgentPolicyError("vpn-core: неверные аргументы")
        return ["/usr/bin/python3", script, *rest]
    raise AgentPolicyError(f"python3: скрипт запрещён: {script!r}")


def _validate_bash(args: list[str]) -> list[str]:
    if not args:
        raise AgentPolicyError("bash: нет аргументов")
    if args[0] == "-c":
        if len(args) != 2 or args[1] not in BASH_C_SCRIPTS:
            raise AgentPolicyError("bash -c: команда не разрешена")
        return ["bash", *args]
    script, rest = args[0], args[1:]
    if script == "/usr/local/sbin/vpn-restore-internet.sh":
        if rest:
            raise AgentPolicyError("vpn-restore-internet: аргументы запрещены")
        return ["bash", *args]
    if script == "/usr/local/sbin/vless-off.sh":
        if rest:
            raise AgentPolicyError("vless-off: аргументы запрещены")
        return ["bash", *args]
    if script == "/usr/local/sbin/vless-exit-geo.sh":
        if rest:
            raise AgentPolicyError("vless-exit-geo: аргументы запрещены")
        return ["bash", *args]
    if script == "/usr/local/sbin/vless-switch.sh":
        if not rest:
            raise AgentPolicyError("vless-switch: нет подкоманды")
        sub, tail = rest[0], rest[1:]
        if sub == "link" and len(tail) == 1:
            if not _valid_path(tail[0], _LEGACY_VLESS_VPN_PREFIXES):
                raise AgentPolicyError("vless-switch link: неверный путь")
            return ["bash", *args]
        if sub == "sub" and tail:
            source = tail[0]
            if not (
                _valid_subscription_source(source)
                or (_valid_path(source, _LEGACY_VPN_DIR_PREFIXES)
                    and source.endswith((".txt", ".url", ".tmp")))
            ):
                raise AgentPolicyError("vless-switch sub: неверный источник")
            i = 1
            while i < len(tail):
                opt = tail[i]
                if opt == "--index" and i + 1 < len(tail):
                    if not tail[i + 1].isdigit() or len(tail[i + 1]) > 8:
                        raise AgentPolicyError("vless-switch sub: неверный index")
                    i += 2
                    continue
                if opt == "--hwid" and i + 1 < len(tail):
                    hwid = tail[i + 1]
                    if len(hwid) > 128 or any(ch in hwid for ch in "\r\n\x00"):
                        raise AgentPolicyError("vless-switch sub: неверный HWID")
                    i += 2
                    continue
                raise AgentPolicyError("vless-switch sub: аргумент запрещён")
            return ["bash", *args]
        raise AgentPolicyError("vless-switch: команда запрещена")
    if script in _ALLOWED_INSTALL_SH and rest in (["check"], ["start"], ["stop"]):
        return ["bash", *args]
    if script == "/usr/local/sbin/awg-update.sh":
        if not rest or rest[0] != "install":
            raise AgentPolicyError("awg-update: разрешён только install")
        i = 1
        while i < len(rest):
            opt = rest[i]
            if opt in {"--tools-tag", "--go-tag"} and i + 1 < len(rest):
                if not _TAG_RE.match(rest[i + 1]):
                    raise AgentPolicyError("awg-update: неверный тег")
                i += 2
                continue
            if opt == "--tools-sha" and i + 1 < len(rest):
                if not _SHA256_RE.match(rest[i + 1]):
                    raise AgentPolicyError("awg-update: неверный sha256")
                i += 2
                continue
            raise AgentPolicyError("awg-update: аргумент запрещён")
        return ["bash", *args]
    if script in {
        "/usr/local/sbin/install-vless.sh",
        "/opt/smart-dpi-vpn.src/packaging/scripts/install-vless.sh",
    }:
        if len(rest) == 2 and rest[0] == "--ref" and _VERSION_RE.match(rest[1]):
            return ["bash", *args]
        if len(rest) == 4 and rest[:2] == ["--ref", rest[1]] \
                and rest[2] == "--sha256" and _SHA256_RE.match(rest[3]) \
                and _VERSION_RE.match(rest[1]):
            return ["bash", *args]
        raise AgentPolicyError("install-vless: неверные аргументы")
    if script in {
        "/usr/local/sbin/install-smartdns.sh",
        "/opt/smart-dpi-vpn.src/packaging/scripts/install-smartdns.sh",
    }:
        if len(rest) == 4 and rest[0] == "--ref" and _TAG_RE.match(rest[1]) \
                and rest[2] == "--sha256" and _SHA256_RE.match(rest[3]):
            return ["bash", *args]
        raise AgentPolicyError("install-smartdns: неверные аргументы")
    raise AgentPolicyError(f"bash: скрипт запрещён: {script!r}")


def _validate_command(tool: str, args: list[str]) -> list[str]:
    if not isinstance(tool, str) or not tool or "\x00" in tool:
        raise AgentPolicyError("некорректный tool")
    if tool == "systemctl":
        return _validate_systemctl(args)
    if tool == "journalctl":
        return _validate_journalctl(args)
    if tool == "cat":
        if len(args) != 1 or args[0] not in CAT_PATHS:
            raise AgentPolicyError("cat: файл запрещён")
        return ["cat", args[0]]
    if tool == "nft":
        if len(args) == 4 and args[:3] == ["list", "table", "inet"] \
                and args[3] in {"retry_relay", "awg_split"}:
            return ["nft", *args]
        raise AgentPolicyError("nft: команда запрещена")
    if tool == "ping":
        if len(args) >= 1:
            rest = args
            if rest[:4] == ["-c", "1", "-W", "2"]:
                rest = rest[4:]
                iface = ""
                if len(rest) == 3 and rest[0] == "-I":
                    iface, rest = rest[1], rest[2:]
                if iface and not _IFACE_RE.match(iface):
                    raise AgentPolicyError("ping: неверный интерфейс")
                if len(rest) == 1 and _HOST_RE.match(rest[0]) and not rest[0].startswith("-"):
                    return ["ping", *args]
        raise AgentPolicyError("ping: неверные аргументы")
    if tool == "resolvectl":
        if args == ["status"]:
            return ["resolvectl", "status"]
        raise AgentPolicyError("resolvectl: команда запрещена")
    if tool == "ip":
        if len(args) == 3 and args[:2] == ["link", "show"] and args[2] in {"vless0", "awg0"}:
            return ["ip", *args]
        raise AgentPolicyError("ip: команда запрещена")
    if tool == "awg":
        if args == ["--version"]:
            return ["awg", "--version"]
        if len(args) == 3 and args[0] == "show" and args[1] == "awg0" \
                and args[2] in {"latest-handshakes", "transfer"}:
            return ["awg", *args]
        raise AgentPolicyError("awg: команда запрещена")
    if tool == "amneziawg-go":
        if args == ["--version"]:
            return ["amneziawg-go", "--version"]
        raise AgentPolicyError("amneziawg-go: команда запрещена")
    if tool == "curl":
        return _validate_curl(args)
    if tool in {"python3", "/usr/bin/python3"}:
        return _validate_python(args)
    if tool == "bash":
        return _validate_bash(args)
    if tool == "systemd-run":
        if len(args) in (4, 6) and args[:4] == [
            "--unit=smart-dpi-project-update", "--collect", "bash",
            "/usr/local/sbin/update-project.sh",
        ]:
            if len(args) == 6 and args[4] == "--sha" and _HEX_SHA_RE.match(args[5]):
                return ["systemd-run", *args]
            if len(args) == 4:
                return ["systemd-run", *args]
        raise AgentPolicyError("systemd-run: команда запрещена")
    if tool == "/usr/local/sbin/vpn-policy-ctl.sh":
        if args == ["apply"]:
            return [tool, "apply"]
        raise AgentPolicyError("vpn-policy-ctl: команда запрещена")
    if tool == "/opt/zapret2/nfq2/nfqws2":
        if args == ["--version"]:
            return [tool, "--version"]
        if args and (args[0] == "--dry-run" or args[0].startswith("--intercept=")):
            for arg in args:
                if "\x00" in arg or "\n" in arg or "\r" in arg or len(arg) > 4096:
                    raise AgentPolicyError("nfqws2: недопустимый аргумент")
            return [tool, *args]
        raise AgentPolicyError("nfqws2: разрешён только dry-run/--version")
    if tool == "/opt/sing-box/sing-box":
        if args == ["version"]:
            return [tool, "version"]
        raise AgentPolicyError("sing-box: команда запрещена")
    if tool == "/opt/smartdns/smartdns":
        if args == ["-v"]:
            return [tool, "-v"]
        raise AgentPolicyError("smartdns: команда запрещена")
    if re.fullmatch(
        r"/var/lib/zapret2/update/[A-Za-z0-9._/-]+/nfqws2", tool
    ) and ".." not in tool.split("/") and args == ["--version"]:
        return [tool, "--version"]
    raise AgentPolicyError(f"tool запрещён: {tool!r}")


def validate_command(tool: str, args: list[str]) -> list[str]:
    return _validate_command(tool, args)


def write_unit(name: str, content: str) -> dict[str, Any]:
    if name not in UNIT_FILES:
        raise AgentPolicyError(f"unit запрещён: {name!r}")
    if not isinstance(content, str) or "\x00" in content or len(content) > 1_000_000:
        raise AgentPolicyError("write_unit: недопустимое содержимое")
    target: Path | None = None
    for base in UNIT_DIRS:
        candidate = base / name
        if candidate.exists() or candidate.is_symlink():
            target = candidate
            break
    if target is None or target.is_symlink() or not target.is_file():
        raise AgentPolicyError(f"write_unit: unit не найден: {name}")
    target_dir = target.parent
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=target_dir,
            prefix=f".{name}.", suffix=".tmp", delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(content)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, target)
    except OSError as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise AgentPolicyError(f"write_unit: ошибка записи: {exc}") from exc
    return {"ok": True}


def _write_host_path_allowed(path: str) -> bool:
    if path in WRITE_HOST_PATHS:
        return True
    return bool(
        _VPN_WRITE_RE.match(path)
        or _VPN_SUB_RE.match(path)
        or _VPN_AWG_RE.match(path)
    )


def write_host_file(path: str, content: Any) -> dict[str, Any]:
    """Записать один из фиксированных конфигов Amnezia без доступа к каталогу."""
    if not _write_host_path_allowed(path):
        raise AgentPolicyError(f"write_host_file: путь запрещён: {path!r}")
    if not isinstance(content, str) or "\x00" in content or len(content) > 1_000_000:
        raise AgentPolicyError("write_host_file: недопустимое содержимое")
    target = Path(path)
    if target.is_symlink() or not target.parent.is_dir():
        raise AgentPolicyError(f"write_host_file: недопустимый путь: {path}")
    if target.exists() and not target.is_file():
        raise AgentPolicyError(f"write_host_file: не файл: {path}")
    mode = WRITE_HOST_MODES.get(path, 0o600)
    if target.name == "hopeless.txt" and target.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = target.with_name(f"{target.name}.bak.{stamp}")
        counter = 1
        while backup.exists():
            backup = target.with_name(f"{target.name}.bak.{stamp}-{counter}")
            counter += 1
        try:
            shutil.copy2(target, backup)
        except OSError as exc:
            raise AgentPolicyError(
                f"write_host_file: не удалось создать бэкап: {exc}"
            ) from exc
        try:
            candidates = sorted(
                (p for p in target.parent.glob(f"{target.name}.bak.*") if p.is_file()),
                key=lambda item: item.name, reverse=True,
            )
            for old in candidates[10:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=target.parent,
            prefix=f".{target.name}.", suffix=".tmp", delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(content)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, target)
    except OSError as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise AgentPolicyError(f"write_host_file: ошибка записи: {exc}") from exc
    return {"ok": True}


def _write_backup_file(path: Path, data: bytes, mode: int = 0o600) -> None:
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(data)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except OSError as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise AgentPolicyError(f"ошибка записи бэкапа: {exc}") from exc


def backup_snapshot(content: Any, keep: Any) -> dict[str, Any]:
    """Создать SQLite-снимок и config-архив в /var/backups/zapret2."""
    if not isinstance(content, str) or "\x00" in content or len(content) > 1_000_000:
        raise AgentPolicyError("backup_snapshot: недопустимое содержимое config")
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 100:
        raise AgentPolicyError("backup_snapshot: недопустимый keep")
    source = Path(ZAPRET_DB_PATH)
    if not source.is_file():
        raise AgentPolicyError(f"backup_snapshot: нет БД {source}")
    directory = Path(BACKUP_DIR)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        if not directory.is_dir() or directory.is_symlink():
            raise AgentPolicyError("backup_snapshot: недопустимый каталог бэкапов")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        suffix = ""
        counter = 1
        while (
            (directory / f"data-{stamp}{suffix}.sqlite3").exists()
            or (directory / f"config-{stamp}{suffix}").exists()
            or (directory / f"data-{stamp}{suffix}.sqlite3.tmp").exists()
        ):
            suffix = f"-{counter}"
            counter += 1
        data_name = f"data-{stamp}{suffix}.sqlite3"
        config_name = f"config-{stamp}{suffix}"
        data_path = directory / data_name
        config_path = directory / config_name
        tmp = directory / (data_name + ".tmp")
        tmp.unlink(missing_ok=True)
        src = sqlite3.connect(str(source), timeout=10.0)
        try:
            dst = sqlite3.connect(str(tmp))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        os.chmod(tmp, 0o600)
        os.replace(tmp, data_path)
        _write_backup_file(config_path, content.encode("utf-8"), 0o600)
    except AgentPolicyError:
        raise
    except (OSError, sqlite3.Error) as exc:
        for path in (locals().get("tmp"), locals().get("data_path"),
                     locals().get("config_path")):
            if isinstance(path, Path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        raise AgentPolicyError(f"backup_snapshot: ошибка: {exc}") from exc
    data_re = re.compile(r"^data-(\d{8}-\d{6}(?:-\d+)?)\.sqlite3$")
    cfg_re = re.compile(r"^config-(\d{8}-\d{6}(?:-\d+)?)$")
    try:
        snapshots: list[tuple[float, str, Path]] = []
        for path in directory.iterdir():
            if not path.is_file():
                continue
            match = data_re.match(path.name)
            if match:
                snapshots.append((path.stat().st_mtime, match.group(1), path))
        snapshots.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _mtime, snapshot_stamp, path in snapshots[keep:]:
            try:
                path.unlink()
            except OSError:
                continue
            paired = directory / f"config-{snapshot_stamp}"
            try:
                paired.unlink(missing_ok=True)
            except OSError:
                pass
        for path in list(directory.iterdir()):
            if not path.is_file():
                continue
            match = cfg_re.match(path.name)
            if match and not (directory / f"data-{match.group(1)}.sqlite3").exists():
                try:
                    path.unlink()
                except OSError:
                    pass
    except OSError:
        pass
    return {
        "data": data_name,
        "config": config_name,
        "size": data_path.stat().st_size,
    }


def backup_zapret2_install(version: Any) -> dict[str, Any]:
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", version):
        raise AgentPolicyError("backup_zapret2_install: недопустимая версия")
    source = Path(ZAPRET_INSTALL_DIR)
    if not source.is_dir():
        raise AgentPolicyError(f"backup_zapret2_install: нет каталога {source}")
    directory = Path(BACKUP_DIR)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        if not directory.is_dir() or directory.is_symlink():
            raise AgentPolicyError("backup_zapret2_install: недопустимый каталог")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        name = f"zapret2-{version}-{stamp}.tar.gz"
        target = directory / name
        counter = 1
        while target.exists():
            target = directory / f"zapret2-{version}-{stamp}-{counter}.tar.gz"
            counter += 1
        fd, tmp_name = tempfile.mkstemp(
            dir=directory, prefix=".zapret2-backup-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "wb") as raw:
                with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                    archive.add(source, arcname=source.name)
            if os.path.getsize(tmp_name) <= 0:
                raise AgentPolicyError("backup_zapret2_install: пустой архив")
            with tarfile.open(tmp_name, "r:gz") as archive:
                if not archive.getmembers():
                    raise AgentPolicyError("backup_zapret2_install: пустой архив")
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except AgentPolicyError:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise AgentPolicyError(f"backup_zapret2_install: ошибка: {exc}") from exc
    return {"name": target.name}


def prune_zapret2_backups(keep: Any) -> dict[str, Any]:
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 100:
        raise AgentPolicyError("prune_zapret2_backups: недопустимый keep")
    directory = Path(BACKUP_DIR)
    if not directory.is_dir():
        return {"removed": []}
    items: list[tuple[float, Path]] = []
    try:
        for path in directory.glob("zapret2-*.tar.gz"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                items.append((path.stat().st_mtime, path))
            except OSError:
                continue
    except OSError:
        return {"removed": []}
    items.sort(key=lambda pair: pair[0], reverse=True)
    removed: list[str] = []
    for _mtime, old in items[keep:]:
        try:
            old.unlink()
            removed.append(old.name)
        except OSError:
            continue
    return {"removed": removed}


def backup_units(names: Any) -> dict[str, Any]:
    if not isinstance(names, list) or not names or len(names) > len(UNIT_FILES):
        raise AgentPolicyError("backup_units: недопустимый список unit")
    clean: list[str] = []
    for name in names:
        if not isinstance(name, str) or name not in UNIT_FILES:
            raise AgentPolicyError(f"backup_units: unit запрещён: {name!r}")
        if name not in clean:
            clean.append(name)
    directory = Path(BACKUP_DIR)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        if not directory.is_dir() or directory.is_symlink():
            raise AgentPolicyError("backup_units: недопустимый каталог")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target_dir = directory / f"units-{stamp}"
        counter = 1
        while target_dir.exists():
            target_dir = directory / f"units-{stamp}-{counter}"
            counter += 1
        target_dir.mkdir(parents=True, exist_ok=False)
    except AgentPolicyError:
        raise
    except OSError as exc:
        raise AgentPolicyError(f"backup_units: ошибка: {exc}") from exc
    copied: list[str] = []
    try:
        for name in clean:
            source: Path | None = None
            for base in UNIT_DIRS:
                candidate = base / name
                if candidate.exists() or candidate.is_symlink():
                    source = candidate
                    break
            if source is None or source.is_symlink() or not source.is_file():
                continue
            shutil.copy2(source, target_dir / name)
            copied.append(name)
    except OSError as exc:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise AgentPolicyError(f"backup_units: ошибка: {exc}") from exc
    if not copied:
        shutil.rmtree(target_dir, ignore_errors=True)
        raise AgentPolicyError("backup_units: unit-файлы не найдены")
    return {"directory": target_dir.name, "files": copied}


def delete_host_file(path: Any) -> dict[str, Any]:
    if not isinstance(path, str) or not _write_host_path_allowed(path):
        raise AgentPolicyError(f"delete_host_file: путь запрещён: {path!r}")
    target = Path(path)
    if target.is_symlink():
        raise AgentPolicyError(f"delete_host_file: симлинк запрещён: {path}")
    try:
        removed = target.exists()
        target.unlink(missing_ok=True)
    except OSError as exc:
        raise AgentPolicyError(f"delete_host_file: ошибка удаления: {exc}") from exc
    return {"ok": True, "removed": removed}


def write_zapret2_config(content: Any) -> dict[str, Any]:
    """Записать runtime-копию /opt/zapret2/config (SQLite остаётся истиной)."""
    if not isinstance(content, str) or "\x00" in content or len(content) > 1_000_000:
        raise AgentPolicyError("write_zapret2_config: недопустимое содержимое")
    target = Path(ZAPRET_INSTALL_DIR) / "config"
    if target.is_symlink() or not target.parent.is_dir():
        raise AgentPolicyError("write_zapret2_config: недопустимый путь config")
    if target.exists() and not target.is_file():
        raise AgentPolicyError("write_zapret2_config: config не является файлом")
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=target.parent,
            prefix=".config.", suffix=".tmp", delete=False,
        ) as handle:
            tmp_name = handle.name
            handle.write(content)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    except OSError as exc:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise AgentPolicyError(f"write_zapret2_config: ошибка записи: {exc}") from exc
    return {"ok": True}


def _move_dir_children(source: Path, target: Path) -> None:
    for entry in list(source.iterdir()):
        destination = target / entry.name
        if destination.exists() or destination.is_symlink():
            if destination.is_dir() and not destination.is_symlink():
                shutil.rmtree(destination)
            else:
                destination.unlink()
        try:
            os.replace(entry, destination)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            shutil.move(str(entry), str(destination))


def install_zapret2_tree(source_path: Any) -> dict[str, Any]:
    """Заменить содержимое /opt/zapret2 подготовленным деревом из staging.

    Каталог /opt/zapret2 сохраняет inode: контейнер видит обновление через
    read-only bind-mount без перезапуска/потери пути.
    """
    if not isinstance(source_path, str) or "\x00" in source_path:
        raise AgentPolicyError("install_zapret2_tree: недопустимый путь")
    source = Path(source_path)
    root = Path(ZAPRET_UPDATE_ROOT)
    if not source.is_absolute() or ".." in source.parts:
        raise AgentPolicyError("install_zapret2_tree: недопустимый путь")
    try:
        relative = source.relative_to(root)
    except ValueError as exc:
        raise AgentPolicyError("install_zapret2_tree: путь вне staging") from exc
    if len(relative.parts) != 2 or relative.parts[1] != "new":
        raise AgentPolicyError("install_zapret2_tree: ожидается <stage>/new")
    install = Path(ZAPRET_INSTALL_DIR)
    if install.is_symlink() or not install.is_dir():
        raise AgentPolicyError("install_zapret2_tree: нет каталога установки")
    if source.is_symlink() or not source.is_dir():
        raise AgentPolicyError("install_zapret2_tree: нет нового дерева")
    if not (source / "config").is_file():
        raise AgentPolicyError("install_zapret2_tree: в новом дереве нет config")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    old = install.parent / f"{install.name}.old.{stamp}"
    counter = 1
    while old.exists():
        old = install.parent / f"{install.name}.old.{stamp}-{counter}"
        counter += 1
    try:
        old.mkdir(parents=False, exist_ok=False)
    except OSError as exc:
        raise AgentPolicyError(f"install_zapret2_tree: не удалось создать {old.name}: {exc}") from exc
    try:
        _move_dir_children(install, old)
        try:
            _move_dir_children(source, install)
        except Exception:
            for entry in list(install.iterdir()):
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    try:
                        entry.unlink()
                    except OSError:
                        pass
            _move_dir_children(old, install)
            raise
    except Exception as exc:
        shutil.rmtree(old, ignore_errors=True)
        if isinstance(exc, AgentPolicyError):
            raise
        raise AgentPolicyError(f"install_zapret2_tree: ошибка замены: {exc}") from exc
    return {"ok": True, "old": old.name}


def rollback_zapret2_tree(old_name: Any) -> dict[str, Any]:
    if not isinstance(old_name, str) or not _ZAPRET_TREE_BACKUP_RE.match(old_name):
        raise AgentPolicyError("rollback_zapret2_tree: недопустимое имя бэкапа")
    install = Path(ZAPRET_INSTALL_DIR)
    old = install.parent / old_name
    if old.is_symlink() or not old.is_dir():
        raise AgentPolicyError("rollback_zapret2_tree: старый каталог не найден")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    failed = install.parent / f"{install.name}.failed.{stamp}"
    counter = 1
    while failed.exists():
        failed = install.parent / f"{install.name}.failed.{stamp}-{counter}"
        counter += 1
    try:
        failed.mkdir(parents=False, exist_ok=False)
    except OSError as exc:
        raise AgentPolicyError(f"rollback_zapret2_tree: не удалось создать {failed.name}: {exc}") from exc
    try:
        _move_dir_children(install, failed)
        try:
            _move_dir_children(old, install)
        except Exception:
            _move_dir_children(failed, install)
            raise
        shutil.rmtree(old, ignore_errors=True)
    except Exception as exc:
        shutil.rmtree(failed, ignore_errors=True)
        if isinstance(exc, AgentPolicyError):
            raise
        raise AgentPolicyError(f"rollback_zapret2_tree: ошибка отката: {exc}") from exc
    return {"ok": True, "failed": failed.name}


def cleanup_zapret2_backup(name: Any) -> dict[str, Any]:
    if not isinstance(name, str) or not _ZAPRET_TREE_BACKUP_RE.match(name):
        raise AgentPolicyError("cleanup_zapret2_backup: недопустимое имя")
    install = Path(ZAPRET_INSTALL_DIR)
    target = install.parent / name
    if target.is_symlink():
        raise AgentPolicyError("cleanup_zapret2_backup: симлинк запрещён")
    if not target.exists():
        return {"ok": True, "removed": False}
    if not target.is_dir():
        raise AgentPolicyError("cleanup_zapret2_backup: не каталог")
    try:
        shutil.rmtree(target)
    except OSError as exc:
        raise AgentPolicyError(f"cleanup_zapret2_backup: ошибка: {exc}") from exc
    return {"ok": True, "removed": True}


def execute_command(tool: str, args: list[str], timeout: float = 20.0) -> dict[str, Any]:
    cmd = validate_command(tool, args)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
            cwd="/",
            env={"PATH": ENV_PATH, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
        )
    except subprocess.TimeoutExpired:
        return {"returncode": 124, "stdout": "", "stderr": f"timeout {timeout:g}s"}
    except OSError as exc:
        return {"returncode": 127, "stdout": "", "stderr": str(exc)}
    return {
        "returncode": proc.returncode,
        "stdout": proc.stdout or "",
        "stderr": proc.stderr or "",
    }


def handle_request(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"error": "некорректный JSON-запрос"}
    try:
        op = payload.get("op")
        if op == "write_unit":
            return write_unit(str(payload.get("name") or ""), payload.get("content"))
        if op == "write_host_file":
            return write_host_file(
                str(payload.get("path") or ""), payload.get("content")
            )
        if op == "backup_snapshot":
            return backup_snapshot(
                payload.get("content"), payload.get("keep")
            )
        if op == "backup_zapret2_install":
            return backup_zapret2_install(payload.get("version"))
        if op == "prune_zapret2_backups":
            return prune_zapret2_backups(payload.get("keep"))
        if op == "backup_units":
            return backup_units(payload.get("names"))
        if op == "delete_host_file":
            return delete_host_file(payload.get("path"))
        if op == "write_zapret2_config":
            return write_zapret2_config(payload.get("content"))
        if op == "install_zapret2_tree":
            return install_zapret2_tree(payload.get("source"))
        if op == "rollback_zapret2_tree":
            return rollback_zapret2_tree(payload.get("old"))
        if op == "cleanup_zapret2_backup":
            return cleanup_zapret2_backup(payload.get("name"))
        if op is not None:
            raise AgentPolicyError(f"операция запрещена: {op!r}")
        tool = payload.get("tool")
        if not isinstance(tool, str):
            raise AgentPolicyError("tool: ожидается строка")
        args = _arg_list(payload.get("args") or [])
        timeout_raw = payload.get("timeout", 20.0)
        if isinstance(timeout_raw, bool):
            raise AgentPolicyError("timeout: неверное значение")
        try:
            timeout = float(timeout_raw)
        except (TypeError, ValueError) as exc:
            raise AgentPolicyError("timeout: неверное значение") from exc
        if not (0.1 <= timeout <= MAX_TIMEOUT):
            raise AgentPolicyError("timeout вне допустимого диапазона")
        return execute_command(tool, args, timeout)
    except AgentPolicyError as exc:
        return {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - агент всегда отвечает JSON
        return {"error": f"внутренняя ошибка агента: {exc}"}


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        line = self.rfile.readline(MAX_REQUEST + 1)
        if len(line) > MAX_REQUEST:
            response: dict[str, Any] = {"error": "запрос слишком большой"}
        else:
            try:
                payload = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                payload = None
            response = handle_request(payload)
        data = (json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self.wfile.write(data)
        except OSError:
            pass


class HostAgentServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="smart-dpi-vpn host agent")
    parser.add_argument("--socket", default=DEFAULT_SOCKET)
    args = parser.parse_args(argv)
    socket_path = Path(args.socket)
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if socket_path.exists() or socket_path.is_socket():
            socket_path.unlink()
    except OSError:
        pass
    server = HostAgentServer(str(socket_path), _Handler)
    os.chmod(socket_path, 0o660)

    def _stop(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        try:
            socket_path.unlink()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
