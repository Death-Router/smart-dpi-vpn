// vpn-core.js — часть фронтенда Smart DPI VPN (ES-модуль; импортируется из wire.js и других модулей).
// --- Smart VPN (split) ------------------------------------------------

import { $, activeTab, api, log, showToast } from "./core.js";
import { loadVpnRegistry } from "./vpn-servers.js";
import { loadVpnSettings } from "./vpn-settings.js";
import { loadHopelessText, loadVpnLists } from "./vpn-targets.js";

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

const DNS_PRESETS = {
    yandex: ["77.88.8.8", "77.88.8.1"],
    cloudflare: ["1.1.1.1", "1.0.0.1"],
    google: ["8.8.8.8", "8.8.4.4"],
    quad9: ["9.9.9.9", "149.112.112.112"],
  };

export let dnsConfigData = null;

let dnsConfigBusy = false;

function parseDnsServers(text) {
    return String(text || "").split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
  }

function dnsPresetKey(servers) {
    const joined = (servers || []).join(",");
    return Object.keys(DNS_PRESETS).find((key) => DNS_PRESETS[key].join(",") === joined) || "custom";
  }

function renderDnsConfigStatus(data, overrideText) {
    const el = $("dns-config-status");
    if (!el) return;
    const policy = (data && data.policy) || {};
    const bits = [];
    if (overrideText) bits.push(overrideText);
    if (data && data.message && !overrideText) bits.push(data.message);
    if (policy.ok) {
      bits.push("policy routing: OK" + (policy.iface ? " (" + policy.iface + ")" : ""));
      el.style.color = "";
    } else {
      bits.push("policy routing: правило 0x100 / table 100 требуют восстановления");
      el.style.color = "var(--amber)";
    }
    if (data && Array.isArray(data.warnings) && data.warnings.length) {
      bits.push("предупреждения: " + data.warnings.join("; "));
    }
    el.textContent = bits.join(" · ") || "-";
  }

export function onDnsPresetChange() {
    const select = $("dns-config-preset");
    const input = $("dns-config-servers");
    if (!select || !input) return;
    const preset = DNS_PRESETS[select.value];
    if (preset) input.value = preset.join(", ");
  }

export function onDnsServersInput() {
    const select = $("dns-config-preset");
    const input = $("dns-config-servers");
    if (!select || !input) return;
    select.value = dnsPresetKey(parseDnsServers(input.value));
  }

export async function loadDnsConfig(keepInput = false) {
    try {
      const data = await api("/api/dns/config");
      dnsConfigData = data;
      const upstream = (data.upstream || []).join(", ") || "-";
      const configured = (data.configured || []).join(", ") || "-";
      const policy = data.policy || {};
      const pol = policy.ok ? "policy OK" : "policy требует восстановления";
      if ($("dns-config-current")) {
        $("dns-config-current").textContent =
          "upstream: " + upstream + " · netplan: " + configured +
          " · DoT: " + (data.dns_over_tls || "?") + " · " + pol;
      }
      const input = $("dns-config-servers");
      const servers = (data.configured && data.configured.length)
        ? data.configured
        : (data.upstream || []);
      if (input && !keepInput) {
        input.value = servers.join(", ");
        const select = $("dns-config-preset");
        if (select) select.value = dnsPresetKey(servers);
      }
      renderDnsConfigStatus(data);
    } catch (error) {
      if ($("dns-config-current")) $("dns-config-current").textContent = "ошибка: " + error.message;
      if ($("dns-config-status")) {
        $("dns-config-status").textContent = "не удалось получить настройки DNS: " + error.message;
        $("dns-config-status").style.color = "var(--red)";
      }
    }
  }

export async function applyDnsConfig() {
    if (dnsConfigBusy) return;
    const select = $("dns-config-preset");
    const input = $("dns-config-servers");
    let servers = parseDnsServers(input ? input.value : "");
    const preset = select ? DNS_PRESETS[select.value] : null;
    if (select && select.value !== "custom" && preset) servers = preset.slice();
    if (!servers.length) {
      showToast("Укажите DNS-серверы", "err");
      return;
    }
    const btn = $("btn-dns-apply");
    dnsConfigBusy = true;
    if (btn) { btn.disabled = true; btn.textContent = "Применяю…"; }
    if ($("dns-config-status")) {
      $("dns-config-status").textContent = "применяю DNS…";
      $("dns-config-status").style.color = "";
    }
    try {
      const data = await api("/api/dns/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ servers }),
      });
      dnsConfigData = data;
      const applied = (data.servers || servers).join(", ");
      const polMsg = data.policy_restored
        ? "policy routing восстановлен (" + (data.policy_actions || []).join(", ") + ")"
        : "policy routing в порядке";
      const msg = "DNS применены: " + applied + " · " + polMsg +
        (data.warnings && data.warnings.length ? " · " + data.warnings.join("; ") : "");
      showToast(data.policy_restored ? "DNS применены, policy routing восстановлен" : "DNS применены", "ok");
      log(msg, "ok");
      await loadDnsConfig(false);
      renderDnsConfigStatus(data, msg);
      await loadDnsMonitor(true);
    } catch (error) {
      if ($("dns-config-status")) {
        $("dns-config-status").textContent = "Ошибка: " + error.message;
        $("dns-config-status").style.color = "var(--red)";
      }
      showToast(error.message, "err");
    } finally {
      dnsConfigBusy = false;
      if (btn) { btn.disabled = false; btn.textContent = "Применить DNS"; }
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

export function selectSource(name) {
    sourcePane = name === "servers" ? "servers" : "settings";
    commonView = null;
    showPane();
  }

export function selectCommonView(name) {
    commonView = name;
    showPane();
  }
