"""Разбор VLESS-ссылок, Xray/Clash outbound'ов и проверка адресов серверов."""
from __future__ import annotations

import hashlib
import re
import socket
from typing import Any
from urllib.parse import unquote, urlparse

_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
# Адрес сервера приходит из подписки/ссылки (недоверенный источник) и попадает
# в конфиг и в скрипты. Пускаем только имя хоста/IPv4/IPv6-литерал, чтобы
# значение нельзя было использовать как фрагмент shell-команды или путь.
_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,252})$")
_IPV6_RE = re.compile(r"^[0-9A-Fa-f:]{2,45}$")


def check_server(host: str, port: int) -> None:
    """Проверить адрес/порт сервера перед записью в конфиг."""
    if not isinstance(host, str) or not host or len(host) > 253:
        raise ToolError(f"некорректный адрес сервера: {host!r}")
    if not (_HOST_RE.fullmatch(host) or _IPV6_RE.fullmatch(host)):
        raise ToolError(f"некорректный адрес сервера: {host!r}")
    try:
        number = int(port)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"некорректный порт сервера: {port!r}") from exc
    if not 1 <= number <= 65535:
        raise ToolError(f"некорректный порт сервера: {port!r}")


class ToolError(RuntimeError):
    pass


class UnsupportedTransport(ToolError):
    pass


def _bool(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def parse_vless_link(link: str) -> dict:
    """vless://uuid@host:port?security=reality&pbk=...&sid=...&sni=...#name."""
    link = link.strip()
    if not link.startswith("vless://"):
        raise ToolError("ссылка должна начинаться с vless://")
    parsed = urlparse(link)
    try:
        uuid = unquote(parsed.username or "")
    except ValueError as exc:  # pragma: no cover - urlparse редко бросает
        raise ToolError(f"не разобрал uuid: {exc}") from exc
    host = parsed.hostname or ""
    if not uuid or not host:
        raise ToolError("в ссылке нет uuid или адреса сервера")
    port = parsed.port or 443
    check_server(host, port)
    # Разбираем query вручную: parse_qs превращает '+' в пробел, а REALITY-ключи
    # и uuid — обычный base64, где '+' допустим. unquote его сохраняет.
    query: dict[str, str] = {}
    for item in parsed.query.split("&"):
        if not item:
            continue
        key, _, value = item.partition("=")
        query[unquote(key)] = unquote(value)

    network = (query.get("type") or "tcp").lower()
    if network not in ("tcp", "raw"):
        raise ToolError(f"транспорт '{network}' пока не поддерживается (только tcp)")

    outbound = {
        "type": "vless",
        "tag": "proxy",
        "server": host,
        "server_port": int(port),
        "uuid": uuid,
    }
    flow = query.get("flow") or ""
    if flow:
        outbound["flow"] = flow

    security = (query.get("security") or "none").lower()
    if security in ("reality", "tls"):
        tls = {
            "enabled": True,
            "server_name": query.get("sni") or query.get("host") or host,
            "utls": {
                "enabled": True,
                "fingerprint": query.get("fp") or "chrome",
            },
        }
        alpn = query.get("alpn")
        if alpn:
            tls["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()]
        if security == "reality":
            pbk = query.get("pbk") or ""
            if not pbk:
                raise ToolError("REALITY-ссылка без параметра pbk")
            tls["reality"] = {
                "enabled": True,
                "public_key": pbk,
                "short_id": query.get("sid") or "",
            }
        elif _bool(query.get("allowInsecure")) or _bool(query.get("insecure")):
            tls["insecure"] = True
        outbound["tls"] = tls
    return outbound

def xray_outbound_to_singbox(config: dict) -> dict:
    """xray-конфиг (dict с outbounds) → sing-box vless outbound.

    Поддерживаются tcp/raw, grpc, ws, httpupgrade. Транспорт xhttp
    (splithttp) sing-box не умеет — такие конфиги пропускаются.
    """
    if config.get("protocol") == "vless":
        outbounds = [config]
    else:
        outbounds = config.get("outbounds") or []
    proxy = next((o for o in outbounds if o.get("protocol") == "vless"), None)
    if proxy is None:
        raise ToolError("в конфиге нет vless-outbound")
    try:
        vnext = proxy["settings"]["vnext"][0]
        user = (vnext.get("users") or [{}])[0]
    except (KeyError, IndexError) as exc:
        raise ToolError(f"неразборчивый vless-outbound: {exc}") from exc
    if not vnext.get("address") or not user.get("id"):
        raise ToolError("в outbound нет address/uuid")
    check_server(str(vnext["address"]), vnext.get("port") or 443)

    stream = proxy.get("streamSettings") or {}
    reality = stream.get("realitySettings") or {}
    tls_settings = stream.get("tlsSettings") or {}
    outbound = {
        "type": "vless",
        "tag": "proxy",
        "server": vnext["address"],
        "server_port": int(vnext.get("port") or 443),
        "uuid": user["id"],
    }
    if user.get("flow"):
        outbound["flow"] = user["flow"]

    security = (stream.get("security") or "none").lower()
    if security in ("reality", "tls"):
        sni = reality.get("serverName") or tls_settings.get("serverName") or ""
        tls_out: dict[str, Any] = {"enabled": True}
        if sni:
            tls_out["server_name"] = sni
        fingerprint = reality.get("fingerprint") or tls_settings.get("fingerprint")
        if fingerprint:
            tls_out["utls"] = {"enabled": True, "fingerprint": fingerprint}
        if security == "reality":
            public_key = reality.get("publicKey") or ""
            if not public_key:
                raise ToolError("REALITY-конфиг без publicKey")
            tls_out["reality"] = {
                "enabled": True,
                "public_key": public_key,
                "short_id": reality.get("shortId") or "",
            }
        else:
            alpn = tls_settings.get("alpn")
            if alpn:
                tls_out["alpn"] = list(alpn)
            if _bool(tls_settings.get("allowInsecure")):
                tls_out["insecure"] = True
        outbound["tls"] = tls_out

    network = (stream.get("network") or "tcp").lower()
    if network in ("tcp", "raw"):
        pass
    elif network == "grpc":
        grpc = stream.get("grpcSettings") or {}
        outbound["transport"] = {
            "type": "grpc",
            "service_name": grpc.get("serviceName") or "",
        }
    elif network == "ws":
        ws = stream.get("wsSettings") or {}
        transport = {"type": "ws", "path": ws.get("path") or "/"}
        headers = ws.get("headers") or {}
        if headers:
            transport["headers"] = headers
        outbound["transport"] = transport
    elif network == "httpupgrade":
        hu = stream.get("httpupgradeSettings") or {}
        transport = {"type": "httpupgrade", "path": hu.get("path") or "/"}
        if hu.get("host"):
            transport["host"] = hu["host"]
        outbound["transport"] = transport
    else:
        raise UnsupportedTransport(f"транспорт {network} не поддерживается sing-box")
    return outbound


def _uri_list_entries(text: str) -> list[dict] | None:
    """Стандартная подписка: строки vless://… (plain или base64)."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not any("://" in line for line in lines):
        return None
    entries: list[dict] = []
    for index, line in enumerate(lines):
        name = ""
        if "://" in line and "#" in line:
            name = unquote(line.split("#", 1)[1]).strip()
        name = name or f"server-{index}"
        if not line.lower().startswith("vless://"):
            entries.append({"index": index, "name": name, "supported": False,
                            "error": f"протокол не поддерживается: {line.split('://', 1)[0]}"})
            continue
        try:
            outbound = parse_vless_link(line)
        except ToolError as exc:
            entries.append({"index": index, "name": name, "supported": False,
                            "error": str(exc)})
            continue
        transport = (outbound.get("transport") or {}).get("type") or "tcp"
        tls = outbound.get("tls") or {}
        security = "none"
        if tls.get("enabled"):
            security = "reality" if tls.get("reality") else "tls"
        entries.append({
            "index": index,
            "name": name,
            "supported": True,
            "server": outbound["server"],
            "port": outbound["server_port"],
            "transport": transport,
            "security": security,
            "outbound": outbound,
        })
    return entries


def _clash_vless_outbound(proxy: dict) -> dict:
    """Clash/Mihomo VLESS-прокси → sing-box vless outbound."""
    host = str(proxy.get("server") or "").strip()
    try:
        port = int(proxy.get("port") or 443)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"некорректный порт: {proxy.get('port')!r}") from exc
    uuid = str(proxy.get("uuid") or "").strip()
    if not uuid or not host:
        raise ToolError("в Clash-прокси нет uuid или адреса сервера")
    check_server(host, port)
    outbound = {"type": "vless", "tag": "proxy", "server": host,
                "server_port": port, "uuid": uuid}
    flow = str(proxy.get("flow") or "").strip()
    if flow:
        outbound["flow"] = flow
    if proxy.get("tls"):
        sni = str(proxy.get("servername") or proxy.get("sni") or "").strip()
        tls: dict = {"enabled": True, "server_name": sni or host}
        fingerprint = str(proxy.get("client-fingerprint") or "").strip()
        if fingerprint:
            tls["utls"] = {"enabled": True, "fingerprint": fingerprint}
        alpn = proxy.get("alpn")
        if isinstance(alpn, str):
            alpn = [alpn]
        if alpn:
            tls["alpn"] = [str(item) for item in alpn if str(item).strip()]
        reality = proxy.get("reality-opts")
        if isinstance(reality, dict) and reality:
            public_key = str(reality.get("public-key") or reality.get("publicKey") or "")
            if not public_key:
                raise ToolError("REALITY-конфиг без public-key")
            tls["reality"] = {
                "enabled": True,
                "public_key": public_key,
                "short_id": str(reality.get("short-id") or reality.get("shortId") or ""),
            }
        if proxy.get("skip-cert-verify"):
            tls["insecure"] = True
        outbound["tls"] = tls
    network = str(proxy.get("network") or "tcp").lower()
    if network in ("tcp", "raw"):
        pass
    elif network == "ws":
        ws = proxy.get("ws-opts") or {}
        transport: dict = {"type": "ws", "path": str(ws.get("path") or "/")}
        headers = ws.get("headers") or {}
        if isinstance(headers, dict) and headers:
            transport["headers"] = {str(key): str(value) for key, value in headers.items()}
        outbound["transport"] = transport
    elif network == "grpc":
        grpc = proxy.get("grpc-opts") or {}
        outbound["transport"] = {
            "type": "grpc",
            "service_name": str(grpc.get("grpc-service-name") or ""),
        }
    else:
        raise UnsupportedTransport(f"транспорт {network} не поддерживается sing-box")
    return outbound


def _clash_hysteria2_outbound(proxy: dict) -> dict:
    """Clash/Mihomo Hysteria2 → sing-box hysteria2 outbound (QUIC/UDP)."""
    host = str(proxy.get("server") or "").strip()
    try:
        port = int(proxy.get("port") or 443)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"некорректный порт: {proxy.get('port')!r}") from exc
    password = str(proxy.get("password") or "")
    if not password or not host:
        raise ToolError("в Hysteria2-прокси нет password или адреса сервера")
    check_server(host, port)
    outbound: dict = {"type": "hysteria2", "tag": "proxy", "server": host,
                      "server_port": port, "password": password}
    tls: dict = {"enabled": True}
    sni = str(proxy.get("sni") or proxy.get("servername") or "").strip()
    if sni:
        tls["server_name"] = sni
    alpn = proxy.get("alpn")
    if isinstance(alpn, str):
        alpn = [alpn]
    if alpn:
        tls["alpn"] = [str(item) for item in alpn if str(item).strip()]
    if proxy.get("skip-cert-verify"):
        tls["insecure"] = True
    # client-fingerprint (uTLS) к QUIC/Hysteria2 не применим
    outbound["tls"] = tls
    obfs = proxy.get("obfs")
    if obfs:
        outbound["obfs"] = {"type": str(obfs), "password": str(proxy.get("obfs-password") or "")}
    return outbound


def _clash_entries(text: str) -> list[dict] | None:
    """Clash/Mihomo YAML (proxies:) → записи реестра (vless + hysteria2)."""
    if not re.search(r"(?m)^proxies\s*:", text):
        return None
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ToolError("для Clash-подписки нужен PyYAML") from exc
    try:
        data = yaml.safe_load(text)
    except Exception as exc:  # noqa: BLE001 - ошибку YAML показываем текстом
        raise ToolError(f"Clash-YAML не разобрался: {exc}") from exc
    proxies = data.get("proxies") if isinstance(data, dict) else None
    if not isinstance(proxies, list):
        return None
    entries: list[dict] = []
    for index, proxy in enumerate(proxies):
        if not isinstance(proxy, dict):
            continue
        name = str(proxy.get("name") or f"proxy-{index}").strip()
        kind = str(proxy.get("type") or "").lower()
        try:
            if kind == "vless":
                outbound = _clash_vless_outbound(proxy)
                transport = (outbound.get("transport") or {}).get("type") or "tcp"
                tls = outbound.get("tls") or {}
                security = "reality" if (tls.get("reality") or {}).get("enabled") else (
                    "tls" if tls.get("enabled") else "none")
            elif kind == "hysteria2":
                outbound = _clash_hysteria2_outbound(proxy)
                transport = "quic"
                security = "tls"
            else:
                raise ToolError(f"тип {kind or '?'} не поддерживается")
        except ToolError as exc:
            entries.append({"index": index, "name": name, "supported": False,
                            "error": str(exc)})
            continue
        entries.append({
            "index": index,
            "name": name,
            "supported": True,
            "protocol": outbound["type"],
            "uid": hashlib.sha1(name.encode("utf-8")).hexdigest()[:10],
            "server": outbound["server"],
            "port": outbound["server_port"],
            "transport": transport,
            "security": security,
            "outbound": outbound,
        })
    return entries
