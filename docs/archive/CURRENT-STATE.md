# Исторический снимок — smart-dpi-vpn v1.1.0 (19.12.2026)

> **⚠ Документ не является актуальной картой.** Это снимок на 19.12.2026 (v1.1.0,
> ревизия `c0dac87`). Актуальное состояние — [CURRENT-STATE-7.md](../CURRENT-STATE-7.md),
> версия и правила — [VERSIONING.md](../VERSIONING.md).

**Снимок:** 19.12.2026, 22:40 МСК · версия панели **1.1.0** · ревизия на момент снимка **`c0dac87`** (далее — `01410a5`, `e0a792a` и docs) · ветка `main`.

> **Разработка ведётся на нескольких машинах.** «Живой снимок» в §8 снят с одного
> из роутеров, а не с «эталонного» хоста. На других установках отличаются ревизия,
> активный сервер, число источников/серверов, содержимое `learned`/`hopeless` и
> счётчики relay. Общая часть (архитектура, файлы, API, пороги и поведение) одинакова;
> цифры §8 — состояние одного роутера на момент снимка, а не эталон для сверки.

Этот документ — актуальная карта того, что реально работает на роутере. Исторические
описания (Amnezia Premium 65 стран, старый TSPU-детектор `vpn-smart`) — в
[`DEVELOPMENT-SUMMARY.md`](DEVELOPMENT-SUMMARY.md), §10 там — срез на 1.0.29.

## 1. Архитектура в двух словах

```
LAN → Классификатор nftables
      ├─ A: исключения (LAN/private, DNS, endpoint'ы) ───────────────→ WAN
      ├─ B: dst IP ∈ VPN-IP-список (tg_always, vpn_learned_ip) → mark 0x100 → table 100 → TUN vless0
      ├─ C: LAN TCP 80/443 → retry-relay ── direct через WAN (zapret NFQUEUE)
      │                                      └─ нет ответа → retry через TUN (тот же TCP-сеанс)
      └─ D: остальное (UDP/QUIC, прочие порты) → zapret2 (NFQUEUE) → WAN
                                              └─ UDP/QUIC 443 без ответа → L4-детектор vpn-core → VPN-цели
```

Два контура:
1. **Zapret2** — DPI-обход по своим спискам/стратегиям (первый контур). Не знает про VPN.
2. **VPN-блок** — отдельная подсистема: датчик/списки/ядро (`vpn-core`), ретрай-перехват
   (`retry-relay`), реестр серверов и туннели (VLESS основной; AWG — позже).

Amnezia Premium удалена (`/var/lib/amnezia/premium/freeze`, запросы к API провайдера
не идут); вкладка Amnezia Premium в панели сохранена, `amneziawg` используется для AWG из реестра; Amnezia Premium удалена (вкладка, код, скрипты; старое состояние — в архиве `/var/backups/amnezia-split/premium.*`). AWG в новый
реестр серверов пока не перенесён — ждём аккаунт/конфиги.

## 2. Компоненты и сервисы

| Компонент | Юнит / запуск | Роль | Статус на 19.12 22:40 |
|---|---|---|---|
| zapret2 | `zapret2.service` | DPI-обход, NFQUEUE | active |
| VLESS-туннель | `vless-client.service` (sing-box 1.14.10, TUN `vless0`) | активный транспорт | active |
| Retry-перехват | `retry-relay.service` (0.0.0.0:11080) | прозрачный retry LAN TCP 80/443 | active |
| Watchdog перехвата | `retry-relay-watchdog.timer` (10 с) | fail-open: relay мёртв → снять redirect; поднялся → вернуть | active |
| VPN-ядро | `vpn-core.timer` (10 с, `vpn-core.service` oneshot) | списки, TTL, L4, политика, DNS-режим, endpoint'ы | active |
| DNS-прокси | `vpn-dns-proxy.service` (127.0.0.1:5354; 5353 занят avahi) | DNS через SOCKS VLESS для `dns_mode=vpn_for_targets` | active |
| dnsmasq | `dnsmasq.service` | DNS LAN; drop-in `/etc/dnsmasq.d/zz-vpn-core-l4.conf` (журнал запросов) | active |
| AmneziaWG | `amneziawg.service` | AWG из реестра (`protocol=awg`), TUN awg0 | active (при активном AWG) |
| TSPU-детектор `vpn-smart` | юниты/скрипт **удалены** | его L4-функции перенесены в `vpn-core` | — |
| Панель | docker `smart-dpi-vpn` + `lines`, порт 8090 | UI/API | healthy |
| Обновления | `smart-dpi-project-update` (oneshot) | обновление проекта через панель | по требованию |

Удалены: `vpn-smart.sh/.service/.timer`, nft-сет `dst_vpn`, старый XRAY DOM/JS в панели
(кнопка XRAY убрана; backend `xray.py` и `/api/xray/*` оставлены для status/health/bench/geo/версий).

**Обновление через панель / запуск сервисов.** `install.sh install` (его вызывает
`update-project.sh` при обновлении через панель) включает и запускает `retry-relay`,
`retry-relay-watchdog.timer`, `vpn-core.timer`, `vpn-dns-proxy` и транспорт (`vless-client`
или `amneziawg`); `install.sh start` тоже поднимает эти сервисы. Кнопки ▶/⟳ в новой
панели (`/api/services/<unit>/<action>`) работают для `retry-relay`, `vpn-core.timer`
(только restart), `vpn-dns-proxy` — они добавлены в `EXTRA_UNITS` в `app/services.py`
(раньше action() отвечал «Служба не под управлением панели» — исправлено
после обкатки на второй машине).

## 3. Где что лежит

### VPN-блок — `/var/lib/amnezia/vpn/`
| Файл | Назначение |
|---|---|
| `settings.json` | материализованные настройки из SQLite `vpn_settings` (Smart VPN → Настройки) |
| `state.json` | `learned` (домены), `learned_ips`, `hopeless`, `events_offset`, `endpoints_added`, `l4` (кандидаты/цикл) |
| `domains.txt` | домены для tunnel-first в relay (learned + ручные + L4-домены) |
| `hopeless.txt` | домены, которые relay сразу закрывает (авто + ручные `/etc/amnezia/hopeless.txt`) |
| `manual-domains.txt`, `manual-ips.txt` | материализованные ручные списки из SQLite `vpn_manual_lists` |
| `policy-state.json` | `{policy, tunnel_dev, healthy, hold}` — для индикатора «Удержание» |
| — | исторический снимок: реестр и источники теперь в SQLite (`vpn_servers`, `vpn_sources`, `vpn_source_contents`) |
| `relay-learned.jsonl` | журнал learned-событий relay |
| `ping_list.json` | временный список для `vless-tool ping` |

### Relay — `/run/retry-relay/`
`status.json` (счётчики), `events.jsonl` (события), `relay-learned`; `/run/retry-relay-watchdog/state.json`
(состояние watchdog). Желаемое состояние перехвата — `/var/lib/amnezia/retry-relay/intercept.enabled`.

### Туннель/legacy — `/var/lib/amnezia/vless/`
`subscription.json` + `subscription.url` (текущая подписка, совместимость), `outbound.json`,
`config.json`, `active` (`sub/LTE#12`), `active-meta.json`, `health.json` (watchdog XRAY),
`link.url`/`link-meta.json` (ручная ссылка, если задана).

### Прочее
- `/etc/amnezia/split.env` — `WAN_IF`, `WAN_GW`, `LAN_IF`, `LAN_NET`;
- `/etc/amnezia/hopeless.txt` — ручной список «не проверять» (общий для relay и legacy);
- `/etc/dnsmasq.d/zz-vpn-core-l4.conf` — `log-queries`, `log-facility=/var/log/dnsmasq-queries.log`
  (нужен L4-детектору для IP→домен; журнал пока без ротации);
- `/var/lib/zapret2/upgrades.json` — состояние/журнал обновлений компонентов;
- `/etc/amnezia/premium/freeze` — стоп-кран Amnezia Premium.

## 4. nftables: таблицы и маршрутизация

| Таблица/сет | Что делает |
|---|---|
| `inet awg_split` | `prerouting_mark`/`output_mark` (dstnat -5): `vpn_endpoints → return`; `tg_always` и `vpn_learned_ip` → `mark |= 0x100`; forward LAN→TUN; NAT LAN→awg0 |
| `inet retry_relay` | `prerouting dstnat -4`: LAN TCP 80/443 (mark 0x100 == 0, не lan_private) → `redirect :11080`; плюс `ip filter INPUT` accept `tcp dport 11080` с LAN |
| `inet vpn_hold` | только при `fail_policy=closed` и мёртвом туннеле: `prerouting/output dstnat -4`: `meta mark & 0x100 != 0 drop` |
| `inet zapret2` | zapret2: `zapret`, `ipban`, `nozapret` (endpoint'ы XRAY/AWG + Telegram + private) |
| `ip rule pref 100` / `table 100` | `fwmark 0x100/0x100 → table 100` → `default dev vless0` (+ endpoint-маршруты) |

`dst_vpn` удалён. `vpn_learned_ip` = learned-IP + pure-IP L4 + ручные IP.

## 5. Потоки данных и логика

### Retry-перехват (`retry-relay`)
- читает SNI/Host (буфер до 16 КБ, 1.5 с), TLS не терминирует;
- домен в `domains.txt` → **сразу через туннель**; в `hopeless.txt` → сразу закрыть (`hopeless_skip`);
- иначе **direct** через WAN (zapret дурит по своим спискам): connect ≤2 с, первые байты ≤4 с;
- нет ответа → **retry через TUN** тем же буфером в том же клиентском TCP-соединении;
  успех → `tunnel_ok`, оба fail → `both_fail`;
- для learned-домена раз в 60 с пробует direct (возврат: 3× `direct_ok` → снять);
- `fail_policy=open`: при мёртвом туннеле learned-домен делает fallback direct;
- watchdog: relay не active/порт не слушается → снимает перехват (интернет идёт напрямую),
  возвращает после 2 здоровых проверок; желаемое состояние переживает ребут.

### VPN-ядро (`vpn-core`)
- события relay (`tunnel_ok` → `learned` домен TTL 6 ч / IP TTL 1 ч; `both_fail` при живом
  туннеле → `hopeless` 24 ч; `direct_ok` → возврат ×3);
- **L4-детектор** (перенесён из `vpn-smart`, цикл 30 с): UDP/QUIC 443 `UNREPLIED` + журнал
  dnsmasq (IP→домен); домен → через 2 цикла проба direct/VPN → `learned` (`source=l4`) + A-IP
  в `learned_ips` либо `hopeless`; pure IP → через 5 циклов в `learned_ips`; возврат 3×, hopeless 3×;
- TTL/лимиты: домен 6 ч, IP 1 ч, hopeless 24 ч, лимит 40 (learned+learned_ips); ручные списки;
- `vpn_hold` (fail-closed) по `fail_policy` и здоровью `vless0`/table 100;
- endpoint'ы XRAY/AWG (13 IP) → nft `vpn_endpoints` + `nozapret`;
- `dns_mode=vpn_for_targets`: блок `server=/домен/127.0.0.1#5354` в `/etc/dnsmasq.conf`;
- `vpn_hold`, `domains.txt`, `hopeless.txt`, nft-сеты — идемпотентно каждый цикл.

### Реестр VPN-серверов (`vpn_registry`)
- источники: подписки (`subscription`, `auto_refresh_hours=12`) и ручные ссылки (`manual_link`,
  добавляются и не затирают друг друга);
- сервер `id = vless:host:port`; `state`: `active` / `reserve` / `missing`;
- пропавший из подписки → `missing` (не выбирается), хранится 14 дней; ★-избранные — бессрочно;
  при возврате в подписку `missing` снимается, страны/пинг/★ сохраняются;
- новая подписка/ссылка **добавляется**, старые источники и серверы остаются;
- активный привязан к `id`; при пропаже активного при refresh — авто-выбор лучшего резерва
  (★ → ping → имя) и переключение через `vless-switch.sh`;
- автообновление подписок: фон раз в 5 мин, если прошло ≥ `auto_refresh_hours` (12 ч);
  ошибка → `last_error`, last-known список сохраняется; отключается `VPN_REGISTRY_AUTOREFRESH=0`;
- пинги: все серверы (кроме missing), `vless-tool ping` (TCP), авто каждые 5 мин + кнопка;
- скорость: замер активного (`xray.bench`) → `speed` в реестре; кнопка;
- страны: `vpn_exit_geo` / `xray.detect_countries` для текущей подписки → синк в реестр; кнопка;
- автопереключение при сбое: watchdog XRAY (`health.json`, проверка раз в 60 с, 2 сбоя → следующий
  сервер); чекбокс в «VPN-серверы»; API `/api/xray/health`.

## 6. Настройки, API, UI

**Настройки** — `/var/lib/amnezia/vpn/settings.json` (Smart VPN → Настройки):
- транспорт-маркер: `/var/lib/amnezia/vpn/transport` (`vless`|`awg`), читается vless-switch/vless-off/retry-relay-run/awg-hook/vpn_registry/xray;
- `fail_policy`: `closed` (по умолчанию, удержание `vpn_hold`) | `open`;
- `dns_mode`: `direct` (по умолчанию) | `vpn_for_targets`.
- **Классификация и таймауты retry-перехвата** (та же вкладка, `settings.json`): `relay_learn_n` (2; 1..5 — `tunnel_ok` подряд до `learned`), `relay_hopeless_n` (3; 1..5 — `both_fail` подряд при живом туннеле), `relay_ok_n` (3; 1..10 — `direct_ok` подряд до возврата), `relay_direct_retry_interval` (60 с; 10..600); таймауты relay: `relay_connect_timeout` 3 с (1..15), `relay_first_byte_timeout` 6 с (1..20), `relay_socks_timeout` 5 с (1..15), `relay_initial_read_timeout` 2 с (0.5..10). Любой `direct_ok` сбрасывает кандидата. Ядро читает пороги из `settings.json` каждый цикл; relay — при старте, поэтому `PUT /api/vpn/settings` перезапускает `retry-relay` (если активен).
- **Списки/TTL/L4/серверы/failover/advanced** (там же, 40 ключей): `domain_ttl` 21600, `ip_ttl` 3600, `hopeless_ttl` 86400, `max_targets` 40; `l4_enabled` true, `l4_cycle_sec` 30, `l4_fail_n` 2, `l4_bare_fail_n` 5, `l4_ok_n` 3, `l4_hopeless_n` 3, `l4_probe_timeout` 8; `missing_retention_days` 14, `default_auto_refresh_hours` 12, `ping_timeout` 2, `ping_interval_min` 5; `failover_after` 2, `failover_interval` 60, `failover_tries` 3, `failover_cooldown` 120, `min_speed_mbps` 1.5, `xray_ping_interval` 300, `xray_ping_timeout` 2, `speed_ttl` 86400; `buffer_bytes` 16384, `log_max_bytes` 2 МиБ; `probe_batch` 5, `probe_timeout` 6, `probe_returns` false, `health_url` telegram.org.
- **`skip_suffixes`** — домены-исключения (не учим/не хороним): по умолчанию CDN-список + `network-lc.ru`, `yandex-net.ru`, `rambler.ru`, `ad-tech.ru`, **`ru`** (все `.ru` напрямую).
- **GeoIP-исключения:** `skip_countries` (по умолчанию `ru,by,kz`; ISO через запятую, пусто — выкл), `geoip_update_days` (7; 1..90). `vpn-core` тянет country CIDR с ipdeny.com в `/var/lib/amnezia/vpn/geo/<cc>.zone` (обновление по возрасту; при ошибке — кэш и повтор через 1 ч), статус — `geo/status.json`, API `GET /api/vpn/geo/status` / `POST /api/vpn/geo/refresh`. При обучении relay (`tunnel_ok`/`both_fail`) и в L4 IP из исключённых стран не учится/не хоронится, а ранее learned снимается; learned-IP в этих сетях вычищаются. В UI: блок «GeoIP-исключения (страны)» + кнопка «Обновить GeoIP».
