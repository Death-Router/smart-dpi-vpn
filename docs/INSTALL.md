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

## 6. Пул VPN-серверов (Amnezia Premium)

Панель и туннель умеют работать с пулом стран. Конфиги **не лежат в git**
(там приватные ключи).

1. В приложении Amnezia выберите страну и протокол **AmneziaWG**
   (не xray/vless) и экспортируйте конфиг (backup/`.conf`).
2. Положите файлы в `packaging/servers/<код>.conf`
   (`gl.conf`, `ee.conf`, `md.conf`, …). Код = имя файла без `.conf`.
3. Формат — AmneziaWG 3.x (`[Interface]`/`[Peer]` + `Jc/Jmin/Jmax`,
   `S1-S4`, `H1-H4`, `HeaderProtectionKey`, `I1`, …). Строку `DNS=`
   можно оставить — установщик её уберёт; `Table=off`, `MTU` и
   `PostUp/PostDown` добавятся сами.

Проверить список: `ls packaging/servers/*.conf`.

### Проверка доступности серверов

Пул не переключается «слепо». Каждый сервер имеет память:

```bash
awg-select.sh pool      # таблица: активен / когда был ok / когда падал / состояние
awg-select.sh quality   # последние замеры: ping / джиттер / потери / скорость
awg-select.sh ok [cc]   # отметить живым (делается автоматически)
awg-select.sh fail [cc] # отметить недоступным (делается автоматически)
```

Сервер, упавший **дважды**, считается плохим на час (`BAD_TTL`): ротация
его пропускает и берёт следующий живой. Если плохи все — выбирается тот,
что падал раньше всех. Активный сервер при успешной проверке туннеля
автоматически получает `ok`, поэтому «память» всегда отражает реальность.

После переключения детектор делает **быструю проверку** нового сервера
(до 2 доборов по ~10 с), не дожидаясь 30-секундного цикла.

При смене выхода `awg-hook` (PostUp) сам чистит conntrack-записи на прежний
адрес — во всех направлениях: `--reply-dst` (forwarded-потоки клиентов
LAN/docker), `--orig-src`/`--reply-src` (локальные потоки роутера) и
`--orig-dst` (входящие на старый адрес).

Выход считается сменившимся, если изменился **адрес туннеля или endpoint**
(host:port): у ch/gl/dk адрес общий `100.112.54.248`, но серверы разные, и по
адресу такую смену не поймать. Кеши: `/var/lib/amnezia/awg-address` и
`/var/lib/amnezia/endpoint-full`. Если не изменилось ни то, ни другое
(обычный рестарт или ребут), записи **не трогаются**, клиентские сессии
не рвутся.

**Адрес туннеля у разных стран может совпадать** (`Address` в конфиге):
`100.112.54.248` у gl, ch и стран с `201.8.67.200`, `100.110.223.4` у ee/md,
`100.112.243.158` у dk. Поэтому решение о сбросе принимается по паре
адрес+endpoint, а не только по адресу.

### Отключённые серверы

Если сервер не отвечает (порт UDP молчит даже при верном конфиге), его можно
убрать из пула, не удаляя конфиг:

```bash
awg-select.sh disabled      # список отключённых и их endpoint'ы
sudo awg-select.sh disable fi   # убрать из пула (кроме активного)
sudo awg-select.sh enable fi    # вернуть в пул
sudo awg-select.sh fi           # переключиться и проверить
```

Конфиги лежат в `/etc/amnezia/amneziawg/servers-disabled/` (chmod 600).
Проверять их стоит после смены страны в приложении Amnezia: порты и адреса
могут «ожить» при свежем экспорте. Пример из практики: 09.12.2026 не
отвечали `eg`, `dk`, `fi`, `no`, `se` — все на входном `201.8.67.200`.
После свежих экспортов (плоские `.conf`, новый вход `37.235.244.17`)
`dk` и `no` ожили с первого раза и вернулись в пул; `eg`, `fi`, `se`
остались отключёнными. Вывод: не удаляйте конфиги — перепроверяйте их
после обновления в приложении.

### Автообновление конфигов Amnezia Premium

`.backup` из приложения содержит `last_config` последнего подключения: страны,
к которым давно не подключались, несут уже отозванные peer'ы (UDP уходит,
сервер молчит). Вместо ручного «подключиться → экспортировать» конфиг можно
перевыпустить через gateway API — `tools/premium-fetch/`.

```bash
# на роутере, один раз
install -m 755 tools/premium-fetch/premium_fetch.py   /usr/local/sbin/premium_fetch.py
install -m 755 tools/premium-fetch/premium-refresh.sh /usr/local/sbin/premium-refresh.sh
install -d -m 700 /etc/amnezia/premium
# activation.key — строка api_config.vpn_key из любого backup
install -m 600 activation.key /etc/amnezia/premium/activation.key
# slots — «страна installation_uuid» из вывода account
premium_fetch.py account
```

`premium-refresh.timer` раз в сутки обновляет конфиги из `slots`: получает
свежий peer, проверяет handshake на временном `awgtest` и только потом
обновляет `servers/<cc>.conf`. Активный сервер пропускается — его peer нельзя
перевыпускать на ходу. Лимит устройств (`max_device_count`, обычно 7) общий с
телефоном/ПК: новая страна занимает слот, старый можно отозвать
(`premium_fetch.py revoke --uuid … --country … --yes`) или переиспользовать
(`fetch --slot`).

Подробности и ограничения — `tools/premium-fetch/README.md`.

### Окно обслуживания: доступность + ping + скорость

Всё делает один скрипт — с автоматическим откатом. Ночью он проверяет
каждый сервер пула и каждый отключённый сервер по трём пунктам:

1. **доступность** — handshake + реальный HTTPS через туннель;
2. **отзывчивость** — TCP RTT рукопожатия через туннель по 5 замерам
   (ближе к реальному HTTP); если TCP недоступен — ICMP-ping. Пишутся
   среднее, джиттер и потери;
3. **скорость** — скачивание 10 МБ (Cloudflare speed, fallback OVH)
   и отдача 2 МБ через туннель, результат в Мбит/с (↓/↑).

```bash
sudo packaging/scripts/probe-servers.sh --dry-run      # только план
sudo packaging/scripts/probe-servers.sh                # пул + disabled
sudo packaging/scripts/probe-servers.sh --quality-only # только замеры пула
sudo packaging/scripts/probe-servers.sh --no-speed     # без скачивания
sudo packaging/scripts/probe-servers.sh fi no          # только эти
sudo packaging/scripts/probe-servers.sh --timeout 40   # ждать дольше
```

Что происходит: сервер включается (если был в `servers-disabled`),
туннель переключается на него, скрипт ждёт handshake и **реальный выход**
через туннель (HTTPS), затем замеряет ping и скорость и в любом случае
возвращается на исходный рабочий сервер. Ожившие остаются в пуле,
неответившие отключённые — обратно в disabled; сервер пула при сбое
помечается `fail`, но не удаляется. Длительность: ~20–40 с на живой
сервер; туннель (Telegram, TSPU-блоки) в это время недоступен, остальной
интернет не затрагивается.

Результаты лежат в `/var/lib/amnezia/metrics/<cc>` и показываются:

- в панели — строка **Качество** и метки в списке стран
  (`23 мс · ↓87 / ↑12 Мбит/с`); недоступные серверы — **красным** с пометкой
  «down», живые — зелёным (учитываются и ночной замер, и память детектора
  `fail`/`failcount`).
- в консоли — `sudo awg-select.sh quality`.

```bash
cat /var/lib/amnezia/metrics/ee
sudo /usr/local/sbin/awg-select.sh quality
```

Если сервер не ответил, в метриках остаётся `alive=0` — панель покажет
«последняя проверка: нет ответа», а старые значения ping/скорости не
выдаются за свежие.

**Автоматическое окно:** `vpn-probe.timer` запускает проверку каждый день
в **02:00 по местному времени роутера** (на нашем — Europe/Moscow).
`Persistent=true` — если машина была выключена, проверка выполнится при
первой загрузке. На время проверки `vpn-smart` ждёт (общий flock), чтобы
не переключать серверы параллельно.

```bash
systemctl list-timers vpn-probe.timer     # когда следующий запуск
systemctl start vpn-probe.service         # запустить вне расписания
systemctl disable --now vpn-probe.timer   # выключить окно
journalctl -u vpn-probe.service -n 50     # результаты
```

## 6.5. Перенос пула на другую машину

Пул (конфиги стран + отключённые + память) переносится архивом:

```bash
# на старой машине
sudo pool-export.sh /root/awg-pool.tgz --with-state
# → печатает размер, sha256 и команду для scp

# передача (только по SSH/scp, архив содержит приватные ключи!)
scp -i <ключ> /root/awg-pool.tgz root@НОВАЯ_МАШИНА:/root/

# на новой машине (после установки проекта)
sudo pool-import.sh /root/awg-pool.tgz --activate
```

Что делает импорт: распаковывает `servers/` и `servers-disabled/` в
`/etc/amnezia/amneziawg/`, выставляет владельца root и права 600/700,
восстанавливает состояние (активный сервер, память ok/fail), затем с
`--activate` поднимает туннель на активном сервере и проверяет handshake.
Старый пул, если был, сохраняется в `servers.bak.<дата>`.

Альтернатива без скриптов: положить `.conf` в `packaging/servers/` на
новой машине и выполнить `sudo packaging/install.sh install`.

**Важно:** один и тот же конфиг (ключ) нельзя одновременно использовать
на двух машинах — сервер увидит один публичный ключ с двух адресов и
переключит «роуминг», сломав соединение. Если обе машины должны работать
одновременно, экспортируйте в приложении Amnezia отдельный конфиг для
каждого устройства.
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
- развернёт пул серверов и поднимет активный туннель;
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

Ключи и конфиги туннеля переносятся в `/var/backups/amnezia-split/`
(не удаляются автоматически). DNS возвращается к доустановочному
состоянию по снапшоту.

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


