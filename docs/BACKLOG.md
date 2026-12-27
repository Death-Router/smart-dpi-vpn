# Отложенные хвосты (TODO / backlog)

Актуально на 27.12.2026 (версия панели 8.8.3).
Здесь зафиксировано то, что сознательно отложено «на потом».

## Надо будет доделать

### 1. Постепенно заменять текст-ассерты `test_frontend.py` поведенческими

В 8.0.1 DOM-заглушка `tests/js_unit_tests.js` покрывает все доменные рендеры:
`renderListList` / `renderListEdit` / `renderListModal`, `renderPresetList` /
`renderPresetPreview` / `renderPresetEdit`, `renderStrategyList` /
`renderStrategyImport`, `renderBackupTabs` / `renderBackupBody`,
`renderSchemaBody`, `renderServices` (плюс прежние `renderStatus`,
`renderIndicators`, `renderVpnCore`, `renderVpnSettingsSummary`,
`renderVpnLists`, `renderVpnRegistry`).

Что осталось:

- переносить проверки поведения из `test_frontend.py` в Node DOM-тесты по мере
  правок соответствующих мест;
- текстовыми оставить инварианты: подключение module-скрипта/порядок,
  CSP-требования, отсутствие inline-обработчиков/`style.cssText`.

### 2. (Опционально) Поднять coverage-порог дальше

В 7.8.6 порог в CI поднят `85 → 90` (фактически ~91%). Следующая цель — 92%+.
Узкие места (`--cov-report=term-missing`):

- `app/presets.py` (~80%, основной остаток);
- `app/vpn_registry.py` (~86%), `app/xray.py` (~86%), `app/config_store.py`
  (~88%), `app/fsutil.py` (~81%).

## Уже закрыто (для контекста)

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
