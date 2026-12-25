#!/usr/bin/env python3
"""vpn-dns-proxy — локальный DNS-прокси через туннель (dns_mode=vpn_for_targets).

dnsmasq для доменов из VPN-списка шлёт запросы сюда (127.0.0.1:5354), а прокси
пересылает DNS-запрос по TCP через SOCKS5 активного VLESS (sing-box) к
1.1.1.1:53 / 8.8.8.8:53. Ответ возвращается dnsmasq. При недоступности
туннеля — SERVFAIL (без утечки запроса в прямой WAN).
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import socket
import struct
import sys
from typing import Any

LOG = logging.getLogger("vpn-dns-proxy")


def make_servfail(query: bytes) -> bytes | None:
    """Минимальный SERVFAIL-ответ на исходный вопрос."""
    if len(query) < 12:
        return None
    rd = int.from_bytes(query[2:4], "big") & 0x0100
    flags = 0x8000 | 0x0080 | 0x0002 | rd  # QR, RA, RCODE=2 (SERVFAIL), RD
    qd = int.from_bytes(query[4:6], "big")
    header = query[0:2] + flags.to_bytes(2, "big") + b"\x00\x01" + b"\x00" * 6
    if qd != 1:
        return header
    i = 12
    try:
        while query[i] != 0:
            i += 1 + query[i]
        i += 1 + 4  # root + qtype + qclass
    except IndexError:
        return None
    if i > len(query):
        return None
    return header + query[12:i]


class DnsProxy(asyncio.DatagramProtocol):
    def __init__(self, host: str, port: int, socks_host: str, socks_port: int,
                 upstreams: list[str], timeout: float = 3.0) -> None:
        self.host, self.port = host, port
        self.socks_host, self.socks_port = socks_host, socks_port
        self.upstreams = upstreams
        self.timeout = timeout
        self.transport: asyncio.DatagramTransport | None = None

    async def _socks_connect(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        r, w = await asyncio.open_connection(self.socks_host, self.socks_port)
        try:
            w.write(b"\x05\x01\x00")
            await w.drain()
            greet = await r.readexactly(2)
            if greet != b"\x05\x00":
                raise OSError("socks5 greeting rejected")
            return r, w
        except Exception:
            w.close()
            raise

    async def _query_tcp(self, upstream: str, data: bytes) -> bytes | None:
        r, w = await self._socks_connect()
        try:
            ip = socket.inet_aton(upstream)
            w.write(b"\x05\x01\x00\x01" + ip + struct.pack("!H", 53))
            await w.drain()
            hdr = await r.readexactly(4)
            if hdr[0] != 5 or hdr[1] != 0 or hdr[3] != 1:
                raise OSError(f"socks5 connect failed ({hdr[1]})")
            await r.readexactly(6)
            w.write(struct.pack("!H", len(data)) + data)
            await w.drain()
            ln = struct.unpack("!H", await r.readexactly(2))[0]
            if ln <= 0 or ln > 65535:
                return None
            return await r.readexactly(ln)
        finally:
            try:
                w.close()
            except Exception:  # noqa: BLE001
                pass

    async def resolve(self, data: bytes) -> bytes | None:
        for upstream in self.upstreams:
            try:
                resp = await asyncio.wait_for(self._query_tcp(upstream, data), timeout=self.timeout)
                if resp and len(resp) >= 12 and resp[:2] == data[:2]:
                    return resp
            except Exception as exc:  # noqa: BLE001
                LOG.debug("upstream %s failed: %s", upstream, exc)
        return make_servfail(data)

    def connection_made(self, transport: Any) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        asyncio.create_task(self._handle(data, addr))

    async def _handle(self, data: bytes, addr: Any) -> None:
        resp = await self.resolve(data)
        if resp and self.transport is not None:
            self.transport.sendto(resp, addr)


def parse_host_port(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise ValueError(f"ожидается host:port, получено {text!r}")
    return host, int(port)


async def amain(args: Any) -> None:
    host, port = parse_host_port(args.listen)
    shost, sport = parse_host_port(args.socks)
    proxy = DnsProxy(host, port, shost, sport, list(args.upstream), args.timeout)
    loop = asyncio.get_running_loop()
    await loop.create_datagram_endpoint(lambda: proxy, local_addr=(host, port))
    LOG.info("listening on %s:%s → socks %s:%s upstreams=%s", host, port, shost, sport, args.upstream)
    try:
        await asyncio.Event().wait()
    finally:
        if proxy.transport is not None:
            proxy.transport.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="DNS-прокси через туннель (SOCKS5) для dnsmasq")
    p.add_argument("--listen", default="127.0.0.1:5354")
    p.add_argument("--socks", default="127.0.0.1:10809")
    p.add_argument("--upstream", action="append", default=None,
                   help="IP DNS-сервера (несколько раз; по умолчанию 1.1.1.1 и 8.8.8.8)")
    p.add_argument("--timeout", type=float, default=3.0)
    p.add_argument("--log-level", default="INFO")
    args = p.parse_args(argv)
    if not args.upstream:
        args.upstream = ["1.1.1.1", "8.8.8.8"]
    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
