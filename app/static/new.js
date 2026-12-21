nav('new');
const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
const PRE = {front: '', side: 'side_', back: 'back_'};
const state = {coat: null, files: {front: null, side: null, back: null}, side: 'front', selected: new Set(),
  mannequins: [], factsEdited: false, parent: null};

// ---------------------------------------------------------------- upload
function dropZone(zone, input, key, label) {
  const set = f => {
    if (!f) return;
    if (!/^image\/(jpeg|png|webp)$/.test(f.type)) { toast(`${f.name} is not a JPG, PNG or WebP image.`); return; }
    if (f.size > 30 * 1024 * 1024) { toast(`${f.name} is ${(f.size / 2 ** 20).toFixed(0)} MB; the limit is 30 MB.`); return; }
    state.files[key] = f; label.textContent = `${f.name} (${(f.size / 2 ** 20).toFixed(1)} MB)`;
    $('btnUpload').disabled = !state.files.front;
    if (key === 'front' && !$('coatName').value) $('coatName').value = f.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ');
  };
  zone.addEventListener('click', () => input.click());
  input.addEventListener('change', () => set(input.files[0]));
  zone.addEventListener('dragover', e => { e.preventDefault(); zone.classList.add('over'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('over'));
  zone.addEventListener('drop', e => { e.preventDefault(); zone.classList.remove('over'); set(e.dataTransfer.files[0]); });
}
dropZone($('dropFront'), $('fileFront'), 'front', $('frontName'));
dropZone($('dropBack'), $('fileBack'), 'back', $('backName'));

$('btnUpload').onclick = async () => {
  const fd = new FormData();
  fd.append('file', state.files.front);
  if (state.files.back) fd.append('back', state.files.back);
  if (state.files.side) fd.append('side', state.files.side);
  fd.append('name', $('coatName').value);
  $('btnUpload').disabled = true; $('upState').textContent = 'Uploading…';
  try {
    const r = await api('/api/coats', {method: 'POST', body: fd});
    history.replaceState(null, '', `/?coat=${r.coat_id}`);
    await openCoat(r.coat_id);
  } catch (e) { toast(e.message); $('upState').textContent = ''; $('btnUpload').disabled = false; }
};

function showWarnings(box, list) {
  box.innerHTML = '';
  for (const w of list || []) box.append(el('div', {class: 'msg warn', text: w}));
}

async function openCoat(id) {
  let c = await api(`/api/coats/${id}`);
  state.coat = c;
  $('coatName').value = c.name;
  showWarnings($('upWarn'), c.warnings);
  const extra = () => [state.coat.has_side ? 'side' : '', state.coat.has_back ? 'back' : ''].filter(Boolean);
  const withTxt = () => extra().length ? ` with ${extra().join(' and ')} photo${extra().length > 1 ? 's' : ''}` : '';
  $('upState').textContent = `Uploaded: ${c.name} (${c.width}×${c.height})${withTxt()}.`;
  if (c.product_id) { $('coatName').disabled = true; ['dropFront', 'dropBack', 'btnUpload'].forEach(i => $(i).hidden = true); }
  ['p-mann', 'p-details', 'p-go'].forEach(p => $(p).hidden = false);
  restoreDraft();
  await loadMannequins();
  while (c.cutout_status === 'queued' || c.cutout_status === 'running') {
    $('upState').textContent = 'Making the automatic cutout… (this waits for the GPU worker)';
    await new Promise(r => setTimeout(r, 2000));
    c = await api(`/api/coats/${id}`); state.coat = c;
  }
  if (c.cutout_status === 'error') {
    $('upState').textContent = ''; showWarnings($('upWarn'), [...c.warnings, 'The cutout failed: ' + c.cutout_error]);
    return;
  }
  $('upState').textContent = `Cutout ready: ${c.name} (${c.width}×${c.height})${withTxt()}.` +
    (c.product_id ? ` From product folder "${c.name}".` : '');
  $('p-cutout').hidden = false;
  $('sideTabs').innerHTML = '';
  const sides = ['front', ...(c.has_side ? ['side'] : []), ...(c.has_back ? ['back'] : [])];
  if (sides.length > 1) {
    for (const s of sides) {
      const b = el('button', {text: s[0].toUpperCase() + s.slice(1) + ' photo', class: s === state.side ? 'on' : '',
        onclick: async () => { if (await leaveSide()) { state.side = s; openCoatEditor(); } }});
      $('sideTabs').append(b);
    }
  }
  await openCoatEditor();
  updateSummary();
}

// ---------------------------------------------------------------- mask editor
const ed = {orig: null, mask: null, mctx: null, undo: [], tool: 'erase', dirty: false, drawing: false, last: null, w: 0, h: 0};
const cv = $('cv'), ctx = cv.getContext('2d');
const layer = document.createElement('canvas'), lctx = layer.getContext('2d');

function loadImg(src) {
  return new Promise((ok, bad) => { const i = new Image(); i.onload = () => ok(i);
    i.onerror = () => bad(new Error('Could not load ' + src)); i.src = src; });
}
async function openCoatEditor() {
  const pre = PRE[state.side];
  const c = state.coat, t = Date.now();
  const [orig, m] = await Promise.all([loadImg(`/api/coats/${c.id}/file/${pre}original?t=${t}`),
    loadImg(`/api/coats/${c.id}/file/${c[pre + 'mask'] ? pre + 'mask' : pre + 'auto_mask'}?t=${t}`)]);
  ed.orig = orig; ed.w = orig.naturalWidth; ed.h = orig.naturalHeight;
  ed.mask = document.createElement('canvas'); ed.mask.width = ed.w; ed.mask.height = ed.h;
  ed.mctx = ed.mask.getContext('2d');
  // mask as alpha: grey value -> alpha
  ed.mctx.drawImage(m, 0, 0, ed.w, ed.h);
  const d = ed.mctx.getImageData(0, 0, ed.w, ed.h);
  for (let i = 0; i < d.data.length; i += 4) { d.data[i + 3] = d.data[i]; d.data[i] = d.data[i + 1] = d.data[i + 2] = 0; }
  ed.mctx.putImageData(d, 0, 0);
  cv.width = layer.width = ed.w; cv.height = layer.height = ed.h;
  const fit = Math.min(1, 620 / ed.h, ($('cwrap').parentElement.clientWidth - 240) / ed.w);
  cv.style.width = ed.w * fit + 'px';
  ed.undo = []; ed.dirty = false; $('tUndo').disabled = true; $('tSave').disabled = true;
  $('maskState').textContent = c[pre + 'mask'] ? 'Showing your saved cutout.' : 'Showing the automatic cutout.';
  [...$('sideTabs').children].forEach(b => b.classList.toggle('on', b.textContent.toLowerCase().startsWith(state.side)));
  render();
}
let pending = false;
function render() {
  if (pending) return; pending = true;
  requestAnimationFrame(() => {
    pending = false;
    ctx.clearRect(0, 0, ed.w, ed.h);
    ctx.globalAlpha = 0.22; ctx.drawImage(ed.orig, 0, 0); ctx.globalAlpha = 1;
    lctx.globalCompositeOperation = 'source-over'; lctx.clearRect(0, 0, ed.w, ed.h);
    lctx.drawImage(ed.orig, 0, 0); lctx.globalCompositeOperation = 'destination-in'; lctx.drawImage(ed.mask, 0, 0);
    ctx.drawImage(layer, 0, 0);
  });
}
function pos(e) {
  const r = cv.getBoundingClientRect();
  return [(e.clientX - r.left) * ed.w / r.width, (e.clientY - r.top) * ed.h / r.height];
}
function stroke(a, b) {
  const size = +$('brush').value * ed.w / cv.getBoundingClientRect().width;
  const m = ed.mctx;
  m.globalCompositeOperation = ed.tool === 'erase' ? 'destination-out' : 'source-over';
  m.strokeStyle = m.fillStyle = '#000'; m.lineWidth = size; m.lineCap = m.lineJoin = 'round';
  m.beginPath(); m.moveTo(...a); m.lineTo(...b); m.stroke();
  m.beginPath(); m.arc(...b, size / 2, 0, Math.PI * 2); m.fill();
  render();
}
cv.addEventListener('pointerdown', e => {
  if (!ed.mask) return;
  ed.undo.push(ed.mctx.getImageData(0, 0, ed.w, ed.h)); if (ed.undo.length > 25) ed.undo.shift();
  ed.drawing = true; ed.last = pos(e); stroke(ed.last, ed.last); cv.setPointerCapture(e.pointerId);
  setDirty();
});
cv.addEventListener('pointermove', e => { if (ed.drawing) { const p = pos(e); stroke(ed.last, p); ed.last = p; } });
cv.addEventListener('pointerup', () => ed.drawing = false);
function setDirty() { ed.dirty = true; $('tUndo').disabled = !ed.undo.length; $('tSave').disabled = false;
  $('maskState').textContent = 'Unsaved changes.'; }
$('tErase').onclick = () => { ed.tool = 'erase'; $('tErase').classList.add('on'); $('tRestore').classList.remove('on'); };
$('tRestore').onclick = () => { ed.tool = 'restore'; $('tRestore').classList.add('on'); $('tErase').classList.remove('on'); };
$('brush').oninput = () => $('brushV').textContent = $('brush').value + ' px';
$('tUndo').onclick = () => { const d = ed.undo.pop(); if (d) { ed.mctx.putImageData(d, 0, 0); render(); setDirty(); } };
$('tReset').onclick = async () => {
  const pre = PRE[state.side];
  const m = await loadImg(`/api/coats/${state.coat.id}/file/${pre}auto_mask?t=${Date.now()}`);
  ed.undo.push(ed.mctx.getImageData(0, 0, ed.w, ed.h));
  const t = document.createElement('canvas'); t.width = ed.w; t.height = ed.h; const tc = t.getContext('2d');
  tc.drawImage(m, 0, 0, ed.w, ed.h); const d = tc.getImageData(0, 0, ed.w, ed.h);
  for (let i = 0; i < d.data.length; i += 4) { d.data[i + 3] = d.data[i]; d.data[i] = d.data[i + 1] = d.data[i + 2] = 0; }
  ed.mctx.putImageData(d, 0, 0); render(); setDirty();
};
async function saveMask() {
  const d = ed.mctx.getImageData(0, 0, ed.w, ed.h);
  for (let i = 0; i < d.data.length; i += 4) { const a = d.data[i + 3]; d.data[i] = d.data[i + 1] = d.data[i + 2] = a; d.data[i + 3] = 255; }
  const t = document.createElement('canvas'); t.width = ed.w; t.height = ed.h; t.getContext('2d').putImageData(d, 0, 0);
  const blob = await new Promise(r => t.toBlob(r, 'image/png'));
  const fd = new FormData(); fd.append('side', state.side); fd.append('mask', blob, 'mask.png');
  await api(`/api/coats/${state.coat.id}/mask`, {method: 'POST', body: fd});
  state.coat = await api(`/api/coats/${state.coat.id}`);
  ed.dirty = false; $('tSave').disabled = true; $('maskState').textContent = 'Saved. The clean coat on white was updated.';
}
$('tSave').onclick = () => saveMask().catch(e => toast(e.message));
async function leaveSide() {
  if (!ed.dirty) return true;
  try { await saveMask(); return true; } catch (e) { toast(e.message); return false; }
}

// ---------------------------------------------------------------- mannequins
async function loadMannequins() {
  const r = await api('/api/mannequins');
  state.mannequins = r.mannequins.filter(m => !m.pending && !m.archived);
  const g = $('mgrid'); g.innerHTML = '';
  if (!state.mannequins.length) g.append(el('div', {class: 'muted', text: 'The library is empty. Upload a mannequin below.'}));
  for (const m of state.mannequins) {
    const card = el('div', {class: 'mcard' + (state.selected.has(m.id) ? ' sel' : ''), 'data-id': m.id},
      el('img', {src: `/api/mannequins/${m.id}/file`, alt: m.name, loading: 'lazy'}),
      el('div', {}, el('b', {text: m.name})),
      el('span', {class: 'tag ' + (m.view === 'back' ? 'back' : ''), text: m.view}),
      lacks(m) ? el('div', {class: 'small muted', text: `no ${m.view} photo: skipped`}) : null);
    card.onclick = () => {
      state.selected.has(m.id) ? state.selected.delete(m.id) : state.selected.add(m.id);
      card.classList.toggle('sel'); saveDraft(); updateSummary();
    };
    g.append(card);
  }
}
$('mUp').onclick = async () => {
  const f = $('mFile').files[0]; if (!f) { toast('Choose a mannequin photo first.'); return; }
  const fd = new FormData(); fd.append('file', f); fd.append('name', $('mName').value); fd.append('view', $('mView').value);
  try {
    const r = await api('/api/mannequins', {method: 'POST', body: fd});
    (r.warnings || []).forEach(w => toast(w, 'warn'));
    state.selected.add(r.id); $('mFile').value = ''; $('mName').value = '';
    await loadMannequins(); updateSummary(); toast('Mannequin added and selected.', 'ok', 3000);
  } catch (e) { toast(e.message); }
};

// a side pose needs a side photo, a back pose a back photo (never invented)
function lacks(m) { return state.coat && ((m.view === 'back' && !state.coat.has_back) || (m.view === 'side' && !state.coat.has_side)); }

// ---------------------------------------------------------------- details -> facts
const FIELDS = {color: 'dColor', length: 'dLength', closure: 'dClosure', collar: 'dCollar', pockets: 'dPockets',
  badge: 'dBadge', badge_position: 'dBadgePos', other: 'dOther'};
function details() { const d = {}; for (const [k, id] of Object.entries(FIELDS)) d[k] = $(id).value.trim(); return d; }
const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
const dot = s => /[.!?]$/.test(s) ? s : s + '.';
function factsFrom(d) {
  const out = [];
  if (d.color) out.push(dot(`${cap(d.color)} coat`));
  if (d.length) out.push(dot(`Hem at ${d.length === 'waist' || d.length === 'hip' || d.length === 'knee' ? 'the ' + d.length : d.length}`));
  if (d.closure) out.push(dot(cap(d.closure)));
  if (d.collar) out.push(dot(cap(d.collar)));
  if (d.pockets) out.push(dot(cap(d.pockets)));
  if (d.badge) {
    out.push(dot(`Exactly ${/^(one|a|an|1)\b/i.test(d.badge) ? d.badge.replace(/^(one|a|an|1)\b/i, 'one') : 'one ' + d.badge}` +
      (d.badge_position ? `, on the ${d.badge_position.replace(/^(on )?(the )?/i, '')}` : '')));
    if (d.badge_position) out.push('No other badges or logos.');
  }
  if (d.other) out.push(dot(cap(d.other)));
  return out.join(' ');
}
function rebuild() { $('facts').value = factsFrom(details()); state.factsEdited = false; factsNote(); saveDraft(); }
function factsNote() { $('factsState').textContent = state.factsEdited ? 'Edited by hand: the form no longer changes this text.' :
  'Written from the form. Edit freely; your edits are kept.'; }
Object.values(FIELDS).forEach(id => $(id).addEventListener('input', () => {
  if (!state.factsEdited) $('facts').value = factsFrom(details()); saveDraft(); updateSummary(); }));
$('facts').addEventListener('input', () => { state.factsEdited = true; factsNote(); saveDraft(); });
$('rebuild').onclick = rebuild;
['versions', 'size'].forEach(id => $(id).addEventListener('input', () => { saveDraft(); updateSummary(); }));

function draftKey() { return state.coat ? `draft-coat-${state.coat.id}` : null; }
function saveDraft() {
  const k = draftKey(); if (!k) return;
  localStorage.setItem(k, JSON.stringify({details: details(), facts: $('facts').value, edited: state.factsEdited,
    selected: [...state.selected], versions: $('versions').value, size: $('size').value, parent: state.parent}));
}
function restoreDraft() {
  const k = draftKey(); const d = k && JSON.parse(localStorage.getItem(k) || 'null'); if (!d) { factsNote(); return; }
  applySettings(d.details, d.facts, d.edited, d.selected, d.versions, d.size); state.parent = d.parent || null;
}
function applySettings(det, facts, edited, selected, versions, size) {
  for (const [k, id] of Object.entries(FIELDS)) $(id).value = (det || {})[k] || '';
  $('facts').value = facts || ''; state.factsEdited = !!edited; factsNote();
  state.selected = new Set(selected || []); $('versions').value = versions || 4; $('size').value = size || 'standard';
}

// ---------------------------------------------------------------- summary + go
function updateSummary() {
  if (!state.coat) return;
  const v = Math.max(1, Math.min(8, +$('versions').value || 4));
  const chosen = state.mannequins.filter(m => state.selected.has(m.id));
  const skipped = chosen.filter(lacks);
  const n = (chosen.length - skipped.length) * v;
  const s = window.STATUS || {seconds_per_image: {standard: 26, large: 33}, backlog_seconds: 0};
  const per = s.seconds_per_image[$('size').value] || 30;
  $('summary').innerHTML = '';
  $('summary').append(el('b', {text: `${n} image${n === 1 ? '' : 's'}`}),
    ` (${chosen.length - skipped.length} pose${chosen.length - skipped.length === 1 ? '' : 's'} × ${v} versions). ` +
    `Estimated time: about ${fmtTime(n * per)}` + (s.backlog_seconds ? `, after ${fmtTime(s.backlog_seconds)} of work already in the queue.` : '.'));
  const w = [];
  if (skipped.length) w.push(`${skipped.map(m => `${m.name} (${m.view} view)`).join(', ')}: this coat has no photo of that view. ` +
    'Those poses will be skipped (a side of the coat is never invented).');
  if (state.coat.cutout_status !== 'ready') w.push('Waiting for the cutout to finish.');
  showWarnings($('goWarn'), w);
  $('go').disabled = !n || state.coat.cutout_status !== 'ready';
}
setInterval(updateSummary, 10000);

$('go').onclick = async () => {
  $('go').disabled = true;
  try {
    if (ed.dirty) await saveMask();
    const usable = state.mannequins.filter(m => state.selected.has(m.id) && !lacks(m));
    const r = await postJSON('/api/jobs', {coat_id: state.coat.id, mannequin_ids: usable.map(m => m.id),
      details: details(), facts: $('facts').value, versions: +$('versions').value, size: $('size').value,
      parent_id: state.parent});
    localStorage.removeItem(draftKey());
    location.href = `/results?job=${r.job_id}`;
  } catch (e) { toast(e.message); $('go').disabled = false; }
};

// ---------------------------------------------------------------- start
(async () => {
  try {
    if (params.get('from')) {  // "Edit details and retry"
      const j = await api(`/api/jobs/${params.get('from')}`);
      history.replaceState(null, '', `/?coat=${j.coat.id}`);
      localStorage.setItem(`draft-coat-${j.coat.id}`, JSON.stringify({details: j.details, facts: j.facts, edited: true,
        selected: j.mannequin_ids, versions: j.versions, size: j.size, parent: j.id}));
      await openCoat(j.coat.id);
    } else if (params.get('coat')) {
      await openCoat(+params.get('coat'));
    }
  } catch (e) { toast(e.message); }
})();
addEventListener('beforeunload', e => { if (ed.dirty) { e.preventDefault(); e.returnValue = ''; } });
