"""Протоколы, валидация адресов и рендеринг SmartDNS-конфига."""
from __future__ import annotations

import base64
import ipaddress
import os
import re
import urllib.parse
from typing import Any

SMARTDNS_LISTEN_HOST = os.getenv("SMARTDNS_LISTEN_HOST", "127.0.0.1")
SMARTDNS_LISTEN_PORT = int(os.getenv("SMARTDNS_LISTEN_PORT", "5300"))
SMARTDNS_BOOTSTRAP = ("1.1.1.1", "8.8.8.8")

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
