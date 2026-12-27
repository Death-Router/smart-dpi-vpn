#!/usr/bin/env python3
"""retry-relay — прозрачный TCP retry для схемы «zapret первым, VPN вторым».

Перехватывает LAN TCP 80/443 (через nft redirect), читает SNI/Host, пробует
DIRECT-соединение через WAN (где zapret применяет desync по своим спискам).
Если ответа нет (connect timeout / нет первых байт / RST) — прозрачно
повторяет тот же запрос через активный туннель (VLESS socks или bind к AWG)
в том же клиентском TCP-соединении. TLS не терминируется.

Запускается как отдельный сервис (retry-relay.service); по умолчанию
выключен, nft-перехват включается отдельно (retry-relay-nft.sh).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import signal
import socket
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LOG = logging.getLogger("retry-relay")
StreamPair = tuple[asyncio.StreamReader, asyncio.StreamWriter]
AttemptResult = tuple[asyncio.StreamReader, asyncio.StreamWriter, bytes]
SO_ORIGINAL_DST = 80
MAX_PIECE = 65536
_HTTP_METHODS = (
    b"GET ", b"POST ", b"HEAD ", b"PUT ", b"DELETE ", b"OPTIONS ", b"PATCH ",
    b"CONNECT ", b"TRACE ",
)
# Домен из недоверенного SNI/Host: только ASCII-хостнейм (punycode), без
# пробелов/кавычек/метасимволов. Максимум 253 символа, метка 1..63.
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
_MAX_TRACKED_DOMAINS = 4096


def is_valid_domain(value: str | None) -> bool:
    return bool(value and _DOMAIN_RE.match(value))


@dataclass
class RelayConfig:
    listen_host: str = "127.0.0.1"
    listen_port: int = 11080
    socks_host: str = "127.0.0.1"
    socks_port: int = 10809
    tunnel_bind_iface: str = ""
    connect_timeout: float = 3.0
    first_byte_timeout: float = 6.0
    direct_retry_interval: float = 60.0
    initial_read_timeout: float = 2.0
    socks_timeout: float = 5.0
    # сколько ждать вторую половину соединения после EOF с одной стороны;
    # без этого половинно-открытые сессии копили сокеты до EMFILE
    half_close_timeout: float = 30.0
    buffer_bytes: int = 16384
    log_max_bytes: int = 2 * 1024 * 1024
    max_connections: int = 4096
    vpn_domains_file: str = ""
    tunnel_only_domains_file: str = ""
    hopeless_file: str = ""
    settings_file: str = ""
    learned_file: str = ""
    events_file: str = ""
    status_file: str = ""
    # тестовые/отладочные переопределения (в бою не задаются)
    test_target: str = ""
    test_direct_target: str = ""


# ---------------------------------------------------------------------------
# Разбор SNI / Host / доменов
# ---------------------------------------------------------------------------

def parse_tls_sni(data: bytes) -> str | None:
    """Достать SNI из TLS ClientHello (без расшифровки)."""
    if len(data) < 9 or data[0] != 0x16:
        return None
    try:
        rec_len = int.from_bytes(data[3:5], "big")
        hs = data[5:5 + rec_len] if len(data) >= 5 + rec_len else data[5:]
        if len(hs) < 4 or hs[0] != 0x01:
            return None
        pos = 4
        pos += 2 + 32  # version + random
        if pos >= len(hs):
            return None
        sid_len = hs[pos]
        pos += 1 + sid_len
        if pos + 2 > len(hs):
            return None
        cs_len = int.from_bytes(hs[pos:pos + 2], "big")
        pos += 2 + cs_len
        if pos >= len(hs):
            return None
        comp_len = hs[pos]
        pos += 1 + comp_len
        if pos + 2 > len(hs):
            return None
        ext_total = int.from_bytes(hs[pos:pos + 2], "big")
        pos += 2
        end = min(len(hs), pos + ext_total)
        while pos + 4 <= end:
            etype = int.from_bytes(hs[pos:pos + 2], "big")
            elen = int.from_bytes(hs[pos + 2:pos + 4], "big")
            pos += 4
            if etype == 0:
                if pos + 2 > end:
                    return None
                list_len = int.from_bytes(hs[pos:pos + 2], "big")
                p = pos + 2
                list_end = min(end, p + list_len)
                while p + 3 <= list_end:
                    ntype = hs[p]
                    nlen = int.from_bytes(hs[p + 1:p + 3], "big")
                    p += 3
                    if ntype == 0 and p + nlen <= list_end:
                        name = hs[p:p + nlen].decode("ascii", "ignore").strip(".").lower()
                        return name if is_valid_domain(name) else None
                    p += nlen
            pos += elen
    except (IndexError, ValueError):
        return None
    return None


def parse_http_host(data: bytes) -> str | None:
    """Достать Host из HTTP/1.x запроса."""
    if not data.startswith(_HTTP_METHODS):
        return None
    head = data.split(b"\r\n\r\n", 1)[0]
    for line in head.split(b"\r\n")[1:]:
        if b":" not in line:
            continue
        key, value = line.split(b":", 1)
        if key.strip().lower() != b"host":
            continue
        host = value.strip().decode("latin-1").strip().strip(".")
        if host.startswith("["):
            host = host.split("]", 1)[0].lstrip("[")
        elif host.count(":") == 1:
            host = host.rsplit(":", 1)[0]
        host = host.lower()
        return host if is_valid_domain(host) else None
    return None


def extract_domain(data: bytes) -> str | None:
    if not data:
        return None
    if data[0] == 0x16:
        return parse_tls_sni(data)
    return parse_http_host(data)


def normalize_domain(value: str) -> str:
    value = (value or "").strip().strip(".").lower()
    if value.startswith("*."):
        value = value[2:]
    return value if is_valid_domain(value) else ""


def load_domain_file(path: str) -> list[str]:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    entries = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            domain = normalize_domain(line)
            if domain:
                entries.append(domain)
    return entries


def domain_matches(domain: str | None, entries: list[str]) -> bool:
    if not domain:
        return False
    domain = normalize_domain(domain)
    for raw in entries:
        entry = normalize_domain(raw)
        if not entry:
            continue
        if domain == entry or domain.endswith("." + entry):
            return True
    return False


def parse_host_port(text: str) -> tuple[str, int]:
    text = (text or "").strip()
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = rest.lstrip(":")
    else:
        host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise ValueError(f"ожидается host:port, получено {text!r}")
    return host, int(port)


def parse_original_dst(data: bytes) -> tuple[str, int] | None:
    """Разобрать struct sockaddr_in из SO_ORIGINAL_DST (IPv4)."""
    if len(data) < 8:
        return None
    port = int.from_bytes(data[2:4], "big")
    if port == 0:
        return None
    try:
        ip = socket.inet_ntoa(data[4:8])
    except OSError:
        return None
    return ip, port


def initial_complete(data: bytes, limit: int) -> bool:
    if len(data) >= limit:
        return True
    if data and data[0] == 0x16 and len(data) >= 5:
        rec_len = int.from_bytes(data[3:5], "big")
        if len(data) >= 5 + rec_len:
            return True
    if data.startswith(_HTTP_METHODS) and (b"\r\n\r\n" in data or b"\n\n" in data):
        return True
    return False


# ---------------------------------------------------------------------------
# Relay
# ---------------------------------------------------------------------------

class Relay:
    def __init__(self, cfg: RelayConfig) -> None:
        self.cfg = cfg
        self.server: asyncio.base_events.Server | None = None
        self._started = time.time()
        self._stats: dict[str, int] = {"connections": 0}
        self._domain_cache: dict[str, Any] = {"path": "", "mtime": None, "entries": []}
        self._tunnel_only_cache: dict[str, Any] = {"path": "", "mtime": None, "entries": []}
        self._hopeless_cache: dict[str, Any] = {"path": "", "mtime": None, "entries": []}
        self._policy_cache: dict[str, Any] = {"mtime": None, "value": "closed"}
        self._last_direct_probe: dict[str, float] = {}
        self._active_conns = 0

    def _prune_direct_probes(self, now_m: float) -> None:
        probes = self._last_direct_probe
        if len(probes) <= _MAX_TRACKED_DOMAINS:
            return
        # Сначала выбрасываем старые записи, затем при необходимости самые давние.
        cutoff = now_m - max(60.0, self.cfg.direct_retry_interval * 2.0)
        for domain, ts in list(probes.items()):
            if ts < cutoff:
                probes.pop(domain, None)
        if len(probes) > _MAX_TRACKED_DOMAINS:
            keep = sorted(probes.items(), key=lambda kv: kv[1], reverse=True)
            for domain, _ in keep[_MAX_TRACKED_DOMAINS // 2:]:
                probes.pop(domain, None)

    # --- служебное ------------------------------------------------------

    def stats(self) -> dict:
        return {"started_at": round(self._started, 3), **self._stats}

    def _append_line(self, path: str, line: str) -> None:
        if not path:
            return
        try:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            try:
                if p.stat().st_size > self.cfg.log_max_bytes:
                    os.replace(p, p.with_name(p.name + ".1"))
            except OSError:
                pass
            with open(p, "a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass

    def _event(self, name: str, dst: str, domain: str | None, **extra: Any) -> None:
        self._stats[name] = self._stats.get(name, 0) + 1
        rec = {"ts": round(time.time(), 3), "event": name, "dst": dst,
               "domain": domain, **extra}
        self._append_line(self.cfg.events_file, json.dumps(rec, ensure_ascii=False) + "\n")
        if self.cfg.status_file:
            try:
                p = Path(self.cfg.status_file)
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_name(p.name + ".tmp")
                tmp.write_text(json.dumps(self.stats(), ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
                os.replace(tmp, p)
            except OSError:
                pass
        # Частые события уже пишутся в events.jsonl/status.json; в системный
        # журнал — только при --log-level DEBUG, иначе syslog растёт на сотни МБ.
        LOG.debug("%s dst=%s domain=%s %s", name, dst, domain,
                  " ".join(f"{k}={v}" for k, v in extra.items()))

    def _vpn_domains(self) -> list[str]:
        path = self.cfg.vpn_domains_file
        if not path:
            return []
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            return []
        cache = self._domain_cache
        if cache["path"] != path or cache["mtime"] != mtime:
            cache.update(path=path, mtime=mtime, entries=load_domain_file(path))
        return cache["entries"]

    def _is_vpn_domain(self, domain: str | None) -> bool:
        if not domain:
            return False
        return domain_matches(domain, self._vpn_domains())

    def _tunnel_only_domains(self) -> list[str]:
        """Ручные домены из manual-domains.txt: всегда через туннель."""
        path = self.cfg.tunnel_only_domains_file
        if not path:
            return []
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            return []
        cache = self._tunnel_only_cache
        if cache["path"] != path or cache["mtime"] != mtime:
            cache.update(path=path, mtime=mtime, entries=load_domain_file(path))
        return cache["entries"]

    def _is_tunnel_only(self, domain: str | None) -> bool:
        if not domain:
            return False
        return domain_matches(domain, self._tunnel_only_domains())

    def _is_hopeless(self, domain: str | None) -> bool:
        """Домен в hopeless-списке (T => не тратим время на direct/tunnel)."""
        path = self.cfg.hopeless_file
        if not domain or not path:
            return False
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            return False
        cache = self._hopeless_cache
        if cache["path"] != path or cache["mtime"] != mtime:
            cache.update(path=path, mtime=mtime, entries=load_domain_file(path))
        return domain_matches(domain, cache["entries"])

    def _learn(self, dst: str, domain: str | None) -> None:
        ip = dst.rsplit(":", 1)[0]
        if self.cfg.learned_file:
            rec = {"ts": round(time.time(), 3), "domain": domain, "ip": ip, "dst": dst}
            self._append_line(self.cfg.learned_file, json.dumps(rec, ensure_ascii=False) + "\n")

    def _fail_policy(self) -> str:
        """fail_policy из settings.json (closed по умолчанию)."""
        path = self.cfg.settings_file
        if not path:
            return "closed"
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            return "closed"
        cache = self._policy_cache
        if cache["mtime"] != mtime:
            value = "closed"
            try:
                data = json.loads(Path(path).read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("fail_policy") in ("closed", "open"):
                    value = data["fail_policy"]
            except (OSError, ValueError):
                pass
            cache.update(mtime=mtime, value=value)
        return cache["value"]

    # --- исходный адрес / апстримы ---------------------------------------

    def _original_dst(self, sock: Any) -> tuple[str, int] | None:
        if self.cfg.test_target:
            return parse_host_port(self.cfg.test_target)
        try:
            raw = sock.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
        except (AttributeError, OSError):
            return None
        return parse_original_dst(raw)

    def _direct_target(self, dst: tuple[str, int]) -> tuple[str, int]:
        if self.cfg.test_direct_target:
            return parse_host_port(self.cfg.test_direct_target)
        return dst

    async def _open_tunnel(self, host: str, port: int) -> StreamPair:
        if self.cfg.tunnel_bind_iface:
            return await self._open_bound(self.cfg.tunnel_bind_iface, host, port)
        return await self._open_socks5(host, port)

    async def _open_bound(self, iface: str, host: str, port: int) -> StreamPair:
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setblocking(False)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE,
                            iface.encode() + b"\x00")
            await asyncio.wait_for(loop.sock_connect(sock, (host, port)),
                                   timeout=self.cfg.socks_timeout)
            return await asyncio.open_connection(sock=sock)
        except BaseException:
            sock.close()
            raise

    async def _open_socks5(self, host: str, port: int) -> StreamPair:
        reader, writer = await asyncio.open_connection(self.cfg.socks_host, self.cfg.socks_port)
        try:
            writer.write(b"\x05\x01\x00")
            await writer.drain()
            greet = await asyncio.wait_for(reader.readexactly(2), timeout=self.cfg.socks_timeout)
            if greet != b"\x05\x00":
                raise OSError("socks5: greeting rejected")
            try:
                packed = socket.inet_aton(host)
                addr = b"\x01" + packed
            except OSError:
                raw = host.encode("idna")
                if len(raw) > 255:
                    raise OSError("socks5: hostname too long") from None
                addr = b"\x03" + bytes([len(raw)]) + raw
            writer.write(b"\x05\x01\x00" + addr + struct.pack("!H", port))
            await writer.drain()
            hdr = await asyncio.wait_for(reader.readexactly(4), timeout=self.cfg.socks_timeout)
            if hdr[0] != 0x05 or hdr[1] != 0x00:
                raise OSError(f"socks5: connect failed ({hdr[1]})")
            atyp = hdr[3]
            if atyp == 1:
                await asyncio.wait_for(reader.readexactly(6), timeout=self.cfg.socks_timeout)
            elif atyp == 3:
                ln = (await asyncio.wait_for(reader.readexactly(1), timeout=self.cfg.socks_timeout))[0]
                await asyncio.wait_for(reader.readexactly(ln + 2), timeout=self.cfg.socks_timeout)
            elif atyp == 4:
                await asyncio.wait_for(reader.readexactly(18), timeout=self.cfg.socks_timeout)
            else:
                raise OSError("socks5: bad atyp")
            return reader, writer
        except BaseException:
            await _close(writer)
            raise

    # --- сессия -----------------------------------------------------------

    async def _read_initial(self, reader: asyncio.StreamReader) -> bytes:
        cfg = self.cfg
        loop = asyncio.get_running_loop()
        deadline = loop.time() + cfg.initial_read_timeout
        data = bytearray()
        while len(data) < cfg.buffer_bytes:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                chunk = await asyncio.wait_for(reader.read(4096),
                                               timeout=min(0.2, remaining))
            except asyncio.TimeoutError:
                if data:
                    break
                continue
            if not chunk:
                break
            data.extend(chunk)
            if initial_complete(bytes(data), cfg.buffer_bytes):
                break
        return bytes(data)

    async def _attempt(self, kind: str, initial: bytes, dst: tuple[str, int],
                       domain: str | None) -> AttemptResult | None:
        """Открыть апстрим, отправить буфер, дождаться первых байт ответа."""
        host, port = dst
        try:
            if kind == "direct":
                dhost, dport = self._direct_target(dst)
                ureader, uwriter = await asyncio.wait_for(
                    asyncio.open_connection(dhost, dport),
                    timeout=self.cfg.connect_timeout,
                )
            else:
                thost = domain or host
                ureader, uwriter = await asyncio.wait_for(
                    self._open_tunnel(thost, port), timeout=self.cfg.socks_timeout
                )
        except Exception as exc:  # noqa: BLE001
            LOG.debug("%s connect failed dst=%s: %s", kind, dst, exc)
            return None
        try:
            uwriter.write(initial)
            await uwriter.drain()
            first = await asyncio.wait_for(ureader.read(4096),
                                           timeout=self.cfg.first_byte_timeout)
            if not first:
                raise ConnectionError("EOF before first byte")
        except asyncio.CancelledError:
            await _close(uwriter)
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.debug("%s no response dst=%s: %s", kind, dst, exc)
            await _close(uwriter)
            return None
        return ureader, uwriter, first

    async def _relay_session(
        self,
        creader: asyncio.StreamReader,
        cwriter: asyncio.StreamWriter,
        res: AttemptResult,
    ) -> None:
        ureader, uwriter, first = res
        tasks: list[asyncio.Task] = []
        try:
            cwriter.write(first)
            await cwriter.drain()
            tasks = [
                asyncio.create_task(_pipe(creader, uwriter)),
                asyncio.create_task(_pipe(ureader, cwriter)),
            ]
            # Одна сторона закрылась (EOF) — даём второй дослать ответ, но
            # не ждём вечно: клиенты и серверы не всегда закрывают соединение
            # после FIN, и такие половинно-открытые сессии копили сокеты
            # (на бою retry-relay упирался в EMFILE «Too many open files»).
            _, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_COMPLETED
            )
            if pending:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*pending, return_exceptions=True),
                        timeout=self.cfg.half_close_timeout,
                    )
                except asyncio.TimeoutError:
                    pass
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await _close(uwriter)
            await _close(cwriter)

    async def _handle(
        self, creader: asyncio.StreamReader, cwriter: asyncio.StreamWriter
    ) -> None:
        peer = cwriter.get_extra_info("peername")
        sock = cwriter.get_extra_info("socket")
        if self._active_conns >= max(1, self.cfg.max_connections):
            LOG.warning("connection limit reached (%s), drop peer=%s",
                        self.cfg.max_connections, peer)
            await _close(cwriter)
            return
        self._active_conns += 1
        try:
            dst = self._original_dst(sock)
            if dst is None:
                LOG.warning("cannot determine original dst (peer=%s)", peer)
                return
            try:
                initial = await self._read_initial(creader)
            except Exception:  # noqa: BLE001
                initial = b""
            if not initial:
                return
            domain = extract_domain(initial)
            dst_s = f"{dst[0]}:{dst[1]}"
            self._stats["connections"] += 1
            if self._is_hopeless(domain):
                self._event("hopeless_skip", dst_s, domain)
                return
            tunnel_only = self._is_tunnel_only(domain)
            tunnel_first = tunnel_only or self._is_vpn_domain(domain)
            force_direct = False
            if tunnel_first and domain and not tunnel_only:
                # Возврат direct ok ×3: раз в direct_retry_interval пробуем
                # direct и для learned-домена; при неудаче — прозрачный retry.
                now_m = time.monotonic()
                if domain not in self._last_direct_probe:
                    self._last_direct_probe[domain] = now_m
                self._prune_direct_probes(now_m)
                last = self._last_direct_probe.get(domain, -1e9)
                if now_m - last >= self.cfg.direct_retry_interval:
                    self._last_direct_probe[domain] = now_m
                    force_direct = True
            if tunnel_first and not force_direct:
                self._event("tunnel_first_try", dst_s, domain)
                res = await self._attempt("tunnel", initial, dst, domain)
                if res:
                    self._event("tunnel_first_ok", dst_s, domain)
                    await self._relay_session(creader, cwriter, res)
                else:
                    if self._fail_policy() == "open":
                        res = await self._attempt("direct", initial, dst, domain)
                        if res:
                            self._event("fallback_direct_ok", dst_s, domain)
                            await self._relay_session(creader, cwriter, res)
                            return
                    self._event("both_fail", dst_s, domain)
                return
            res = await self._attempt("direct", initial, dst, domain)
            if res:
                self._event("direct_ok", dst_s, domain)
                await self._relay_session(creader, cwriter, res)
                return
            self._event("direct_fail", dst_s, domain)
            res = await self._attempt("tunnel", initial, dst, domain)
            if res:
                self._event("tunnel_ok", dst_s, domain)
                self._learn(dst_s, domain)
                await self._relay_session(creader, cwriter, res)
            else:
                self._event("both_fail", dst_s, domain)
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError) as exc:
            # обычный RST/EPIPE клиента или удалённого сервера — не ошибка
            # сервиса, не засоряем журнал ERROR-трейсбеками
            LOG.debug("connection closed peer=%s: %s", peer, exc)
        except Exception as exc:  # noqa: BLE001
            LOG.exception("handle error peer=%s: %s", peer, exc)
        finally:
            self._active_conns = max(0, self._active_conns - 1)
            await _close(cwriter)

    # --- жизненный цикл ---------------------------------------------------

    async def start(self) -> int:
        self.server = await asyncio.start_server(
            self._handle, self.cfg.listen_host, self.cfg.listen_port
        )
        port = self.server.sockets[0].getsockname()[1]
        LOG.info("listening on %s:%s", self.cfg.listen_host, port)
        return port

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            # В Python 3.12+ wait_closed() ждёт завершения всех handler'ов —
            # при активных соединениях stop висел бы до SIGKILL. Ждём недолго,
            # остальные задачи отменит asyncio.run().
            try:
                await asyncio.wait_for(self.server.wait_closed(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            self.server = None


async def _pipe(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        while True:
            data = await reader.read(MAX_PIECE)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except (OSError, RuntimeError):
            pass


async def _close(writer: asyncio.StreamWriter) -> None:
    try:
        writer.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        await writer.wait_closed()
    except Exception:  # noqa: BLE001
        pass


def build_config(args: argparse.Namespace) -> RelayConfig:
    lhost, lport = parse_host_port(args.listen)
    shost, sport = parse_host_port(args.socks)
    cfg = RelayConfig(
        listen_host=lhost,
        listen_port=lport,
        socks_host=shost,
        socks_port=sport,
        tunnel_bind_iface=args.bind_iface,
        connect_timeout=args.connect_timeout,
        first_byte_timeout=args.first_byte_timeout,
        direct_retry_interval=args.direct_retry_interval,
        initial_read_timeout=args.initial_read_timeout,
        socks_timeout=args.socks_timeout,
        half_close_timeout=args.half_close_timeout,
        buffer_bytes=args.buffer,
        log_max_bytes=args.log_max_bytes,
        vpn_domains_file=args.vpn_domains,
        tunnel_only_domains_file=args.tunnel_only_domains,
        hopeless_file=args.hopeless_file,
        settings_file=args.settings_file,
        learned_file=args.learned,
        events_file=args.events,
        status_file=args.status,
        test_target=args.test_target,
        test_direct_target=args.test_direct_target,
    )
    # таймауты/интервал возврата из settings.json (панель «Настройки»);
    # CLI-аргументы остаются как есть, файл лишь уточняет значения.
    path = args.settings_file
    if path:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            for key, attr, lo, hi in (
                ("relay_connect_timeout", "connect_timeout", 1.0, 15.0),
                ("relay_first_byte_timeout", "first_byte_timeout", 1.0, 20.0),
                ("relay_socks_timeout", "socks_timeout", 1.0, 15.0),
                ("relay_initial_read_timeout", "initial_read_timeout", 0.5, 10.0),
                ("relay_direct_retry_interval", "direct_retry_interval", 10.0, 600.0),
                ("buffer_bytes", "buffer_bytes", 4096.0, 65536.0),
                ("log_max_bytes", "log_max_bytes", 65536.0, 20971520.0),
            ):
                raw_value = data.get(key)
                if raw_value is None:
                    continue
                try:
                    num = float(raw_value)
                except (TypeError, ValueError):
                    continue
                if num == num and lo <= num <= hi:
                    setattr(cfg, attr, int(round(num)) if attr in ("buffer_bytes", "log_max_bytes") else num)
    return cfg


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Прозрачный TCP retry-RELAY (DIRECT → VPN)")
    p.add_argument("--listen", default="127.0.0.1:11080")
    p.add_argument("--socks", default="127.0.0.1:10809", help="socks5 активного VLESS")
    p.add_argument("--bind-iface", default="", help="bind к интерфейсу (AWG) вместо socks")
    p.add_argument("--connect-timeout", type=float, default=3.0)
    p.add_argument("--first-byte-timeout", type=float, default=6.0)
    p.add_argument("--direct-retry-interval", type=float, default=60.0,
                   help="как часто для learned-домена пробовать direct (возврат)")
    p.add_argument("--initial-read-timeout", type=float, default=2.0)
    p.add_argument("--socks-timeout", type=float, default=5.0)
    p.add_argument("--half-close-timeout", type=float, default=30.0,
                   help="ждать вторую половину TCP-сессии после EOF (сек)")
    p.add_argument("--buffer", type=int, default=16384)
    p.add_argument("--log-max-bytes", type=int, default=2 * 1024 * 1024)
    p.add_argument("--vpn-domains", default="")
    p.add_argument("--tunnel-only-domains", default="",
                   help="файл доменов, которые всегда идут через туннель без direct-проб")
    p.add_argument("--hopeless-file", default="")
    p.add_argument("--settings-file", default="",
                   help="settings.json (fail_policy=open → fallback direct при мёртвом туннеле)")
    p.add_argument("--learned", default="")
    p.add_argument("--events", default="")
    p.add_argument("--status", default="")
    p.add_argument("--test-target", default="")
    p.add_argument("--test-direct-target", default="")
    p.add_argument("--log-level", default="INFO")
    return p.parse_args(argv)


async def amain(args: argparse.Namespace) -> None:
    cfg = build_config(args)
    relay = Relay(cfg)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    await relay.start()
    try:
        await stop.wait()
    finally:
        await relay.stop()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
