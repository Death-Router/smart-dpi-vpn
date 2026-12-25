# Отложенные хвосты (TODO / backlog)

Актуально на 25.12.2026 (версия панели 7.8.3).
Здесь зафиксировано то, что сознательно отложено «на потом».

## Надо будет доделать

### 1. Проверка типов (mypy): расширить на tools/* и ужесточить режим

Базовый уровень внедрён в 7.8.3: `[tool.mypy]` в `pyproject.toml` (щадящий
режим: `files = ["app"]`, `ignore_missing_imports`, без strict), шаг `Types`
в CI (`mypy`) и `mypy` в `requirements-dev.txt`; 42 замечания в `app/`
исправлены без изменения поведения.

Что осталось:

- добавить в проверку `tools/vpn-core/vpn_core.py`,
  `tools/retry-relay/retry_relay.py`, `tools/vpn-dns-proxy/vpn_dns_proxy.py`
  и `packaging/scripts/vless-tool.py` (пробный прогон `mypy` по первым трём:
  31 замечание в 3 файлах — сначала закрыть их, потом добавить в `files`);
- постепенно ужесточать режим по модулям: `check_untyped_defs`,
  `disallow_untyped_defs` (сначала для полностью аннотированных:
  `config_schema.py`, `config_model.py`, `strategies.py`, `auth.py`,
  `fsutil.py`);
- после этого можно поднять общий уровень до `check_untyped_defs = true`.

### 2. Фронтенд-тесты: расширять поведенческие (Node VM)

В 7.8.3 добавлены `tests/js_unit_tests.js` + `test_js_runtime.py`:
чистые функции (`fmtVpnTtl`, `fmtAgo`, `fmtBytes`, `fmtSince`, `fmtMtime`,
`vpnServerSearchText`, `vpnSourceCaption`, `vpnRegistrySourceBadge`,
`encodeBasicAuth`) и `renderStatus` на DOM-заглушке с реестром элементов по
id. Текстовая проверка `tests/test_frontend.py` (tree-sitter + подстроки)
остаётся.

Что осталось:

- перенести на DOM-заглушку рендеры списков/плиток: `renderVpnRegistry`,
  `renderVpnLists`, `renderListList`, `renderIndices`/`renderIndicators`
  (system.js), `renderVpnSettingsSummary` — проверять состав/классы/тексты
  узлов, а не подстроки исходника;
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

В 7.8.3 порог в CI поднят `70 → 75` (фактическое покрытие ~76%, 7.8.2/7.8.3).
Следующая цель — 80%. Узкие места (`--cov-report=term-missing`):

- `app/healthcheck.py` (~54%), `app/routers/vpn_lists.py` (~52%),
  `app/routers/awg.py` (~62%), `app/validator.py` (~70%);
- `app/strategies.py` (~73%), `app/update.py` (~74%),
  `app/config_store.py` (~74%), `app/serve.py` (~74%).

## Уже закрыто (для контекста)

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
