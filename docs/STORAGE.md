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

## Переезд путей (9.8.0 этап 1 → 10.0.0 этап 2)

Канонические пути: `/etc/smart-dpi-vpn`, `/var/lib/smart-dpi-vpn`,
`/var/backups/smart-dpi-vpn`, `/run/smart-dpi-vpn`.

В 9.8.0 старые `/etc/amnezia`, `/var/lib/amnezia`, `/var/backups/amnezia-split`,
`/run/amnezia-smart` были оставлены совместимыми симлинками. В **10.0.0
(этап 2)** они удаляются: `install.sh` вызывает `retire-legacy-paths.sh`,
который убирает только симлинки на новые каталоги, переносит legacy-файлы
`vpn/state.json` и `etc/hopeless.txt` в
`/var/backups/smart-dpi-vpn/legacy-stage2-<метка>/`, удаляет старый
`state.json.lock` и установленный `migrate-legacy-paths.sh`. Внутренний алиас
`amneziawg -> awg` тоже удалён; `packaging/scripts/patch-awg-quick.sh`
(вызывается `install.sh`, `install-amneziawg.sh` и `awg-update.sh`) переводит
`awg-quick` на `/etc/smart-dpi-vpn/awg/awg0.conf`. Скрипты/агент работают
только с новыми путями.

Тест `retire-legacy-paths.sh` — `tests/test_retire_legacy_paths.sh`.
Исторический `preflight-stage2.sh` (для машин 9.8.x до обновления) удалён
в 10.0.2, т.к. все машины переведены на 10.x.

С 10.1.1 `retire-legacy-paths.sh` также идемпотентно гасит и удаляет
legacy-юниты/скрипты удалённых Premium/vpn-smart (`premium-ping.*`,
`premium-collect.*`, `premium-refresh.*`, `vpn-probe.*`, `vpn-smart.*`,
`premium-ping.sh`, `premium-refresh.sh` и т.п.), которые на старых машинах
пересоздавали удалённые пути. Если после остановки таймеров `/var/lib/amnezia`,
`/etc/amnezia` или `/var/backups/amnezia-split` существуют как настоящие
каталоги (не симлинки), при готовой SQLite v10 они переносятся в
`/var/backups/smart-dpi-vpn/legacy-stage2-*/` с сохранением относительного пути.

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
- Служебный lock-файл: `vpn.lock` — общий flock панели и `vpn-core`
  (смонтирован rw в контейнер панели; создаётся установщиком).
- Секреты: `/var/lib/zapret2/managed/auth.json` (пароль панели; читается
  `app/auth.py` отдельно от БД), `/opt/smart-dpi-vpn/secrets`, `.env`,
  сертификаты, `/etc/smart-dpi-vpn/split.env`.
- `vpn-core` работает только с SQLite schema v10 (`storage = "sqlite"`):
  файловый fallback `state.json` удалён; если БД не мигрирована/недоступна,
  тик завершается ошибкой без записи в файл.
- Legacy-бэкапы после этапа 2: `state.json` и `/etc/smart-dpi-vpn/hopeless.txt`
  перенесены установщиком в `/var/backups/smart-dpi-vpn/legacy-stage2-*/`;
  старые каталоги `/etc/amnezia`, `/var/lib/amnezia`,
  `/var/backups/amnezia-split`, `/run/amnezia-smart` удалены.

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
и запись фиксированных конфигов (`/etc/smart-dpi-vpn/awg/awg0.conf`,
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
только файл `vpn/vpn.lock` для flock), read-only `/etc/smart-dpi-vpn`,
read-only `/opt/zapret2`, read-only `/var/backups/zapret2`,
а из каталога установки панели — только `.env` и каталог `secrets/`; также
read-only каталоги systemd/скриптов и runtime-состояния.

### Non-root UID/GID 10001

С 10.1.0 контейнер панели запускается от непривилегированного пользователя
`10001:10001` (Dockerfile `USER` + `user:` в compose). Согласованную раздачу
прав выполняет идемпотентный `packaging/scripts/panel-permissions.sh`
(устанавливается в `/usr/local/sbin/`, вызывается из `install.sh`,
`install-panel.sh` и входит в офлайн-бандл `install-router.sh`):

- `/var/lib/zapret2` — владелец `10001:10001`, каталоги `g+s`, файлы `g+rw`;
  SQLite/WAL/SHM имеют режим `0660`, чтобы root-сервис `vpn-core` (`UMask=0002`
  и общий `vpn.lock`) и панель могли писать в одну БД;
- `/var/lib/smart-dpi-vpn`, `/etc/smart-dpi-vpn`, `/opt/zapret2`,
  `/var/backups/zapret2` — владелец root, группа `10001`, каталоги `g+s`,
  чтение через группу; `vpn/vpn.lock` — `0660`; файлы, создаваемые
  host-agent/скриптами, пишутся с режимом `0640` (или `0644` для `active`);
- `/opt/smart-dpi-vpn/.env` — `0660 root:10001` (in-place синхронизация
  пароля), `secrets/` — `2770 root:10001`, файлы секретов `0640`;
  `certs/` — чтение через группу;
- `/run/sdv-agent/agent.sock` — `0660 root:10001` (агент выставляет группу
  при старте, helper — при обновлении);
- новые файлы в `vpn/`, `vless/`, `etc/smart-dpi-vpn/awg/` и `backups/`
  наследуют группу `10001` благодаря setgid-каталогам, явные режимы
  `0600` у host-скриптов заменены на `0640`.
