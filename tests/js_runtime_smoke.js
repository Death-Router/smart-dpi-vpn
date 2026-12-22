const fs = require('fs');
const path = require('path');
const vm = require('vm');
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
  createElement(){ return mkEl(); }, addEventListener(){}, body: mkEl(), documentElement: mkEl(), head: mkEl() };
const storage = { getItem(){ return null; }, setItem(){}, removeItem(){} };
const pending = () => new Promise(() => {});
const sandbox = { console, document, navigator: { userAgent: 'node' }, location: { href: 'http://127.0.0.1/' },
  sessionStorage: storage, localStorage: storage, addEventListener(){}, removeEventListener(){}, fetch: pending, setTimeout(){ return 1; }, setInterval(){ return 1; },
  clearTimeout(){}, clearInterval(){}, requestAnimationFrame(){ return 1; }, cancelAnimationFrame(){}, URL, URLSearchParams, performance: { now: () => 0 } };
sandbox.window = sandbox; sandbox.self = sandbox; sandbox.globalThis = sandbox;
vm.createContext(sandbox);
for (const name of names) {
  const code = fs.readFileSync(path.join(dir, name), 'utf8');
  try { vm.runInContext(code, sandbox, { filename: name }); console.log('OK', name); }
  catch (e) { console.log('FAIL', name, e.stack); process.exit(1); }
}
Promise.resolve().then(() => { console.log('microtasks ok'); process.exit(0); });

