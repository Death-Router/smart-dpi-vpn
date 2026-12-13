#!/usr/bin/env python3
"""premium-fetch — получение AWG-конфигов Amnezia Premium через gateway API.

Заменяет ручной цикл «подключиться в приложении → экспортировать backup»:
ходит в v1/config напрямую (через прокси-список из S3), расшифровывает ответ,
подставляет локальный приватный ключ и пишет готовый .conf.

Команды:
  account  — показать лимит устройств и выданные конфиги (слоты)
  fetch    — получить конфиг страны в слот installation_uuid
  revoke   — освободить слот (отозвать конфиг)

Секреты: activation key (vpn://) и полученные .conf содержат приватные ключи.
Ключ читается из файла (по умолчанию /etc/amnezia/premium/activation.key),
в аргументах и логах не печатается.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import uuid
import zlib

import requests
from cryptography.hazmat.primitives import padding as sympad
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding as asympad
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

GATEWAY_KEY_PEM = """-----BEGIN PUBLIC KEY-----
MIICIjANBgkqhkiG9w0BAQEFAAOCAg8AMIICCgKCAgEAj5mxl/4DL3Sk89ntxs5G
X3JawGQWIoq6rvNkOzNGuNgedNS2+pi6hZl3Izl1Io9om4KiUlMT6mgLO1hTr9q+
s7CYhlvroFA7ErucF+9L+7FCt0Igi0kIK/R2/vxd/2HaUrorn/aSvvutkYwbfxqW
SwtzE+RuBeDWGvEt937OW0oqYONPYv9E4T56Dz/EZ6v2t8ejAnKLbGD/GocMmipK
7etFSiSMAB2RmaztqTq4NleBepfO80XpYlW9pCSXuHcE8wxHczkzxsbyMAMsG/K3
vUQY6qPtohqqzSSBwa/8u2ptNHBeor7l7DdYXeR/Nqcc4z92VUkZ5lOVR4evkS5V
/wQqp5tnOJEj3NjUhEhXFoNEapbZd1bh6iQoUk7jC1TdvKJ/nPKGZAsHRpr0rNKz
fx/N/Oo6lr2yh/+ps6VxTkbPmB6E85WOO3UvjImZUY0XQdBjWle/4iJLdEC77Nr0
jXhdgeypucy6jkB6iBHMeVMlrNMEV7UxoBR/cCNx55zu/8sml5ByiDvCDT7sRomN
NgVt5S/FaVjYuzFUifJ12ToChXFgESKFmuso7WluEaWvMIGREdrMrKQKHfYLOzWF
2B5ZJDqw4o03fU4J/6rw61M1b+rjVpXMjPnzc2A+RgcjTvXv955gfZkwe4lt5wk/
3j8zMVo3+zLrMTAaEeIUM0UCAwEAAQ==
-----END PUBLIC KEY-----"""

# Зеркала списка gateway-прокси (публичные, из amnezia-client defaults).
PROXY_BASES = [
    "https://s3.eu-north-1.amazonaws.com/amnezia/",
    "https://storage.googleapis.com/lambda-list/",
    "https://amnzstrg01.blob.core.windows.net/lambda-list/",
    "https://objectstorage.eu-zurich-1.oraclecloud.com/n/zrhfyaq6qxvh/b/lambda-list/o/",
    "https://storage.mwsapis.ru/lambda-list/",
    "https://46.8.209.252/lambda-list/",
]
GATEWAY = "http://gw.amnezia.org:80/v1/config"
DEFAULT_KEY = "/etc/amnezia/premium/activation.key"


class ApiError(RuntimeError):
    pass


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def aes_enc(data: bytes, key: bytes, iv: bytes) -> bytes:
    padder = sympad.PKCS7(128).padder()
    return Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor().update(
        padder.update(data) + padder.finalize()
    )


def aes_dec(data: bytes, key: bytes, iv: bytes) -> bytes:
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor().update(data)
    unpadder = sympad.PKCS7(128).unpadder()
    return unpadder.update(dec) + unpadder.finalize()


def load_activation(path: str) -> dict:
    """Ключ активации из файла vpn:// или из любого .backup AmneziaVPN."""
    try:
        raw = open(path, encoding="utf-8").read().strip()
    except FileNotFoundError:
        print(
            f"нет ключа: {path}\n"
            "Укажите --key FILE или введите ключ в панели (Smart VPN → Amnezia Premium).",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    except OSError as exc:
        print(f"не удалось прочитать ключ {path}: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    if not raw:
        print(f"пустой файл ключа: {path}", file=sys.stderr)
        raise SystemExit(2)
    if raw.startswith("vpn://"):
        payload = base64.urlsafe_b64decode(raw.split("://", 1)[1] + "=" * (-len(raw.split("://", 1)[1]) % 4))
        doc = json.loads(zlib.decompress(payload[4:]))
        auth = doc.get("auth_data", {})
        api = doc.get("api_config", {})
        return {"api": api, "auth": auth}
    data = json.loads(raw)
    srv = json.loads(data["Servers/serversList"])[0]
    return {"api": srv["api_config"], "auth": srv.get("auth_data", {})}


def proxy_urls(api: dict) -> list[str]:
    digest = hashlib.sha512(GATEWAY_KEY_PEM.strip().encode()).digest()
    key, iv = digest[:32], digest[32:48]
    names = []
    if api.get("service_type"):
        names.append(b64u(f"endpoints-{api['service_type']}-{api.get('user_country_code', '')}".encode()) + ".json")
    names.append("endpoints.json")
    for name in names:
        for base in PROXY_BASES:
            try:
                r = requests.get(base + name, timeout=6)
                if r.status_code != 200 or not r.content:
                    continue
                urls = json.loads(aes_dec(base64.b64decode("".join(r.text.split())), key, iv))
                if urls:
                    return urls
            except Exception:  # noqa: BLE001
                continue
    return []


def request(key: dict, endpoint: str, payload: dict) -> dict:
    """POST /v1/<endpoint> с шифрованием запроса/ответа."""
    aes_key, iv32 = os.urandom(32), os.urandom(32)
    key_json = json.dumps(
        {"aes_key": b64(aes_key), "aes_iv": b64(iv32), "aes_salt": b64(os.urandom(8))},
        separators=(",", ":"),
    ).encode()
    rsa_pub = serialization.load_pem_public_key(GATEWAY_KEY_PEM.encode())
    body = {
        "key_payload": b64(rsa_pub.encrypt(key_json, asympad.PKCS1v15())),
        "api_payload": b64(aes_enc(json.dumps(payload, separators=(",", ":")).encode(), aes_key, iv32[:16])),
    }
    targets = [GATEWAY] + [p.rstrip("/") + f"/v1/{endpoint}" for p in proxy_urls(key["api"])]
    last = None
    last_obj = None
    for url in targets:
        try:
            r = requests.post(
                url,
                json=body,
                headers={"Content-Type": "application/json", "X-Client-Request-ID": str(uuid.uuid4())},
                # прямой gateway из РФ обычно молчит: не ждём 15 с, сразу прокси
                timeout=5 if url == GATEWAY else 15,
            )
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__} ({url.split('/')[2]})"
            continue
        try:
            obj = json.loads(aes_dec(r.content, aes_key, iv32[:16]))
        except Exception:  # noqa: BLE001
            last = f"HTTP {r.status_code}, ответ не расшифрован ({url.split('/')[2]})"
            continue
        obj["_status"] = r.status_code
        if r.status_code == 200:
            return obj
        last_obj = obj
        continue
    if last_obj is not None:
        return last_obj
    raise ApiError(last or "gateway недоступен")


def base_payload(key: dict, uuid_str: str) -> dict:
    api = key["api"]
    return {
        "os_version": "Linux",
        "app_version": "5.0.3.0",
        "cli_name": "AmneziaVPN",
        "distribution": "linux",
        "installation_uuid": uuid_str,
        "user_country_code": api.get("user_country_code", "ru"),
        "service_type": api.get("service_type", "amnezia-premium"),
        "auth_data": key["auth"],
    }


def new_public_key() -> str:
    priv = x25519.X25519PrivateKey.generate()
    return b64(priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


def public_key_from_conf(path: str) -> str | None:
    """Публичный ключ устройства из существующего awg-конфига."""
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return None
    match = re.search(r"(?m)^PrivateKey\s*=\s*(\S+)", text)
    if not match:
        return None
    try:
        priv = x25519.X25519PrivateKey.from_private_bytes(base64.b64decode(match.group(1)))
    except Exception:  # noqa: BLE001
        return None
    return b64(priv.public_key().public_bytes(serialization.Encoding.Raw,
                                              serialization.PublicFormat.Raw))


def cmd_account(args) -> int:
    key = load_activation(args.key)
    obj = request(key, "account_info", {
        **base_payload(key, args.uuid or str(uuid.uuid4())),
        "cli_version": "5.0.3.0",
        "subscription_status": "active",
    })
    if obj.get("_status") != 200:
        if getattr(args, "json", False):
            print(json.dumps({
                "ok": False,
                "status": obj.get("_status"),
                "message": obj.get("message", ""),
            }, ensure_ascii=False))
        else:
            print("gateway:", obj.get("_status"), obj.get("message", ""))
        return 2
    slots = [
        {
            "uuid": c.get("installation_uuid"),
            "country": c.get("server_country_code"),
            "type": c.get("source_type"),
            "last_downloaded": c.get("last_downloaded", ""),
            "os_version": c.get("os_version"),
        }
        for c in obj.get("issued_configs") or []
    ]
    countries = [
        {
            "code": c.get("server_country_code"),
            "name": c.get("server_country_name"),
            "protocols": c.get("available_protocols") or [],
        }
        for c in obj.get("available_countries") or []
    ]
    if getattr(args, "json", False):
        print(json.dumps({
            "ok": True,
            "devices": obj.get("active_device_count"),
            "max_devices": obj.get("max_device_count"),
            "subscription_end": obj.get("subscription_end_date"),
            "slots": slots,
            "countries": countries,
        }, ensure_ascii=False))
        return 0
    print(f"устройства: {obj.get('active_device_count')}/{obj.get('max_device_count')}")
    print(f"подписка до: {obj.get('subscription_end_date')}")
    print("слоты:")
    for c in slots:
        print(f"  {c['uuid']}  {str(c['country']):8} {str(c['type']):16} "
              f"{c['last_downloaded'][:10]}  {c['os_version']}")
    return 0


def fetch_config(key: dict, country: str, uuid_str: str) -> tuple[str, dict]:
    priv = x25519.X25519PrivateKey.generate()
    priv_raw = priv.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    pub = b64(priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    payload = {
        **base_payload(key, uuid_str),
        "server_country_code": country,
        "service_protocol": "awg",
        "public_key": pub,
        "is_connect_event": True,
    }
    obj = request(key, "config", payload)
    if obj.get("_status") != 200:
        raise ApiError(f"gateway {obj.get('_status')}: {obj.get('message', '')}")
    cfg = obj.get("config")
    if not cfg:
        raise ApiError("в ответе нет config")
    raw = base64.urlsafe_b64decode(cfg.split("://", 1)[1] + "=" * (-len(cfg.split("://", 1)[1]) % 4))
    inner = json.loads(zlib.decompress(raw[4:]))
    container = inner["containers"][0]
    lc = container["awg"]["last_config"]
    if isinstance(lc, str):
        lc = json.loads(lc)
    return render(lc["config"], b64(priv_raw)), lc


def render(text: str, priv_b64: str) -> str:
    iface, peer, cur = [], [], None
    for line in text.splitlines():
        line = line.rstrip()
        if line.startswith("[Interface]"):
            cur = iface
            continue
        if line.startswith("[Peer]"):
            cur = peer
            continue
        if not line.strip() or line.startswith("DNS"):
            continue
        if line.startswith(("Table", "MTU", "PostUp", "PostDown")):
            continue
        if cur is not None:
            cur.append(line.replace("$WIREGUARD_CLIENT_PRIVATE_KEY", priv_b64))
    out = ["[Interface]", "Table = off", "MTU = 1280",
           "PostUp = /usr/local/sbin/awg-hook.sh up",
           "PostDown = /usr/local/sbin/awg-hook.sh down"] + iface + ["[Peer]"] + peer
    return "\n".join(out) + "\n"


def build_vless_outbound(outbounds: list[dict]) -> dict:
    """Превратить xray-outbound gateway в sing-box outbound (vless+REALITY).

    Роутер использует sing-box: у него есть TUN, который умеет принимать
    помеченные nftables пакеты (TCP+UDP) без tproxy/tun2socks.
    """
    proxy = next((o for o in outbounds if o.get("protocol") == "vless"), None)
    if proxy is None:
        raise ApiError("в конфиге gateway нет vless-outbound")
    try:
        vnext = proxy["settings"]["vnext"][0]
        user = (vnext.get("users") or [{}])[0]
    except (KeyError, IndexError) as exc:
        raise ApiError(f"неразборчивый vless-outbound: {exc}") from exc
    stream = proxy.get("streamSettings") or {}
    reality = stream.get("realitySettings") or {}
    tls = {
        "enabled": True,
        "server_name": reality.get("serverName") or vnext.get("address", ""),
        "utls": {
            "enabled": True,
            "fingerprint": reality.get("fingerprint") or "chrome",
        },
    }
    if stream.get("security") == "reality":
        tls["reality"] = {
            "enabled": True,
            "public_key": reality.get("publicKey", ""),
            "short_id": reality.get("shortId", "") or "",
        }
    outbound = {
        "type": "vless",
        "tag": "proxy",
        "server": vnext["address"],
        "server_port": vnext["port"],
        "uuid": user.get("id", ""),
        "tls": tls,
    }
    if user.get("flow"):
        outbound["flow"] = user["flow"]
    return outbound


def fetch_vless(key: dict, country: str, slot: str) -> tuple[dict, dict]:
    """Запросить VLESS-конфиг страны; вернуть (sing-box outbound, info).

    Для VLESS gateway ждёт в `public_key` UUID клиента, а не x25519-ключ
    (так делает клиент Amnezia: publicKeyForProtocol → xrayUuid). Сервер
    подставляет этот UUID в `id` outbound'а — проверяем, что вернулся наш.
    """
    client_uuid = str(uuid.uuid4())
    obj = request(key, "config", {
        **base_payload(key, slot),
        "server_country_code": country,
        "service_protocol": "vless",
        "public_key": client_uuid,
        "is_connect_event": True,
    })
    if obj.get("_status") != 200:
        raise ApiError(f"gateway {obj.get('_status')}: {obj.get('message', '')}")
    cfg = obj.get("config") or ""
    if "://" not in cfg:
        raise ApiError("в ответе gateway нет config")
    data = cfg.split("://", 1)[1]
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        inner = json.loads(zlib.decompress(raw[4:]))
        last = inner["containers"][0]["xray"]["last_config"]
        if isinstance(last, str):
            last = json.loads(last)
    except (ValueError, KeyError, IndexError, zlib.error) as exc:
        raise ApiError(f"не удалось разобрать VLESS-конфиг: {exc}") from exc

    outbound = build_vless_outbound(last.get("outbounds") or [])
    if outbound.get("uuid") != client_uuid:
        raise ApiError("gateway вернул не наш UUID клиента")
    tls = outbound.get("tls") or {}
    info = {
        "country": country,
        "slot": slot,
        "server": outbound.get("server"),
        "port": outbound.get("server_port"),
        "sni": tls.get("server_name", ""),
        "fingerprint": (tls.get("utls") or {}).get("fingerprint", ""),
        "flow": outbound.get("flow", ""),
    }
    return outbound, info


def cmd_fetch(args) -> int:
    key = load_activation(args.key)
    slot = args.slot or str(uuid.uuid4())
    if getattr(args, "proto", "awg") == "vless":
        outbound, info = fetch_vless(key, args.country, slot)
        out = args.out or f"{args.country}-vless.json"
        with open(out, "w", newline="\n") as fh:
            json.dump(outbound, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(out, 0o600)
        print(
            f"{info['country']}: {info['server']}:{info['port']} -> {out} "
            f"(vless/sing-box, слот {slot}, sni={info['sni'] or '—'})"
        )
        return 0
    conf, lc = fetch_config(key, args.country, slot)
    out = args.out or f"{args.country}.conf"
    with open(out, "w", newline="\n") as fh:
        fh.write(conf)
    os.chmod(out, 0o600)
    print(f"{args.country}: {lc.get('hostName')}:{lc.get('port')} -> {out} (слот {slot})")
    return 0


def cmd_revoke(args) -> int:
    key = load_activation(args.key)
    if not args.yes:
        print("нужен --yes: отзыв конфига освобождает слот, но ломает устройство, которое им пользуется")
        return 1
    service_type = key["api"].get("service_type", "amnezia-premium")
    if getattr(args, "native", False):
        # native-конфиги (country_config) отзываются отдельным endpoint'ом
        # и не привязаны к installation_uuid
        payload = {
            "user_country_code": key["api"].get("user_country_code", "ru"),
            "server_country_code": args.country,
            "service_type": service_type,
            "service_protocol": "awg",
            "auth_data": key["auth"],
        }
        endpoint = "revoke_native_config"
    else:
        payload = {
            **base_payload(key, args.uuid),
            "server_country_code": args.country,
            "service_type": service_type,
        }
        endpoint = "revoke_config"
    obj = request(key, endpoint, payload)
    print("gateway:", obj.get("_status"), obj.get("message", ""))
    return 0 if obj.get("_status") in (200, 404) else 2


def main() -> int:
    ap = argparse.ArgumentParser(description="Amnezia Premium gateway: конфиги без приложения")
    ap.add_argument("--key", default=DEFAULT_KEY, help=f"vpn:// или .backup (по умолчанию {DEFAULT_KEY})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("account", help="лимит устройств и выданные конфиги")
    p.add_argument("--uuid")
    p.add_argument("--json", action="store_true", help="машиночитаемый вывод")
    p.set_defaults(func=cmd_account)

    p = sub.add_parser("fetch", help="получить конфиг страны")
    p.add_argument("country")
    p.add_argument("--slot", help="installation_uuid существующего слота (иначе новый)")
    p.add_argument("--out", help="куда писать .conf (awg) или .json (vless)")
    p.add_argument(
        "--proto",
        choices=("awg", "vless"),
        default="awg",
        help="awg — конфиг AmneziaWG (по умолчанию); vless — xray-конфиг для роутера",
    )
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("revoke", help="освободить слот")
    p.add_argument("--uuid", required=True)
    p.add_argument("--country", required=True)
    p.add_argument("--native", action="store_true", help="отозвать native-конфиг (country_config)")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_revoke)

    args = ap.parse_args()
    try:
        return args.func(args)
    except ApiError as exc:
        print("ошибка:", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())







