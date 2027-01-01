# VPN-ядро (этап B): списки, события relay, nft-сеты, endpoint'ы

**Статус:** реализовано и установлено (`vpn-core.timer`, 10 с), вместе с relay
и watchdog. Код: `tools/vpn-core/vpn_core.py`, тесты: `tests/test_vpn_core.py`.
Архитектура: [`VPN-BLOCK-ARCHITECTURE.md`](VPN-BLOCK-ARCHITECTURE.md).

## Что делает

Каждые 10 с (и после загрузки) читает новые события `/run/retry-relay/events.jsonl`
(по offset, переживает ротацию) и ведёт состояние в SQLite (schema v10):
цели — `vpn_core_targets`, служебные поля — `vpn_core_runtime`; legacy
`state.json` — только fallback до миграции v10 и в файловых тестах:

| Событие relay | Действие ядра |
|---|---|
| `tunnel_ok` / `tunnel_first_ok`, есть домен | домен → learned (TTL 6 ч), снять из hopeless |
| `tunnel_ok` / `tunnel_first_ok`, домена нет | IP → learned IP (TTL 1 ч) → nft set `vpn_learned_ip` |
| `direct_ok` по learned-домену/IP | счётчик возврата; **3 подряд** → снять из learned (relay раз в 60 с сам пробует direct для learned-домена; неудача → прозрачный retry) |
| `both_fail`, есть домен | если туннель жив (socks-проба) → hopeless (TTL 24 ч) |
| `hopeless_skip` | игнор (relay сам не пробует hopeless) |

**Согласованность состояния.** `vpn_core_targets` меняют и `vpn-core` (таймер),
и панель (`app/vpn_lists.py` — удаление/очистка списков). Оба берут общий
файловый замок `state.json.lock` (POSIX `flock`), а ядро перечитывает состояние
из SQLite под замком в начале каждого цикла. Поэтому долгий цикл ядра не
затирает правку панели, сделанную во время цикла.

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
- **Ручные списки**: `/var/lib/smart-dpi-vpn/vpn/manual-domains.txt` (включаются в
  domains.txt навсегда), `manual-ips.txt` (в nft set `vpn_learned_ip`) и
  `manual-hopeless.txt` (ручной «не проверять», источник — `vpn_manual_lists`).
- **`domains.txt`** — домены, которые relay ведёт сразу через туннель
  (`tunnel_first`); **`hopeless.txt`** — домены, для которых relay сразу
  закрывает соединение (`hopeless_skip`, без 6-секундного ожидания).
- **Endpoint'ы туннелей:** собирает серверы из
  `/var/lib/smart-dpi-vpn/vless/outbound.json`, `subscription.json` (supported),
  `link-meta.json`, `/var/lib/smart-dpi-vpn/endpoint` (AWG); пишет их в nft set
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
| `vpn_core_targets`, `vpn_core_runtime` (SQLite v10) | learned/learned_ips/hopeless, offset событий, pending/L4/endpoint'ы |
| `/var/lib/smart-dpi-vpn/vpn/domains.txt`, `hopeless.txt` | вход для relay |
| `/var/lib/smart-dpi-vpn/vpn/manual-domains.txt`, `manual-ips.txt` | ручные списки (создаются вручную/панелью) |

## Проверка

```bash
systemctl status vpn-core.timer --no-pager
sudo systemctl start vpn-core.service
sudo python3 /usr/local/sbin/vpn-core.py --dry-run --verbose   # без изменений nft
sudo cat /var/lib/smart-dpi-vpn/vpn/state.json | head -40
sudo cat /var/lib/smart-dpi-vpn/vpn/domains.txt
sudo nft list set inet awg_split vpn_learned_ip
sudo nft list set inet awg_split vpn_endpoints
sudo nft list set inet zapret2 nozapret | grep -E '185\.86|185\.230|37\.235'
```

## Ограничения / что не входит

- Настройки VPN-блока и ручные списки доступны в панели (вкладка Smart VPN:
  настройки VPN-блока / «VPN-цели»); API: `GET/PUT /api/vpn/settings`
  (`fail_policy`, `dns_mode`, TTL/лимиты, L4, skip_suffixes, пинги, failover).
- Пороги TTL/лимита по умолчанию — константы (env `VPN_CORE_*` для отладки),
  переопределяются настройками панели.
- L7-события relay (`direct_fail`/`tunnel_ok`) питают ядро; L4/QUIC-детектор
  перенесён в ядро (см. ниже).
- Amnezia Premium и legacy XRAY UI удалены (см. `CURRENT-STATE-7.md`).

## L4-детектор перенесён в ядро; старый vpn-smart выведен

`vpn-smart.sh/.service/.timer` и nft-сет `dst_vpn` удалены. Всё, что оставалось
у старого детектора, теперь делает `vpn-core` (тот же цикл 30 с):

- **UDP/QUIC 443**: `conntrack -L -p udp` (`UNREPLIED`) → кандидаты по IP;
  домен — из журнала dnsmasq; после 2 циклов — проба direct (WAN, zapret-путь)
  и VPN (socks); direct fail + VPN ok → домен в `learned` (source `l4`) + A-IP
  в `learned_ips` → nft `vpn_learned_ip` (mark 0x100 → TUN); оба fail → hopeless;
- **pure IP** (без домена): после 5 циклов → `learned_ips` (TTL 1 ч);
- **возврат/безнадёжные L4-доменов**: пробы direct/VPN раз в 30 с; 3 direct ok →
  снять домен и его IP; 3 VPN-fail → hopeless (24 ч);
- **health/failover**: VLESS — watchdog панели/активного транспорта (`health.json`);
  при необходимости AWG-адаптер добавится в ядро;
- **GW-канарейка**: заменена индикатором WAN в панели + fail-closed удержанием
  (`vpn_hold`); отдельного ping-цикла нет.

Пороги — env `VPN_CORE_L4_*` (цикл 30 с, 2/5/3, hopeless ×3). Старые списки
`dst_vpn`/`/run/smart-dpi-vpn` больше не используются; вкладка «VPN-цели»
показывает только списки ядра.

## Блок C: fail_policy и dns_mode

Настройки: `/var/lib/smart-dpi-vpn/vpn/settings.json` (по умолчанию
`{"fail_policy":"closed","dns_mode":"direct"}`), API:
`GET /api/vpn/settings`, `PUT /api/vpn/settings` (панель → хост-файл
`/host/var/lib/smart-dpi-vpn/vpn/settings.json`; после PUT вызываются
`vpn-policy-ctl.sh apply` и прогон `vpn-core.py`).

### fail_policy (по умолчанию `closed` → fail-closed)

- `vpn-policy-ctl.sh apply` (вызывается `vpn-core` каждые 10 с и панелью при
  сохранении настроек): смотрит `fail_policy` и здоровье активного туннеля
  (есть `default dev` в table 100 и интерфейс UP);
- **closed + туннель мёртв** → создаётся таблица `inet vpn_hold`
  (`prerouting/output priority dstnat - 4`: `meta mark & 0x100 != 0 drop`) —
  помеченный VPN-трафик удерживается, утечки в WAN нет; состояния/списки
  сохраняются (старый `vpn-smart` и `dst_vpn` выведены);
- **open** (или туннель здоров) → `vpn_hold` снимается;
- relay: при `fail_policy=open` для learned-домена с мёртвым туннелем делает
  fallback direct (`fallback_direct_ok`); при `closed` — закрывает соединение
  (`both_fail`), в direct не пускает;
- состояние: `/var/lib/smart-dpi-vpn/vpn/policy-state.json`; журнал `vpn-policy`.

### dns_mode (по умолчанию `direct`)

- `direct` — DNS мимо VPN: `dnsmasq → systemd-resolved → SmartDNS
  (127.0.0.1:5300) → выбранный профиль` (UDP/TCP/DoT/DoH/DoQ/DoH3; см.
  `CURRENT-STATE-7.md`); без SmartDNS — резервная цепочка
  `dnsmasq → resolved → DoT:853`;
- `vpn_for_targets` — для доменов из `domains.txt` (learned + ручные) ядро
  добавляет в `/etc/dnsmasq.conf` блок `server=/domain/127.0.0.1#5354`
  (маркеры `# >>> vpn-core dns >>>`) и перезагружает dnsmasq;
  `vpn-dns-proxy.service` (127.0.0.1:5354; 5353 занят avahi) пересылает DNS-over-TCP через
  SOCKS5 активного VLESS к 1.1.1.1/8.8.8.8; при мёртвом туннеле — SERVFAIL
  (без утечки запроса в прямой WAN). При `direct` блок убирается.
- Сервис `vpn-dns-proxy.service` ставится/включается всегда, но до включения
  `dns_mode` dnsmasq в него не ходит.

- **DNS-журнал для L4:** `dnsmasq` раньше не логировал запросы, поэтому маппинг IP→домен не работал. Теперь `install.sh` ставит drop-in `/etc/dnsmasq.d/zz-vpn-core-l4.conf` (`log-queries`, `log-facility=/var/log/dnsmasq-queries.log`); `vpn-core` читает последние 512 КБ этого файла (fallback — `journalctl -u dnsmasq`). Проверено вживую: UDP/QUIC 443 к `telegram.org` → через 2 цикла проба (direct fail, VPN ok) → `learned` (`source=l4`), IP в `learned_ips`/`domains.txt`/nft `vpn_learned_ip`.
- Журнал `/var/log/dnsmasq-queries.log` пока без ротации (добавить logrotate при необходимости).
- `vpn-smart.service/.timer` и `dst_vpn` удалены из установки; L4-детектор и policy-удержание целиком в `vpn-core`/`vpn-policy-ctl.sh`.
