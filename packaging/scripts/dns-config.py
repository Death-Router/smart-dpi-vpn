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
import concurrent.futures
import hashlib
import ipaddress
import json
import os
import random
import re
import shutil
import socket
import struct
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
SERVERS_FILE = Path(os.getenv("DNS_SERVERS_FILE", "/var/lib/amnezia/vpn/dns-servers.json"))
MAX_SERVERS = 4

DEFAULT_PROFILES = (
    ("Яндекс DNS", ["77.88.8.8", "77.88.8.1"]),
    ("Cloudflare DNS", ["1.1.1.1", "1.0.0.1"]),
    ("Google DNS", ["8.8.8.8", "8.8.4.4"]),
    ("Quad9", ["9.9.9.9", "149.112.112.112"]),
)
KNOWN_NAMES = {
    "77.88.8.8": "Яндекс DNS", "1.1.1.1": "Cloudflare DNS",
    "8.8.8.8": "Google DNS", "9.9.9.9": "Quad9",
    "208.67.222.222": "OpenDNS",
}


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


# --- реестр DNS-серверов (плитки в UI, как VPN-серверы) ----------------------

def _profile_id(ips: list[str]) -> str:
    digest = hashlib.sha1(",".join(sorted(ips)).encode("utf-8")).hexdigest()[:10]
    return f"dns-{digest}"


def _guess_name(ips: list[str]) -> str:
    for ip in ips:
        if ip in KNOWN_NAMES:
            return KNOWN_NAMES[ip]
    return f"DNS {ips[0]}" if ips else "DNS"


def _load_servers() -> dict[str, Any]:
    data: dict[str, Any] = {}
    try:
        raw = json.loads(SERVERS_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("servers"), list):
            data = raw
    except (OSError, ValueError):
        data = {}
    if not isinstance(data.get("servers"), list) or not data["servers"]:
        now = int(time.time())
        seeded = []
        for name, ips in DEFAULT_PROFILES:
            try:
                norm = validate_servers(list(ips))
            except DnsConfigError:
                continue
            seeded.append({
                "id": _profile_id(norm), "name": name, "ips": norm,
                "created_at": now, "last_check": None,
            })
        data = {"version": 1, "servers": seeded}
    return data


def _save_servers(data: dict[str, Any]) -> None:
    try:
        SERVERS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SERVERS_FILE.with_name(
            SERVERS_FILE.name + f".{os.getpid()}.tmp"
        )
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.chmod(tmp, 0o600)
        os.replace(tmp, SERVERS_FILE)
    except OSError as exc:
        raise DnsConfigError(f"не удалось сохранить реестр DNS: {exc}") from exc


def _dns_query_packet(domain: str = "example.com") -> bytes:
    qname = b"".join(
        bytes([len(part)]) + part.encode("ascii")
        for part in domain.strip(".").split(".")
    ) + b"\0"
    return struct.pack(">HHHHHH", random.randrange(0, 65536), 0x0100, 1, 0, 0, 0) \
        + qname + struct.pack(">HH", 1, 1)


def _skip_dns_name(data: bytes, off: int) -> int:
    while off < len(data):
        length = data[off]
        if length == 0:
            return off + 1
        if length & 0xC0 == 0xC0:
            return off + 2
        off += 1 + length
    raise ValueError("bad dns name")


def _parse_dns_answer(data: bytes) -> tuple[int, int]:
    if len(data) < 12:
        raise ValueError("short dns response")
    rcode = data[3] & 0x0F
    qd, an = struct.unpack(">HH", data[4:8])
    off = 12
    for _ in range(qd):
        off = _skip_dns_name(data, off) + 4
    answers = 0
    for _ in range(an):
        off = _skip_dns_name(data, off)
        if off + 10 > len(data):
            break
        typ, _cls, _ttl, rdlen = struct.unpack(">HHIH", data[off:off + 10])
        off += 10 + rdlen
        if typ in (1, 28):
            answers += 1
    return rcode, answers


def probe_server(ip: str, timeout: float = 2.5) -> dict[str, Any]:
    """Проверить DNS-сервер: UDP/53 A-запрос example.com и TCP-порт DoT/853."""
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    udp: dict[str, Any] = {"ok": False, "status": "timeout", "ms": None}
    last: dict[str, Any] = udp
    for _ in range(2):
        started = time.monotonic()
        sock = socket.socket(family, socket.SOCK_DGRAM)
        try:
            sock.settimeout(timeout)
            sock.sendto(_dns_query_packet(), (ip, 53))
            data, _ = sock.recvfrom(4096)
            ms = int(round((time.monotonic() - started) * 1000))
            rcode, answers = _parse_dns_answer(data)
            if rcode == 0 and answers > 0:
                udp = {"ok": True, "status": "ok", "ms": ms}
                last = udp
                break
            last = {"ok": False, "status": f"rcode{rcode}" if rcode else "nodata", "ms": ms}
        except socket.timeout:
            udp = {"ok": False, "status": "timeout",
                   "ms": int(round((time.monotonic() - started) * 1000))}
            last = udp
        except (OSError, ValueError):
            udp = {"ok": False, "status": "error",
                   "ms": int(round((time.monotonic() - started) * 1000))}
            last = udp
            break
        finally:
            sock.close()
    dot_ok = False
    dot_ms = None
    started = time.monotonic()
    try:
        conn = socket.create_connection((ip, 853), timeout=min(timeout, 2.0))
        dot_ms = int(round((time.monotonic() - started) * 1000))
        conn.close()
        dot_ok = True
    except OSError:
        pass
    return {
        "ip": ip, "ok": bool(last.get("ok")), "status": last.get("status"),
        "ms": last.get("ms"), "dot_ok": dot_ok, "dot_ms": dot_ms,
    }


def probe_profile(ips: list[str]) -> dict[str, Any]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(4, len(ips)))) as pool:
        results = list(pool.map(probe_server, ips))
    healthy = [r for r in results if r.get("ok")]
    full = [r for r in results if r.get("ok") and r.get("dot_ok")]
    ms_values = [int(r["ms"]) for r in results if isinstance(r.get("ms"), int)]
    dot_values = [int(r["dot_ms"]) for r in results if isinstance(r.get("dot_ms"), int)]
    return {
        "at": int(time.time()),
        "ok": bool(full),
        "partial": bool(healthy) and len(full) < len(results),
        "dot_ok": any(r.get("dot_ok") for r in results),
        "ms": min(ms_values) if ms_values else None,
        "dot_ms": min(dot_values) if dot_values else None,
        "results": results,
    }


def _payload() -> dict[str, Any]:
    status = get_status()
    wan = status["wan_if"]
    configured = status["configured"]
    upstream = status["upstream"]
    active_ips = configured or upstream
    data = _load_servers()
    active_id = None
    for entry in data["servers"]:
        if active_ips and sorted(entry.get("ips") or []) == sorted(active_ips):
            active_id = entry.get("id")
            break
    if active_ips and active_id is None:
        norm = validate_servers(list(active_ips))
        entry = {
            "id": _profile_id(norm), "name": _guess_name(norm), "ips": norm,
            "created_at": int(time.time()), "last_check": None,
        }
        data["servers"].append(entry)
        _save_servers(data)
        active_id = entry["id"]
    tiles = []
    for entry in data["servers"]:
        ips = list(entry.get("ips") or [])
        active = bool(active_ips) and sorted(ips) == sorted(active_ips)
        tiles.append({
            "id": entry.get("id"), "name": entry.get("name") or _guess_name(ips),
            "ips": ips, "active": active,
            "created_at": int(entry.get("created_at") or 0),
            "last_check": entry.get("last_check"),
        })
    if active_id is None:
        active_id = next((t["id"] for t in tiles if t["active"]), None)
    return {
        "ok": True,
        "servers": tiles,
        "active_id": active_id,
        "counts": {
            "total": len(tiles),
            "active": 1 if active_id else 0,
            "reserve": len(tiles) - (1 if active_id else 0),
        },
        "upstream": upstream,
        "configured": configured,
        "dns_over_tls": status["dns_over_tls"],
        "policy": status["policy"],
        "wan_if": wan,
        "transport": status["transport"],
    }


def list_profiles() -> dict[str, Any]:
    return _payload()


def add_profile(name: str, values: list[str]) -> dict[str, Any]:
    servers = validate_servers(values)
    clean_name = " ".join(str(name or "").split())[:64].strip(" -")
    if not clean_name:
        clean_name = _guess_name(servers)
    data = _load_servers()
    if any(sorted(s.get("ips") or []) == sorted(servers) for s in data["servers"]):
        raise DnsConfigError("DNS с такими адресами уже добавлен")
    entry = {
        "id": _profile_id(servers), "name": clean_name, "ips": servers,
        "created_at": int(time.time()), "last_check": None,
    }
    data["servers"].append(entry)
    _save_servers(data)
    payload = _payload()
    payload["message"] = f"DNS-сервер «{clean_name}» добавлен"
    return payload


def action_profile(action: str, profile_id: str) -> dict[str, Any]:
    before = _payload()
    data = _load_servers()
    entry = next((s for s in data["servers"] if s.get("id") == profile_id), None)
    if entry is None:
        raise DnsConfigError(f"DNS-сервер не найден: {profile_id}")
    if action == "activate":
        result = set_servers(entry["ips"])
        payload = _payload()
        for key in ("message", "policy_restored", "policy_actions", "warnings"):
            if key in result:
                payload[key] = result[key]
        return payload
    if action == "delete":
        if profile_id == before.get("active_id"):
            raise DnsConfigError("нельзя удалить активный DNS — сначала подключите другой")
        data["servers"] = [s for s in data["servers"] if s.get("id") != profile_id]
        _save_servers(data)
        payload = _payload()
        payload["message"] = f"DNS-сервер «{entry.get('name') or profile_id}» удалён"
        return payload
    if action == "check":
        check = probe_profile(list(entry["ips"]))
        entry["last_check"] = check
        _save_servers(data)
        payload = _payload()
        payload["check"] = check
        payload["message"] = "Проверка DNS: " + (
            "OK" if check.get("ok") and not check.get("partial")
            else "частично" if check.get("partial") else "ошибка"
        )
        return payload
    raise DnsConfigError(f"неизвестное действие: {action}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DNS upstream (systemd-resolved/DoT) для Smart VPN")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="текущие upstream DNS и состояние policy routing")
    set_parser = sub.add_parser("set", help="применить DNS-серверы")
    set_parser.add_argument("servers", nargs="+")
    sub.add_parser("list", help="список DNS-серверов (плитки)")
    add_parser = sub.add_parser("add", help="добавить DNS-сервер в реестр")
    add_parser.add_argument("name")
    add_parser.add_argument("ips", nargs="+")
    for action in ("activate", "delete", "check"):
        act_parser = sub.add_parser(action, help=f"действие «{action}» с DNS-сервером")
        act_parser.add_argument("id")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "status":
            data = get_status()
        elif args.cmd == "set":
            data = set_servers(args.servers)
        elif args.cmd == "list":
            data = list_profiles()
        elif args.cmd == "add":
            data = add_profile(args.name, args.ips)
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
