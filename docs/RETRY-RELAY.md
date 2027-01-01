# Retry-relay (этап 1): прозрачный TCP retry для схемы «zapret → VPN»

**Статус:** реализовано и работает в составе проекта; `install.sh install`
ставит и включает `retry-relay`, `vpn-core.timer`, `vpn-dns-proxy` и watchdog.
Перехват LAN TCP 80/443 включается отдельно `retry-relay-nft.sh enable`
(желаемое состояние `intercept.enabled`); подробности ниже. Актуальная карта —
[`CURRENT-STATE-7.md`](CURRENT-STATE-7.md).

См. общую архитектуру: [`VPN-BLOCK-ARCHITECTURE.md`](VPN-BLOCK-ARCHITECTURE.md),
§6.5.

## Что делает

```
LAN TCP 80/443 → nft redirect :11080 → retry-relay
    │  читает ClientHello (SNI) / HTTP Host, буфер первых байт (≤16 КБ)
    ├─ домен в VPN-доменах/learned → сразу через TUN (socks VLESS / bind AWG)
    ├─ иначе DIRECT: сокет в WAN (проходит zapret NFQUEUE и дурит по спискам)
    │     ├─ ответ сервера есть → splice клиент↔сервер (direct_ok)
    │     └─ connect timeout 2 с / нет первых байт 4 с / RST:
    │            RETRY через TUN тем же буфером в том же TCP-клиента
    │              ├─ ответ есть → splice + домен/IP в learned (tunnel_ok)
    │              └─ нет → закрыть соединение (both_fail)
```

- TLS **не терминируется**: читается только SNI, сертификаты не подменяются.
- После первого ответа сервера relay — прозрачный TCP-splice (TLS/H2/WS и
  т.п. идут как есть, half-close поддерживается).
- События пишутся в JSONL (`direct_ok`, `direct_fail`, `tunnel_first_try`,
  `tunnel_first_ok`, `tunnel_ok`, `both_fail`), статистика — в `status.json`,
  learned-цели — в `learned.jsonl`.

## Файлы

| Файл | Назначение |
|---|---|
| `tools/retry-relay/retry_relay.py` | сам relay (stdlib Python ≥3.10, asyncio); ставится в `/usr/local/sbin/retry-relay.py` |
| `packaging/files/retry-relay.service` | systemd-юнит: `install.sh install` включает и запускает его (`enable` + `restart`); `install.sh start` тоже поднимает |
| `packaging/scripts/retry-relay-nft.sh` | `enable|disable|check|status` — таблица `inet retry_relay` с redirect LAN TCP 80/443 |
| `tests/test_retry_relay.py` | unit + loopback-интеграция (direct ok, retry через socks, tunnel-first по домену и SNI, оба fail) |

## Параметры (по умолчанию)

| Параметр | Значение |
|---|---|
| listen | `0.0.0.0:11080` (в юните; `redirect to :11080` в prerouting ведёт на LAN-адрес роутера) |
| VLESS-апстрим | socks5 `127.0.0.1:10809` (sing-box) |
| AWG-апстрим | `--bind-iface awg0` (вместо socks) |
| порты перехвата (nft) | TCP 80, 443 |
| connect timeout direct | 3.0 с |
| первые байты ответа | 6.0 с |
| чтение ClientHello/заголовков | 2.0 с |
| socks timeout | 5.0 с |
| half-close таймаут | 30.0 с (`--half-close-timeout`): после EOF с одной стороны ждём вторую половину, потом закрываем — иначе половинно-открытые сессии копят сокеты и упираются в `EMFILE` |
| буфер | 16384 байт |
| VPN-домены | `/var/lib/smart-dpi-vpn/vpn/domains.txt` (по строке; `example.com` = сам домен и поддомены); для learned раз в `direct_retry_interval` пробуется direct |
| tunnel-only домены | `/var/lib/smart-dpi-vpn/vpn/manual-domains.txt` — ручные домены из панели всегда идут сразу через туннель, без direct-проб и возврата на direct |
| hopeless-домены | `/var/lib/smart-dpi-vpn/vpn/hopeless.txt` — relay сразу закрывает соединение (`hopeless_skip`) |
| learned / events / status | `/var/lib/smart-dpi-vpn/vpn/relay-learned.jsonl`, `/run/retry-relay/events.jsonl`, `status.json` |

Переопределяются аргументами командной строки (`--connect-timeout`,
`--first-byte-timeout`, `--ports` пока нет — порты в nft-скрипте через
`RETRY_RELAY_PORT`; список портов 80/443 зашит в `retry-relay-nft.sh`, при
необходимости расширяется).

## Включение сервиса и перехвата

`install.sh install` (и обновление через панель) уже включает и запускает
`retry-relay`, `vpn-core.timer`, `vpn-dns-proxy` и watchdog. Перехват
LAN TCP 80/443 при этом остаётся выключенным до явного `retry-relay-nft.sh
enable` (желаемое состояние `intercept.enabled`). Ниже — ручной путь/повтор.

```bash
# 1. запустить relay (обычно уже запущен install.sh)
sudo systemctl enable --now retry-relay
sudo systemctl status retry-relay --no-pager
curl -s http://127.0.0.1:11080/ >/dev/null || true   # просто проверка, что слушает

# 2. проверить правила nft без применения
sudo /usr/local/sbin/retry-relay-nft.sh check

# 3. включить перехват LAN TCP 80/443
sudo /usr/local/sbin/retry-relay-nft.sh enable
sudo /usr/local/sbin/retry-relay-nft.sh status

# откат:
sudo /usr/local/sbin/retry-relay-nft.sh disable
sudo systemctl disable --now retry-relay
```

`retry-relay-nft.sh enable` создаёт отдельную таблицу `inet retry_relay`:
`prerouting priority dstnat - 4` (после классификатора `awg_split` на
`dstnat - 5`) — пакеты с `mark 0x100` (VPN-IP-цели) в relay не попадают;
`lan_private` исключены; `LAN_IF` берётся из `/etc/smart-dpi-vpn/split.env`.
В `ip filter INPUT` (политика `drop`) добавляется правило
`iifname LAN_IF tcp dport 11080 accept comment "retry-relay"` — иначе
перенаправленный на LAN-адрес пакет будет отброшен; WAN-доступ к relay
остаётся закрытым. При `disable` правило INPUT и таблица удаляются.
Таблица удаляется при `disable`; существующие правила `awg_split`/`zapret2`
не меняются.

### Устойчивость: watchdog, автозапуск, ротация

- **Желаемое состояние:** `enable` пишет
  `/var/lib/smart-dpi-vpn/retry-relay/intercept.enabled`; `disable` его удаляет.
  `apply`/`remove` меняют только правила (нужны watchdog'у).
- **`retry-relay-watchdog.timer`** (каждые 10 с, `OnBootSec=20s`) +
  `retry-relay-watchdog.service`: если перехват включён, а `retry-relay` не
  `active` или не слушает `:11080` → снимает перехват (`retry-relay-nft.sh
  remove`) — **fail-open**: LAN TCP 80/443 снова идут напрямую, интернет не
  падает; желаемое состояние сохраняется. Когда relay снова здоров —
  возвращает перехват после **2 подряд** здоровых проверок (~20 с), чтобы не
  дёргать правила при рестарте. Если таблица/правило INPUT пропали (reload
  nftables, reboot) — применяет заново. Без `intercept.enabled` watchdog
  ничего не делает (ручное отключение не перебивается).
- **Автозапуск после reboot:** `retry-relay.service` — `Restart=always`,
  `enabled` и запущен `install.sh`; `retry-relay-watchdog.timer`, `vpn-core.timer`
  и `vpn-dns-proxy` тоже включаются/запускаются `install.sh`; после загрузки
  watchdog восстановит перехват, если есть
  `intercept.enabled` и relay здоров.
- **Наблюдение:** `/run/retry-relay-watchdog/state.json` (`healthy`,
  `desired`, `table`, `input`, `auto_off`, `action`), журнал
  `journalctl -t retry-relay-watchdog`.
- **Остановка relay:** `TimeoutStopSec=10`; `Relay.stop()` не ждёт активные
  соединения (в Python 3.12+ `Server.wait_closed()` иначе висит) — `stop`
  занимает ≤1 с, watchdog сразу снимает перехват.
- **Логи:** `events.jsonl` и `learned.jsonl` ротируются при размере >2 МБ в
  `*.1` (одна предыдущая копия); `events`/`learned` — JSONL.
- **Списки ведёт VPN-ядро** (`docs/VPN-CORE.md`): relay пишет события в
  `/run/retry-relay/events.jsonl` (и `relay-learned.jsonl` — журнал), а
  `vpn-core` обновляет `domains.txt` (tunnel-first) и `hopeless.txt`
  (hopeless-skip). TTL 6ч/1ч/24ч, лимит 40 и возврат direct ok ×3 — в ядре.
- **Возврат:** для learned-домена relay раз в `--direct-retry-interval`
  (60 с) пробует direct; при неудаче — прозрачный retry через туннель;
  успех даёт событие `direct_ok` (ядро считает 3 подряд → снимает домен).

### Если после enable пропал интернет

1. Немедленно откатить: `sudo /usr/local/sbin/retry-relay-nft.sh disable`
   (трафик LAN TCP 80/443 снова идёт напрямую).
2. Проверить, что relay слушает нужный адрес: `ss -lntp | grep 11080`
   (должно быть `0.0.0.0:11080`, не `127.0.0.1`), и что в INPUT есть
   правило `retry-relay`: `sudo nft -a list chain ip filter INPUT | grep retry`.
3. Журнал: `journalctl -u retry-relay -n 50`; события/статистика:
   `/run/retry-relay/events.jsonl`, `status.json`.
4. Не оставлять перехват включённым, если relay не слушает 0.0.0.0:11080 или
   нет правила INPUT — все новые TCP 80/443 LAN будут падать.

## Проверка на роутере (без включения перехвата)

```bash
# relay в тестовом режиме: original dst фиктивный, direct — локальный HTTP-сервер
mkdir -p /tmp/rr-www && echo ok > /tmp/rr-www/index.html
(cd /tmp/rr-www && python3 -m http.server 18080 --bind 127.0.0.1) &
python3 /usr/local/sbin/retry-relay.py --listen 127.0.0.1:11081 \
  --test-target 203.0.113.10:80 --test-direct-target 127.0.0.1:18080 \
  --status /tmp/rr-status.json --events /tmp/rr-events.jsonl &
sleep 1
curl -s http://127.0.0.1:11081/ | head -1
cat /tmp/rr-status.json; cat /tmp/rr-events.jsonl
```

Ожидается: `ok`, `direct_ok: 1`. Retry через туннель проверяется тестом
`tests/test_retry_relay.py` (фейковый SOCKS5) и — после запуска relay —
на реальном заблокированном домене.

## Ограничения прототипа

- Только новые TCP-соединения на перехваченных портах (80/443); уже открытые
  потоки, UDP/QUIC и прочие порты не ретраятся — для них VPN-IP/домен-списки
  и L4-датчик.
- Списки/события ведёт `vpn-core` (learned, TTL, возврат, hopeless,
  endpoint'ы); см. `docs/VPN-CORE.md`. Ручные списки —
  `manual-domains.txt`/`manual-ips.txt`, доступны в панели (Smart VPN →
  «VPN-цели»).
- `fail_policy` (fail-closed/open) реализован в `vpn-core`/`vpn-policy-ctl.sh`
  (см. `docs/VPN-CORE.md`): при мёртвом туннеле retry не удастся, соединение
  закроется; для не-relay трафика действует удержание `vpn_hold`.
- DNS-режим (`direct|vpn_for_targets`) реализован в `vpn-core`
  (`vpn-dns-proxy` 127.0.0.1:5354), DNS-ядро SmartDNS — в
  `CURRENT-STATE-7.md`; в сам relay DNS-запросы не входят.
- Производительность userspace-relay не измерялась на боевом трафике; после
  включения — замерить CPU/задержку; при необходимости переписать на Go/Rust.
- Прямой поток relay идёт от роутера через WAN и NFQUEUE zapret: на этапе
  проверки нужно убедиться, что zapret корректно дурит local-origin
  соединения (если нет — пропускать direct-поток relay через ту же цепочку
  zapret отдельным правилом).
