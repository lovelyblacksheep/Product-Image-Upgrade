nav('results');
const $ = id => document.getElementById(id);
const jobId = new URLSearchParams(location.search).get('job');
let job = null, active = null, viewer = null;
const cards = {};

async function showRecent() {
  $('pick').hidden = false;
  const r = await api('/api/jobs');
  const t = $('recent');
  t.append(el('tr', {}, ...['Job', 'Coat', 'Status', 'Images', 'Approved', 'Created'].map(h => el('th', {text: h}))));
  for (const j of r.jobs) t.append(el('tr', {},
    el('td', {}, el('a', {href: `/results?job=${j.id}`, text: `#${j.id}`})), el('td', {text: j.coat_name}),
    el('td', {text: j.status}), el('td', {text: `${j.done}/${j.total}`}), el('td', {text: j.approved}),
    el('td', {text: new Date(j.created * 1000).toLocaleString()})));
  if (!r.jobs.length) t.append(el('tr', {}, el('td', {text: 'No jobs yet. Start one on the New job page.'})));
}

function select(im) {
  if (!im || im.status !== 'done') return;
  active = im.id;
  $('vRes').src = `/api/images/${im.id}/file`;
  $('capB').textContent = `${im.mannequin_name} · version ${im.seed}`;
  Object.entries(cards).forEach(([id, c]) => c.classList.toggle('active', +id === im.id));
}

function card(im) {
  const c = el('div', {class: 'rcard'});
  c.update = im2 => {
    const prev = c.dataset.sig, sig = `${im2.status}|${im2.decision}|${JSON.stringify(im2.reasons)}`;
    c.im = im2; if (prev === sig) return; c.dataset.sig = sig;
    c.className = 'rcard' + (im2.decision ? ' ' + im2.decision : '') + (active === im2.id ? ' active' : '');
    c.innerHTML = '';
    if (im2.status === 'done') {
      const img = el('img', {src: `/api/images/${im2.id}/file`, alt: `version ${im2.seed}`, loading: 'lazy'});
      img.onclick = () => select(im2); c.append(img);
    } else if (im2.status === 'error') {
      c.append(el('div', {class: 'ph', style: 'color:#a33', text: 'Failed: ' + im2.error}));
    } else {
      c.append(el('div', {class: 'ph', text: {queued: 'Waiting…', running: 'Making this image…', cancelled: 'Cancelled'}[im2.status]}));
    }
    c.append(el('div', {}, el('b', {text: `Version ${im2.seed}`}),
      im2.decision ? el('span', {class: 'tag', style: 'margin-left:6px', text: im2.decision}) : null));
    if (im2.status !== 'done') return;
    const reasons = el('div', {class: 'reasons' + (im2.decision === 'rejected' ? ' show' : '')});
    for (const r of job.reject_reasons) {
      const cb = el('input', {type: 'checkbox', checked: (im2.reasons || []).includes(r) ? 'checked' : null});
      cb.onchange = () => decide(im2, 'rejected', [...reasons.querySelectorAll('input')].filter(x => x.checked).map(x => x.value));
      cb.value = r; reasons.append(el('label', {class: 'small'}, cb, ' ' + r));
    }
    const acts = el('div', {class: 'acts'},
      el('button', {text: 'Approve', class: im2.decision === 'approved' ? 'on' : '', onclick: () => decide(im2, im2.decision === 'approved' ? null : 'approved')}),
      el('button', {text: 'Reject', class: im2.decision === 'rejected' ? 'on' : '', onclick: () => {
        if (im2.decision === 'rejected') decide(im2, null); else { reasons.classList.add('show'); decide(im2, 'rejected', im2.reasons || []); }
      }}));
    if (im2.decision === 'approved') acts.append(
      el('a', {class: 'btn', style: 'padding:3px 8px;font-size:12px', href: `/api/images/${im2.id}/download?fmt=png`, onclick: dl, text: 'PNG (transparent)'}),
      el('a', {class: 'btn', style: 'padding:3px 8px;font-size:12px', href: `/api/images/${im2.id}/download?fmt=jpg`, onclick: dl, text: 'JPG (white)'}));
    c.append(acts, reasons);
  };
  c.update(im);
  return c;
}

// Downloads: check first so a not-ready matte shows a message instead of a JSON page.
async function dl(e) {
  e.preventDefault();
  const href = e.currentTarget.getAttribute('href');
  const res = await fetch(href);
  if (!res.ok) { const b = await res.json().catch(() => ({})); toast(b.error || 'Download failed.'); return; }
  const blob = await res.blob();
  const name = (res.headers.get('content-disposition') || '').match(/filename="([^"]+)"/)?.[1] || 'download';
  const a = el('a', {href: URL.createObjectURL(blob), download: name}); document.body.append(a); a.click(); a.remove();
}

async function decide(im, decision, reasons = []) {
  try { await postJSON(`/api/images/${im.id}/decision`, {decision, reasons}); await refresh(); }
  catch (e) { toast(e.message); }
}

async function refresh() {
  job = await api(`/api/jobs/${jobId}`);
  $('title').textContent = `${job.coat.name} · job #${job.id}` + (job.parent_id ? ` (from #${job.parent_id})` : '');
  $('logo').hidden = !job.check_logo;
  const n = job.images.length, k = job.counts;
  const fin = k.done + k.error + k.cancelled;
  $('bar').style.width = (n ? 100 * fin / n : 0) + '%';
  $('prog').textContent = `${k.done} of ${n} ready` + (k.error ? ` · ${k.error} failed` : '') +
    (k.cancelled ? ` · ${k.cancelled} cancelled` : '') + ` · ${job.approved} approved · ${job.size} size`;
  const waiting = k.queued + k.running;
  $('queue').textContent = job.status === 'cancelled' ? 'Cancelled.' : !waiting ? 'Finished.' :
    (job.queue_jobs_ahead ? `${job.queue_jobs_ahead} job(s) ahead in the queue · ` : (k.running ? 'Running now · ' : 'Next in the queue · ')) +
    `about ${fmtTime(job.eta_seconds)} left` + (window.STATUS && !window.STATUS.worker_alive ? ' (the GPU worker is not running)' : '');
  $('cancel').disabled = !waiting || job.status === 'cancelled';
  const groups = $('groups');
  for (const im of job.images) {
    if (!cards[im.id]) {
      let g = document.getElementById('g' + im.mannequin_id);
      if (!g) {
        g = el('div', {class: 'panel', id: 'g' + im.mannequin_id},
          el('h2', {text: `${im.mannequin_name} (${im.mannequin_view})`}), el('div', {class: 'grid'}));
        groups.append(g);
      }
      cards[im.id] = card(im); g.querySelector('.grid').append(cards[im.id]);
    } else cards[im.id].update(im);
  }
  if (!active) select(job.images.find(i => i.status === 'done'));
  return waiting > 0;
}

async function loop() {
  let busy = true;
  try { busy = await refresh(); } catch (e) { toast(e.message); }
  setTimeout(loop, busy ? 3000 : 15000);
}

if (!jobId) showRecent().catch(e => toast(e.message));
else {
  $('job').hidden = false;
  $('vOrig').src = '';
  api(`/api/jobs/${jobId}`).then(j => {
    $('vOrig').src = `/api/coats/${j.coat.id}/file/original`;
    viewer = linkedViewer($('paneA'), $('paneB'));
    $('zip').href = `/api/jobs/${jobId}/download.zip`;
    $('zip').onclick = dl;
    loop();
  }).catch(e => toast(e.message));
  $('cancel').onclick = async () => {
    if (!confirm('Cancel the images that have not started yet?')) return;
    try { const r = await postJSON(`/api/jobs/${jobId}/cancel`); toast(`${r.cancelled_images} image(s) cancelled. ${r.note}`, 'ok'); refresh(); }
    catch (e) { toast(e.message); }
  };
  $('more').onclick = async () => {
    try { await postJSON(`/api/jobs/${jobId}/more`, {n: 4}); toast('4 more versions per pose added, with new seeds.', 'ok', 3000); refresh(); }
    catch (e) { toast(e.message); }
  };
  $('retry').onclick = () => location.href = `/?from=${jobId}`;
}
