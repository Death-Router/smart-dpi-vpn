#!/usr/bin/env python3
"""dns-config — смена upstream DNS (systemd-resolved/DoT) из панели.

Запускается панелью через run_host от root. Подкоманды:

  status         — JSON: upstream в resolved, список в netplan и состояние
                   policy routing (ip rule 0x100 -> table 100, default-маршрут);
  set IP...      — сохранить DNS-серверы в netplan для WAN-интерфейса, применить
                   их в systemd-resolved (resolvectl dns), сбросить кэши и
                   проконтролировать побочный эффект: после смены DNS правило
                   fwmark 0x100 и маршрут table 100 должны остаться на месте,
                   иначе они восстанавливаются (vless-route-up.sh/ip rule/ip route).

netplan apply намеренно не вызывается: он перезапускает systemd-networkd и
сбрасывает runtime-правило ip rule (из-за этого ранее «отваливался» Telegram).
Конфигурация netplan сохраняется для следующих загрузок, а сейчас изменения
применяются к systemd-resolved через resolvectl без перезапуска сети.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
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
MAX_SERVERS = 4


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


def validate_servers(values: list[str]) -> list[str]:
    """Проверить список DNS-серверов и вернуть нормализованный уникальный список."""
    if not values:
        raise DnsConfigError("укажите хотя бы один DNS-сервер")
    if len(values) > MAX_SERVERS:
        raise DnsConfigError(f"слишком много DNS-серверов (максимум {MAX_SERVERS})")
    result: list[str] = []
    for raw in values:
        text = (raw or "").strip()
        if not text or "%" in text:
            raise DnsConfigError(f"некорректный IP-адрес DNS: {raw!r}")
        try:
            addr = ipaddress.ip_address(text)
        except ValueError as exc:
            raise DnsConfigError(f"некорректный IP-адрес DNS: {text}") from exc
        if addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_link_local:
            raise DnsConfigError(
                f"недопустимый DNS-адрес (loopback/0.0.0.0/multicast/link-local): {addr}"
            )
        norm = str(addr)
        if norm not in result:
            result.append(norm)
    if not result:
        raise DnsConfigError("укажите хотя бы один DNS-сервер")
    return result


def read_transport() -> str:
    try:
        return (TRANSPORT_FILE.read_text(encoding="utf-8", errors="replace").strip().lower()
                or "awg")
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
    # netplan set дополняет списки, поэтому сначала старый список обнулён (NULL).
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
    }


def set_servers(values: list[str]) -> dict[str, Any]:
    if not _is_root():
        raise DnsConfigError("нужен root")
    servers = validate_servers(values)
    wan = detect_wan()
    transport = read_transport()
    old_configured = netplan_get_dns(wan)
    backup = backup_netplan()

    def rollback() -> None:
        if not old_configured:
            return
        try:
            netplan_set_dns(wan, old_configured)
            _run([RESOLVECTL_BIN, "dns", wan, *old_configured], timeout=15.0)
            _run([RESOLVECTL_BIN, "flush-caches"], timeout=10.0)
            _run([SYSTEMCTL_BIN, "restart", "dnsmasq"], timeout=20.0)
        except Exception:  # noqa: BLE001 - rollback best effort
            pass

    try:
        netplan_set_dns(wan, servers)
        stored = netplan_get_dns(wan)
        if sorted(stored) != sorted(servers):
            raise DnsConfigError(
                f"netplan сохранил не тот список DNS: {stored!r} вместо {servers!r}"
            )
        proc = _run([RESOLVECTL_BIN, "dns", wan, *servers], timeout=15.0)
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
            raise DnsConfigError(f"resolvectl dns не сработал: {detail or proc.returncode}")
        _run([RESOLVECTL_BIN, "flush-caches"], timeout=10.0)
        warnings: list[str] = []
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
    message = "DNS применены: " + ", ".join(servers)
    if restored:
        message += " · policy routing восстановлен (" + ", ".join(enforced["actions"]) + ")"
    else:
        message += " · policy routing в порядке"
    return {
        "ok": True,
        "servers": servers,
        "wan_if": wan,
        "transport": transport,
        "upstream": read_upstream(),
        "configured": netplan_get_dns(wan),
        "dns_over_tls": _resolved_dot(),
        "backup": backup,
        "policy": policy,
        "policy_actions": enforced["actions"],
        "policy_restored": restored,
        "warnings": warnings,
        "message": message,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DNS upstream (systemd-resolved/DoT) для Smart VPN")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="текущие upstream DNS и состояние policy routing")
    set_parser = sub.add_parser("set", help="применить DNS-серверы")
    set_parser.add_argument("servers", nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "status":
            data = get_status()
        else:
            data = set_servers(args.servers)
    except DnsConfigError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    except Exception as exc:  # noqa: BLE001 - отдаём причину в UI
        print(json.dumps({"ok": False, "error": f"dns-config: {exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(data, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
