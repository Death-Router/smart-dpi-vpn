# Хранение данных и границы модулей

Актуально для SQLite schema **v10**. Источник истины — `/var/lib/zapret2/zapret2.sqlite3`.
Файлы на хосте в `/var/lib/smart-dpi-vpn/...` — либо материализованные копии для
host-скриптов, либо runtime-состояние/логи.

## Слои приложения

- `app/context.py` — `AppContext` (все зависимости приложения), ContextVar и
  proxy для роутеров; `main.create_app(ctx)` собирает FastAPI с переданным
  контекстом и кладёт его в `app.state.ctx`. Роутеры не импортируют `app.main`.
- `app/db.py` — единственное место со схемой SQLite (`SCHEMA_SQL`, миграции,
  `ensure_tables` для standalone-модулей/тестов).
- `app/db_store.py` — фасад SQLite-сервисов zapret2 (ядро и пресеты);
  доменные секции вынесены в `app/db_documents.py` (конфиг-документы и
  ревизии), `app/db_dns.py` (DNS-реестр), `app/db_lists.py` (списки целей).
- `app/presets.py` — фасад файлового слоя пресетов zapret2; подмодули:
  `app/presets_common.py` (исключения и proxy настроек),
  `app/presets_assets.py` (ссылки на ассеты, конвертация, ZIP, версии),
  `app/presets_transfer.py` (импорт дерева/ZIP), `app/presets_remote.py`
  (загрузка и синхронизация удалённых источников).
- `app/storage.py` — общие пути (`host_prefix`, `db_path`), `connect()` и
  операции `app_state` (`get_state` / `set_state`).
- `app/materialize.py` — единая точка материализации VPN-файлов из БД; её
  вызывают старт панели и восстановление из бэкапа.
- `app/vpn/` — VPN-подсистема:
  - `common.py` — константы и мелкие helpers;
  - `storage.py` — SQLite VPN-реестра, legacy-импорт, source contents;
  - `models.py` — id/модели и публичный `payload`;
  - `registry.py` — источники, подписки, prune, refresh;
  - `activation.py` — VLESS/AWG, failover, синхронизация с Xray;
  - `scheduler.py` — ночное обслуживание и автообновление;
  - `ping.py` — пинг VLESS/Hysteria2, GeoIP, скорость.
  `app/vpn_registry.py` остаётся фасадом с прежним API.
- `app/vpn_settings.py`, `app/vpn_lists.py` — настройки VPN, ручные списки и
  цели VPN-ядра: SQLite — источник истины, файлы материализуются для host-скриптов.
  Панель (`services.py`, `xray.py`) читает настройки через DB-loader
  `vpn_settings.load_settings()`, а списки целей — через `vpn_lists.load_lists()`;
  `settings.json`, `manual-*.txt` нужны только host-скриптам.

## Переезд путей (9.8.0, совместимый этап 1)

Канонические пути: `/etc/smart-dpi-vpn`, `/var/lib/smart-dpi-vpn`,
`/var/backups/smart-dpi-vpn`, `/run/smart-dpi-vpn`.
Старые `/etc/amnezia`, `/var/lib/amnezia`, `/var/backups/amnezia-split`,
`/run/amnezia-smart` остаются симлинками на новые (совместимость и откат);
скрипты/агент принимают оба варианта путей. `packaging/scripts/patch-awg-quick.sh`
(вызывается `install.sh`, `install-amneziawg.sh` и `awg-update.sh`) переводит
`awg-quick` на `/etc/smart-dpi-vpn/awg/awg0.conf`; симлинк `amneziawg -> awg`
внутри нового дерева оставлен для старых бинарников и совместимости до этапа 2.

Готовность к этапу 2 (10.0.0) проверяет read-only
`packaging/scripts/preflight-stage2.sh` (поддерживает `PREFLIGHT_ROOT`,
`PREFLIGHT_SRC_DIR`, `PREFLIGHT_SYSTEMCTL` для тестов): версию исходников
≥ 9.8.4, симлинки старых путей, новые файлы/каталоги и права `700`, патч
`awg-quick`, SQLite schema v10 + маркер `vpn_core_runtime.storage = "sqlite"`,
активные сервисы/транспорт и отсутствие legacy-путей в systemd-юнитах.
Тесты: `tests/test_preflight_stage2.sh`, `tests/test_preflight_stage2.py`.

## Изменения v10

- `vpn_core_targets` — автоматические цели `learned_domain`, `learned_ip`,
  `hopeless` (раньше `/var/lib/amnezia/vpn/state.json`,
  после переезда путей — `/var/lib/smart-dpi-vpn/vpn/state.json`);
- `vpn_core_runtime` — служебное состояние `vpn-core` (`events_offset`,
  `pending_learn`, `pending_hopeless`, `l4`, `endpoints_added`, `endpoint_dns`,
  `last_run`) и маркер `storage = "sqlite"`;
- `vpn_manual_lists` — добавлен ручной список `hopeless` (раньше
  `/etc/amnezia/hopeless.txt`, материализуется в
  `/var/lib/smart-dpi-vpn/vpn/manual-hopeless.txt`);
- миграция v9→v10 импортирует `state.json` и старый `hopeless.txt` один раз;
  дальше `state.json` не источник истины (остаётся лежать как legacy-файл);
- если `state.json` (или `hopeless.txt`) есть, но не читается/не JSON-объект,
  миграция отменяется целиком (schema остаётся v9, маркер SQLite не ставится),
  чтобы не потерять цели и сохранить legacy-fallback до исправления файла.

## Изменения v9

- `target_lists.content` хранит канонический текст списка (одна строка BLOB/TEXT
  на content_hash вместо строк в `target_list_items`);
- `target_list_items` и индексы `idx_target_list_items_value/type` удалены:
  списки читаются/материализуются напрямую из `target_lists.content`, что
  убирает ~80% объёма БД на больших hostlist/ipset;
- миграция v8→v9 собирает `content` из старых строк `target_list_items`
  (с учётом EOL/final_newline) и удаляет таблицу.

## Таблицы v8, добавленные к v5

| Таблица | Назначение |
|---|---|
| `dns_servers` | профили SmartDNS, активный профиль в `app_state.dns_active_id` |
| `vpn_servers`, `vpn_server_refs` | VPN-серверы и их привязки к источникам |
| `vpn_sources` | подписки, ручные ссылки, AWG-конфиги (метаданные) |
| `vpn_source_contents` | содержимое загруженных YAML/AWG (материализуется в файлы) |
| `vpn_settings` | переопределения настроек VPN (JSON-значения) |
| `vpn_manual_lists` | ручные домены/IP |
| `vpn_deleted_servers`, `vpn_deleted_sources` | tombstone удалённых вручную серверов |

## Legacy

Одноразовые импорты старых JSON/YAML/DNS-файлов удалены: схема v10 работает
только с SQLite, старые файлы на роутере лежат в `/var/backups/smart-dpi-vpn/`.
Одноразовый конвертер файловых пресетов вынесен из runtime в
`app/legacy_presets.py` (CLI `scripts/migrate_presets_db.py`); `app/db_store.py`
его не вызывает.

## Что остаётся файлами

SQLite — единственный источник истины. Файлами остаются только производная
материализация, runtime-кэши и секреты:

- Runtime-материализация из SQLite: `settings.json`, `manual-domains.txt`,
  `manual-ips.txt`, `manual-hopeless.txt`, `domains.txt`, `hopeless.txt`,
  `subscriptions/*.yaml`, `awg/*.conf`, `/var/lib/smart-dpi-vpn/vless/*`
  (активная подписка/ссылка), `/opt/zapret2/config`.
- Runtime-состояние/кэши (не источник истины, потеря безопасна):
  - `vless/health.json` — health/failover/speed-кэш панели; пишется
    best-effort через host-agent, при потере сбрасываются счётчики failover и
    замеры скорости. Осознанно оставлен файлом: не источник истины и не
    требует SQLite для работы watchdog;
  - `/var/lib/zapret2/upgrades.json` — состояние задания обновления проекта;
    его читает host-скрипт `update-project.sh` (общий контракт с хостом),
    поэтому файл не переносится в БД;
  - `/var/lib/zapret2/upgrades_check.json` — кэш проверки версий;
  - `policy-state.json`, `geo/status.json`, `geo/*.zone`,
    `relay-learned.jsonl`, `/run/retry-relay*`.
- Служебные lock-файлы: `state.json.lock` — общий flock панели и `vpn-core`
  (несмотря на историческое имя, к state.json больше не относится);
  переименование в `vpn.lock` — этап 2 (10.0.0), т.к. затрагивает compose и
  host-agent.
- Секреты: `/var/lib/zapret2/managed/auth.json` (пароль панели; читается
  `app/auth.py` отдельно от БД), `/opt/smart-dpi-vpn/secrets`, `.env`,
  сертификаты, `/etc/smart-dpi-vpn/split.env`.
- `vpn-core` читает legacy `state.json` только если БД ещё не мигрирована
  (нет маркера `storage = "sqlite"`); если БД есть, но временно недоступна,
  тик завершается ошибкой без записи в файл.
- Legacy-бэкапы после миграции v10/переезда путей: `state.json`,
  `/etc/smart-dpi-vpn/hopeless.txt`; старые каталоги `/etc/amnezia`,
  `/var/lib/amnezia`, `/var/backups/amnezia-split` до этапа 2 — симлинки на новые.

## Host-утилиты

`tools/vpn-common/sdv_host_common.py` — общие stdlib-функции для
`vpn-core` и `retry-relay`: чтение `settings.json`, числовая валидация,
atomic-write, `state_lock`, чтение списков. Устанавливается в
`/usr/local/sbin/sdv_host_common.py`.

Скрипты host-слоя также разбиты на переиспользуемые модули, которые
устанавливаются рядом с CLI в `/usr/local/sbin/`:
`sdv_dns_protocol.py` (валидация DNS-протоколов/адресов и рендер SmartDNS),
`sdv_dns_stamps.py` (разбор `sdns://` и списков резолверов),
`sdv_vless_parse.py` (разбор VLESS/Xray/Clash и проверка адресов).

## Host-agent и права контейнера панели

`tools/host-agent/sdv_host_agent.py` устанавливается в
`/usr/local/sbin/sdv_host_agent.py` и запускается как root сервисом
`smart-dpi-agent.service`. Он слушает Unix-сокет `/run/sdv-agent/agent.sock`
и принимает только JSON-запросы из белого списка команд (systemctl,
journalctl, чтение разрешённых файлов, nft list, ping/curl-пробы, скрипты
VLESS/DNS/AWG/обновлений), запись трёх фиксированных unit-файлов zapret2
и запись фиксированных конфигов Amnezia (`/etc/smart-dpi-vpn/hopeless.txt`
с бэкапами, `/etc/smart-dpi-vpn/awg/awg0.conf`,
`/var/lib/smart-dpi-vpn/vless/health.json`, `/var/lib/smart-dpi-vpn/vless/active`,
`/var/lib/smart-dpi-vpn/vpn/*`, `subscriptions/*.yaml`, `awg/*.conf` и их
удаление), а также создание/чистку
бэкапов: SQLite-снимок с config-архивом, tar.gz-бэкап `/opt/zapret2`,
unit-бэкапы и retention; запись runtime-конфига `/opt/zapret2/config` и
замена содержимого `/opt/zapret2` подготовленным деревом из staging (с
сохранением inode каталога и откатом).
Панель работает в контейнере без `privileged`, без `pid: host`, с
`read_only: true`, `cap_drop: ALL`, `no-new-privileges` и без монтирования
`/`: в него пробрасываются только каталог сокета агента, `/var/lib/zapret2`
(дублирующий `/host/var/lib/zapret2` — read-only), верхний уровень
`/var/lib/smart-dpi-vpn` — read-only, read-only `vpn/` и `vless/` (rw оставлен
только файл `vpn/state.json.lock` для flock), read-only `/etc/smart-dpi-vpn`,
read-only `/opt/zapret2`, read-only `/var/backups/zapret2`,
а из каталога установки панели — только `.env` и каталог `secrets/`; также
read-only каталоги systemd/скриптов и runtime-состояния.
