# smart-dpi-vpn — выжимка по разработке

Публичная версия рабочей выжимки: архитектура, текущая модель серверов, сеть,
диагностика и уроки. **Все адреса — из документационных диапазонов**
(`192.168.1.0/24`, `203.0.113.0/24`), реальные значения и секреты не приводятся.

- Репозиторий: <https://github.com/Death-Router/smart-dpi-vpn>
- Установка: [INSTALL.md](INSTALL.md)
- **Это историческая выжимка (срез ~19.12.2026, v1.1.0); актуальная версия — 8.x.**
  Актуальное состояние: [`../CURRENT-STATE.md`](../CURRENT-STATE.md); версия и
  правила — [`VERSIONING.md`](VERSIONING.md). Раздел §10 ниже — срез на 1.0.29
  (старый TSPU-детектор, Amnezia Premium 65 стран) — не описывает текущую схему.
  Живой снимок §8 снят с одного из роутеров — цифры и статусы могут отличаться.

---

## 1. Что за проект

`smart-dpi-vpn` — «умный» обход блокировок на Ubuntu-роутере: в туннель уходит
только то, что действительно заблокировано, остальное идёт напрямую через
DPI-обход zapret2. Состоит из четырёх слоёв:

```
LAN-клиенты
   │
   ├─ DNS ── dnsmasq ── systemd-resolved ── DoT (TLS:853)
   │
   ├─ DPI ── zapret2 (nfqws2, nftables) ── обход TLS/QUIC-дурения
   │
   └─ TSPU-блоки ── nft mark 0x100 ── table 100 ── awg0 (AmneziaWG, userspace)
                                                   │
                                             Amnezia Premium
                                             (2 слота + failover)
```

Ключевые принципы:

- **VPN только для заблокированного.** Решение принимает TSPU-детектор по
  conntrack (`SYN_SENT`/`UNREPLIED`), а не по доменным «маякам».
- **Два пути проверки** (прямой и через туннель), гистерезис, TTL,
  «безнадёжные» адреса, `SKIP_SUFFIXES` для CDN.
- **Серверы — как в приложении Amnezia:** один активный конфиг, страны
  выбираются в панели; пула и ночных замеров больше нет.
- **Секреты не в git:** ключ подписки и `awg0.conf` лежат только на роутере.

---

## 2. Архитектура

### 2.1. Сплит-туннель

```
LAN (enp3s0) ──► nftables awg_split: mark |= 0x100
                 └─► ip rule 100: fwmark 0x100/0x100 → table 100
                        table 100: default dev awg0
                                   endpoint/32 via WAN (без петли)
awg0 ──► LAN: в основной FORWARD должны быть явные accept-правила
```

Важная деталь: `accept` в базовой цепочке `forward_accept` (priority
`filter -5`) **не финальный** — пакет доходит до `ip filter FORWARD`
(policy drop) и умирает. Симптом: handshake есть, `masq` не растёт, клиенты
не работают. Лечится runtime-правилами `LAN→awg0` в основной FORWARD
(`ensure-main-forward.sh`).

### 2.2. Маршрутизация и NAT

- `ip rule pref 100 fwmark 0x100/0x100 table 100`;
- table 100: `default dev awg0` + `/32` endpoint через WAN;
- NAT/masquerade для LAN → `awg0`, MSS-clamp;
- метка ставится в `prerouting`/`output`, поэтому forwarded-трафик идёт в
  туннель, а локальный трафик роутера — по `main` (это норма, не баг).

### 2.3. DNS

`dnsmasq → systemd-resolved → DoT (TLS:853)`; клиенты LAN получают DNS =
адрес роутера. Подробности — в §5.

---

## 3. Серверы Amnezia Premium (историческое, удалено в 7.x)

> **Устарело:** Amnezia Premium и пул стран удалены; серверы теперь ведутся в
> едином реестре панели (`servers.json`/`sources.json`, подписки https/file,
> ручные ссылки, AWG и Clash/Mihomo YAML). Актуальная модель —
> [../CURRENT-STATE.md](../CURRENT-STATE.md) и [INSTALL.md](INSTALL.md) §6.

Модель повторяет приложение Amnezia: один активный конфиг, страна выбирается
в панели.

- **65 стран** из подписки, поиск, плитка, избранное (звёздочка).
- **Два слота** `installation_uuid` — активный и запасной
  (`/var/lib/amnezia/premium/router-slots`, `SLOT_A`/`SLOT_B`/`ACTIVE`).
- **Переключение** (`premium-switch.sh`): конфиг выдаётся в запасной слот,
  проверяется handshake на временном `awgtest`, и только потом ставится в
  `awg0.conf` с перезапуском `amneziawg`. Мёртвая страна не рвёт туннель и
  краснеет в списке.
- **Failover** (`premium-failover.sh`): рестарт → перевыпуск текущей страны →
  избранные → история успешных → `last-good.conf`.
- **Статусы** `ok`/`fail` хранятся в `status-<cc>`; `unknown` — страна ещё не
  проверялась (в UI зелёная точка).
- **Избранные** задают порядок failover; история — append-only, failover
  дедуплицирует.

Состояние:

```
/var/lib/amnezia/premium/router-slots     # слоты и активный
/var/lib/amnezia/premium/active_country
/var/lib/amnezia/premium/favorites
/var/lib/amnezia/premium/history
/var/lib/amnezia/premium/status-<cc>
/var/lib/amnezia/premium/last-good.conf
/etc/amnezia/premium/activation.key       # ключ подписки, 600
```

Первый запуск: взять два **своих** uuid из `premium_fetch.py account` и
записать в `router-slots`; не использовать uuid телефона/другого устройства.
Один конфиг — одна машина.

---

## 4. Компоненты репозитория

| Файл | Назначение |
|---|---|
| `packaging/install.sh` | install / uninstall / check / status / panel; миграция со старого пула |
| `packaging/files/awg-hook.sh` | PostUp/PostDown: маршрут table 100, endpoint мимо туннеля, NAT, MSS, сброс conntrack |
| `packaging/files/vpn-smart.sh` | TSPU-детектор, канарейка, failover |
| `packaging/files/30-awg-split.nft.template` | sets, `forward_accept`, `postrouting_masq` |
| `packaging/scripts/premium-switch.sh` | переключение страны через запасной слот |
| `packaging/scripts/premium-failover.sh` | лестница восстановления |
| `packaging/scripts/ensure-main-forward.sh` | правила `LAN→awg0` в основной FORWARD |
| `packaging/scripts/zapret2-excludes.sh` | независимое наполнение `nozapret` |
| `packaging/scripts/install-panel.sh` | панель в Docker; переиспользует пароль из `auth.json` |
| `tools/premium-fetch/premium_fetch.py` | gateway: `account`, `fetch`, `revoke` (в т.ч. `--native`) |
| `app/servers.py`, `app/premium.py` | API серверов и подписки |
| `app/static/*` | панель: «Серверы», «Amnezia Premium», плитка, статусы |
| `docs/INSTALL.md` | установка и troubleshooting |

Удалено при переходе на серверы: `awg-select`, `probe-servers`,
`pool-export/import`, `vpn-probe.*`, `premium-refresh` и их тесты.

---

## 5. Сеть и DNS: что настраивает проект

> Проект настраивает только то, что нужно сплит-туннелю и DNS. Интерфейсы,
> DHCP и `ip_forward` остаются на хосте.

### 5.1. DNS-цепочка

`packaging/install.sh`:

- `dnsmasq`: `bind-interfaces`, `no-resolv`, `server=127.0.0.53`;
  удаляет `server=1.1.1.1`/`8.8.8.8`;
- `systemd-resolved`: `DNSOverTLS=yes`, stub-listener;
- перезапускает оба сервиса, старые конфиги — в бэкап.

Клиенты: DNS = `192.168.1.1` → `dnsmasq` → `127.0.0.53` → DoT:853.

### 5.2. nftables и FORWARD

- шаблон `30-awg-split.nft` — таблица `inet awg_split`;
- `install.sh` добавляет `include "/etc/nftables.d/*.nft"` и
  `destroy table` для идемпотентного reload;
- `ensure-main-forward.sh` — runtime-правила в основной FORWARD;
- drop-in `nftables.service.d/30-awg-forward.conf`:
  `ExecStartPost=ensure-main-forward.sh`, `ExecReload=reload-nftables.sh`;
- drop-in Docker и `awg-split-reload.sh` возвращают метки после
  `docker restart`;
- `zapret2` стартует после `nftables`.

### 5.3. Чего проект **не** настраивает

- LAN/WAN-интерфейсы, адреса и DHCP-сервер (dnsmasq — только DNS);
- `net.ipv4.ip_forward=1` — установщик не выставляет, рассчитывает на
  настроенный роутер;
- upstream-резолверы (`resolved` берёт системные);
- firewall за пределами `/etc/nftables.conf` (кроме `include` и runtime-правил).

### 5.4. Кнопки «перезапустить» в статусе

Это `systemctl restart` соответствующего юнита; они не переконфигурируют сеть.
Для правок `nftables.conf` использовать **`systemctl reload nftables`**, не
`restart` (см. §8).

---

## 6. Панель и API

- `GET /api/services` — статус служб, кнопки restart;
- `GET /api/split/status` — активная страна, endpoint, трафик, TSPU;
- `GET /api/servers` — список стран: `name` (рус.), `code`, `status`,
  `favorite`, `active`;
- `POST /api/servers/connect` — переключение страны;
- `POST /api/servers/favorite` — избранное;
- `GET /api/premium/status`, `POST /api/premium/key` — подписка и ключ;
- `GET /api/awg/versions` — версии `awg`/`amneziawg-go` (в шапке).

Страны и версии — по-русски и по алфавиту; статусы стран: зелёная точка
(`ok`/`unknown`), красная — `fail`.

---

## 7. Диагностика

`packaging/install.sh check` — 19 проверок, в том числе:

```
таблица 100            ip route show table 100 | grep "default dev awg0"
fwmark-правило         ip rule show | grep "fwmark 0x100"
nft set dst_vpn        nft list set inet awg_split dst_vpn
FORWARD LAN->awg0      nft list chain inet awg_split forward_accept | grep awg0
NAT в туннель          nft list chain inet awg_split postrouting_masq | grep masquerade
DoT у resolved         resolvectl status | grep +DNSOverTLS
DNS через dnsmasq      dig @127.0.0.1 google.com
premium: 2 слота       слоты созданы, ключ есть
нет прямых потоков Telegram
```

Нет проверки `ip_forward` и `dnsmasq server=127.0.0.53` — при переносе на
новую машину смотреть вручную.

Ещё три диагностические ловушки:

- `/api/health` открыт без авторизации — `200` на нём не доказывает, что
  пароль верный. Для проверки авторизации — защищённый endpoint
  (`/api/version`, `/api/servers`);
- действующий пароль панели — в `/var/lib/zapret2/managed/auth.json`, а не в
  `secrets/web_password`; `install-panel.sh` переиспользует его, но при ручной
  отладке смотреть надо в `auth.json`;
- `premium_fetch.py account` **до** `f13ccc1` сам занимал свободный слот
  (баг `account_info` с `public_key`). Сначала обновление, потом диагностика:
  иначе проверка меняет состояние.

Полезные команды:

```bash
ip rule show; ip route show table 100
nft list table inet awg_split
conntrack -L | grep 149.154 | grep -o 'dst=100\.[0-9.]*' | sort | uniq -c
# ^ показывает только туннельные адреса; для проверки «нет прямых» — форма ниже:
# сколько потоков Telegram идут НЕ через туннель: 0 = прямых нет
conntrack -L | grep -E 'dst=(149\.154\.|91\.108\.)' | grep -vc 'dst=100\.'
journalctl -t premium-switch -n 20
journalctl -t premium-failover -n 20
```

`grep -o 'dst=100…'` видит **только** туннельные адреса: прямой поток в такой
вывод не попадёт, и сумма строк не будет равна числу потоков Telegram.
Критерий «нет прямых» — форма с `grep -vc 'dst=100\.'`; расхождение сумм —
сигнал, что появился прямой поток.

---

## 8. Уроки и грабли

### 8.1. nftables

- `systemctl restart nftables` на Ubuntu делает `flush ruleset` и сносит
  `inet zapret2`; применять только `reload`.
- `delete table` падает на холодной загрузке — весь файл не применяется;
  правильно — `destroy table` (nft ≥ 1.0.7).
- `nft -c` проверяет живой ruleset и обманывает; честная проверка — чистый
  `netns`: `ip netns add t1; ip netns exec t1 nft -f /etc/nftables.conf`.
- `flush ruleset` в `nftables.conf` ломает `nozapret` (см. 8.3).
- `reload` выполняет `nft -f`, но `ExecStartPost` при этом **не** вызывается:
  runtime-правила `LAN↔awg0` пропадают, если их не возвращать через
  `ExecReload` (`reload-nftables.sh`). Свои скрипты без такой обёртки это
  словит.
- `ProtectSystem=full` у `nftables.service` закрывает запись в `/etc`:
  скрипты из `ExecStartPost`/`ExecReload` не могут править
  `/etc/nftables.conf`, попытки пропадают молча. Legacy-очистку держать
  отдельной веткой (`--prune-config`), а не в обычном пути.

### 8.2. conntrack при смене сервера

`Address` у стран разный; после подмены `awg0.conf` старые записи указывают
в никуда. Чистить нужно **четыре** направления:

```bash
conntrack -D --orig-dst  "$OLD"
conntrack -D --orig-src  "$OLD"
conntrack -D --reply-dst "$OLD"
conntrack -D --reply-src "$OLD"
```

`-d` — это только `orig-dst`; клиентские forwarded-потоки живут в
`--reply-dst`. Сброс — в `awg-hook.sh` до пересоздания `awg0`, при смене
адреса **или** endpoint.

### 8.3. `IPSET_HOOK` и `nozapret`

Если сет `nozapret` уже существует, `create_ipset.sh` возвращает 0 и
`IPSET_HOOK` не вызывается → сет пустой. Решение: `zapret2-excludes.sh`
через `nft add element` (идемпотентно, не зависит от внутренностей zapret2),
в `ExecStartPost` сервиса.

### 8.4. Слоты Amnezia Premium

- `account_info` нельзя вызывать со свежим `public_key`: gateway считает это
  новым устройством и **занимает свободный слот**. Инструмент не передаёт
  `public_key` в `account`; старые версии (`< f13ccc1`) это делали — поэтому
  диагностический `account` там сам менял состояние.
- Слоты общие на аккаунт: один конфиг — одна машина; не переиспользовать
  чужие uuid.
- Native-слоты (`country_config`) отзываются отдельным endpoint
  (`revoke_native_config`) — в инструменте это `revoke --native`.

### 8.5. Прочее

- `systemctl is-enabled`, а не только `is-active`.
- Тест должен **падать**, если убрать проверяемый фикс.
- В `Endpoint` может прийти `\r` — срезать при чтении (`tr -d '[]\r\n'`) и
  писать конфиг с `newline="\n"`, иначе journal показывает blob.
- Панель кэширует `account` на 60 с; после смены ключа/слотов —
  `docker restart`.
- `install-panel.sh` переиспользует пароль из `auth.json`, иначе печатает
  неработающий.

### 8.6. `docker build` и DNS

На части стендов build-контейнер не резолвит `deb.debian.org`/pypi
(`Temporary failure resolving`), при том что хост и обычный
`docker run --network bridge` резолвят нормально. Причина не установлена;
обход — `docker build --network host`. В `install-panel.sh` это
`--build-network` с дефолтом `host`.

### 8.7. Общий аккаунт и «мёртвые» страны

- Слотов 7/7; симптом `premium-switch: нет SLOT_A` может означать не ошибку
  кода, а кончившиеся слоты. Перед переключением — `premium_fetch.py account`
  (только после `f13ccc1`), он покажет `devices N/7` и `os_version` слотов.
- «Мёртвая» страна из старого пула не значит «мёртвая» в подписке: критерий —
  `status-<cc>`, а не прошлый опыт. Старый пул — отозванные peer'ы, gateway
  выдаёт свежие.
- **Массовые `fetch` запрещены фактически:** [FAQ Amnezia](https://docs.amnezia.org/ru/faq/)
  прямо предупреждает, что частые запросы к API и проверки доступности могут
  привести к временному ограничению функций/аккаунта. Один запрос — пауза —
  проверка handshake.
- **Слоты чистить через личный кабинет** `https://cp.amnezia.org/ru` (вход по
  `vpn://`), а не API: `revoke` — тоже лишний запрос к gateway.

---

## 9. Процесс разработки

- Ветка `main`, CI: `ruff` + `pytest` + shell-тесты; PR не обязателен, но
  каждый коммит проверяется.
- Приватный мост с внешней моделью — отдельный issue-трекер; в переписку
  попадают только вывод команд и логи, **без** ключей, `awg0.conf`, паролей
  и uuid слотов.
- Перед установкой/обновлением — `install.sh check`; после — снова.
- Любое утверждение о поведении скрипта или сервиса — сначала команда, потом
  текст. Для журнала: `journalctl -o json` отдаёт `MESSAGE` **списком байт**,
  если строка не безопасна (`[100B blob data]`) — только так видны
  управляющие символы (например, `\r` в `Endpoint`).
- `grep -vc` при нуле совпадений возвращает код 1. Внутри `$( )` и в левой
  части пайплайна это безопасно, а последней командой под `set -e` — ломает
  скрипт. Для проверок превращать ответ в значение:
  `[ "$(... | grep -vc X)" -eq 0 ]` или `[ -z "$(... | grep -v X)" ]`.

---

## 10. Состояние

```
панель:      1.0.29
серверы:     65 стран, 2 слота, активная страна в панели
второй стенд: PASS=19, панель 1.0.29, переключения fr → de → ch (B→A→B)
check:       PASS=19 FAIL=0
CI:          зелёный
открытых вопросов: нет
```

**Пула нет ни у кого из участников:** старые `servers/*.conf` сняты, на диске
остаётся только архив (`legacy-pool.tgz`) на случай отката; навигация и
детектор на него не смотрят.

Документ не содержит реальных адресов, ключей, конфигов и идентификаторов
устройств. При обновлении архитектуры правьте его вместе с `INSTALL.md`.

---

## 11. Второй стенд (обезличенно)

Адреса — документационные: эталон `192.168.1.0/24`, второй стенд
`192.168.2.0/24`. Реальные значения и uuid в общий документ не попадают.

### 11.1. Отличия от эталона

- WAN с маской `/29` (у эталона `/24` за домашним шлюзом) — влияет на
  сценарии NAT/маршрутов, но не на логику сплита;
- на стенде живёт ещё один контейнер на `:80` со своей bridge-сетью; Docker
  использует `Firewall Backend: iptables` поверх nft-таблиц
  (`ip filter`/`ip nat` помечены «managed by iptables-nft») — отсюда
  инциденты с пересозданием цепочек;
- панель на нестандартном порту и `policy drop` в INPUT — порт панели
  добавляется в основную цепочку явно (см. §8.1 и `INSTALL.md`).

### 11.2. Что проверено на втором стенде

```
check:            PASS=19 FAIL=0, включая «premium: 2 слота»
панель:           1.0.29, 65 стран
переключения:     fr → de → ch, ACTIVE B→A→B, каждый раз запасной слот,
                  handshake до подмены
отказ страны:     (а) 422 «нет воркера» — exit 3, туннель цел;
                  (б) handshake нет — exit 4, awgtest погашен
conntrack:        Address меняется на каждом переключении, flush по адресу
                  и по endpoint
journal:          после ba189bb строка flush приходит текстом, blob нет
```

### 11.3. Исторический пул

До перехода на подписку на стенде лежал пул из 11 конфигов (`servers/`),
частично из чужого экспорта, часть записей — отозванные peer'ы. После
миграции пул удалён в архив (`legacy-pool.tgz`), каталоги сняты. Это
подтверждает §10: пула нет ни у кого, только архив.
