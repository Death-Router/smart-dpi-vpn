# Отложенные хвосты (TODO / backlog)

Актуально на 01.01.2027 (версия панели 10.1.1).
Здесь зафиксировано то, что сознательно отложено «на потом».

## Надо будет доделать

### 1. Проверка offline-install на чистом железе (операционное)

Security hardening этап 2 (non-root контейнер панели, UID/GID 10001,
`panel-permissions.sh`) закрыт в 10.1.0. Остался только отдельный прогон
`scripts/install-router.sh`/offline-bundle на «с нуля» железе: состав
bundle/checksums, `APP_REVISION`, `CONTROL_MODE=agent`, `SPLIT_INSTALL_SH`,
`panel-permissions.sh` в бандле уже проверены dry-run и полным
offline-install на тестовом роутере (healthy, агент active, `PASS=22`).

### 2. Постепенно заменять текст-ассерты `test_frontend.py` поведенческими

В 8.0.1 DOM-заглушка `tests/js_unit_tests.js` покрывает все доменные рендеры:
`renderListList` / `renderListEdit` / `renderListModal`, `renderPresetList` /
`renderPresetPreview` / `renderPresetEdit`, `renderStrategyList` /
`renderStrategyImport`, `renderBackupTabs` / `renderBackupBody`,
`renderSchemaBody`, `renderServices` (плюс прежние `renderStatus`,
`renderIndicators`, `renderVpnCore`, `renderVpnSettingsSummary`,
`renderVpnLists`, `renderVpnRegistry`).

Что осталось:

- переносить проверки поведения из `test_frontend.py` в Node DOM-тесты по мере
  правок соответствующих мест (в 9.7.11–9.7.15 перенесены `confirmDialog`,
  `clearVpnTargets`, geo-кнопка `detectVpnServerCountry`, порядок/danger
  кнопки удаления в `vpnListItem`, `saveVpnManual`, `removeVpnListEntry`,
  `clearVpnHopeless`, `vpnServerAction`, `addVpnSource`, `checkUpgrades`
  (очередь force/throttle-retry), DNS «Добавить»/draft-check/`dnsServerAction`,
  `refreshVpnSource`/`removeVpnSource`, `saveVpnSettings` (payload/валидация/
  ошибка)); JS-тестов 38;
- текстовыми оставить инварианты: подключение module-скрипта/порядок,
  CSP-требования, отсутствие inline-обработчиков/`style.cssText`.

### 3. Крупные модули (сознательно отложено)

Закрыто в 9.7.19–9.7.20: `db_migrate.py`, `update.py`, `preset_import_db.py`,
`legacy_presets.py` разнесены на фасады и подмодули.
Сознательно не дробятся `packaging/scripts/dns-config.py` (~1570 строк) и
`vless-tool.py` (~850 строк): они устанавливаются и вызываются по
фиксированным путям `/usr/local/sbin/...` (в т.ч. allowlist host-агента);
вынос кода в отдельные модули потребует синхронного изменения
`packaging/install.sh` и offline-bundle. `app/db_store.py` (~800 строк) пока
оставлен монолитом — разбиение не даёт заметного выигрыша при текущем покрытии.

## Уже закрыто (для контекста)

- 10.1.1: `retire-legacy-paths.sh` идемпотентно удаляет legacy-юниты/скрипты
  Premium/vpn-smart и переносит пересозданные ими реальные каталоги
  `/var/lib/amnezia`, `/etc/amnezia`, `/var/backups/amnezia-split` в
  `legacy-stage2-*`; `install.sh` перезапускает `vless-client` через
  `systemctl restart` вместо `start`, чтобы обновление не оставляло старый
  процесс `sing-box` с legacy-путём в argv.
- 10.1.0: security hardening этап 2 — контейнер панели работает от non-root
  UID/GID 10001 (`Dockerfile USER` + `user:` в compose и offline-бандле);
  идемпотентный `panel-permissions.sh` (вызывается из `install.sh`,
  `install-panel.sh`, `install-router.sh`, входит в офлайн-бандл) настраивает
  права: `/var/lib/zapret2` rw `10001:10001` (каталоги `g+s`, SQLite/WAL/SHM
  `0660`, `vpn-core.service` `UMask=0002`), state/etc/opt/backups — чтение
  через группу `10001` (`0640`, setgid-каталоги), `vpn.lock` `0660`,
  `.env` `0660`, `secrets/` `2770`/файлы `0640`, `certs` чтение, сокет
  `agent.sock` `0660 root:10001`; host-agent и host-скрипты пишут shared-файлы
  с `0640`; обновлены тесты (`test_panel_permissions.sh`) и документация.
- 10.0.4: офлайн-бандл включает `retire-legacy-paths.sh`;
  `install-router.sh` вызывает его только при роутерном слое 10.x (проверка
  `vpn.lock` в `/usr/local/sbin/vpn-core.py`), на старом host-слое оставляет
  legacy-симлинки и предупреждает; обновлены `build-image.sh/.ps1`, тесты
  бандла и `docs/INSTALL.md`.
- 10.0.3: `vpn-core` переведён на SQLite-only — файловый fallback
  `state.json` удалён (`_load_state`/`save_state` работают только с
  `vpn_core_targets`/`vpn_core_runtime`), тесты `test_vpn_core.py` создают
  временную БД.
- 10.0.2: `services.py` больше не читает legacy `state.json` (только SQLite/
  нули); `prune-old-backups.sh` удаляет pre-v10 SQLite-снимки
  (`BACKUP_KEEP_PRE_V10=0`) и чистит старые `premium*` каталоги; удалены
  устаревший `preflight-stage2.sh` с тестами и old-premium cleanup-блоки в
  `install.sh`.
- 10.0.1: `patch-awg-quick.sh` rc=2 (изменился формат upstream) стал фатальной
  ошибкой в `awg-update.sh`/`install-amneziawg.sh` (раньше только warning —
  после удаления `/etc/amnezia` это могло сломать AWG); актуализирован
  `docs/BACKLOG.md`, `CURRENT-STATE-7.md` переименован в `CURRENT-STATE.md`.
- 9.7.18–9.7.21: coverage-порог `92 → 94 → 96` (фактически 96.6%);
- 9.7.10: подсказка в настройках VPN ведёт в «VPN-цели» → «Ручные цели
  VPN-блока».

- 9.7.24: завершение DB-hardening: `db.maintenance()` (read-write guard на
  всех соединениях через `_GuardedConnection`, quiesce при `replace_data_root`
  с таймаутом), единая транзакция на всю цепочку миграций v4→v9 и удаление
  дублирующих DDL-блоков из v5-v8 (таблицы создаёт `SCHEMA_SQL`), `PRAGMA
  optimize` в `gc_orphans()`, `_secure_db_files()` на старте/restore.
- 9.7.23: надёжность БД: `gc_orphans()` (очистка неиспользуемых
  strategies/filters/targets/skeletons/global_sets/asset_blobs, авто при
  старте/сохранении/удалении пресетов и импорте), retention
  `preset_revisions` (20) и `list_revisions` при delete (10), read-modify-write
  в транзакциях (`save_list`/`create_list`/`copy_list`/`delete_list`,
  `save_preset`/`delete_preset`/`copy_preset`), батчевая запись
  `preset_sources` в `check_remote_db`, атомарная v8→v9-миграция, бэкапы:
  `0600` temp-файлы с очисткой при ошибке, `list_backups` без загрузки
  полных `content`, `replace_data_root` через `ensure_ready()`.
- 9.7.22: оптимизация БД: SQLite schema v9 — `target_lists.content` вместо
  построчной `target_list_items` (миграция v8→v9, удалены неиспользуемые
  индексы `idx_target_list_items_value/type`); убрано подключение/PRAGMA
  `journal_mode=WAL` с каждого соединения и кэшируется positive `db_store.enabled()`;
  `presets_index` больше не тянет `source_content` целиком (только `length`),
  сужена инвалидация кэша пресетов (config/list save её не сбрасывают),
  `preview_data` использует общий кэш рендера, `PRAGMA busy_timeout=10000`.
- 9.7.21: coverage поднят `94.65% → 96.63%`, `fail_under=96`; добавлены
  тесты ошибок/валидации `strategies`, `db` v4→v5 + transaction, generation-
  материализации/verify, `preset_import_assets`, updater lifecycle/rollback/
  update_steps, Xray, VPN activation, upgrades/smartdns; итого `985 passed,
  2 skipped`.
- 9.7.20: разнесены `app/update.py` (фасад + `update_release`,
  `update_steps`: mixin backup/unit/validate-методов) и
  `app/preset_import_db.py` (фасад + `preset_import_assets`,
  `preset_import_remote` с ленивым реэкспортом), `app/legacy_presets.py`
  (фасад + `legacy_presets_assets`); API и тестовые monkeypatch-точки
  сохранены; покрытие 94.81%.
- 9.7.19: `app/db_migrate.py` разбит на фасад + `db_migrate_parse`,
  `db_migrate_lists`, `db_migrate_render`, `db_migrate_materialize`,
  `db_migrate_store` (все прежние имена реэкспортируются; покрытие 94.79%).
- 9.7.18: coverage поднят с `92.26%` до `94.65%`, `fail_under=94`; добавлены
  тесты ошибок/валидации (`preset_import_db`, VPN storage/registry/scheduler,
  v4→v5 миграция, config router/store, github, fsutil, presets_transfer).
- 9.7.17: в Node DOM-тесты перенесены `refreshVpnSource`/`removeVpnSource`
  и `saveVpnSettings` (PUT-payload, radio fail/dns, skip-поля, валидация
  стран/health URL, ошибка API); JS-тестов 38.
- 9.7.16: в Node DOM-тесты перенесены `checkUpgrades` (очередь force,
  throttle-инфо и retry-таймер), `syncDnsAddHint`/`openAddDnsServer`,
  `checkDraftDnsServer` (payload/OK/ошибка/пустой ввод), `addDnsServer`
  (POST/пустой ввод) и `dnsServerAction` (подтверждения и check-кнопка);
  Python-тест внутренностей очереди обновлений убран.
- 9.7.15: в Node DOM-тесты перенесены `saveVpnManual` (PUT и ошибка),
  `removeVpnListEntry`/`clearVpnHopeless` (подтверждение/отмена и запросы),
  `vpnServerAction` (favorite/delete confirmation) и `addVpnSource`
  (promptDialog → POST/пустой ввод/отмена); JS-тестов 31.
- 9.7.14: fallback `APP_REVISION` из файла `REVISION` для offline-сборки без
  `.git` (чтобы образ на роутере не получал ревизию `unknown`); full
  offline-install проверен на роутере с восстановлением рабочего `.env`/compose.
- 9.7.13: исправлен offline-bundle (`build-image.sh`/`.ps1`, `install-router.sh`):
  агентские файлы включены в архив и `SHA256SUMS`, версия берётся из
  `app/version.py`, образ получает `APP_REVISION`, мастер по умолчанию
  использует `CONTROL_MODE=agent`, а `SPLIT_INSTALL_SH` передаётся в
  compose/.env; dry-run bundle и проверка контрольных сумм пройдены.
- 9.7.12: перенесены в Node DOM-тесты `detectVpnServerCountry` (кнопка только
  для сервера без страны, POST geo с телом `{id}`, обновление плитки) и
  `vpnListItem` (порядок badge/name/TTL/danger-кнопка); Python-тесты оставлены
  на CSS-инварианты.
- 9.7.11: часть поведенческих проверок `test_frontend.py` перенесена в Node
  DOM-тесты `js_unit_tests.js` (`confirmDialog`, `clearVpnTargets`); в Python
  оставлены только разметка/CSS-инварианты.
- 9.7.10: устаревшая подсказка «добавление целей из панели — позже» заменена
  ссылкой на реальный раздел «VPN-цели» → «Ручные цели VPN-блока»; JS-тест
  проверяет текст подсказки.
- 9.7.9: покрытие поднято `90.05% → 92.26%` (`939 passed, 2 skipped`),
  CI-порог `fail_under` повышен `90 → 92`; добавлены тесты ветвей
  ошибок/валидации для backup/config/presets/activation/vpn-lists/settings.
- 9.7.8: `/var/lib/smart-dpi-vpn/vpn` смонтирован read-only (кроме файла
  `vpn.lock` для flock); запись/удаление настроек, ручных списков,
  состояния, temp-файлов, `subscriptions/*.yaml`, `awg/*.conf` идёт через
  host-agent по белому списку; `app/hostfs.py` — единый helper.
- 9.7.7: `/var/lib/smart-dpi-vpn/vless` смонтирован read-only; запись
  `health.json` (xray watchdog) и `active` (`deactivate_vpn`) идёт через
  host-agent по белому списку путей с сохранением режимов 0600/0644.
- 9.7.6: `/opt/zapret2` смонтирован read-only; запись runtime-config и
  обновление zapret2 (замена содержимого с сохранением inode каталога и
  откатом) выполняет host-agent; это также чинит обновление zapret2 при
  read-only rootfs и узком mount.
- 9.7.5: верхний уровень `/var/lib/smart-dpi-vpn` (endpoint/active_server/premium/
  retry-relay) и дублирующий `/host/var/lib/zapret2` смонтированы read-only;
  rw оставлены только для `amnezia/vpn`, `amnezia/vless` и прямого
  `/var/lib/zapret2`.
- 9.7.4: `/var/backups/zapret2` смонтирован read-only; SQLite/config-снимки,
  tar.gz-бэкап `/opt/zapret2`, unit-бэкапы и retention выполняет host-agent.
- 9.7.3: `read_only` rootfs + `tmpfs`, `cap_drop: ALL`, `no-new-privileges`;
  `/etc/smart-dpi-vpn` только read-only (hopeless/awg0.conf пишутся host-agent);
  из каталога панели смонтированы только `.env` и `secrets/`; в host-agent
  добавлена запись фиксированных конфигов Amnezia; `.env`-синхронизация
  пароля работает через bind-mount файла.
- 9.7.2: в compose/offline-шаблон добавлены `read_only: true`, `tmpfs /tmp`,
  `cap_drop: ALL`, `no-new-privileges`; актуализирован backlog.
- 9.7.1: исправлен рестарт `smart-dpi-agent` — каталог `/run/sdv-agent`
  больше не пересоздаётся systemd `RuntimeDirectory`, поэтому bind-mount
  сокета в контейнер не «залипает» после перезапуска агента; проверено
  обновление проекта из панели через `systemd-run` → `update-project.sh`.
- 9.7.0: least privilege панели: добавлен ограниченный `smart-dpi-agent`
  (Unix-сокет, белый список команд, запись только unit-файлов zapret2);
  из `docker-compose.yml` удалены `privileged`, `pid: host`, `/:/host`;
  вместо всего корня — узкие монтирования; `CONTROL_MODE=agent`;
  обновлены `install.sh`, `install-panel.sh`, updater/validator, offline
  bundle-скрипты и документация; тесты `tests/test_host_agent.py`.
- 9.6.7–9.6.9: миграция legacy VPN-реестра и содержимого источников в SQLite,
  сохранение активного сервера/tombstone/маркера миграции, точное
  сопоставление активного сервера по `meta` host/port + имени.
- 9.6.10: кнопка Update больше не остаётся красной после завершения
  обновления (устаревший кэш проверки игнорируется по `finished_at`).
- 9.6.5–9.6.6: подробная инструкция установки с нуля (DHCP + PPPoE),
  поддержка PPPoE WAN (`ppp0` без шлюза) в install/awg-hook/сервисах/панели.
- 9.6.2–9.6.4: покрытие 90%, разбиение `db_store`/`presets`/`dns-config`/
  `vless-tool` на модули, AppContext/DI, SQLite-слой, retention бэкапов.
- 8.8.3: фикс «зависшего» обновления через панель: первичная миграция SQLite
  v4 (390 пресетов, 476k строк списков) блокировала старт панели ~2 мин,
  healthcheck всё это время был unhealthy, `install-panel.sh` ждал только 90 с
  и всё равно печатал «Готово», а страница висела с `Failed to fetch`.
  `migrate_presets` получил `verify=False` (стартовый `ensure_ready` не
  повторяет verify-проходы и не пишет candidate-конфиги) и `workers`
  (параллельная конвертация пресетов через `ThreadPoolExecutor`);
  `ensure_ready` использует 4 потока и логирует время; `_classify_list_item`
  не вызывает `ipaddress` для явно доменных строк; `install-panel.sh` ждёт
  healthy до 300 с и падает с кодом 1 + хвостом `docker logs` при неудаче;
  `waitPanelReload` показывает «ждём N с» и на время рестарта глушит
  ошибочные тосты (`setPanelRestarting`) — фоновые опросы больше не сыплют
  `Failed to fetch`; заодно исправлены mypy-ошибки в `db_migrate.py` и
  `db_store.py`; тесты `test_db_migration.py`, `test_frontend.py`,
  `test_scripts.py`, `js_unit_tests.js`.

- 8.3.0–8.7.13: DNS-серверы вынесены в главное меню (вкладка **DNS** — первая
  и открывается по умолчанию), ядро **SmartDNS** (Release48.5, `/opt/smartdns`,
  обновление из окна «Обновления компонентов»), протоколы
  UDP/TCP/DoT/DoH/DoQ/DoH3, поля YogaDNS (`host_ip`/SPKI/DNSSEC), импорт
  `sdns://`-списков, мониторинг в модалке «Лог», цвета статусов и счётчики в
  строке мониторинга; вкладка «Действия» удалена, журнал действий — в панели
  «Статус служб», в шапке `Update`, иконка пароля и строка версий в одну
  строку. Тесты `test_dns_config.py`, `test_frontend.py`,
  `js_unit_tests.js` (22).

- 8.2.0: окно длительных операций (>1 с) с журналом команд:
  `app/operations.py` — реестр операций с TTL/лимитами, редактирование
  секретов (`<url>/<uuid>/<token>`), вывод команд; middleware в
  `app/main.py` по заголовку `X-Operation-Id` (внутри Basic Auth) и
  `GET /api/operations/{id}`; `ServiceControl._run` пишет запуск, exit code,
  stdout/stderr и ошибки; `core.js` в `api()` после 1 с открывает модалку
  (`#operation-overlay`) с логом и автополлингом, быстрые запросы (<1 с)
  окно не показывают; кнопка закрытия в `wire.js`, стили в `style.css`;
  покрыты типовые операции (конфиг/списки/пресеты/стратегии, бэкапы, VPN,
  DNS, сервисы, диагностика, обновления); тесты `test_operations.py`,
  `test_http_app.py`, `test_frontend.py`, `js_unit_tests.js`.
- 8.1.2: фикс «загрузка…» после обновления через панель до Ctrl+F5 —
  статика отдаётся по версионированному пути `/static/v/{APP_VERSION}/...`
  (`index.html` подключает `/static/v/.../style.css` и `/static/v/.../js/wire.js`,
  относительные import'ы ES-модулей автоматически получают версию в URL);
  маршрут `/static/v/{version}/{path}` отдаёт файлы через `StaticFiles` и
  возвращает 404 для чужой версии; для `/static/*` добавлен
  `Cache-Control: no-cache` (перевалидация по ETag, без эвристического кэша);
  тесты версионированной статики и заголовков.
- 8.0.1: DOM-тесты рендеров в `tests/js_unit_tests.js`: `renderListList` /
  `renderListEdit` / `renderListModal` (фильтр, валидация, возврат к списку),
  `renderPresetList` / `renderPresetPreview` / `renderPresetEdit` (вкладки
  наборов, карточки, preview/edit), `renderStrategyList` /
  `renderStrategyImport` (бейджи, кнопки, применение импорта),
  `renderBackupTabs` / `renderBackupBody` (все 4 вкладки),
  `renderSchemaBody` (bool-switch/hint/doc, ports), `renderServices`
  (строки служб, vpn-core, индикаторы, кэш сигнатуры); DOM-заглушка
  расширена динамическими id, классами, textContent/innerHTML-очисткой,
  событиями/click, `fetchMock`/`withFetch` и асинхронными тестами;
  `test_frontend.py` проверяет отсутствие inline-обработчиков и `style.cssText`;
  всего 22 Node-теста.
- 8.0.0: фронтенд переведён с classic-скриптов на ES-модули: все 13 файлов
  `app/static/js/*.js` — модули с явными `import`/`export`; в `index.html`
  одна точка входа `<script type="module" src="/static/js/wire.js?v=...">`;
  общее изменяемое состояние (`busy`, `refreshSeq`, `authOverride`,
  `schemaDraft`, фильтры и т.п.) меняется через сеттеры экспортируемых
  модулей, а не присваиванием чужих глобалов; `showTab`-обёртка Smart VPN
  стала локальной функцией в `wire.js`; добавлен `package.json` с
  `"type": "module"` для Node-тестов; Node-smoke/юнит-тесты переведены на
  dynamic import, а `test_frontend.py` проверяет `type="module"`, разрешение
  всех импортов и достижимость модулей из `wire.js` (MAJOR: смена
  архитектуры фронтенда).
- 7.8.7: mypy — все 44 файла аннотированы, `disallow_untyped_defs = true`
  включён глобально (вместо `[[tool.mypy.overrides]]` для 6 модулей):
  исправлены 79 безымянных `def` в 18 файлах (`app.vpn_registry`, `app.xray`,
  `app.github`, `app.awg_update`, `app.vpn_settings`, `app.vpn_lists`,
  `app.split`, `app.update`, `app.services`, `app.backups`, `app.upgrades`,
  `app.main`, `app.routers.presets`, `app.routers.vpn_servers`,
  `tools/vpn-core`, `tools/retry-relay`, `tools/vpn-dns-proxy`,
  `packaging/scripts/vless-tool.py`), ошибок 0. Дальнейшее ужесточение
  (`strict = true` / `disallow_any_generics` по модулям) — опционально.
- 7.8.6: покрытие 85 → 90 (фактически ~91%): тесты `app/split.py` (82 → 93%),
  `app/vpn_settings.py` (82 → 95%), `app/backups.py` (85 → 92%),
  `app/routers/updates.py` (88 → 93%), `app/vpn_registry.py` (82 → 86%),
  `app/upgrades.py` (84 → 97%).
- 7.8.5: mypy `check_untyped_defs = true` глобально + `disallow_untyped_defs`
  для 6 аннотированных модулей; покрытие 80 → 85 (фактически ~89%): тесты
  `app/update.py` (94%), `app/lists.py` (94%), `app/config_schema.py` (~96%),
  `app/awg_update.py` (~98%).
- 7.8.4: mypy для `tools/vpn-core`, `tools/retry-relay`,
  `tools/vpn-dns-proxy`, `packaging/scripts/vless-tool.py` (48 замечаний);
  DOM-тесты рендеров фронтенда (`renderIndicators`, `renderVpnCore`,
  `renderVpnSettingsSummary`, `renderVpnLists`, `renderVpnRegistry`);
  покрытие 75 → 80 (фактически ~85%), тесты роутеров и модулей.
- 7.8.3: mypy-база для `app/` в CI (42 замечания исправлено);
  поведенческие Node-тесты фронтенда (`tests/js_unit_tests.js`);
  coverage-порог 75.
- 7.8.2: tombstone удалённых серверов подписок; единый атомарный снимок
  реестра `registry.json` (+ зеркала); URL подписки не в argv (`curl -K`,
  `vless-switch.sh` передаёт файл); `panel-guard.sh` в проекте + пункт
  `check` (PASS=20).
- 7.8.1: «Отключить»/restore-internet не отменяются watchdog'ом и refresh;
  `restore-internet` через `deactivate_vpn`; rate-limit Basic Auth проверяет
  креды до 429; секреты не в argv; `url_hint` без userinfo; `detect_bind_ip`
  берёт LAN; права 0600, prune бэкапов, RLock реестра, DEBUG для RST.
- legacy `/api/xray/*` удалены, остались health/versions; мёртвые методы
  `XrayManager` вычищены (7.1.0–7.1.1);
- `pytest-cov` + порог покрытия в CI (7.1.1);
- JS runtime-smoke и guard дублей top-level имён (7.1.1);
- широкие `except Exception` просмотрены: 65 штук, все осмысленные
  (re-raise/rollback/best-effort), правок не потребовалось;
- кнопка «убрать» в learned/hopeless заменена на красный значок ✕ и идёт сразу
  после текста строки; крестики удаления в списках/пресетах/стратегиях тоже
  красные (7.1.2–7.1.3).
- у плиток без страны — кнопка «страна не определена»: GeoIP конкретного
  сервера по host, обновляется только выбранная плитка (7.2.0).
