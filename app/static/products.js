nav('products');
const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
const IMG = /\.(jpe?g|png|webp|heic|heif|tiff?|bmp|gif)$/i;
const ST = {waiting: 'waiting', processing: 'processing', needs_review: 'needs review', approved: 'approved', exported: 'exported', problem: 'problem'};
let picked = [], P = null, poll = null, CFG = null, filter = '';
const stTag = s => el('span', {class: 'st ' + s, text: ST[s] || s});
function flagList(flags, compact) {
  const box = el('div', {}), n = {};
  for (const f of flags) n[f.code] = (n[f.code] || 0) + 1;
  const seen = new Set();
  for (const f of flags) {
    if (compact && seen.has(f.code)) continue;
    seen.add(f.code);
    const block = ['missing_front', 'no_photos', 'export_conflict', 'no_mannequin', 'error'].includes(f.code);
    box.append(el('div', {class: 'fl' + (block ? ' block' : f.info ? ' info' : ''), title: compact ? f.msg : '',
      text: compact ? f.code.replace(/_/g, ' ') + (n[f.code] > 1 ? ` ×${n[f.code]}` : '') : f.msg}));
  }
  return box;
}

// ================================================================ list view
async function loadConfig() {
  CFG = await api('/api/config');
  $('settle') && ($('settle').textContent = CFG.inbox.settle_seconds);
  const box = $('steps'); if (!box) return; box.innerHTML = '';
  for (const [t, tc] of Object.entries(CFG.types)) {
    const tb = el('table', {class: 'small'}, el('tr', {}, el('th', {colspan: 2, text: tc.label + (tc.canvas ? ` · canvas ${tc.canvas.join('×')}` : '')})));
    for (const [k, v] of Object.entries(tc.steps)) {
      const extra = Object.entries(v).filter(([kk]) => !['on', '_about'].includes(kk)).map(([kk, vv]) => `${kk}: ${vv}`).join(', ');
      tb.append(el('tr', {}, el('td', {text: k + (extra ? ` (${extra})` : '')}), el('td', {text: v.on ? 'on' : 'off', class: v.on ? '' : 'muted'})));
    }
    box.append(tb);
  }
  const later = el('table', {class: 'small'}, el('tr', {}, el('th', {colspan: 2, text: 'Later'})));
  for (const [k, v] of Object.entries(CFG.later)) later.append(el('tr', {}, el('td', {text: k}), el('td', {class: 'muted', text: v.available ? 'available' : 'not available yet'})));
  box.append(later);
}
function setPicked(list) {
  picked = list.filter(x => IMG.test(x.path) || IMG.test(x.file.name));
  const folders = new Set(picked.map(x => x.path.split('/').slice(-2, -1)[0] || '(top)'));
  const other = list.length - picked.length;
  $('pickInfo').textContent = picked.length ? `${picked.length} photo(s) in ${folders.size} product folder(s): ` +
    [...folders].slice(0, 15).join(', ') + (folders.size > 15 ? '…' : '') + (other ? ` · ${other} other file(s) left out` : '')
    : 'No photos found.';
  $('upload').disabled = !picked.length;
}
if ($('drop')) {
$('drop').onclick = () => $('pick').click();
$('pick').onchange = () => setPicked([...$('pick').files].map(f => ({file: f, path: f.webkitRelativePath || f.name})));
$('drop').addEventListener('dragover', e => { e.preventDefault(); $('drop').classList.add('over'); });
$('drop').addEventListener('dragleave', () => $('drop').classList.remove('over'));
$('drop').addEventListener('drop', async e => {
  e.preventDefault(); $('drop').classList.remove('over');
  const out = [];
  const walk = entry => new Promise(done => {
    if (entry.isFile) entry.file(f => { out.push({file: f, path: entry.fullPath.replace(/^\//, '')}); done(); }, () => done());
    else if (entry.isDirectory) {
      const r = entry.createReader(), all = [];
      const more = () => r.readEntries(async ents => {
        if (!ents.length) { for (const x of all) await walk(x); done(); } else { all.push(...ents); more(); }
      }, () => done());
      more();
    } else done();
  });
  for (const it of [...e.dataTransfer.items]) { const en = it.webkitGetAsEntry && it.webkitGetAsEntry(); if (en) await walk(en); }
  setPicked(out);
});
$('upload').onclick = async () => {
  $('upload').disabled = true; $('upMsg').innerHTML = '';
  const ptype = document.querySelector('input[name=ptype]:checked').value;
  const byFolder = {};
  for (const x of picked) (byFolder[x.path.split('/').slice(0, -1).join('/')] ??= []).push(x);
  const batches = []; let cur = [];
  for (const items of Object.values(byFolder)) { if (cur.length && cur.length + items.length > 40) { batches.push(cur); cur = []; } cur.push(...items); }
  if (cur.length) batches.push(cur);
  const done = [];
  for (let i = 0; i < batches.length; i++) {
    $('upState').textContent = `Uploading ${i + 1} of ${batches.length}…`;
    const fd = new FormData(); fd.append('ptype', ptype);
    for (const x of batches[i]) { fd.append('files', x.file, x.file.name); fd.append('paths', x.path); }
    try {
      const r = await api('/api/products', {method: 'POST', body: fd});
      for (const x of r.products) {
        done.push(x);
        if (x.action === 'held') $('upMsg').append(el('div', {class: 'msg warn', text: `${x.name}: ${x.detail}`}));
      }
    } catch (e) { $('upMsg').append(el('div', {class: 'msg err', text: `Batch ${i + 1}: ${e.message}`})); }
  }
  $('upState').textContent = `Sent ${done.length} product folder(s) as ${ptype}. They run in order on the GPU worker.`;
  picked = []; $('pickInfo').textContent = ''; loadList();
};
$('q').addEventListener('input', () => loadList());
$('fType').addEventListener('change', () => loadList());
}

async function loadList() {
  const r = await api(`/api/products?q=${encodeURIComponent($('q').value)}&type=${$('fType').value}&status=${filter}`);
  const ch = $('chips'); ch.innerHTML = '';
  ch.append(el('span', {class: 'chip' + (filter ? '' : ' on'), text: 'all', onclick: () => { filter = ''; loadList(); }}));
  for (const s of Object.keys(ST)) ch.append(el('span', {class: 'chip' + (filter === s ? ' on' : ''), text: `${ST[s]} ${r.status_counts[s] || 0}`,
    onclick: () => { filter = filter === s ? '' : s; loadList(); }}));
  const t = $('plist'); t.innerHTML = '';
  t.append(el('tr', {}, ...['SKU', 'Type', 'Status', 'Flags', 'Photos', 'Thumbnail', 'Exported'].map(h => el('th', {text: h}))));
  if (!r.products.length) t.append(el('tr', {}, el('td', {colspan: 7, class: 'muted', text: 'No products.'})));
  let busy = false;
  for (const p of r.products) {
    busy = busy || p.status === 'waiting' || p.status === 'processing';
    const th = p.type === 'general' ? 'first photo' : p.thumb_choice === 'real' ? 'real front' : p.thumb_image_id ? 'approved' :
      p.thumbs.length ? `${p.thumbs.filter(x => x.status === 'done').length}/${p.thumbs.length} made` : '—';
    t.append(el('tr', {style: 'cursor:pointer', onclick: () => location.href = `/products?id=${p.id}`},
      el('td', {}, el('b', {text: p.name})), el('td', {text: p.type}), el('td', {}, stTag(p.status)),
      el('td', {}, flagList(p.flags.filter(f => !f.info), true)),
      el('td', {text: `${p.counts.kept} kept of ${p.counts.total}`}), el('td', {text: th}),
      el('td', {text: p.exported ? new Date(p.exported * 1000).toLocaleString() : '—'})));
  }
  $('revC').textContent = 'Review clothes'; $('revG').textContent = 'Review general';
  const ib = await api('/api/inbox');
  $('inboxWait').textContent = ib.waiting.length ? 'Waiting in the inbox: ' + ib.waiting.map(w => `${w.type}/${w.sku} (starts in ${w.starts_in_seconds} s)`).join(', ') : 'Nothing waiting in the inbox.';
  const ev = $('inboxEv'); ev.innerHTML = '';
  for (const e of ib.events.slice(0, 15)) ev.append(el('tr', {}, el('td', {text: new Date(e.time * 1000).toLocaleString()}),
    el('td', {text: `${e.type}/${e.sku}`}), el('td', {text: e.action}), el('td', {text: e.detail})));
  clearTimeout(poll); if (busy || ib.waiting.length) poll = setTimeout(loadList, 4000);
}

// ================================================================ product view
async function openProduct(id) {
  P = await api(`/api/products/${id}`);
  render();
  clearTimeout(poll);
  const busy = P.status === 'waiting' || P.status === 'processing' || P.thumbs.some(x => x.status === 'queued' || x.status === 'running');
  if (busy) poll = setTimeout(() => openProduct(id), 3000);
}
async function act(path, body) {
  try { P = await postJSON(path, body); render(); if (['waiting', 'processing'].includes(P.status)) openProduct(P.id); }
  catch (e) { toast(e.message); }
}
async function patch(ph, body) { await act(`/api/products/${P.id}/photos/${ph.id}`, body); }
const src = (ph, kind) => `/api/products/${P.id}/photos/${ph.id}/${kind}?v=${encodeURIComponent((ph.proc_info && JSON.stringify(ph.proc_info.placed || ph.proc_info.crop)) || '') + (ph.has_mask ? 'm' : '')}`;
function zoom(url) { $('bigImg').src = url; $('big').classList.add('show'); }
$('big').onclick = () => $('big').classList.remove('show');

function render() {
  const clothes = P.type === 'clothes';
  $('title').textContent = P.name; $('eSku').textContent = P.name;
  $('dType').textContent = P.type; $('dStatus').replaceWith(Object.assign(stTag(P.status), {id: 'dStatus'}));
  $('dFlags').innerHTML = ''; $('dFlags').append(flagList(P.flags));
  $('dApprove').hidden = clothes || P.status !== 'needs_review';
  $('dUnapprove').hidden = !['approved', 'exported'].includes(P.status);
  $('dRetry').hidden = P.status !== 'problem';
  // ---- thumbnail
  const t = $('thumbs'); t.innerHTML = '';
  const front = P.photos.find(x => x.id === P.best_front_id);
  $('tReal').hidden = $('tMore').hidden = !clothes; $('colorBox').hidden = true; $('tNote').textContent = '';
  document.querySelector('#thumbPanel details').hidden = !clothes;
  if (!clothes) {
    t.append(el('div', {class: 'tcard'}, front && front.processed ? el('img', {src: src(front, 'processed'), onclick: () => zoom(src(front, 'processed'))})
      : el('div', {class: 'ph', text: 'Not processed yet'}), el('b', {text: 'First photo = 01 thumbnail'}),
      el('div', {class: 'small muted', text: 'No FLUX, no mannequin. Reorder the photos to change it.'})));
  } else {
    t.append(el('div', {class: 'tcard' + (P.thumb_choice === 'real' ? ' ok' : '')}, front ? el('img', {src: `/api/products/${P.id}/photos/${front.id}/file`, onclick: () => zoom(`/api/products/${P.id}/photos/${front.id}/file`)})
      : el('div', {class: 'ph', text: 'No photo labeled front'}), el('b', {text: 'Real front photo'}),
      el('div', {class: 'small muted', text: P.thumb_choice === 'real' ? 'Chosen as 01' : 'Used as 01 if you choose it'})));
    if (!P.thumbs.length) t.append(el('div', {class: 'tcard'}, el('div', {class: 'ph', text: P.status === 'waiting' || P.status === 'processing' ? 'Versions follow when the photos are processed.' : 'No versions yet.'})));
    for (const im of P.thumbs) {
      const ok = P.thumb_image_id === im.id, rej = im.decision === 'rejected';
      const body = im.status === 'done' ? el('img', {src: `/api/images/${im.id}/file`, onclick: () => zoom(`/api/images/${im.id}/file`)})
        : el('div', {class: 'ph', text: im.status === 'error' ? 'Failed: ' + im.error : im.status === 'running' ? 'Making…' : 'Waiting in the queue…'});
      t.append(el('div', {class: 'tcard' + (ok ? ' ok' : '') + (rej ? ' rej' : '')}, body, el('div', {}, `Version ${im.seed}` + (P.thumb_method ? ` · ${P.thumb_method.toUpperCase()}` : '')),
        im.status === 'done' ? el('div', {class: 'row', style: 'gap:4px;justify-content:center;margin-top:4px'},
          el('button', {class: ok ? '' : 'primary', text: ok ? 'Approved ✓' : 'Approve', onclick: () => act(`/api/products/${P.id}/thumbnail`, {image_id: ok ? null : im.id})}),
          el('button', {text: rej ? 'Rejected (undo)' : 'Reject', onclick: () => act(`/api/products/${P.id}/versions/${im.id}`, {decision: rej ? null : 'rejected'})})) : null));
    }
    const done = P.thumbs.filter(x => x.status === 'done');
    $('tMore').hidden = !(done.length && done.length === P.thumbs.length && done.every(x => x.decision === 'rejected'));
    if (P.thumb_image_id && !P.has_thumb_final && ['waiting', 'processing'].includes(P.status)) $('tNote').textContent = 'Cutting out and colour-matching the approved version…';
    if (P.has_thumb_final) {
      $('colorBox').hidden = false; const v = Date.now();
      $('cReal').src = front ? `/api/products/${P.id}/photos/${front.id}/processed?v=${v}` : '';
      $('cBefore').src = `/api/products/${P.id}/thumb/before?v=${v}`; $('cAfter').src = `/api/products/${P.id}/thumb/after?v=${v}`;
      for (const id of ['cReal', 'cBefore', 'cAfter']) $(id).onclick = () => zoom($(id).src);
      const c = P.thumb_report.color || {};
      $('cReport').textContent = c.skipped ? 'Colour match skipped: ' + c.skipped : c.difference_before !== undefined ?
        `Coat colour difference to the real photo (Lab): ${c.difference_before} before → ${c.difference_after} after. ` +
        `Shift applied L/a/b: ${c.shift_applied.join(' / ')} (limits ${c.limits.join(' / ')})` + (c.limited ? '. The limit was reached: compare with the real photo.' : '.') : '';
    }
    if (!$('tMan').options.length) for (const [n, id] of Object.entries(CFG.mannequins)) $('tMan').append(el('option', {value: id, text: n}));
    const tc = CFG.types.clothes.steps.thumbnail || {};
    if (!$('tMan').dataset.set) { $('tMan').value = CFG.mannequins[tc.mannequin] || ''; $('tSize').value = tc.size || 'large'; $('tCount').value = tc.versions || 2; $('tMan').dataset.set = 1; }
  }
  // ---- real photos
  $('photosNote').textContent = clothes ? 'Left: the original (never changed). Right: what is exported. Front, side and back: background removed, on white, centred with the same scale and margins. Close-ups keep their background unless you choose otherwise.'
    : 'Left: the original (never changed). Right: what is exported (white JPEG; a transparent PNG too). The first photo is the thumbnail.';
  const g = $('photos'); g.innerHTML = '';
  const kept = P.photos.filter(x => x.status === 'kept'), skipped = P.photos.filter(x => x.status !== 'kept');
  kept.forEach((ph, i) => g.append(photoCard(ph, i, kept)));
  skipped.forEach(ph => g.append(photoCard(ph, -1, kept)));
  // ---- export
  const pl = $('plan'); pl.innerHTML = '';
  pl.append(el('tr', {}, el('th', {text: 'File'}), el('th', {text: 'Comes from'}), el('th', {text: 'PNG'})));
  for (const x of P.export_plan) pl.append(el('tr', {}, el('td', {text: x.file}), el('td', {text: x.source}), el('td', {text: x.png ? 'yes' : ''})));
  if (P.export_missing.length) pl.append(el('tr', {}, el('td', {colspan: 3, class: 'muted', text: 'Not processed yet: ' + P.export_missing.join(', ')})));
  $('zipOne').href = `/api/products/${P.id}/export.zip`;
  $('expState').textContent = P.exported ? `Exported to ${P.export_dir || 'ready/' + P.name}: ` + new Date(P.exported * 1000).toLocaleString() : '';
}

function photoCard(ph, i, kept) {
  const isKept = ph.status === 'kept', info = ph.proc_info || {};
  const VIEWS = P.type === 'clothes' ? ['front', 'side', 'back', 'close-up', 'other'] : ['item', 'close-up', 'other'];
  const cut = ph.png;
  const procImg = ph.processed ? el('img', {class: 'proc' + (cut ? ' checker' : ''), src: src(ph, cut ? 'png' : 'processed'), onclick: () => zoom(src(ph, 'processed')), title: 'exported version'})
    : el('img', {alt: isKept ? (ph.view === 'other' ? 'not exported' : 'processing…') : 'skipped'});
  const move = d => async () => {
    const ids = kept.map(x => x.id); const j = i + d; if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    await act(`/api/products/${P.id}/order`, {ids: [...ids, ...P.photos.filter(x => x.status !== 'kept').map(x => x.id)]});
  };
  const flags = [];
  if (info.too_small) flags.push(el('div', {class: 'fl'}, `Too small for the frame (needs ×${info.scale_needed.toFixed(2)}); kept at its own size, not enlarged. `,
    el('button', {class: 'mini', text: 'Enlarge this photo', onclick: () => patch(ph, {allow_upscale: true})})));
  if (info.upscaled) flags.push(el('div', {class: 'fl'}, `Enlarged ×${info.scale.toFixed(2)} because you allowed it. `,
    el('button', {class: 'mini', text: 'Undo', onclick: () => patch(ph, {allow_upscale: false})})));
  for (const f of info.flags || []) flags.push(el('div', {class: 'fl', text: f.msg}));
  const src_ = {name: 'from the file name', user: 'set by you', model: 'from the model', general: 'general product'}[ph.view_source] || '';
  return el('div', {class: 'pcard' + (isKept ? '' : ' skip') + (ph.id === P.best_front_id ? ' main' : '')},
    el('div', {class: 'pair'}, el('img', {src: `/api/products/${P.id}/photos/${ph.id}/file`, loading: 'lazy', title: 'original',
      onclick: () => zoom(`/api/products/${P.id}/photos/${ph.id}/file`)}), procImg),
    el('div', {}, el('b', {text: ph.orig_name}), ` · ${ph.width}×${ph.height}`, ph.id === P.best_front_id ? el('span', {class: 'tag', style: 'margin-left:4px', text: P.type === 'clothes' ? 'thumbnail source' : 'thumbnail'}) : null),
    isKept ? el('div', {class: 'lbl'}, ...VIEWS.map(v => el('button', {text: v, class: ph.view === v ? 'on' : '', onclick: () => patch(ph, {view: v})}))) : null,
    el('div', {class: 'muted'}, isKept ? (ph.view ? 'label ' + src_ : 'waiting for a label…') : 'Skipped: ' + ph.reason,
      cut && ph.processed ? ` · cutout: ${info.mask === 'yours' ? 'yours' : 'automatic'}` : ph.processed ? ' · background kept' : ''),
    ...flags,
    el('div', {class: 'row', style: 'gap:4px;margin-top:4px'},
      isKept ? el('button', {class: 'mini', text: '◀', title: 'earlier', onclick: move(-1)}) : null,
      isKept ? el('button', {class: 'mini', text: '▶', title: 'later', onclick: move(1)}) : null,
      isKept && cut ? el('button', {class: 'mini', text: 'Fix cutout', onclick: () => openBrush(ph)}) : null,
      isKept && ph.view === 'close-up' ? el('button', {class: 'mini', text: 'Crop', onclick: () => openCrop(ph)}) : null,
      isKept && ph.view === 'close-up' ? el('button', {class: 'mini', text: cut ? 'Keep background' : 'Remove background', onclick: () => patch(ph, {cut: !cut})}) : null,
      cut ? el('a', {class: 'btn mini', href: src(ph, 'png'), target: '_blank', text: 'PNG'}) : null,
      el('button', {class: 'mini', text: isKept ? 'Skip photo' : 'Keep anyway', onclick: () => patch(ph, {keep: !isKept})})));
}

$('tMake').onclick = async () => {
  if (!$('tMan').value) { toast('Choose a mannequin.'); return; }
  if (P.thumbs.length && !confirm('Make new versions? The approval is cleared.')) return;
  try {
    const first = P.thumbs.length ? Math.max(...P.thumbs.map(x => x.seed)) + 1 : 1;
    await postJSON(`/api/products/${P.id}/thumbnails`, {mannequin_id: +$('tMan').value, method: $('tMethod').value,
      size: $('tSize').value, versions: +$('tCount').value, facts: $('tFacts').value, first_seed: first});
    openProduct(P.id);
  } catch (e) { toast(e.message); }
};
$('tMore').onclick = () => act(`/api/products/${P.id}/thumbnails/more`);
$('tReal').onclick = () => act(`/api/products/${P.id}/thumbnail`, {use_real: true});
$('dApprove').onclick = async () => { try { await postJSON('/api/products/approve', {ids: [P.id]}); openProduct(P.id); } catch (e) { toast(e.message); } };
$('dUnapprove').onclick = () => act(`/api/products/${P.id}/unapprove`);
$('dRetry').onclick = () => act(`/api/products/${P.id}/retry`);
$('doExport').onclick = async () => {
  try { const r = await postJSON(`/api/products/${P.id}/export`); toast(`Exported ${r.files.length} file(s) to ${r.folder}.`, 'ok', 6000); openProduct(P.id); }
  catch (e) { toast(e.message); }
};

// ================================================================ brush editor (cutout fix)
const B = {ph: null, orig: null, mask: null, mctx: null, undo: [], tool: 'erase', drawing: false, last: null, w: 0, h: 0};
const cv = $('cv'), ctx = cv.getContext('2d'), layer = document.createElement('canvas'), lctx = layer.getContext('2d');
const loadImg = s => new Promise((ok, bad) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => bad(new Error('Could not load the image.')); i.src = s; });
function maskFrom(img) {
  const t = document.createElement('canvas'); t.width = B.w; t.height = B.h; const c = t.getContext('2d');
  c.drawImage(img, 0, 0, B.w, B.h); const d = c.getImageData(0, 0, B.w, B.h);
  for (let i = 0; i < d.data.length; i += 4) { d.data[i + 3] = d.data[i]; d.data[i] = d.data[i + 1] = d.data[i + 2] = 0; }
  return d;
}
async function openBrush(ph) {
  B.ph = ph; const t = Date.now();
  const [o, m] = await Promise.all([loadImg(`/api/products/${P.id}/photos/${ph.id}/file`), loadImg(`/api/products/${P.id}/photos/${ph.id}/mask?t=${t}`)]);
  B.orig = o; B.w = o.naturalWidth; B.h = o.naturalHeight;
  B.mask = document.createElement('canvas'); B.mask.width = B.w; B.mask.height = B.h; B.mctx = B.mask.getContext('2d');
  B.mctx.putImageData(maskFrom(m), 0, 0);
  cv.width = layer.width = B.w; cv.height = layer.height = B.h;
  cv.style.width = B.w * Math.min(1, 640 / B.h, 820 / B.w) + 'px';
  B.undo = []; $('bUndo').disabled = true; $('brush').classList.add('show'); draw();
}
function draw() {
  ctx.clearRect(0, 0, B.w, B.h); ctx.globalAlpha = .22; ctx.drawImage(B.orig, 0, 0); ctx.globalAlpha = 1;
  lctx.globalCompositeOperation = 'source-over'; lctx.clearRect(0, 0, B.w, B.h); lctx.drawImage(B.orig, 0, 0);
  lctx.globalCompositeOperation = 'destination-in'; lctx.drawImage(B.mask, 0, 0); ctx.drawImage(layer, 0, 0);
}
const bpos = e => { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left) * B.w / r.width, (e.clientY - r.top) * B.h / r.height]; };
function bstroke(a, b) {
  const size = +$('bSize').value * B.w / cv.getBoundingClientRect().width, m = B.mctx;
  m.globalCompositeOperation = B.tool === 'erase' ? 'destination-out' : 'source-over';
  m.strokeStyle = m.fillStyle = '#000'; m.lineWidth = size; m.lineCap = m.lineJoin = 'round';
  m.beginPath(); m.moveTo(...a); m.lineTo(...b); m.stroke(); m.beginPath(); m.arc(...b, size / 2, 0, Math.PI * 2); m.fill(); draw();
}
cv.addEventListener('pointerdown', e => { B.undo.push(B.mctx.getImageData(0, 0, B.w, B.h)); if (B.undo.length > 25) B.undo.shift();
  $('bUndo').disabled = false; B.drawing = true; B.last = bpos(e); bstroke(B.last, B.last); cv.setPointerCapture(e.pointerId); });
cv.addEventListener('pointermove', e => { if (B.drawing) { const p = bpos(e); bstroke(B.last, p); B.last = p; } });
cv.addEventListener('pointerup', () => B.drawing = false);
$('bErase').onclick = () => { B.tool = 'erase'; $('bErase').classList.add('on'); $('bRestore').classList.remove('on'); };
$('bRestore').onclick = () => { B.tool = 'restore'; $('bRestore').classList.add('on'); $('bErase').classList.remove('on'); };
$('bUndo').onclick = () => { const d = B.undo.pop(); if (d) { B.mctx.putImageData(d, 0, 0); draw(); } $('bUndo').disabled = !B.undo.length; };
$('bAuto').onclick = async () => { const m = await loadImg(`/api/products/${P.id}/photos/${B.ph.id}/auto_mask?t=${Date.now()}`);
  B.undo.push(B.mctx.getImageData(0, 0, B.w, B.h)); B.mctx.putImageData(maskFrom(m), 0, 0); draw(); };
$('bCancel').onclick = () => $('brush').classList.remove('show');
$('bSave').onclick = async () => {
  const d = B.mctx.getImageData(0, 0, B.w, B.h);
  for (let i = 0; i < d.data.length; i += 4) { const a = d.data[i + 3]; d.data[i] = d.data[i + 1] = d.data[i + 2] = a; d.data[i + 3] = 255; }
  const t = document.createElement('canvas'); t.width = B.w; t.height = B.h; t.getContext('2d').putImageData(d, 0, 0);
  const blob = await new Promise(r => t.toBlob(r, 'image/png'));
  const fd = new FormData(); fd.append('mask', blob, 'mask.png');
  try { P = await api(`/api/products/${P.id}/photos/${B.ph.id}/mask`, {method: 'POST', body: fd}); $('brush').classList.remove('show'); render(); toast('Cutout saved.', 'ok', 2500); }
  catch (e) { toast(e.message); }
};

// ================================================================ crop (close-ups)
const C = {ph: null, box: null, start: null};
function openCrop(ph) {
  C.ph = ph; C.box = null; $('cropBox').hidden = true; $('cropOk').disabled = true;
  $('cropImg').src = `/api/products/${P.id}/photos/${ph.id}/file`; $('cropM').classList.add('show');
}
const cpos = e => { const r = $('cropImg').getBoundingClientRect(); return [Math.max(0, Math.min(r.width, e.clientX - r.left)), Math.max(0, Math.min(r.height, e.clientY - r.top))]; };
$('cropWrap').addEventListener('mousedown', e => { e.preventDefault(); C.start = cpos(e); });
addEventListener('mousemove', e => {
  if (!C.start) return; const p = cpos(e), b = $('cropBox');
  const x = Math.min(p[0], C.start[0]), y = Math.min(p[1], C.start[1]), w = Math.abs(p[0] - C.start[0]), h = Math.abs(p[1] - C.start[1]);
  Object.assign(b.style, {left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px'}); b.hidden = false;
  const r = $('cropImg').getBoundingClientRect(), s = C.ph.width / r.width;
  C.box = [Math.round(x * s), Math.round(y * s), Math.round((x + w) * s), Math.round((y + h) * s)];
  $('cropOk').disabled = w < 10 || h < 10;
});
addEventListener('mouseup', () => C.start = null);
$('cropOk').onclick = async () => { $('cropM').classList.remove('show'); await patch(C.ph, {crop: C.box}); };
$('cropDefault').onclick = async () => { $('cropM').classList.remove('show'); await patch(C.ph, {crop: null}); };
$('cropCancel').onclick = () => $('cropM').classList.remove('show');

// ================================================================ start
(async () => {
  try {
    await loadConfig();
    if (params.get('id')) { $('listView').hidden = true; $('detailView').hidden = false; await openProduct(+params.get('id')); }
    else { await loadList(); }
  } catch (e) { toast(e.message); }
})();
