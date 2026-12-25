// Модульные (поведенческие) тесты чистых функций фронтенда и renderStatus.
// Запуск: node tests/js_unit_tests.js app/static/js
// Модули грузятся как ES-модули (package.json type=module в app/static/js),
// DOM — минимальная заглушка с реестром элементов по id.
const path = require('path');
const { pathToFileURL } = require('url');

const dir = process.argv[2];
const names = [
  'core.js', 'config.js', 'strategies.js', 'presets.js', 'lists.js', 'backups.js',
  'system.js', 'vpn-core.js', 'vpn-servers.js', 'vpn-settings.js', 'vpn-targets.js',
  'upgrades.js', 'wire.js',
];

async function main() {

function mkEl(tag = 'div') {
  const el = {
    tagName: String(tag).toUpperCase(),
    id: '',
    _text: '',
    _html: '',
    value: '',
    checked: false,
    style: {},
    dataset: {},
    open: false,
    title: '',
    disabled: false,
    hidden: false,
    className: '',
    type: '',
    children: [],
    childNodes: [],
    classList: {
      _s: new Set(),
      add(...c) { c.forEach((x) => this._s.add(x)); },
      remove(...c) { c.forEach((x) => this._s.delete(x)); },
      toggle(c, f) {
        if (f === undefined) { this._s.has(c) ? this._s.delete(c) : this._s.add(c); }
        else if (f) this._s.add(c); else this._s.delete(c);
      },
      contains(c) { return this._s.has(c); },
    },
    _attrs: {},
    addEventListener() {},
    removeEventListener() {},
    setAttribute(k, v) { el._attrs[k] = String(v); },
    removeAttribute(k) { delete el._attrs[k]; },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(el._attrs, k) ? el._attrs[k] : null; },
    append(...nodes) { for (const n of nodes) { el.children.push(n); el.childNodes.push(n); } },
    appendChild(n) { el.children.push(n); el.childNodes.push(n); return n; },
    prepend(...nodes) { el.children.unshift(...nodes); el.childNodes.unshift(...nodes); },
    replaceChildren(...nodes) {
      el.children.length = 0;
      el.childNodes.length = 0;
      for (const n of nodes) { el.children.push(n); el.childNodes.push(n); }
    },
    remove() {},
    insertBefore() {},
    querySelector() { return mkEl(); },
    querySelectorAll() { return []; },
    closest() { return null; },
    focus() {},
    click() {},
    contains() { return false; },
    scrollIntoView() {},
    get firstChild() { return el.childNodes[0] || null; },
    get lastElementChild() { return el.children[el.children.length - 1] || null; },
    get textContent() { return el._text; },
    set textContent(v) { el._text = String(v); },
    get innerHTML() { return el._html; },
    set innerHTML(v) { el._html = String(v); if (v === '') { el.children.length = 0; el.childNodes.length = 0; } },
  };
  return el;
}

const elements = {};
const document = {
  getElementById(id) {
    if (!elements[id]) { elements[id] = mkEl(); elements[id].id = id; }
    return elements[id];
  },
  querySelector() { return mkEl(); },
  querySelectorAll() { return []; },
  createElement(tag) { return mkEl(tag); },
  createTextNode(t) { return { textContent: String(t), nodeType: 3 }; },
  createDocumentFragment() { return mkEl('fragment'); },
  addEventListener() {},
  removeEventListener() {},
  body: mkEl('body'),
  documentElement: mkEl('html'),
  head: mkEl('head'),
  activeElement: null,
  contains() { return false; },
};

const storage = { getItem() { return null; }, setItem() {}, removeItem() {} };
const pending = () => new Promise(() => {});
function setGlobal(name, value) {
  try {
    Object.defineProperty(globalThis, name, { value, writable: true, configurable: true });
  } catch (e) {
    globalThis[name] = value;
  }
}
setGlobal('document', document);
setGlobal('navigator', { userAgent: 'node', clipboard: { writeText() { return Promise.resolve(); } } });
setGlobal('location', { href: 'http://127.0.0.1/', origin: 'http://127.0.0.1', protocol: 'http:', host: '127.0.0.1' });
setGlobal('sessionStorage', storage);
setGlobal('localStorage', storage);
setGlobal('addEventListener', () => {});
setGlobal('removeEventListener', () => {});
setGlobal('fetch', pending);
setGlobal('setTimeout', () => 1);
setGlobal('setInterval', () => 1);
setGlobal('clearTimeout', () => {});
setGlobal('clearInterval', () => {});
setGlobal('requestAnimationFrame', () => 1);
setGlobal('cancelAnimationFrame', () => {});
setGlobal('URL', URL);
setGlobal('URLSearchParams', URLSearchParams);
setGlobal('performance', { now: () => 0 });
setGlobal('btoa', (s) => Buffer.from(String(s), 'binary').toString('base64'));
setGlobal('atob', (s) => Buffer.from(String(s), 'base64').toString('binary'));
setGlobal('TextEncoder', TextEncoder);
setGlobal('window', globalThis);
setGlobal('self', globalThis);

const modules = {};
for (const name of names) {
  modules[name] = await import(pathToFileURL(path.join(dir, name)).href);
}
const G = Object.assign({}, ...names.map((name) => modules[name]));
// Фиксируем «сейчас» для fmtAgo: 1800000000 c.
Date.now = () => 1800000000000;

let passed = 0;
let failed = 0;
function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log('OK', name);
  } catch (e) {
    failed += 1;
    console.log('FAIL', name, '\n ', (e && e.stack) || e);
  }
}
function eq(actual, expected, msg = '') {
  if (actual !== expected) {
    throw new Error(`${msg} ожидалось ${JSON.stringify(expected)}, получено ${JSON.stringify(actual)}`);
  }
}
function ok(value, msg = 'ожидалось истинное значение') {
  if (!value) throw new Error(msg);
}
function walk(node, fn) {
  if (!node || typeof node !== 'object') return;
  fn(node);
  for (const child of node.children || []) walk(child, fn);
}
function byTag(node, tag) {
  const out = [];
  walk(node, (n) => { if (n.tagName === tag) out.push(n); });
  return out;
}
function byClass(node, cls) {
  const out = [];
  walk(node, (n) => {
    if (typeof n.className === 'string' && n.className.split(/\s+/).includes(cls)) out.push(n);
  });
  return out;
}
function allText(node) {
  const parts = [];
  walk(node, (n) => { if (typeof n.textContent === 'string' && n.textContent) parts.push(n.textContent); });
  return parts.join(' | ');
}

const NOW = 1800000000;

test('fmtVpnTtl', () => {
  eq(G.fmtVpnTtl(0), 'истёк');
  eq(G.fmtVpnTtl(-10), 'истёк');
  eq(G.fmtVpnTtl(null), 'истёк');
  eq(G.fmtVpnTtl(30), 'осталось 1 мин');
  eq(G.fmtVpnTtl(90), 'осталось 2 мин');
  eq(G.fmtVpnTtl(3600), 'осталось 1 ч');
  eq(G.fmtVpnTtl(5400), 'осталось 1 ч 30 мин');
  eq(G.fmtVpnTtl(7200), 'осталось 2 ч');
});

test('fmtBytes', () => {
  eq(G.fmtBytes(0), '0 B');
  eq(G.fmtBytes(1023), '1023 B');
  eq(G.fmtBytes(1024), '1 KiB');
  eq(G.fmtBytes(1536), '2 KiB');
  eq(G.fmtBytes(1048576), '1.0 MiB');
  eq(G.fmtBytes(1572864), '1.5 MiB');
  eq(G.fmtBytes(1073741824), '1.0 GiB');
  eq(G.fmtBytes(2684354560), '2.5 GiB');
});

test('fmtAgo', () => {
  eq(G.fmtAgo(0), 'ещё не обновлялась');
  eq(G.fmtAgo(''), 'ещё не обновлялась');
  eq(G.fmtAgo(NOW), 'только что');
  eq(G.fmtAgo(NOW - 89), 'только что');
  eq(G.fmtAgo(NOW - 90), '2 мин назад');
  eq(G.fmtAgo(NOW - 600), '10 мин назад');
  eq(G.fmtAgo(NOW - 7200), '2 ч назад');
  eq(G.fmtAgo(NOW - 172800), '2 дн назад');
});

test('fmtSince и fmtMtime', () => {
  eq(G.fmtSince(''), '—');
  eq(G.fmtSince(null), '—');
  eq(G.fmtSince('2026-12-25T10:20:30'), '2026-12-25 10:20');
  eq(G.fmtSince('2026-12-25 10:20:30'), '2026-12-25 10:20');
  eq(G.fmtSince('странное значение'), 'странное значение');
  eq(G.fmtMtime(''), '');
  eq(G.fmtMtime('2026-12-25T10:20'), '2026-12-25 10:20');
});

test('vpnServerSearchText: активный сервер', () => {
  const sources = [{ id: 's1', kind: 'subscription', label: 'Geodema Network', url_hint: 'https://sub.example/…' }];
  const s = {
    name: '🇩🇪 DE#1', country_ru: 'Германия', country: 'Германия', country_code: 'de', flag: '🇩🇪',
    source_ids: ['s1'], host: '203.0.113.10', port: 443, protocol: 'vless', transport: 'tcp',
    security: 'reality', state: 'active', ping: 42, speed: 37.2,
  };
  const txt = G.vpnServerSearchText(s, sources);
  for (const part of ['de#1', 'германия', 'geodema network', '203.0.113.10', '443', 'vless', 'tcp',
    'reality', 'активен', '42', '37.2']) {
    ok(txt.includes(part), `search text должен содержать ${part}: ${txt}`);
  }
  ok(!txt.includes('подписка') && !txt.includes('пинг') && !txt.includes('резерв'),
    `лишние подписи в поиске: ${txt}`);
});

test('vpnServerSearchText: missing и резерв', () => {
  const missing = { name: 'DE#1', host: '203.0.113.10', port: 443, state: 'missing', ping: null, ping_at: 1700000000, speed: null };
  const t1 = G.vpnServerSearchText(missing, []);
  ok(t1.includes('нет в подписке') && t1.includes('нет ответа'), t1);
  const reserve = { name: 'NL', host: 'h', state: 'reserve' };
  ok(G.vpnServerSearchText(reserve, []).includes('резерв'));
});

test('vpnSourceCaption и vpnRegistrySourceBadge', () => {
  eq(G.vpnRegistrySourceBadge('subscription'), 'подписка');
  eq(G.vpnRegistrySourceBadge('awg_config'), 'AWG');
  eq(G.vpnRegistrySourceBadge('manual_link'), 'ссылка');
  eq(G.vpnSourceCaption({ label: 'Geodema Network', kind: 'subscription', url_hint: 'https://sub.example/…' }), 'Geodema Network');
  eq(G.vpnSourceCaption({ label: 'XRAY подписка', kind: 'subscription', url_hint: 'https://sub.example/…' }), 'sub.example');
  eq(G.vpnSourceCaption({ label: '', kind: 'manual_link', url_hint: 'vless://…', id: 'link-1' }), 'vless://…');
  eq(G.vpnSourceCaption(null), '—');
});

test('renderStatus: DOM-заглушка обновляет тексты и кнопки', () => {
  G.renderStatus({
    state: 'active', service: 'zapret2', unit_file_state: 'enabled',
    active_since: '2026-12-25T10:20:00', mode: 'nsenter',
  });
  eq(elements['state-text'].textContent, 'работает');
  eq(elements['state-badge'].className, 'badge active');
  eq(elements['state-badge'].title, 'zapret2 · systemd');
  eq(elements['unit-file'].textContent, 'включён');
  eq(elements['active-since'].textContent, '2026-12-25 10:20');
  eq(elements['mode'].textContent, 'nsenter');
  eq(elements['btn-start'].disabled, true);
  eq(elements['btn-stop'].disabled, false);
  eq(elements['btn-restart'].disabled, false);

  G.renderStatus({ state: 'failed', service: '', unit_file_state: '', active_since: '', mode: '' });
  eq(elements['state-text'].textContent, 'ошибка');
  eq(elements['state-badge'].title, 'systemd-сервис');
  eq(elements['unit-file'].textContent, '—');
  eq(elements['active-since'].textContent, '—');
  eq(elements['btn-start'].disabled, false);
  eq(elements['btn-stop'].disabled, false);
});

test('encodeBasicAuth: ASCII и UTF-8', () => {
  eq(G.encodeBasicAuth('admin', 'secret'), 'Basic ' + Buffer.from('admin:secret', 'utf8').toString('base64'));
  eq(G.encodeBasicAuth('админ', 'пароль'), 'Basic ' + Buffer.from('админ:пароль', 'utf8').toString('base64'));
});

test('renderIndicators: DOM-заглушка строит индикаторы', () => {
  G.renderIndicators([
    { key: 'wan', label: 'WAN', ok: true, detail: 'шлюз доступен' },
    { key: 'dns', label: 'DNS', ok: false, detail: 'DoT не активен' },
    { key: 'hold', label: 'Удержание', ok: null, detail: 'fail-open' },
  ]);
  const box = elements['services-indicators'];
  eq(box.children.length, 3);
  eq(box.children[0].className, 'ind ok');
  eq(box.children[1].className, 'ind no');
  eq(box.children[2].className, 'ind idle');
  const first = box.children[0];
  eq(first.children[0].className, 'dot');
  eq(first.children[1].tagName, 'B');
  eq(first.children[1].textContent, 'WAN');
  eq(first.children[2].textContent, 'шлюз доступен');
  eq(box.children[1].children[1].textContent, 'DNS');
  eq(box.children[1].children[2].textContent, 'DoT не активен');
});

test('renderVpnCore: плоские строки ядра и мета-строка', () => {
  const wrap = G.renderVpnCore({
    timer: { state: 'active', state_label: 'работает' },
    fail_policy: 'open',
    hold: false,
    protocols: [
      { label: 'VLESS', state: 'active', state_label: 'работает', active: true, role: 'основной', detail: 'AT · 12 мс' },
      { label: 'AmneziaWG', state: 'inactive', state_label: 'остановлен', active: false, role: 'резерв', detail: 'свои конфиги' },
    ],
    lists: { learned: 2, learned_ips: 1, hopeless: 3 },
  });
  eq(wrap.className, 'vpn-core-flat');
  const rows = byClass(wrap, 'vpn-row');
  eq(rows.length, 3);
  ok(allText(rows[0]).includes('VPN ядро'));
  ok(allText(rows[0]).includes('таймер 10 с · политика: open'));
  eq(byClass(rows[0], 'badge')[0].className, 'badge active');
  const vless = allText(rows[1]);
  ok(vless.includes('VLESS') && vless.includes('активен · основной · AT · 12 мс'), vless);
  const awg = allText(rows[2]);
  ok(awg.includes('AmneziaWG') && awg.includes('резерв · свои конфиги'), awg);
  eq(byClass(rows[2], 'badge')[0].className, 'badge inactive');
  eq(byClass(wrap, 'vpn-core-meta')[0].textContent,
    'списки: 2 domains · 1 IP · 3 безнад. · удержание: нет');
});

test('renderVpnSettingsSummary: сводка и пустое состояние', () => {
  G.renderVpnSettingsSummary(null);
  eq(elements['vpn-settings-summary'].textContent, 'VPN-ядро: статус недоступен');
  eq(elements['vpn-settings-lists-info'].textContent, '—');

  G.renderVpnSettingsSummary({
    timer: { state_label: 'работает' }, fail_policy: 'closed', hold: true,
    lists: { learned: 2, learned_ips: 1, hopeless: 3 },
  });
  eq(elements['vpn-settings-summary'].textContent,
    'VPN-ядро: таймер работает · политика: closed · удержание: да · списки: 2 domains · 1 IP · 3 безнад.');
  ok(elements['vpn-settings-lists-info'].textContent.includes('/var/lib/amnezia/vpn/manual-domains.txt'));
});

test('renderVpnLists: learned/IP/hopeless и ручные списки', () => {
  G.renderVpnLists({
    counts: { learned: 1, learned_ips: 1, hopeless: 1, manual_domains: 2, manual_ips: 1 },
    learned: [{ value: 'example.com', expires_in: 120 }],
    learned_ips: [{ value: '203.0.113.7', expires_in: 3600 }],
    hopeless: [{ value: 'bad.example', expires_in: 0 }],
    manual_domains: ['a.com', 'b.com'],
    manual_ips: ['1.2.3.4'],
  });
  eq(elements['split-tspu-count'].textContent, '(1 domains · 1 IP)');
  eq(elements['vpn-hopeless-count'].textContent, '(1)');
  const targets = elements['vpn-targets-list'];
  eq(targets.children.length, 2);
  const learnedRow = targets.children[0];
  eq(learnedRow.className, 'split-item');
  eq(byClass(learnedRow, 'badge')[0].className, 'badge active');
  eq(byClass(learnedRow, 'badge')[0].textContent, 'домен');
  eq(byClass(learnedRow, 'mono')[0].textContent, 'example.com');
  eq(byClass(learnedRow, 'vpn-ttl')[0].textContent, 'осталось 2 мин');
  const del = byTag(learnedRow, 'BUTTON')[0];
  eq(del.textContent, '✕');
  ok(del.classList.contains('danger'));
  const ipRow = targets.children[1];
  eq(byClass(ipRow, 'badge')[0].textContent, 'IP');
  eq(byClass(ipRow, 'mono')[0].textContent, '203.0.113.7');
  eq(byClass(ipRow, 'vpn-ttl')[0].textContent, 'осталось 1 ч');

  const hopeless = elements['vpn-hopeless-list'];
  eq(hopeless.children.length, 1);
  eq(hopeless.children[0].className, 'split-item');
  eq(byClass(hopeless.children[0], 'badge')[0].className, 'badge inactive');
  eq(byClass(hopeless.children[0], 'badge')[0].textContent, 'авто');
  eq(byClass(hopeless.children[0], 'mono')[0].textContent, 'bad.example');
  eq(byClass(hopeless.children[0], 'vpn-ttl')[0].textContent, 'истёк');

  eq(elements['vpn-manual-domains'].value, 'a.com\nb.com');
  eq(elements['vpn-manual-ips'].value, '1.2.3.4');
  eq(elements['vpn-manual-status'].textContent, 'ручные: 2 domains · 1 IP');

  // пустые авто-списки — заглушки
  G.renderVpnLists({ counts: {}, learned: [], learned_ips: [], hopeless: [], manual_domains: [], manual_ips: [] });
  eq(elements['vpn-targets-list'].children.length, 1);
  eq(elements['vpn-targets-list'].children[0].className, 'log-empty');
  ok(elements['vpn-targets-list'].children[0].textContent.includes('авто-целей нет'));
  eq(elements['vpn-hopeless-list'].children.length, 1);
  eq(elements['vpn-hopeless-list'].children[0].textContent, 'авто-безнадёжных нет');
});

const REGISTRY_FIXTURE = {
  counts: { total: 2, active: 1, reserve: 1, missing: 0, favorite: 1 },
  active: 'vless:203.0.113.10:443',
  missing_retention_days: 14,
  sources: [
    { id: 'sub-1', kind: 'subscription', label: 'Geodema Network', url_hint: 'https://sub.example/…',
      server_count: 2, last_refresh: NOW - 600, last_error: '' },
    { id: 'link-1', kind: 'manual_link', label: 'Ручная ссылка', url_hint: 'vless://…',
      server_count: 0, last_refresh: 0, last_error: 'нет связи' },
  ],
  servers: [
    { id: 'vless:203.0.113.10:443', name: 'DE#1', host: '203.0.113.10', port: 443,
      protocol: 'vless', transport: 'tcp', security: 'reality', country_ru: 'Германия',
      flag: '🇩🇪', state: 'active', favorite: true, ping: 42, ping_at: NOW,
      speed: 37.2, source_ids: ['sub-1'] },
    { id: 'vless:203.0.113.11:443', name: 'NL#2', host: '203.0.113.11', port: 443,
      protocol: 'hysteria2', transport: 'quic', state: 'reserve', favorite: false,
      ping: null, ping_at: NOW - 60, source_ids: ['sub-1'] },
  ],
};

test('renderVpnRegistry: счётчики, источники и плитки', () => {
  modules['vpn-servers.js'].vpnHiddenSources.clear();
  modules['vpn-servers.js'].setVpnServerSearch("");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  eq(elements['vpn-servers-count'].textContent,
    '(всего 2 · активно 1 · резерв 1 · нет в подписке 0 · ★ 1)');
  eq(elements['vpn-servers-info'].textContent,
    'активный: DE#1 · 203.0.113.10:443 · пропавшие из подписки хранятся 14 дн (★ — бессрочно)');

  const srcTiles = elements['vpn-sources-list'].children;
  eq(srcTiles.length, 2);
  eq(srcTiles[0].className, 'vpn-source-tile kind-subscription');
  eq(byClass(srcTiles[0], 'badge')[0].textContent, 'подписка');
  eq(byClass(srcTiles[0], 'badge')[0].className, 'badge active');
  eq(byClass(srcTiles[0], 'svc-name')[0].textContent, 'Geodema Network');
  const meta0 = byClass(srcTiles[0], 'vpn-source-meta')[0].textContent;
  ok(meta0.includes('серверов: 2') && meta0.includes('обновлён: 10 мин назад'), meta0);
  const srcBtns0 = byTag(srcTiles[0], 'BUTTON').map((b) => b.textContent);
  eq(srcBtns0.join('|'), '⟳ Обновить|Удалить');
  eq(byTag(srcTiles[0], 'INPUT')[0].checked, true);
  eq(srcTiles[1].className, 'vpn-source-tile kind-manual_link');
  eq(byClass(srcTiles[1], 'badge')[0].textContent, 'ссылка');
  eq(byClass(srcTiles[1], 'badge')[0].className, 'badge inactive');
  eq(byTag(srcTiles[1], 'BUTTON').map((b) => b.textContent).join('|'), 'Удалить');
  const errEl = byClass(srcTiles[1], 'vpn-source-error')[0];
  eq(errEl.textContent, 'ошибка: нет связи');

  const tiles = elements['vpn-servers-list'].children;
  eq(tiles.length, 2);
  const t0 = tiles[0];
  eq(t0.className, 'vpn-tile state-active fav');
  eq(t0.title, 'DE#1 — 203.0.113.10:443');
  ok(allText(t0).includes('🇩🇪 Германия'));
  eq(byClass(t0, 'vpn-tile-name')[0].textContent, 'DE#1');
  eq(byClass(t0, 'vpn-tile-sub')[0].textContent, 'Подписка: Geodema Network');
  const ping0 = byClass(t0, 'vpn-tile-ping')[0];
  eq(ping0.textContent, 'Пинг: 42 мс');
  ok(ping0.classList.contains('ok'));
  eq(byClass(t0, 'vpn-tile-state')[0].textContent, 'активен');
  eq(byClass(t0, 'vpn-tile-meta')[0].textContent,
    'vless/tcp · 203.0.113.10:443 · 37.2 Мбит/с');
  eq(byTag(t0, 'BUTTON').map((b) => b.textContent).join('|'), '★|Отключить');

  const t1 = tiles[1];
  eq(t1.className, 'vpn-tile state-reserve');
  const geoBtn = byClass(t1, 'vpn-tile-geo-btn')[0];
  eq(geoBtn.tagName, 'BUTTON');
  eq(geoBtn.textContent, 'страна не определена');
  eq(geoBtn.getAttribute('aria-label'), 'Определить страну для этого сервера');
  eq(byClass(t1, 'vpn-tile-ping')[0].textContent, 'Пинг: нет ответа');
  eq(byClass(t1, 'vpn-tile-state')[0].textContent, 'резерв');
  eq(byClass(t1, 'vpn-tile-meta')[0].textContent, 'Hysteria2/QUIC · 203.0.113.11:443');
  eq(byTag(t1, 'BUTTON').map((b) => b.textContent).join('|'),
    'страна не определена|☆|Подключить|Удалить');
});

test('renderVpnRegistry: поиск и скрытие фильтром подписки', () => {
  modules['vpn-servers.js'].vpnHiddenSources.clear();
  modules['vpn-servers.js'].setVpnServerSearch("германия");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  eq(elements['vpn-servers-list'].children.length, 1);
  eq(byClass(elements['vpn-servers-list'].children[0], 'vpn-tile-name')[0].textContent, 'DE#1');
  ok(elements['vpn-servers-count'].textContent.endsWith(' · показано 1'));

  modules['vpn-servers.js'].setVpnServerSearch("zzz");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  eq(elements['vpn-servers-list'].children.length, 1);
  const note = elements['vpn-servers-list'].children[0];
  eq(note.className, 'log-empty');
  ok(note.textContent.includes('ничего не найдено по фильтру «zzz»'), note.textContent);

  modules['vpn-servers.js'].setVpnServerSearch("");
  modules['vpn-servers.js'].vpnHiddenSources.add("sub-1");
  G.renderVpnRegistry(REGISTRY_FIXTURE);
  eq(elements['vpn-servers-list'].children.length, 1);
  ok(elements['vpn-servers-list'].children[0].textContent
    .includes('все серверы скрыты фильтрами подписок'));
  modules['vpn-servers.js'].vpnHiddenSources.clear();
  modules['vpn-servers.js'].setVpnServerSearch("");
});

if (failed > 0) {
  console.log(`FAILED ${failed}, passed ${passed}`);
  process.exit(1);
}
console.log(`ALL OK (${passed})`);
Promise.resolve().then(() => process.exit(0));
}

main().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
