nav('library');
const $ = id => document.getElementById(id);
let busyWhite = false;

async function patch(id, body) {
  return api(`/api/mannequins/${id}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
}

async function loadMannequins() {
  const r = await api('/api/mannequins?archived=' + ($('showArch').checked ? 1 : 0));
  const wt = $('whiteTasks'); wt.innerHTML = '';
  busyWhite = false;
  for (const t of r.white_tasks) {
    if (t.status === 'error') wt.append(el('div', {class: 'msg err', text: `White plastic version for mannequin #${t.ref_id} failed: ${t.error}`}));
    else { busyWhite = true; wt.append(el('div', {class: 'msg warn', text: `Making a white plastic version of mannequin #${t.ref_id}… (${t.status}). It will appear below for approval.`})); }
  }
  const g = $('mgrid'); g.innerHTML = '';
  for (const m of r.mannequins) {
    const name = el('input', {type: 'text', value: m.name, style: 'width:100%'});
    name.onchange = () => patch(m.id, {name: name.value}).then(loadMannequins).catch(e => toast(e.message));
    const view = el('select', {}, ...['front', 'side', 'back'].map(v => el('option', {value: v, text: v, selected: v === m.view ? 'selected' : null})));
    view.onchange = () => patch(m.id, {view: view.value}).then(loadMannequins).catch(e => toast(e.message));
    const acts = el('div', {class: 'acts', style: 'display:flex;gap:4px;flex-wrap:wrap;margin-top:6px'});
    if (m.pending) {
      acts.append(
        el('button', {class: 'primary', text: 'Approve and save', onclick: () => api(`/api/mannequins/${m.id}/approve`, {method: 'POST'}).then(loadMannequins).catch(e => toast(e.message))}),
        el('button', {text: 'Discard', onclick: () => api(`/api/mannequins/${m.id}/discard`, {method: 'POST'}).then(loadMannequins).catch(e => toast(e.message))}));
    } else {
      acts.append(
        el('button', {text: 'Crop', onclick: () => openCrop(m)}),
        el('button', {text: 'Make white plastic version', onclick: async () => {
          try { await api(`/api/mannequins/${m.id}/white`, {method: 'POST'}); toast('Queued. It will appear here for approval when ready.', 'ok', 4000); loadMannequins(); }
          catch (e) { toast(e.message); } }}),
        el('button', {text: m.archived ? 'Unarchive' : 'Archive', onclick: () => patch(m.id, {archived: !m.archived}).then(loadMannequins).catch(e => toast(e.message))}));
    }
    g.append(el('div', {class: 'mcard', style: 'cursor:default' + (m.pending ? ';border-color:#d4b200' : '')},
      el('img', {src: `/api/mannequins/${m.id}/file?v=${m.width}x${m.height}`, alt: m.name}),
      m.pending ? el('div', {}, el('span', {class: 'tag pending', text: 'waiting for your approval'})) : null,
      m.archived ? el('div', {}, el('span', {class: 'tag', text: 'archived'})) : null,
      name, el('div', {class: 'row', style: 'gap:6px;margin-top:4px;align-items:center'}, el('span', {class: 'small', text: 'View'}), view,
        el('span', {class: 'small muted', text: `${m.width}×${m.height}`})),
      acts));
  }
  if (!r.mannequins.length) g.append(el('div', {class: 'muted', text: 'No mannequins yet.'}));
}
$('showArch').onchange = loadMannequins;
$('mUp').onclick = async () => {
  const f = $('mFile').files[0]; if (!f) { toast('Choose a photo first.'); return; }
  const fd = new FormData(); fd.append('file', f); fd.append('name', $('mName').value); fd.append('view', $('mView').value);
  try { const r = await api('/api/mannequins', {method: 'POST', body: fd}); (r.warnings || []).forEach(w => toast(w, 'warn'));
    $('mFile').value = ''; $('mName').value = ''; loadMannequins(); }
  catch (e) { toast(e.message); }
};
setInterval(() => { if (busyWhite) loadMannequins().catch(() => {}); }, 5000);

// ---------------------------------------------------------------- crop
let crop = null;
function openCrop(m) {
  crop = {m, box: null};
  $('cropImg').src = `/api/mannequins/${m.id}/file?t=${Date.now()}`;
  $('cropBox').hidden = true; $('cropOk').disabled = true; $('cropInfo').textContent = '';
  $('cropModal').classList.add('show');
}
(() => {
  const wrap = $('cropWrap'); let start = null;
  wrap.addEventListener('pointerdown', e => { const r = wrap.getBoundingClientRect(); start = [e.clientX - r.left, e.clientY - r.top];
    wrap.setPointerCapture(e.pointerId); e.preventDefault(); });
  wrap.addEventListener('pointermove', e => {
    if (!start) return; const r = wrap.getBoundingClientRect();
    const x = Math.max(0, Math.min(r.width, e.clientX - r.left)), y = Math.max(0, Math.min(r.height, e.clientY - r.top));
    const b = {x: Math.min(x, start[0]), y: Math.min(y, start[1]), w: Math.abs(x - start[0]), h: Math.abs(y - start[1])};
    Object.assign($('cropBox').style, {left: b.x + 'px', top: b.y + 'px', width: b.w + 'px', height: b.h + 'px'});
    $('cropBox').hidden = false;
    const s = $('cropImg').naturalWidth / r.width;
    crop.box = {x: Math.round(b.x * s), y: Math.round(b.y * s), w: Math.round(b.w * s), h: Math.round(b.h * s)};
    $('cropInfo').textContent = `${crop.box.w}×${crop.box.h} px`; $('cropOk').disabled = crop.box.w < 64 || crop.box.h < 64;
  });
  wrap.addEventListener('pointerup', () => start = null);
})();
$('cropCancel').onclick = () => $('cropModal').classList.remove('show');
$('cropOk').onclick = async () => {
  try { await postJSON(`/api/mannequins/${crop.m.id}/crop`, crop.box); $('cropModal').classList.remove('show'); loadMannequins(); }
  catch (e) { toast(e.message); }
};

// ---------------------------------------------------------------- jobs
let qTimer = null;
async function loadJobs() {
  const r = await api('/api/jobs?q=' + encodeURIComponent($('q').value.trim()));
  const t = $('jobs'); t.innerHTML = '';
  t.append(el('tr', {}, ...['Job', 'Coat', 'Status', 'Images', 'Approved', 'Size', 'Created', ''].map(h => el('th', {text: h}))));
  for (const j of r.jobs) t.append(el('tr', {},
    el('td', {text: `#${j.id}`}), el('td', {text: j.coat_name}), el('td', {text: j.status}),
    el('td', {text: `${j.done}/${j.total}`}), el('td', {text: j.approved}), el('td', {text: j.size}),
    el('td', {text: new Date(j.created * 1000).toLocaleString()}),
    el('td', {}, el('a', {class: 'btn', href: `/results?job=${j.id}`, text: 'Reopen'}), ' ',
      el('button', {text: 'Repeat same settings', onclick: async () => {
        try { const n = await postJSON(`/api/jobs/${j.id}/repeat`); location.href = `/results?job=${n.job_id}`; }
        catch (e) { toast(e.message); } }}))));
  if (!r.jobs.length) t.append(el('tr', {}, el('td', {colspan: 8, class: 'muted', text: 'No jobs found.'})));
}
$('q').oninput = () => { clearTimeout(qTimer); qTimer = setTimeout(() => loadJobs().catch(e => toast(e.message)), 250); };

loadMannequins().catch(e => toast(e.message));
loadJobs().catch(e => toast(e.message));
