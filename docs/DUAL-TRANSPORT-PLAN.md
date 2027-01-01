# План: одновременная работа AmneziaWG и XRAY (VLESS)

> **Исторический план (не актуален).** Пути `app/main.py`/`app/static/app.js`,
> упоминания Amnezia Premium ниже устарели: сейчас HTTP-роутер XRAY —
> `app/routers/xray.py`, фронтенд — `app/static/js/*.js`, актуальное состояние —
> [CURRENT-STATE-7.md](CURRENT-STATE-7.md).

**Статус:** отложено до восстановления канала Amnezia Premium (AWG-серверы не
отвечают, с 2026-12-13). Документ фиксирует архитектуру и порядок работ,
чтобы не проектировать заново.

## 1. Цель

Держать **оба транспорта поднятыми одновременно** и осмысленно распределять
трафик между ними:

- AmneziaWG (`awg0`) — для своей группы доменов/подсетей;
- XRAY-VLESS (sing-box, TUN `vless0`) — для другой группы;
- независимые health-check обоих;
- автоматический фейловер: упал один транспорт → его группа трафика уходит
  на второй (и возвращается автоматически, когда первый оживёт);
- в панели видно состояние обоих, можно включать/выключать каждый и выбирать
  основной источник.

Сейчас реализован режим «один активный транспорт» (`transport=awg|vless`):
`vless-switch` останавливает `amneziawg`, выбор страны в Amnezia делает
`vless-off`, маршрут `table 100` один.

## 2. Что именно мешает сегодня (факты по коду)

| Место | Текущее поведение |
|---|---|
| `packaging/files/30-awg-split.nft.template` | `tg_always` и `dst_vpn` ставят `mark 0x100` в `prerouting_mark`/`output_mark`; одна метка на всё |
| `packaging/files/awg-hook.sh` | table 100: `default dev awg0`, endpoint-маршрут; `ip rule pref 100 fwmark 0x100 lookup 100` |
| `packaging/scripts/vless-switch.sh` | `ip route replace default dev vless0 table 100`, затем `systemctl stop amneziawg`; ставит `transport=vless` |
| `packaging/scripts/vless-off.sh` | останавливает `vless-client`, стартует `amneziawg`, `transport=awg` |
| `app/main.py` `/api/servers/connect` | при `transport=vless` сначала вызывает `vless.off()` |
| `packaging/files/vpn-smart.sh` | `TRANSPORT` один: либо `awg0`-проба `--interface`, либо socks XRAY |
| `packaging/install.sh check` | ветка либо AWG, либо VLESS |

Вывод: компоненты независимы (ядро спокойно держит `awg0` и `vless0`), но
**маркировка и маршрутизация однотранспортные**, поэтому совмещение требует
переделки этого слоя.

## 3. Целевая архитектура

### 3.1 Метки, правила, таблицы

- AWG: `mark 0x100`, `ip rule pref 100 fwmark 0x100/0x100 lookup 100`,
  `table 100`: `default dev awg0` + endpoint AWG через WAN.
- XRAY: `mark 0x200`, `ip rule pref 200 fwmark 0x200/0x200 lookup 200`,
  `table 200`: `default dev vless0` + endpoint XRAY (server:port из
  `outbound.json`) через WAN, чтобы случайно не ушёл в петлю.
- Формула маркировки с сохранением уже выставленных битов:
  `meta mark set meta mark | 0x100` / `| 0x200` (как сейчас для AWG).

### 3.2 nftables: два набора-назначения

Вместо одного `dst_vpn` — разнести по транспорту. Вариант (совместимый):

```
set via_awg      { type ipv4_addr; flags interval; auto-merge; }  # было dst_vpn
set via_xray     { type ipv4_addr; flags interval; auto-merge; }  # новое
set tg_awg       { ... }   # tg_always → AWG по умолчанию
```

Правила в `prerouting_mark` и `output_mark`:

```
ip daddr @via_awg  counter meta mark set meta mark | 0x100
ip daddr @via_xray counter meta mark set meta mark | 0x200
ip daddr @tg_awg   counter meta mark set meta mark | 0x100
```

- TSPU-детектор (`vpn-smart`) по умолчанию кладёт найденный домен/IP в набор
  **основного** транспорта; при фейловере набор переливается в другой.
- Переключение набора между транспортами = перенос элементов между
  `via_awg`/`via_xray` (или смена одного правила), без пересоздания таблиц.
- `forward_accept` для `awg0` уже есть; для `vless0` правила добавляет
  `ensure-main-forward.sh --iface vless0` (runtime, восстанавливать после
  reload nftables — механизм уже реализован).
- NAT: `masquerade` только для `oifname awg0`; для `vless0` NAT не нужен
  (sing-box переотправляет соединения сам, ответы приходят в TUN).

### 3.3 Исправить маркировку OUTPUT (попутно)

Сейчас `output_mark` — `filter hook output priority dstnat-5` (`-105`).
Для локально сгенерированных пакетов перемаршрутизация после смены mark
происходит не всегда (reroute — после mangle `-150`). Из-за этого трафик
**самого роутера** в помеченные адреса может не уходить в туннель (LAN-клиенты
работают, т.к. для forward марка ставится до route lookup).

План: перенести обе `*_mark`-цепочки в `type filter hook ... priority mangle`
(`-150`) либо явно в `mangle`-таблицу, и проверить `ip route get <addr> mark
0x100/0x200` и реальный `curl` с роутера.

### 3.4 Здоровье и фейловер

- AWG healthy: handshake < 120 c **и** `curl --interface awg0` на probe.
- XRAY healthy: `curl --socks5-hostname 127.0.0.1:10809` на probe.
- `vpn-smart.sh`:
  - независимые счётчики `awg_fails`/`xray_fails`;
  - при недоступности транспорта его набор переливается в другой
    (`nft` add/delete elements) + cooldown;
  - при восстановлении — возврат набора обратно (по тому же TTL/логике,
    что сейчас для «возврата на прямой канал»);
  - рестарты: `systemctl restart amneziawg` / `vless-client` независимо,
    без взаимного выключения.
- `vless-switch.sh`/`vless-off.sh` перестают глушить `amneziawg`;
  `vless-off` только останавливает sing-box и снимает table 200.
- `install.sh install` не стартует/не останавливает транспорт «взаимоисключающе»,
  а поднимает оба, если оба сконфигурированы (`transport`-файл заменяется на
  два состояния: `awg_enabled`, `xray_enabled` либо `transport=` → `transports=`).

### 3.5 Состояние и API панели

Новый слой поверх `vless`/`xray`-менеджеров:

```
/var/lib/smart-dpi-vpn/transport/awg.enabled     # 0|1
/var/lib/smart-dpi-vpn/transport/xray.enabled    # 0|1
/var/lib/smart-dpi-vpn/transport/primary         # awg|xray
```

API (эскиз):

```
GET  /api/transport/status      # оба: unit, probe, handshake, sets/счётчики
POST /api/transport/awg         # {"enabled": true|false}
POST /api/transport/xray        # {"enabled": true|false}
POST /api/transport/primary     # {"source": "awg"|"xray"}
```

UI: на верхнем уровне Smart VPN две карточки Amnezia / XRAY — в каждой
статус, вкл/выкл, «сделать основным»; распределение наборов (via_awg/via_xray)
на первом этапе — автоматическое (по primary), ручное — позже.

## 4. Провайдерские ограничения (проверить первым делом)

Это блокер, который определяет, что вообще возможно:

1. После починки AWG: получить AWG на `SLOT_A` и VLESS Premium на `SLOT_B`,
   проверить, **не инвалидируют ли они друг друга** (перевыпуск конфига слота
   при fetch другого протокола).
2. Если оба живут одновременно → реализуем полный сценарий (п.3).
3. Если нет (слот хранит один конфиг) → остаётся «один AMNEZIA-транспорт +
   XRAY-подписка одновременно»; это всё равно даёт пару AWG↔XRAY, которая
   и нужна.
4. Проверить лимит устройств (7) и расход слотов; заранее решить, какие слоты
   закреплены за роутером.

## 5. Тестовый план (до починки канала — локально)

1. **Локальный XRAY-сервер** уже проверялся: xray-core + REALITY на
   `127.0.0.1:8443`, sing-box-клиент, socks/tun — рабочий стенд.
2. **Локальный AWG-сервер**: поднять `amneziawg-go`-интерфейс на loopback
   (свой ключ/peer), клиент `awg0` с `Endpoint = 127.0.0.1:<port>`.
   Так можно проверить dual-routing, фейловер и переключение наборов
   **без провайдера**.
3. Shell-тесты по образцу существующих (фейковые `nft`/`ip`/`systemctl`):
   - маркировка: адрес из `via_awg` → `0x100`, из `via_xray` → `0x200`;
   - фейловер: AWG-проба падает → элементы переехали в `via_xray`;
   - восстановление: AWG поднялся → элементы вернулись;
   - `install.sh check` для dual-режима.
4. Интеграция на роутере с локальными серверами, затем — с реальным XRAY
   и AWG (когда канал оживёт).

## 6. Этапы внедрения (после починки AWG)

| Этап | Содержание | Критерий готовности | Откат |
|---|---|---|---|
| 0 | Ветка `feat/dual-transport`; локальные тестовые AWG/XRAY серверы | оба стенда дают трафик | — |
| 1 | nft dual-mark + table 200 + endpoint-маршрут XRAY; исправление OUTPUT-маркировки | `ip route get mark` и `curl` с роутера и LAN уходят в нужный туннель | вернуть шаблон/юниты из `git` |
| 2 | независимые health/failover в `vpn-smart`, скрипты не глушат друг друга | падение одного не рвёт второй; наборы переливаются | `transport`-файл и старые скрипты |
| 3 | API/UI: оба статуса, вкл/выкл, primary | в панели видно оба, переключение без противоречий | выключить XRAY/`vless-off` |
| 4 | install/check/uninstall/docs | `check` проверяет оба пути; uninstall чистит оба | старые архивы в `/opt/smart-dpi-vpn.src.old-*` |
| 5 | shell/unit-тесты | зелёные | — |
| 6 | Пилот на роутере, наблюдение 1–2 дня | нет петель/утечек, фейловер работает | `vless-off`/`systemctl stop` |

## 7. Риски и как их снимать

- **Конфликт marks** с другими сервисами (zapret2/nft): до внедрения
  проверить `nft list ruleset | grep mark` и `ip rule`, закрепить
  `0x100`/`0x200` документально.
- **Устаревшие conntrack-записи** при смене маршрута набора: переливать
  элементы можно без flush для TCP (новые соединения пойдут по новому
  правилу); для уже установленных — опционально `conntrack -D --dst <set>`.
- **MTU/PMTUD**: у `vless0` MTU 1500 поверх TCP-туннеля; при проблемах
  с крупными пакетами — clamp MSS для `oifname vless0`.
- **Ресурсы**: sing-box и amneziawg-go одновременно — +память/CPU, на
  роутере незначительно; проверить `systemd-analyze`/нагрузку.
- **Провайдер (см. п.4)** — главный риск: если слот один, полный dual
  с двумя Amnezia-протоколами невозможен, но связка AWG + XRAY-подписка
  работает в любом случае.
- **Панель**: не допустить состояния «два primary»/рассинхронизации
  transport-файлов; валидировать API-переходы тестами.

## 8. Файлы, которые будут меняться

```
packaging/files/30-awg-split.nft.template   # метки/наборы/цепочки
packaging/files/awg-hook.sh                 # table 100 (endpoint, NAT) — без изменений по сути
packaging/files/vpn-smart.sh                # две пробы, фейловер наборов
packaging/files/vless-client.service        # table 200, ExecStartPost
packaging/scripts/vless-switch.sh           # table 200, не глушить awg
packaging/scripts/vless-off.sh              # только xray
packaging/scripts/ensure-main-forward.sh    # уже поддерживает --iface
packaging/install.sh                        # install/check/uninstall/status
app/transport.py (новый) + app/main.py      # общий статус/переключение
app/static/{index.html,style.css}, app/static/js/*.js  # карточки транспортов
tests/…                                     # shell + pytest
```

## 9. Триггер к старту работ

Все условия одновременно:

1. `awg show awg0 latest-handshakes` даёт handshake, `curl --interface awg0`
   на probe отвечает (провайдер починил AWG);
2. Premium-выдача не сломана (повторный `premium_fetch.py account` и один
   `premium-switch.sh kz` проходят);
3. проверен п.4 (можно ли держать AWG и VLESS Premium на разных слотах);
4. текущий XRAY-транспорт работает (проверено 2026-12-13: подписка abvpn).

## 10. Что НЕ делать

- Не включать оба транспорта на одной метке/таблице — получится конфликт
  маршрутов, а не параллельная работа.
- Не менять маркировку, пока не проверен `ip route get ... mark` на роутере
  и с LAN-клиента.
- Не трогать production в одном шаге: каждый этап — отдельный деплой с
  проверкой и возможностью откатиться на `/opt/smart-dpi-vpn.src.old-*`.
