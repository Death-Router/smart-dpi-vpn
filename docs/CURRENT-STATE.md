# Текущее состояние проекта — smart-dpi-vpn 10.x

**Снимок:** 01.01.2027 · версия панели — `WEB_VERSION` в `app/version.py`
(на момент — 10.1.0) · формат версий — [VERSIONING.md](VERSIONING.md).

Это актуальная карта проекта после серии изменений 20.12.2026–01.01.2027.
В 9.8.x выполнен переезд путей в неймспейс `smart-dpi-vpn`; в 10.0.0
(этап 2) старые `/etc/amnezia`, `/var/lib/amnezia`,
`/var/backups/amnezia-split`, `/run/amnezia-smart` и `amneziawg -> awg`
удалены, legacy-файлы перенесены в бэкап (`retire-legacy-paths.sh`),
`state.json.lock` заменён на `vpn.lock`; `awg-quick` переведён на
`/etc/smart-dpi-vpn/awg/awg0.conf`.
Старый подробный снимок v1.1.0 (19.12.2026, ревизия `c0dac87`) сохранён как
исторический — [CURRENT-STATE.md](archive/CURRENT-STATE.md); ещё более старые описания —
[DEVELOPMENT-SUMMARY.md](archive/DEVELOPMENT-SUMMARY.md).

## Архитектура (кратко)

- **zapret2** — первый контур DPI-обхода (NFQUEUE), без VPN.
- **retry-relay** (0.0.0.0:11080) + watchdog — прозрачный retry LAN TCP 80/443:
  direct/zapret не ответил → тот же сеанс через туннель (socks VLESS/Hysteria2
  или интерфейс AWG). Полузакрытые сессии имеют `half-close` таймаут;
  `LimitNOFILE=65536`.
- **vpn-core** (`vpn-core.timer`, 10 с) — learned / learned_ips / hopeless,
  TTL и лимиты, L4-детектор UDP/QUIC, endpoint'ы туннеля, policy/hold, DNS-режим.
  Состояние хранится в SQLite (schema v10: `vpn_core_targets` / `vpn_core_runtime`);
  ядро и панель берут общий **flock** `vpn.lock`, ядро перечитывает
  состояние из БД под замком перед циклом.
- **VPN-реестр** (`app/vpn_registry.py` — фасад, реализация в `app/vpn/`;
  SQLite schema v10) — подписки, ручные VLESS-ссылки, AmneziaWG `.conf`,
  Clash/Mihomo YAML (VLESS + Hysteria2), содержимое загруженных файлов в БД с
  материализацией в `/var/lib/smart-dpi-vpn/vpn/`; плитки, фильтры и поиск; избранное;
  статусы active/reserve/missing; скрытое состояние missing — 14 дней (★ — бессрочно).
- **Транспорт** — один активный: `transport=vless` (sing-box 1.14.11 на
  роутере; обновляется через `Update`, TUN `vless0`, VLESS/REALITY, WS,
  **Hysteria2**) или `transport=awg` (`amneziawg`, TUN `awg0`). Переключение —
  через реестр серверов: «Подключить» / «Отключить».
- **Панель** — FastAPI: `app/main.py` — только bootstrap (настройки,
  зависимости, middleware, `include_router`); HTTP-эндпоинты — в
  `app/routers/*.py` по доменам: `system`, `split`, `updates`, `awg`,
  `vpn_settings`, `vpn_lists`, `vpn_servers`, `xray`, `config`, `presets`,
  `lists`, `backups`. Фронтенд — ES-модули `app/static/js/*.js` (12 доменных
  модулей + `wire.js` — точка входа с обработчиками/стартом; подключается
  одним `<script type="module">` по версионированному пути
  `/static/v/<version>/js/wire.js`, чтобы обновление не оставляло старый JS
  в кэше браузера). Длительные API-операции (>1 с) показывают компактную
  модалку с журналом команд (заголовок `X-Operation-Id`, опрос
  `/api/operations/{id}`).
  Главные вкладки: **DNS** (первая и открывается по умолчанию), Zapret2,
  Smart VPN, Диагностика, Журнал службы. Вкладка «Действия» удалена: журнал
  действий — отдельная правая колонка в панели «Статус служб» под строкой
  «обновлено … / Восстановить штатный интернет». Статус служб обновляется
  автоматически каждые 8 с, общий статус — каждые 3 с (кнопка ручного
  обновления статуса убрана). В шапке — кнопка `Update` (окно «Обновления
  компонентов»: проект, zapret2, AmneziaWG, VLESS/sing-box, SmartDNS), иконка
  смены пароля `🔑` и строка версий компонентов в одной строке с заголовком и
  `Update`.
- **Amnezia Premium** удалена; legacy XRAY UI удалён. От `/api/xray/*` оставлены
  только `GET /api/xray/health`, `POST /api/xray/health` (флажок failover) и
  `GET /api/xray/versions`. Управление серверами/подписками —
  `/api/vpn/servers*`, `/api/vpn/sources*` и `/api/vpn/settings`.

## Что изменилось после 1.1.0 (основное)

- Единый реестр серверов: подписки https/file, ручные ссылки, AWG, YAML-формы
  (VLESS/REALITY/WS + Hysteria2), уникальные id (uid при коллизии host:port),
  страны по-русски, пинг, скорость, автопереключение; «Отключить» снимает VPN и
  возвращает штатный интернет (`deactivate`).
- Настройки VPN-блока (fail_policy, dns_mode, TTL/лимиты, L4, skip_suffixes,
  пинги, failover, health_url) в UI и JSON; GeoIP-исключения (RU/BY/KZ и др.).
- `retry-relay`: half-close timeout, `LimitNOFILE=65536`;
  `vpn-core`: `both_fail`-hopeless убирает домен из learned.
- Списки: ручной/авто-возврат, очистка; `vpn_lists`/`vpn-core` под общим flock.
- Загрузка YAML-подписки файлом через «Добавить AWG/YAML»; при недоступности
  подписки напрямую — скачивание через socks активного VLESS.
- HWID-подписки: `--hwid`/User-Agent при обновлении и активации VLESS/Hysteria2,
  авто-HWID для подписок из панели, автоназвание из `Profile-Title`.
- DNS-мониторинг (8 резолверов × 9 доменов, UDP/53 + DoT, сравнение IP) —
  `/usr/local/sbin/dns-monitor.py`; результат показывается в плитках DNS и в
  модалке «Лог» (кнопка `☰`). Строка мониторинга в шапке выводит количество
  плиток по статусам цветами строки «проверен»:
  `мониторинг: ЧЧ:ММ:СС · N / N / N` (порядок зелёный/синий/янтарный/красный,
  нули опускаются, `(кэш)` при кэше).
  SmartDNS ставится не из apt, а статическим релизом с GitHub в `/opt/smartdns`;
  обновления SmartDNS — из окна «Обновления компонентов» (кнопка `Update`):
  `check_smartdns`, `install-smartdns.sh --ref ... --sha256 <digest из GitHub
  API>`, атомарная замена бинарника и рестарт `smart-dns`.
- Вкладка **DNS** в главном меню — первая и открывается по умолчанию (вкладка
  «Действия» удалена); плитки DNS-серверов как VPN-серверы: Яндекс/Cloudflare/
  Google/Quad9 и свои серверы, добавление/подключение/проверка/удаление
  (активный не удаляется).
  Поддерживаются протоколы **UDP/TCP/DoT/DoH/DoQ/DoH3**; в форме добавления
  доступны дополнительные параметры как в YogaDNS: отдельный IP-адрес и
  необязательный порт (`host_ip` → SmartDNS `-host-ip`, для DoH/DoH3 с
  сохранением имени/SNI из URL), Hashes — SPKI pin SHA-256 (`pins` → `-spki-pin`,
  base64 или 64 hex), флаг «DNSSEC Supported» (`dnssec`, пока метаданные
  профиля — SmartDNS не валидирует DNSSEC локально) и кнопка «Проверить»
  черновика (`POST /api/dns/servers/test`).
  Кнопка **«Из сети»** в DNS: импорт списков `sdns://`-штампов (формат YogaDNS /
  DNSCrypt `resolvers.md`, URL по умолчанию — yogadns.com/resolvers/resolvers.md
  и DNSCrypt v3/public-resolvers.md) с тестовым доменом и числом параллельных
  проверок; поддерживаемые UDP/DoT/DoH/DoQ-записи отмечаются и проверяются
  (`/api/dns/servers/fetch-list`, `/api/dns/servers/test`), DNSCrypt/relay/ODoH
  показываются как «не поддерживаются» (SmartDNS их не умеет). Hashes из
  DNS-stamp (TBS-сертификат) не переносятся в SPKI pin SmartDNS.
  Активный профиль
  применяется движком **SmartDNS** (`smart-dns.service`, 127.0.0.1:5300,
  статический Release48.5 в `/opt/smartdns/smartdns`, конфиг
  `/etc/smart-dns/smartdns.conf`), systemd-resolved переключается на него
  глобальным DNS и `DNSOverTLS=no`, dnsmasq→resolved сохраняет DNS для LAN и
  лог запросов. Проверка профиля идёт через временный SmartDNS с выбранным
  протоколом, смена — с проверкой готовности и откатом; policy routing
  (`fwmark 0x100 → table 100`) контролируется и восстанавливается.
  SmartDNS не поддерживает DNSCrypt/ODoH/anonymized relay и локальную
  валидацию DNSSEC; при необходимости `dnscrypt-proxy` добавляется отдельным
  upstream-адаптером.
  Результаты мониторинга (UDP/53, DoT/853, вердикт, аномалии) — в модалке «Лог»
  по кнопке `☰` на плитке; отдельных таблиц и матрицы мониторинга нет.
  Кнопки плиток — иконки `✓` (проверить), `⟳` (перепроверить), `☰` (лог), `✕`
  (удалить); строка «проверен …» красится по статусу (`ok` зелёный, `info`
  другой IP синий, `warn` подозрительно янтарный, `down` ошибка красный).
  Автопроверка при входе на вкладку — только плитки без `last_check`
  (`POST /api/dns/servers/check-unchecked`, параллельно до 4 профилей).
  Шапка DNS в одну строку: кнопки `Добавить → Из сети → Обновить` в начале
  строки, затем счётчик, SmartDNS-инфо и мониторинг; высота фрэйма — по
  плиткам (без пустого `min-height`), при многих плитках — прокрутка.
  Реестр DNS — таблица `dns_servers` в SQLite (schema v10; активный профиль в
  `app_state.dns_active_id`, старый JSON импортируется один раз),
  `/usr/local/sbin/dns-config.py`.
  Вкладка **Диагностика** — только проверка Smart VPN.
- У плитки без страны подпись «страна не определена» — кнопка: по нажатию
  GeoIP конкретного host (`vless-tool geo-ip`), обновляется только эта запись
  (`POST /api/vpn/servers/geo` с `{"id": ...}`; вызов без тела — старый общий).
- Версионирование по SemVer: [VERSIONING.md](VERSIONING.md), скрипт
  `scripts/bump_version.py`.
- CI: `ruff check app tests`, `pytest -q`, регрессионный тест конвертера пресетов.
  На 26.12.2026 CI зелёный.

## Состояние на роутере (обновлено 01.01.2027, версия панели 10.1.0)

- Контейнер панели работает от non-root UID/GID `10001:10001` (`Dockerfile
  USER` + `user:` в compose/бандле); права выдаёт идемпотентный
  `panel-permissions.sh` (вызывается `install.sh`, `install-panel.sh`,
  `install-router.sh`, входит в офлайн-бандл).
- Активен транспорт **vless** (TUN `vless0`); конкретный сервер выбирается
  на вкладке Smart VPN → Серверы и может меняться.
- `vless-client`, `retry-relay`, `vpn-core.timer`, `vpn-dns-proxy`,
  `retry-relay-watchdog.timer`, `smart-dns`, `dnsmasq`, `zapret2`,
  `smart-dpi-agent` — active; `amneziawg` не выбран/выключен.
- SQLite schema `v10`; цели VPN-ядра (`vpn_core_targets`), ручные списки и
  настройки — в БД; `awg-quick` пропатчен на `/etc/smart-dpi-vpn/awg/`,
  `vpn.lock` — общий flock панели и `vpn-core`; legacy-симлинки удалены в
  10.0.0.
- SmartDNS — Release48.5, активный профиль из реестра DNS; `install.sh check` —
  PASS=22 FAIL=0 (в VLESS-режиме; в AWG — PASS=25 FAIL=0); панель в Docker —
  `running healthy`.
- Проверка списков/серверов: `/api/vpn/lists`, `/api/vpn/servers`; состояние
  learned/hopeless/счётчики — динамические, смотрите в панели.

## Где что лежит (актуальные пути)

| Что | Где |
|---|---|
| Настройки VPN-блока | SQLite `vpn_settings` → материализованный `/var/lib/smart-dpi-vpn/vpn/settings.json` |
| Состояние ядра + lock | SQLite `vpn_core_targets` / `vpn_core_runtime`; lock — `/var/lib/smart-dpi-vpn/vpn/vpn.lock` (legacy `state.json` — только бэкап) |
| Реестр и источники VPN | SQLite `vpn_servers` / `vpn_sources` / `vpn_source_contents` |
| Реестр DNS-серверов | SQLite `dns_servers` (активный — `app_state.dns_active_id`) |
| Загруженные YAML/AWG | SQLite `vpn_source_contents` → `/var/lib/smart-dpi-vpn/vpn/{subscriptions,awg}/` (0640, группа 10001) |
| Ручные списки | SQLite `vpn_manual_lists` → `manual-domains.txt`, `manual-ips.txt`, `manual-hopeless.txt` |
| Списки для relay | `domains.txt`, `hopeless.txt` |
| Ядро | `tools/vpn-core/vpn_core.py` |
| Relay | `tools/retry-relay/retry_relay.py`, `packaging/files/retry-relay.service` |
| DNS-прокси | `tools/vpn-dns-proxy/vpn_dns_proxy.py` (127.0.0.1:5354) |
| SmartDNS | `/opt/smartdns/smartdns` (`VERSION`), `/etc/smart-dns/smartdns.conf`, `smart-dns.service` |
| DNS-скрипты | `/usr/local/sbin/dns-config.py`, `dns-monitor.py`, `install-smartdns.sh` |
| Роутерные скрипты | `packaging/scripts/*.sh`, `packaging/install.sh` |
| SQLite-БД zapret2 | `/var/lib/zapret2/zapret2.sqlite3` (schema v10, единственный источник истины; см. [STORAGE.md](STORAGE.md)) |
| Материализованные ассеты | `/var/lib/zapret2/current_strategy` → `current_strategy.<generation>` |

## SQLite-БД zapret2 (schema v10, DB-only)

- **Статус:** SQLite schema v10 — единственный источник истины для пресетов,
  списков, lua/bin-ассетов, конфига, рабочего набора, DNS/VPN-реестров,
  настроек, ручных списков и состояния `vpn-core`. Файловый fallback и
  `ZAPRET_DB_MODE` удалены из рабочего контура; на диске остаются только
  производные runtime-артефакты (`current_strategy.<generation>` и
  `/opt/zapret2/config`), runtime-кэши и секреты (см.
  [STORAGE.md](STORAGE.md)). Импорт ZIP/сети, check, CRUD пресетов/списков,
  конфиг-документ и бэкапы работают напрямую с SQLite; старые файловые
  каталоги данных больше не используются.
- **Модель:** стратегия — функция `(filter, skeleton, targets)`; имя профиля
  (`--name`) хранится в привязке к пресету (`preset_strategies.profile_name`),
  а не в identity стратегии. Таблицы: `filters/targets/skeletons` +
  `*_directives`, `skeleton_lua_params`, `strategies`, `global_sets`,
  `preset_sets/presets`, `working_strategies`, `app_state`.
  В `presets` дополнительно хранится исходный текст пресета
  (`source_content`, `source_report`, `source_sha256`) для
  редактирования/предпросмотра.
- **Справочники:** 64 опции `nfqws2`, 4 домена значений / 56 значений,
  32 Lua-функции / 185 пар «функция-параметр», 6 Windows-опций
  `winws2_source_options`.
- **Миграция 546 пресетов:** 17 854 вхождения стратегий, 6 211 уникальных
  стратегий (269 дублей по имени/телу схлопнуты), 73 `global_sets`,
  41 фильтр, 234 набора целей, 506 скелетов.
- **Списки целей** хранятся не как BLOB, а в таблицах-справочниках:
  `target_lists` (содержимое, `content_hash`, формат), `target_list_items` (удалена в v9)
  (строки с `entry_type`/`item_type`/`value`/`raw_text`, порядок, EOL) и
  `target_list_files` (логические файлы `rel`). В БД: 195 уникальных списков,
  196 файлов, 476 565 строк; `lua`/`bin` (89 файлов / 76 уникальных BLOB-ов)
  остаются в `asset_blobs` + `asset_files`. `asset_files.kind` допускает
  только `lua`/`bin`.
- **API/UI:** `/api/presets*` (список, чтение, предпросмотр, сохранение, копия,
  удаление, применение), `/api/lists*` (список/чтение/сохранение/создание/
  копия/удаление) и рабочий набор стратегий читаются/пишутся через
  `app/db_store.py`. Импорт ZIP и синхронизация источников после файловой
  загрузки инкрементально синхронизируют БД. Сохранение списка обновляет
  `target_lists*` и перематериализует `current_strategy`. Ручное сохранение
  стратегий/`/api/config` синхронизирует `working_*`; ошибка материализации
  возвращает 400 и откатывает конфиг/рабочее состояние.
- **Материализация:** `current_strategy` — symlink на generation-каталог
  `current_strategy.<generation>` с `manifest.json`; в активной generation
  92 файла (~3.0 МБ: 60 lua/bin + 32 списка), хранятся 2 последние generation.
  Для lua/bin проверяется sha256 BLOB, для списков — `content_hash`
  восстановленного текста; в `app_state` пишутся `materialized_*`.
- **Быстрая первичная миграция (8.8.3):** стартовая `ensure_ready` вызывает
  `migrate_presets(verify=False, workers=4)` — без повторных verify-проходов
  и с параллельной конвертацией пресетов; первичная миграция ~2 мин → ~1 мин;
  `install-panel.sh` ждёт healthy до 300 с и падает при неудаче.
- **Проверка на роутере:** `integrity_check=ok`, FK ошибок 0, все 546
  `content_hash` совпали, `NFQWS2_OPT` совпадает по строкам (464 строки;
  отличие только в каноническом порядке filter→target→skeleton),
  `dry-run` и Lua-init — rc 0, расхождений списков 0, missing assets 0.
  В версии 8.8.2 API/UI переключены на SQLite v4; версия панели поднята
  `8.7.14 → 8.8.2` (MINOR).
- **Презентация схемы:** [db-schema-presentation.html](archive/db-schema-presentation.html).

## Ссылки

- Установка — [INSTALL.md](INSTALL.md)
- VPN-ядро — [VPN-CORE.md](VPN-CORE.md)
- retry-relay — [RETRY-RELAY.md](RETRY-RELAY.md)
- Архитектура VPN-блока — [VPN-BLOCK-ARCHITECTURE.md](VPN-BLOCK-ARCHITECTURE.md)
- История версий и правила — [VERSIONING.md](VERSIONING.md)
- Отложенные хвосты (типизация, развитие фронтенд-тестов и др.) — [BACKLOG.md](BACKLOG.md)
