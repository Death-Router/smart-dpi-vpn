# Отложенные хвосты (TODO / backlog)

Актуально на 25.12.2026 (версия панели 7.8.4).
Здесь зафиксировано то, что сознательно отложено «на потом».

## Надо будет доделать

### 1. Проверка типов (mypy): ужесточить режим по модулям

В 7.8.3 базовый уровень внедрён для `app/`, в 7.8.4 к нему добавлены
host-инструменты: `tools/vpn-core/vpn_core.py`,
`tools/retry-relay/retry_relay.py`, `tools/vpn-dns-proxy/vpn_dns_proxy.py`,
`packaging/scripts/vless-tool.py` (всего `mypy` проверяет 44 файла, ошибок 0;
щадящий режим — без `check_untyped_defs`/`disallow_untyped_defs`).

Что осталось:

- постепенно ужесточать режим по модулям: сначала `check_untyped_defs = true`,
  затем `disallow_untyped_defs` для полностью аннотированных (`auth.py`,
  `fsutil.py`, `config_schema.py`, `config_model.py`, `strategies.py`,
  `validator.py`); для этого потребуется дописать аннотации в `tools/*`
  (там много функций без типов);
- после этого поднять общий уровень до `check_untyped_defs = true`.

### 2. Фронтенд-тесты: добить оставшиеся рендеры и текст-ассерты

В 7.8.4 DOM-заглушка (`tests/js_unit_tests.js`) покрывает: чистые функции
(`fmt*`, `vpnServerSearchText`, `vpnSourceCaption`, `encodeBasicAuth`),
`renderStatus`, `renderIndicators`, `renderVpnCore`,
`renderVpnSettingsSummary`, `renderVpnLists`, `renderVpnRegistry` (счётчики,
источники, плитки, поиск, скрытие фильтром подписок).

Что осталось:

- перенести на DOM-заглушку остальные рендеры: `renderListList` /
  `renderListEdit` / `renderListModal` (lists.js), `renderPresetList` /
  `renderPresetPreview` / `renderPresetEdit` (presets.js), `renderStrategyList`
  / `renderStrategyImport` (strategies.js), `renderBackupTabs` / `renderBackupBody`
  (backups.js), `renderSchemaBody` (config.js), `renderServices` (system.js);
- постепенно заменять текст-ассерты `test_frontend.py` поведенческими;
  текстовыми оставить инварианты: порядок подключения скриптов в
  `index.html`, CSP-требования, отсутствие inline-обработчиков/`style.cssText`.

### 3. (Опционально) ES-модули вместо classic-скриптов

Сейчас `app/static/js/*.js` — обычные скрипты в общем глобальном контексте,
`wire.js` загружается последним. Это сознательно выбранный путь без сборщика.
Если понадобится строгая изоляция/декларативные зависимости — отдельный
будущий переход на `type="module"` + import/export (потребует аккуратной
работы с общим состоянием и порядком загрузки). Guard дублей top-level имён,
Node-smoke и `js_unit_tests.js` уже страхуют текущий вариант.

### 4. (Опционально) Поднять coverage-порог дальше

В 7.8.4 порог в CI поднят `75 → 80` (фактически ~85%; добавлены тесты
API-роутеров и модулей healthcheck/serve/validator/control/backups/config_store).
Следующая цель — 85–90%. Узкие места (`--cov-report=term-missing`):

- `app/update.py` (~74%), `app/lists.py` (~68%), `app/config_schema.py` (~72%),
  `app/awg_update.py` (~79%);
- `app/backups.py` / `app/fsutil.py` (~81–85%), `app/upgrades.py` (~84%),
  отдельные роутеры (`routers/presets.py`, `routers/updates.py`).

## Уже закрыто (для контекста)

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
