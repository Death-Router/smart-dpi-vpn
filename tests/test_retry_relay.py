"""Тесты прототипа retry-relay (без реального nft/TPROXY)."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "retry-relay"))
import retry_relay as rr  # noqa: E402


def make_client_hello(host: str) -> bytes:
    sni = host.encode("ascii")
    server_name = b"\x00" + len(sni).to_bytes(2, "big") + sni
    sni_list = len(server_name).to_bytes(2, "big") + server_name
    ext = b"\x00\x00" + len(sni_list).to_bytes(2, "big") + sni_list
    body = (
        b"\x03\x03" + b"\x11" * 32 + b"\x00"
        + b"\x00\x02\x13\x01" + b"\x01\x00"
        + len(ext).to_bytes(2, "big") + ext
    )
    hs = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + len(hs).to_bytes(2, "big") + hs


def closed_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def start_http_server(body: bytes = b"OK"):
    async def handle(reader, writer):
        try:
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3)
        except Exception:  # noqa: BLE001
            pass
        try:
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n" + body
            )
            await writer.drain()
        except Exception:  # noqa: BLE001
            pass
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def start_raw_server(response: bytes = b"RAW-OK"):
    """Сервер, который после первых байт клиента отдаёт фиксированный ответ."""
    async def handle(reader, writer):
        try:
            await asyncio.wait_for(reader.read(4096), timeout=3)
            writer.write(response)
            await writer.drain()
        except Exception:  # noqa: BLE001
            pass
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def start_fake_socks(target_port: int):
    """Простейший SOCKS5-сервер: игнорирует dst и ведёт на target_port."""
    async def handle(reader, writer):
        uw = None
        try:
            greet = await asyncio.wait_for(reader.readexactly(2), timeout=3)
            await reader.readexactly(greet[1])
            writer.write(b"\x05\x00")
            await writer.drain()
            hdr = await asyncio.wait_for(reader.readexactly(4), timeout=3)
            atyp = hdr[3]
            if atyp == 1:
                await reader.readexactly(4)
            elif atyp == 3:
                ln = (await reader.readexactly(1))[0]
                await reader.readexactly(ln)
            elif atyp == 4:
                await reader.readexactly(16)
            await reader.readexactly(2)
            ur, uw = await asyncio.open_connection("127.0.0.1", target_port)
            writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()

            async def pipe(a, b):
                try:
                    while True:
                        data = await a.read(65536)
                        if not data:
                            break
                        b.write(data)
                        await b.drain()
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    try:
                        if b.can_write_eof():
                            b.write_eof()
                    except Exception:  # noqa: BLE001
                        pass

            await asyncio.gather(pipe(reader, uw), pipe(ur, writer),
                                 return_exceptions=True)
        except Exception:  # noqa: BLE001
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


def make_cfg(tmp_path: Path, **kw) -> rr.RelayConfig:
    cfg = rr.RelayConfig(
        listen_host="127.0.0.1",
        listen_port=0,
        connect_timeout=0.8,
        first_byte_timeout=0.8,
        initial_read_timeout=1.0,
        socks_timeout=0.8,
        vpn_domains_file=str(tmp_path / "domains.txt"),
        learned_file=str(tmp_path / "learned.jsonl"),
        events_file=str(tmp_path / "events.jsonl"),
        status_file=str(tmp_path / "status.json"),
    )
    for key, value in kw.items():
        setattr(cfg, key, value)
    return cfg


async def read_events(tmp_path: Path) -> list[dict]:
    path = tmp_path / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# Юнит-тесты разбора
# ---------------------------------------------------------------------------

def test_parse_tls_sni():
    data = make_client_hello("Example.COM")
    assert rr.parse_tls_sni(data) == "example.com"
    assert rr.parse_tls_sni(b"not tls") is None
    assert rr.parse_tls_sni(data[:10]) is None


def test_parse_http_host():
    req = b"GET /path HTTP/1.1\r\nHost: Shop.Example.org:443\r\nUser-Agent: x\r\n\r\n"
    assert rr.parse_http_host(req) == "shop.example.org"
    assert rr.parse_http_host(b"GET / HTTP/1.1\r\nUser-Agent: x\r\n\r\n") is None
    assert rr.parse_http_host(b"\x16\x03\x01") is None


def test_extract_domain():
    assert rr.extract_domain(make_client_hello("tls.example")) == "tls.example"
    assert rr.extract_domain(b"POST / HTTP/1.0\r\nHost: h.example\r\n\r\n") == "h.example"
    assert rr.extract_domain(b"") is None


def test_extract_domain_rejects_hostile_values(tmp_path):
    assert rr.parse_http_host(b"GET / HTTP/1.1\r\nHost: evil.example;id\r\n\r\n") is None
    assert rr.parse_http_host(b"GET / HTTP/1.1\r\nHost: -bad.example\r\n\r\n") is None
    assert rr.parse_http_host(b"GET / HTTP/1.1\r\nHost: " + b"a" * 64 + b".example\r\n\r\n") is None
    assert rr.parse_tls_sni(make_client_hello("bad domain.example")) is None
    assert rr.extract_domain(make_client_hello("$()bad.example")) is None
    assert rr.normalize_domain("ok.example") == "ok.example"
    assert rr.normalize_domain("bad domain") == ""
    assert not rr.is_valid_domain("-x.example")
    assert not rr.is_valid_domain("a" * 254)
    # файлы списков: невалидные строки не попадают в записи
    p = tmp_path / "domains.txt"
    p.write_text("good.example\nbad domain\n*.wild.example\n", encoding="utf-8")
    assert rr.load_domain_file(str(p)) == ["good.example", "wild.example"]


def test_direct_probe_cache_is_pruned(tmp_path):
    relay = rr.Relay(make_cfg(tmp_path))
    now_m = 1000.0
    for i in range(rr._MAX_TRACKED_DOMAINS + 10):
        relay._last_direct_probe[f"d{i}.example"] = now_m
    relay._prune_direct_probes(now_m)
    assert len(relay._last_direct_probe) <= rr._MAX_TRACKED_DOMAINS
    # устаревшие записи вычищаются при переполнении
    relay._last_direct_probe.clear()
    relay._last_direct_probe["old.example"] = 1.0
    for i in range(rr._MAX_TRACKED_DOMAINS + 1):
        relay._last_direct_probe[f"new{i}.example"] = now_m
    relay._prune_direct_probes(now_m)
    assert "old.example" not in relay._last_direct_probe
    assert len(relay._last_direct_probe) <= rr._MAX_TRACKED_DOMAINS


def test_domain_matches():
    assert rr.domain_matches("example.com", ["example.com"])
    assert rr.domain_matches("www.example.com", ["example.com"])
    assert rr.domain_matches("www.example.com", ["*.example.com"])
    assert not rr.domain_matches("notexample.com", ["example.com"])
    assert not rr.domain_matches(None, ["example.com"])


def test_parse_original_dst():
    raw = b"\x02\x00" + struct.pack("!H", 443) + socket.inet_aton("1.2.3.4") + b"\x00" * 8
    assert rr.parse_original_dst(raw) == ("1.2.3.4", 443)
    assert rr.parse_original_dst(b"") is None


def test_initial_complete():
    assert rr.initial_complete(make_client_hello("a.b"), 16384)
    assert rr.initial_complete(b"GET / HTTP/1.1\r\nHost: a\r\n\r\n", 16384)
    assert not rr.initial_complete(b"GET / HTTP/1.1\r\nHost: a", 16384)
    assert rr.initial_complete(b"x" * 100, 100)


def test_append_line_rotates(tmp_path):
    p = tmp_path / "events.jsonl"
    p.write_text("old-data", encoding="utf-8")
    cfg = make_cfg(tmp_path, events_file=str(p), log_max_bytes=5)
    relay = rr.Relay(cfg)
    relay._append_line(str(p), "new\n")
    assert (tmp_path / "events.jsonl.1").read_text(encoding="utf-8") == "old-data"
    assert p.read_text(encoding="utf-8") == "new\n"


def test_hopeless_file_loaded(tmp_path):
    (tmp_path / "hopeless.txt").write_text("dead.example\n", encoding="utf-8")
    relay = rr.Relay(make_cfg(tmp_path, hopeless_file=str(tmp_path / "hopeless.txt")))
    assert relay._is_hopeless("dead.example")
    assert relay._is_hopeless("sub.dead.example")
    assert not relay._is_hopeless("other.example")
    assert not relay._is_hopeless(None)


def test_tunnel_only_file_loaded(tmp_path):
    manual = tmp_path / "manual-domains.txt"
    manual.write_text("pinned.example\n", encoding="utf-8")
    relay = rr.Relay(make_cfg(tmp_path, tunnel_only_domains_file=str(manual)))
    assert relay._is_tunnel_only("pinned.example")
    assert relay._is_tunnel_only("sub.pinned.example")
    assert not relay._is_tunnel_only("other.example")
    assert not relay._is_tunnel_only(None)
    cfg = rr.build_config(rr.parse_args(["--tunnel-only-domains", str(manual)]))
    assert cfg.tunnel_only_domains_file == str(manual)


# ---------------------------------------------------------------------------
# Интеграционные сценарии (loopback, без nft)
# ---------------------------------------------------------------------------

def test_relay_direct_ok(tmp_path):
    async def scenario():
        http_srv, http_port = await start_http_server()
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.10:80",
            test_direct_target=f"127.0.0.1:{http_port}",
            socks_port=closed_port(),
        )
        relay = rr.Relay(cfg)
        port = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET / HTTP/1.1\r\nHost: direct.example\r\n\r\n")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(4096), timeout=5)
        assert data.startswith(b"HTTP/1.1 200 OK") and data.endswith(b"OK")
        writer.close()
        await asyncio.sleep(0.05)
        stats = relay.stats()
        assert stats["connections"] == 1
        assert stats["direct_ok"] == 1
        assert stats.get("tunnel_ok", 0) == 0
        assert stats.get("both_fail", 0) == 0
        assert json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))["direct_ok"] == 1
        events = await read_events(tmp_path)
        assert [e["event"] for e in events] == ["direct_ok"]
        assert events[0]["domain"] == "direct.example"
        await relay.stop()
        http_srv.close()
        await http_srv.wait_closed()

    asyncio.run(scenario())


def test_relay_direct_fail_retries_via_tunnel(tmp_path):
    async def scenario():
        http_srv, http_port = await start_http_server()
        socks_srv, socks_port = await start_fake_socks(http_port)
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.10:80",
            test_direct_target=f"127.0.0.1:{closed_port()}",
            socks_port=socks_port,
        )
        relay = rr.Relay(cfg)
        port = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET / HTTP/1.1\r\nHost: retry.example\r\n\r\n")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(4096), timeout=8)
        assert data.startswith(b"HTTP/1.1 200 OK") and data.endswith(b"OK")
        writer.close()
        await asyncio.sleep(0.1)
        stats = relay.stats()
        assert stats["direct_fail"] == 1
        assert stats["tunnel_ok"] == 1
        assert stats.get("direct_ok", 0) == 0
        events = [e["event"] for e in await read_events(tmp_path)]
        assert events == ["direct_fail", "tunnel_ok"]
        learned = [json.loads(x) for x in (tmp_path / "learned.jsonl").read_text(encoding="utf-8").splitlines()]
        assert learned[0]["domain"] == "retry.example"
        assert learned[0]["ip"] == "203.0.113.10"
        # домен попал в domains.txt (это делает VPN-ядро по событиям relay) —
        # следующий запрос идёт сразу через туннель
        (tmp_path / "domains.txt").write_text("retry.example\n", encoding="utf-8")
        reader2, writer2 = await asyncio.open_connection("127.0.0.1", port)
        writer2.write(b"GET /2 HTTP/1.1\r\nHost: retry.example\r\n\r\n")
        await writer2.drain()
        data2 = await asyncio.wait_for(reader2.read(4096), timeout=8)
        assert data2.startswith(b"HTTP/1.1 200 OK")
        writer2.close()
        await asyncio.sleep(0.1)
        events = [e["event"] for e in await read_events(tmp_path)]
        assert events == ["direct_fail", "tunnel_ok", "tunnel_first_try", "tunnel_first_ok"]
        await relay.stop()
        for srv in (http_srv, socks_srv):
            srv.close()
            await srv.wait_closed()

    asyncio.run(scenario())


def test_relay_tunnel_first_for_vpn_domain(tmp_path):
    async def scenario():
        http_srv, http_port = await start_http_server()
        socks_srv, socks_port = await start_fake_socks(http_port)
        (tmp_path / "domains.txt").write_text("# комментарий\nvpn.example\n", encoding="utf-8")
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.20:80",
            test_direct_target=f"127.0.0.1:{closed_port()}",
            socks_port=socks_port,
        )
        relay = rr.Relay(cfg)
        port = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET / HTTP/1.1\r\nHost: vpn.example\r\n\r\n")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(4096), timeout=8)
        assert data.startswith(b"HTTP/1.1 200 OK")
        writer.close()
        await asyncio.sleep(0.1)
        stats = relay.stats()
        assert stats["tunnel_first_ok"] == 1
        assert stats.get("direct_fail", 0) == 0
        assert stats.get("direct_ok", 0) == 0
        assert not (tmp_path / "learned.jsonl").exists()
        await relay.stop()
        for srv in (http_srv, socks_srv):
            srv.close()
            await srv.wait_closed()

    asyncio.run(scenario())


def test_relay_tunnel_only_domain_skips_direct_probe(tmp_path):
    """Ручной домен всегда через туннель: direct-проба не запускается даже по интервалу."""
    async def scenario():
        http_srv, http_port = await start_http_server()
        socks_srv, socks_port = await start_fake_socks(http_port)
        manual = tmp_path / "manual-domains.txt"
        manual.write_text("pinned.example\n", encoding="utf-8")
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.80:80",
            test_direct_target=f"127.0.0.1:{closed_port()}",
            socks_port=socks_port,
            tunnel_only_domains_file=str(manual),
            direct_retry_interval=0.1,
        )
        relay = rr.Relay(cfg)
        port = await relay.start()
        for path in (b"/1", b"/2"):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET " + path + b" HTTP/1.1\r\nHost: pinned.example\r\n\r\n")
            await writer.drain()
            data = await asyncio.wait_for(reader.read(4096), timeout=8)
            assert data.startswith(b"HTTP/1.1 200 OK")
            writer.close()
            await asyncio.sleep(0.15)
        stats = relay.stats()
        assert stats["tunnel_first_ok"] == 2
        assert stats.get("direct_fail", 0) == 0
        assert stats.get("direct_ok", 0) == 0
        events = [e["event"] for e in await read_events(tmp_path)]
        assert events == ["tunnel_first_try", "tunnel_first_ok",
                          "tunnel_first_try", "tunnel_first_ok"]
        await relay.stop()
        for srv in (http_srv, socks_srv):
            srv.close()
            await srv.wait_closed()

    asyncio.run(scenario())


def test_relay_tls_sni_tunnel_first(tmp_path):
    async def scenario():
        raw_srv, raw_port = await start_raw_server(b"RAW-OK")
        socks_srv, socks_port = await start_fake_socks(raw_port)
        (tmp_path / "domains.txt").write_text("tls.example\n", encoding="utf-8")
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.30:443",
            test_direct_target=f"127.0.0.1:{closed_port()}",
            socks_port=socks_port,
        )
        relay = rr.Relay(cfg)
        port = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(make_client_hello("tls.example"))
        await writer.drain()
        data = await asyncio.wait_for(reader.read(4096), timeout=8)
        assert data == b"RAW-OK"
        writer.close()
        await asyncio.sleep(0.1)
        events = await read_events(tmp_path)
        assert events[-1]["event"] == "tunnel_first_ok"
        assert events[-1]["domain"] == "tls.example"
        await relay.stop()
        for srv in (raw_srv, socks_srv):
            srv.close()
            await srv.wait_closed()

    asyncio.run(scenario())


def test_relay_both_fail(tmp_path):
    async def scenario():
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.40:80",
            test_direct_target=f"127.0.0.1:{closed_port()}",
            socks_port=closed_port(),
        )
        relay = rr.Relay(cfg)
        port = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET / HTTP/1.1\r\nHost: dead.example\r\n\r\n")
        await writer.drain()
        try:
            data = await asyncio.wait_for(reader.read(4096), timeout=5)
        except (ConnectionError, asyncio.IncompleteReadError):
            data = b""
        assert data == b""
        writer.close()
        await asyncio.sleep(0.1)
        stats = relay.stats()
        assert stats["both_fail"] == 1
        assert stats["direct_fail"] == 1
        assert stats.get("tunnel_ok", 0) == 0
        events = [e["event"] for e in await read_events(tmp_path)]
        assert events == ["direct_fail", "both_fail"]
        await relay.stop()

    asyncio.run(scenario())


def test_relay_hopeless_skip(tmp_path):
    async def scenario():
        (tmp_path / "hopeless.txt").write_text("dead.example\n", encoding="utf-8")
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.50:80",
            test_direct_target=f"127.0.0.1:{closed_port()}",
            socks_port=closed_port(),
            hopeless_file=str(tmp_path / "hopeless.txt"),
        )
        relay = rr.Relay(cfg)
        port = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET / HTTP/1.1\r\nHost: dead.example\r\n\r\n")
        await writer.drain()
        try:
            data = await asyncio.wait_for(reader.read(4096), timeout=3)
        except (ConnectionError, asyncio.IncompleteReadError):
            data = b""
        assert data == b""
        writer.close()
        await asyncio.sleep(0.1)
        stats = relay.stats()
        assert stats["hopeless_skip"] == 1
        assert stats.get("direct_fail", 0) == 0
        assert [e["event"] for e in await read_events(tmp_path)] == ["hopeless_skip"]
        await relay.stop()

    asyncio.run(scenario())


def test_learned_domain_periodic_direct_probe(tmp_path):
    """Для learned-домена direct пробуется раз в interval; неудача → retry в туннель."""
    async def scenario():
        http_srv, http_port = await start_http_server()
        socks_srv, socks_port = await start_fake_socks(http_port)
        (tmp_path / "domains.txt").write_text("probe.example\n", encoding="utf-8")
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.60:80",
            test_direct_target=f"127.0.0.1:{closed_port()}",
            socks_port=socks_port,
            direct_retry_interval=0.15,
        )
        relay = rr.Relay(cfg)
        port = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /1 HTTP/1.1\r\nHost: probe.example\r\n\r\n")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(4096), timeout=8)
        assert data.startswith(b"HTTP/1.1 200 OK")
        writer.close()
        await asyncio.sleep(0.2)
        reader2, writer2 = await asyncio.open_connection("127.0.0.1", port)
        writer2.write(b"GET /2 HTTP/1.1\r\nHost: probe.example\r\n\r\n")
        await writer2.drain()
        data2 = await asyncio.wait_for(reader2.read(4096), timeout=8)
        assert data2.startswith(b"HTTP/1.1 200 OK")
        writer2.close()
        await asyncio.sleep(0.1)
        events = [e["event"] for e in await read_events(tmp_path)]
        assert events == ["tunnel_first_try", "tunnel_first_ok", "direct_fail", "tunnel_ok"]
        await relay.stop()
        for srv in (http_srv, socks_srv):
            srv.close()
            await srv.wait_closed()

    asyncio.run(scenario())


def test_fail_policy_open_falls_back_to_direct(tmp_path):
    """fail_policy=open: туннель для learned-домена мёртв → fallback direct."""
    async def scenario():
        http_srv, http_port = await start_http_server()
        (tmp_path / "domains.txt").write_text("open.example\n", encoding="utf-8")
        (tmp_path / "settings.json").write_text('{"fail_policy":"open"}', encoding="utf-8")
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.70:80",
            test_direct_target=f"127.0.0.1:{http_port}",
            socks_port=closed_port(),
            settings_file=str(tmp_path / "settings.json"),
        )
        relay = rr.Relay(cfg)
        port = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET / HTTP/1.1\r\nHost: open.example\r\n\r\n")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(4096), timeout=8)
        assert data.startswith(b"HTTP/1.1 200 OK")
        writer.close()
        await asyncio.sleep(0.1)
        events = [e["event"] for e in await read_events(tmp_path)]
        assert events == ["tunnel_first_try", "fallback_direct_ok"]
        await relay.stop()
        http_srv.close()
        await http_srv.wait_closed()

    asyncio.run(scenario())


def test_default_timeouts_are_increased():
    cfg = rr.RelayConfig()
    assert cfg.connect_timeout == 3.0
    assert cfg.first_byte_timeout == 6.0
    assert cfg.initial_read_timeout == 2.0
    assert cfg.socks_timeout == 5.0
    args = rr.parse_args([])
    assert args.connect_timeout == 3.0
    assert args.first_byte_timeout == 6.0
    assert args.initial_read_timeout == 2.0
    assert args.socks_timeout == 5.0


def test_build_config_reads_timeouts_from_settings(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({
        "fail_policy": "closed", "dns_mode": "direct",
        "relay_connect_timeout": 2.5, "relay_first_byte_timeout": 7.0,
        "relay_socks_timeout": 4.5, "relay_initial_read_timeout": 1.5,
        "relay_direct_retry_interval": 90.0,
        "buffer_bytes": 32768, "log_max_bytes": 1048576,
    }), encoding="utf-8")
    args = rr.parse_args(["--settings-file", str(p)])
    cfg = rr.build_config(args)
    assert cfg.connect_timeout == 2.5 and cfg.first_byte_timeout == 7.0
    assert cfg.socks_timeout == 4.5 and cfg.initial_read_timeout == 1.5
    assert cfg.direct_retry_interval == 90.0
    assert cfg.buffer_bytes == 32768 and cfg.log_max_bytes == 1048576
    # без файла/с мусором — дефолты
    cfg2 = rr.build_config(rr.parse_args(["--settings-file", str(tmp_path / "nope.json")]))
    assert cfg2.connect_timeout == 3.0 and cfg2.first_byte_timeout == 6.0


def test_half_closed_connection_is_released(tmp_path):
    """Клиент закрыл соединение, сервер держит — relay обязан отпустить сокет."""
    async def scenario():
        loop = asyncio.get_running_loop()
        got_eof = asyncio.Event()

        async def sticky(reader, writer):
            try:
                await reader.read(4096)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK")
                await writer.drain()
                while True:
                    data = await reader.read(4096)
                    if not data:
                        got_eof.set()
                        break
                # сервер получил FIN, но соединение не закрывает
                await asyncio.sleep(30)
            except Exception:  # noqa: BLE001
                pass
            finally:
                writer.close()

        srv = await asyncio.start_server(sticky, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        cfg = make_cfg(
            tmp_path,
            test_target="203.0.113.10:80",
            test_direct_target=f"127.0.0.1:{port}",
            socks_port=closed_port(),
            half_close_timeout=0.2,
        )
        relay = rr.Relay(cfg)
        lport = await relay.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", lport)
        writer.write(b"GET / HTTP/1.1\r\nHost: sticky.example\r\n\r\n")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(4096), timeout=3)
        assert data.startswith(b"HTTP/1.1 200 OK")
        writer.close()
        await writer.wait_closed()
        await asyncio.wait_for(got_eof.wait(), timeout=3)
        leaked = True
        deadline = loop.time() + 3
        while loop.time() < deadline:
            handlers = [
                task for task in asyncio.all_tasks()
                if task.get_coro().__qualname__.endswith("_handle")
            ]
            if not handlers:
                leaked = False
                break
            await asyncio.sleep(0.05)
        assert not leaked, "relay держит половинно-закрытую сессию"
        await relay.stop()
        srv.close()

    asyncio.run(scenario())


def test_socks_timeout_releases_socket(tmp_path):
    """Отмена socks-попытки по таймауту должна закрывать сокет (а не течь fd)."""
    async def scenario():
        closed = asyncio.Event()

        async def silent(reader, writer):
            try:
                while await reader.read(4096):
                    pass
            except Exception:  # noqa: BLE001
                pass
            finally:
                closed.set()
                writer.close()

        srv = await asyncio.start_server(silent, "127.0.0.1", 0)
        sport = srv.sockets[0].getsockname()[1]
        cfg = make_cfg(
            tmp_path,
            socks_port=sport,
            socks_timeout=5.0,
        )
        relay = rr.Relay(cfg)
        # имитируем отмену socks-попытки (как при внешнем wait_for/таймауте)
        task = asyncio.create_task(relay._open_tunnel("slow.example", 443))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await asyncio.wait_for(closed.wait(), timeout=1)
        srv.close()

    asyncio.run(scenario())


def test_events_logged_at_debug_not_info(tmp_path, caplog):
    """Частые события relay не должны засорять syslog на уровне INFO:
    они и так пишутся в events.jsonl/status.json, а в журнал — только DEBUG."""
    relay = rr.Relay(make_cfg(tmp_path))
    with caplog.at_level(logging.INFO, logger="retry-relay"):
        relay._event("direct_ok", "203.0.113.1:443", "example.com")
    assert not [r for r in caplog.records if "direct_ok" in r.getMessage()]
    assert relay.stats()["direct_ok"] == 1
    lines = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["event"] == "direct_ok"
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="retry-relay"):
        relay._event("both_fail", "203.0.113.1:443", "example.com")
    assert any(r.levelno == logging.DEBUG and "both_fail" in r.getMessage()
               for r in caplog.records)
