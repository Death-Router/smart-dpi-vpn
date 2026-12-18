# Установка smart-dpi-vpn на новую машину

Пошаговая инструкция для чистого Ubuntu/Debian-роутера. Каждый шаг
самостоятелен: если что-то уже установлено, скрипт это увидит и пропустит.

## 0. Что понадобится

**Машина:** Ubuntu 22.04+ / Debian 12+ (проверено на Ubuntu 26.04),
x86_64 или arm64, systemd, root-доступ. Для туннеля нужен `/dev/net/tun`.

**Сеть:**

```
Интернет
   │
 [WAN-интерфейс]  ← шлюз провайдера (для канарейки и /32 endpoint'а)
   │
 Роутер (эта машина)
   │
 [LAN-интерфейс] 192.168.x.1/24  ← клиенты получают DNS = адрес роутера
```

**Доступ к интернету на машине** — нужен только для скачивания пакетов,
zapret2 и конфигов стран. Дальше всё работает локально.

## 1. Скопировать проект

```bash
# с git
git clone https://github.com/Death-Router/smart-dpi-vpn.git
cd smart-dpi-vpn

# или распаковать архив и зайти в каталог
```

Дальше все команды — из корня проекта.

## 2. Проверить готовность (ничего не меняет)

```bash
sudo packaging/scripts/preflight.sh
```

Скрипт покажет таблицу PASS/MISS: root, ОС, systemd, `/dev/net/tun`,
пакеты, zapret2, бинарники AWG, docker, WAN-интерфейс. В конце — список
недостающего и что с этим делать. Машинный формат: `--json`.

## 3. Базовые пакеты

```bash
sudo packaging/scripts/install-deps.sh
```

Ставит только отсутствующее: `nftables`, `conntrack`, `curl`,
`dnsutils` (dig), `iptables`, `dnsmasq`, `systemd-resolved`,
`ca-certificates`. Это минимум для роутерной части.

## 4. zapret2 (обход DPI)

Если `preflight` показал `MISS zapret2`:

```bash
sudo packaging/scripts/install-zapret2.sh
```

Что делает скрипт:

1. клонирует `https://github.com/bol-van/zapret2` в `/opt/zapret2`
   (или использует `--archive zapret2.zip` для офлайн-установки);
2. запускает `install_bin.sh` (ставит бинарники под архитектуру);
3. создаёт `/opt/zapret2/config` из `config.default`, если конфига нет;
4. создаёт systemd-юнит `zapret2.service` и запускает его.

Флаги: `--ref master|тег`, `--dir /opt/zapret2`, `--archive файл`,
`--yes`.

**Важно:** после установки стратегии дуринга ещё «пустые» (config.default).
Их нужно настроить — проще всего через панель (вкладка **Zapret2 →
Пресеты**: импорт из ZIP или с GitHub) либо вручную
`/opt/zapret2/install_easy.sh`.

Проверка: `systemctl status zapret2`, `journalctl -u zapret2 -n 50`.

## 4.5. AmneziaWG (туннель)

Нужны три бинарника: `awg`, `awg-quick`, `amneziawg-go` (userspace —
ядро и DKMS не требуются).

```bash
sudo packaging/scripts/install-amneziawg.sh
```

Порядок действий скрипта:

1. если всё уже стоит — выходит;
2. `x86_64`: берёт готовые бинарники из `packaging/bin/`; если бандла нет —
   скачивает релиз `amneziawg-tools` с GitHub (`--tools-tag v3.1…`);
3. другая архитектура (arm64 и т.п.) или `--from-source`: собирает
   `amneziawg-tools` (`make`) и `amneziawg-go` (Go, `CGO_ENABLED=0`);
4. проверяет `/dev/net/tun` и печатает итог.

`install.sh install` сам вызовет этот скрипт, если после раскладки бандла
`awg`/`amneziawg-go` всё ещё отсутствуют.

### Обновление AmneziaWG из панели

В панели на вкладке «Действия» есть карточка **AmneziaWG**: текущие версии
`awg` и `amneziawg-go`, кнопка «Проверить обновления» (сравнение с тегами
GitHub) и «Обновить». Обновление выполняет host-скрипт
`/usr/local/sbin/awg-update.sh`: качает `ubuntu-22.04-amneziawg-tools.zip`
(сверяет sha256), собирает `amneziawg-go` из исходников нужного тега
(Go 1.25 скачивается при необходимости), делает бэкап бинарников в
`/var/backups/amnezia-split/awg-bin-*`, перезапускает `amneziawg` и
проверяет handshake; при ошибке — откат. Журнал: `/var/lib/zapret2/awg-update.log`.

`apt upgrade` эти бинарники не обновляет — они не пакеты.
## 5. Docker и панель управления

```bash
sudo packaging/scripts/install-docker.sh
```

Ставит Docker Engine и Compose v2 (пакеты дистрибутива, при отсутствии —
официальный скрипт). Затем:

```bash
sudo packaging/scripts/install-panel.sh
```

Скрипт сам:

- определит LAN-адрес (из `/etc/amnezia/split.env`, если уже установлено,
  иначе `192.168.1.1`);
- создаст `/opt/smart-dpi-vpn` с `docker-compose.yml` и `.env`;
- сгенерирует пароль и положит в `secrets/web_password` (chmod 600);
- соберёт образ из текущих исходников и запустит контейнер;
- дождётся статуса `healthy` и напечатает URL, логин и пароль.

Опции: `--bind IP`, `--port 8090`, `--user admin`, `--password ...`,
`--image-tar файл` (готовый образ вместо сборки), `--source DIR`,
`--dir /opt/smart-dpi-vpn`, `--yes`.

Если Docker ставился впервые — панель будет доступна на
`http://<LAN-IP>:8090`.

## 6. Серверы Amnezia Premium

Модель как в приложении: один активный конфиг, страну выбирают в панели.
Пула серверов, ночных замеров и метрик качества больше нет.

> **Порядок важен.** Этот раздел настраивает уже установленную систему:
> `premium-switch.sh`, `premium-failover.sh`, `premium_fetch.py` и
> `/etc/amnezia/split.env` ставит [§7](#7-установка-роутерной-части), а
> панель — §5. На новой машине сначала выполните §7, затем действия ниже;
> иначе `check` даст FAIL, а `premium-switch.sh` не найдётся.

### Как это работает

- ключ активации (`vpn://`) вставляется в панели: **Smart VPN → Amnezia Premium**;
- вкладка **Серверы** — 65 стран из подписки; клик по стране переключает сервер;
- у роутера два слота `installation_uuid` (активный и запасной) в
  `/var/lib/amnezia/premium/router-slots`;
- `premium-switch.sh` выдаёт конфиг в запасной слот, проверяет handshake на
  временном `awgtest` и только потом ставит его в `awg0.conf` и перезапускает
  `amneziawg`. Мёртвая страна не трогает текущий туннель и краснеет в списке;
- звёздочка в списке — избранное; порядок избранных задаёт failover;
- `premium-failover.sh` при повторном «туннель down»: рестарт → перевыпуск
  текущей страны → избранные → история успешных → `last-good.conf`.

### Ограничения провайдера и файл `freeze`

Интеграция обращается к закрытому gateway API Amnezia Premium через
сторонний клиент (`premium_fetch.py`). Провайдер считает такие запросы
нарушением и при повышенной нагрузке (частые `fetch` конфигов, проверки
доступности стран, автоматические перевыпуски при failover) ограничивает
аккаунт — пересмотр и компенсации не предусмотрены.

Стоп-кран: если существует `/var/lib/amnezia/premium/freeze`, **все**
пути к API отключаются локально:
`premium-switch.sh`, `premium-failover.sh`, `vless-switch.sh premium`,
а также панель (`/api/premium/*`, `/api/servers` — список стран, `/api/vless/connect`)
возвращают ошибку «запросы к API отключены (freeze)» и не делают ни одного
запроса. Снять ограничение можно только удалением файла — делать это
стоит лишь после согласования с провайдером.

### Состояние

```
/var/lib/amnezia/premium/router-slots     # SLOT_A, SLOT_B, ACTIVE
/var/lib/amnezia/premium/active_country   # текущая страна
/var/lib/amnezia/premium/favorites        # коды стран, по строке
/var/lib/amnezia/premium/history          # "timestamp cc" успешных переключений
/var/lib/amnezia/premium/status-<cc>      # "ok|fail <timestamp>" для цвета в UI
/var/lib/amnezia/premium/last-good.conf   # предыдущий рабочий конфиг
/etc/amnezia/premium/activation.key       # ключ подписки, 600
```

### Миграция со старого пула

Старые `servers/*.conf` больше не используются. При обновлении они остаются
на месте, но детектор и панель на них не смотрят. Чтобы убрать:

```bash
sudo mkdir -p /var/backups/amnezia-split/pool-legacy
sudo mv /etc/amnezia/amneziawg/servers/*.conf /var/backups/amnezia-split/pool-legacy/
sudo systemctl disable --now vpn-probe.timer premium-refresh.timer 2>/dev/null
```

После этого выберите страну в панели — `premium-switch.sh` создаст `awg0.conf`.

### Первый запуск на новой машине

Ключ вводится в панели; для переключения нужны **два** своих
`installation_uuid` (активный и запасной). `premium_fetch.py account`
печатает только **уже выданные** слоты — свободных uuid там нет, поэтому
новые создаются одним из двух способов:

- `uuidgen` (или любой генератор UUID v4) — слоты займутся при первом
  переключении;
- `premium_fetch.py fetch <cc> --out /tmp/x.conf` без `--slot` — команда
  создаст uuid и напечатает его в выводе.

Затем создайте файл:

```bash
sudo install -d -m 700 /var/lib/amnezia/premium
sudo tee /var/lib/amnezia/premium/router-slots >/dev/null <<'EOF'
SLOT_A=<uuid-1>
SLOT_B=<uuid-2>
ACTIVE=A
EOF
sudo chmod 600 /var/lib/amnezia/premium/router-slots
```

Не используйте uuid телефона/другого устройства: один конфиг — одна машина.
После этого выберите страну в панели.

### Проверка

Выполняется после §7: `install.sh check` требует `split.env`, `awg0` и
наборы `awg_split`.

```bash
sudo packaging/install.sh check      # ожидаем PASS=19 FAIL=0
cat /var/lib/amnezia/premium/active_country
journalctl -t premium-switch -n 20
journalctl -t premium-failover -n 20
```

## 6.5. VLESS-транспорт (альтернатива AmneziaWG)

Когда gateway провайдера отдаёт нерабочие AWG-конфиги (или нужен второй
транспорт), туннель можно поднять через VLESS (sing-box, VLESS+REALITY/TLS).
Маркировка `dst_vpn`/`tg_always` остаётся прежней — меняется только то,
куда уходят помеченные пакеты: TUN `vless0` вместо `awg0`.

1. Движок (один раз):

```bash
sudo packaging/install.sh vless      # скачает sing-box в /opt/sing-box
```

2. В панели два независимых источника, верхняя строка
   **Smart VPN: Amnezia Premium | XRAY**, правее — общие разделы ТСПУ,
   Безнадёжные и Журнал Smart VPN. Диагностика и кнопка «Обновить» —
   в главном меню вкладок:
   - **Amnezia Premium** — страны из подписки Premium (Серверы) и ключ
     подписки. Выбор страны поднимает AWG-туннель; если сейчас активен
     VLESS-транспорт (XRAY), панель сама вернёт AmneziaWG.
   - **XRAY** — отдельный список из подписки: вставить URL
     подписки в формате xray-list (JSON-массив конфигов), панель сохранит
     его и покажет все серверы (tcp/grpc/ws; `xhttp` sing-box не
     поддерживает). Переключение — кликом по серверу; там же кнопка
     «Обновить список», импорт одной `vless://` ссылки и возврат на
     AmneziaWG.
     В плитках серверов показывается TCP-пинг (задержка соединения до
     `server:port`, не ICMP): панель обновляет его в фоне раз в 5 минут
     по 2 соединения за раз — без заметной нагрузки на подписку.
     Кнопка «Определить страны» (ручной запуск, 1–3 мин) по очереди
     переключается на каждый сервер и определяет **страну выхода** по
     внешнему IP: у серверов подписки IP-эндпоинт обычно релей в РФ,
    а название в remark — страна выхода. Результат кэшируется в списке.

     Watchdog VLESS проверяет соединение активного сервера раз в минуту
     (фактический HTTP-запрос через socks). После двух сбоев подряд панель
     сама переключается на доступный сервер с наименьшим TCP-пингом
     (до 3 попыток, пауза не чаще 2 минут; переключатель — в XRAY-вкладке).

Перед переключением скрипт поднимает sing-box и **проверяет реальный трафик**
через socks `127.0.0.1:10809`; только после успеха останавливает `amneziawg`,
ставит маршрут `default dev vless0` в table 100 и правила LAN↔vless0 в
основной FORWARD. При неудаче прежний транспорт продолжает работать.

Из консоли:

```bash
sudo vless-switch.sh link 'vless://uuid@host:443?...'   # по ссылке
sudo vless-switch.sh file /path/to/link.txt             # ссылка или outbound.json
sudo vless-switch.sh premium kz                          # конфиг страны из подписки
sudo vless-switch.sh sub 'https://…/list.json'           # подписка xray-list
sudo vless-tool.py sub 'https://…/list.json' --list      # что есть в подписке
sudo vless-off.sh                                        # вернуться на AmneziaWG
```

Состояние:

```
/var/lib/amnezia/premium/transport    # awg | vless
/var/lib/amnezia/vless/active         # premium/<cc> или link
/var/lib/amnezia/vless/config.json    # sing-box конфиг (600)
```

В VLESS-режиме `install.sh check` проверяет TUN `vless0`, юнит
`vless-client`, маршрут table 100 и реальный выход через socks.

Одновременная работа AmneziaWG и XRAY (две метки/таблицы, фейловер между
транспортами) — пока не реализована; архитектурный план и порядок работ:
**[DUAL-TRANSPORT-PLAN.md](DUAL-TRANSPORT-PLAN.md)**. Старт — после
восстановления канала Amnezia Premium.

## 7. Установка роутерной части

```bash
sudo packaging/install.sh install
```

Скрипт:

- определит WAN/LAN/шлюз (или возьмите из переменных `WAN_IF=... LAN_IF=...
  WAN_GW=... LAN_NET=...`; `YES=1` — без вопросов);
- сделает снапшот текущих конфигов в `/var/backups/amnezia-split/`;
- положит скрипты, юниты, nft-шаблон и бинарники AWG;
- добавит в `/etc/nftables.conf` `include "/etc/nftables.d/*.nft"`,
  чтобы таблица `awg_split` загружалась при старте, а не только из хука;
- на nft >= 1.0.7 ставит `destroy table inet awg_split` в начало файла —
  `reload nftables` не дублирует правила; на старом nft — предупреждение;
- настроит DNS-цепочку **DoT** (`dnsmasq → systemd-resolved → TLS:853`);
- добавит `IPSET_HOOK` в zapret2 (endpoint и Telegram вне дурения);
- поставит `zapret2-excludes.sh` в `ExecStartPost`, потому что в nft-бэкенде
  `IPSET_HOOK` не вызывается, если сет `nozapret` уже существует,
  и наполнит его исключения заново после каждого старта zapret2;
- подготовит каталог состояния серверов `/var/lib/amnezia/premium`;
- включит таймеры `vpn-smart.timer` (детектор TSPU, цикл 30 с).

Итоговая проверка:

```bash
sudo packaging/install.sh check     # ожидаем PASS=19 FAIL=0
sudo packaging/install.sh status
```

**Важно про firewall.** `install.sh` разрешает транзит `LAN → awg0` не только
в своей таблице, но и в **основной** цепочке FORWARD (`ip filter`/`inet filter`):
accept в отдельной base-цепочке не финален, и политика `drop` в основной
FORWARD убивает пакет до postrouting — тогда NAT не срабатывает, хотя
маршрутизация уже выбрала туннель. Правила живут только в runtime:
установщик добавляет их сразу, `awg-hook` — при каждом подъёме туннеля, а
drop-in `nftables.service` (`/etc/systemd/system/nftables.service.d/30-awg-forward.conf`)
— после загрузки и `restart nftables`. При `systemctl reload` `ExecStartPost`
не вызывается, поэтому в drop-in подменён и `ExecReload`:
`/usr/local/sbin/reload-nftables.sh` применяет конфиг и сразу возвращает
правила. Ручной `nft -f /etc/nftables.conf` в обход systemd — после него
запустите `ensure-main-forward.sh`. `/etc/nftables.conf` установщик не
правит (кроме `include "/etc/nftables.d/*.nft"`). Если у вас свой firewall
за пределами `/etc/nftables.conf`, выполните вручную:

```bash
sudo ensure-main-forward.sh <LAN_IF>
```

## 8. Проверка работы

```bash
# туннель жив?
awg show awg0 latest-handshakes
curl -s -o /dev/null -w '%{http_code}\n' --interface awg0 https://www.telegram.org/

# что сейчас в VPN (TSPU-блоки)
ls /run/amnezia-smart/routed/
nft list set inet awg_split dst_vpn

# журнал детектора
journalctl -t smart-vpn -f
```

С клиента в LAN: `https://myip.ru` должен показывать **реальный** IP
(всё доступное идёт напрямую), а заблокированные по IP ресурсы —
работать через туннель.

## 9. Обновление

```bash
git pull
sudo packaging/install.sh install      # роутерная часть, идемпотентно
sudo packaging/scripts/install-panel.sh --yes   # пересборка панели
```

Панель собирается с `--network host`: на части стендов DNS внутри
build-контейнера не работает, и `pip install` падает. Переопределить:
`--build-network bridge` или `BUILD_NETWORK=` (пусто — без `--network`).

## 10. Удаление

```bash
sudo packaging/install.sh uninstall            # полное удаление
sudo packaging/install.sh uninstall --keep-dns # оставить DoT-DNS
```

Ключи и конфиги туннеля **и состояние Amnezia Premium** переносятся в
`/var/backups/amnezia-split/` (не удаляются автоматически): ключ подписки
`vpn://`, слоты, `last-good.conf`. DNS возвращается к доустановочному
состоянию по снапшоту.

Панель снимается отдельно — `uninstall` её не трогает:

```bash
cd /opt/smart-dpi-vpn && sudo docker compose down
```

## 11. Если что-то не так

| Симптом | Что проверить |
|---|---|
| `check` падает на `handshake` | `journalctl -u amneziawg -n 50`; порт/ключи в `servers/<cc>.conf` |
| туннель поднят, но сайты не идут | `awg show awg0 transfer`; firewall/NAT: `nft list table inet awg_split` |
| нет DNS у клиентов | `dig @127.0.0.1 google.com`; `resolvectl status` (+DNSOverTLS) |
| LAN-клиенты не ходят через VPN, masq-счётчик 0 | правило LAN→awg0 в **основной** FORWARD (`ensure-main-forward.sh`) |
| `nozapret` пуст после перезагрузки/reload | в `/etc/nftables.conf` не должно быть `flush ruleset`; установщик добавляет `zapret2` → `After=nftables.service` |
| после `systemctl reload nftables` растут правила `awg_split` | на nft >= 1.0.7 установщик ставит `destroy table` (идемпотентно); на старом nft — `sudo awg-split-reload.sh` |
| после `systemctl restart docker` пропали метки, Telegram пошёл напрямую | Docker пересоздаёт свои цепочки; drop-in `docker.service.d/20-awg-split.conf` возвращает `awg_split` и FORWARD после старта; вручную — `awg-split-reload.sh` + `ensure-main-forward.sh` |
| `nozapret` пуст после рестарта zapret2 | это норма для nft-бэкенда (`create_ipset` c `no-update` выходит, если сет есть) — `zapret2-excludes.sh` в `ExecStartPost` наполняет его сам; проверить: `nft list set inet zapret2 nozapret` |
| панель не открывается | `docker ps`; `docker logs smart-dpi-vpn`; порт в `/opt/smart-dpi-vpn/.env` |
| панель healthy, но с LAN «страница недоступна» | порт не пропущен в `INPUT` при `policy drop`: `ss -lntp \| grep 8090`; `nft list chain ip filter INPUT`; `curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8090/` |
| панель 401 | пароль в `/opt/smart-dpi-vpn/secrets/web_password` |
| zapret2 не дурит | панель → Zapret2 → Пресеты; `blockcheck2.sh`; `journalctl -u zapret2` |
| `zapret2-list-update.service` failed: `domain list download failed`, `curl: (28) Connection timed out` | источник `antizapret.prostovpn.org:8443` не открывается напрямую (через VLESS работает). В панели → Zapret2 → Параметры → «Скрипт загрузки списков» выбрать `get_refilter_domains.sh` (GitHub, доступен напрямую) и запустить `sudo systemctl start zapret2-list-update.service`; проверить: `ls -la /opt/zapret2/ipset/zapret-hosts.txt.gz`, `nft list set inet zapret2 zapret` |
| ночью VPN «умирает» и сам поднимается | норма: TSPU душит долгий UDP-флоу, детектор делает рестарт/ротацию |

## Что делают скрипты

| Скрипт | Назначение |
|---|---|
| `packaging/scripts/preflight.sh` | проверка готовности, ничего не меняет |
| `packaging/scripts/install-deps.sh` | базовые пакеты apt |
| `packaging/scripts/install-amneziawg.sh` | awg/awg-quick/amneziawg-go (бандл/релиз/сборка) |
| `packaging/scripts/install-zapret2.sh` | zapret2 из GitHub/архива + юнит |
| `packaging/scripts/install-docker.sh` | Docker + Compose v2 |
| `packaging/scripts/install-panel.sh` | панель в Docker (build/load, .env, secrets) |
| `packaging/scripts/probe-servers.sh` | ночная проверка: доступность, ping, скорость; автооткат |
| `packaging/scripts/pool-export.sh` / `pool-import.sh` | перенос пула серверов между машинами |
| `packaging/files/vpn-probe.timer` | ежедневное окно обслуживания в 02:00 |
| `packaging/install.sh` | роутерная часть: nft, DNS, туннель, детектор, пул |
