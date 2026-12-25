// vpn-core.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- Smart VPN (split) ------------------------------------------------

import { $, activeTab, api, confirmDialog, log, promptDialog, showToast } from "./core.js";
import { loadVpnRegistry } from "./vpn-servers.js";
import { loadVpnSettings } from "./vpn-settings.js";
import { emptyNote, loadHopelessText, loadVpnLists } from "./vpn-targets.js";

export let splitLogTimer = null;

export let splitCheckBusy = false;

export function fmtBytes(n) {
    if (n >= 1073741824) return (n / 1073741824).toFixed(1) + " GiB";
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MiB";
    if (n >= 1024) return (n / 1024).toFixed(0) + " KiB";
    return n + " B";
  }

export async function loadSplit() {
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

export function renderSplit(data) {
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

export let sourcePane = "settings";

// null | tspu | hopeless | log

export let commonView = null;

export function setSplitStatus(text) {
    const el = $("split-status");
    if (el) el.textContent = text || "";
    const top = $("split-status-top");
    if (top) top.textContent = text || "";
  }

export async function splitCheck() {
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

// --- DNS-мониторинг (диагностика) ---------------------------------------
export let dnsMonitorBusy = false;

export function dnsCell(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
}

export function dnsStatusText(status) {
    const map = {
      ok: "OK", timeout: "таймаут", servfail: "SERVFAIL", nxdomain: "NXDOMAIN",
      refused: "REFUSED", nodata: "нет A", error: "ошибка",
    };
    return map[status] || String(status || "—");
}

export function renderDnsMonitor(data) {
    const summary = $("dns-summary");
    const susp = data.suspicious || [];
    const fails = susp.filter((s) => s.severity === "fail");
    const diffs = susp.filter((s) => s.severity === "diff");
    if (summary) {
      const when = data.checked_at ? new Date(data.checked_at).toLocaleTimeString("ru-RU") : "—";
      summary.textContent = "проверено " + when + " · выборочных отказов: " + fails.length +
        " · других ответов: " + diffs.length + (data.cached ? " (кэш)" : "");
      summary.style.color = fails.length ? "var(--amber)" : "";
    }
    const up = $("dns-upstream");
    if (up) {
      up.textContent = "Текущий upstream (systemd-resolved): " +
        ((data.upstream && data.upstream.length) ? data.upstream.join(", ") : "—") +
        " · доменов: " + ((data.domains || []).length) + " · таймаут пробы: " + (data.timeout_sec || "—") + " с";
    }

    const box = $("dns-resolvers");
    if (box) {
      box.replaceChildren();
      const table = dnsCell("table", "dns-table");
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      for (const h of ["Резолвер", "IP", "UDP/53", "DoT/853", "Вердикт", "Аномалии"]) {
        hr.append(dnsCell("th", "", h));
      }
      thead.append(hr);
      table.append(thead);
      const tbody = document.createElement("tbody");
      const verdictText = { ok: "норма", warn: "подозрительно", info: "другой IP", down: "недоступен" };
      for (const r of data.resolvers || []) {
        const tr = document.createElement("tr");
        tr.append(dnsCell("td", "", r.name));
        tr.append(dnsCell("td", "mono", r.ip));
        tr.append(dnsCell("td", "", r.ok + "/" + r.total + (r.avg_ms != null ? " · ~" + r.avg_ms + " мс" : "")));
        const dot = r.dot || {};
        tr.append(dnsCell("td", "", dot.ok ? "✓" + (dot.ms != null ? " " + dot.ms + " мс" : "") : "✗"));
        const vd = dnsCell("td");
        vd.append(dnsCell("span", "dns-badge " + (r.verdict || "ok"), verdictText[r.verdict] || r.verdict || "—"));
        tr.append(vd);
        const an = dnsCell("td");
        const items = (r.fails || []).map((x) => [x, "fail"]).concat((r.diffs || []).map((x) => [x, "diff"]));
        if (!items.length) {
          an.textContent = "—";
        } else {
          for (const [x, kind] of items) {
            const tag = dnsCell("span", kind === "fail" ? "dns-bad" : "dns-diff",
              x.domain + ": " + (kind === "fail" ? dnsStatusText(x.kind) : "другой IP"));
            tag.style.display = "block";
            an.append(tag);
          }
        }
        tr.append(an);
        tbody.append(tr);
      }
      table.append(tbody);
      box.append(table);
    }

    const mbox = $("dns-matrix");
    if (mbox) {
      mbox.replaceChildren();
      const table = dnsCell("table", "dns-table dns-matrix");
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      hr.append(dnsCell("th", "", "домен"));
      for (const r of data.resolvers || []) {
        const th = dnsCell("th", "", r.name);
        th.title = r.ip;
        hr.append(th);
      }
      thead.append(hr);
      table.append(thead);
      const tbody = document.createElement("tbody");
      for (const domain of data.domains || []) {
        const tr = document.createElement("tr");
        tr.append(dnsCell("td", "mono", domain));
        for (const r of data.resolvers || []) {
          const cell = ((data.matrix || {})[r.ip] || {})[domain] || {};
          const td = dnsCell("td", cell.flag ? (cell.flag === "different" ? "dns-diff" : "dns-bad") : "", dnsStatusText(cell.status));
          if (cell.ms != null && cell.status === "ok") td.title = cell.ms + " мс";
          tr.append(td);
        }
        tbody.append(tr);
      }
      table.append(tbody);
      mbox.append(table);
    }
}

export let dnsServersData = null;

let dnsServersBusy = false;

function dnsCheckSummary(check) {
    if (!check) return "";
    if (check.ok && !check.partial) {
      const ms = check.ms != null ? " · " + check.ms + " мс" : "";
      const dot = check.dot_ok ? " · DoT ✓" : " · DoT ✗";
      return "Проверка: OK" + ms + dot;
    }
    if (check.partial) return "Проверка: частично";
    return "Проверка: ошибка";
  }

function dnsCheckClass(check) {
    if (!check) return "";
    return check.ok && !check.partial ? "ok" : "warn";
  }

export function renderDnsServers(data) {
    dnsServersData = data;
    const counts = data.counts || {};
    if ($("dns-servers-count")) {
      $("dns-servers-count").textContent =
        "(всего " + (counts.total || 0) +
        " · активен " + (counts.active || 0) +
        " · резерв " + (counts.reserve || 0) + ")";
    }
    if ($("dns-servers-info")) {
      const upstream = (data.upstream || []).join(", ") || "—";
      const configured = (data.configured || []).join(", ") || "—";
      const policy = data.policy || {};
      $("dns-servers-info").textContent =
        "upstream: " + upstream + " · netplan: " + configured +
        " · DoT: " + (data.dns_over_tls || "?") +
        " · policy routing: " + (policy.ok ? "OK" : "требует восстановления");
    }
    const box = $("dns-servers-list");
    if (!box) return;
    box.replaceChildren();
    const list = data.servers || [];
    if (!list.length) {
      box.append(emptyNote("DNS-серверы не добавлены — нажмите «Добавить»"));
    }
    for (const s of list) {
      const active = Boolean(s.active);
      const tile = document.createElement("div");
      tile.className = "vpn-tile dns-tile state-" + (active ? "active" : "reserve");
      tile.title = (s.name || "") + " — " + (s.ips || []).join(", ");
      const head = document.createElement("div");
      head.className = "vpn-tile-head";
      const name = document.createElement("span");
      name.className = "vpn-tile-country";
      name.textContent = s.name || s.id;
      const state = document.createElement("span");
      state.className = "vpn-tile-state state-" + (active ? "active" : "reserve");
      state.textContent = active ? "активен" : "резерв";
      head.append(name, state);

      const sub = document.createElement("div");
      sub.className = "vpn-tile-sub";
      sub.textContent = (s.ips || []).join(", ");

      const stats = document.createElement("div");
      stats.className = "vpn-tile-stats";
      const checkEl = document.createElement("span");
      checkEl.className = "vpn-tile-ping " + dnsCheckClass(s.last_check);
      checkEl.textContent = s.last_check
        ? dnsCheckSummary(s.last_check)
        : "Проверка: не выполнялась";
      stats.append(checkEl);

      const meta = document.createElement("div");
      meta.className = "vpn-tile-meta";
      meta.textContent = s.last_check && s.last_check.at
        ? "проверен " + new Date(Number(s.last_check.at) * 1000).toLocaleString("ru-RU")
        : "systemd-resolved / DoT";

      const acts = document.createElement("div");
      acts.className = "vpn-tile-actions";
      if (!active) {
        const go = document.createElement("button");
        go.className = "btn small apply";
        go.textContent = "Подключить";
        go.addEventListener("click", () => dnsServerAction(s.id, "activate", go));
        acts.append(go);
      }
      const checkBtn = document.createElement("button");
      checkBtn.className = "btn small";
      checkBtn.textContent = "Проверить";
      checkBtn.addEventListener("click", () => dnsServerAction(s.id, "check", checkBtn));
      acts.append(checkBtn);
      if (!active) {
        const del = document.createElement("button");
        del.className = "btn small stop";
        del.textContent = "Удалить";
        del.addEventListener("click", () => dnsServerAction(s.id, "delete", del));
        acts.append(del);
      }
      tile.append(head, sub, stats, meta, acts);
      box.append(tile);
    }
  }

export async function loadDnsServers() {
    try {
      const data = await api("/api/dns/servers");
      renderDnsServers(data);
    } catch (error) {
      if ($("dns-servers-list")) {
        $("dns-servers-list").replaceChildren(emptyNote("ошибка: " + error.message));
      }
      if ($("dns-servers-info")) $("dns-servers-info").textContent = "ошибка: " + error.message;
      showToast("DNS: " + error.message, "err");
    }
  }

export async function addDnsServer() {
    const raw = await promptDialog(
      "Вставьте DNS-серверы: IP через запятую. Можно указать название через «;» — например: Яндекс DNS; 77.88.8.8, 77.88.8.1",
      { title: "Добавить DNS-сервер", placeholder: "77.88.8.8, 77.88.8.1", okLabel: "Добавить" }
    );
    if (raw === null) return;
    const address = raw.trim();
    if (!address) {
      showToast("Пустой адрес", "err");
      return;
    }
    const btn = $("btn-dns-add");
    if (btn) btn.disabled = true;
    try {
      const data = await api("/api/dns/servers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ address }),
      });
      renderDnsServers(data);
      showToast("DNS-сервер добавлен — нажмите «Подключить»", "ok");
    } catch (error) {
      showToast(error.message, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

export async function dnsServerAction(id, action, btn) {
    if (dnsServersBusy) return;
    const srv = dnsServersData && (dnsServersData.servers || []).find((s) => s.id === id);
    const title = srv ? (srv.name || id) : id;
    if (action === "activate") {
      const ok = await confirmDialog(
        "Переключить systemd-resolved на DNS «" + title + "»?\n\nПосле смены проверяется policy routing (ip rule 0x100 → table 100) и восстанавливается при необходимости.",
        { title: "Подключение DNS" }
      );
      if (!ok) return;
    }
    if (action === "delete") {
      const ok = await confirmDialog("Удалить DNS-сервер «" + title + "»?", {
        title: "Удаление DNS-сервера", danger: true,
      });
      if (!ok) return;
    }
    dnsServersBusy = true;
    const oldText = btn ? btn.textContent : "";
    if (btn) {
      btn.disabled = true;
      btn.textContent = action === "check" ? "Проверяю…" : "Выполняю…";
    }
    try {
      const data = await api("/api/dns/servers/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id, action }),
      });
      renderDnsServers(data);
      if (action === "activate") {
        const msg = data.message || "DNS подключён";
        showToast(data.policy_restored
          ? "DNS подключён, policy routing восстановлен"
          : "DNS подключён", "ok");
        log(msg, "ok");
        await loadDnsMonitor(true);
      } else if (action === "check") {
        const check = data.check || {};
        const result = data.message || (check.ok ? "Проверка: OK" : "Проверка: ошибка");
        showToast(result, check.ok && !check.partial ? "ok" : "err");
      } else {
        showToast("DNS-сервер удалён", "ok");
      }
    } catch (error) {
      showToast(error.message, "err");
      await loadDnsServers();
    } finally {
      dnsServersBusy = false;
      if (btn) { btn.disabled = false; btn.textContent = oldText; }
    }
  }

export async function loadDnsMonitor(force = false) {
    if (dnsMonitorBusy) return;
    dnsMonitorBusy = true;
    const box = $("dns-resolvers");
    if (box) box.textContent = "проверяю резолверы (до ~10 с)…";
    const summary = $("dns-summary");
    if (summary) summary.textContent = "проверка…";
    try {
      const data = force
        ? await api("/api/dns/check", { method: "POST" })
        : await api("/api/dns/status");
      renderDnsMonitor(data);
    } catch (error) {
      if (box) box.textContent = "ошибка DNS-мониторинга: " + error.message;
      if (summary) summary.textContent = "ошибка";
      setSplitStatus("DNS-мониторинг: ошибка " + error.message);
    } finally {
      dnsMonitorBusy = false;
    }
}

export async function loadSplitLog() {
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

export function updateSplitLogTimer() {
    const enabled = activeTab() === "split" && commonView === "log" && $("split-log-auto").checked;
    if (splitLogTimer) {
      clearInterval(splitLogTimer);
      splitLogTimer = null;
    }
    if (enabled) splitLogTimer = setInterval(loadSplitLog, 5000);
  }

export function fitScrollView(id) {
    const view = $(id);
    if (!view || view.hidden) return;
    const top = view.getBoundingClientRect().top;
    view.style.maxHeight = Math.max(220, window.innerHeight - top - 20) + "px";
    view.style.overflow = "auto";
  }

export function fitHopeless() {
    const textarea = $("split-hopeless-text");
    const view = $("common-view") || $("split-view");
    if (!textarea || !view || view.hidden) return;
    const top = view.getBoundingClientRect().top;
    const height = Math.max(220, window.innerHeight - top - 20);
    textarea.style.height = Math.max(140, height - 120) + "px";
    textarea.style.maxHeight = (height - 120) + "px";
  }

export function fitSplitView() {
    fitScrollView("split-view");
    fitHopeless();
  }

export function fitCommonView() {
    fitScrollView("common-view");
    fitHopeless();
  }

export function fitCurrent() {
    if (commonView) fitCommonView();
    else if (sourcePane === "settings") fitScrollView("settings-view");
    else if (sourcePane === "dns") fitScrollView("dns-view");
    else if (sourcePane === "servers") fitScrollView("servers-view");
    else fitSplitView();
  }

export function loadCommonView(name) {
    if (name === "tspu") loadVpnLists();
    if (name === "hopeless") { loadVpnLists(); loadHopelessText(); }
    if (name === "log") loadSplitLog();
  }

export function showPane() {
    const isCommon = Boolean(commonView);
    document.querySelectorAll("[data-vpn-level]").forEach((btn) => {
      btn.classList.toggle("active", !isCommon && btn.dataset.vpnLevel === sourcePane);
    });
    document.querySelectorAll("[data-split-view]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.splitView === commonView);
    });
    const common = $("level-common");
    const settings = $("level-settings");
    const dns = $("level-dns");
    const servers = $("level-servers");
    if (common) common.hidden = !isCommon;
    if (settings) settings.hidden = isCommon || sourcePane !== "settings";
    if (dns) dns.hidden = isCommon || sourcePane !== "dns";
    if (servers) servers.hidden = isCommon || sourcePane !== "servers";
    if (isCommon) {
      document.querySelectorAll("#common-view .split-view-panel").forEach((panel) => {
        panel.classList.toggle("active", panel.id === "sv-panel-" + commonView);
      });
      loadCommonView(commonView);
      fitCommonView();
    } else if (sourcePane === "dns") {
      loadDnsServers();
      loadDnsMonitor();
      fitScrollView("dns-view");
    } else if (sourcePane === "servers") {
      loadVpnRegistry();
      fitScrollView("servers-view");
    } else if (sourcePane === "settings") {
      loadVpnSettings();
      fitScrollView("settings-view");
    }
    updateSplitLogTimer();
  }

export function selectSource(name) {
    sourcePane = (name === "servers" || name === "dns") ? name : "settings";
    commonView = null;
    showPane();
  }

export function selectCommonView(name) {
    commonView = name;
    showPane();
  }
