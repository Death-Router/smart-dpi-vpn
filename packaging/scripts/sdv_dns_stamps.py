"""Разбор DNS stamp (sdns://) и списков резолверов (YogaDNS/DNSCrypt)."""
from __future__ import annotations

import base64
import re
from typing import Any

from sdv_dns_protocol import DnsConfigError, PROTOCOL_LABELS, normalize_host_ip, validate_endpoints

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
