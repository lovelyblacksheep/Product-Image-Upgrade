// Shared helpers: API calls with plain-English errors, navigation, linked zoom.
async function api(path, opts = {}) {
  let res;
  try { res = await fetch(path, opts); }
  catch (e) { throw new Error('Cannot reach the server. Check the SSH tunnel and that the app is running.'); }
  const type = res.headers.get('content-type') || '';
  const body = type.includes('json') ? await res.json() : null;
  if (!res.ok) throw new Error((body && body.error) || `The server answered ${res.status}.`);
  return body;
}
function postJSON(path, obj) {
  return api(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(obj || {})});
}
function toast(text, kind = 'err', ms = 7000) {
  let t = document.getElementById('toast');
  if (!t) { t = document.createElement('div'); t.id = 'toast'; document.body.appendChild(t); }
  const d = document.createElement('div'); d.className = 'msg ' + kind; d.textContent = text;
  t.appendChild(d); setTimeout(() => d.remove(), ms);
}
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v; else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'text') e.textContent = v; else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v);
  }
  for (const k of kids) if (k !== null && k !== undefined) e.append(k);
  return e;
}
function fmtTime(s) {
  if (s < 60) return `${Math.round(s)} s`;
  const m = Math.round(s / 60); return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}
function nav(active) {
  const n = el('nav', {},
    el('a', {href: '/', class: active === 'new' ? 'on' : '', text: 'New job'}),
    el('a', {href: '/results', class: active === 'results' ? 'on' : '', text: 'Results'}),
    el('a', {href: '/products', class: active === 'products' ? 'on' : '', text: 'Products'}),
    el('a', {href: '/review/clothes', class: active === 'review_clothes' ? 'on' : '', text: 'Review clothes'}),
    el('a', {href: '/review/general', class: active === 'review_general' ? 'on' : '', text: 'Review general'}),
    el('a', {href: '/library', class: active === 'library' ? 'on' : '', text: 'Library'}),
    el('span', {class: 'status', id: 'wstatus'}, 'checking worker…'));
  document.body.prepend(n);
  const upd = async () => {
    try {
      const s = await api('/api/status');
      const w = document.getElementById('wstatus'); w.textContent = '';
      w.append(el('span', {class: 'dot ' + (s.worker_alive ? 'ok' : 'bad')}),
        s.worker_alive ? `GPU worker running · ${s.queued_images} image(s) in queue` :
          'GPU worker is not running: jobs will wait until it starts');
      window.STATUS = s;
    } catch (e) { document.getElementById('wstatus').textContent = e.message; }
  };
  upd(); setInterval(upd, 10000);
}
// Two panes that zoom (wheel) and pan (drag) together.
function linkedViewer(paneA, paneB) {
  const imgs = [paneA.querySelector('img'), paneB.querySelector('img')];
  let s = 1, x = 0, y = 0, drag = null;
  const apply = () => imgs.forEach(im => {
    if (!im.naturalWidth) return;
    const p = im.parentElement;
    const fit = Math.min(p.clientWidth / im.naturalWidth, p.clientHeight / im.naturalHeight);
    im.style.width = im.naturalWidth * fit + 'px';
    im.style.transform = `translate(${x}px,${y}px) scale(${s})`;
  });
  imgs.forEach(im => im.addEventListener('load', apply));
  [paneA, paneB].forEach(p => {
    p.addEventListener('wheel', e => {
      e.preventDefault(); const r = p.getBoundingClientRect();
      const mx = e.clientX - r.left, my = e.clientY - r.top, f = e.deltaY < 0 ? 1.2 : 1 / 1.2;
      x = mx - (mx - x) * f; y = my - (my - y) * f; s *= f; apply();
    }, {passive: false});
    p.addEventListener('mousedown', e => { drag = [e.clientX - x, e.clientY - y]; e.preventDefault(); });
    p.addEventListener('dblclick', () => { s = 1; x = 0; y = 0; apply(); });
  });
  addEventListener('mousemove', e => { if (drag) { x = e.clientX - drag[0]; y = e.clientY - drag[1]; apply(); } });
  addEventListener('mouseup', () => drag = null);
  addEventListener('resize', apply);
  return {reset() { s = 1; x = 0; y = 0; apply(); }, apply};
}
