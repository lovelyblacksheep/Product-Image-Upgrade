nav('review_clothes');
const $ = id => document.getElementById(id);
let queue = [], idx = 0, P = null, last = null, busy = false, timer = null, keepMissing = false;

async function loadQueue(keepId) {
  const r = await api('/api/products?type=clothes&status=needs_review');
  queue = r.products.map(p => p.id).reverse();            // oldest first
  keepMissing = !!keepId && !queue.includes(keepId);
  idx = Math.max(0, keepId ? queue.indexOf(keepId) : Math.min(idx, queue.length - 1));
  if (idx < 0) idx = 0;
  await show();
}

async function show() {
  clearTimeout(timer);
  $('count').textContent = queue.length ? `${idx + 1} of ${queue.length} waiting for review` : '';
  const st = $('stage'); st.innerHTML = ''; $('flags').innerHTML = '';
  if (queue.length && P === null && keepMissing) toast('That product is not waiting for review.');
  if (!queue.length) {
    $('title').textContent = 'Review clothes';
    st.append(el('p', {class: 'muted', text: 'Nothing to review. Products appear here when their thumbnail versions are made.'}));
    timer = setTimeout(() => loadQueue(), 8000);
    return;
  }
  P = await api(`/api/products/${queue[idx]}`);
  $('title').textContent = P.name;
  for (const f of P.flags.filter(f => !f.info)) $('flags').append(el('div', {class: 'fl' + (P.blocking.some(b => b.code === f.code) ? ' block' : ''), text: f.msg}));
  const front = P.photos.find(x => x.id === P.best_front_id);
  st.append(el('div', {class: 'card real' + (P.thumb_choice === 'real' ? ' ok' : '')},
    front ? el('img', {src: `/api/products/${P.id}/photos/${front.id}/file`}) : el('div', {class: 'ph', text: 'no front photo'}),
    el('b', {text: 'Real front photo'}), el('div', {class: 'small muted', text: 'F = use as 01'})));
  P.thumbs.forEach((im, i) => {
    const rej = im.decision === 'rejected';
    st.append(el('div', {class: 'card' + (rej ? ' rej' : '') + (P.thumb_image_id === im.id ? ' ok' : '')},
      im.status === 'done' ? el('img', {src: `/api/images/${im.id}/file`}) :
        el('div', {class: 'ph', text: im.status === 'error' ? 'failed: ' + im.error : im.status === 'running' ? 'making…' : 'waiting…'}),
      el('b', {}, el('span', {class: 'key', text: String(i + 1)}), ` version ${im.seed}`), rej ? el('div', {class: 'small', text: 'rejected'}) : null));
  });
  if (P.thumbs.some(x => x.status === 'queued' || x.status === 'running')) timer = setTimeout(show, 3000);
}

async function act(fn, msg) {
  if (busy || !P) return; busy = true;
  try { await fn(); if (msg) toast(msg, 'ok', 2500); } catch (e) { toast(e.message); }
  busy = false;
}

async function approve(i) {
  const im = P.thumbs[i];
  if (!im || im.status !== 'done') return;
  const pid = P.id, sku = P.name;
  await act(async () => {
    await postJSON(`/api/products/${pid}/thumbnail`, {image_id: im.id});
    showLast(pid, sku);
    queue.splice(idx, 1); if (idx >= queue.length) idx = Math.max(0, queue.length - 1);
    await show();
  }, `${sku}: version ${im.seed} approved; cutting out and colour-matching, then export.`);
}

async function showLast(pid, sku) {
  last = pid; $('last').hidden = false; $('lastSku').textContent = sku;
  for (const id of ['lBefore', 'lAfter']) $(id).removeAttribute('src');
  $('lRep').textContent = 'Cutting out and colour-matching…';
  const poll = async () => {
    if (last !== pid) return;
    const p = await api(`/api/products/${pid}`);
    const front = p.photos.find(x => x.id === p.best_front_id);
    if (front && front.processed) $('lReal').src = `/api/products/${pid}/photos/${front.id}/processed`;
    if (p.has_thumb_final) {
      const v = Date.now();
      $('lBefore').src = `/api/products/${pid}/thumb/before?v=${v}`; $('lAfter').src = `/api/products/${pid}/thumb/after?v=${v}`;
      const c = p.thumb_report.color || {};
      $('lRep').textContent = (c.skipped ? 'Colour match skipped: ' + c.skipped :
        `Coat colour difference (Lab): ${c.difference_before} → ${c.difference_after}. Shift L/a/b ${(c.shift_applied || []).join(' / ')}` +
        (c.limited ? ' (limit reached: compare with the real photo)' : '')) + ` · Status: ${p.status.replace('_', ' ')}`;
      if (['waiting', 'processing', 'approved'].includes(p.status)) setTimeout(poll, 3000);
    } else if (p.status === 'problem') {
      $('lRep').textContent = 'Problem: ' + p.flags.map(f => f.msg).join(' ');
    } else setTimeout(poll, 2500);
  };
  poll();
}

addEventListener('keydown', async e => {
  if (e.target.tagName === 'INPUT' || e.ctrlKey || e.metaKey || e.altKey) return;
  const k = e.key.toLowerCase();
  if (/^[1-9]$/.test(k)) { e.preventDefault(); approve(+k - 1); }
  else if (k === 'r') {
    e.preventDefault();
    await act(async () => {
      for (const im of P.thumbs.filter(x => x.status === 'done' && x.decision !== 'rejected'))
        await postJSON(`/api/products/${P.id}/versions/${im.id}`, {decision: 'rejected'});
      await show();
    }, 'All versions rejected. M = make 2 more, F = use the real front photo.');
  } else if (k === 'm') {
    e.preventDefault();
    const first = !P.thumbs.length;
    await act(async () => { await postJSON(`/api/products/${P.id}/thumbnails${first ? '' : '/more'}`, {}); await show(); },
      first ? 'Making the first versions.' : 'Making 2 more versions.');
  } else if (k === 'f') {
    e.preventDefault();
    const pid = P.id, sku = P.name;
    await act(async () => {
      await postJSON(`/api/products/${pid}/thumbnail`, {use_real: true});
      queue.splice(idx, 1); if (idx >= queue.length) idx = Math.max(0, queue.length - 1);
      await show();
    }, `${sku}: the real front photo is 01; exported.`);
  } else if (k === 'arrowright') { e.preventDefault(); if (idx < queue.length - 1) { idx++; show(); } }
  else if (k === 'arrowleft') { e.preventDefault(); if (idx > 0) { idx--; show(); } }
  else if (k === 'o' && P) { window.open(`/products?id=${P.id}`, '_blank'); }
});

loadQueue(+new URLSearchParams(location.search).get('id') || null).catch(e => toast(e.message));
