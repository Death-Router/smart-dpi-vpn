# smart-dpi-vpn

Единая панель управления роутером Ubuntu, которая объединяет два проекта:

- **zapret2-web** — веб-интерфейс для обхода DPI (zapret2): стратегии,
  пресеты, списки, бэкапы, журналы;
- **amnezia-split** — «Smart VPN»: пул серверов AmneziaWG с авторотацией,
  TSPU-детектор по conntrack, DoT-DNS и точечная маршрутизация в туннель.

Идея: **в VPN уходит только то, что не открывается напрямую** (дурение
бессильно), всё остальное — напрямую с реальным IP.

## Возможности

### DPI-обход (zapret2)
- запуск/останов/рестарт сервиса, журнал, обновление;
- редактор конфига, стратегий nfqws2, пресеты (ZIP/GitHub), списки
  hostlist/ipset, бэкапы и восстановление.

### Smart VPN
- пул серверов Amnezia Premium (по странам), переключение выбором в списке;
- авторотация при смерти туннеля (health-check → рестарт → смена сервера);
- **TSPU-детектор**: conntrack ловит запросы без ответа, проверяет домен
  по двум путям (напрямую и через VPN) и уводит в туннель только то,
  что реально не работает; возврат — когда снова открывается напрямую;
- CDN/служебные домены (googlevideo, akamai, yandex-сервисы) не
  проверяются вовсе;
- «безнадёжные» — мёртвые с обоих путей, 24 часа тишины;
- Telegram — всегда через VPN (статические подсети DC);
- DNS-over-TLS для всей LAN (`dnsmasq → resolved → TLS:853`).

### Общее
- одна авторизация, один интерфейс, единая диагностика (PASS/FAIL);
- всё работает в Docker-контейнере (privileged + pid: host) и управляет
  хостом через `nsenter`.

## Установка на роутер

```bash
# 1. Роутерная часть (скрипты, nftables, systemd, DNS)
sudo packaging/install.sh install
sudo packaging/install.sh check      # 15 проверок PASS/FAIL

# 2. Панель управления
cp .env.example .env                 # WEB_BIND/WEB_PORT/пароль
docker compose up -d --build
```

Роутерная часть требует: Ubuntu 22.04+, zapret2 в `/opt/zapret2`,
`nftables`, `conntrack`, `dnsmasq`, `systemd-resolved`, `curl`, `dig`.
Бинарники AmneziaWG (`awg`, `awg-quick`, `amneziawg-go`) — в
`packaging/bin/` для установки без интернета.

Конфиги стран: `packaging/servers/<cc>.conf` (в git не попадают —
там приватные ключи). Формат — AmneziaWG 3.x, см. `packaging/servers/README.md`.

## Управление

```bash
sudo packaging/install.sh stop|start|status
sudo packaging/install.sh uninstall [--keep-dns]
awg-select.sh list|status|<страна>|next
```

Журналы:
`journalctl -t smart-vpn -f` — детектор/ротация,
`journalctl -u zapret2 -f` — дурин.

## Структура

```
app/                FastAPI + статика панели (zapret2 + Smart VPN)
  split.py          монитор/управление Smart VPN
  main.py           HTTP-маршруты
  static/           интерфейс (вкладки «Действия», «Smart VPN», «Настройки», «Журнал»)
packaging/          роутерная часть (install.sh, vpn-smart.sh, nft-шаблон, юниты)
  servers/          пул стран (без секретов в git)
scripts/            сборка/деплой образа
tests/              pytest (API, парсеры, валидация, фронтенд-гарды)
```

## Происхождение

Проект собран из двух самостоятельных репозиториев: **zapret2-web**
(панель) и **amnezia-split** (Smart VPN). Они продолжают жить отдельно;
здесь — их интеграция.

## Лицензия

MIT (см. `LICENSE`).
