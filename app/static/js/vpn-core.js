// vpn-core.js — часть фронтенда Smart DPI VPN (загружается до wire.js; общий глобальный контекст).
// --- Smart VPN (split) ------------------------------------------------

let splitLoaded = false;

let splitLogTimer = null;

let splitCheckBusy = false;

function fmtBytes(n) {
    if (n >= 1073741824) return (n / 1073741824).toFixed(1) + " GiB";
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MiB";
    if (n >= 1024) return (n / 1024).toFixed(0) + " KiB";
    return n + " B";
  }

async function loadSplit() {
    setSplitStatus("обновление…");
    try {
      const data = await api("/api/split/status");
      renderSplit(data);
        setSplitStatus("обновлено " + new Date().toLocaleTimeString("ru-RU"));
    } catch (error) {
      setSplitStatus("ошибка: " + error.message);
      showToast("Smart VPN: " + error.message, "err");
    }
  }

function renderSplit(data) {
    const t = data.tunnel;
    const setText = (id, value) => {
      const el = $(id);
      if (el) el.textContent = value;
    };
    setText("split-transfer", t.transfer
      ? fmtBytes(t.transfer[0]) + " ↓ / " + fmtBytes(t.transfer[1]) + " ↑"
      : "—");
    $("split-tunnel").textContent = t.endpoint || "—";
    setText("split-active-country", t.active_name || t.active || "—");

  }

// Верхний уровень Smart VPN: Настройки / VPN-серверы + общие разделы (VPN-цели/безнадёжные/журнал)

// settings | servers

let sourcePane = "settings";

// null | tspu | hopeless | log

let commonView = null;

function setSplitStatus(text) {
    const el = $("split-status");
    if (el) el.textContent = text || "";
    const top = $("split-status-top");
    if (top) top.textContent = text || "";
  }

async function splitCheck() {
    if (splitCheckBusy) return;
    splitCheckBusy = true;
    setSplitStatus("диагностика (до минуты)…");
    const box = $("split-check-result");
    box.textContent = "";
    const msg = document.createElement("div");
    msg.className = "log-empty";
    msg.textContent = "выполняется проверка…";
    box.append(msg);
    try {
      const data = await api("/api/split/check");
      box.innerHTML = "";
      for (const item of data.items) {
        const row = document.createElement("div");
        row.className = "split-check-item";
        const mark = document.createElement("span");
        mark.className = item.ok ? "ok" : "no";
        mark.textContent = item.ok ? "✓" : "✗";
        const name = document.createElement("span");
        name.textContent = item.name;
        row.append(mark, name);
        box.append(row);
      }
      const summary = document.createElement("div");
      summary.className = "hint";
      summary.style.marginTop = "6px";
      summary.textContent = "PASS=" + data.passed + " FAIL=" + data.failed;
      box.append(summary);
      log("VPN: диагностика PASS=" + data.passed + " FAIL=" + data.failed,
          data.failed === 0 ? "ok" : "err");
      setSplitStatus("PASS=" + data.passed + " FAIL=" + data.failed);
    } catch (error) {
      box.textContent = "";
      const msg = document.createElement("div");
      msg.className = "log-empty";
      msg.textContent = "ошибка: " + error.message;
      box.append(msg);
      setSplitStatus("ошибка: " + error.message);
    } finally {
      splitCheckBusy = false;
    }
  }

async function loadSplitLog() {
    try {
      const tag = "smart";
      const data = await api("/api/split/logs?tag=" + tag + "&lines=200");
      const box = $("split-log");
      const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 24;
      box.textContent = data.lines.length ? data.lines.join("\n") : "(пусто)";
      if (nearBottom) box.scrollTop = box.scrollHeight;
    } catch (error) {
      // журнал не критичен
    }
  }

function updateSplitLogTimer() {
    const enabled = activeTab() === "split" && commonView === "log" && $("split-log-auto").checked;
    if (splitLogTimer) {
      clearInterval(splitLogTimer);
      splitLogTimer = null;
    }
    if (enabled) splitLogTimer = setInterval(loadSplitLog, 5000);
  }

function fitScrollView(id) {
    const view = $(id);
    if (!view || view.hidden) return;
    const top = view.getBoundingClientRect().top;
    view.style.maxHeight = Math.max(220, window.innerHeight - top - 20) + "px";
    view.style.overflow = "auto";
  }

function fitHopeless() {
    const textarea = $("split-hopeless-text");
    const view = $("common-view") || $("split-view");
    if (!textarea || !view || view.hidden) return;
    const top = view.getBoundingClientRect().top;
    const height = Math.max(220, window.innerHeight - top - 20);
    textarea.style.height = Math.max(140, height - 120) + "px";
    textarea.style.maxHeight = (height - 120) + "px";
  }

function fitSplitView() {
    fitScrollView("split-view");
    fitHopeless();
  }

function fitCommonView() {
    fitScrollView("common-view");
    fitHopeless();
  }

function fitCurrent() {
    if (commonView) fitCommonView();
    else if (sourcePane === "settings") fitScrollView("settings-view");
    else if (sourcePane === "servers") fitScrollView("servers-view");
    else fitSplitView();
  }

function loadCommonView(name) {
    if (name === "tspu") loadVpnLists();
    if (name === "hopeless") { loadVpnLists(); loadHopelessText(); }
    if (name === "log") loadSplitLog();
  }

function showPane() {
    const isCommon = Boolean(commonView);
    document.querySelectorAll("[data-vpn-level]").forEach((btn) => {
      btn.classList.toggle("active", !isCommon && btn.dataset.vpnLevel === sourcePane);
    });
    document.querySelectorAll("[data-split-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.splitView === commonView);
    });
    const common = $("level-common");
    const settings = $("level-settings");
    const servers = $("level-servers");
    if (common) common.hidden = !isCommon;
    if (settings) settings.hidden = isCommon || sourcePane !== "settings";
    if (servers) servers.hidden = isCommon || sourcePane !== "servers";
    if (isCommon) {
      document.querySelectorAll("#common-view .split-view-panel").forEach((panel) => {
        panel.classList.toggle("active", panel.id === "sv-panel-" + commonView);
      });
      loadCommonView(commonView);
      fitCommonView();
    } else if (sourcePane === "servers") {
      loadVpnRegistry();
      fitScrollView("servers-view");
    } else if (sourcePane === "settings") {
      loadVpnSettings();
      fitScrollView("settings-view");
    }
    updateSplitLogTimer();
  }

function selectSource(name) {
    sourcePane = name === "servers" ? "servers" : "settings";
    commonView = null;
    showPane();
  }

function selectCommonView(name) {
    commonView = name;
    showPane();
  }
