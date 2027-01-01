# smart-dpi-vpn

Единая панель управления роутером Ubuntu: zapret2 (обход DPI) + Smart VPN v2
(прозрачный retry, VPN-ядро и реестр серверов).

> **Актуальное состояние:** см. **[docs/CURRENT-STATE-7.md](docs/CURRENT-STATE-7.md)**
> (карта сервисов, списков, реестров VPN и DNS, API, настроек) и
> **[docs/STORAGE.md](docs/STORAGE.md)** (SQLite schema v8, пакет `app/vpn/`,
> материализация файлов и границы данных).
>
> Кратко: **zapret2** — первый контур; **retry-relay + watchdog** прозрачно
> повторяют LAN TCP 80/443 через туннель, если direct/zapret не дал ответа;
> **vpn-core** ведёт learned/hopeless-списки, L4-детектор UDP/QUIC, fail-closed
> удержание и DNS-режим; **реестр VPN-серверов** (SQLite schema v8)
> управляет подписками, ручными ссылками, AWG и Clash/Mihomo YAML (VLESS,
> Hysteria2): плитки, фильтры/поиск, пинги/скорость/страны, автопереключение;
> **DNS-ядро SmartDNS** (`127.0.0.1:5300`) применяет активный DNS-профиль из
> вкладки DNS (первая вкладка и открывается по умолчанию): плитки, протоколы
> UDP/TCP/DoT/DoH/DoQ/DoH3, проверка/мониторинг, импорт `sdns://`-списков.
> Вкладка «Действия» удалена: журнал действий — в панели «Статус служб»,
> обновления всех компонентов — кнопка `Update` в шапке.
> **Amnezia Premium удалена**; legacy XRAY UI удалён, от `/api/xray/*` остались
> только health и versions. HTTP-роутеры — `app/routers/*`, фронтенд —
> `app/static/js/*`.
>
> Документы [`docs/archive/CURRENT-STATE.md`](docs/archive/CURRENT-STATE.md) и
> [`docs/archive/DEVELOPMENT-SUMMARY.md`](docs/archive/DEVELOPMENT-SUMMARY.md) — исторические
> снимки (v1.1.0 и ранее); [`docs/archive/presentation.html`](docs/archive/presentation.html) —
> презентация-снимок от 24.12.2026 (часть схем — до SmartDNS и новой вкладки
> DNS); [`docs/archive/db-schema-presentation.html`](docs/archive/db-schema-presentation.html) —
> историческая схема SQLite v4 для zapret2 (актуальная схема — в
> [`docs/STORAGE.md`](docs/STORAGE.md) и `app/db.py`). Версия и правила —
> [docs/VERSIONING.md](docs/VERSIONING.md).
>
Идея: **в VPN уходит только то, что не открывается напрямую** (дурение
бессильно или ответа нет), всё остальное — напрямую с реальным IP.

## Возможности

### DPI-обход (zapret2)
- запуск/останов/рестарт сервиса, журнал, обновление;
- редактор конфига, стратегий nfqws2, пресеты (ZIP/GitHub), списки
  hostlist/ipset, бэкапы и восстановление.

### Smart VPN
- **реестр серверов** (SQLite `vpn_*` таблицы): подписки https/file,
  ручные `vless://`-ссылки, AmneziaWG `.conf`, Clash/Mihomo YAML (VLESS/WS,
  Hysteria2); содержимое загруженных YAML/AWG хранится в БД и материализуется
  в файлы; пропавшие из подписки серверы хранятся 14 дней (★ — бессрочно);
- плитки серверов: страна по-русски, подписка, пинг, ★, «Подключить» ↔
  «Отключить», удалить; фильтр по подпискам и поиск по значениям плиток;
- активный транспорт один: `vless` (sing-box, TUN `vless0`: VLESS+REALITY,
  WS, Hysteria2) или `awg` (TUN `awg0`); переключение проверяет реальный
  трафик, «Восстановить штатный интернет» аварийно возвращает direct;
- **retry-relay**: LAN TCP 80/443 → direct через zapret2, при отсутствии
  ответа — тот же сеанс через туннель (socks/интерфейс); half-close timeout;
- **vpn-core** (таймер 10 с): learned (TTL 6 ч) / learned_ips (1 ч) /
  hopeless (24 ч), L4-детектор UDP/QUIC, лимиты и skip_suffixes,
  GeoIP-исключения (RU/BY/KZ), fail_policy closed/open и удержание, DNS-режим;
- настройки VPN-блока, таймаутов, L4, пингов и failover — в БД (`vpn_settings`)
  с материализацией `settings.json` для host-скриптов; пинги/скорость/страны;
  автопереключение VLESS.

### DNS (SmartDNS)
- DNS-цепочка: `dnsmasq → systemd-resolved → SmartDNS (127.0.0.1:5300)` →
  выбранный профиль по UDP/TCP/DoT/DoH/DoQ/DoH3 (шифрование делает SmartDNS;
  `DNSOverTLS=no` у resolved); `vpn-dns-proxy` (`127.0.0.1:5354`) — DNS через
  SOCKS VLESS для `dns_mode=vpn_for_targets`;
- вкладка **DNS** — первая в главном меню и открывается по умолчанию:
  Яндекс/Cloudflare/Google/Quad9 и свои профили, добавление (включая
  `host_ip`/порт как `-host-ip`, SPKI pin SHA-256 как `-spki-pin`, флаг
  DNSSEC — метаданные), проверка черновика, подключение/удаление (активный не
  удаляется), импорт `sdns://`-списков из сети («Из сети»);
- плитки DNS: `✓` — проверить, `⟳` — перепроверить, `☰` — лог проверки и
  мониторинга в модалке, `✕` — удалить; строка «проверен …» и счётчики
  мониторинга красятся по статусу (`ok` зелёный, `info` другой IP синий,
  `warn` подозрительно янтарный, `down` ошибка красный); при входе на вкладку
  автопроверка только плиток без `last_check`;
- SmartDNS — статический `Release48.5` в `/opt/smartdns/smartdns` (не apt),
  конфиг `/etc/smart-dns/smartdns.conf`, реестр DNS — таблица `dns_servers` в
  SQLite; обновления — в «Обновлениях
  компонентов» (GitHub release + digest sha256, socks-fallback, атомарная
  замена бинарника);
- SmartDNS без DNSCrypt/ODoH/anonymized relay и локальной валидации DNSSEC;
  при необходимости `dnscrypt-proxy` добавляется отдельным upstream-адаптером.

### Общее
- одна авторизация, один интерфейс, единая диагностика (PASS/FAIL);
- вкладки главного меню: **DNS** (по умолчанию), Zapret2, Smart VPN,
  Диагностика, Журнал службы; в шапке — кнопка **Update** (окно «Обновления
  компонентов»: проект, zapret2, AmneziaWG, VLESS/sing-box, SmartDNS), иконка
  смены пароля `🔑` и строка версий компонентов в одной строке с заголовком;
- панель «Статус служб» обновляется автоматически (службы — каждые 8 с,
  общий статус — каждые 3 с), журнал действий — отдельная правая колонка под
  строкой статуса/кнопки «Восстановить штатный интернет»;
- проверка обновлений использует GitHub API с кэшем результата (10 минут),
  кнопка «Проверить» обновляет его не чаще раза в 30 секунд; при исчерпании
  анонимного лимита (60 запросов/час) показывается время сброса. Для лимита
  5000/час можно положить read-only токен в
  `/var/lib/zapret2/managed/github_token` (chmod 600) или задать
  `GITHUB_TOKEN`;
- всё работает в Docker-контейнере без `privileged`, без `pid: host`, с
  `read_only` rootfs, `cap_drop: ALL` и `no-new-privileges`: управление хостом
  идёт через ограниченный `smart-dpi-agent` по Unix-сокету
  (`/run/sdv-agent/agent.sock`), а в контейнер смонтированы только нужные
  каталоги данных/конфигов (`/etc/smart-dpi-vpn`, верхний уровень
  `/var/lib/smart-dpi-vpn` (включая `vpn/` и `vless/`), `/opt/zapret2` и бэкапы —
  read-only, из каталога панели — только `.env` и `secrets/`).

## Установка на роутер

Текущее состояние — **[docs/CURRENT-STATE-7.md](docs/CURRENT-STATE-7.md)**.
Полная пошаговая инструкция — **[docs/INSTALL.md](docs/INSTALL.md)**.
Презентация-снимок проекта со схемами (24.12.2026; часть схем — до SmartDNS и
вкладки DNS) — **[docs/archive/presentation.html](docs/archive/presentation.html)** (Ctrl+P → PDF).
Историческая выжимка по архитектуре и урокам — **[docs/archive/DEVELOPMENT-SUMMARY.md](docs/archive/DEVELOPMENT-SUMMARY.md)**.
Архитектура VPN-блока — **[docs/VPN-BLOCK-ARCHITECTURE.md](docs/VPN-BLOCK-ARCHITECTURE.md)**,
**[docs/RETRY-RELAY.md](docs/RETRY-RELAY.md)**, **[docs/VPN-CORE.md](docs/VPN-CORE.md)**
(статус и актуальные детали — в каждом документе вверху).
Исторический план совместной работы AmneziaWG и XRAY —
**[docs/DUAL-TRANSPORT-PLAN.md](docs/DUAL-TRANSPORT-PLAN.md)**.
Полная инструкция с нуля (установка Ubuntu Server на мини-ПК, WAN по DHCP
или PPPoE, LAN DHCP/NAT/firewall, установка панели и первичная настройка):
**[docs/DEPLOY_DHCP.md](docs/DEPLOY_DHCP.md)**.

Короткий путь на чистой машине:

```bash
sudo packaging/scripts/preflight.sh         # что есть, чего не хватает
sudo packaging/scripts/install-deps.sh      # базовые пакеты
sudo packaging/scripts/install-zapret2.sh   # zapret2 + systemd-юнит
sudo packaging/scripts/install-amneziawg.sh # awg/awg-quick/amneziawg-go
sudo packaging/scripts/install-docker.sh    # Docker + Compose v2

sudo packaging/install.sh install           # роутерная часть (создаёт split.env)
sudo packaging/scripts/install-panel.sh     # панель (соберёт образ сам)
sudo packaging/install.sh check             # PASS/FAIL
```

Порядок важен: `install.sh install` создаёт `/etc/smart-dpi-vpn/split.env`, из
которого панель берёт LAN-адрес для привязки. Панель умеет определить его и
сама, но тогда она предупредит в выводе; надёжнее ставить её после роутерной
части или задать `--bind <LAN-IP>`. `install.sh install` также ставит движок
SmartDNS (`install-smartdns.sh`, Release48.5 с проверкой sha256; при
недоступности GitHub — socks-fallback и предупреждение, DNS остаётся на
резервной цепочке `dnsmasq → resolved → DoT`).

`install.sh` также понимает: `doctor`, `deps`, `zapret2`, `amneziawg`,
`vless`, `docker`, `panel`, `stop`, `start`, `status`, `check`, `uninstall`.

Роутерная часть требует: Ubuntu 22.04+, zapret2 в `/opt/zapret2`,
`nftables`, `conntrack`, `dnsmasq`, `systemd-resolved`, `curl`, `dig`.
Бинарники AmneziaWG (`awg`, `awg-quick`, `amneziawg-go`) — в
`packaging/bin/` для установки без интернета. Движок SmartDNS ставится из
GitHub-релиза только под x86_64 (на другой архитектуре DNS остаётся на
резервной цепочке `resolved → DoT`).

Панель работает в контейнере без `privileged`, без `pid: host` и без
монтирования всего `/`: команды хоста выполняются через ограниченный
`smart-dpi-agent` (`/run/sdv-agent/agent.sock`), а `write_unit` разрешён
только для unit-файлов zapret2. При обновлении через `install.sh install`
агент ставится и перезапускается автоматически.

Секреты хранятся только на роутере (SQLite-БД и материализованные файлы — 0600);
в git секретов нет.

## Управление

```bash
sudo packaging/install.sh stop|start|status
sudo packaging/install.sh uninstall [--keep-dns]
```

`uninstall` снимает SmartDNS (юнит и конфиг) и возвращает DNS к
доустановочному состоянию по снапшоту; `--keep-dns` оставлен для совместимости
и сейчас не отключает этот возврат (подробнее — [docs/INSTALL.md](docs/INSTALL.md)).

Журналы: `journalctl -u retry-relay -f`, `journalctl -u vpn-core -f`,
`journalctl -u smart-dns -f`, `journalctl -u zapret2 -f`.

## Версионирование

Версия панели — `WEB_VERSION` в `app/version.py` (SemVer: MAJOR.MINOR.PATCH).
Правила повышения и оценка текущей версии — [docs/VERSIONING.md](docs/VERSIONING.md).
Что сознательно отложено «на потом» (типизация, развитие фронтенд-тестов и т.п.) —
[docs/BACKLOG.md](docs/BACKLOG.md).

## Структура

```
app/                FastAPI + статика панели (zapret2 + Smart VPN + DNS)
  db.py             каноническая схема SQLite v8 и миграции
  storage.py        общие пути, подключение к БД и app_state
  context.py        AppContext/DI для роутеров и create_app(ctx)
  materialize.py    единая материализация host-файлов из SQLite
  vpn/              пакет VPN-подсистемы (реестр, активация, пинг, scheduler)
  split.py          монитор/управление Smart VPN
  main.py           bootstrap: настройки, зависимости, middleware, include_router
  routers/          HTTP-роутеры по доменам (system, split, vpn_*, config, presets, lists, backups, updates, awg, xray)
  static/           интерфейс (index.html, style.css)
  static/js/        JS-модули по разделам (core, config, strategies, presets, lists, backups, system, vpn-*, upgrades, wire)
packaging/          роутерная часть (install.sh, nft-шаблон, юниты, dns-config.py/dns-monitor.py)
  files/            systemd-юниты (включая smart-dns.service), nft-шаблон, дефолтные списки
  scripts/          установка зависимостей, zapret2, docker, панели, SmartDNS, VLESS, AWG
tools/              vpn-core, retry-relay, vpn-common (sdv_host_common.py), vpn-dns-proxy
docs/INSTALL.md     подробная инструкция установки
docs/STORAGE.md     SQLite v8, границы модулей и материализация файлов
docs/CURRENT-STATE-7.md  карта проекта и сервисов
docs/archive/DEVELOPMENT-SUMMARY.md  архитектура, сеть, уроки (историческая выжимка)
scripts/            сборка/деплой образа
tests/              pytest (API, парсеры, валидация, фронтенд-гарды)
```

## Происхождение

Проект собран из двух самостоятельных репозиториев: **zapret2-web**
(панель) и **smart-dpi-vpn** (Smart VPN). Они продолжают жить отдельно;
здесь — их интеграция.

## Лицензия

MIT (см. `LICENSE`).
