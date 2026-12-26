# smart-dpi-vpn

Единая панель управления роутером Ubuntu: zapret2 (обход DPI) + Smart VPN v2
(прозрачный retry, VPN-ядро и реестр серверов).

> **Актуальное состояние (26.12.2026, v8.7.12):** см.
> **[docs/CURRENT-STATE-7.md](docs/CURRENT-STATE-7.md)** — актуальная карта:
> сервисы, списки, реестр серверов, API, настройки.
>
> Кратко: **zapret2** — первый контур; **retry-relay + watchdog** прозрачно
> повторяют LAN TCP 80/443 через туннель, если direct/zapret не дал ответа;
> **vpn-core** ведёт learned/hopeless-списки, L4-детектор UDP/QUIC, fail-closed
> удержание и DNS-режим; **реестр VPN-серверов** (`servers.json`/`sources.json`)
> управляет подписками, ручными ссылками, AWG и Clash/Mihomo YAML (VLESS,
> Hysteria2): плитки, фильтры/поиск, пинги/скорость/страны, автопереключение.
> **Amnezia Premium удалена**; legacy XRAY UI удалён, от `/api/xray/*` остались
> только health и versions. HTTP-роутеры — `app/routers/*`, фронтенд —
> `app/static/js/*`.
>
> Документы [`docs/CURRENT-STATE.md`](docs/CURRENT-STATE.md) и
> [`docs/DEVELOPMENT-SUMMARY.md`](docs/DEVELOPMENT-SUMMARY.md) — исторические
> снимки (v1.1.0 и ранее). Версия и правила — [docs/VERSIONING.md](docs/VERSIONING.md).
>
Идея: **в VPN уходит только то, что не открывается напрямую** (дурение
бессильно или ответа нет), всё остальное — напрямую с реальным IP.

## Возможности

### DPI-обход (zapret2)
- запуск/останов/рестарт сервиса, журнал, обновление;
- редактор конфига, стратегий nfqws2, пресеты (ZIP/GitHub), списки
  hostlist/ipset, бэкапы и восстановление.

### Smart VPN
- **реестр серверов** (`servers.json` / `sources.json`): подписки https/file,
  ручные `vless://`-ссылки, AmneziaWG `.conf`, Clash/Mihomo YAML (VLESS/WS,
  Hysteria2); «Добавить AWG/YAML» загружает файл с компьютера; пропавшие из
  подписки серверы хранятся 14 дней (★ — бессрочно);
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
- настройки VPN-блока, таймаутов, L4, пингов и failover — в панели и
  `settings.json`; пинги/скорость/страны; автопереключение VLESS;
- DNS: dnsmasq → systemd-resolved → SmartDNS (`127.0.0.1:5300`) → выбранный
  в отдельной вкладке DNS сервер по протоколу UDP/TCP/DoT/DoH/DoQ/DoH3
  (либо socks-прокси `vpn-dns-proxy` на 127.0.0.1:5354 для целей VPN).

### Общее
- одна авторизация, один интерфейс, единая диагностика (PASS/FAIL);
- проверка обновлений использует GitHub API с кэшем результата (10 минут),
  кнопка «Проверить» обновляет его не чаще раза в 30 секунд; при исчерпании
  анонимного лимита (60 запросов/час) показывается время сброса. Для лимита
  5000/час можно положить read-only токен в
  `/var/lib/zapret2/managed/github_token` (chmod 600) или задать
  `GITHUB_TOKEN`;
- всё работает в Docker-контейнере (privileged + pid: host) и управляет
  хостом через `nsenter`.

## Установка на роутер

Текущее состояние — **[docs/CURRENT-STATE-7.md](docs/CURRENT-STATE-7.md)**.
Полная пошаговая инструкция — **[docs/INSTALL.md](docs/INSTALL.md)**.
Презентация проекта со схемами — **[docs/presentation.html](docs/presentation.html)** (Ctrl+P → PDF).
Историческая выжимка по архитектуре и урокам — **[docs/DEVELOPMENT-SUMMARY.md](docs/DEVELOPMENT-SUMMARY.md)**.
Архитектура VPN-блока — **[docs/VPN-BLOCK-ARCHITECTURE.md](docs/VPN-BLOCK-ARCHITECTURE.md)**,
**[docs/RETRY-RELAY.md](docs/RETRY-RELAY.md)**, **[docs/VPN-CORE.md](docs/VPN-CORE.md)**.
Исторический план совместной работы AmneziaWG и XRAY —
**[docs/DUAL-TRANSPORT-PLAN.md](docs/DUAL-TRANSPORT-PLAN.md)**.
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

Порядок важен: `install.sh install` создаёт `/etc/amnezia/split.env`, из
которого панель берёт LAN-адрес для привязки. Панель умеет определить его и
сама, но тогда она предупредит в выводе; надёжнее ставить её после роутерной
части или задать `--bind <LAN-IP>`.

`install.sh` также понимает: `doctor`, `deps`, `zapret2`, `docker`,
`panel`, `stop`, `start`, `status`, `uninstall`.

Роутерная часть требует: Ubuntu 22.04+, zapret2 в `/opt/zapret2`,
`nftables`, `conntrack`, `dnsmasq`, `systemd-resolved`, `curl`, `dig`.
Бинарники AmneziaWG (`awg`, `awg-quick`, `amneziawg-go`) — в
`packaging/bin/` для установки без интернета.

Секреты хранятся только на роутере (`/var/lib/amnezia/vpn/*.json`, YAML-подписки — 0600);
в git секретов нет.

## Управление

```bash
sudo packaging/install.sh stop|start|status
sudo packaging/install.sh uninstall [--keep-dns]
```

Журналы: `journalctl -u retry-relay -f`, `journalctl -u vpn-core -f`,
`journalctl -u zapret2 -f`.

## Версионирование

Версия панели — `WEB_VERSION` в `app/version.py` (SemVer: MAJOR.MINOR.PATCH).
Правила повышения и оценка текущей версии — [docs/VERSIONING.md](docs/VERSIONING.md).
Что сознательно отложено «на потом» (типизация, развитие фронтенд-тестов и т.п.) —
[docs/BACKLOG.md](docs/BACKLOG.md).

## Структура

```
app/                FastAPI + статика панели (zapret2 + Smart VPN)
  split.py          монитор/управление Smart VPN
  main.py           bootstrap: настройки, зависимости, middleware, include_router
  routers/          HTTP-роутеры по доменам (system, split, vpn_*, config, presets, lists, backups, updates, awg, xray)
  static/           интерфейс (index.html, style.css)
  static/js/        JS-модули по разделам (core, config, strategies, presets, lists, backups, system, vpn-*, upgrades, wire)
packaging/          роутерная часть (install.sh, vpn-core/retry-relay, nft-шаблон, юниты)
  scripts/          установка зависимостей, zapret2, docker, панели
docs/INSTALL.md     подробная инструкция установки
docs/DEVELOPMENT-SUMMARY.md  архитектура, сеть, уроки (публичная выжимка)
scripts/            сборка/деплой образа
tests/              pytest (API, парсеры, валидация, фронтенд-гарды)
```

## Происхождение

Проект собран из двух самостоятельных репозиториев: **zapret2-web**
(панель) и **amnezia-split** (Smart VPN). Они продолжают жить отдельно;
здесь — их интеграция.

## Лицензия

MIT (см. `LICENSE`).
