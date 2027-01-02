'use strict';
/* NEXUS Launcher 2.0 client. All state comes from the local launcher API; nothing is invented here. */

const S = {
  state: null, view: 'home', models: null, images: null, storage: null, diag: null,
  sig: '', lastOp: null, modalOpen: false, pollTimer: 0, err: null,
};
const VIEWS = ['home', 'components', 'downloads', 'models', 'storage', 'repair', 'settings', 'diagnostics', 'feedback'];
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const attr = (v) => esc(v);
// Rendering note: views are built as HTML strings, and every interpolated value passes through esc()/attr();
// only static markup (icons, layout) is unescaped. The API is same-origin and token-protected.

const ICONS = {
  app: '<path d="M4 5h16v11H4zM9 20h6M12 16v4"/>',
  webview: '<circle cx="12" cy="12" r="8"/><path d="M4 12h16M12 4c2.5 2.2 3.5 5 3.5 8s-1 5.8-3.5 8c-2.5-2.2-3.5-5-3.5-8s1-5.8 3.5-8z"/>',
  runtime: '<path d="M5 7h14v4H5zM5 13h14v4H5z"/><path d="M8 9h.01M8 15h.01"/>',
  narrator: '<path d="M12 3 4 7.5v9L12 21l8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9"/>',
  semantic: '<circle cx="6" cy="7" r="2.2"/><circle cx="18" cy="6" r="2.2"/><circle cx="12" cy="17" r="2.2"/><path d="M8 8l3 7M16 8l-3 7M8.2 7h7.6"/>',
  comfyui: '<path d="M4 6h16v12H4z"/><path d="M4 15l4.5-4 3.5 3 3-2.5L20 15"/><circle cx="15.5" cy="9" r="1.3"/>',
  illustrations: '<path d="M6 3h9l4 4v14H6z"/><path d="M15 3v4h4M9 14l2-2 2 2 2-3 2 4H8z"/>',
  voice: '<path d="M12 4v16M8 8v8M16 8v8M4 11v2M20 11v2"/>',
};
const icon = (key) => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[key] || ICONS.app}</svg>`;

// ----- formatting -------------------------------------------------------------
const GB = 1e9, GIB = 1073741824;
function fmtBytes(n) {
  if (n === null || n === undefined || !isFinite(n)) return '—';
  if (n >= GB) return `${(n / GB).toFixed(n >= 100 * GB ? 0 : 1)} GB`;
  if (n >= 1e6) return `${Math.round(n / 1e6)} MB`;
  if (n >= 1e3) return `${Math.round(n / 1e3)} KB`;
  return `${n} B`;
}
const fmtGiB = (n) => (n ? `${(n / GIB).toFixed(1)} GiB` : "—");
function fmtSpeed(b) { return b ? `${fmtBytes(b)}/s` : '—'; }
function fmtEta(s) {
  if (!s || !isFinite(s)) return '—';
  if (s < 60) return `${Math.max(1, Math.round(s))} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}
function fmtTime(t) {
  if (!t) return '';
  return new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}
const fmtNum = (n) => (n === null || n === undefined ? '—' : Number(n).toLocaleString());

// ----- API --------------------------------------------------------------------
async function get(path) {
  const res = await fetch(path, { credentials: 'same-origin', cache: 'no-store' });
  const body = await res.json().catch(() => ({ ok: false, error: 'The launcher returned an unreadable response.' }));
  if (!res.ok) { const e = new Error(body.error || `HTTP ${res.status}`); e.technical = body.technical || ''; throw e; }
  return body;
}
async function post(path, payload) {
  const res = await fetch(path, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-NEXUS-Launcher': '1' }, body: JSON.stringify(payload || {}),
  });
  const body = await res.json().catch(() => ({ ok: false, error: 'The launcher returned an unreadable response.' }));
  if (!res.ok || body.ok === false) { const e = new Error(body.error || `HTTP ${res.status}`); e.technical = body.technical || ''; throw e; }
  return body;
}
const act = (action, params = {}) => post('/api/action', { action, params });

async function run(action, params) {
  try {
    const result = await act(action, params);
    if (result.message) toast(result.message, 'good');
    await refresh(true);
    return result;
  } catch (e) { toast(e.message, 'bad', e.technical); await refresh(true); return null; }
}

// ----- toasts + modal ---------------------------------------------------------
function toast(text, tone = '', technical = '') {
  const el = document.createElement('div');
  el.className = `toast ${tone}`;
  el.innerHTML = `<div>${esc(text)}</div>${technical ? `<details class="tech"><summary>Technical details</summary><pre class="tech-pre">${esc(technical)}</pre></details>` : ''}`;
  $('#toasts').append(el);
  setTimeout(() => el.remove(), technical ? 12000 : 6000);
}

function contextPicker(selected, suggested) {
  const sizes = [...new Set([2048,4096,8192,16384,32768,65536,122880,131072,163840,196608,262144,selected,suggested].filter(Boolean))].sort((a,b) => a-b);
  return `<div class="field"><label for="story-context">Story context · tokens</label>
    <select class="input" id="story-context">${sizes.map(n => `<option value="${n}"${n === selected ? ' selected' : ''}>${n.toLocaleString()}${n === 122880 ? ' · Default' : ''}${n === suggested ? ' · Suggested' : ''}</option>`).join('')}</select>
    <p class="detail">Larger windows use more memory and can slow replies. The model may have a lower limit.</p></div>`;
}

function modal({ title, body, buttons }) {
  return new Promise((resolve) => {
    const host = $('#modal-host');
    $('#modal-title').textContent = title;
    $('#modal-body').innerHTML = body;
    const actions = $('#modal-actions');
    actions.innerHTML = '';
    const close = (value) => { host.hidden = true; S.modalOpen = false; document.removeEventListener('keydown', onKey); resolve(value); };
    const onKey = (ev) => { if (ev.key === 'Escape') close(null); };
    for (const b of buttons) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `btn ${b.kind || ''}`;
      btn.textContent = b.label;
      btn.addEventListener('click', () => {
        const input = $('#modal-body input');
        close(b.value === 'input' ? (input ? input.value : '') : b.value);
      });
      actions.append(btn);
    }
    $('[data-close-modal]').onclick = () => close(null);
    document.addEventListener('keydown', onKey);
    host.hidden = false;
    S.modalOpen = true;
    const focus = $('#setup-model') || $('#modal-body input') || actions.lastElementChild;
    if (focus) focus.focus();
  });
}
const confirmBox = (title, text, ok = 'Continue', kind = 'primary') =>
  modal({ title, body: text, buttons: [{ label: 'Cancel', value: false, kind: 'ghost' }, { label: ok, value: true, kind }] });
const info = (title, body) => modal({ title, body, buttons: [{ label: 'Close', value: true, kind: 'primary' }] });
const para = (...lines) => lines.filter(Boolean).map((l) => `<p>${esc(l)}</p>`).join('');

async function pick(kind, title, initial) {
  try { return (await act('pick', { kind, title, initial: initial || undefined })).path; } catch (e) { toast(e.message, 'bad', e.technical); return null; }
}

// ----- shared pieces ----------------------------------------------------------
const badge = (state, tone) => `<span class="badge ${attr(tone)}">${esc(state)}</span>`;
function progressBar(op, big = false) {
  const indeterminate = op.fraction === null || op.fraction === undefined;
  const pct = indeterminate ? 0 : Math.round(op.fraction * 1000) / 10;
  return `<div class="progress ${big ? 'big' : ''} ${indeterminate ? 'indeterminate' : ''}" role="progressbar" aria-label="${attr(op.title)}" ${indeterminate ? '' : `aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"`}><i data-w="${indeterminate ? '' : pct}"></i></div>`;
}
const running = () => S.state && S.state.operation && S.state.operation.state === 'running';
const busy = () => !S.state || S.state.busy;
const dis = (cond) => (cond ? ' disabled' : '');

const setupLabels = { install: 'Install', verify: 'Check and reuse', existing: 'Reuse existing', manual: 'Manual', skip: 'Skipped',
  pending: 'Queued', working: 'In progress', verified: 'Verified', failed: 'Needs attention', cancelled: 'Cancelled', skipped: 'Skipped' };
const setupTone = { working: 'active', verified: 'good', failed: 'bad', manual: 'warn' };
const setupGpuLabels = { automatic: 'Automatic', nvidia: 'NVIDIA', amd: 'AMD' };

function setupResults() {
  const setup = S.state.recommended_setup;
  if (!setup) return '';
  return `<section class="card setup-results" aria-label="Recommended setup results">
    <div class="card-head"><h3>Recommended setup · ${esc(setup.profile)}</h3></div>
    ${setup.rows.map((r) => `<div class="setup-row">
      <div class="row"><b>${esc(r.title)}</b><span class="spacer"></span>${badge(setupLabels[r.state], setupTone[r.state] || 'muted')}</div>
      <p class="detail">${esc(r.label)}</p>
      ${r.state === 'working' ? progressBar({ title: r.title, fraction: r.fraction }) : ''}
      ${r.technical ? `<details class="tech" data-key="setup-${attr(r.key)}"><summary>Technical details</summary><pre class="tech-pre">${esc(r.technical)}</pre></details>` : ''}
    </div>`).join('')}
  </section>`;
}

function setupOffer() {
  const st = S.state;
  return `<section class="card setup-offer" aria-labelledby="setup-heading">
    <div><h2 id="setup-heading">Set up this PC</h2>
      <p class="detail">Review a hardware-based setup, download only what is needed, and verify matching local files.</p></div>
    <div class="actions"><button class="btn primary" type="button" data-act="recommended_plan"${dis(!st.checked || busy() || st.session !== 'idle' || st.preview)}>Install Recommended Setup</button>
      <button class="btn" type="button" data-nav="components">Set up components individually</button>
      ${st.recommended_setup ? '<button class="btn" type="button" data-nav="downloads">View setup results</button>' : ''}</div>
  </section>`;
}

function profileControl() {
  const p = S.state.profile;
  const opts = [{ key: 'automatic', label: 'Automatic', small: p.suggested_label ? 'Suggested' : 'Detect' }]
    .concat(p.options.map((o) => ({ key: o.key, label: o.label.replace(/^NEXUS\s+/, '').replace(/\s*\(.*\)$/, ''),
      small: o.min_vram_gib ? `${o.min_vram_gib} GB VRAM` : 'CPU-capable' })));
  const lock = busy() || S.state.session !== 'idle';
  return `<div class="segmented" role="group" aria-label="Hardware profile">${opts.map((o) =>
    `<button type="button" data-act="set_profile" data-profile="${attr(o.key)}" aria-pressed="${p.selected === o.key}"${dis(lock)}>${esc(o.label)}<small>${esc(o.small)}</small></button>`).join('')}</div>`;
}

function tierInfo() {
  const p = S.state.profile;
  const key = p.selected !== 'automatic' ? p.selected : p.suggested;
  const opt = p.options.find((o) => o.key === key);
  return { p, opt, label: opt ? opt.label : null };
}

function tierLine() {
  const { opt } = tierInfo();
  if (!opt) return '<p class="detail">Choose a tier to see its minimum hardware.</p>';
  const meets = opt.fits === null ? '' : opt.fits ? '<span class="pill good">Meets planning thresholds</span>' : '<span class="pill warn">Planning thresholds not met</span>';
  const gpu = opt.min_vram_gib ? `${opt.min_vram_gib} GB VRAM` : 'No dedicated GPU required';
  const lowEnd = opt.key === 'low_end' ? ' Low-end chooses smaller, CPU-capable narrators and leaves optional downloads unchecked. Ollama may still use a compatible GPU if present.' : '';
  return `<div class="tier-min"><span class="muted">Planning minimum</span><b>${gpu} · ${opt.min_ram_gib} GB RAM · ${opt.min_disk_gib} GB free</b>${meets}</div>
    <p class="detail">Profiles guide a fresh setup only. Installed models, story context and adventure settings are never changed by switching.${lowEnd}</p>`;
}

function guidance() {
  const { p, opt, label } = tierInfo();
  const narrators = opt ? opt.narrators : S.state.starter.choices;
  const rec = narrators.find((n) => n.label === S.state.starter.selected) || narrators.find((n) => n.recommended) || narrators[0];
  const cell = (title, ico, main, sub) => `<div class="guide-cell"><div class="guide-top"><span class="card-icon sm">${icon(ico)}</span><span>${esc(title)}</span></div><b>${main}</b><span class="muted">${sub}</span></div>`;
  return `<section class="card guide-card">
    <div class="card-head"><h3>Recommended setup${label ? ` · ${esc(label)}` : ''}</h3><span class="spacer"></span><span class="pill">Estimates</span></div>
    <div class="guide-grid">
      ${cell('Narrator', 'narrator', rec ? esc(rec.label) : 'Reuse an installed narrator', rec ? `~${fmtBytes(rec.bytes)} download` : 'Or import a GGUF in Models.')}
      ${cell('Illustrations', 'illustrations', `~${fmtBytes(p.images.bytes)} of model files`, p.images.gpu ? `${esc(p.images.gpu.toUpperCase())} GPU candidate · download is opt-in` : 'No supported GPU detected · not needed for narration')}
      ${cell('Voice', 'voice', `~${fmtBytes(p.voice.bytes)} download`, esc(p.voice.note))}
    </div>
    <div class="estimate">From the packaged catalog. Sizes are download estimates; real speed depends on your model, drivers and GPU and has not been measured for every tier. ${esc(p.images.note)}</div>
  </section>`;
}

function updateNotice() {
  const u = S.state.updates;
  if (S.state.preview) return '';
  if (u.available) return `<div class="callout violet"><span>NEXUS ${esc(u.available)} is available. Your adventures are kept when you update.</span><span class="spacer"></span>
    <a class="btn small primary" href="${attr(u.url)}" target="_blank" rel="noreferrer">Get the update</a></div>`;
  if (u.auto === null) return `<div class="callout"><span>Check GitHub once a day for new versions of NEXUS? Your stories are never sent.</span><span class="spacer"></span>
    <button class="btn small" type="button" data-act="updates_off">No thanks</button><button class="btn small primary" type="button" data-act="updates_on">Yes, check</button></div>`;
  return '';
}

function updateStatus() {
  const u = S.state.updates;
  if (S.updateChecking) return 'Checking for updates…';
  if (u.available) return `Update available: ${u.available}`;
  if (!u.auto) return 'Update checks are off';
  return u.checked ? 'No newer version found' : 'Not checked yet';
}

// ----- views ------------------------------------------------------------------
function viewHome() {
  const st = S.state;
  const b = st.build;
  const cards = st.components;
  const ready = cards.filter((c) => c.state === 'Ready').length;
  const sess = st.session;
  const lastPlay = st.history.find((h) => h.action === 'play');
  const failed = sess === 'idle' && lastPlay && lastPlay.state === 'failed';
  let label = 'Play', cls = '', note = st.can_play ? 'Reuses your local narrator when one is available. Nothing downloads without asking.' : st.play_blocker;
  if (sess === 'starting') { label = 'Starting…'; note = (st.operation && st.operation.label) || 'Starting local services…'; }
  if (sess === 'running') { label = 'Running'; cls = 'running'; note = 'The reader is open. Closing the reader stops local services; closing this launcher stops NEXUS too.'; }
  if (sess === 'stopping') { label = 'Stopping…'; note = 'Saving and stopping local services…'; }
  if (failed && st.can_play) label = 'Retry Play';
  const hw = st.hardware;
  const hwBody = !hw ? '<p class="muted">Detecting hardware without starting anything…</p>' : !hw.detected ? '<p class="muted">Hardware could not be detected on this PC. You can still choose a profile manually.</p>' : `
    <dl class="hw-list">
      <dt>Graphics</dt><dd>${esc(hw.gpu || 'GPU not confirmed')}${hw.gpu_vendor && hw.gpu_vendor !== 'Unknown' ? ` <small>· ${esc(hw.gpu_vendor)}</small>` : ''}</dd>
      <dt>Dedicated VRAM</dt><dd>${fmtGiB(hw.vram_bytes)}</dd>
      <dt>Memory</dt><dd>${fmtGiB(hw.ram_bytes)} <small>· ${fmtGiB(hw.ram_available_bytes)} available</small></dd>
      <dt>Processor</dt><dd>${esc(hw.cpu_arch || 'Unknown')}${hw.cpu_logical ? ` · ${hw.cpu_logical} logical cores` : ''}${hw.cpu_feature ? ` <small>· ${esc(hw.cpu_feature)}</small>` : ''}</dd>
      <dt>Backend</dt><dd>${esc(hw.backend_label)}</dd>
      <dt>Free disk</dt><dd>${fmtBytes(hw.disk_free_bytes)} <small>on the data drive</small></dd>
    </dl>`;
  const op = st.operation;
  const mini = op && op.state === 'running' && op.action !== 'recheck' ? `
    <div class="card mini-op">
      <div class="card-icon">${icon(op.component || 'runtime')}</div>
      <div class="grow"><b>${esc(op.title)}</b><p class="op-label">${esc(op.label)}</p>${progressBar(op)}</div>
      <button class="btn small" type="button" data-nav="downloads">Details</button>
      ${op.cancellable ? '<button class="btn small" type="button" data-cancel>Cancel</button>' : ''}
    </div>` : '';
  return `
  <section class="hero">
    <div class="hero-grid">
      <div>
        <div class="eyebrow">Local-first AI interactive fiction</div>
        <h1>NEXUS <em>Dungeon</em></h1>
        <p class="tag">Your stories, narrator and memory run locally on this PC.</p>
        <div class="hero-meta">
          <span class="chip">Version <b>${esc(b.version || '—')}</b></span>
          <span class="chip">Build <span class="mono">${esc(b.build_id || 'dev')}</span></span>
          <span class="chip"><b>${ready}</b> of ${cards.length} components ready</span>
        </div>
      </div>
      <div class="play-wrap">
        <button class="play ${cls}" type="button" data-act="play"${dis(!st.can_play)}>
          <svg viewBox="0 0 24 24" aria-hidden="true">${sess === 'running' ? '<path d="M5 12.5 10 17 19 7" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>' : '<path d="M7 4.5v15a1 1 0 0 0 1.5.86l12.4-7.5a1 1 0 0 0 0-1.72L8.5 3.64A1 1 0 0 0 7 4.5z"/>'}</svg>
          ${esc(label)}
        </button>
        ${sess === 'running' ? '<div class="row"><button class="btn small" type="button" data-act="show_reader">Show reader</button><button class="btn small danger" type="button" data-act="stop_session">Stop NEXUS</button></div>' : ''}
        <div class="play-note ${!st.can_play && sess === 'idle' && st.checked ? 'bad' : ''}">${esc(note)}</div>
      </div>
    </div>
  </section>
  ${st.notice ? `<div class="callout ${attr(st.notice.tone)}">${esc(st.notice.text)}</div>` : ''}
  ${updateNotice()}
  ${mini}
  ${setupOffer()}
  <div class="strip">${cards.map((c) => `
    <button class="strip-item" type="button" data-nav="components" title="${attr(c.summary)}">
      <span class="dot ${attr(c.tone)}"></span><span><span class="name">${esc(c.title)}</span><br><span class="state">${esc(c.state)}</span></span>
    </button>`).join('')}</div>
  <div class="home-grid">
    <section class="card">
      <div class="card-head"><div class="card-icon">${icon('app')}</div><h3>This PC</h3><span class="spacer"></span><button class="btn small ghost" type="button" data-act="recheck"${dis(busy())}>Recheck</button></div>
      ${hwBody}
    </section>
    <section class="card">
      <div class="card-head"><div class="card-icon">${icon('narrator')}</div><h3>Hardware profile</h3></div>
      ${profileControl()}
      <div class="suggest">${st.profile.suggested_label ? `Suggested for this PC: <b>${esc(st.profile.suggested_label)}</b>` : 'No tier confirmed for this PC — recheck hardware or reuse a local model.'}</div>
      ${tierLine()}
      <div class="field"><label for="setup-gpu">Recommended setup illustration package</label>
        <select class="input" id="setup-gpu"${dis(busy() || st.preview || sess !== 'idle' || hw?.cpu_arch !== 'amd64')}>
          ${Object.entries(setupGpuLabels).map(([key, name]) => `<option value="${key}"${st.recommended_image_gpu === key ? ' selected' : ''}>${name}</option>`).join('')}
        </select><span class="detail">This choice does not change Ollama's detected backend.</span></div>
    </section>
  </div>
  ${guidance()}`;
}

function componentCard(c) {
  const op = S.state.operation;
  const live = op && op.state === 'running' && c.state.match(/Downloading|Verifying|Working/);
  const last = c.last && c.last.state !== 'Working' ? c.last : null;
  return `<article class="card" id="card-${attr(c.key)}">
    <div class="card-head">
      <div class="card-icon">${icon(c.key)}</div>
      <div><h3>${esc(c.title)}</h3>${c.optional ? '<span class="tag-optional">Optional</span>' : ''}</div>
      <span class="spacer"></span>${badge(c.state, c.tone)}
    </div>
    <p class="summary">${esc(c.summary)}</p>
    <p class="detail">${esc(c.detail)}</p>
    ${live ? `<div class="field"><span class="muted">${esc(op.label)}</span>${progressBar(op)}</div>` : ''}
    ${last ? `<div class="callout ${last.state === 'Failed' ? 'bad' : last.state === 'Completed' ? 'good' : ''}" >${esc(last.state)}: ${esc(last.message)}</div>` : ''}
    <div class="actions">${c.actions.map((a) => `<button class="btn small ${a.kind === 'primary' ? 'primary' : ''}" type="button" data-act="${attr(a.id)}" data-component="${attr(c.key)}"${dis(busy() && !a.id.startsWith('view_') && a.id !== 'repair_info')}>${esc(a.label)}</button>`).join('')}</div>
    <details class="tech" data-key="tech-${attr(c.key)}"><summary>Technical details</summary>
      <dl class="kv">
        <dt>Reported status</dt><dd>${esc(c.raw_state)}</dd>
        ${c.location ? `<dt>Location</dt><dd class="mono">${esc(c.location)}</dd>` : ''}
        ${c.size !== null && c.size !== undefined ? `<dt>Size</dt><dd>${fmtBytes(c.size)} <span class="muted">(${fmtNum(c.size)} bytes; payload estimate or reported size)</span></dd>` : ''}
        ${c.last && c.last.technical ? `<dt>Last error</dt><dd class="mono">${esc(c.last.technical)}</dd>` : ''}
      </dl>
    </details>
  </article>`;
}

function viewComponents() {
  return `<div class="view-head"><div><div class="eyebrow">Setup</div><h1>Components</h1>
    <p>Read-only checks of what NEXUS needs. Recheck never downloads, starts providers or edits stories.</p></div>
    <button class="btn" type="button" data-act="recheck"${dis(busy())}>Recheck all</button></div>
    <div class="grid-2">${S.state.components.map(componentCard).join('')}</div>`;
}

function viewDownloads() {
  const op = S.state.operation;
  const active = op && op.state === 'running';
  const bundle = active && op.action === 'recommended_install';
  const panel = active ? `
    <section class="card op-panel">
      <div class="op-title"><div class="card-icon">${icon(op.component || 'runtime')}</div><h3>${esc(op.title)}</h3><span class="spacer"></span>
        ${badge(op.cancelling ? 'Cancelling' : op.phase === 'downloading' ? 'Downloading' : op.phase === 'verifying' ? 'Verifying' : 'Working', 'active')}</div>
      <p class="op-label">${esc(op.label)}</p>
      ${bundle ? '' : `${progressBar(op, true)}
      <div class="stats">
        <div class="stat"><span>Progress</span><b>${op.fraction === null || op.fraction === undefined ? '—' : `${(op.fraction * 100).toFixed(1)}%`}</b></div>
        <div class="stat"><span>Downloaded</span><b>${op.bytes_done === null ? '—' : `${fmtBytes(op.bytes_done)} / ${fmtBytes(op.bytes_total)}`}</b></div>
        <div class="stat"><span>Speed</span><b>${fmtSpeed(op.speed)}</b></div>
        <div class="stat"><span>Time left</span><b>${fmtEta(op.eta)}</b></div>
      </div>
      ${op.bytes_estimated ? '<p class="estimate">Byte counts are estimated from the reported progress.</p>' : ''}`}
      <div class="row"><span class="spacer"></span><button class="btn" type="button" data-cancel${dis(!op.cancellable)}>${op.cancelling ? 'Cancelling…' : 'Cancel'}</button></div>
    </section>` : `<div class="empty"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v11m0 0-4.5-4.5M12 14l4.5-4.5M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/></svg><b>No download or setup is running</b><span>Downloads started here resume from saved partial files where the host supports it.</span></div>`;
  const hist = S.state.history.filter((h) => h.action !== 'recheck');
  return `<div class="view-head"><div><div class="eyebrow">Activity</div><h1>Downloads</h1>
    <p>Progress for setup, downloads and verification. One operation runs at a time; Cancel keeps resumable partial files.</p></div></div>
    ${panel}
    ${setupResults()}
    <h2 class="section">Recent activity</h2>
    ${hist.length ? `<div class="history">${hist.map((h) => `
      <div class="history-item">${badge({ completed: 'Completed', failed: 'Failed', cancelled: 'Cancelled' }[h.state] || h.state, h.state === 'completed' ? 'good' : h.state === 'failed' ? 'bad' : 'muted')}
        <div><b>${esc(h.title)}</b><p>${esc(h.message)}</p>${h.technical ? `<details class="tech" data-key="hist-${attr(h.id)}"><summary>Technical details</summary><pre class="tech-pre">${esc(h.technical)}</pre></details>` : ''}</div>
        <span class="when">${fmtTime(h.finished)}</span></div>`).join('')}</div>` : '<div class="empty">Nothing yet this session.</div>'}`;
}

function viewModels() {
  const m = S.models;
  const imgs = S.images;
  const lock = busy() || S.state.preview;
  let table = '<div class="empty">Checking the local model service without starting it…</div>';
  if (m && m.error) table = `<div class="callout bad">${esc(m.error)}</div>`;
  else if (m) {
    table = m.rows.length ? `<table class="table"><thead><tr><th>Narrator</th><th class="num">Size</th><th>Status</th><th></th></tr></thead><tbody>${m.rows.map((r) => `
      <tr><td><div class="model-name">${esc(r.label)}</div><div class="model-id">${esc(r.id)}</div>
        <div class="pills">${r.default ? '<span class="pill violet">Default for new adventures</span>' : ''}${r.recommended ? '<span class="pill good">Recommended</span>' : ''}${r.is_orion_alias ? '<span class="pill">NEXUS text-only alias</span>' : ''}${r.catalog && !r.installed ? '<span class="pill">Catalog</span>' : ''}</div>
        ${r.can_download ? `<div class="row model-setup">
          <button class="btn small primary" type="button" data-act="models_download" data-revision="${attr(m.catalog_revision)}" data-context="${attr(r.context)}" data-suggestion="${attr(r.suggested_context)}" data-label="${attr(r.label)}" data-name="${attr(r.id)}" data-size="${attr(r.size || '')}"${dis(lock)}>${S.state.session === 'idle' ? 'Install &amp; optimize' : 'Download'}</button>
          </div>` : ''}
        ${r.can_remove ? `<div class="row model-setup">
          <button class="btn small" type="button" data-act="models_context" data-name="${attr(r.id)}"${dis(lock)}>Context · ${fmtNum(r.context)} tokens</button>
          <button class="btn small ghost danger" type="button" data-act="models_remove" data-name="${attr(r.id)}" data-default="${r.default}"${dis(lock)}>Uninstall…</button></div>` : ''}</td>
        <td class="num">${r.size ? fmtBytes(r.size) : '—'}</td>
        <td>${badge(r.status, r.installed ? 'good' : r.incomplete ? 'bad' : 'muted')}</td>
        <td><div class="row-actions">
          ${r.can_default && !r.default ? `<button class="btn small primary" type="button" data-act="models_default" data-name="${attr(r.id)}"${dis(lock)}>Use for new adventures</button>` : ''}
          ${r.can_configure_orion ? `<button class="btn small" type="button" data-act="models_configure_orion" data-name="${attr(r.id)}"${dis(lock)}>Configure Orion…</button>` : ''}
          ${r.can_details ? `<button class="btn small ghost" type="button" data-act="models_details" data-name="${attr(r.id)}"${dis(busy())}>Details</button>` : ''}
        </div></td></tr>`).join('')}</tbody></table>` : '<div class="empty">No narrator is listed and the catalog offers none for this profile. Import a local GGUF or choose an existing Ollama server.</div>';
  }
  const src = (m && m.source) || { mode: 'automatic', address: '', folder: '' };
  const imgRows = !imgs ? '<div class="empty">Looking for existing ComfyUI folders…</div>' : imgs.error ? `<div class="callout bad">${esc(imgs.error)}</div>` :
    imgs.rows.length ? `<table class="table"><tbody>${imgs.rows.map((r) => `<tr><td><div class="model-name mono">${esc(r.folder)}</div>
      <div class="pills">${r.ready ? '<span class="pill good">Model files found</span>' : r.portable ? '<span class="pill warn">Needs models</span>' : '<span class="pill warn">Incomplete</span>'}${r.gguf_node ? '' : '<span class="pill warn">Needs GGUF node</span>'}</div></td></tr>`).join('')}</tbody></table>`
      : '<div class="empty">No existing ComfyUI found. Install it here, or complete one from local files.</div>';
  return `<div class="view-head"><div><div class="eyebrow">Library</div><h1>Models</h1>
    <p>Choose a narrator for this PC. Choose the memory window once per narrator. Changes apply on the next Play.</p></div>
    <div class="row"><button class="btn" type="button" data-act="models_refresh">Refresh</button>
    <button class="btn primary" type="button" data-act="models_import"${dis(lock)}>Import GGUF…</button></div></div>
    ${m ? `<p class="muted mono">${esc(m.location)}</p>` : ''}${m && m.note ? `<div class="callout">${esc(m.note)}</div>` : ''}
    ${m && !m.error ? `<div class="catalog-check row">
      <label><input type="checkbox" id="catalog-auto"${m.catalog_auto ? ' checked' : ''}${dis(lock || S.catalogChecking)}> Check GitHub daily for narrator suggestions</label>
      <span class="muted">${S.catalogChecking ? 'Checking…' : m.catalog_checked ? 'Last checked ' + esc(new Date(m.catalog_checked * 1000).toLocaleDateString()) : 'Bundled list'} · No automatic installs</span>
    </div>` : ''}
    <section class="card">${table}</section>
    <h2 class="section">Model source</h2>
    <section class="card">
      <div class="source-options" role="radiogroup" aria-label="Model source">
        <label class="source-option"><input type="radio" name="src" value="automatic"${src.mode === 'automatic' ? ' checked' : ''}><span><b>Automatic</b><span>Reuse a running Ollama or its normal folder.</span></span></label>
        <label class="source-option"><input type="radio" name="src" value="folder"${src.mode === 'folder' ? ' checked' : ''}><span><b>Model folder</b><span>NEXUS starts Ollama with this folder.</span></span></label>
        <label class="source-option"><input type="radio" name="src" value="server"${src.mode === 'server' ? ' checked' : ''}><span><b>Existing Ollama server</b><span>A local address such as 127.0.0.1:11434.</span></span></label>
      </div>
      <div class="field"><label for="src-folder">Model folder</label><div class="row"><input class="input mono" id="src-folder" value="${attr(src.folder)}" placeholder="Choose a folder…" spellcheck="false"><button class="btn" type="button" data-act="pick_source_folder">Browse…</button></div></div>
      <div class="field"><label for="src-address">Ollama address</label><input class="input mono" id="src-address" value="${attr(src.address || 'http://127.0.0.1:11434')}" spellcheck="false"></div>
      <div class="row"><span class="muted">Existing model files are never moved. Changes apply now, or on next launch while NEXUS is running.</span><span class="spacer"></span><button class="btn primary" type="button" data-act="models_source"${dis(busy())}>Apply source</button></div>
    </section>
    <h2 class="section">Illustration models (ComfyUI)</h2>
    <section class="card">
      <p class="muted">Choose a folder. NEXUS uses an existing portable setup or installs the missing components after you review the download. Illustrations are optional.</p>
      ${imgRows}
      <div class="actions"><button class="btn primary" type="button" data-act="images_install"${dis(lock)}>Set up ComfyUI…</button>
        <button class="btn" type="button" data-act="images_install_local"${dis(lock)}>Install from files…</button>
        <button class="btn" type="button" data-act="images_test"${dis(lock || !(imgs && imgs.running))}>Test image</button>
        <button class="btn ghost" type="button" data-act="images_refresh">Rescan</button></div>
    </section>`;
}

function viewStorage() {
  const s = S.storage;
  const rows = !s ? '<div class="empty">Reading folder locations…</div>' : s.error ? `<div class="callout bad">${esc(s.error)}</div>` : s.rows.map((r) => {
    const used = r.disk ? (r.disk.total - r.disk.free) / r.disk.total * 100 : null;
    return `<section class="card store">
      <div><h3>${esc(r.title)}</h3><span class="muted">${esc(r.about)}</span></div>
      <button class="btn small" type="button" data-act="open_path" data-key="${attr(r.key)}"${dis(!r.can_open)}>${r.can_open ? 'Open folder' : r.exists === false ? 'Not created yet' : 'Open folder'}</button>
      <div class="path mono">${esc(r.path)}</div>
      ${r.disk ? `<div class="disk"><span>${fmtBytes(r.disk.free)} free of ${fmtBytes(r.disk.total)}</span><div class="progress"><i data-w="${used.toFixed(1)}"></i></div></div>` : ''}
    </section>`;
  }).join('');
  return `<div class="view-head"><div><div class="eyebrow">Files</div><h1>Storage</h1>
    <p>Where NEXUS keeps your data and model files, and the free space on each drive.</p></div>
    <button class="btn" type="button" data-act="storage_refresh">Refresh</button></div>
    <div class="grid-2">${rows}</div>`;
}

function viewRepair() {
  const st = S.state;
  const item = (title, text, action, label, extra = '', disabled = false) => `<section class="card">
    <h3>${esc(title)}</h3><p class="detail">${esc(text)}</p>
    <div class="actions"><button class="btn small" type="button" data-act="${attr(action)}"${extra}${dis(disabled)}>${esc(label)}</button></div></section>`;
  const lock = busy() || st.preview;
  return `<div class="view-head"><div><div class="eyebrow">Recovery</div><h1>Repair &amp; recovery</h1>
    <p>Fix a broken setup without losing adventures. Local-file options never download anything.</p></div></div>
    ${st.session === 'running' ? `<div class="callout violet">NEXUS is running. <span class="spacer"></span><button class="btn small danger" type="button" data-act="stop_session">Stop NEXUS</button></div>` : ''}
    <div class="grid-2">
      ${item('Recheck everything', 'Read-only checks of hardware and every component.', 'recheck', 'Recheck', '', busy())}
      ${item('Verify managed Ollama', 'Compare the NEXUS-managed Ollama files with their installation receipt. Does not start Ollama.', 'runtime_verify', 'Verify', '', busy())}
      ${item('Install Ollama from a ZIP', 'Use the official pinned Ollama ZIP you already downloaded. Verified before install.', 'runtime_zip', 'Choose ZIP…', '', lock || st.session === 'running')}
      ${item('Install the voice from files', 'Use the official Kokoro archive and eSpeak NG installer from a local folder.', 'voice_local', 'Choose folder…', '', lock)}
      ${item('Complete ComfyUI from files', 'Install only missing, pinned ComfyUI components from a local folder.', 'images_install_local', 'Choose folders…', '', lock)}
      ${item('Repair the application or WebView2', 'Use your NEXUS Setup to repair program files. Your adventures stay in place.', 'repair_info', 'Show steps')}
      ${item('Open the log folder', 'Startup and setup logs for troubleshooting.', 'open_path', 'Open logs', ' data-key="logs"')}
      ${item('Copy diagnostics', 'A redacted summary without paths, model names or raw errors.', 'copy_diagnostics', 'Copy redacted diagnostics')}
    </div>`;
}

function viewSettings() {
  const st = S.state;
  const lock = busy() || st.session !== 'idle';
  return `<div class="view-head"><div><div class="eyebrow">Advanced</div><h1>Advanced settings</h1>
    <p>Setup guidance and launcher options. These never change saved stories or their context.</p></div></div>
    <div class="grid-2">
      <section class="card"><h3>Hardware profile</h3><p class="detail">Guides fresh setup only. Profiles never overwrite adventure settings.</p><div class="field">${profileControl()}</div></section>
      <section class="card"><h3>Starter narrator for a fresh setup</h3><p class="detail">Used by Play only when no local narrator is available. Installed models are always reused first.</p>
        <div class="field"><select class="input" id="starter"${dis(lock || !st.starter.choices.length)}>${st.starter.choices.map((c) => `<option value="${attr(c.label)}"${c.label === st.starter.selected ? ' selected' : ''}>${esc(c.label)} — ~${fmtBytes(c.bytes)}${c.recommended ? ' (recommended)' : ''}</option>`).join('') || '<option>No starter offered for this profile</option>'}</select></div></section>
      <section class="card"><h3>Model source</h3><p class="detail">Choose an existing Ollama server or folder.</p><div class="actions"><button class="btn small" type="button" data-nav="models">Open Models</button></div></section>
      <section class="card"><h3>Updates</h3><p class="detail">${esc(updateStatus())}${st.updates.auto && st.updates.checked ? ` · Last checked ${esc(new Date(st.updates.checked * 1000).toLocaleDateString())}` : ''}</p>
        <label><input type="checkbox" id="update-auto"${st.updates.auto ? ' checked' : ''}${dis(S.updateChecking || st.preview)}> Check GitHub daily for new versions</label>
        <p class="detail">NEXUS only tells you. It never downloads or installs an update by itself.</p>
        <div class="actions"><button class="btn small" type="button" data-act="updates_check"${dis(!st.updates.auto || S.updateChecking || st.preview)}>Check now</button><a class="btn small" href="${attr(st.updates.url)}" target="_blank" rel="noreferrer">Open releases page</a></div></section>
      <section class="card"><h3>Classic launcher</h3><p class="detail">The previous launcher is still available: start NEXUS with <span class="mono nowrap">--classic-launcher</span>. It opens automatically if WebView2 is missing.</p></section>
      <section class="card"><h3>Privacy</h3><p class="detail">This launcher talks to services on 127.0.0.1. It contacts GitHub for new versions or narrator suggestions only if you turn those checks on. Downloads you start go to their pinned official sources.</p></section>
    </div>`;
}

function viewDiagnostics() {
  const d = S.diag;
  const body = !d ? '<div class="empty">Collecting diagnostics…</div>' : d.error ? `<div class="callout bad">${esc(d.error)}</div>` : `
    <section class="card"><div class="diag-list">${d.friendly.map((f) => `<div class="diag-row"><b>${esc(f.title)}</b>${badge(f.state, f.tone)}<span class="muted">${esc(f.summary)}</span></div>`).join('')}</div></section>
    <h2 class="section">Redacted summary</h2>
    <section class="card"><p class="detail">Safe to share: no folder paths, model names, logs or raw error text.</p><pre class="tech-pre" id="redacted">${esc(d.redacted)}</pre>
      <div class="actions"><button class="btn primary" type="button" data-act="copy_diagnostics">Copy redacted diagnostics</button></div>
      <details class="tech" data-key="diag-tech"><summary>Technical details (may include local paths — do not share publicly)</summary><pre class="tech-pre">${esc(d.technical)}</pre></details>
    </section>`;
  return `<div class="view-head"><div><div class="eyebrow">Support</div><h1>Diagnostics</h1>
    <p>Friendly explanations first. Every check here is read-only.</p></div>
    <button class="btn" type="button" data-act="diag_refresh">Refresh</button></div>${body}`;
}

// Optional local preview. No story access, stored reports, or background metrics.
const report = { hardware: true, narrator: '', seconds: '' };

function reportText() {
  const hw = S.state.hardware;
  const lines = ['NEXUS Dungeon · ' + (S.state.build.version || 'Development build')];
  if (report.hardware && hw?.detected) {
    if (hw.cpu_arch) lines.push('CPU: ' + hw.cpu_arch + (hw.cpu_logical ? ' · ' + hw.cpu_logical + ' logical cores' : ''));
    if (hw.gpu) lines.push('GPU: ' + hw.gpu + (hw.vram_bytes ? ' · ' + fmtGiB(hw.vram_bytes) + ' VRAM' : ''));
    if (hw.ram_bytes) lines.push('RAM: ' + fmtGiB(hw.ram_bytes));
  }
  const row = S.models?.rows?.find(r => r.installed && r.id === report.narrator);
  if (row) {
    lines.push('Narrator: ' + row.label);
    if (row.context) lines.push('Model context setting: ' + fmtNum(row.context) + ' tokens');
  }
  if (Number.isFinite(Number(report.seconds)) && Number(report.seconds) > 0)
    lines.push('Approximate reply time (player estimate): ' + Number(report.seconds) + ' s');
  return lines.join('\n');
}

function viewFeedback() {
  const projectLink = S.state.updates.url.replace(/\/releases\/?$/, '');
  const link = (suffix, text, primary = '') =>
    `<a class="btn ${primary}" href="${attr(projectLink + suffix)}" target="_blank" rel="noopener noreferrer">${text}</a>`;
  const rows = S.models?.rows?.filter(r => r.installed) || [];
  return `<div class="view-head"><div><div class="eyebrow">Community</div><h1>Help improve NEXUS</h1>
    <p>What did you try, and what happened? One example helps. Keep your story private.</p></div></div>
    <div class="grid-2">
      <section class="card"><h3>Tell us about a problem</h3>
        <p class="detail">Include what you expected and the steps that led to the issue. Leave out logs and personal details.</p>
        <div class="actions">${link('/issues/new?template=bug-report.yml', 'Report a bug', 'primary')}
          ${link('/issues/new?template=feature-request.yml', 'Suggest a feature')}</div></section>
      <section class="card"><h3>Meet other players</h3>
        <p class="detail">Compare model speeds, ask for help or star the project on GitHub. Each link opens in your browser.</p>
        <div class="actions">${link('/discussions/13', 'Share your experience', 'primary')}
          ${link('/discussions', 'Join discussions')}${link('', 'Star on GitHub')}</div></section>
    </div>
    <h2 class="section">Optional setup report</h2>
    <section class="card"><p class="detail">Review the text here. Nothing is sent. Copy and paste it only if you want to share it.</p>
      <div class="grid-2 feedback-grid">
        <div>
          <label><input type="checkbox" id="report-hw"${report.hardware ? ' checked' : ''}> Include PC hardware</label>
          <div class="field"><label for="report-model">Narrator used</label>
            <select class="input" id="report-model"><option value="">Leave out the model</option>
              ${rows.map(r => `<option value="${attr(r.id)}"${r.id === report.narrator ? ' selected' : ''}>${esc(r.label)}</option>`).join('')}
            </select>${S.models?.error ? '<small>Installed narrators could not be listed.</small>' : ''}</div>
          <div class="field"><label for="report-seconds">Rough time for one reply in seconds</label>
            <input class="input" type="number" id="report-seconds" min="0" step="any" placeholder="Optional" value="${attr(report.seconds)}"></div>
        </div>
        <div><pre class="tech-pre" id="report-preview">${esc(reportText())}</pre>
          <div class="actions"><button type="button" class="btn primary" data-act="copy_report">Copy report</button></div>
        </div>
      </div></section>`;
}

document.addEventListener('input', (ev) => {
  const el = ev.target;
  if (el.id === 'report-hw') report.hardware = el.checked;
  else if (el.id === 'report-model') report.narrator = el.value;
  else if (el.id === 'report-seconds') report.seconds = el.value;
  else return;
  $('#report-preview').textContent = reportText();
});

const RENDER = { feedback: viewFeedback, home: viewHome, components: viewComponents, downloads: viewDownloads, models: viewModels,
  storage: viewStorage, repair: viewRepair, settings: viewSettings, diagnostics: viewDiagnostics };

// ----- render loop --------------------------------------------------------------
function render(force = false) {
  const st = S.state;
  if (!st) return;
  const extra = { models: S.models, images: S.images, storage: S.storage, diagnostics: S.diag, feedback: S.models }[S.view];
  const sig = JSON.stringify([S.view, st, S.view === 'models' ? [S.models, S.images] : extra]);
  if (!force && sig === S.sig) return;
  const view = $('#view');
  const active = document.activeElement;
  if (!force && active && view.contains(active) && /INPUT|SELECT|TEXTAREA/.test(active.tagName)) return; // Do not disturb typing.
  S.sig = sig;
  $('#build-version').textContent = st.build.version || '—';
  $('#build-id').textContent = st.build.build_id || 'dev';
  $('#updates-line').textContent = updateStatus();
  $('#preview-banner').hidden = !st.preview;
  $('#badge-downloads').hidden = !running() || st.operation.action === 'recheck';
  $('#badge-components').hidden = !st.components.some((c) => c.tone === 'bad');
  for (const b of document.querySelectorAll('.nav-item')) b.setAttribute('aria-current', b.dataset.view === S.view ? 'page' : 'false');
  const open = new Set([...view.querySelectorAll('details[open][data-key]')].map((d) => d.dataset.key));
  const scroll = view.scrollTop;
  view.innerHTML = RENDER[S.view]();
  for (const d of view.querySelectorAll('details[data-key]')) if (open.has(d.dataset.key)) d.open = true;
  for (const i of view.querySelectorAll('[data-w]')) if (i.dataset.w !== '') i.style.width = `${i.dataset.w}%`;
  view.scrollTop = scroll;
}

async function checkUpdates(params = {}) {
  if (S.updateChecking || S.state.preview) return;
  S.updateChecking = true;
  render(true);
  try { await act('app_update', params); }
  catch (e) { if (Object.keys(params).length) toast(e.message, 'bad'); } // Stay quiet when a daily check fails offline.
  finally { S.updateChecking = false; await refresh(true); }
}

async function checkCatalog(params = {}) {
  if (S.catalogChecking || S.state.preview) return;
  S.catalogChecking = true;
  render(true);
  try {
    const result = await act('catalog_update', params);
    if (result.updated && params.force) toast('Narrator suggestions are up to date.', 'good');
  } catch (e) { toast(e.message, 'bad'); }
  finally {
    S.catalogChecking = false;
    if (S.view === 'models') {
      try { S.models = await get('/api/models'); } catch (e) { toast(e.message, 'bad'); }
      render();
    }
  }
}

async function loadViewData(view = S.view) {
  const load = async (path, key) => { try { S[key] = await get(path); } catch (e) { S[key] = { error: e.message }; } };
  if (view === 'models') await Promise.all([load('/api/models', 'models'), load('/api/images', 'images')]);
  if (view === 'feedback') await load('/api/models', 'models');
  if (view === 'storage') await load('/api/storage', 'storage');
  if (view === 'diagnostics') await load('/api/diagnostics', 'diag');
}

async function refresh(force = false) {
  try {
    const st = await get('/api/state');
    const prev = S.lastOp;
    S.state = st;
    S.err = null;
    const op = st.operation;
    const finished = prev && prev.state === 'running' && op && op.id === prev.id && op.state !== 'running';
    S.lastOp = op;
    if (finished && op.action !== 'recheck') {
      toast(op.message || op.state, op.state === 'completed' ? 'good' : op.state === 'failed' ? 'bad' : '', op.state === 'failed' ? op.technical : '');
    }
    if (finished && !st.busy) await loadViewData();
    else if (finished) setTimeout(() => loadViewData().then(() => render()), 1500);
  } catch (e) {
    if (!S.err) toast('The launcher service is not responding. Close and reopen NEXUS Dungeon.', 'bad', e.message);
    S.err = e;
  }
  render(force);
  if (S.state?.setup_pc && !S.setupShown && !S.modalOpen && !S.err) {
    const button = $('[data-act="recommended_plan"]');
    if (button && !button.disabled) {
      S.setupShown = true;
      button.click();
    }
  }
}

function schedule() {
  clearTimeout(S.pollTimer);
  const fast = S.state && (S.state.busy || S.state.session === 'starting' || S.state.session === 'stopping');
  S.pollTimer = setTimeout(async () => { await refresh(); schedule(); }, fast ? 600 : 2000);
}

function navigate(view) {
  if (!VIEWS.includes(view)) return;
  S.view = view;
  render(true);
  $('#view').scrollTop = 0;
  loadViewData(view).then(() => {
    render(true);
    if (view === 'models' && S.view === view && S.models?.catalog_auto &&
        Date.now() / 1000 - S.models.catalog_checked >= 86400) checkCatalog();
  });
}

// ----- action handlers ------------------------------------------------------------
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* fall back below */ }
  const area = document.createElement('textarea');
  area.value = text; area.setAttribute('readonly', ''); area.className = 'offscreen';
  document.body.append(area); area.select();
  const ok = document.execCommand('copy');
  area.remove();
  return ok;
}

const HANDLERS = {
  async copy_report() {
    // Copy exactly what is visible, even if the background poll just finished.
    const text = $('#report-preview').textContent;
    let ok = false;
    try { ok = await copyText(text); } catch { /* manual copy remains available */ }
    toast(ok ? 'Report copied. Nothing was sent.' : 'Select the report text and copy it manually.', ok ? 'good' : 'warn');
  },
  async play() {
    const st = S.state;
    const rec = st.starter.choices.find((c) => c.label === st.starter.selected);
    const size = rec ? fmtBytes(rec.bytes) : 'the local model files';
    const archive = st.runtime_archive_bytes ? ` (pinned ZIP: ${fmtBytes(st.runtime_archive_bytes)})` : '';
    if (await confirmBox('Start NEXUS', para('NEXUS will reuse a local narrator if available.', `Otherwise setup may download Ollama${archive} and the selected model (up to ${size}). Continue?`), 'Play')) {
      await run('play');
    }
  },
  async set_profile(el) { await run('set_profile', { profile: el.dataset.profile }); },
  async recommended_plan(el) {
    el.disabled = true;
    let plan;
    try { plan = await act('recommended_plan'); }
    catch (e) { toast(e.message, 'bad', e.technical); return; }
    finally { el.disabled = false; }
    const runnable = (r) => ['install', 'verify'].includes(r.mode);
    const gpu = { nvidia: 'NVIDIA CUDA candidate', amd: 'AMD Vulkan candidate (not tested)' }[plan.detected_gpu] || 'No supported GPU detected';
    const reviewBody = () => {
      const narrator = plan.rows.find(r => r.key === 'narrator');
      const picker = narrator?.choices?.length ? `
        <div class="field"><label for="setup-model">Story model for new adventures</label>
          <select class="input" id="setup-model">${narrator.choices.map(c =>
            `<option value="${attr(c.model)}"${c.model === narrator.model ? ' selected' : ''}>${esc(c.label)} · ${fmtBytes(c.bytes)}${c.recommended ? ' (recommended)' : ''}</option>`).join('')}</select>
        </div>${contextPicker(122880, plan.profile === 'ultra' ? 122880 : 65536)}` : '';
      const rows = plan.rows.map((r) => `<div class="setup-row"><div class="row">
        ${r.optional && runnable(r) ? `<label><input type="checkbox" data-setup-option="${attr(r.key)}"${r.default_selected ? ' checked' : ''}> <b>${esc(r.title)}</b></label>` : `<b>${esc(r.title)}</b>`}
        <span class="spacer"></span>${badge(setupLabels[r.mode], setupTone[r.mode] || 'muted')}</div>
        <p class="detail">${esc(r.note)}</p>
        ${r.download_bytes ? `<p class="detail">~${fmtBytes(r.download_bytes)} download · ~${fmtBytes(r.disk_bytes)} free space for this step</p>` : ''}
        ${r.path ? `<p class="detail mono setup-path">${esc(r.path)}</p>` : ''}</div>`).join('');
      const imagePackage = setupGpuLabels[plan.gpu];
      return para(`${plan.profile_label} · ${gpu}.${imagePackage ? ` Illustration package: ${imagePackage}.` : ''}`) +
        picker + rows + '<p class="setup-total" aria-live="polite"></p><p>Sizes are estimates. Existing stories and settings stay unchanged.</p>';
    };
    const runnablePlan = () => plan.rows.some(runnable);
    if (!runnablePlan()) { await info('Recommended setup', reviewBody()); return; }
    const confirmation = confirmBox('Review recommended setup', reviewBody(), 'Install & optimize');
    const form = $('#modal-body');
    const install = $('#modal-actions button.primary');
    let updating = false;
    const chosen = () => new Set([...form.querySelectorAll('[data-setup-option]:checked')].map((field) => field.dataset.setupOption));
    const showTotal = () => {
      const checked = chosen();
      const selected = plan.rows.filter((r) => runnable(r) && (!r.optional || checked.has(r.key)));
      const bytes = selected.reduce((sum, r) => sum + r.download_bytes, 0);
      $('.setup-total', form).textContent = bytes ? `Estimated total download: ${fmtBytes(bytes)}` : 'No download expected.';
      install.disabled = updating || !selected.length;
    };
    const change = async (event) => {
      const picker = event.target;
      if (picker.id !== 'setup-model') return showTotal();
      updating = picker.disabled = install.disabled = true;
      try {
        const next = await act('recommended_plan', { starter_model: picker.value });
        if (!S.modalOpen || !install.isConnected) return;
        const checked = chosen();
        plan = next;
        form.innerHTML = reviewBody();
        for (const field of form.querySelectorAll('[data-setup-option]')) {
          field.checked = checked.has(field.dataset.setupOption);
        }
        $('#setup-model', form).focus();
      } catch (e) {
        picker.value = plan.rows.find(r => r.key === 'narrator').model;
        toast(e.message, 'bad', e.technical);
      } finally {
        updating = picker.disabled = false;
        if (install.isConnected) showTotal();
      }
    };
    form.addEventListener('change', change);
    showTotal();
    const confirmed = await confirmation;
    form.removeEventListener('change', change);
    if (!confirmed) { if (el.isConnected) el.focus(); return; }
    const checked = chosen();
    const options = plan.rows.filter((r) => r.optional && runnable(r));
    const include = options.filter((r) => !r.default_selected && checked.has(r.key)).map((r) => r.key);
    const exclude = options.filter((r) => r.default_selected && !checked.has(r.key)).map((r) => r.key);
    const starter_model = $('#setup-model', form)?.value;
    if (await run('recommended_install', { review: plan.review, starter_model, context: starter_model ? Number($('#story-context', form).value) : undefined, include, exclude })) navigate('downloads');
  },
  async runtime_install() {
    const size = S.state.runtime_archive_bytes;
    if (await confirmBox('Install Ollama', para(`Download the pinned official Ollama release${size ? ` (about ${fmtBytes(size)})` : ''}, verify its SHA-256 and install it for NEXUS.`, 'It is not started until you choose Play. Existing models are not changed.'), 'Install')) await run('runtime_install');
  },
  async runtime_zip() {
    let meta;
    try { meta = await act('runtime_info'); } catch (e) { toast(e.message, 'bad', e.technical); return; }
    if (!await confirmBox('Install Ollama from ZIP', para(`Choose the official Ollama ${meta.release} file ${meta.archive}.`, 'NEXUS verifies and installs it locally without downloading or starting anything. Your existing models and the selected provider address are unchanged.'), 'Choose ZIP…')) return;
    const path = await pick('zip', `Choose the Ollama ${meta.release} (${meta.arch}) ZIP`);
    if (path) await run('runtime_zip', { path });
  },
  async voice_install() {
    const est = S.state.voice_estimate;
    if (!est) { toast('Voice download size is unknown. Recheck components or use the local voice files.', 'bad'); return; }
    if (await confirmBox('Install Elder Storyteller', para(`Estimated remaining download: ${Math.ceil(est[0] / 1e6)} MB. Estimated free space needed: ${Math.ceil(est[1] / 1e6)} MB.`,
      'Setup reuses verified components and resumes saved downloads when the host supports it. A host that does not support resume can require the full archive.',
      'After setup, the voice runs offline on the CPU. No story text is sent online.'), 'Install')) await run('voice_install');
  },
  async voice_local() {
    if (!await confirmBox('Install voice from files', para('Select a folder with the official kokoro-multi-lang-v1_0.tar.bz2 and eSpeak NG 1.52.0 espeak-ng.msi.', 'Only missing components are installed. This option never downloads files.'), 'Choose folder…')) return;
    const folder = await pick('folder', 'Choose the folder containing the voice pack files');
    if (folder) await run('voice_local', { folder });
  },
  async repair_info() { const r = await act('repair_info').catch((e) => toast(e.message, 'bad')); if (r) await info(r.title, para(r.message)); },
  async semantic_plan() {
    let plan;
    try { plan = await act('semantic_plan'); }
    catch (e) { toast(e.message, 'bad', e.technical); return; }
    const step = plan.step;
    const bytes = step.download_bytes;
    const detail = para(step.note, bytes ? `Estimated download: ${fmtBytes(bytes)}. Free space needed: ${fmtBytes(step.disk_bytes)}.` : 'No download expected.');
    if (!['install', 'verify'].includes(step.mode)) { await info('Semantic memory', detail); return; }
    if (await confirmBox('Semantic memory', detail, bytes ? 'Install' : 'Verify')) {
      if (await run('semantic_install', {review: plan.review})) navigate('downloads');
    }
  },
  async semantic_locate() {
    const r = await act('semantic_locate').catch((e) => toast(e.message, 'bad'));
    if (r) await info(r.title, para(r.message) + `<p class="mono">${esc(r.path)}</p><ul>${r.files.map((f) => `<li class="mono">${esc(f)}</li>`).join('')}</ul>`);
  },
  async skip(el) { await run('skip', { component: el.dataset.component }); },
  async unskip(el) { await run('unskip', { component: el.dataset.component }); },
  async retry(el) { await run('retry', { component: el.dataset.component }); },
  async updates_on() { await checkUpdates({ enabled: true }); },
  async updates_off() { await checkUpdates({ enabled: false }); },
  async updates_check() { await checkUpdates({ force: true }); },
  async recheck() { await run('recheck'); },
  async stop_session() { if (await confirmBox('Stop NEXUS', para('Close the reader and stop local services? Your adventures are saved.'), 'Stop', 'primary')) await run('stop_session'); },
  async show_reader() { await run('show_reader'); },
  view_models() { navigate('models'); },
  view_models_source() { navigate('models'); setTimeout(() => { const el = $('#src-address'); if (el) el.scrollIntoView({ block: 'center' }); }, 400); },
  view_images() { navigate('models'); setTimeout(() => { const el = [...document.querySelectorAll('h2.section')].pop(); if (el) el.scrollIntoView(); }, 400); },
  async models_refresh() { if (S.models?.catalog_auto) await checkCatalog({force: true}); S.models = null; S.images = null; render(true); await loadViewData('models'); render(true); },
  async images_refresh() { S.images = null; render(true); await loadViewData('models'); render(true); },
  async storage_refresh() { S.storage = null; render(true); await loadViewData('storage'); render(true); },
  async diag_refresh() { S.diag = null; render(true); await loadViewData('diagnostics'); render(true); },
  async models_context(el) {
    const row = S.models.rows.find(r => r.id === el.dataset.name);
    if (!row) return;
    const ok = await confirmBox('Story context', para(row.label, 'Applies to all adventures using this narrator on the next Play.') +
      contextPicker(row.context, row.suggested_context), 'Save context');
    if (!ok) return;
    const context = Number($('#story-context').value);
    if (await run('models_context', { name: row.id, context })) {
      await loadViewData('models'); render(true);
    }
  },
  async models_download(el) {
    const { name, label, size, context } = el.dataset;
    const optimize = S.state.session === 'idle';
    const archive = S.state.runtime_archive_bytes;
    const runtime = S.models.port_known ? '' : `NEXUS will start Ollama and install it if missing${archive ? ' (up to ' + fmtBytes(archive) + ')' : ''}.`;
    const body = para(`${label} · about ${fmtBytes(Number(size))}`, runtime,
      optimize ? 'Use this narrator for new adventures. Its memory window applies to every story using it.' : '') + (optimize ? contextPicker(Number(context), Number(el.dataset.suggestion)) : '');
    const buttons = [{ label: 'Cancel', value: null, kind: 'ghost' },
      { label: optimize ? 'Download only' : 'Download', value: 'download', kind: optimize ? '' : 'primary' }];
    if (optimize) buttons.push({ label: 'Install & optimize', value: 'optimize', kind: 'primary' });
    const choice = await modal({ title: 'Download narrator', body, buttons });
    if (choice && await run('models_download', { name, revision: Number(el.dataset.revision), optimize: choice === 'optimize', context: choice === 'optimize' ? Number($('#story-context').value) : undefined })) navigate('downloads');
  },
  async models_import() {
    const path = await pick('gguf', 'Choose a local narrator GGUF');
    if (!path) return;
    const alias = await modal({ title: 'Name the imported narrator', body: `${para('Enter a new lowercase model name, such as my-narrator. Existing names are rejected.')}<input class="input mono" id="alias-input" spellcheck="false" placeholder="my-narrator">`,
      buttons: [{ label: 'Cancel', value: null, kind: 'ghost' }, { label: 'Continue', value: 'input', kind: 'primary' }] });
    if (!alias) return;
    const file = path.split(/[\\/]/).pop();
    if (await confirmBox('Import GGUF', para(`Import ${file} as ${alias} in the active local Ollama?`, 'Ollama copies the weights into its model folder only if it does not already have the same file. The original stays where it is. This may start an installed local Ollama server, but does not download or run a model or change story settings.'), 'Import')) {
      await run('models_import', { path, alias });
    }
  },
  async models_configure_orion(el) {
    const alias = (S.models && S.models.orion_alias) || 'the NEXUS Orion alias';
    if (await confirmBox('Configure Orion 26B', para(`Create ${alias} in the active local Ollama?`, 'This is the NEXUS text-only configuration for the same Orion weights, not a fine-tune. It leaves the source model and all story settings unchanged. Nothing is downloaded.'), 'Configure')) {
      await run('models_configure_orion', { name: el.dataset.name });
    }
  },
  async models_default(el) {
    const name = el.dataset.name;
    const keep = await modal({ title: 'Use for new adventures', body: para(`Use ${name} for new adventures?`, 'Keep: existing adventures keep the narrator they use now.', 'Switch: existing adventures that follow the default switch too.'),
      buttons: [{ label: 'Cancel', value: null, kind: 'ghost' }, { label: 'Switch existing too', value: 'switch' }, { label: 'Keep existing', value: 'keep', kind: 'primary' }] });
    if (keep) await run('models_default', { name, keep_existing: keep === 'keep' });
  },
  async models_remove(el) {
    const name = el.dataset.name;
    const isDefault = el.dataset.default === 'true';
    if (await confirmBox('Uninstall narrator?', para(`Remove ${name} from this Ollama library? Other apps using it will also lose access.`,
      isDefault ? 'This is your default narrator. NEXUS will use another available narrator if possible.' : 'Adventures using it will fall back to another available narrator.',
      'Your stories and original imported files stay intact. If this is your last narrator, install another before playing. This may start Ollama.'), 'Uninstall', 'danger')) {
      await run('models_remove', { name, confirm_default: isDefault });
    }
  },
  async models_details(el) {
    let r;
    try { r = await act('models_details', { name: el.dataset.name }); } catch (e) { toast(e.message, 'bad', e.technical); return; }
    if (!r.details) { await info('Model details', para(r.message)); return; }
    const d = r.details;
    const rows = [['Identifier', d.model], ['Architecture', d.architecture], ['Quantization', d.quantization], ['Capabilities', (d.capabilities || []).join(', ')],
      ['Weight layer', d.weight_digest], ['Renderer', d.renderer],
      ['Template source', d.template_source], ['Template SHA-256', d.template_sha256], ['Special token IDs', Object.entries(d.special_tokens || {}).map(([k, v]) => `${k}=${v}`).join(', ')],
      ['Provider system instruction', d.system_instruction ? 'present' : 'none reported']];
    await info('Advanced model details', `${d.note ? para(d.note) : ''}<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd class="mono">${esc(v || 'Not reported')}</dd>`).join('')}</dl>
      <details class="tech"><summary>Provider defaults (stories keep their overrides)</summary><pre class="tech-pre">${esc(d.parameters || 'Not reported')}</pre></details>`);
  },
  async pick_source_folder() {
    const folder = await pick('folder', 'Choose where NEXUS keeps narrator models', $('#src-folder').value);
    if (folder) { $('#src-folder').value = folder; const radio = $('input[name=src][value=folder]'); if (radio) radio.checked = true; }
  },
  async models_source() {
    const mode = ($('input[name=src]:checked') || {}).value || 'automatic';
    const params = { mode };
    if (mode === 'folder') params.folder = $('#src-folder').value.trim();
    if (mode === 'server') params.address = $('#src-address').value.trim();
    document.activeElement && document.activeElement.blur();
    await run('models_source', params);
    S.models = null; await loadViewData('models'); render(true);
  },
  async images_install() {
    const suggested = S.images?.rows?.[0]?.folder;
    const folder = await pick('folder', 'Choose a folder for ComfyUI', suggested);
    if (!folder) return;
    let plan;
    try { plan = await act('images_plan', { folder }); } catch (e) { await info('Illustrations', para(e.message)); return; }
    if (plan.mode === 'reuse') {
      await run('images_install', { target: plan.target, mode: 'reuse' });
      return;
    }
    const amd = plan.amd ? 'AMD GPUs use the official ComfyUI AMD (ROCm) build. NEXUS has not been tested on AMD hardware yet.' : '';
    if (await confirmBox('Install ComfyUI', para(`Install into ${plan.target}?`, `Downloads: about ${fmtBytes(plan.download_bytes)} (keep ${fmtBytes(plan.free_bytes)} free). Downloads are checked and resume if interrupted.`, amd), 'Install')) {
      await run('images_install', { target: plan.target, mode: 'download' });
    }
  },
  async images_install_local() {
    const folder = await pick('folder', 'Choose the ComfyUI destination (existing portable or empty folder)');
    if (!folder) return;
    let plan;
    try { plan = await act('images_plan', { folder, local: true }); } catch (e) { await info('Illustrations', para(e.message)); return; }
    if (!await confirmBox('Install ComfyUI from files', para(`Complete ${plan.target} with a separate folder containing pinned files. Only missing components are installed; setup never downloads or renders an image.`) +
      `<p>Possible files:</p><ul>${plan.files.map((f) => `<li class="mono">${esc(f)}</li>`).join('')}</ul>`, 'Choose source folder…')) return;
    const source = await pick('folder', 'Choose the folder containing the offline ComfyUI files');
    if (source) await run('images_install_local', { target: plan.target, source });
  },
  async images_test() { await run('images_test'); },
  async open_path(el) { await run('open_path', { key: el.dataset.key }); },
  async copy_diagnostics() {
    let d = S.diag;
    if (!d || d.error) { try { d = await get('/api/diagnostics'); } catch (e) { toast(e.message, 'bad'); return; } }
    toast(await copyText(d.redacted) ? 'Redacted diagnostics copied. Paths, model names, logs and raw errors are not included.' : 'Could not copy. Select the summary text and copy it manually.', 'good');
  },
};

document.addEventListener('click', async (ev) => {
  const nav = ev.target.closest('[data-nav]');
  if (nav) { navigate(nav.dataset.nav); return; }
  const item = ev.target.closest('.nav-item');
  if (item) { navigate(item.dataset.view); return; }
  if (ev.target.closest('[data-cancel]')) {
    try { const r = await post('/api/cancel'); toast(r.message); } catch (e) { toast(e.message, 'bad'); }
    await refresh(true);
    return;
  }
  const btn = ev.target.closest('[data-act]');
  if (!btn || btn.disabled) return;
  const handler = HANDLERS[btn.dataset.act];
  if (handler) await handler(btn);
});
document.addEventListener('change', async (ev) => {
  if (ev.target.id === 'catalog-auto') await checkCatalog({enabled: ev.target.checked});
  if (ev.target.id === 'update-auto') await checkUpdates({ enabled: ev.target.checked });
  if (ev.target.id === 'starter') { await run('select_starter', { label: ev.target.value }); ev.target.blur(); }
  if (ev.target.id === 'setup-gpu') { await run('recommended_gpu', { gpu: ev.target.value }); ev.target.blur(); }
});

refresh(true).then(() => { schedule(); if (S.state?.updates.auto) checkUpdates(); });
