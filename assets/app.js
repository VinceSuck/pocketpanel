const ui = {
  statusDotPanel: document.getElementById('dotPanel'),
  footerStatus: document.getElementById('footerStatus'),
  tickerText: document.getElementById('tickerText'),
  cpu: document.getElementById('cpu'), cpuBar: document.getElementById('cpuBar'), cpuSub: document.getElementById('cpuSub'),
  ram: document.getElementById('ram'), ramDetail: document.getElementById('ramDetail'), ramBar: document.getElementById('ramBar'),
  disk: document.getElementById('disk'), diskDetail: document.getElementById('diskDetail'), diskBar: document.getElementById('diskBar'),
  uptime: document.getElementById('uptime'), device: document.getElementById('device'), android: document.getElementById('android'), ip: document.getElementById('ip'),
  heroDevice: document.getElementById('heroDevice'), heroUptime: document.getElementById('heroUptime'), heroIp: document.getElementById('heroIp'),
  sigPanel: document.getElementById('sigPanel'), sigFiles: document.getElementById('sigFiles'),
  dotFiles: document.getElementById('dotFiles')
};

const tabs = document.querySelectorAll('button.nav-btn');
let activeView = 'dashboard';
let pollTimer = null;
let pollAbort = null;
let pollRun = 0;

function setText(el, value) { if (el && el.textContent !== value) el.textContent = value; }
function setWidth(el, percent) {
  if (!el) return;
  const n = Math.max(0, Math.min(100, Number(percent) || 0));
  el.style.width = n + '%';
  el.classList.toggle('warn', n >= 70 && n < 90);
  el.classList.toggle('bad', n >= 90);
}
function clampPercent(value) { const n = Number(value); return Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0; }
function setSignal(el, dot, ok, text) {
  setText(el, text || (ok ? 'ONLINE' : 'DOWN'));
  if (el) el.classList.toggle('off', !ok);
  if (dot) { dot.classList.toggle('on', !!ok); dot.classList.toggle('off', !ok); }
}
function setStatus(online) {
  setSignal(ui.sigPanel, ui.statusDotPanel, online, online ? 'ONLINE' : 'OFFLINE');
  setText(ui.footerStatus, (online ? 'ONLINE' : 'OFFLINE') + ' // Refreshes every 10 seconds');
  setText(ui.tickerText, online
    ? 'ONLINE: PocketPanel is serving real Redmi stats over Tailscale. File hosting is available from this node.'
    : 'OFFLINE: PocketPanel could not refresh stats. Check the service on the Redmi node.');
}

function fmtBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return n + ' B';
  const units = ['KB','MB','GB','TB'];
  let v = n / 1024, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return v.toFixed(v >= 10 ? 1 : 2) + ' ' + units[i];
}
function fmtUptime(seconds) {
  const n = Number(seconds) || 0;
  if (!n) return '--';
  const d = Math.floor(n / 86400);
  const h = Math.floor((n % 86400) / 3600);
  const m = Math.floor((n % 3600) / 60);
  if (d > 0) return d + 'd ' + h + 'h';
  if (h > 0) return h + 'h ' + m + 'm';
  return m + 'm';
}
function fmtTime(ts) {
  const d = new Date((Number(ts) || 0) * 1000);
  if (isNaN(d.getTime())) return '--';
  return d.toLocaleString();
}
function escapeHtml(s) { return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function escapeHtmlAttr(s) { return escapeHtml(s).replace(/"/g, '&quot;'); }

async function checkFiles() {
  try {
    const r = await fetch('/api/files', { cache: 'no-store' });
    const data = await r.json();
    setSignal(ui.sigFiles, ui.dotFiles, r.ok && data.ok, r.ok && data.ok ? 'ONLINE' : 'DOWN');
  } catch (e) {
    setSignal(ui.sigFiles, ui.dotFiles, false, 'DOWN');
  }
}

async function loadFiles() {
  const body = document.getElementById('filesBody');
  const status = document.getElementById('fileStatus');
  try {
    const r = await fetch('/api/files', { cache: 'no-store' });
    const data = await r.json();
    if (!r.ok || !data.ok) throw new Error(data.error || 'Failed');
    status.textContent = `Max upload size: ${fmtBytes(data.max_bytes)}. Files stored on Redmi.`;
    setSignal(ui.sigFiles, ui.dotFiles, true, 'ONLINE');
    const files = data.files || [];
    if (!files.length) {
      body.innerHTML = '<tr><td colspan="4" class="muted">No files uploaded yet.</td></tr>';
      return;
    }
    body.innerHTML = files.map(f => `
      <tr>
        <td>${escapeHtml(f.name)}</td>
        <td>${fmtBytes(f.size)}</td>
        <td>${fmtTime(f.mtime)}</td>
        <td><div class="btn-row">
          <a class="mini-btn" href="${encodeURI(f.url)}" download>Download</a>
          <button class="mini-btn danger" data-delete="${escapeHtmlAttr(f.name)}">Delete</button>
        </div></td>
      </tr>`).join('');
  } catch (e) {
    body.innerHTML = '<tr><td colspan="4" class="muted">Could not load files.</td></tr>';
    status.textContent = 'Could not load files: ' + (e.message || 'error');
    setSignal(ui.sigFiles, ui.dotFiles, false, 'DOWN');
  }
}

document.getElementById('fileUploadForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const input = document.getElementById('fileInput');
  const status = document.getElementById('fileStatus');
  if (!input.files || !input.files[0]) return;
  const fd = new FormData();
  fd.append('file', input.files[0]);
  status.textContent = 'Uploading ' + input.files[0].name + '…';
  try {
    const r = await fetch('/api/files/upload', { method: 'POST', body: fd });
    const data = await r.json().catch(() => ({}));
    if (!r.ok || !data.ok) throw new Error(data.error || 'Upload failed');
    status.textContent = 'Uploaded: ' + data.file.name;
    input.value = '';
    loadFiles();
  } catch (err) {
    status.textContent = 'Upload failed: ' + (err.message || 'error');
  }
});

document.getElementById('filesRefresh').addEventListener('click', loadFiles);
document.getElementById('filesBody').addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-delete]');
  if (!btn) return;
  const name = btn.getAttribute('data-delete');
  if (!confirm('Delete "' + name + '"?')) return;
  const status = document.getElementById('fileStatus');
  try {
    const r = await fetch('/api/files/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name })
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok || !data.ok) throw new Error(data.error || 'Delete failed');
    status.textContent = 'Deleted: ' + name;
    loadFiles();
  } catch (err) {
    status.textContent = 'Delete failed: ' + (err.message || 'error');
  }
});

function showView(name) {
  activeView = name;
  ['dashboard', 'files'].forEach((view) => {
    document.getElementById('view-' + view).hidden = view !== name;
  });
  tabs.forEach((tab) => {
    const active = tab.dataset.view === name;
    tab.classList.toggle('active', active);
    tab.setAttribute('aria-selected', String(active));
  });
  if (name === 'files') { stopPolling(); loadFiles(); }
  else { update(); }
}

function stopPolling() {
  pollRun += 1;
  if (pollTimer !== null) { clearTimeout(pollTimer); pollTimer = null; }
  if (pollAbort) { pollAbort.abort(); pollAbort = null; }
}
function schedulePoll(delay) {
  if (pollTimer !== null) clearTimeout(pollTimer);
  pollTimer = setTimeout(update, delay);
}

async function update() {
  if (document.hidden || activeView !== 'dashboard') { stopPolling(); return; }
  const run = ++pollRun;
  if (pollAbort) pollAbort.abort();
  const controller = new AbortController();
  pollAbort = controller;
  const timeout = setTimeout(() => controller.abort(), 6000);
  try {
    const response = await fetch('/api/stats', { cache: 'no-store', signal: controller.signal });
    const stats = await response.json();
    if (run !== pollRun) return;
    if (!response.ok) throw new Error('Failed to fetch stats');

    const cores = Number(stats.cpu_cores) || 1;
    const load = Number(stats.load1) || 0;
    setText(ui.cpu, load.toFixed(2));
    setWidth(ui.cpuBar, clampPercent((load / cores) * 100));
    const cpuParts = [cores + ' cores'];
    if (stats.cpu_freq_mhz) cpuParts.push(stats.cpu_freq_mhz + ' MHz');
    if (stats.cpu_percent !== null && stats.cpu_percent !== undefined) cpuParts.push(Math.round(stats.cpu_percent) + '% CPU');
    if (stats.temperature_c !== null && stats.temperature_c !== undefined) cpuParts.push(stats.temperature_c + ' °C');
    setText(ui.cpuSub, cpuParts.join(' · '));

    setText(ui.ram, clampPercent(stats.mem_percent).toFixed(0) + '%');
    setText(ui.ramDetail, fmtBytes(stats.mem_used) + ' / ' + fmtBytes(stats.mem_total));
    setWidth(ui.ramBar, stats.mem_percent);

    setText(ui.disk, clampPercent(stats.disk_percent).toFixed(0) + '%');
    setText(ui.diskDetail, fmtBytes(stats.disk_used) + ' / ' + fmtBytes(stats.disk_total));
    setWidth(ui.diskBar, stats.disk_percent);

    const up = fmtUptime(stats.uptime_secs);
    setText(ui.uptime, up);
    setText(ui.device, stats.device || 'Android');
    setText(ui.android, stats.android || 'Unavailable');
    setText(ui.ip, stats.ip || 'Unavailable');
    setText(ui.heroDevice, stats.device || 'Android');
    setText(ui.heroUptime, up);
    setText(ui.heroIp, stats.ip || 'Unavailable');
    setStatus(true);
    schedulePoll(10000);
  } catch (error) {
    if (run !== pollRun) return;
    setStatus(false);
    schedulePoll(5000);
  } finally {
    clearTimeout(timeout);
    if (pollAbort === controller) pollAbort = null;
  }
}

tabs.forEach((tab) => tab.addEventListener('click', () => showView(tab.dataset.view)));
document.addEventListener('visibilitychange', () => {
  if (document.hidden) stopPolling();
  else if (activeView === 'dashboard') update();
});
window.addEventListener('pagehide', stopPolling);

update();
checkFiles();
