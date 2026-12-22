# smart-dpi-vpn

Единая панель управления роутером Ubuntu: zapret2 (обход DPI) + Smart VPN v2
(прозрачный retry, VPN-ядро и реестр серверов).

> **Актуальное состояние (19.12.2026, v1.1.0; снимок `c0dac87`):**
> см. **[docs/CURRENT-STATE.md](docs/CURRENT-STATE.md)** — карта того, что реально
> работает на роутере: сервисы, списки, nft, API, настройки, лимиты, живой снимок.
>
> Кратко: **zapret2** — первый контур; **retry-relay + watchdog** прозрачно
> повторяют LAN TCP 80/443 через туннель, если direct/zapret не дал ответа;
> **vpn-core** ведёт learned/hopeless-списки, L4-детектор UDP/QUIC, fail-closed
> удержание и DNS-режим; **реестр VPN-серверов** (`servers.json`/`sources.json`)
> управляет подписками и ручными ссылками (старые серверы сохраняются 14 дней,
> ★ — бессрочно; автообновление 12 ч; пинги/скорость/страны; автопереключение).
> **Amnezia Premium удалена** (вкладка, код, скрипты; состояние в архиве), старый TSPU-детектор `vpn-smart` (`dst_vpn`)
> выведен, его L4-функции перенесены в `vpn-core`; **AWG** в новый реестр пока
> не перенесён. Разделы ниже про Amnezia Premium/старый TSPU-детектор —
> исторические (см. также [docs/DEVELOPMENT-SUMMARY.md](docs/DEVELOPMENT-SUMMARY.md),
> §10 — срез на 1.0.29).
>
> **«Живой снимок» в CURRENT-STATE снят с одного из роутеров** — разработка идёт
> на нескольких машинах, поэтому на других установках ревизия, серверы, списки и
> счётчики могут отличаться. Архитектура и поведение — общие для проекта.

Идея: **в VPN уходит только то, что не открывается напрямую** (дурение
бессильно или ответа нет), всё остальное — напрямую с реальным IP.

## Возможности

### DPI-обход (zapret2)
- запуск/останов/рестарт сервиса, журнал, обновление;
- редактор конфига, стратегий nfqws2, пресеты (ZIP/GitHub), списки
  hostlist/ipset, бэкапы и восстановление.

### Smart VPN
- Amnezia Premium: ключ подписки вводится в панели, серверы — вкладка
  «Серверы» (65 стран из подписки), выбор страны переключает туннель;
- два слота installation_uuid: новый конфиг проверяется на временном
  интерфейсе и только потом ставится, мёртвая страна не рвёт туннель;
- избранные страны задают порядок failover: рестарт → перевыпуск текущей
  страны → избранные → история → последний рабочий конфиг;
- **TSPU-детектор**: conntrack ловит запросы без ответа, проверяет домен
  по двум путям (напрямую и через VPN) и уводит в туннель только то,
  что реально не работает; возврат — когда снова открывается напрямую;
- CDN/служебные домены (googlevideo, akamai, yandex-сервисы) не
  проверяются вовсе;
- «безнадёжные» — недоступные с обоих путей, 24 часа тишины;
- Telegram — всегда через VPN (статические подсети DC);
- **VLESS-транспорт** (sing-box, VLESS+REALITY или TLS): переключатель
  AmneziaWG/VLESS в панели (Smart VPN → Серверы). Конфиг берётся из подписки
  (`premium`) или вставляется вручную ссылкой `vless://…` — это рабочий путь,
  когда gateway провайдера отдаёт битые конфиги. Перед переключением панель
  проверяет реальный трафик; маркировка `dst_vpn`/`tg_always` та же, что у
  AmneziaWG, но пакеты уходят в TUN `vless0` вместо `awg0`;
- **выбор XRAY-сервера по скорости**: панель замеряет реальную скорость через
  туннель (кнопка «Замерить скорость» и автоматически при переключении),
  автопереключение берёт сначала серверы с лучшим известным замером, затем —
  с меньшим пингом, и отбраковывает серверы медленнее `XRAY_MIN_SPEED_MBPS`
  (по умолчанию 1,5 Мбит/с);
- **авто-fallback AWG↔VLESS**: если Amnezia не поднимается (handshake нет),
  детектор переключает транспорт на VLESS по сохранённой xray-подписке;
  пока работает VLESS, раз в `VPN_SMART_AWG_RETURN_INTERVAL` (10 мин) он
  проверяет текущий `awg0.conf` на временном интерфейсе и возвращается на
  Amnezia, когда она снова доступна. Отключается `VPN_SMART_FALLBACK=0`;
- DNS-over-TLS для всей LAN (`dnsmasq → resolved → TLS:853`).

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

Текущее состояние — **[docs/CURRENT-STATE.md](docs/CURRENT-STATE.md)**.
Полная пошаговая инструкция — **[docs/INSTALL.md](docs/INSTALL.md)**.
Презентация проекта со схемами — **[docs/presentation.html](docs/presentation.html)** (Ctrl+P → PDF).
Краткая выжимка по архитектуре и урокам — **[docs/DEVELOPMENT-SUMMARY.md](docs/DEVELOPMENT-SUMMARY.md)**.
Архитектура VPN-блока — **[docs/VPN-BLOCK-ARCHITECTURE.md](docs/VPN-BLOCK-ARCHITECTURE.md)**,
**[docs/RETRY-RELAY.md](docs/RETRY-RELAY.md)**, **[docs/VPN-CORE.md](docs/VPN-CORE.md)**.
План совместной работы AmneziaWG и XRAY (отложен до починки канала) —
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

Ключ Amnezia Premium вводится в панели и хранится только на роутере
(`/etc/amnezia/premium/activation.key`, 600). Активный `awg0.conf`
собирается `premium-switch.sh`; в git секретов нет.

## Управление

```bash
sudo packaging/install.sh stop|start|status
sudo packaging/install.sh uninstall [--keep-dns]
/usr/local/sbin/premium-switch.sh <cc>     # переключить страну
/usr/local/sbin/premium-failover.sh        # восстановить туннель
```

Журналы:
`journalctl -t smart-vpn -f` — детектор/ротация,
`journalctl -u zapret2 -f` — дурин.

## Версионирование

Версия панели — `WEB_VERSION` в `app/version.py` (SemVer: MAJOR.MINOR.PATCH).
Правила повышения и оценка текущей версии — [docs/VERSIONING.md](docs/VERSIONING.md).

## Структура

```
app/                FastAPI + статика панели (zapret2 + Smart VPN)
  split.py          монитор/управление Smart VPN
  main.py           bootstrap: настройки, зависимости, middleware, include_router
  routers/          HTTP-роутеры по доменам (system, split, vpn_*, config, presets, lists, backups, updates, awg, xray)
  static/           интерфейс (index.html, style.css)
  static/js/        JS-модули по разделам (core, config, strategies, presets, lists, backups, system, vpn-*, upgrades, wire)
packaging/          роутерная часть (install.sh, vpn-smart.sh, nft-шаблон, юниты)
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
