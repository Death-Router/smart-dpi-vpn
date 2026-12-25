// Runtime-smoke ES-модулей фронтенда (Node, dynamic import).
// Все 13 модулей должны импортироваться и исполняться без ошибок связывания
// import/export, ReferenceError и TDZ; DOM — минимальная заглушка.
const path = require('path');
const { pathToFileURL } = require('url');
const dir = process.argv[2];
const names = ['core.js','config.js','strategies.js','presets.js','lists.js','backups.js','system.js','vpn-core.js','vpn-servers.js','vpn-settings.js','vpn-targets.js','upgrades.js','wire.js'];
function mkEl() {
  const t = { _text: '', value: '', checked: false, style: {}, dataset: {}, open: false, title: '', disabled: false, hidden: false,
    textContent: '', innerHTML: '', className: '',
    classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } },
    addEventListener(){}, removeEventListener(){}, append(){}, appendChild(){}, remove(){}, insertBefore(){},
    querySelector(){ return mkEl(); }, querySelectorAll(){ return []; }, closest(){ return null; }, focus(){}, click(){},
    getAttribute(){ return null; }, setAttribute(){}, removeAttribute(){}, contains(){ return false; }, scrollIntoView(){},
  };
  return new Proxy(t, { get(o,p){ if (p in o) return o[p]; return undefined; }, set(o,p,v){ o[p]=v; return true; } });
}
const document = { getElementById(){ return mkEl(); }, querySelector(){ return mkEl(); }, querySelectorAll(){ return []; },
  createElement(){ return mkEl(); }, createTextNode(t){ return { textContent: String(t), nodeType: 3 }; },
  createDocumentFragment(){ return mkEl('fragment'); }, addEventListener(){}, removeEventListener(){},
  body: mkEl(), documentElement: mkEl(), head: mkEl(), activeElement: null, contains(){ return false; } };
const storage = { getItem(){ return null; }, setItem(){}, removeItem(){} };
const pending = () => new Promise(() => {});
function setGlobal(name, value) {
  try {
    Object.defineProperty(globalThis, name, { value, writable: true, configurable: true });
  } catch (e) {
    globalThis[name] = value;
  }
}
setGlobal('document', document);
setGlobal('navigator', { userAgent: 'node' });
setGlobal('location', { href: 'http://127.0.0.1/', origin: 'http://127.0.0.1', protocol: 'http:', host: '127.0.0.1' });
setGlobal('sessionStorage', storage);
setGlobal('localStorage', storage);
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
setGlobal('addEventListener', () => {});
setGlobal('removeEventListener', () => {});
setGlobal('window', globalThis);
setGlobal('self', globalThis);

(async () => {
  for (const name of names) {
    try {
      await import(pathToFileURL(path.join(dir, name)).href);
      console.log('OK', name);
    } catch (e) {
      console.log('FAIL', name, e.stack);
      process.exit(1);
    }
  }
  console.log('microtasks ok');
  process.exit(0);
})();
