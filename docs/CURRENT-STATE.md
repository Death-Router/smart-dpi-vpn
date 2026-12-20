# Текущее состояние проекта — smart-dpi-vpn v1.1.0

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
| `settings.json` | `{"fail_policy":"closed","dns_mode":"direct"}` — настройки из Smart VPN → Настройки |
| `state.json` | `learned` (домены), `learned_ips`, `hopeless`, `events_offset`, `endpoints_added`, `l4` (кандидаты/цикл) |
| `domains.txt` | домены для tunnel-first в relay (learned + ручные + L4-домены) |
| `hopeless.txt` | домены, которые relay сразу закрывает (авто + ручные `/etc/amnezia/hopeless.txt`) |
| `manual-domains.txt`, `manual-ips.txt` | ручные цели VPN-блока (редактируются в VPN-цели) |
| `policy-state.json` | `{policy, tunnel_dev, healthy, hold}` — для индикатора «Удержание» |
| `servers.json`, `sources.json` | единый реестр серверов и источников (подписки/ручные ссылки), 0600 |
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

**API (основное):**
- `GET/PUT /api/vpn/settings` — настройки (применяет `vpn-policy-ctl` + прогон ядра);
- `GET /api/vpn/lists`, `POST /api/vpn/lists/remove`, `/api/vpn/lists/clear`, `PUT /api/vpn/lists/manual`;
- `GET /api/vpn/servers`, `POST /api/vpn/servers/action` (`activate`/`favorite`/`delete`),
  `POST /api/vpn/servers/ping|speed|geo`;
- `POST /api/vpn/sources` (`{address}` — автоопределение: `https://` → подписка, `vless://` →
  ручная ссылка; также `kind`/`url`/`link`), `/api/vpn/sources/refresh`, `/api/vpn/sources/remove`;
- `GET /api/services` — статус (новые поля `rows`, `vpn_core`, `bottom_indicators` + legacy
  `groups`/`indicators`), `GET /api/status`, `/api/version`, `/api/upgrades/*`;
- `GET/PUT /api/split/hopeless` — ручной список «не проверять»; legacy `/api/xray/*` — status,
  health, bench, geo, versions (используются реестром/статусом/обновлениями).

**UI:**
- Статус-панель: слева `Zapret2`, `VPN-туннель`, `Retry-перехват`; справа `VPN ядро`
  (таймер, `VLESS` / `AmneziaWG`, learned/ips/hopeless, политика); внизу `DNS`, `Удержание`,
  `WAN`, `Панель`;
- Вкладки: `Действия → Zapret2 → Smart VPN → Диагностика → Журнал службы`;
- Smart VPN: `Настройки | VPN-серверы | VPN-цели | Безнадёжные | Журнал`;
- VPN-серверы: «Добавить» (модалка адреса с автоопределением), «Обновить», «Пинги»,
  «Замерить скорость», «Определить страны», чекбокс автопереключения; источники; серверы
  (★, статус, ping/speed/страна, «Подключить»/«Удалить»);
- VPN-цели: learned-домены/IP с TTL, удаление, ручные домены/IP (ручные списки);
- Безнадёжные: авто из ядра (TTL, удаление, «Очистить автоматические») + ручной список;
- Обновления: свежая проверка при открытии (кэш 10 мин, throttle 30 с), читаемый лог
  `ДД.ММ.ГГГГ ЧЧ:ММ:СС`, в лог пишутся начало/итог проверки, статус «готово» убран.

**Аварийное восстановление штатного интернета.** В статус-панели (видна на всех вкладках) есть кнопка
**«Восстановить штатный интернет»** → `POST /api/vpn/restore-internet` →
`/usr/local/sbin/vpn-restore-internet.sh`. Скрипт идемпотентно: останавливает `vpn-core.timer/service`,
`retry-relay`, `vless-client`, `amneziawg`; удаляет nft-таблицы `retry_relay` и `vpn_hold`; очищает
`table 100`; при необходимости возвращает default-маршрут через WAN; убирает DNS-блок `vpn-core` из
`/etc/dnsmasq.conf` (если был `vpn_for_targets`); проверяет `dnsmasq`. **Zapret2, dnsmasq и панель не
останавливаются**, настройки/списки/серверы/реестр не удаляются. После нажатия VPN/relay/ядро
остановлены (VPN-цели не работают), обычный интернет идёт напрямую; запускать сервисы/туннель —
когда причина устранена (кнопки ▶ в статус-панели или `install.sh start`). Вручную с SSH:
`sudo /usr/local/sbin/vpn-restore-internet.sh`. Состояние: `/var/lib/amnezia/vpn/restore-state.json`.
ВАЖНО: после аварийного восстановления `vpn-core.timer` остановлен — это нормально; не запускать
его/туннель, пока не устранена причина (иначе `vpn_hold` вернётся и снова начнёт дропать VPN-цели).

## 7. Тайминги и пороги

| Параметр | Значение |
|---|---|
| retry-relay: слушает / порты | `0.0.0.0:11080`; LAN TCP 80,443 |
| relay: connect / первые байты / socks / чтение | 3 с / 6 с / 5 с / 2 с; буфер 16 КБ |
| relay: возврат direct (learned) | раз в 60 с; 3× `direct_ok` |
| relay-классификация | `learned` — 2× `tunnel_ok` подряд; `hopeless` — 3× `both_fail` подряд при живом туннеле; любой `direct_ok` сбрасывает кандидата (env `VPN_CORE_RELAY_LEARN_N`, `VPN_CORE_RELAY_HOPELESS_N`) |
| watchdog перехвата | каждые 10 с; возврат после 2 здоровых проверок; OnBootSec 20 с |
| vpn-core timer | каждые 10 с; OnBootSec 25 с |
| L4-цикл | 30 с; домен 2 цикла, pure IP 5, возврат 3, hopeless 3 |
| TTL | домен 6 ч, IP 1 ч, hopeless 24 ч; лимит 40 |
| fail_policy | `closed`; `vpn_hold` применяется/снимается ≤10 с (цикл ядра) |
| реестр: missing | 14 дней (★ — бессрочно); автообновление подписок 12 ч (тик 5 мин) |
| реестр: пинги | 2 с TCP; авто каждые 5 мин + кнопка |
| XRAY failover | health каждые 60 с, 2 сбоя → следующий сервер |
| dnsmasq query log | `/var/log/dnsmasq-queries.log` (без ротации) |

## 8. Живой снимок на 19.12.2026 22:40 МСК (один из роутеров, не эталон)

> Снято с **одного из роутеров** (разработка ведётся на нескольких машинах): у вас
> будут другие ревизия, активный сервер, списки и счётчики. Сверять стоит
> механизмы из §1–§7, а не конкретные цифры.

```
version 1.1.0 · rev c0dac87 · health 200
zapret2=active · vless-client=active · retry-relay=active · watchdog=active ·
vpn-core.timer=active · vpn-dns-proxy=active · amneziawg=inactive · vpn-smart=inactive
settings: fail_policy=closed, dns_mode=direct
policy: tunnel_dev=vless0, healthy=1, hold=0
VPN-серверы: 17 всего · active 1 (LTE#12, vless:185.86.147.182:10075) · reserve 16 · missing 0 · ★ 0
источники: 1 подписка (17 серверов, auto 12 ч)
VPN-цели: learned 30 дом. · learned_ips 0 · hopeless 161 · endpoints 13
relay: connections 85099 · direct_ok 18550 · direct_fail 610 · tunnel_ok 292 ·
       tunnel_first_ok 394 · both_fail 393 · hopeless_skip 65470
XRAY failover: enabled, fails 0, после 2 сбоев, интервал 60 с
nft: awg_split (tg_always, vpn_endpoints, vpn_learned_ip), retry_relay, vpn_hold (нет), zapret2
table 100: default dev vless0 · socks 204 · LAN example.com 200
```

## 9. Тесты и деплой

- Тесты: целевой прогон (`test_frontend.py` — 32, включая тест-замок на отсутствие legacy
  XRAY UI; `test_vpn_registry.py`, `test_vpn_lists.py`, `test_vpn_core.py`,
  `test_retry_relay.py`, `test_vpn_settings.py`, `test_xray_api.py`, `test_services.py`,
  `test_upgrades*.py`) — **172 passed**, ruff чистый (19.12.2026).
  На Windows часть shell/encoding-тестов падает из-за среды (пути Git Bash, cp1251) — не связано с кодом.
- ruff — чисто; полный `pytest` на Windows содержит известные environment-падения.
- Деплой: `git archive` → `/opt/smart-dpi-vpn.src` → `install.sh install` → `install-panel.sh --yes`;
  панель пересобирается образом (иногда PyPI-таймауты — повторить).
- Откат перехвата: `sudo /usr/local/sbin/retry-relay-nft.sh disable` (+ `systemctl disable --now retry-relay`);
  откат fail-closed: `fail_policy=open` в Настройках или `PUT /api/vpn/settings`.

## 10. Что осталось / известные ограничения

- **AWG** в реестр и UI не перенесён (ждём аккаунт Amnezia или свои конфиги); `amneziawg` остановлен,
  Amnezia Premium заморожен. Схема реестра поддерживает `protocol: awg`.
- `vpn_hold` — drop, а не очередь: при fail-closed VPN-цели недоступны до подъёма туннеля;
  после перезагрузки/сброса nft таблица удержания появится в течение ≤10–25 с (тик ядра).
- dnsmasq query log растёт без ротации (добавить logrotate).
- Legacy `/api/xray/*` (subscription/refresh/switch/import/off) и `xray.py` сохранены для health/bench/geo/
  versions и совместимости; старого XRAY UI/DOM/JS больше нет.
- Страны в реестре обновляются для текущей подписки (кнопка «Определить страны»); для старых
  источников — по мере refresh (если провайдер отдаёт exit_country).
- Проверка обновлений: GitHub-кэш 10 мин, throttle 30 с; `project` может показать «есть обновление»
  из-за лага кэша GitHub после свежего пуша.

## 11. Документы

- [`VPN-BLOCK-ARCHITECTURE.md`](VPN-BLOCK-ARCHITECTURE.md) — архитектура v2.1 (схема, решения, этапы);
- [`RETRY-RELAY.md`](RETRY-RELAY.md) — retry-relay + watchdog, nft-перехват, эксплуатация;
- [`VPN-CORE.md`](VPN-CORE.md) — VPN-ядро, списки, L4, политика, DNS, настройки;
- [`INSTALL.md`](INSTALL.md) — установка/эксплуатация;
- [`DEVELOPMENT-SUMMARY.md`](DEVELOPMENT-SUMMARY.md) — история/уроки (§10 — исторический срез 1.0.29).
