nav('review_general');
const $ = id => document.getElementById(id);
let items = [], sel = new Set(), timer = null;

function setBg(bg) {
  document.body.className = 'bg-' + bg;
  document.querySelectorAll('.bgb').forEach(b => b.classList.toggle('on', b.dataset.bg === bg));
  localStorage.setItem('review-bg', bg);
}
document.querySelectorAll('.bgb').forEach(b => b.onclick = () => setBg(b.dataset.bg));
setBg(localStorage.getItem('review-bg') || 'white');

async function load() {
  clearTimeout(timer);
  const r = await api('/api/products?type=general&status=needs_review');
  items = r.products.reverse();
  for (const id of [...sel]) if (!items.some(p => p.id === id)) sel.delete(id);
  draw();
  const busy = (r.status_counts.waiting || 0) + (r.status_counts.processing || 0);
  $('state').textContent = `${items.length} waiting for review` + (busy ? ` · ${busy} product(s) still processing (any type)` : '');
  if (busy) timer = setTimeout(load, 5000);
}

function draw() {
  const g = $('grid'); g.innerHTML = '';
  if (!items.length) g.append(el('p', {class: 'muted', text: 'Nothing to review.'}));
  for (const p of items) {
    const first = p.photos.find(x => x.id === p.best_front_id);
    const url = first ? `/api/products/${p.id}/photos/${first.id}/${first.png ? 'png' : 'processed'}` : null;
    const card = el('div', {class: 'gc' + (sel.has(p.id) ? ' sel' : ''), title: 'click: select · double-click: open'},
      el('input', {type: 'checkbox', class: 'chk', ...(sel.has(p.id) ? {checked: 'checked'} : {})}),
      el('div', {class: 'img'}, url ? el('img', {src: url, loading: 'lazy'}) : el('span', {class: 'muted', text: 'no photo'})),
      el('div', {}, el('b', {text: p.name}), ` · ${p.counts.kept} photo(s)`),
      ...p.flags.filter(f => !f.info).map(f => el('div', {class: 'fl', text: f.msg})));
    card.onclick = () => { sel.has(p.id) ? sel.delete(p.id) : sel.add(p.id); draw(); };
    card.ondblclick = () => window.open(`/products?id=${p.id}`, '_blank');
    g.append(card);
  }
  $('approve').disabled = !sel.size;
  $('approve').textContent = sel.size ? `Approve ${sel.size} selected` : 'Approve selected';
}

async function approve() {
  if (!sel.size) return;
  $('approve').disabled = true;
  try {
    const r = await postJSON('/api/products/approve', {ids: [...sel]});
    toast(`Approved ${r.approved.length}: ` + r.approved.map(x => `${x.sku} (${x.status})`).join(', ') +
      (r.skipped.length ? ` · skipped: ${r.skipped.map(x => `${x.sku || x.id}: ${x.reason}`).join('; ')}` : ''), 'ok', 7000);
    sel.clear();
  } catch (e) { toast(e.message); }
  load();
}
$('all').onclick = () => { items.forEach(p => sel.add(p.id)); draw(); };
$('none').onclick = () => { sel.clear(); draw(); };
$('approve').onclick = approve;
addEventListener('keydown', e => {
  if (e.target.tagName === 'INPUT' && e.target.type !== 'checkbox' || e.ctrlKey || e.metaKey || e.altKey) return;
  const k = e.key.toLowerCase();
  if (k === 'w' || k === 'b' || k === 'g') setBg({w: 'white', b: 'black', g: 'green'}[k]);
  else if (k === 'a') { e.preventDefault(); $('all').click(); }
  else if (k === 'c') $('none').click();
  else if (k === 'enter') { e.preventDefault(); approve(); }
});
load().catch(e => toast(e.message));
