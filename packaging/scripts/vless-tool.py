#!/usr/bin/env python3
"""vless-tool — подготовка sing-box конфига для VLESS-транспорта роутера.

Источники outbound'а:
  * `vless://` ссылка (ручной импорт, работает даже когда gateway провайдера
    отдаёт битые конфиги);
  * готовый sing-box outbound (JSON) или собранный из подписки.

Конфиг sing-box:
  * TUN `vless0` (198.18.0.1/30) — сюда попадают помеченные nftables пакеты
    (маршрут по умолчанию в table 100 ставит vless-switch.sh);
  * socks `127.0.0.1:10809` — проверка трафика и панель;
  * outbound vless (REALITY/TLS/без шифрования).

Секреты (uuid/reality-ключи) пишутся только в файлы состояния с правами 600.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

DEFAULT_STATE = "/var/lib/amnezia/vless"
SUBSCRIPTIONS_DIR = "/var/lib/amnezia/vpn/subscriptions"
TUN_IF = "vless0"
# Не пересекается с docker-пулами (172.17.0.0/16 … 172.31.0.0/16) и LAN/WAN.
# RFC 2544 (198.18.0.0/15) — стандартный диапазон для туннельных интерфейсов.
TUN_ADDR = "198.18.0.1/30"
SOCKS_PORT = 10809
# Локальный DNS (SmartDNS из dns-config.py). sing-box резолвит адрес
# сервера-исходящего сам, поэтому задаём DNS явно: не зависим от
# systemd-resolved и link-DNS (8.8.8.8/1.1.1.1 на LAN могут быть закрыты DPI).
LOCAL_DNS_TAG = "local"
LOCAL_DNS_HOST = "127.0.0.1"
LOCAL_DNS_PORT = 5300
# Hysteria2 — QUIC/UDP, поэтому проверяем реальным sing-box-запросом через
# outbound (tools fetch), а не TCP-коннектом. Запускаем такие пробы редко и
# последовательно, чтобы не создавать флуд на серверы.
SINGBOX_BIN = os.getenv("VLESS_SINGBOX_BIN", "/opt/sing-box/sing-box")
HY2_PROBE_URL = os.getenv("VLESS_PROBE_URL", "https://www.google.com/generate_204")
HY2_PING_GAP = float(os.getenv("VLESS_HY2_PING_GAP", "0.3"))
MAX_SUB_BYTES = 4 * 1024 * 1024
SUB_TIMEOUT = 20
VLESS_SOCKS = os.getenv("VLESS_SOCKS", "127.0.0.1:10809")
GEO_TIMEOUT = 6
GEO_URLS = (
    "https://ipwho.is/{ip}",
    "https://api.country.is/{ip}",
)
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


SUB_USER_AGENT = "vless-tool/1"
# Мультиклиентские подписки (Remnawave и т.п.) отдают разный формат по UA;
# при заглушке «App not supported» пробуем совместимые клиентские UA.
SUB_FALLBACK_AGENTS = ("clash-verge/v1.7.0", "Clash/1.18.0", "Happ/2.0")
ROUTER_HWID_DEVICE = {"X-Device-Os": "Linux", "X-Ver-Os": "6.8",
                      "X-Device-Model": "SmartDPI-Router"}


def _is_stub_subscription(text: str) -> bool:
    """Заглушка Remnawave/Happ: «App not supported» + 0.0.0.0:1 (в т.ч. base64)."""
    cands = [text]
    if "://" not in text and len(text) < 4096:
        try:
            cands.append(base64.b64decode(text + "=" * (-len(text) % 4)).decode("utf-8", "replace"))
        except (ValueError, TypeError):
            pass
    for t in cands:
        low = t.lower()
        if "0.0.0.0" in t and ("app not supported" in low or "app%20not%20supported" in low):
            return True
    return False


def _is_empty_clash(text: str) -> bool:
    """Пустой/служебный Clash-ответ (remnawave-формат с proxies: []) — не подписка."""
    if text.lstrip().startswith("remnawave:"):
        return True
    return bool(re.search(r"(?m)^proxies:\s*\[\]\s*$", text))


def _sub_headers(user_agent: str, hwid: str | None = None) -> dict:
    headers = {"User-Agent": user_agent}
    if hwid:
        headers["X-Hwid"] = hwid
        headers["x-hwid"] = hwid
        headers.update(ROUTER_HWID_DEVICE)
    return headers


def _curl_quote(value: str) -> str:
    """Экранировать строку для двойных кавычек в конфиге curl (-K)."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _fetch_via_socks(url: str, user_agent: str = SUB_USER_AGENT,
                     hwid: str | None = None) -> bytes | None:
    """Запасной путь для подписок, недоступных напрямую: скачать через socks5 VLESS.

    URL (в нём токен подписки) и заголовки передаём curl через конфиг-файл
    `-K` 0600, а не аргументами: argv процесса виден всем локальным
    пользователям хоста (ps)."""
    curl = shutil.which("curl")
    if not curl:
        return None
    lines = [
        f'url = "{_curl_quote(url)}"',
        f'user-agent = "{_curl_quote(user_agent)}"',
    ]
    if hwid:
        lines += [f'header = "X-Hwid: {_curl_quote(hwid)}"',
                  f'header = "x-hwid: {_curl_quote(hwid)}"']
        for key, value in ROUTER_HWID_DEVICE.items():
            lines.append(f'header = "{key}: {_curl_quote(value)}"')
    cfg_path = None
    try:
        fd, cfg_path = tempfile.mkstemp(prefix="vless-socks-", suffix=".conf")
        os.chmod(cfg_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        cmd = [curl, "-sS", "-f", "--max-time", str(SUB_TIMEOUT),
               "--socks5-hostname", VLESS_SOCKS, "-K", cfg_path]
        proc = subprocess.run(
            cmd,
            capture_output=True, timeout=SUB_TIMEOUT + 10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        if cfg_path:
            try:
                os.unlink(cfg_path)
            except OSError:
                pass
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout


def _fetch_http(url: str, user_agent: str, hwid: str | None = None) -> str:
    req = urllib.request.Request(url, headers=_sub_headers(user_agent, hwid))
    try:
        with urllib.request.urlopen(req, timeout=SUB_TIMEOUT) as resp:
            data = resp.read(MAX_SUB_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        # часть подписок напрямую недоступна (TLS-блокировка) — пробуем
        # через SOCKS5 активного VLESS
        data = _fetch_via_socks(url, user_agent, hwid)
        if not data:
            raise ToolError(f"не удалось скачать подписку: {exc}") from exc
    if len(data) > MAX_SUB_BYTES:
        raise ToolError("подписка слишком большая")
    return data.decode("utf-8", errors="replace").strip()


def _read_text(source: str, hwid: str | None = None) -> str:
    """Прочитать локальный файл или скачать http(s) URL."""
    if source.startswith("file://"):
        raw_path = urllib.request.url2pathname(urlparse(source).path)
        try:
            resolved = Path(raw_path).resolve()
            base = Path(SUBSCRIPTIONS_DIR).resolve()
            allowed = resolved.is_relative_to(base)
        except (OSError, ValueError):
            allowed = False
            resolved = Path(raw_path)
        if not allowed or resolved.suffix.lower() not in (".yaml", ".yml"):
            raise ToolError(
                "file:// подписка допустима только из "
                f"{SUBSCRIPTIONS_DIR}/ (.yaml/.yml)"
            )
        source = str(resolved)
    if not source.startswith(("http://", "https://")):
        try:
            text = open(source, encoding="utf-8").read().strip()
        except OSError as exc:
            raise ToolError(f"не читается {source}: {exc}") from exc
        # файл может содержать просто URL подписки (панель пишет его без argv)
        if text.startswith(("http://", "https://")) and len(text) <= 4096 and "\n" not in text:
            # URL из файла (передаётся вместо argv): hwid обязан сохраниться,
            # иначе HWID-подписки получают заглушку «App not supported».
            return _read_text(text, hwid=hwid)
        return text
    if source.startswith(("http://", "https://")):
        if hwid:
            # HWID-подписки (Remnawave): разным UA сервер отдаёт разные форматы.
            # clash-verge/v1.7.0 + x-hwid даёт полный Clash YAML (VLESS+Hysteria2);
            # дефолтный UA может вернуть урезанный JSON — поэтому он вторым.
            last_err: ToolError | None = None
            for agent in ("clash-verge/v1.7.0", SUB_USER_AGENT, "Clash/1.18.0", "Happ/2.0"):
                try:
                    text = _fetch_http(source, agent, hwid)
                except ToolError as exc:
                    last_err = exc
                    continue
                if not _is_stub_subscription(text) and not _is_empty_clash(text):
                    return text
            raise last_err or ToolError(
                "подписка вернула заглушку «App not supported» — проверьте HWID/лимит устройств")
        text = _fetch_http(source, SUB_USER_AGENT, hwid)
        if not _is_stub_subscription(text):
            return text
        # сервер вернул заглушку «App not supported»: пробуем клиентские UA
        # (при HWID-привязке они же нужны вместе с x-hwid)
        for agent in SUB_FALLBACK_AGENTS:
            try:
                alt = _fetch_http(source, agent, hwid)
            except ToolError:
                continue
            if not _is_stub_subscription(alt) and not _is_empty_clash(alt):
                return alt
        raise ToolError(
            "подписка вернула заглушку «App not supported»"
            + (" — проверьте HWID/лимит устройств" if hwid else " — возможно, нужен HWID клиента")
        )
    raise ToolError("не удалось прочитать источник подписки")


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


def load_subscription(source: str, hwid: str | None = None) -> list[dict]:
    """Подписка: Xray-JSON, plain/base64 список vless:// или Clash/Mihomo YAML."""
    text = _read_text(source, hwid=hwid)
    try:
        data = json.loads(text)
    except ValueError as exc:
        clash = _clash_entries(text)
        if clash is not None:
            if not clash:
                raise ToolError("подписка пуста или не список конфигов") from exc
            return clash
        body = text
        if "://" not in body:
            try:
                decoded = base64.b64decode(body + "=" * (-len(body) % 4)).decode(
                    "utf-8", errors="replace")
                if "://" in decoded:
                    body = decoded
            except (ValueError, TypeError):
                pass
        uri_entries = _uri_list_entries(body)
        if uri_entries is None:
            raise ToolError(f"подписка не JSON: {exc}") from exc
        if not uri_entries:
            raise ToolError("подписка пуста или не список конфигов") from exc
        return uri_entries
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data:
        raise ToolError("подписка пуста или не список конфигов")
    entries: list[dict] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            continue
        name = str(item.get("remarks") or item.get("name") or f"config-{index}").strip()
        try:
            outbound = xray_outbound_to_singbox(item)
        except ToolError as exc:
            entries.append(
                {"index": index, "name": name, "supported": False, "error": str(exc)}
            )
            continue
        transport = (outbound.get("transport") or {}).get("type") or "tcp"
        tls = outbound.get("tls") or {}
        security = "none"
        if tls.get("enabled"):
            security = "reality" if tls.get("reality") else "tls"
        entries.append(
            {
                "index": index,
                "name": name,
                "supported": True,
                "server": outbound["server"],
                "port": outbound["server_port"],
                "transport": transport,
                "security": security,
                "outbound": outbound,
            }
        )
    return entries


def source_url(source: str) -> str | None:
    """URL подписки, если source — это он сам или файл с ним."""
    if source.startswith(("http://", "https://")):
        return source
    try:
        text = open(source, encoding="utf-8").read().strip()
    except OSError:
        return None
    if text.startswith(("http://", "https://")) and len(text) <= 4096 and "\n" not in text:
        return text
    return None


def resolve_ip(host: str) -> str | None:
    """IPv4 адреса сервера (домены резолвим локально)."""
    if _IPV4_RE.match(host):
        return host
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET)
    except OSError:
        return None
    for info in infos:
        return str(info[4][0])
    return None


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "vless-tool/1"})
    with urllib.request.urlopen(req, timeout=GEO_TIMEOUT) as resp:
        data = resp.read(65536)
    return json.loads(data.decode("utf-8", errors="replace"))


def geo_lookup(host: str, cache: dict[str, dict | None]) -> dict | None:
    """GeoIP по адресу сервера: код и английское название страны.

    ipwho.is, при сбое — api.country.is (только код). Результаты кэшируются
    в пределах одного запуска; повторные адреса не запрашиваются.
    """
    ip = resolve_ip(host)
    if not ip:
        return None
    if ip in cache:
        return cache[ip]
    cache[ip] = None
    for template in GEO_URLS:
        try:
            data = _get_json(template.format(ip=ip))
        except (urllib.error.URLError, OSError, ValueError):
            continue
        code = str(data.get("country_code") or data.get("country") or "").lower()
        if not code or len(code) != 2:
            continue
        info = {"ip": ip, "country_code": code,
                "country": str(data.get("country") or "")}
        cache[ip] = info
        return info
    return None


def load_outbound(source: str) -> dict:
    """Прочитать outbound из файла (JSON/outbound, xray-конфиг или vless://)."""
    text = _read_text(source)
    if text.startswith("vless://"):
        return parse_vless_link(text)
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ToolError(f"не JSON и не vless://: {exc}") from exc
    if isinstance(data, dict) and "outbounds" in data:
        return xray_outbound_to_singbox(data)
    if data.get("type") not in ("vless", "hysteria2"):
        raise ToolError("в файле не vless/hysteria2-outbound")
    return data


def build_config(outbound: dict) -> dict:
    """sing-box конфиг: TUN + socks + outbound (vless или hysteria2)."""
    if outbound.get("type") not in ("vless", "hysteria2"):
        raise ToolError("outbound должен быть type=vless или hysteria2")
    return {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [
            {
                "type": "tun",
                "tag": "tun-in",
                "interface_name": TUN_IF,
                "address": [TUN_ADDR],
                "mtu": 1500,
                "auto_route": False,
                "stack": "gvisor",
            },
            {
                "type": "socks",
                "tag": "socks-in",
                "listen": "127.0.0.1",
                "listen_port": SOCKS_PORT,
            },
        ],
        "outbounds": [outbound],
        "route": {"final": "proxy", "default_domain_resolver": LOCAL_DNS_TAG},
        "dns": {
            "servers": [
                {
                    "tag": LOCAL_DNS_TAG,
                    "type": "udp",
                    "server": LOCAL_DNS_HOST,
                    "server_port": LOCAL_DNS_PORT,
                },
            ],
            "final": LOCAL_DNS_TAG,
        },
    }


def _write(path: str, data: dict) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def link_meta(link: str, outbound: dict) -> dict:
    """Метаданные ручной vless:// ссылки (без секретов) для плитки в панели."""
    parsed = urlparse(link)
    try:
        remark = unquote(parsed.fragment or "").strip()
    except ValueError:
        remark = ""
    server = str(outbound.get("server") or "")
    port = int(outbound.get("server_port") or 0)
    tls_raw = outbound.get("tls")
    tls: dict = tls_raw if isinstance(tls_raw, dict) else {}
    reality_raw = tls.get("reality")
    reality: dict = reality_raw if isinstance(reality_raw, dict) else {}
    if reality.get("enabled"):
        security = "reality"
    elif tls.get("enabled"):
        security = "tls"
    else:
        security = "none"
    tr = outbound.get("transport")
    transport = (tr.get("type") if isinstance(tr, dict) else None) or "tcp"
    return {
        "index": -1,
        "name": remark or f"{server}:{port}",
        "server": server,
        "port": port,
        "transport": transport,
        "security": security,
        "link": True,
    }


def _read_link_source(source: str) -> str:
    """vless:// ссылка или путь к файлу с ней.

    Панель передаёт путь к 0600-файлу, чтобы UUID/параметры ссылки не были
    видны в argv процесса (ps)."""
    if source.startswith("vless://"):
        return source
    try:
        with open(source, encoding="utf-8") as fh:
            text = fh.read().strip()
    except OSError as exc:
        raise ToolError(f"не читается файл со ссылкой: {exc}") from exc
    link = text.splitlines()[0].strip() if text else ""
    if not link.startswith("vless://"):
        raise ToolError("в файле не vless:// ссылка")
    return link


def cmd_link(args: Any) -> int:
    link = _read_link_source(args.source)
    outbound = parse_vless_link(link)
    _write(args.outbound, outbound)
    _write(args.config, build_config(outbound))
    meta = getattr(args, "meta", None)
    if meta:
        _write(meta, link_meta(link, outbound))
    print(
        f"vless: {outbound['server']}:{outbound['server_port']} "
        f"(tls={(outbound.get('tls') or {}).get('server_name') or '—'}) -> {args.config}"
    )
    return 0


def cmd_file(args: Any) -> int:
    outbound = load_outbound(args.source)
    _write(args.outbound, outbound)
    _write(args.config, build_config(outbound))
    print(f"outbound -> {args.config}")
    return 0


def cmd_build(args: Any) -> int:
    outbound = load_outbound(args.outbound_file)
    _write(args.config, build_config(outbound))
    print(f"собран sing-box конфиг: {args.config}")
    return 0


def cmd_sub(args: Any) -> int:
    entries = load_subscription(args.source, hwid=getattr(args, "hwid", None))
    if args.save_list or args.save_url:
        if args.save_list:
            _write(
                args.save_list,
                {
                    "url": source_url(args.source) or "",
                    "entries": [
                        {key: value for key, value in entry.items() if key != "outbound"}
                        for entry in entries
                    ],
                },
            )
        if args.save_url:
            url = source_url(args.source)
            if not url:
                raise ToolError("не удалось определить URL подписки")
            directory = os.path.dirname(args.save_url) or "."
            os.makedirs(directory, exist_ok=True)
            tmp = f"{args.save_url}.tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(url + "\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, args.save_url)
        supported_count = sum(1 for entry in entries if entry["supported"])
        print(f"подписка: серверов {len(entries)}, поддерживаемых {supported_count}")
        return 0
    if args.list:
        payload = [
            {key: value for key, value in entry.items() if key != "outbound"}
            for entry in entries
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.candidates:
        for entry in entries:
            if entry["supported"]:
                print(
                    f'{entry["index"]}\t{entry["name"]}\t{entry["transport"]}'
                    f'\t{entry["server"]}\t{entry["port"]}'
                )
        return 0

    supported = [entry for entry in entries if entry["supported"]]
    chosen: dict | None = None
    if args.index is not None:
        chosen = next((item for item in entries if item["index"] == args.index), None)
        if chosen is None or not chosen["supported"]:
            raise ToolError(f"конфиг #{args.index} не найден или не поддерживается")
    elif args.name:
        needle = args.name.casefold()
        chosen = next((item for item in supported if needle in item["name"].casefold()), None)
        if chosen is None:
            raise ToolError(f"нет сервера с именем «{args.name}»")
    elif supported:
        chosen = supported[0]
    if chosen is None:
        raise ToolError("в подписке нет поддерживаемых конфигов")

    outbound = chosen["outbound"]
    _write(args.outbound, outbound)
    _write(args.config, build_config(outbound))
    if args.meta:
        _write(
            args.meta,
            {
                "index": chosen["index"],
                "name": chosen["name"],
                "server": chosen["server"],
                "port": chosen["port"],
                "transport": chosen["transport"],
                "security": chosen["security"],
            },
        )
    print(
        f'sub#{chosen["index"]}: {chosen["name"]} — '
        f'{chosen["server"]}:{chosen["port"]} ({chosen["transport"]}) -> {args.config}'
    )
    return 0


def ping_started() -> float:
    return time.monotonic()


def tcp_ping(host: str, port: int, timeout: float) -> dict:
    started = ping_started()
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            pass
    except OSError as exc:
        return {"ok": False, "ms": None, "error": type(exc).__name__}
    return {"ok": True, "ms": round((time.monotonic() - started) * 1000)}


def build_probe_config(outbound: dict) -> dict:
    """Конфиг sing-box без inbounds для tools fetch (проверка через outbound)."""
    cfg = build_config(outbound)
    cfg.pop("inbounds", None)
    return cfg


def hysteria2_ping(outbound: dict, timeout: float) -> dict:
    """Проверить Hysteria2-сервер реальным QUIC-запросом через sing-box tools fetch."""
    started = ping_started()
    binary = Path(SINGBOX_BIN)
    if not binary.is_file():
        return {"ok": False, "ms": None, "error": "sing-box not found"}
    try:
        cfg = build_probe_config(outbound)
    except ToolError as exc:
        return {"ok": False, "ms": None, "error": str(exc)[:120]}
    with tempfile.TemporaryDirectory(prefix="vless-hy2-ping-") as tmp:
        cfg_path = Path(tmp) / "probe.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        os.chmod(cfg_path, 0o600)
        try:
            proc = subprocess.run(
                [str(binary), "tools", "fetch", "-c", str(cfg_path),
                 "-o", "proxy", HY2_PROBE_URL],
                capture_output=True,
                timeout=max(0.5, float(timeout)),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "ms": None, "error": "Timeout"}
        except OSError as exc:
            return {"ok": False, "ms": None, "error": type(exc).__name__}
        if proc.returncode != 0:
            return {"ok": False, "ms": None, "error": f"probe rc={proc.returncode}"}
    return {"ok": True, "ms": round((ping_started() - started) * 1000)}


def cmd_ping(args: Any) -> int:
    """TCP-пинг VLESS-серверов и QUIC-проверка Hysteria2 через sing-box."""
    source = args.source
    try:
        data = json.loads(_read_text(source))
    except ValueError as exc:
        raise ToolError(f"не JSON-список: {exc}") from exc
    if isinstance(data, dict):
        entries = data.get("entries") or []
    elif isinstance(data, list):
        entries = data
    else:
        raise ToolError("не понимаю формат списка серверов")
    targets = [
        entry for entry in entries
        if entry.get("supported", True)
        and entry.get("server")
        and str(entry.get("port") or "").isdigit()
    ]
    if args.limit and args.limit > 0:
        targets = targets[: args.limit]
    results: dict[str, dict] = {}
    tcp_targets = [e for e in targets if e.get("protocol") != "hysteria2"]
    hy2_targets = [e for e in targets if e.get("protocol") == "hysteria2"]
    workers = max(1, min(args.concurrency, 8))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for entry in tcp_targets:
            futures[pool.submit(
                tcp_ping, str(entry["server"]), int(entry["port"]), args.timeout
            )] = str(entry.get("index"))
            time.sleep(args.gap)  # не долбим все серверы одновременно
        for future in concurrent.futures.as_completed(futures):
            results[futures[future]] = future.result()
    hy2_timeout = float(getattr(args, "hy2_timeout", 0) or 0) or max(float(args.timeout), 4.0)
    source_cache: dict[tuple[str, str], list[dict]] = {}
    source_errors: dict[tuple[str, str], str] = {}
    probed = 0
    for entry in hy2_targets:
        key = str(entry.get("index"))
        src_path = str(entry.get("source") or "")
        hwid = str(entry.get("hwid") or "")
        entry_index = entry.get("entry_index")
        if not src_path or entry_index is None:
            results[key] = {"ok": False, "ms": None, "error": "нет источника"}
            continue
        try:
            wanted = int(entry_index)
        except (TypeError, ValueError):
            results[key] = {"ok": False, "ms": None, "error": "некорректный индекс"}
            continue
        cache_key = (src_path, hwid)
        if cache_key not in source_cache and cache_key not in source_errors:
            try:
                source_cache[cache_key] = load_subscription(src_path, hwid=hwid or None)
            except Exception as exc:  # noqa: BLE001 - ошибка подписки не роняет остальные
                source_errors[cache_key] = type(exc).__name__
        if cache_key in source_errors:
            results[key] = {"ok": False, "ms": None, "error": source_errors[cache_key]}
            continue
        item = next((
            x for x in source_cache[cache_key]
            if x.get("index") == wanted
            and x.get("supported")
            and str(x.get("protocol") or "").lower() == "hysteria2"
            and isinstance(x.get("outbound"), dict)
        ), None)
        if item is None:
            results[key] = {"ok": False, "ms": None, "error": "Hysteria2 не найден"}
            continue
        if probed:
            time.sleep(HY2_PING_GAP)
        results[key] = hysteria2_ping(item["outbound"], hy2_timeout)
        probed += 1
    payload = {"at": int(time.time()), "results": results}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for entry in targets:
            key = str(entry.get("index"))
            item = results.get(key) or {}
            ping = f"{item['ms']} мс" if item.get("ok") else "нет"
            print(f"{key}\t{entry.get('name')}\t{entry.get('server')}:{entry.get('port')}\t{ping}")
    return 0


def cmd_geo_ip(args: Any) -> int:
    info = geo_lookup(str(args.ip), {})
    if not info:
        raise ToolError("не удалось определить страну")
    print(json.dumps(info, ensure_ascii=False))
    return 0


def cmd_exit_update(args: Any) -> int:
    """Слить результаты проверки выхода в subscription.json."""
    try:
        with open(args.list, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ToolError(f"не читается список: {exc}") from exc
    entries = data.get("entries") or []
    by_index = {str(entry.get("index")): entry for entry in entries}
    updated = 0
    try:
        lines = open(args.results, encoding="utf-8").read().splitlines()
    except OSError as exc:
        raise ToolError(f"не читается результаты: {exc}") from exc
    for line in lines:
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        index, ip, code = parts[0].strip(), parts[1].strip(), parts[2].strip().lower()
        name = parts[3].strip() if len(parts) > 3 else ""
        entry = by_index.get(index)
        if not entry or not code or len(code) != 2:
            continue
        entry["exit_ip"] = ip
        entry["exit_country_code"] = code
        entry["exit_country"] = name
        updated += 1
    _write(args.list, data)
    print(f"обновлено стран выхода: {updated}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="sing-box конфиг для VLESS-транспорта")
    ap.add_argument("--state", default=DEFAULT_STATE, help="каталог состояния")
    sub = ap.add_subparsers(dest="cmd", required=True)

    default_outbound = f"{DEFAULT_STATE}/outbound.json"
    default_config = f"{DEFAULT_STATE}/config.json"

    p = sub.add_parser("link", help="vless:// ссылка -> outbound + sing-box конфиг")
    p.add_argument("source")
    p.add_argument("--outbound", default=default_outbound)
    p.add_argument("--config", default=default_config)
    p.add_argument("--meta", default=None, help="куда записать метаданные плитки")
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("file", help="файл (JSON outbound или vless://) -> конфиг")
    p.add_argument("source")
    p.add_argument("--outbound", default=default_outbound)
    p.add_argument("--config", default=default_config)
    p.set_defaults(func=cmd_file)

    p = sub.add_parser("build", help="собрать sing-box конфиг из outbound.json")
    p.add_argument("--outbound-file", default=default_outbound)
    p.add_argument("--config", default=default_config)
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("sub", help="подписка xray-list (URL или файл)")
    p.add_argument("source", help="https://…/list.json или путь к файлу")
    p.add_argument("--list", action="store_true", help="показать все серверы (JSON)")
    p.add_argument("--candidates", action="store_true", help="индекс<TAB>имя<TAB>транспорт")
    p.add_argument("--index", type=int, help="номер конфига в подписке")
    p.add_argument("--name", help="подстрока имени сервера")
    p.add_argument("--outbound", default=default_outbound)
    p.add_argument("--config", default=default_config)
    p.add_argument("--meta", help="куда записать сведения о выбранном сервере")
    p.add_argument("--save-list", help="сохранить список серверов (JSON, без секретов)")
    p.add_argument("--save-url", help="сохранить URL подписки (600)")
    p.add_argument("--hwid", default="", help="HWID устройства для подписок с привязкой (Remnawave)")
    p.set_defaults(func=cmd_sub)

    p = sub.add_parser("geo-ip", help="GeoIP одного адреса (страна выхода)")
    p.add_argument("ip")
    p.set_defaults(func=cmd_geo_ip)

    p = sub.add_parser("exit-update", help="записать страны выхода в список серверов")
    p.add_argument("list", help="subscription.json")
    p.add_argument("results", help="TSV: index<TAB>ip<TAB>country_code<TAB>country")
    p.set_defaults(func=cmd_exit_update)

    p = sub.add_parser("ping", help="TCP-пинг серверов подписки")
    p.add_argument("source", help="subscription.json или URL/файл подписки")
    p.add_argument("--json", action="store_true", help="машиночитаемый вывод")
    p.add_argument("--timeout", type=float, default=2.0, help="таймаут соединения, с")
    p.add_argument("--hy2-timeout", type=float, default=0.0,
                   help="таймаут QUIC-проверки Hysteria2, с (0 = max(timeout, 4))")
    p.add_argument("--concurrency", type=int, default=2, help="параллельных проверок")
    p.add_argument("--gap", type=float, default=0.05, help="пауза между запусками, с")
    p.add_argument("--limit", type=int, default=0, help="проверить не более N серверов")
    p.set_defaults(func=cmd_ping)

    args = ap.parse_args()
    try:
        return args.func(args)
    except ToolError as exc:
        print("ошибка:", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
