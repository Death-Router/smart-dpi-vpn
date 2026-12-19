# VPN-ядро (этап B): списки, события relay, nft-сеты, endpoint'ы

**Статус:** реализовано и установлено (`vpn-core.timer`, 10 с), вместе с relay
и watchdog. Код: `tools/vpn-core/vpn_core.py`, тесты: `tests/test_vpn_core.py`.
Архитектура: [`VPN-BLOCK-ARCHITECTURE.md`](VPN-BLOCK-ARCHITECTURE.md).

## Что делает

Каждые 10 с (и после загрузки) читает новые события `/run/retry-relay/events.jsonl`
(по offset, переживает ротацию) и ведёт состояние `/var/lib/amnezia/vpn/state.json`:

| Событие relay | Действие ядра |
|---|---|
| `tunnel_ok` / `tunnel_first_ok`, есть домен | домен → learned (TTL 6 ч), снять из hopeless |
| `tunnel_ok` / `tunnel_first_ok`, домена нет | IP → learned IP (TTL 1 ч) → nft set `vpn_learned_ip` |
| `direct_ok` по learned-домену/IP | счётчик возврата; **3 подряд** → снять из learned (relay раз в 60 с сам пробует direct для learned-домена; неудача → прозрачный retry) |
| `both_fail`, есть домен | если туннель жив (socks-проба) → hopeless (TTL 24 ч) |
| `hopeless_skip` | игнор (relay сам не пробует hopeless) |

Также:
- **TTL:** домен 6 ч, IP-only 1 ч, hopeless 24 ч; **лимит 40** целей (вытесняется
  самая старая).
- **Возврат на прямой канал:** relay раз в `--direct-retry-interval` (60 с)
  пробует direct и для learned-домена; при неудаче — прозрачный retry через
  туннель, событие `direct_fail`/`tunnel_ok`; при успехе — `direct_ok`.
  Ядро считает `direct_ok`: 3 подряд → домен снимается с туннеля (oks
  сбрасывается при неудаче). Дополнительные curl direct-пробы из ядра
  выключены по умолчанию (резолв роутера может отличаться от клиентского);
  включаются `--probe-returns` при необходимости.
- **Ручные списки**: `/var/lib/amnezia/vpn/manual-domains.txt` (включаются в
  domains.txt навсегда) и `manual-ips.txt` (в nft set `vpn_learned_ip`).
- **`domains.txt`** — домены, которые relay ведёт сразу через туннель
  (`tunnel_first`); **`hopeless.txt`** — домены, для которых relay сразу
  закрывает соединение (`hopeless_skip`, без 6-секундного ожидания).
- **Endpoint'ы туннелей:** собирает серверы из
  `/var/lib/amnezia/vless/outbound.json`, `subscription.json` (supported),
  `link-meta.json`, `/var/lib/amnezia/endpoint` (AWG); пишет их в nft set
  `vpn_endpoints` (в `awg_split`, чтобы трафик самого туннеля не маркировался
  0x100) и добавляет в `zapret2/nozapret` (исключение из дурения).
  **Это закрывает пробел: endpoint'ы XRAY раньше не были в nozapret.**

## nft-изменения (`30-awg-split.nft.template`)

- новый set `vpn_endpoints` (interval, auto-merge) — в `prerouting_mark` и
  `output_mark` первым правилом `ip daddr @vpn_endpoints counter return`
  (не маркируем трафик к серверам туннелей);
- новый set `vpn_learned_ip` (interval, auto-merge) — `mark |= 0x100` для
  IP-only learned и ручных IP;
- существующие `tg_always`, `dst_vpn`, `mark 0x100`, table 100 — без изменений.

## Файлы и сервисы

| Файл | Назначение |
|---|---|
| `tools/vpn-core/vpn_core.py` | ядро (stdlib Python, без зависимостей) → `/usr/local/sbin/vpn-core.py` |
| `packaging/files/vpn-core.service` / `.timer` | oneshot каждые 10 с, `OnBootSec=25s`; включается `install.sh` |
| `/var/lib/amnezia/vpn/state.json` | learned/learned_ips/hopeless, offset событий, endpoint'ы |
| `/var/lib/amnezia/vpn/domains.txt`, `hopeless.txt` | вход для relay |
| `/var/lib/amnezia/vpn/manual-domains.txt`, `manual-ips.txt` | ручные списки (создаются вручную/панелью) |

## Проверка

```bash
systemctl status vpn-core.timer --no-pager
sudo systemctl start vpn-core.service
sudo python3 /usr/local/sbin/vpn-core.py --dry-run --verbose   # без изменений nft
sudo cat /var/lib/amnezia/vpn/state.json | head -40
sudo cat /var/lib/amnezia/vpn/domains.txt
sudo nft list set inet awg_split vpn_learned_ip
sudo nft list set inet awg_split vpn_endpoints
sudo nft list set inet zapret2 nozapret | grep -E '185\.86|185\.230|37\.235'
```

## Ограничения / что не входит

- Панель/API настроек (`fail_policy`, DNS-режим, TTL/пороги) — этап C;
  сейчас пороги константы (env `VPN_CORE_*` для отладки).
- fail-closed (blackhole `mark 0x100` при мёртвом TUN) — этап C.
- `vpn-smart.sh` по-прежнему ведёт свой `dst_vpn` (TSPU-кандидаты, pure IP)
  и health/failover; ядро ведёт отдельные `vpn_learned_ip`/`domains.txt`.
  Детектор `vpn-smart` пробует direct через WAN, т.е. через zapret-путь;
  L7-события relay (`direct_fail`/`tunnel_ok`) теперь питают ядро.
- Amnezia Premium UI ещё не вычищен (API за freeze); панель — после решения
  по интерфейсу.
