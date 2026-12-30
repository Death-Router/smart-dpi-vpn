import re
from pathlib import Path

import pytest
import tree_sitter_javascript
from tree_sitter import Language, Parser

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
INDEX = STATIC / "index.html"
JS_DIR = STATIC / "js"
JS_FILES = (
    "core.js", "config.js", "strategies.js", "presets.js", "lists.js",
    "backups.js", "system.js", "vpn-core.js", "vpn-servers.js",
    "vpn-settings.js", "vpn-targets.js", "upgrades.js", "wire.js",
)
STYLE_CSS = STATIC / "style.css"
INNER_HTML_RE = re.compile(r"innerHTML\s*\+?=\s*([^;]+);")
PARSER = Parser(Language(tree_sitter_javascript.language()))


def js_text() -> str:
    return "\n\n".join(
        (JS_DIR / name).read_text(encoding="utf-8") for name in JS_FILES
    )


def test_static_files_are_separate():
    assert JS_DIR.is_dir(), "JS-модули должны лежать в app/static/js"
    for name in JS_FILES:
        assert (JS_DIR / name).is_file(), name
    assert STYLE_CSS.is_file(), "CSS должен лежать в отдельном файле"
    assert {p.name for p in JS_DIR.glob("*.js")} == set(JS_FILES)
    # package.json (type=module) нужен Node-тестам и проверяет ESM-режим .js.
    package = (JS_DIR / "package.json").read_text(encoding="utf-8")
    assert '"type": "module"' in package


def test_js_modules_are_esm_with_resolved_imports():
    """Фронтенд — ES-модули: import/export между файлами, все импорты разрешаются."""
    exports: dict[str, set[str]] = {}
    imports: dict[str, list[tuple[str, str]]] = {}
    for filename in JS_FILES:
        src = (JS_DIR / filename).read_text(encoding="utf-8")
        exports[filename] = set(
            re.findall(
                r"^export\s+(?:async\s+)?(?:function|const|let|class)\s+([A-Za-z_$][\w$]*)",
                src,
                re.M,
            )
        )
        found: list[tuple[str, str]] = []
        for body, target in re.findall(
            r"import\s*\{([^}]*)\}\s*from\s*[\"']\./([^\"']+)[\"']", src, re.S
        ):
            for raw in body.split(","):
                item = raw.strip()
                if not item:
                    continue
                orig = item.split(" as ")[0].strip()
                found.append((orig, target))
        imports[filename] = found
        assert "import " in src, filename
        if filename != "wire.js":
            assert exports[filename], f"нет export в {filename}"

    missing: list[str] = []
    for filename, found in imports.items():
        for orig, target in found:
            if target not in exports:
                missing.append(f"{filename}: нет модуля {target}")
            elif orig not in exports[target]:
                missing.append(f"{filename}: {orig} не экспортируется из {target}")
    assert missing == [], missing

    # Все модули должны быть достижимы из единственной точки входа wire.js.
    seen: set[str] = set()
    stack = ["wire.js"]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(target for _, target in imports[current])
    assert seen == set(JS_FILES), sorted(set(JS_FILES) - seen)


def test_index_references_external_assets():
    html = INDEX.read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/static/v/{{APP_VERSION}}/style.css" />' in html
    scripts = re.findall(r"<script[^>]*>", html)
    assert scripts == [
        '<script type="module" src="/static/v/{{APP_VERSION}}/js/wire.js">'
    ]
    assert "<style>" not in html
    # внутри <script> не должно быть тела (только src)
    for script in re.findall(r"<script[^>]*>(.*?)</script>", html, re.S):
        assert script.strip() == ""


def test_index_version_placeholder_is_replaced():
    from app import main

    html = main.index().body.decode("utf-8")
    assert "{{APP_VERSION}}" not in html
    assert f'<script type="module" src="/static/v/{main.app.version}/js/wire.js">' in html
    assert f"/static/v/{main.app.version}/style.css" in html


def test_app_js_is_valid_javascript():
    for name in JS_FILES:
        script = (JS_DIR / name).read_text(encoding="utf-8")
        tree = PARSER.parse(script.encode("utf-8"))
        assert not tree.root_node.has_error, f"синтаксическая ошибка в js/{name}"


def test_parser_detects_syntax_errors():
    assert PARSER.parse(b"const a = ;").root_node.has_error


def test_innerhtml_is_only_assigned_constants():
    """innerHTML с данными пользователя — XSS. Разрешены только литералы без подстановок."""
    script = js_text()
    assignments = [value.strip() for value in INNER_HTML_RE.findall(script)]
    assert assignments
    for value in assignments:
        assert value in ('""', "''") or re.fullmatch(r"'[^'$+`]*'", value), value


@pytest.mark.parametrize(
    "name", ["checkUpgrades", "applyUpgrades", "loadUpgradesStatus"]
)
def test_update_flow_functions_exist(name):
    """Обновления всех компонентов — через единую модалку (upgrades)."""
    assert re.search(rf"async function {name}\(", js_text())


def test_update_button_color_reflects_available_updates():
    script = js_text()
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert "function renderUpgradesButton(" in script
    assert "function upgradesHasUpdates(" in script
    assert "function loadUpgradesBadge(" in script
    assert 'classList.toggle("has-updates"' in script
    assert "renderUpgradesButton(upgradesHasUpdates(upgradesData))" in script
    assert "state.upgrades" in script and "loadUpgradesBadge" in script
    assert "#btn-upgrades.has-updates" in css
    assert "border-color: rgba(63,185,80,.55)" in css
    assert "border-color: rgba(248,81,73,.7)" in css


@pytest.mark.parametrize("fn", ["showToast", "confirmDialog", "promptDialog"])
def test_dialog_helpers_exist(fn):
    assert re.search(rf"function {fn}\(", js_text())


def test_no_native_dialogs_in_frontend():
    """confirm/prompt/alert блокируют страницу и выпадают из дизайна."""
    script = js_text()
    for name in ("confirm", "prompt", "alert"):
        assert not re.search(rf"(?<![A-Za-z0-9_]){name}\s*\(", script), name


def test_no_inline_event_handlers_and_css_text():
    html = INDEX.read_text(encoding="utf-8")
    assert not re.search(r"\son[a-z]+\s*=", html, re.I)
    assert "style.cssText" not in js_text()


def test_dialog_and_toast_markup_present():
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="dialog-overlay"' in html
    assert 'id="toasts"' in html


def test_operation_modal_markup_present():
    html = INDEX.read_text(encoding="utf-8")
    for element in (
        'id="operation-overlay"',
        'id="operation-card"',
        'id="operation-title"',
        'id="operation-status"',
        'id="operation-log"',
        'id="operation-close"',
    ):
        assert element in html, element
    script = js_text()
    assert "function shouldTrackOperation(" in script
    assert "function operationTitle(" in script
    assert 'headers["X-Operation-Id"] = opId' in script
    assert "export function closeOperationModal(" in script
    css = STYLE_CSS.read_text(encoding="utf-8")
    for rule in (".operation-card", ".operation-log", ".op-log-line.cmd"):
        assert rule in css, rule


def test_tabs_are_disambiguated():
    html = INDEX.read_text(encoding="utf-8")
    # Вкладка «Действия» убрана: лента действий перенесена в панель статуса.
    assert 'data-panel="control"' not in html
    assert ">Действия<" not in html
    assert "Журнал действий" in html
    assert "Журнал службы" in html
    services = html[html.index('id="services-panel"'):html.index('id="split-meta-holder"')]
    assert 'class="services-head"' in services
    assert 'class="log action-log"' in services
    assert 'id="log"' in services and 'id="btn-clear"' in services
    assert services.index('class="services-head"') < services.index('id="services-groups"') \
        < services.index('class="log action-log"') < services.index('id="services-indicators"')
    assert 'id="panel-control"' not in html
    assert 'id="btn-services-refresh"' not in html
    assert "Обновить статус" not in html
    assert "setInterval(loadServices, 8000);" in js_text()
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert ".services .action-log" in css and "width: 100%" in css
    assert "box-sizing: border-box" in css
    assert "min-height: 64px" in css and "max-height: 120px" in css
    assert 'class="services-head-right"' in services
    assert ".services-head { display: contents; }" in css
    assert "grid-template-columns: minmax(0, 1fr) max-content" in css
    assert "contain: inline-size" in css
    assert "grid-column: 2; grid-row: 2;" in css
    script = js_text()
    assert "loadDnsServers(true);" in script


def test_password_change_ui_present():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    assert 'id="password-overlay"' in html
    assert 'id="btn-open-password"' in html
    assert "🔑 Пароль" not in html
    assert 'aria-label="Сменить пароль"' in html
    assert 'id="btn-upgrades" title="Обновления всех компонентов проекта">Update</button>' in html
    assert "Обновления всех компонентов проекта<" not in html
    assert html.index('id="btn-upgrades"') < html.index('id="web-version"')
    assert 'class="brand-title-row"' in html
    brand_row = html[html.index('class="brand-title-row"'):html.index("</header>")]
    assert brand_row.index('id="btn-upgrades"') < brand_row.index('id="web-version"')
    assert brand_row.count('class="subtitle"') == 1
    assert "minlength=\"12\"" in html
    assert 'maxlength="128"' in html
    assert "function openPasswordModal(" in script
    assert "async function submitPasswordChange(" in script


def test_single_network_update_button_opens_modal():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    assert ">⟳ Обновление пресетов<" in html
    assert "Обновление пресетов из сети" not in html
    assert 'id="btn-net-update"' in html
    assert 'id="net-update-overlay"' in html
    # Старые элементы панели убраны
    for legacy in (
        'id="preset-source"',
        'id="btn-preset-sync"',
        'id="btn-preset-import"',
        'id="preset-file"',
    ):
        assert legacy not in html
    assert "function openNetDialog(" in script
    assert "async function importNetGithub(" in script


def test_network_modal_has_zip_github_and_log():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    for element in (
        'id="net-zip-import"',
        'id="net-zip-file"',
        'id="net-github-import"',
        'id="net-sources"',
        'id="net-overwrite"',
        'id="net-overwrite-hint"',
        'id="progress-bar"',
        'id="progress-meta"',
        'id="progress-steps"',
        'id="progress-close"',
    ):
        assert element in html
    for function in (
        "function renderNetSources(",
        "function setProgress(",
        "function progressLog(",
        "async function streamPresetTask(",
        "async function importNetZip(",
        "async function importNetGithub(",
    ):
        assert function in script
    assert "/api/presets/sync/stream" in script


def test_overwrite_hint_explains_import_mode():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    assert 'id="net-overwrite-hint"' in html
    assert "function updateNetOverwriteHint(" in script
    assert "внутри каждого набора" in script
    assert "существующие пресеты в наборе пропускаются" in script


def test_preset_tabs_split_sets():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    assert 'id="preset-tabs"' in html
    assert "function renderPresetTabs(" in script
    assert "presetSetFilter" in script
    # Пустые наборы тоже видны: иначе непонятно, где Zapret2 GUI.
    assert "(presetData.sets || []);" in script
    assert "count > 0" not in script
    assert '?set=' in script
    assert 'form.append("set", "local")' in script


def test_presets_compact_grid_and_zapret2_tab_opens_presets():
    css = STYLE_CSS.read_text(encoding="utf-8")
    core = (STATIC / "js" / "core.js").read_text(encoding="utf-8")
    wire = (STATIC / "js" / "wire.js").read_text(encoding="utf-8")
    assert "#preset-body .strategy-list" in css
    assert "repeat(6, minmax(0, 1fr))" in css
    assert "#preset-body .strategy-row" in css
    preset_block = css[css.index("#preset-body .strategy-list"):]
    assert "flex-direction: column" in preset_block[:500]
    assert "#preset-body .icon-btn.mini" in css
    # Переход на Zapret2 с другой вкладки сразу открывает пресеты.
    core_tab = core[core.index("export function showTab(name)"):]
    assert "INLINE_VIEWS" not in core_tab[:900]
    assert "showInlineView" in wire
    show_tab = wire[wire.index("function showTab(name) {"):]
    assert "const prevPanel = activeTab();" in show_tab[:300]
    assert 'if (name === "config" && prevPanel !== "config")' in show_tab[:700]
    assert 'showInlineView("preset-view");' in show_tab[:700]
    assert "loadPresets();" in show_tab[:800]


def test_overwrite_option_is_shared_for_zip_and_github():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    assert html.count('id="net-overwrite"') == 1
    position = html.index('id="net-overwrite"')
    assert position < html.index("Импорт из ZIP")
    assert position < html.index("Импорт с GitHub")
    assert "/api/presets/import/stream" in script
    assert "body instanceof FormData" in script


def test_overlay_layers_keep_confirm_above_network_modal():
    css = STYLE_CSS.read_text(encoding="utf-8")

    def z_index(selector: str) -> int:
        match = re.search(
            rf"{re.escape(selector)}\s*\{{[^}}]*z-index:\s*(\d+)", css
        )
        assert match, f"нет z-index для {selector}"
        return int(match.group(1))

    network = z_index("#net-update-overlay")
    upgrades = z_index("#upgrades-overlay")
    operation = z_index("#operation-overlay")
    password = z_index("#password-overlay")
    confirm = z_index("#dialog-overlay")
    toasts = z_index(".toasts")
    assert network < upgrades
    assert upgrades < operation < password
    assert upgrades < confirm
    assert network < confirm
    assert password < confirm
    assert toasts > confirm


def test_favicon_exists_and_is_linked():
    assert (STATIC / "favicon.svg").is_file()
    html = INDEX.read_text(encoding="utf-8")
    assert 'rel="icon"' in html
    assert 'href="/static/favicon.svg"' in html


def test_upgrade_finish_refreshes_versions():
    """После обновления компонентов версии в шапке обновляются без F5."""
    script = js_text()
    assert "function refreshAfterUpgrade()" in script
    assert "upgradesFinishedSeen" in script
    assert ("Promise.allSettled([\n      loadVersion(), loadAwgVersions(), "
            "loadXrayVersions(), loadSmartdnsVersion(),\n    ])") in script
    assert "refreshAfterUpgrade();" in script


def test_panel_reload_waits_for_new_panel():
    """Ждём сброса project_update новой панелью, а не перезагружаем старую."""
    script = js_text()
    body = script.split("function waitPanelReload() {", 1)[1].split("\n  }\n", 1)[0]
    assert "/api/upgrades/status" in body
    assert "/api/health" not in body
    assert "state.project_update" in body
    assert "location.reload" in body
    assert "setPanelRestarting(true)" in body
    assert "панель перезапускается… ждём" in body


def test_manual_check_forces_refresh():
    """Кнопка «Проверить» обновляет данные, авто-открытие берёт кэш."""
    script = js_text()
    assert "async function checkUpgrades(force = false)" in script
    assert '"?refresh=1"' in script
    assert 'addEventListener("click", () => checkUpgrades(true))' in script


def test_confirm_dialog_hides_extra_button():
    """Пустая кнопка #dialog-extra не должна показываться в confirmDialog."""
    script = js_text()
    css = STYLE_CSS.read_text(encoding="utf-8")
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="dialog-extra"' in html
    start = script.index("function confirmDialog")
    block = script[start:start + 900]
    assert 'extra.classList.add("hidden")' in block
    assert "#dialog-extra.hidden" in css


def test_menu_order_zapret2_second_and_vpn_settings_tab():
    html = INDEX.read_text(encoding="utf-8")
    # Главные вкладки: DNS, Zapret2, Smart VPN, ... (вкладки «Действия» нет)
    nav = html.split('<nav class="tabs"', 1)[1].split("</nav>", 1)[0]
    assert 'data-panel="dns"' in nav and ">DNS<" in nav
    assert 'class="tab active" data-panel="dns"' in nav
    assert 'data-panel="control"' not in nav
    assert nav.index('data-panel="dns"') < nav.index('data-panel="config"') \
        < nav.index('data-panel="split"')
    assert '<section class="panel active" id="panel-dns">' in html
    # Smart VPN: первой кнопкой идёт «Настройки»; DNS вынесен в главное меню
    topbar = html.split('id="split-topbar"', 1)[1].split("</div>", 1)[0]
    first = re.search(r'class="[^"]*toolbar-tab[^"]*"[^>]*data-vpn-level="([^"]+)"', topbar)
    assert first and first.group(1) == "settings"
    assert 'id="btn-lvl-settings"' in topbar and ">Настройки<" in topbar
    assert 'data-vpn-level="amnezia"' not in topbar and "Amnezia Premium" not in topbar
    assert 'data-vpn-level="dns"' not in topbar and 'id="btn-lvl-dns"' not in topbar
    assert 'data-vpn-level="servers"' in topbar
    assert 'id="btn-lvl-servers"' in topbar and ">VPN-серверы<" in topbar
    # Панель настроек и все новые переключатели
    for element in (
        'id="level-settings"', 'id="settings-view"',
        'id="set-fail-closed"', 'id="set-fail-open"',
        'id="set-dns-direct"', 'id="set-dns-vpn"',
        'id="btn-vpn-settings-save"', 'id="vpn-settings-summary"',
        'id="vpn-settings-lists-info"',
    ):
        assert element in html, element


def test_vpn_settings_js_wired_to_api():
    script = js_text()
    assert re.search(r"async function loadVpnSettings\(", script)
    assert re.search(r"async function saveVpnSettings\(", script)
    assert 'api("/api/vpn/settings"' in script
    assert "fail_policy" in script and "dns_mode" in script
    assert 'sourcePane = "settings"' in script
    assert 'level-settings' in script and 'settings-view' in script


def test_upgrades_log_human_datetime_and_refresh_on_open():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    assert 'id="upgrades-check-hint"' in html
    assert "function formatUpgradeLogLine(" in script
    assert "function formatUpgradeLog(" in script
    # ISO-время преобразуется в локальное ДД.ММ.ГГГГ ЧЧ:ММ:СС
    assert "pad(d.getDate())" in script and "pad(d.getHours())" in script
    assert "formatUpgradeLog(state.log)" in script
    # при открытии модалки — принудительная свежая проверка
    open_fn = script.split("function openUpgrades() {", 1)[1].split("}", 1)[0]
    assert "checkUpgrades(true)" in open_fn
    # состояние проверки и кэш/троттлинг объясняются пользователю
    assert "upgradesChecking" in script and "Проверяю…" in script
    assert "setUpgradesCheckBusy(" in script
    assert "data.cached && data.throttled" in script
    assert "data.retry_after_sec" in script
    assert "function refreshUpgradesLog(" in script
    assert "setInterval(refreshUpgradesLog" in script
    assert "await refreshUpgradesLog()" in script
    # статус «готово: ЧЧ:ММ:СС» убран; время завершения видно в логе
    assert 'готово: " +' not in script
    assert 'upgradesStatusText("")' in script


def test_vpn_targets_and_hopeless_tabs_use_core_lists():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    # Вкладка «ТСПУ» переименована в «VPN-цели»; старый детектор — отдельной секцией
    assert 'id="btn-sv-tspu">VPN-цели</button>' in html
    for element in (
        'id="vpn-targets-list"',
        'id="vpn-hopeless-list"', 'id="vpn-hopeless-count"',
        'id="vpn-manual-domains"', 'id="vpn-manual-ips"',
        'id="btn-vpn-manual-save"', 'id="btn-vpn-hopeless-clear"',
        'id="btn-vpn-targets-clear"',
    ):
        assert element in html, element
    for fn in ("loadVpnLists", "removeVpnListEntry", "clearVpnHopeless",
               "clearVpnTargets",
               "saveVpnManual", "renderVpnLists", "fmtVpnTtl"):
        assert re.search(rf"function {fn}\(", script), fn
    for path in ("/api/vpn/lists", "/api/vpn/lists/remove",
                 "/api/vpn/lists/clear", "/api/vpn/lists/manual"):
        assert path in script, path
    assert "renderSplit(data)" in script
    assert 'if (name === "tspu") loadVpnLists();' in script
    assert 'if (name === "hopeless") { loadVpnLists(); loadHopelessText(); }' in script


def test_vpn_targets_clear_button_clears_both_auto_lists():
    script = js_text()
    start = script.index("async function clearVpnTargets")
    block = script[start:start + 1400]
    assert 'list: "learned"' in block
    assert 'list: "learned_ips"' in block
    assert 'btn-vpn-targets-clear' in script
    assert 'addEventListener("click", clearVpnTargets)' in script


def test_vpn_servers_registry_ui():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    for element in ('id="level-servers"', 'id="vpn-servers-list"', 'id="vpn-sources-list"',
                    'id="btn-vpn-add"', 'id="btn-vpn-servers-refresh"',
                    'id="btn-vpn-ping"', 'id="btn-vpn-speed"', 'id="btn-vpn-geo"',
                    'id="dialog-extra"', 'id="vpn-awg-file"'):
        assert element in html, element
    assert 'id="vpn-sub-url"' not in html and 'id="vpn-link-url"' not in html
    for fn in ("loadVpnRegistry", "renderVpnRegistry", "addVpnSource",
               "refreshVpnSource", "removeVpnSource", "vpnServerAction",
               "pingVpnServers", "measureVpnSpeed", "detectVpnCountries",
               "detectVpnServerCountry", "importVpnAwgFile"):
        assert re.search(rf"(async )?function {fn}\(", script), fn
    assert "promptDialog(" in script and "addVpnSource" in script
    for path in ("/api/vpn/servers", "/api/vpn/sources", "/api/vpn/sources/refresh",
                 "/api/vpn/sources/remove", "/api/vpn/servers/action",
                 "/api/vpn/servers/ping", "/api/vpn/servers/speed", "/api/vpn/servers/geo"):
        assert path in script, path
    assert 'else if (sourcePane === "servers")' in script


def test_legacy_xray_ui_removed_and_shared_listeners_intact():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    # старой XRAY-панели больше нет
    for legacy in ('id="level-xray"', 'data-vpn-level="xray"', 'id="btn-xray-save"',
                   'id="xray-failover"', 'id="xray-servers"', 'id="xray-sub-url"'):
        assert legacy not in html, legacy
    for legacy in ("loadXray(", "updateXrayTimer", "fitXrayView", "xrayData",
                   "renderXray(", "saveXraySub", "btn-xray-save", "xray-failover"):
        assert legacy not in script, legacy
    # общие слушатели подвкладок и VPN-серверов на месте
    for listener in ('$("btn-vpn-settings-save").addEventListener',
                     '$("btn-vpn-servers-refresh").addEventListener',
                     '$("btn-vpn-ping").addEventListener',
                     '$("vpn-failover").addEventListener',
                     'document.querySelectorAll("[data-vpn-level]").forEach',
                     'origShowTab(name)'):
        assert listener in script, listener
    # версии движков (нужны шапке/обновлениям) остались
    assert "async function loadXrayVersions(" in script
    assert "async function loadSmartdnsVersion(" in script
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="smartdns-versions"' in html
    assert "loadSmartdnsVersion();" in script


def test_restore_internet_button_and_script():
    from pathlib import Path as _P
    root = _P(__file__).resolve().parents[1]
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    main = "\n".join(
        p.read_text(encoding="utf-8") for p in (root / "app").rglob("*.py")
    )
    sh = (root / "packaging/scripts/vpn-restore-internet.sh").read_text(encoding="utf-8")
    assert 'id="btn-restore-internet"' in html
    assert "Восстановить штатный интернет" in html
    assert "async function restoreInternet(" in script
    assert 'btn-restore-internet").addEventListener' in script
    assert '"/api/vpn/restore-internet"' in script
    assert '"/api/vpn/restore-internet"' in main
    assert "vpn-restore-internet.sh" in main
    assert "install -m 0755" in (root / "packaging/install.sh").read_text(encoding="utf-8")
    for needle in ("systemctl stop vpn-core.timer", "systemctl stop retry-relay.service",
                   "systemctl stop vless-client.service amneziawg.service",
                   "nft delete table inet retry_relay", "nft delete table inet vpn_hold",
                   "ip route flush table 100", "# >>> vpn-core dns >>>",
                   "restore-state.json"):
        assert needle in sh, needle


def test_premium_js_and_api_removed():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    for legacy in ("Amnezia Premium", "premium-key", "level-amnezia", "btn-premium-save",
                   "selectAmneziaView", "loadPremium(", "loadServers(", "data-amnezia-view",
                   "/api/premium/", "/api/servers"):
        assert legacy not in html, legacy
        assert legacy not in script, legacy
    # общие слушатели Smart VPN/VPN-серверов и обёртка showTab на месте
    for live in ('$("btn-vpn-settings-save").addEventListener',
                 '$("vpn-awg-file").addEventListener',
                 '$("btn-vpn-ping").addEventListener',
                 'document.querySelectorAll("[data-vpn-level]").forEach',
                 'origShowTab(name)', 'async function restoreInternet('):
        assert live in script, live


def test_add_modal_contains_awg_option():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    # отдельной кнопки в шапке больше нет; AWG добавляется из модалки «Добавить»
    assert 'id="btn-vpn-add-awg"' not in html
    assert 'id="dialog-extra"' in html
    assert html.index('id="dialog-extra"') < html.index('id="dialog-ok"')
    assert 'extraLabel: "Добавить AWG/YAML"' in script
    assert 'opts.extraLabel' in script and 'raw && raw.extra' in script
    assert '$("vpn-awg-file").click()' in script
    assert '$("vpn-awg-file").addEventListener("change", importVpnAwgFile)' in script


def test_yaml_file_upload_from_add_dialog():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    assert 'accept=".conf,.txt,.yaml,.yml"' in html
    start = script.index("async function importVpnAwgFile")
    block = script[start:start + 5200]
    # тип определяется по содержимому файла, а не по расширению
    assert r"/^\s*\[Interface\]/im.test(text)" in block
    assert r"/^proxies\s*:/m.test(text)" in block
    assert 'kind: "yaml_config"' in block
    assert "filename: file.name" in block
    assert "Не понял файл" in block
    main_py = "\n".join(
        p.read_text(encoding="utf-8") for p in INDEX.parents[1].glob("**/*.py")
    )
    assert "yaml_config" in main_py and "add_uploaded_subscription" in main_py


def test_vpn_settings_expose_relay_tuning():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    for ident in ("set-relay-learn-n", "set-relay-hopeless-n", "set-relay-ok-n",
                  "set-relay-direct-retry-interval", "set-relay-connect-timeout",
                  "set-relay-first-byte-timeout", "set-relay-socks-timeout",
                  "set-relay-initial-read-timeout"):
        assert f'id="{ident}"' in html, ident
        assert ident in script, ident
    assert "relay_learn_n" in script and "relay_initial_read_timeout" in script
    assert "/api/vpn/settings" in script
    css = (INDEX.parent / "style.css").read_text(encoding="utf-8")
    assert "grid-template-columns: repeat(4, minmax(0, 132px))" in css
    assert ".vpn-num-grid input" in css and "background: var(--panel-2)" in css
    assert "justify-content: space-between" in css
    assert "min-height: 48px" in css


def test_vpn_settings_expose_ttl_l4_failover_and_advanced():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    ids = ["set-domain-ttl", "set-ip-ttl", "set-hopeless-ttl", "set-max-targets",
           "set-l4-enabled", "set-l4-cycle-sec", "set-l4-fail-n", "set-l4-bare-fail-n",
           "set-l4-ok-n", "set-l4-hopeless-n", "set-l4-probe-timeout",
           "set-missing-retention-days", "set-default-auto-refresh-hours",
           "set-ping-timeout", "set-ping-interval-min", "set-hy2-ping-timeout",
           "set-nightly-hour", "set-nightly-enabled", "set-failover-after",
           "set-failover-interval", "set-min-speed-mbps",
           "set-buffer-bytes", "set-log-max-bytes", "set-xray-ping-interval",
           "set-xray-ping-timeout", "set-speed-ttl", "set-failover-tries",
           "set-failover-cooldown", "set-probe-batch", "set-probe-timeout",
           "set-probe-returns", "set-health-url", "set-skip-suffixes"]
    for ident in ids:
        assert f'id="{ident}"' in html, ident
        assert ident in script, ident
    assert 'class="vpn-advanced"' in html
    for key in ("domain_ttl", "l4_enabled", "skip_suffixes", "missing_retention_days",
                "hy2_ping_timeout", "nightly_maintenance", "nightly_hour",
                "failover_after", "buffer_bytes", "health_url"):
        assert key in script, key


def test_vpn_settings_expose_geoip_controls():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    for ident in ("set-skip-countries", "set-geoip-update-days", "btn-geoip-refresh", "geoip-status"):
        assert f'id="{ident}"' in html, ident
        assert ident in script, ident
    for key in ("skip_countries", "/api/vpn/geo/status", "/api/vpn/geo/refresh", "GeoIP-исключения"):
        assert key in script or key in html, key


def test_upgrade_check_queues_and_retries_after_throttle():
    """После AWG-обновления окно не зависает на старом throttle-кэше."""
    script = js_text()
    assert "upgradesQueuedCheck" in script and "upgradesRetryTimer" in script
    assert "function clearUpgradesRetry()" in script
    assert "function scheduleUpgradesRetry()" in script
    assert "scheduleUpgradesRetry();" in script
    body = script.split("async function checkUpgrades(force = false) {", 1)[1].split("\n  }\n", 1)[0]
    assert "if (upgradesChecking)" in body
    assert "upgradesQueuedCheck = true" in body
    assert "scheduleUpgradesRetry()" in body
    assert "upgradesRetryTimer = setTimeout" in script


def test_vpn_servers_and_sources_use_tiles():
    script = js_text()
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert '"vpn-tile state-"' in script
    assert "vpn-tile-country" in script and "vpn-tile-ping" in script
    assert '"Подписка: "' in script
    assert '"Подключить"' in script and '"Отключить"' in script
    assert 'vpnServerAction(s.id, "deactivate")' in script
    assert 'vpnServerAction(s.id, "favorite"' in script
    assert 'vpnServerAction(s.id, "delete")' in script
    assert "vpn-source-tile" in script
    for rule in (".vpn-tile.state-active", ".vpn-tile.state-missing",
                 ".vpn-tile.state-reserve", ".vpn-source-tile"):
        assert rule in css, rule
    assert "country_ru" in script and "s.flag" in script
    assert "grid-template-columns: repeat(auto-fill" in css


def test_vpn_tile_unknown_country_is_button_for_this_server_only():
    script = js_text()
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert "vpn-tile-geo-btn" in script
    assert ".vpn-tile-geo-btn" in css
    start = script.index("const geo = s.country_ru")
    block = script[start:start + 1000]
    assert 'document.createElement(geo ? "span" : "button")' in block
    assert 'country.addEventListener("click", () => detectVpnServerCountry(s.id, country))' in block

    fn = script[script.index("async function detectVpnServerCountry("):]
    fn = fn[:fn.index("async function importVpnAwgFile(")]
    assert 'api("/api/vpn/servers/geo"' in fn
    assert 'headers: { "Content-Type": "application/json" }' in fn
    assert "body: JSON.stringify({ id })" in fn
    assert "renderVpnRegistry(data);" in fn


def test_vpn_sources_separated_and_filter_servers():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert 'class="vpn-divider"' in html and ".vpn-divider" in css
    assert "const vpnHiddenSources = new Set();" in script
    assert "vpn-source-filter" in script and ".vpn-source-filter" in css
    assert "filterBox.checked = !vpnHiddenSources.has(src.id)" in script
    assert "все серверы скрыты фильтрами подписок" in script
    assert "renderVpnRegistry(vpnRegistryData);" in script


def test_vpn_server_text_filter_in_divider():
    html = INDEX.read_text(encoding="utf-8")
    script = js_text()
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert 'id="vpn-server-search"' in html
    divider = html[html.index('class="vpn-divider"'):html.index('id="vpn-servers-list"')]
    assert "vpn-server-search" in divider
    # поле слева, подпись «Серверы» после него
    assert divider.index("vpn-server-search") < divider.index("<span>Серверы</span>")
    assert "function vpnServerSearchText(" in script
    start = script.index("function vpnServerSearchText(")
    block = script[start:start + 1200]
    # постоянные подписи плитки в поиск не входят
    for literal in ('"Подписка', '"Пинг', '" мс"'):
        assert literal not in block, literal
    assert "tokens.every((token) => hay.includes(token))" in script
    assert "setVpnServerSearch(input.value)" in script
    assert 'const input = $("vpn-server-search");' in script
    assert '.vpn-divider input' in css
    # поле занимает первую колонку той же сетки, что и плитки; подпись — по центру линии
    assert ".vpn-divider-line" in css
    assert "grid-area: 1 / 1 / 2 / -1" in css
    assert "grid-area: 1 / 1 / 2 / 2" in css
    assert css.count("grid-template-columns: repeat(auto-fill, minmax(270px, 1fr))") >= 2
    assert ".vpn-divider input.filtering" in css
    assert 'classList.toggle("filtering"' in script


def test_vpn_list_delete_is_red_icon_after_item_text():
    """У learned/hopeless — красный значок ✕ сразу после TTL, а не текстовая кнопка у края."""
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert ".icon-btn.danger" in css
    match = re.search(r"\.split-item\s+\.icon-btn\.mini\s*\{([^}]*)\}", css)
    assert match, "нет правила .split-item .icon-btn.mini"
    assert "margin-left: auto" not in match.group(1)

    script = js_text()
    block = script[script.index("function vpnListItem("):]
    block = block[:block.index("function emptyNote(")]
    assert 'btn.textContent = "убрать"' not in block
    assert "dangerIconButton(" in block
    assert "row.append(badge, name, extra);" in block
    assert "row.append(btn);" in block


def test_all_delete_icons_use_red_danger_style():
    """Крестики удаления в списках/пресетах/стратегиях — через dangerIconButton (класс danger)."""
    script = js_text()
    helper = script[script.index("function dangerIconButton("):]
    helper = helper[:helper.index("function renderStrategyList(")]
    assert 'iconButton("✕"' in helper
    assert 'button.classList.add("danger")' in helper
    assert 'iconButton("✕", "Удалить"' not in script
    for name in ("lists.js", "presets.js", "strategies.js", "vpn-targets.js"):
        assert "dangerIconButton(" in (JS_DIR / name).read_text(encoding="utf-8"), name


def test_dns_monitor_tables_removed_and_folded_into_tiles():
    html = INDEX.read_text(encoding="utf-8")
    core_js = (STATIC / "js" / "core.js").read_text(encoding="utf-8")
    vpn_core_js = (STATIC / "js" / "vpn-core.js").read_text(encoding="utf-8")
    wire_js = (STATIC / "js" / "wire.js").read_text(encoding="utf-8")
    css = STYLE_CSS.read_text(encoding="utf-8")
    for ident in ("dns-monitor", "dns-summary", "dns-upstream", "dns-resolvers",
                  "dns-matrix", "btn-dns-check"):
        assert f'id="{ident}"' not in html, ident
    assert 'id="dns-monitor-info"' in html
    for dead in ("renderDnsMonitor(", "loadDnsMonitor", "dns-table", "dns-matrix",
                 "dns-resolvers"):
        assert dead not in vpn_core_js, dead
        assert dead not in wire_js, dead
    assert ".dns-table" not in css and ".dns-matrix" not in css
    assert 'api("/api/dns/status"' in vpn_core_js
    assert 'api("/api/dns/check"' in vpn_core_js
    assert "function dnsMonitorRowsFor(ips)" in vpn_core_js
    assert "dns-log-monitor" in vpn_core_js
    assert "if (mon) tile.append(mon)" not in vpn_core_js
    assert "выборочных отказов" not in vpn_core_js
    assert "других ответов" not in vpn_core_js
    assert "dnsMonitorStatusCounts" in vpn_core_js
    # Диагностика оставляет только проверку Smart VPN; DNS — отдельная вкладка.
    diag = html[html.index('id="panel-diagnostics"'):html.index('id="panel-logs"')]
    assert 'id="split-check-result"' in diag
    assert "dns-" not in diag
    assert "loadDnsMonitor" not in core_js


def test_dns_servers_ui_and_api_present():
    html = INDEX.read_text(encoding="utf-8")
    css = STYLE_CSS.read_text(encoding="utf-8")
    vpn_core_js = (STATIC / "js" / "vpn-core.js").read_text(encoding="utf-8")
    wire_js = (STATIC / "js" / "wire.js").read_text(encoding="utf-8")
    for ident in ("panel-dns", "dns-view", "dns-servers-count",
                  "dns-servers-info", "dns-servers-list", "btn-dns-add",
                  "btn-dns-import", "dns-import-overlay", "dns-import-urls",
                  "dns-import-test-domain", "dns-import-concurrency",
                  "dns-import-load", "dns-import-reset", "dns-import-cancel",
                  "dns-import-settings-pane", "dns-import-results-pane",
                  "dns-import-info", "dns-import-list", "dns-import-mark-all",
                  "dns-import-result-status", "dns-import-apply",
                  "dns-import-reload", "dns-import-check",
                  "dns-import-check-all", "dns-import-close",
                  "btn-dns-servers-refresh", "dns-monitor-info",
                  "dns-add-overlay", "dns-add-form", "dns-add-name",
                  "dns-add-protocol", "dns-add-servers", "dns-add-hint",
                  "dns-add-cancel", "dns-add-ok", "dns-add-host-ip",
                  "dns-add-pins", "dns-add-dnssec", "dns-add-crypto",
                  "dns-add-check", "dns-add-check-result",
                  "dns-log-overlay", "dns-log-title", "dns-log-subtitle",
                  "dns-log-body", "dns-log-close"):
        assert f'id="{ident}"' in html, ident
    assert 'dns-import-settings-btn' not in html
    assert 'id="level-dns"' not in html and 'id="btn-lvl-dns"' not in html
    dns_pane = html[html.index('id="panel-dns"'):html.index('id="panel-split"')]
    assert 'id="dns-servers-list"' in dns_pane
    assert "dns-matrix" not in dns_pane and "dns-resolvers" not in dns_pane
    add_modal = html[html.index('id="dns-add-overlay"'):html.index('id="upgrades-overlay"')]
    for proto in ('value="udp"', 'value="tcp"', 'value="dot"', 'value="doh"',
                  'value="doq"', 'value="doh3"'):
        assert proto in add_modal, proto
    assert ".dns-panel-head" not in css or ".sv-panel-head.dns-panel-head" in css
    assert ".sv-panel-head.dns-panel-head" in css
    assert "flex-wrap: nowrap" in css and "white-space: nowrap" in css
    assert "dns-head-actions" in dns_pane
    actions_pos = dns_pane.index('class="dns-head-actions"')
    assert actions_pos < dns_pane.index('class="dns-head-title"')
    assert dns_pane.index('id="btn-dns-add"') < dns_pane.index('id="btn-dns-import"') \
        < dns_pane.index('id="btn-dns-servers-refresh"') < dns_pane.index('class="dns-head-title"')
    assert "dns-mon-count.ok" in css and "dns-mon-count.info" in css
    assert "dns-mon-count.warn" in css and "dns-mon-count.down" in css
    assert ".dns-log-monitor" in css and ".dns-mon-row" in css
    assert ".dns-mon-row.ok" in css and ".dns-mon-row.down" in css
    assert ".dns-tile .vpn-tile-meta.ok" in css and ".dns-tile .vpn-tile-meta.info" in css
    assert ".dns-tile .vpn-tile-meta.warn" in css and ".dns-tile .vpn-tile-meta.down" in css
    assert ".dns-tile .icon-btn.mini" in css
    assert ".dns-log-card" in css
    assert "#dns-view { min-height: 0; height: auto; }" in css
    assert ".dns-tile .vpn-tile-actions { margin-top: auto; }" in css
    assert ".dns-add-card textarea" in css
    for fn in ("export function renderDnsServers(data)",
               "export async function loadDnsServers(autoCheck = false)",
               'api("/api/dns/servers/check-unchecked"',
               "async function autoCheckUncheckedDnsServers()",
               "dnsAutoChecking", "Проверка: выполняется…",
               "export function openDnsLog(id)",
               "function dnsMonitorStatusCounts()",
               "function renderDnsMonitorInfo()",
               "dnsMonitorCountTitle", "dns-mon-count",
               "export function closeDnsLog()",
               "function dnsTileLogStatus(srv)",
               "function dnsIconButton(icon, title, handler",
               'dnsIconButton(\n          "✓", "Подключить"',
               '"⟳", "Проверить DNS"',
               '"☰", "Лог проверки и мониторинга"',
               '"✕", "Удалить DNS-сервер"',
               "metaStatus", "vpn-tile-meta\" + (metaStatus",
               "tile.append(head, sub, stats, meta, acts)",
               '"dns-log-monitor"',
               "export async function addDnsServer(",
               "export function openAddDnsServer()",
               "export function syncDnsAddHint()",
               "export async function checkDraftDnsServer()",
               "export function openDnsImport()",
               "export async function loadDnsImportList()",
               "export async function checkDnsImportEntries(",
               "export async function importDnsMarked()",
               "export function toggleDnsImportMarkAll()",
               "DNS_IMPORT_DEFAULT_URLS", "yogadns.com/resolvers/resolvers.md",
               "raw.githubusercontent.com/DNSCrypt/dnscrypt-resolvers",
               "export async function dnsServerAction(",
               "DNS_PROTO_LABELS", "doh3", "DoH3", "SmartDNS",
               "dns-add-host-ip", "dns-add-pins", "dns-add-dnssec",
               "dns-add-check-result", "host_ip", "pins", "dnssec",
               'api("/api/dns/servers"',
               'api("/api/dns/servers/test"',
               'api("/api/dns/servers/fetch-list"',
               'api("/api/dns/servers/action"',
               "UDP/53", "DoT", "мониторинг:", "policy routing"):
        assert fn in vpn_core_js, fn
    assert 'sourcePane === "dns"' not in vpn_core_js
    assert 'data-vpn-level="dns"' not in html
    for wire in ('btn-dns-add', 'dns-add-form', 'dns-add-protocol',
                 'dns-add-overlay', 'btn-dns-servers-refresh',
                 'dns-add-check', 'btn-dns-import', 'dns-import-overlay',
                 'dns-import-load', 'dns-import-apply',
                 'dns-import-check', 'dns-import-check-all',
                 'dns-log-close', 'dns-log-overlay'):
        assert wire in wire_js, wire
    assert 'const prevPanel = activeTab();' in wire_js
    show_tab = wire_js[wire_js.index("function showTab(name) {"):]
    assert 'if (name === "dns")' in show_tab[:800]
    assert "loadDnsServers(true);" in show_tab[:800]
    refresh = wire_js[wire_js.index('$("btn-global-refresh")'):]
    assert 'tab === "dns"' in refresh[:600]
    assert "https://cloudflare-dns.com/dns-query" in vpn_core_js
    assert "1.1.1.1" in vpn_core_js  # подсказка добавления DNS


def test_list_edit_back_and_backup_tabs_live_in_headers():
    html = INDEX.read_text(encoding="utf-8")
    css = STYLE_CSS.read_text(encoding="utf-8")
    lists_js = (STATIC / "js" / "lists.js").read_text(encoding="utf-8")
    wire = (STATIC / "js" / "wire.js").read_text(encoding="utf-8")

    list_sub = html.index('id="list-subtitle"')
    list_edit = html.index('id="list-edit-head"')
    list_actions = html.index('class="view-head-actions"', list_sub)
    assert list_sub < list_edit < list_actions
    assert 'id="btn-list-back"' in html[list_edit:list_actions]
    assert "export async function cancelListEdit()" in lists_js
    assert 'editHead.classList.toggle("hidden", listView !== "edit")' in lists_js
    assert 'textContent = "← К списку"' not in lists_js
    assert '$("btn-list-back").addEventListener("click", cancelListEdit)' in wire
    assert ".list-edit-head.hidden" in css

    backup_sub = html.index('id="backup-subtitle"')
    backup_tabs = html.index('id="backup-tabs"')
    backup_actions = html.index('class="view-head-actions"', backup_sub)
    assert backup_sub < backup_tabs < backup_actions
    assert html.count('id="backup-tabs"') == 1


def test_preset_edit_back_lives_in_preset_header():
    html = INDEX.read_text(encoding="utf-8")
    css = STYLE_CSS.read_text(encoding="utf-8")
    js = (STATIC / "js" / "presets.js").read_text(encoding="utf-8")
    wire = (STATIC / "js" / "wire.js").read_text(encoding="utf-8")
    subtitle = html.index('id="preset-subtitle"')
    edit_head = html.index('id="preset-edit-head"')
    actions = html.index('class="view-head-actions"', subtitle)
    assert subtitle < edit_head < actions
    block = html[edit_head:actions]
    assert 'id="btn-preset-back"' in block and "← К списку" in block
    assert "export async function cancelPresetEdit()" in js
    assert 'editHead.classList.toggle("hidden", presetView !== "edit")' in js
    assert js.count('textContent = "← К списку"') == 1  # только в preview-действиях
    assert '$("btn-preset-back").addEventListener("click", cancelPresetEdit)' in wire
    assert ".preset-edit-head.hidden" in css


def test_strategy_edit_controls_live_in_strategy_header():
    html = INDEX.read_text(encoding="utf-8")
    css = STYLE_CSS.read_text(encoding="utf-8")
    js = (STATIC / "js" / "strategies.js").read_text(encoding="utf-8")
    wire = (STATIC / "js" / "wire.js").read_text(encoding="utf-8")
    subtitle = html.index('id="strategy-subtitle"')
    edit_head = html.index('id="strategy-edit-head"')
    actions = html.index('class="view-head-actions"', subtitle)
    assert subtitle < edit_head < actions
    block = html[edit_head:actions]
    assert 'id="btn-strategy-back"' in block
    assert 'id="strategy-name"' in block
    assert "← К списку" in block
    assert "Имя стратегии" in block
    # В теле редактора больше не создаются дублирующие кнопка/поле.
    assert 'nameInput.id = "strategy-name"' not in js
    assert "export async function cancelStrategyEdit()" in js
    assert 'classList.toggle("hidden", strategyView !== "edit")' in js
    assert '$("btn-strategy-back").addEventListener("click", cancelStrategyEdit)' in wire
    assert ".strategy-edit-head.hidden" in css


def test_schema_description_lives_in_schema_header_after_path():
    html = INDEX.read_text(encoding="utf-8")
    nav = re.search(r'id="config-subnav".*?</div>', html, re.S).group(0)
    assert "config.default" not in nav
    head = re.search(
        r'<h2 id="schema-title">.*?</div>\s*<div class="view-head-actions"',
        html, re.S,
    ).group(0)
    assert head.index('id="schema-path"') < head.index('id="schema-description"')
    assert head.index('id="schema-description"') < head.index('id="schema-tabs"')
    assert "Все параметры по группам, с подсказками и описаниями из config.default" in head
    assert html.count('id="schema-tabs"') == 1


def test_submenus_share_unified_style_and_active_state():
    html = INDEX.read_text(encoding="utf-8")
    css = STYLE_CSS.read_text(encoding="utf-8")
    core = (STATIC / "js" / "core.js").read_text(encoding="utf-8")

    # Все кнопки подменю используют один класс subnav-tab.
    for element_id in (
        "btn-lvl-settings", "btn-lvl-servers", "btn-sv-tspu",
        "btn-sv-hopeless", "btn-sv-log",
        "btn-open-schema", "btn-open-strategies", "btn-open-presets",
        "btn-open-lists", "btn-open-backups",
    ):
        match = re.search(rf'<button[^>]*id="{element_id}"[^>]*>', html)
        assert match and "subnav-tab" in match.group(0), element_id
    for element_id in (
        "btn-open-schema", "btn-open-strategies", "btn-open-presets",
        "btn-open-lists", "btn-open-backups",
    ):
        match = re.search(rf'<button[^>]*id="{element_id}"[^>]*>', html)
        assert match and "data-inline-view=" in match.group(0), element_id

    assert ".subnav-tab.active" in css
    assert ".toolbar-tab.active" not in css
    subnav_block = css[css.index(".subnav-tab {"):css.index(".subnav-tab:hover")]
    assert "font-size: 13px" in subnav_block
    assert ".view-tab.raw-tab" not in css
    assert "font-size: inherit" in css[css.index(".subnav-tab .count"):][:220]
    dns_block = css[css.index(".dns-panel-head .dns-head-actions .btn.small"):]
    assert "font-size: 13px" in dns_block[:180]
    for icon in ("⚙", "☰", "▤", "▦", "⟲"):
        assert icon not in re.search(r'id="config-subnav".*?</div>', html, re.S).group(0)
    assert "syncInlineSubnav" in core
    assert "export function showInlineView(id)" in core
    assert "export function hideInlineView(id)" in core
    assert 'data-inline-view' in core

    for name in ("config.js", "presets.js", "strategies.js", "lists.js", "backups.js"):
        js = (STATIC / "js" / name).read_text(encoding="utf-8")
        assert "hideInlineView" in js, name
    presets_js = (STATIC / "js" / "presets.js").read_text(encoding="utf-8")
    backups_js = (STATIC / "js" / "backups.js").read_text(encoding="utf-8")
    config_js = (STATIC / "js" / "config.js").read_text(encoding="utf-8")
    assert '"subnav-tab preset-tab"' in presets_js
    assert '"subnav-tab view-tab"' in backups_js
    assert '"subnav-tab view-tab"' in config_js


def test_vpn_source_caption_prefers_human_label_for_subscriptions():
    js = (STATIC / "js" / "vpn-servers.js").read_text(encoding="utf-8")
    fn = js.split("function vpnSourceCaption(src) {", 1)[1].split("\\n  }", 1)[0]
    assert 'src.label' in fn
    assert 'xray подписка' in fn.lower()
    assert 'url_hint' in fn
