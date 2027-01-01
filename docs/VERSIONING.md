# Версионирование smart-dpi-vpn

Единственный источник версии панели — `WEB_VERSION` в `app/version.py`.
Формат — SemVer: `MAJOR.MINOR.PATCH` (старшая.средняя.младшая).
`APP_REVISION` (git-хэш сборки) идёт отдельно и на номер версии не влияет.

## Правила повышения

| Часть | Когда повышается | Примеры |
|---|---|---|
| **MAJOR** (старшая) | кардинальное изменение: добавление или удаление модулей/подсистем проекта, несовместимая смена архитектуры | новый модуль реестра `vpn_registry`; перенос L4-детектора в `vpn-core` с удалением `vpn-smart`; удаление Amnezia Premium; удаление legacy XRAY UI |
| **MINOR** (средняя) | новый функционал в существующих модулях (код/API/протоколы/настройки) | настройки классификации и таймаутов; GeoIP-исключения; импорт AWG; «Восстановить штатный интернет»; Hysteria2 и Clash YAML; плитки серверов и действие `deactivate`; загрузка YAML-файла |
| **PATCH** (младшая) | правки UI (тексты, вёрстка, подсказки, фильтры), исправления багов, мелкие правки кода без новой функциональности | порт DNS 5354; half-close timeout в retry-relay; `both_fail` убирает learned; скрытие пустой `dialog-extra`; строка поиска и фильтр плиток |

- Документация и чисто стилевые правки без изменения поведения версию не меняют.
- Если изменение подпадает под несколько уровней — повышаем по старшему.
- MAJOR сбрасывает MINOR и PATCH в 0 (`2.3.4 → 3.0.0`), MINOR сбрасывает PATCH (`2.3.4 → 2.4.0`), PATCH увеличивается на 1 (`2.3.4 → 2.3.5`).
- Номер версии повышается в том же коммите/деплое, что и само изменение.
- Новая кнопка/поле/вкладка в UI без изменения API и логики — PATCH; новая функциональность в API/ядре/протоколе — MINOR.

## Как менять

1. Правим код/UI.
2. Поднимаем `WEB_VERSION` в `app/version.py` — вручную или `python3 scripts/bump_version.py patch|minor|major`.
3. Проверяем `tests/test_version.py` и обычные тесты.
4. После деплоя `/api/version` → `web_version`, в шапке панели — новое значение.

## Как получена версия 5.7.0 (22.12.2026, HEAD f82fd20)

Последняя явно выставленная версия — `1.1.0` (коммит `1b9c0d0`, 19.12.2026).
С тех пор накопилось 47 коммитов; если применять правила по порядку:

**MAJOR (4) → 5.0.0**

- `4937625` — L4-детектор перенесён в `vpn-core`, `vpn-smart`/`dst_vpn` удалены → 2.0.0
- `c0517c3` — новый модуль реестра серверов (`vpn_registry`, `servers.json`/`sources.json`) → 3.0.0
- `ef55a36` — удалён legacy XRAY UI → 4.0.0
- `3d6d787` — удалена Amnezia Premium → 5.0.0

**MINOR (7) после последнего MAJOR → 5.7.0**

- `256b40b` — настройки классификации/таймаутов → 5.1.0
- `8297592` — остальные настройки (TTL, L4, skip_suffixes, пинги и т.д.) → 5.2.0
- `68bbb47` — GeoIP-исключения → 5.3.0
- `6e84812` — загрузка недоступной напрямую подписки через socks → 5.4.0
- `cf28844` — плитки серверов + `deactivate` → 5.5.0
- `f353e91` — Clash/Mihomo YAML + Hysteria2 → 5.6.0
- `f82fd20` — загрузка YAML-файла из панели → 5.7.0

Остальные коммиты после 1.1.0 — PATCH/UI-правки, фиксы, документация, стиль; они не меняют минорную цифру (в реальной истории дали бы 5.7.x до следующего MINOR). Оценка приблизительная: спорные UI-фичи (например, кнопка «Очистить автоматические» или фильтр плиток) можно считать и PATCH, и MINOR.

## Дальше

Текущая версия — `WEB_VERSION` в `app/version.py`. После базовой линии `5.7.0`:
UI/багфикс → `5.7.1` (первым таким патчем стала актуализация устаревшего
`test_status_tunnel`), `5.7.2` — flock для state.json (багфикс).
`6.0.0` — декомпозиция `app/main.py` на `app/routers/*` (+12 модулей → MAJOR).
`6.0.1` — фикс контекста роутеров (PATCH). `7.0.0` — `app/static/app.js` разбит
на 13 модулей `app/static/js/*.js` (добавлены модули → MAJOR; логика/UI без изменений).
`7.1.0` — удалены legacy-маршруты `/api/xray/*` (кроме health и versions),
документация синхронизирована (MINOR: изменение кода). `7.1.1` — хвосты:
удалены мёртвые методы XrayManager, coverage-порог в CI, JS runtime-smoke
(PATCH). `7.1.2` — кнопка «убрать» в learned/hopeless перенесена к тексту
строки; в документации заведён `docs/BACKLOG.md` с отложенными хвостами
(PATCH/UI). `7.1.3` — «убрать» заменена на красный значок ✕; крестики удаления
в списках/пресетах/стратегиях тоже красные (PATCH/UI). `7.1.4` — upstream:
`install.sh` не перезаписывает уже установленные AWG-бинарники (PATCH).
`7.2.0` — у плиток без страны кнопка «страна не определена»; по нажатию
GeoIP конкретного host через `vless-tool geo-ip`, обновляется только эта
запись (MINOR: новый функционал). `7.3.0` — HWID-заголовки и fallback
User-Agent для мультиклиентских подписок; `7.3.1` — UA для HWID-подписок;
`7.4.0` — авто-HWID для подписок из панели; `7.5.0` — DNS-мониторинг;
`7.5.1` — DNS-повторы/fallback; `7.5.2` — фикс проверки Telegram;
`7.6.0` — автоназвание подписки из `Profile-Title`; `7.6.1` — label плитки
подписки; `7.6.2` — `--hwid` при активации VLESS/Hysteria2.
`7.6.3` — hostname-эндпоинты (Hysteria2 `eu125.cdn77.icu` и т.п.) резолвятся
в A-записи и попадают в `vpn_endpoints`/`nozapret` до первого QUIC-пакета:
`vless-switch` запускает `vpn-core.service` перед стартом нового конфига;
`collect_endpoints` резолвит домены с TTL-кэшем в state (PATCH).
`7.7.0` — исправления по ревью: пароль панели ≥12 и опциональный HTTPS
(`WEB_TLS_CERT`/`WEB_TLS_KEY`), валидация обновлений (awg-update, sing-box
checksums, проект по коммиту с retention), вырезание AWG-хуков, валидация
доменов и разделение geo/skip, `file://`-подписки только из
`/var/lib/smart-dpi-vpn/vpn/subscriptions/`, CSRF/лимиты тела, лимиты соединений
и кэшей retry-relay, retention бэкапов `vless-switch`, актуализация docs
(MINOR: новые TLS-переменные и CLI-валидаторы).
`7.7.1` — гонка ping и GeoIP: `ping_servers` сохранял реестр из снимка,
сделанного до долгого пинга, и затирал страну/избранное/актив, определённые
во время пинга (плитка показывала «Страна: Россия», но оставалась
«страна не определена»). Теперь ping применяет только `ping`/`ping_at`
поверх свежего реестра под `_LOCK` (PATCH).
`7.7.2` — шумные логи: события retry-relay и ошибки попыток переведены
в DEBUG (остаются в `events.jsonl`/`status.json`), `install.sh` ставит
лимит journald (`SystemMaxUse=200M`, `MaxRetentionSec=14day`) и `maxsize 50M`
для `/var/log/syslog` в logrotate (PATCH).
`7.7.3` — `update-project.sh`: при неудаче прямого `curl` (подмена DNS/
блокировка GitHub) архив скачивается через VLESS socks `127.0.0.1:10809`
(`--socks5-hostname`, override `UPDATE_PROJECT_SOCKS`), прямой запрос
получил `--connect-timeout 10`; тест в `test_scripts.py` (PATCH).
`7.7.4` — сборка панели без зависимости от сети при обновлении кода:
`ARG/ENV APP_REVISION` перенесены после `pip install` (кэш apt/pip
сохраняется), добавлены `ARG APT_MIRROR`/`PIP_INDEX_URL`/`PIP_EXTRA_INDEX_URL`/
`PIP_TRUSTED_HOST` с пробросом из `install-panel.sh` (и прокси-переменных);
`update-project.sh` получил `--image-tar <file>` и `--skip-panel` для
офлайн-обновления; тесты и docs/INSTALL.md (PATCH).
`7.8.0` — зеркала/прокси для автообновления из панели: `update-project.sh`
читает и экспортирует `/etc/default/smart-dpi-update` (`UPDATE_PROJECT_ENV`);
`install.sh` кладёт шаблон 0600. Добавлен `--source-tar` для локального
архива исходников — полностью офлайн-обновление вместе с `--image-tar`.
Тесты и docs/INSTALL.md (MINOR: новый функционал).
`7.8.1` — исправления по ревью 7.8.0: «Отключить»/«Восстановить штатный
интернет» больше не отменяются watchdog'ом и автообновлением подписок
(`vless/active=off` → `health_check`/`failover`/`refresh_subscription` не
поднимают туннель); `/api/vpn/restore-internet` идёт через `deactivate_vpn`
(active→reserve в реестре, иначе UI снова показывал сервер активным); лимит
Basic Auth проверяет креды до 429 и вытесняет только самый старый ключ (за
docker-proxy все клиенты видят один IP); URL подписок и `vless://`-ссылки
передаются host-скриптам файлом 0600 (`vless-switch.sh link <file>`), а не
через argv; `url_hint` без userinfo; `detect_bind_ip` в `install-router.sh`
берёт LAN-интерфейс, а не WAN; права 0600 на state/settings/manual/hopeless,
лок в `save_settings`, prune бэкапов `hopeless.txt`, RLock реестра, DEBUG для
клиентских RST в retry-relay (PATCH). Регрессионные тесты —
`tests/test_review_fixes.py`.
`7.8.2` — остаток техдолга по ревью 7.8.0: tombstone удалённых серверов
подписок (`deleted.json`: `delete_server` + `merge_subscription`, снимается,
когда сервер пропал из подписки или удалён источник; `remove_source` чистит) —
плитка больше не воскресает при refresh; единый атомарный снимок реестра
`registry.json` (servers+sources, `servers.json`/`sources.json` остаются
зеркалами; `_load` выбирает согласованный источник по mtime); URL подписки
больше не попадает в argv и во внутренних вызовах: `vless-tool.py`
`_fetch_via_socks` передаёт URL/заголовки curl через `-K`-конфиг 0600,
`vless-switch.sh` отдаёт `vless-tool.py` исходный `$ARG` (файл), `cmd_link`
читает ссылку из файла; правило «панель закрыта с WAN» переехало в проект:
`packaging/scripts/panel-guard.sh` (`apply/check/remove`, таблица
`inet sddpi_guard`, `/etc/nftables.d/15-sddpi-guard.nft`, порт из `.env`,
WAN_IF из `split.env`) — ставится `install.sh install` и `install-panel.sh`,
новый пункт `install.sh check` (PASS=20). Тесты и docs/INSTALL.md (PATCH).
`7.8.3` — техдолг из `docs/BACKLOG.md`: внедрён mypy (щадящий режим,
`[tool.mypy]` для `app/`, шаг `Types` в CI, `requirements-dev.txt`) — исправлены
42 замечания типов в 10 модулях без изменения поведения (xray/failover,
services, update rollback, vpn_registry, upgrades, awg_update, presets,
routers/presets, main); фронтенд получил поведенческие Node-тесты
`tests/js_unit_tests.js` (чистые `fmt*`, `vpnServerSearchText`,
`vpnSourceCaption`, `encodeBasicAuth`, `renderStatus` на DOM-заглушке);
порог покрытия поднят 70 → 75 (фактически ~76%); `docs/BACKLOG.md`
актуализирован (PATCH).
`7.8.4` — техдолг из `docs/BACKLOG.md` (продолжение): mypy расширен на
host-инструменты — `tools/vpn-core/vpn_core.py`, `tools/retry-relay/retry_relay.py`,
`tools/vpn-dns-proxy/vpn_dns_proxy.py`, `packaging/scripts/vless-tool.py`
(48 замечаний исправлено: типы кэшей/словарей/счётчиков, `DnsProxy` —
`asyncio.DatagramProtocol`, `tls`-словари; `mypy` — 44 файла без ошибок);
Node-юнит-тесты фронтенда расширены DOM-заглушкой: `renderIndicators`,
`renderVpnCore`, `renderVpnSettingsSummary`, `renderVpnLists`,
`renderVpnRegistry` (счётчики, источники, плитки, поиск, скрытие фильтром);
покрытие поднято 75 → 80 (фактически ~85%) — добавлены тесты API-роутеров
(config, presets, backups, split, lists, awg, updates, xray, vpn_servers,
vpn_lists, vpn_settings, system) и модулей (healthcheck, serve, validator,
control, backups, config_store); `docs/BACKLOG.md` обновлён (PATCH).
`7.8.5` — техдолг из `docs/BACKLOG.md` (продолжение): mypy ужесточён —
`check_untyped_defs = true` для всех 44 файлов и
`disallow_untyped_defs = true` для полностью аннотированных `app.auth`,
`app.fsutil`, `app.config_schema`, `app.config_model`, `app.strategies`,
`app.validator` (ошибок 0); покрытие 80 → 85 по порогу (фактически ~89%) —
добавлены тесты `app/update.py` (94%: download/extract/checksums/архетипы/
preflight/юниты/reload/откат/бэкапы), `app/lists.py` (94%: CRUD/бэкапы/
корзина/ошибки), `app/config_schema.py` (~96%: все типы `validate_value`,
`param_meta`), `app/awg_update.py` (~98%: валидаторы, релизы GitHub,
лог/ошибки/конкурентный запуск); `docs/BACKLOG.md` обновлён (PATCH).
`7.8.6` — техдолг из `docs/BACKLOG.md` (п.4): порог покрытия поднят `85 → 90`
(фактически ~91%) — добавлены тесты `app/split.py` (статус/логи/health/
действия, ошибки, отсутствующие каталоги), `app/vpn_settings.py` (валидация
всех типов, geo-статус), `app/backups.py` (архивы, безопасная распаковка,
replace_data_root, ошибки), `app/routers/updates.py` (кэш, устаревшие данные,
ошибки), `app/vpn_registry.py` (sync link/subscription, due_sources,
auto-refresh, ping/speed, GeoIP), `app/upgrades.py` (check_* всех компонентов,
статус/лог/очистка, запуск компонентов, отказы, конкурентность);
`docs/BACKLOG.md` обновлён (PATCH).
`7.8.7` — техдолг из `docs/BACKLOG.md` (п.1): `disallow_untyped_defs = true`
включён глобально для всех 44 проверяемых файлов вместо overrides для
6 модулей; аннотированы оставшиеся 79 функций в 18 файлах (`app.vpn_registry`,
`app.xray`, `app.github`, `app.awg_update`, `app.vpn_settings`,
`app.vpn_lists`, `app.split`, `app.update`, `app.services`, `app.backups`,
`app.upgrades`, `app.main`, `app.routers.presets`, `app.routers.vpn_servers`,
`tools/vpn-core`, `tools/retry-relay`, `tools/vpn-dns-proxy`,
`packaging/scripts/vless-tool.py`); mypy — 0 ошибок, `docs/BACKLOG.md`
обновлён (PATCH).
`8.0.0` — фронтенд переведён на ES-модули (`type="module"` + `import`/`export`):
все 13 файлов `app/static/js/*.js` получили явные экспорты и импорты, в
`index.html` осталась одна точка входа `wire.js` как module-скрипт; общее
изменяемое состояние (`busy`, `refreshSeq`, `configLoaded`, `loadedContent`,
`authOverride`, `versionData`, `schemaDraft`, фильтры, `splitLoaded`)
меняется через экспортируемые сеттеры/хелперы, а не присваиванием чужих
глобальных переменных; обёртка `showTab` для Smart VPN вынесена в локальную
функцию `wire.js`; добавлен `app/static/js/package.json` (`"type": "module"`)
для Node-тестов; `tests/js_runtime_smoke.js` и `tests/js_unit_tests.js`
переведены на dynamic import, `tests/test_frontend.py` проверяет module-скрипт,
разрешение всех импортов и достижимость всех модулей из `wire.js`;
`docs/BACKLOG.md` обновлён (MAJOR: смена архитектуры фронтенда).
`8.0.1` — DOM-тесты оставшихся рендеров фронтенда в `tests/js_unit_tests.js`:
`renderListList` / `renderListEdit` / `renderListModal`,
`renderPresetList` / `renderPresetPreview` / `renderPresetEdit`,
`renderStrategyList` / `renderStrategyImport`, `renderBackupTabs` /
`renderBackupBody` (все вкладки), `renderSchemaBody`, `renderServices`;
DOM-заглушка расширена динамическими id, синхронизацией classList/className,
очисткой textContent/innerHTML, событиями click, `fetchMock`/`withFetch` и
асинхронным запуском тестов; `test_frontend.py` проверяет отсутствие
inline-обработчиков и `style.cssText`; `docs/BACKLOG.md` обновлён (PATCH).
`8.1.0` — смена upstream DNS из панели: новая секция в «Диагностике»
(пресеты Яндекс/Cloudflare/Google/Quad9 или свои IP), API
`GET/POST /api/dns/config`, host-скрипт `/usr/local/sbin/dns-config.py`
(валидация IP, сохранение в netplan, применение через `resolvectl dns` без
`netplan apply`, проверка и авто-восстановление `ip rule 0x100` / table 100
через `vless-route-up.sh`, `ip rule add`, `ip route replace`, с откатом DNS
при неудаче); тесты `test_dns_config.py` и UI (MINOR: новый функционал).
`8.1.1` — fix подписок с HWID: `vless-tool._read_text` терял `hwid` при
чтении URL из файла (передача URL не через argv после 7.8.2), из-за чего
Remnawave-подписки (Geodema Network) получали заглушку «App not supported»;
теперь `_read_text(text, hwid=hwid)`. Заодно убран двойной префикс
«ошибка:» в `last_error` реестра. Тест в `test_vless_tool.py` (PATCH).
`8.1.2` — фикс кэша ES-модулей после обновления через панель (страница
оставалась на «загрузка…» до Ctrl+F5): статика панели отдаётся по
версионированному пути `/static/v/{APP_VERSION}/...` — `index.html` подключает
`/static/v/.../style.css` и `/static/v/.../js/wire.js`, поэтому относительные
`import`'ы модулей получают версию в URL и не берутся из старого кэша; маршрут
`GET /static/v/{version}/{path:path}` отдаёт файлы через `StaticFiles` (404 для
чужой версии); для `/static/*` выставлен `Cache-Control: no-cache`
(перевалидация по ETag); тесты `test_http_app.py`/`test_frontend.py` (PATCH).
`8.2.0` — окно длительных операций (>1 с) с журналом выполняемых команд:
`app/operations.py` (реестр операций, TTL/лимиты, редакция секретов,
журнал команд); middleware в `app/main.py` по `X-Operation-Id` (внутри
Basic Auth) + `GET /api/operations/{id}`; `ServiceControl._run` логирует
запуск/exit code/stdout/stderr/ошибки; `api()` во фронтенде через 1 с
показывает небольшую модалку с логом и опрашивает статус, быстрые
операции (<1 с) окно не открывают; модалка `#operation-overlay` в
`index.html`, стили и крестик/закрытие в `wire.js`; тесты
`test_operations.py`, `test_http_app.py`, `test_frontend.py`,
`js_unit_tests.js` (MINOR: новый функционал).
`8.3.0` — DNS-серверы вынесены в отдельную вкладку Smart VPN → DNS (после
«Настройки»), «Диагностика» снова содержит только проверку Smart VPN:
плитки DNS-серверов как VPN-серверы (`renderDnsServers`: имя, IP, активен/
резерв, проверка/DoT, «Подключить»/«Проверить»/«Удалить»), добавление через
диалог как у подписки, реестр `dns-servers.json` в `dns-config.py`
(`list/add/activate/delete/check`, UDP/53+DoT-проба), API
`/api/dns/servers` и `/api/dns/servers/action`, мониторинг DNS перенесён под
плитки. Тесты и docs (MINOR: новый функционал/UI).
`8.3.1` — мониторинг DNS перенесён из таблиц/матрицы в плитки DNS-серверов:
у каждого IP свои UDP/53 (`ok/total`, среднее мс), DoT/853, вердикт и
аномалии (`домен: SERVFAIL/другой IP`), общая строка «мониторинг: время ·
отказов · других ответов»; таблицы и матрица удалены из HTML/JS/CSS; в
резолверы мониторинга добавлен Google-2 (`8.8.8.8`), «Проверить» на плитке
обновляет и мониторинг. Тесты и docs (PATCH).
`8.3.2` — Zapret2: при переходе на вкладку из другой вкладки сбрасывается
ранее открытая встроенная панель (пресеты/стратегии/списки/бэкапы) и
показывается основной экран Zapret2; плитки пресетов компактные, 6 в строке
на широком экране (адаптив 4/3/2), действия вынесены на нижнюю строку плитки.
Тесты `test_frontend.py` (PATCH).
`8.3.3` — уточнение поведения Zapret2: при переходе на вкладку с другой
вкладки автоматически открываются пресеты (`showInlineView("preset-view")` +
`loadPresets()` в `wire.js`), а не основной экран; тест `test_frontend.py`
(PATCH).
`8.3.4` - конвертер пресетов (`winws2-to-nfqws2.awk`): Windows-фильтры по
приложению (`--applist=...`, `--filter-applist=...`) больше не вызывают
`refusing: unknown nfqws2 option(s)` и не ломают импорт пресетов с game
filter. Определения `--applist` отбрасываются с отчётом; стратегии с
`--filter-applist` остаются в выводе, но помечаются
`--filter-mark=0xdeadbeef/0xffffffff` (nfqws2 не умеет фильтровать по
процессу, а простое удаление фильтра превратило бы «только эта программа»
в «весь трафик»); нумерация профилей сохраняется. Проверено на всех 142
пресетах Zapret2 GUI. Тесты `scripts/test-preset-converter.sh`,
`PATCHES.md` (PATCH).
`8.3.5` - DNS-плитки Smart VPN → DNS: кнопки действий прижаты к нижней
границе плитки (`.dns-tile .vpn-tile-actions { margin-top: auto; }`), поэтому
в строке они выровнены независимо от длины мониторинга; тест
`test_frontend.py` (PATCH).
`8.4.0` - DNS-ядро SmartDNS (Release48.5) и вкладка DNS в главном меню
(между «Действия» и Zapret2). Реестр DNS-серверов получил протоколы
UDP/TCP/DoT/DoH/DoQ/DoH3 (`protocol` + `servers`, старый `ips` мигрирует в
DoT с сохранением id); добавление через модальную форму с выбором протокола,
проверка выбранным протоколом через временный SmartDNS, подключение —
генерация `/etc/smart-dns/smartdns.conf` + переключение systemd-resolved на
127.0.0.1:5300 с проверкой готовности и откатом, сохранением policy routing.
Новый `smart-dns.service`, `install-smartdns.sh` (пиннутый релиз + sha256,
`socks5` fallback), обновлены install.sh (установка/удаление/check),
API `/api/dns/servers*`, фронтенд и тесты (MINOR: новый функционал).
`8.4.1` - индикатор DNS в шапке панели (`app/services.py`): учитывает
активный профиль SmartDNS и его протокол (DoT/DoH/DoQ/DoH3 — ok, UDP/TCP —
без шифрования), а не только флаг `+DNSOverTLS` у systemd-resolved (который
теперь выключен, т.к. шифрование делает SmartDNS). `_dot_indicator` и нижний
индикатор DNS используют общий `_dns_state`; legacy-fallback на resolved/DoT
сохранён; тесты `test_services.py` (PATCH).
`8.5.0` - форма добавления DNS-сервера как в YogaDNS: отдельное поле
IP-адреса и порта (`host_ip` → SmartDNS `-host-ip`; для DoH/DoH3 порт
переносится в URL, имя/SNI остаётся из URL), поле Hashes — SPKI pin SHA-256
(base64 или 64 hex → `pins`/`-spki-pin`, можно несколько), флаг
«DNSSEC Supported» (`dnssec`, метаданные профиля), кнопка «Проверить» для
черновика (`dns-config.py probe`, `POST /api/dns/servers/test`). Поля
сохраняются в реестре и участвуют в генерации SmartDNS-конфига; плитки
показывают IP-переопределение/SPKI/DNSSEC. Тесты `test_dns_config.py`,
`test_frontend.py` (MINOR: новый функционал).
`8.6.0` - SmartDNS добавлен в «Обновления компонентов»: `check_smartdns`
(GitHub `pymumu/smartdns` releases/latest, версия из `/opt/smartdns/VERSION`),
`UpgradeRunner` скачивает/ставит релиз через `install-smartdns.sh --ref ...
--sha256 <digest из GitHub API>` (fallback из исходников) и перезапускает
`smart-dns`; `install-smartdns.sh` научился `--ref latest|ReleaseXX` и
`--sha256`, берёт digest ассета из GitHub API (socks fallback сохранён).
Стандартный apt пакет smartdns (46.1) не подходит: в нём нет DoQ/DoH3;
наш бинарник apt не обновляет. Тесты `test_upgrades.py`,
`test_coverage_round2.py` (MINOR: новый функционал).
`8.6.1` - `install-smartdns.sh` ставит бинарник атомарно (временный файл +
`mv -f`), чтобы не получить ETXTBSY при обновлении запущенного `smart-dns`;
проверено на роутере: при недоступности GitHub напрямую скачивание релиза
идёт через socks VLESS, sha256 сверяется с digest GitHub API (PATCH).
`8.7.0` - импорт DNS-списков из сети в стиле YogaDNS: кнопка «Из сети» в
вкладке DNS, модалка с URLs списков (yogadns resolvers.md + DNSCrypt
v3/public-resolvers.md), тестовым доменом и «серверов одновременно»;
`dns-config.py fetch-list` скачивает через curl + socks-фолбэк, парсит
`sdns://` stamps (UDP/DoT/DoH/DoQ) с DNSSEC-флагом, помечает неподдерживаемые
DNSCrypt/relay/ODoH; UI показывает таблицу с отметками, «проверить
отмеченные/все» (через `probe --test-domain`), «импортировать отмеченные»;
API `/api/dns/servers/fetch-list`. Hashes stamp не подменяют SPKI pin
SmartDNS. Тесты `test_dns_config.py`, `test_frontend.py` (MINOR: новый
функционал).
`8.7.1` - в строку версий в шапке панели добавлен SmartDNS
(`GET /api/smartdns/versions`: версия из `/opt/smartdns/VERSION`, fallback
`smartdns -v`, статус `smart-dns`; `loadSmartdnsVersion` в `upgrades.js`,
обновляется после апгрейдов); `#smartdns-versions`. Тесты
`test_dns_config.py`, `test_frontend.py`, `test_routers.py` (PATCH).
`8.7.2` - причёсывание DNS-вкладки: при входе на вкладку DNS
автоматически проверяются только плитки без `last_check`
(`POST /api/dns/servers/check-unchecked` → `dns-config.py check-unchecked`,
параллельно до 4 профилей; уже проверенные не трогаются); лог мониторинга
(`8.8.8.8 · UDP/53 9/9 …`) убран из плиток — добавлена кнопка «Лог» с
модалкой (проверка профиля по endpoint'ам + мониторинг резолверов).
Тесты `test_dns_config.py`, `test_frontend.py`, `test_routers.py` (PATCH).
`8.7.3` - DNS-плитки: строка «проверен …» красится по статусу проверки и
мониторинга (`ok` зелёный, `info`/другой IP синий, `warn`/подозрительно
янтарный, `down` красный) с тем же цветовым кодом строк в модалке «Лог»;
кнопки «Подключить/Проверить/Лог/Удалить» заменены компактными иконками
(`✓`, `⟳`, `☰`, `✕`) с title/aria-label. Тесты `test_frontend.py` (PATCH).
`8.7.4` - вкладка «Действия» (`panel-control`) убрана; лента/журнал действий
перенесена в панель «Статус служб» под строку статуса и кнопок
(«Восстановить штатный интернет»/«Обновить статус»), ширина фрэйма равна
ширине этой строки (`width:100%`, `box-sizing:border-box`, компактная высота);
первой вкладкой главного меню и вкладкой по умолчанию стала DNS
(`panel-dns active`, `activeTab()` fallback, загрузка `loadDnsServers(true)`
на старте). Тесты `test_frontend.py` (PATCH).
`8.7.5` - журнал действий в панели статуса перенесён под список служб
(`services-head → services-groups → action-log → services-indicators`),
ширина 100% по строке статуса, `min-height:64px` / `max-height:120px`;
тест `test_frontend.py` (PATCH).
`8.7.6` - журнал действий в панели статуса — отдельная правая колонка под
строкой «обновлено … Восстановить штатный интернет … Обновить статус»:
`.services` — grid `minmax(0,1fr) max-content`, `.services-head` —
`display: contents`, `.services-head-right` и `.action-log` во второй колонке
(ширина лога равна ширине строки статуса, `contain: inline-size`), слева
`services-groups`, индикаторы на всю ширину снизу; адаптив ≤1100px в одну
колонку. Тест `test_frontend.py` (PATCH).
`8.7.7` - строка мониторинга DNS вместо «выборочных отказов / других
ответов» показывает количество плиток по статусам цветами строки
«проверен»: `мониторинг: ЧЧ:ММ:СС · N(зел.) / N(син.) / N(янт.) / N(красн.)`
(нулевые не выводятся, порядок ok/info/warn/down, tooltip с расшифровкой,
`(кэш)` сохраняется); `dnsMonitorStatusCounts`/`dnsTileLogStatus`, CSS
`.dns-mon-count.*`. Тесты `test_frontend.py` (PATCH).
`8.7.8` - шапка DNS-вкладки в одну строку: заголовок+счётчик, SmartDNS-инфо
(`dns-servers-info`), строка мониторинга и кнопки «Из сети/Добавить/Обновить»
в одном flex-ряду `.sv-panel-head.dns-panel-head` (`flex-wrap: nowrap`,
инфо сжимается с ellipsis, кнопки compact). Тест `test_frontend.py` (PATCH).
`8.7.9` - в шапке DNS кнопки перенесены в начало строки, порядок
`Добавить → Обновить → Из сети`, затем счётчик, SmartDNS-инфо и мониторинг;
тест `test_frontend.py` (PATCH).
`8.7.10` - в шапке DNS кнопки в начале строки в порядке
`Добавить → Из сети → Обновить` (Обновить последняя); тест
`test_frontend.py` (PATCH).
`8.7.11` - высота фрэйма DNS-вкладки ровно под плитки: `#dns-view
{ min-height: 0; height: auto; }` (убрано пустое место от общего
`.split-view { min-height: 320px; }`); max-height/скролл при многих плитках
сохранён. Тест `test_frontend.py` (PATCH).
`8.7.12` - шапка: кнопка обновлений подписана `Update`, кнопка пароля —
только значок `🔑` (`title`/`aria-label`), строка версий компонентов
перенесена в `.brand-title-row` сразу после кнопки Update, всё в одну строку
(`flex-wrap: nowrap`, subtitle с ellipsis). Тест `test_frontend.py` (PATCH).
`8.7.13` - убрана кнопка «Обновить статус» из панели «Статус служб»:
статус обновляется автоматически (`setInterval(loadServices, 8000)`),
в шапке остались метка «обновлено …» и «Восстановить штатный интернет».
Тест `test_frontend.py` (PATCH).
`8.7.14` - актуализированы службы и подписи панели: из `UNITS` убран
удалённый `vpn-smart.timer` («TSPU-детектор»), добавлена `smart-dns`
(«SmartDNS · DNS-ядро 127.0.0.1:5300»), уточнены описания `dnsmasq` и
`systemd-resolved`; UI-подсказка `dns_mode=direct` упоминает SmartDNS вместо
DoT, «TSPU-детектор» заменён на «VPN-ядро», «XRAY» — на VLESS/Smart VPN.
Тесты `test_services.py`, `test_frontend.py` (PATCH).
`8.8.0` - SQLite v4 подключена к API/UI и рабочему применению: пресеты
(`/api/presets*`, включая применение через `current_strategy`), списки целей
(`/api/lists*`, таблицы-справочники `target_lists*`) и рабочий набор
стратегий читаются/пишутся через `app/db_store.py`; импорт/синхронизация
инкрементально обновляют БД, сохранение списка перематериализует
`current_strategy`, ошибки материализации откатывают конфиг и рабочее
состояние; при отсутствии БД остаётся файловый fallback. Тесты
`tests/test_db_migration.py`, `tests/test_db_store_api.py` (MINOR).
`8.8.1` - после деплоя 8.8.0 исправлен кэш рендера пресетов
(`_CACHE_EPOCH`/инвалидация при записи), список пресетов прогревается на
старте панели и повторные запросы не рендерят 546 пресетов заново; ruff/тесты
зелёные (PATCH).
`8.8.2` - миграция SQLite выставляет права 0600 на `zapret2.sqlite3` и
`-wal`/`-shm` (включая автопересборку БД при старте панели); на роутере
права уже исправлены (PATCH).
`8.8.3` — фикс «зависшего» обновления через панель: первичная миграция
SQLite v4 (390 пресетов, 476k строк списков) занимала ~2 мин и блокировала
старт панели; healthcheck был unhealthy, `install-panel.sh` ждал 90 с и всё
равно печатал «Готово», а браузер висел с `Failed to fetch`. В
`db_migrate.migrate_presets` добавлены `verify=False` (стартовый
`ensure_ready` не дублирует verify_database/asset_refs/list_content и
candidate-конфиги) и `workers` (параллельная конвертация пресетов через
`ThreadPoolExecutor`); `_classify_list_item` не вызывает `ipaddress` для
доменных строк; `db_store.ensure_ready` передаёт `verify=False`,
`workers=min(4, cpu)` и логирует время; `install-panel.sh` ждёт healthy до
300 с и падает с кодом 1 + хвостом `docker logs` при неудаче;
`waitPanelReload` показывает «ждём N с» и на время рестарта подавляет
ошибные тосты (`setPanelRestarting`); исправлены mypy-ошибки в
`db_migrate.py`/`db_store.py`; тесты `test_db_migration.py`,
`test_frontend.py`, `test_scripts.py`, `js_unit_tests.js` (PATCH).
Далее: UI/багфикс → `8.8.4`, новый функционал → `8.9.0`,
добавление/удаление модуля → `9.0.0`.
`9.8.0` — переезд путей `/etc/amnezia`, `/var/lib/amnezia`,
`/var/backups/amnezia-split` в неймспейс `smart-dpi-vpn` с совместимыми
симлинками этапа 1 (`migrate-legacy-paths.sh`, запускается из `install.sh`,
`install-panel.sh`, `install-router.sh`); двойной allowlist путей в host-agent.
`9.8.1` — при свежей установке `/var/lib/smart-dpi-vpn` и
`/var/backups/smart-dpi-vpn` создаются с правами `700` (PATCH).
`9.8.2` — `vpn-core` не откатывается на legacy `state.json`, если SQLite
существует, но временно недоступна (только при реально немигрированной БД);
`prune-old-backups.sh` расширен на новые типы бэкапов (снимки конфигов,
`split.env.*`, `netplan-dns-*`, `awg-bin-*`, `legacy-conflicts-*`,
`state.json.pre-v*`, `paths-pre-*.tar.gz` и др.); `awg-quick` переведён на
`/etc/smart-dpi-vpn/awg/awg0.conf` в бандле и при установке/обновлении
(`patch-awg-quick.sh`) — подготовка к удалению `/etc/amnezia` на этапе 2;
тесты `test_vpn_core.py`, `test_awg_quick_patch.*`, `test_prune_backups.sh`
(PATCH).
`9.8.3` — чистка после переезда путей: `SplitMonitor` больше не пишет в
`hopeless.txt` (ручной список только через SQLite/`vpn_lists`), `_tspu()`
читает цели из БД вместо удалённых runtime-каталогов; миграция v9→v10 при
битом/нечитаемом `state.json` или `hopeless.txt` откатывается (schema
остаётся v9, legacy-fallback работает), а не ставит маркер SQLite; индикатор
списков в `services` при ошибке SQLite показывает нули вместо устаревшего
`state.json`; подписи AWG в UI — `AmneziaWG`; интеграционный тест
`migrate-legacy-paths.sh` (`test_migrate_legacy_paths.sh`, `MIGRATE_ROOT`)
(PATCH).
`9.8.4` — остатки файлового состояния осознанно закреплены как runtime-кэши и
секреты (`vless/health.json`, `upgrades.json`/`upgrades_check.json`,
`auth.json`) с обоснованием в `docs/STORAGE.md`; убраны упоминания Amnezia
Premium из `app/xray.py` (переименован `vpn_state`), `app/split.py` и
`vless-switch.sh`; актуализирован `docs/CURRENT-STATE.md` под 9.8.x,
schema v10 и новые пути (PATCH).
`9.8.5` — добавлен read-only `packaging/scripts/preflight-stage2.sh` для
проверки готовности к этапу 2 (10.0.0): версия исходников ≥ 9.8.4, старые
пути-симлинки, новые файлы/каталоги и права `700`, патч `awg-quick`, SQLite
schema 10 + маркер `vpn_core_runtime.storage=sqlite`, базовые сервисы и
транспортный юнит, отсутствие legacy-путей в systemd-юнитах; тесты
`tests/test_preflight_stage2.sh` / `tests/test_preflight_stage2.py` (PATCH).
`10.0.0` — этап 2 переезда путей: удалён `migrate-legacy-paths.sh`,
добавлен `retire-legacy-paths.sh` (удаляет совместимые симлинки
`/etc/amnezia`, `/var/lib/amnezia`, `/var/backups/amnezia-split`,
`/run/amnezia-smart`, алиас `amneziawg -> awg`; переносит `state.json` и
`hopeless.txt` в `/var/backups/smart-dpi-vpn/legacy-stage2-*`); lock
`state.json.lock` переименован в `vpn.lock` (панель, `vpn-core`,
`docker-compose.yml`, установщики); из host-agent, `db.py`, `hostfs.py`,
`vpn-core`, компоуза и установщиков убраны старые пути/fallback-и и
Amnezia Premium; офлайн-бандл больше не содержит `migrate-legacy-paths.sh`;
`preflight-stage2.sh` остаётся только для проверки машин 9.8.x до обновления
(MAJOR: несовместимое удаление legacy-путей/схемы совместимости).
`10.0.1` — `patch-awg-quick.sh` rc=2 (другой формат upstream `awg-quick`)
теперь фатальная ошибка в `awg-update.sh`/`install-amneziawg.sh` с откатом,
а не предупреждение; иначе после удаления `/etc/amnezia` будущее обновление
tools могло оставить AWG без конфига. Актуализирован `docs/BACKLOG.md`;
`docs/CURRENT-STATE-7.md` переименован в `docs/CURRENT-STATE.md` (PATCH).
`10.0.2` — `services.py` больше не читает legacy `state.json` (при отсутствии
DB-loader показывает нули); `prune-old-backups.sh` удаляет pre-v10
SQLite-снимки (`BACKUP_KEEP_PRE_V10=0`) и старые `premium*` каталоги; удалён
устаревший `preflight-stage2.sh` (и тесты), из `install.sh` убраны
cleanup-блоки Premium/vpn-smart (PATCH).
`10.0.3` — `vpn-core` переведён на SQLite-only: удалён файловый fallback
`state.json` (`CoreConfig.state_file`, загрузка/сохранение вне SQLite),
`--vpn-dir` больше не сбрасывает путь БД; тесты `test_vpn_core.py` работают с
временной SQLite schema v10; обновлены `VPN-CORE.md`, `STORAGE.md`,
`CURRENT-STATE.md` (PATCH).
`10.0.4` - офлайн-бандл (`build-image.sh/.ps1`) включает
`retire-legacy-paths.sh`; `install-router.sh` вызывает его только если
роутерный слой уже 10.x (`/usr/local/sbin/vpn-core.py` использует `vpn.lock`),
иначе оставляет legacy-симлинки и предупреждает; тесты бандла и
`docs/INSTALL.md` обновлены (PATCH).
`10.1.0` - security hardening этап 2: контейнер панели запускается от
non-root UID/GID 10001 (`Dockerfile USER`, `user:` в compose/offline-бандле);
новый идемпотентный `packaging/scripts/panel-permissions.sh` (вызывается из
`install.sh`, `install-panel.sh`, `install-router.sh`, входит в офлайн-бандл)
выдаёт права группе 10001: `/var/lib/zapret2` rw владельцу 10001 (setgid-
каталоги, SQLite/WAL/SHM `0660`), чтение state/etc/opt/backups через группу
(`0640`, setgid-каталоги), `vpn.lock`/`.env` `0660`, `secrets/` `2770` и
файлы `0640`, сокет `agent.sock` `0660 root:10001`; host-agent и
host-скрипты (`vless-tool`, `vless-switch`, `awg-hook`, `update-project`,
`install-zapret2`) пишут shared-файлы с `0640`; `vpn-core.service` получил
`UMask=0002`; обновлены тесты (`test_panel_permissions.sh`,
`test_host_agent`, `test_update_coverage`, `test_scripts`) и документация
(MINOR: новый режим изоляции контейнера и контракт прав для обновления).
`10.1.1` - `retire-legacy-paths.sh` идемпотентно останавливает/удаляет
legacy-юниты и скрипты Premium/vpn-smart (`premium-ping.*`,
`premium-collect.*`, `premium-refresh.*`, `vpn-probe.*`, `vpn-smart.*`,
`premium-ping.sh`, `premium-refresh.sh` и др.), а пересозданные ими реальные
каталоги `/var/lib/amnezia`, `/etc/amnezia`, `/var/backups/amnezia-split`
переносит в `legacy-stage2-*` (только при готовой SQLite v10); `install.sh`
перезапускает `vless-client` (`systemctl restart`) вместо no-op `start`, чтобы
после обновления не оставался старый процесс `sing-box` с legacy-путём в
argv (PATCH).
