# Установка smart-dpi-vpn на новую машину

> Полная пошаговая инструкция с нуля — от установки Ubuntu Server на мини-ПК
> до готовой панели (WAN по DHCP или PPPoE, LAN DHCP/NAT/firewall):
> **[DEPLOY_DHCP.md](DEPLOY_DHCP.md)**.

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

**Доступ к интернету на машине** — нужен для скачивания пакетов, zapret2,
релизов SmartDNS/sing-box и конфигов стран (при блокировке GitHub — через
socks активного VLESS или заранее скачанные архивы/`--file`). Дальше всё
работает локально.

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

### Обновление AmneziaWG и других компонентов из панели

В панели обновления всех компонентов собраны в окне **«Обновления компонентов»**
(кнопка **`Update`** в шапке): проект, zapret2, **AmneziaWG** (`awg` +
`amneziawg-go`), VLESS (sing-box) и SmartDNS. Для каждого пункта показываются
текущая и доступная версии, кнопка **«Проверить»** (сравнение с GitHub API) и
**«Обновить выбранные»**. Обновление AmneziaWG выполняет host-скрипт
`/usr/local/sbin/awg-update.sh`: качает `ubuntu-22.04-amneziawg-tools.zip`
(сверяет sha256), собирает `amneziawg-go` из исходников нужного тега
(Go 1.25 скачивается при необходимости), делает бэкап бинарников в
`/var/backups/smart-dpi-vpn/awg-bin-*`, перезапускает `amneziawg` и
проверяет handshake; при ошибке — откат. Журнал: `/var/lib/zapret2/awg-update.log`,
состояние заданий — `/var/lib/zapret2/upgrades.json`.

`apt upgrade` эти бинарники не обновляет — они не пакеты.

## 4.6. SmartDNS (DNS-ядро)

DNS-движок панели — статический релиз SmartDNS (`pymumu/smartdns`) в
`/opt/smartdns/smartdns`. Он не ставится из apt; `install.sh install` (§7)
вызывает `packaging/scripts/install-smartdns.sh` автоматически, если
бинарника ещё нет. Отдельно:

```bash
sudo packaging/scripts/install-smartdns.sh                  # пиннутый Release48.5
sudo packaging/scripts/install-smartdns.sh --ref latest     # свежий релиз GitHub
sudo packaging/scripts/install-smartdns.sh --file ./smartdns --sha256 <64 hex>
```

Скрипт скачивает ассет `smartdns-x86_64` с GitHub Releases (сверяет sha256 из
digest GitHub API или `--sha256`; при блокировке — через socks активного
VLESS `127.0.0.1:10809`), атомарно кладёт бинарник в `/opt/smartdns` и пишет
`/opt/smartdns/VERSION`. Активный профиль из реестра DNS применяет
`/usr/local/sbin/dns-config.py` (`/etc/smart-dns/smartdns.conf`,
`smart-dns.service`, 127.0.0.1:5300); `systemd-resolved` переключается на
`127.0.0.1:5300` с `DNSOverTLS=no` — шифрование выполняет SmartDNS, а DNS для
LAN по-прежнему отдаёт `dnsmasq → resolved`. При недоступности SmartDNS
остаётся резервная цепочка `dnsmasq → resolved → DoT:853`.

Протоколы профилей: UDP/TCP/DoT/DoH/DoQ/DoH3. DNSCrypt/ODoH/anonymized relay
не поддерживаются (в импорте `sdns://` помечаются как неподдерживаемые);
проверка и переключение профиля идут через временный SmartDNS с откатом при
ошибке и восстановлением policy routing (`ip rule pref 100 fwmark
0x100/0x100 lookup 100`, `table 100 default dev <TUN>`). Обновление SmartDNS —
в окне «Обновления компонентов» (кнопка `Update` в шапке панели).

> **Только x86_64:** `install-smartdns.sh` ставит ассет `smartdns-x86_64` и на
> другой архитектуре (arm64) завершается ошибкой. В этом случае DNS остаётся
> на резервной цепочке `dnsmasq → resolved → DoT:853` (или нужен свой
> совместимый бинарник SmartDNS и правка скрипта).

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

- определит LAN-адрес (из `/etc/smart-dpi-vpn/split.env`, если уже установлено,
  иначе `192.168.1.1`);
- создаст `/opt/smart-dpi-vpn` с `docker-compose.yml` и `.env`;
- сгенерирует пароль и положит в `secrets/web_password` (0640 root:10001 —
  читает non-root панель, группа 10001);
- соберёт образ из текущих исходников и запустит контейнер;
- дождётся статуса `healthy` и напечатает URL, логин и пароль.

Опции: `--bind IP`, `--port 8090`, `--user admin`, `--password ...`
(12–128 символов), `--tls-cert FILE --tls-key FILE` (HTTPS), `--image-tar файл`
(готовый образ вместо сборки), `--source DIR`, `--dir /opt/smart-dpi-vpn`,
`--yes`.

Если Docker ставился впервые — панель будет доступна на
`http://<LAN-IP>:8090`.

### HTTPS панели

По умолчанию панель слушает HTTP только на LAN-адресе; пароль Basic Auth
передаётся в открытом виде, поэтому для ненадёжной сети включите TLS.
Скрипт установки копирует сертификат и ключ в `/opt/smart-dpi-vpn/certs/`
и прописывает `WEB_TLS_CERT=/certs/server.crt`, `WEB_TLS_KEY=/certs/server.key`
в `.env` (тот же каталог монтируется в контейнер как `/certs:ro`):

```bash
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -subj "/CN=smart-dpi-vpn" \
  -keyout /etc/smart-dpi-vpn.key -out /etc/smart-dpi-vpn.crt
sudo packaging/scripts/install-panel.sh --tls-cert /etc/smart-dpi-vpn.crt \
  --tls-key /etc/smart-dpi-vpn.key
```

После этого панель доступна по `https://<LAN-IP>:8090`, а Docker
healthcheck сам переключается на HTTPS. Альтернатива — reverse-proxy (nginx/Caddy)
с TLS перед HTTP-портом панели. Сертификаты без приватного ключа/пары не
принимаются: `WEB_TLS_CERT` и `WEB_TLS_KEY` задаются только вместе.

### Защита от доступа с WAN

`install-panel.sh` и `install.sh install` создают правило
`/etc/nftables.d/15-sddpi-guard.nft` (таблица `inet sddpi_guard`):
`iifname <WAN_IF> tcp dport <WEB_PORT> drop` в prerouting ДО Docker DNAT —
опубликованный порт панели идёт мимо `INPUT`, поэтому без этого правила он
был бы доступен с WAN-интерфейса даже при `WEB_BIND` на LAN-адресе. WAN_IF
берётся из `/etc/smart-dpi-vpn/split.env` (или default route), порт — из
`/opt/smart-dpi-vpn/.env`. Проверка:

```bash
sudo /usr/local/sbin/panel-guard.sh check   # 0 — правило на месте (или панель не опубликована)
sudo /usr/local/sbin/panel-guard.sh apply   # пересоздать правило (после смены WAN_IF/порта)
sudo /usr/local/sbin/panel-guard.sh remove  # снять правило (например, панель удалена)
```

В `install.sh check` есть пункт «панель закрыта с WAN». `uninstall` роутерной
части правило и скрипт не удаляет — панель остаётся установленной; снимайте
явно через `panel-guard.sh remove`, когда панель снята.

## 6. Серверы VPN (реестр подписок и ссылок)

Amnezia Premium удалена; серверы, источники, их содержимое, настройки VPN и
ручные списки хранятся в SQLite (`/var/lib/zapret2/zapret2.sqlite3`, schema v10),
а файлы в `/var/lib/smart-dpi-vpn/vpn/` материализуются из БД. Подробности —
[STORAGE.md](STORAGE.md).

В 9.8.0 старые пути `/etc/amnezia`, `/var/lib/amnezia`,
`/var/backups/amnezia-split`, `/run/amnezia-smart` были перенесены в
`/etc/smart-dpi-vpn`, `/var/lib/smart-dpi-vpn`, `/var/backups/smart-dpi-vpn`
и `/run/smart-dpi-vpn` и оставлены совместимыми симлинками. В **10.0.0**
(этап 2) установщик (`retire-legacy-paths.sh`) удаляет эти симлинки и алиас
`amneziawg -> awg`, а legacy-файлы `state.json` и `hopeless.txt` переносит в
`/var/backups/smart-dpi-vpn/legacy-stage2-*`; старый `state.json.lock`
заменяется на `vpn.lock`. `awg-quick` (бандл, свежая установка и обновление
из панели) переводится на `/etc/smart-dpi-vpn/awg/awg0.conf` скриптом
`patch-awg-quick.sh`.

> **Порядок важен.** Роутерную часть (`/etc/smart-dpi-vpn/split.env`, сервисы)
> ставит [§7](#7-установка-роутерной-части), панель — §5. На новой машине
> сначала выполните §7, затем §5 и действия ниже.

### Как это работает

- **Smart VPN → Серверы**: добавьте подписку `https://…` (JSON xray-list или
  Clash/Mihomo YAML с VLESS/REALITY/WS и Hysteria2), ручную `vless://`-ссылку,
  AmneziaWG `.conf` или загрузите YAML-файл с компьютера; для HWID-подписок
  укажите HWID в панели/при добавлении;
- плитки показывают страну, пинг, ★; «Подключить»/«Отключить» переключают
  активный транспорт: `vless` (sing-box, TUN `vless0`) или `awg`
  (TUN `awg0`); «Отключить» возвращает штатный интернет;
- пропавшие из подписки серверы скрываются 14 дней (★ — бессрочно);
  при обновлении подписки страны, пинг и избранное сохраняются;
- если подписка недоступна напрямую, она скачивается через socks активного
  VLESS; автообновление и автопереключение настраиваются в панели;
- устаревшие каталоги Amnezia Premium (`/var/lib/smart-dpi-vpn/premium`,
  `/etc/smart-dpi-vpn/premium`) в 10.0.x не используются; если остались от
  очень старых версий — удалите их вручную.

### Состояние

```
/var/lib/zapret2/zapret2.sqlite3        # источник истины: реестр, source contents, настройки, списки
/var/lib/smart-dpi-vpn/vpn/settings.json      # материализованные настройки VPN-блока (0640, группа 10001)
/var/lib/smart-dpi-vpn/vpn/manual-domains.txt # материализованные ручные домены (0640)
/var/lib/smart-dpi-vpn/vpn/manual-ips.txt     # материализованные ручные IP (0640)
/var/lib/smart-dpi-vpn/vpn/subscriptions/     # материализованные YAML из vpn_source_contents (0640)
/var/lib/smart-dpi-vpn/vpn/awg/               # материализованные AWG-конфиги (0640)
/var/lib/smart-dpi-vpn/vpn/transport          # awg | vless (0640)
/var/lib/smart-dpi-vpn/vless/config.json      # sing-box конфиг (0640, группа 10001)
```

Удалённый вручную сервер из подписки не возвращается при обновлении, пока
присутствует в её ответе; если подписка его убрала (или удалён сам источник) —
tombstone снимается, и при повторном появлении сервер добавится как новый.

### Проверка

Выполняется после §7: `install.sh check` требует `split.env`, `awg0` и
наборы `awg_split`.

```bash
sudo packaging/install.sh check      # нужен FAIL=0 (VLESS: PASS=22, AWG: PASS=25)
sudo packaging/install.sh status
journalctl -u retry-relay -n 20
journalctl -u vpn-core -n 20
journalctl -u smart-dns -n 20
```

## 6.5. VLESS-транспорт (альтернатива AmneziaWG)

Когда AmneziaWG недоступен или нужен альтернативный транспорт, туннель
можно поднять через VLESS/REALITY/WS или Hysteria2 (sing-box).
Маркировка `dst_vpn`/`tg_always` остаётся прежней — меняется только то,
куда уходят помеченные пакеты: TUN `vless0` вместо `awg0`.

1. Движок (один раз):

```bash
sudo packaging/install.sh vless      # скачает sing-box в /opt/sing-box
```

2. В панели раздел **Smart VPN → Серверы**: подписки (`https://`/загруженный
   `file://` YAML), ручные `vless://`-ссылки, AmneziaWG `.conf`, плитки с
   фильтром и поиском. Диагностика (ТСПУ, Безнадёжные, Журнал Smart VPN) —
   в общих разделах. Подключение и переключение — кнопками на плитках:
   - **Подключить** поднимает выбранный транспорт (VLESS/REALITY/WS/Hysteria2
     через sing-box либо AmneziaWG) и проверяет реальный трафик; при неудаче
     прежний транспорт продолжает работать.
   - В плитках показывается TCP-пинг (`server:port`, не ICMP): панель
     обновляет его в фоне раз в 5 минут, без заметной нагрузки на подписку.
   - «Страна не определена» на плитке запускает GeoIP конкретного host и
     обновляет только эту запись.
   - Watchdog VLESS проверяет фактический HTTP-запрос через socks и после
     сбоев подряд переключает на доступный сервер с наименьшим пингом
     (настраивается в разделе «Настройки VPN»).

Перед переключением скрипт поднимает sing-box и **проверяет реальный трафик**
через socks `127.0.0.1:10809`; только после успеха останавливает `amneziawg`,
ставит маршрут `default dev vless0` в table 100 и правила LAN↔vless0 в
основной FORWARD. При неудаче прежний транспорт продолжает работать.

Из консоли:

```bash
sudo vless-switch.sh link 'vless://uuid@host:443?...'   # по ссылке
sudo vless-switch.sh file /path/to/link.txt             # ссылка или outbound.json
sudo vless-switch.sh sub 'https://…/list.json'           # подписка xray-list/Clash
sudo vless-tool.py sub 'https://…/list.json' --list      # что есть в подписке
sudo vless-off.sh                                        # вернуться на AmneziaWG
```

Состояние:

```
/var/lib/smart-dpi-vpn/vpn/transport        # awg | vless
/var/lib/smart-dpi-vpn/vless/active         # id активного сервера/режима
/var/lib/smart-dpi-vpn/vless/config.json    # sing-box конфиг (0640, группа 10001)
```

В VLESS-режиме `install.sh check` проверяет TUN `vless0`, юнит
`vless-client`, маршрут table 100 и реальный выход через socks.

Одновременная работа AmneziaWG и VLESS (две метки/таблицы, фейловер между
транспортами) — пока не реализована; архитектурный план и порядок работ:
**[DUAL-TRANSPORT-PLAN.md](DUAL-TRANSPORT-PLAN.md)**.

## 7. Установка роутерной части

```bash
sudo packaging/install.sh install
```

Скрипт:

- определит WAN/LAN/шлюз (или возьмите из переменных `WAN_IF=... LAN_IF=...
  WAN_GW=... LAN_NET=...`; `YES=1` — без вопросов);
- сделает снапшот текущих конфигов в `/var/backups/smart-dpi-vpn/`;
- положит скрипты, юниты, nft-шаблон и бинарники AWG;
- добавит в `/etc/nftables.conf` `include "/etc/nftables.d/*.nft"`,
  чтобы таблица `awg_split` загружалась при старте, а не только из хука;
- на nft >= 1.0.7 ставит `destroy table inet awg_split` в начало файла —
  `reload nftables` не дублирует правила; на старом nft — предупреждение;
- настроит DNS-цепочку `dnsmasq → systemd-resolved → SmartDNS` (резерв без
  SmartDNS — `resolved → DoT:853`): поставит SmartDNS (`/opt/smartdns`,
  Release48.5), создаст `smart-dns.service`, конфиг
  `/etc/smart-dns/smartdns.conf` из активного профиля реестра DNS, переключит
  resolved на `127.0.0.1:5300` (`DNSOverTLS=no`) и проверит policy routing;
- добавит `IPSET_HOOK` в zapret2 (endpoint и Telegram вне дурения);
- поставит `zapret2-excludes.sh` в `ExecStartPost`, потому что в nft-бэкенде
  `IPSET_HOOK` не вызывается, если сет `nozapret` уже существует,
  и наполнит его исключения заново после каждого старта zapret2;
- подготовит каталоги состояния `/var/lib/smart-dpi-vpn/vpn` и
  `/var/lib/smart-dpi-vpn/vless`;
- включит `vpn-core.timer` (цикл 10 с), `retry-relay`,
  `retry-relay-watchdog.timer` и `smart-dns`.

Итоговая проверка:

```bash
sudo packaging/install.sh check     # нужен FAIL=0 (VLESS: PASS=22, AWG: PASS=25)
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
cat /var/lib/smart-dpi-vpn/vpn/domains.txt
nft list set inet awg_split dst_vpn

# журнал relay и ядра
journalctl -u retry-relay -f
journalctl -u vpn-core -n 50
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

Для сборки в сетях с фильтрацией `install-panel.sh` пробрасывает в
`docker build` переменные `PIP_INDEX_URL`, `PIP_EXTRA_INDEX_URL`,
`PIP_TRUSTED_HOST`, `APT_MIRROR` (зеркало Debian) и `HTTP(S)_PROXY`/`NO_PROXY`.
`ARG APP_REVISION` объявлен после `pip install`, поэтому обновление кода без
изменения `requirements.txt` пересобирает образ из кэша apt/pip без сети.

При обновлении из панели окружение вызывающего процесса не передаётся через
`systemd-run`, поэтому те же переменные берутся из root-only файла
`/etc/default/smart-dpi-update` (шаблон ставит `install.sh`, права 0600;
переопределить путь можно через `UPDATE_PROJECT_ENV`). Это shell-совместимый
файл вида `KEY=value`, например (значения — условные):

```sh
PIP_INDEX_URL=https://pypi.example/simple
PIP_TRUSTED_HOST=pypi.example
APT_MIRROR=https://deb.example/debian
HTTPS_PROXY=http://127.0.0.1:3128
HTTP_PROXY=http://127.0.0.1:3128
NO_PROXY=localhost,127.0.0.1
# UPDATE_PROJECT_SOCKS=127.0.0.1:10809
```

Файл читается перед `install-panel.sh` и экспортируется для `docker build` —
работает и при запуске обновления из панели.

Полностью офлайн-обновление: собрать образ на машине с сетью
(`scripts/build-image.ps1`/локальный `docker build`), залить tar на роутер и
положить туда же архив исходников. Затем:

```bash
sudo update-project.sh --sha <sha> \
  --source-tar /root/smart-dpi-vpn-src.tar.gz \
  --image-tar /root/smart-dpi-panel.tar
```

`--source-tar` — локальный tar формата GitHub-архива (один каталог верхнего
уровня); тогда GitHub не нужен даже для исходников. `--skip-panel` обновляет
только роутерную часть.

Офлайн-бандл `install-router.sh` (собирается `build-image.sh/.ps1`) ставит
панель (non-root UID/GID 10001) и host-agent; `panel-permissions.sh` входит
в бандл и настраивает права на `/var/lib/zapret2`, состояние Smart VPN,
`/etc/smart-dpi-vpn`, `/opt/zapret2`, бэкапы, `.env`/`secrets` и сокет
агента. `retire-legacy-paths.sh` также входит в бандл и вызывается только
если роутерная часть уже 10.x (`/usr/local/sbin/vpn-core.py` использует
`vpn.lock`). На машине со старым host-слоем менее 10.x legacy-симлинки не
удаляются: сначала обновите роутерную часть через `install.sh` или
`update-project.sh`.

## 10. Удаление

```bash
sudo packaging/install.sh uninstall            # полное удаление
sudo packaging/install.sh uninstall --keep-dns # флаг оставлен для совместимости
```

Ключи, конфиги туннеля и состояние VLESS/старых Premium-файлов переносятся
в `/var/backups/smart-dpi-vpn/` (`vless.*`, `premium.*`, `amneziawg.keys.*`,
не удаляются автоматически). Реестр серверов `/var/lib/smart-dpi-vpn/vpn/`
остаётся на месте. SmartDNS при удалении снимается (юнит `smart-dns.service`
и `/etc/smart-dns`), поэтому DNS всегда возвращается к доустановочному
состоянию по снапшоту; `--keep-dns` сейчас этот возврат не отключает
(бинарник `/opt/smartdns` при необходимости удалите вручную).

Панель снимается отдельно — `uninstall` её не трогает:

```bash
cd /opt/smart-dpi-vpn && sudo docker compose down
```

## 11. Если что-то не так

| Симптом | Что проверить |
|---|---|
| `check` падает на `handshake` | `awg show awg0`; `journalctl -u amneziawg -n 50`; активный AWG-конфиг в панели → Серверы |
| туннель поднят, но сайты не идут | `awg show awg0 transfer`; firewall/NAT: `nft list table inet awg_split` |
| нет DNS у клиентов | `dig @127.0.0.1 google.com`; `dig @127.0.0.1 -p 5300 example.com`; `systemctl status smart-dns`; `resolvectl status` (DNS `127.0.0.1:5300`, `DNSOverTLS=no`) |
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
| `packaging/scripts/retire-legacy-paths.sh` | этап 2: удалить legacy-симлинки, убрать старые файлы в бэкап |
| `packaging/scripts/install-deps.sh` | базовые пакеты apt |
| `packaging/scripts/install-amneziawg.sh` | awg/awg-quick/amneziawg-go (бандл/релиз/сборка) |
| `packaging/scripts/install-zapret2.sh` | zapret2 из GitHub/архива + юнит |
| `packaging/scripts/install-docker.sh` | Docker + Compose v2 |
| `packaging/scripts/install-panel.sh` | панель в Docker (build/load, .env, secrets) |
| `packaging/scripts/panel-permissions.sh` | права для non-root панели (UID/GID 10001), вызывается install/update |
| `packaging/scripts/install-vless.sh` | sing-box в `/opt/sing-box` с проверкой sha256 |
| `packaging/scripts/install-smartdns.sh` | статический SmartDNS в `/opt/smartdns` (GitHub Releases, digest sha256, socks-fallback) |
| `packaging/scripts/dns-config.py` | реестр/конфиг/проверка/переключение профилей SmartDNS |
| `packaging/scripts/dns-monitor.py` | DNS-мониторинг резолверов (UDP/53 + DoT, сравнение IP) |
| `packaging/scripts/awg-update.sh` | обновление amneziawg-tools/go с проверкой sha256 |
| `packaging/scripts/vless-switch.sh`, `vless-off.sh`, `vless-tool.py` | ручной выбор VLESS/Hysteria2 и возврат на AWG |
| `packaging/scripts/update-project.sh` | обновление проекта по ветке/коммиту (с retention бэкапов) |
| `packaging/scripts/panel-guard.sh` | блокировка порта панели на WAN-интерфейсе (nftables, `inet sddpi_guard`; `apply/check/remove`) |
| `packaging/scripts/vpn-policy-ctl.sh` | fail-closed/open политика и удержание |
| `packaging/install.sh` | роутерная часть: nft, SmartDNS/DNS, туннель, `vpn-core`, `retry-relay` |
