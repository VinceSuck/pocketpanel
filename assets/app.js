const ui = {
  ticker: document.getElementById('tickerText'),
  tickerCopy: document.getElementById('tickerCopy'),
  dotPanel: document.getElementById('dotPanel'),
  sigPanel: document.getElementById('sigPanel'),
  dotFiles: document.getElementById('dotFiles'),
  sigFiles: document.getElementById('sigFiles'),
  filesCount: document.getElementById('filesCount'),
  footStatus: document.getElementById('footStatus'),
  footerCounter: document.getElementById('footerCounter'),
  cpu: document.getElementById('cpu'), cpuBar: document.getElementById('cpuBar'), cpuSub: document.getElementById('cpuSub'),
  ram: document.getElementById('ram'), ramBar: document.getElementById('ramBar'), ramDetail: document.getElementById('ramDetail'),
  disk: document.getElementById('disk'), diskBar: document.getElementById('diskBar'), diskDetail: document.getElementById('diskDetail'),
  swap: document.getElementById('swap'), swapBar: document.getElementById('swapBar'), swapDetail: document.getElementById('swapDetail'),
  uptime: document.getElementById('uptime'), uptimeSub: document.getElementById('uptimeSub'),
  temp: document.getElementById('temp'), tempSub: document.getElementById('tempSub'),
  fDevice: document.getElementById('fDevice'), fUptime: document.getElementById('fUptime'),
  fLoad: document.getElementById('fLoad'), fMem: document.getElementById('fMem'),
  fIp: document.getElementById('fIp'), fVersion: document.getElementById('fVersion'),
  nHost: document.getElementById('nHost'), nDevice: document.getElementById('nDevice'), nAndroid: document.getElementById('nAndroid'),
  nCores: document.getElementById('nCores'), nFreq: document.getElementById('nFreq'), nCpu: document.getElementById('nCpu'),
  nIp: document.getElementById('nIp'), nTemp: document.getElementById('nTemp'), nUptime: document.getElementById('nUptime'),
  nUpdated: document.getElementById('nUpdated'),
  rodName: document.getElementById('rodName'),
  ffTitle: document.getElementById('ffTitle'), ffUser: document.getElementById('ffUser'),
  ffList: document.getElementById('ffList'),
  fileForm: document.getElementById('fileUploadForm'), fileInput: document.getElementById('fileInput'),
  fileStatus: document.getElementById('fileStatus'), filesRefresh: document.getElementById('filesRefresh'),
  filesBody: document.getElementById('filesBody'), filesMeta: document.getElementById('filesMeta'),
  activityLog: document.getElementById('activityLog')
};

const state = { version: '2.0.0', maxBytes: null, files: [], healthUptime: 0, stats: null };
let statsTimer = null;
let statsAbort = null;
let refreshingStats = false;

/* ---------- formatting ---------- */
function setText(el, value) { if (el && el.textContent !== String(value)) el.textContent = String(value); }
function setWidth(el, percent) {
  if (!el) return;
  const n = Math.max(0, Math.min(100, Number(percent) || 0));
  el.style.width = n + '%';
  el.classList.toggle('warn', n >= 70 && n < 90);
  el.classList.toggle('bad', n >= 90);
}
function pct(value) {
  const n = Number(value);
  return Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0;
}
function fmtBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return n + ' B';
  const units = ['KB', 'MB', 'GB', 'TB'];
  let v = n / 1024, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return v.toFixed(v >= 10 ? 1 : 2) + ' ' + units[i];
}
function fmtUptime(seconds) {
  const n = Math.floor(Number(seconds) || 0);
  if (!n) return '--';
  const d = Math.floor(n / 86400);
  const h = Math.floor((n % 86400) / 3600);
  const m = Math.floor((n % 3600) / 60);
  if (d > 0) return d + 'd ' + h + 'h ' + m + 'm';
  if (h > 0) return h + 'h ' + m + 'm';
  return m + 'm';
}
function fmtTime(ts) {
  const d = new Date((Number(ts) || 0) * 1000);
  return isNaN(d.getTime()) ? '--' : d.toLocaleString();
}
function fmtDay(ts) {
  const d = new Date((Number(ts) || 0) * 1000);
  if (isNaN(d.getTime())) return '[--]';
  const day = String(d.getDate()).padStart(2, '0');
  const month = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][d.getMonth()];
  return '[' + day + ' ' + month + ' ' + d.getFullYear() + ']';
}
function ago(ts) {
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - (Number(ts) || 0)));
  if (seconds < 60) return seconds + 's ago';
  if (seconds < 3600) return Math.floor(seconds / 60) + 'm ago';
  if (seconds < 86400) return Math.floor(seconds / 3600) + 'h ago';
  return Math.floor(seconds / 86400) + 'd ago';
}
function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function setSignal(dot, sig, online, label) {
  setText(sig, label || (online ? 'ONLINE' : 'DOWN'));
  if (sig) sig.style.color = online ? 'var(--ok)' : 'var(--bad)';
  if (dot) { dot.classList.toggle('on', online); dot.classList.toggle('off', !online); }
}
function setStatus(online) {
  setSignal(ui.dotPanel, ui.sigPanel, online, online ? 'ONLINE' : 'OFFLINE');
  setText(ui.footStatus, (online ? 'ONLINE' : 'OFFLINE') + ' // refreshing every 10 seconds');
}

function updateTicker() {
  const stats = state.stats;
  if (!stats) return;
  const cores = Number(stats.cpu_cores) || 1;
  const load = Number(stats.load1) || 0;
  const fileCount = state.files.length;
  const text =
    '\u2605 POCKETPANEL v' + state.version + ' ONLINE \u2605 Load ' + load.toFixed(2) +
    ' \u00b7 Memory ' + pct(stats.mem_percent).toFixed(0) + '% \u00b7 Storage ' + pct(stats.disk_percent).toFixed(0) + '%' +
    ' \u00b7 Uptime ' + fmtUptime(stats.uptime_secs) + ' \u00b7 ' + fileCount + ' file' + (fileCount === 1 ? '' : 's') +
    ' \u00b7 Tailscale ' + (stats.ip || 'unavailable') +
    ' \u00b7 ' + (stats.device || 'Android') + ' \u2605';
  setText(ui.ticker, text);
  setText(ui.tickerCopy, text);
}

function renderFastfetch(title, rows) {
  setText(ui.ffTitle, title);
  setText(ui.ffUser, title);
  const signature = title + '\u0001' + rows.map(r => r[0] + '\u0000' + r[1]).join('\u0001');
  if (ui.ffList.dataset.sig === signature) return;
  ui.ffList.dataset.sig = signature;
  ui.ffList.innerHTML = rows.map(([key, value]) =>
    '<dt>' + escapeHtml(key) + '</dt><dd>' + escapeHtml(value) + '</dd>').join('');
}

function updateFastfetch(stats) {
  const lines = Array.isArray(stats.fastfetch) ? stats.fastfetch.slice() : [];
  let title = (stats.user || 'termux') + '@' + (stats.hostname || 'pocketpanel');
  if (lines.length && (lines[0].includes('@') || /^-+$/.test(lines[1] || ''))) title = lines.shift();

  const rows = [];
  lines.forEach(line => {
    if (/^-+$/.test(line)) return;
    const split = line.indexOf(': ');
    if (split > 0) rows.push([line.slice(0, split).trim(), line.slice(split + 2).trim()]);
    else rows.push(['', line.trim()]);
  });

  if (rows.length) {
    renderFastfetch(title, rows);
    return;
  }

  const cores = Number(stats.cpu_cores) || 1;
  const battery = stats.battery_percent;
  renderFastfetch(title, [
    ['OS', stats.android || 'Android'],
    ['Host', stats.device || '--'],
    ['Kernel', stats.kernel || '--'],
    ['Uptime', fmtUptime(stats.uptime_secs)],
    ['Packages', stats.packages ? stats.packages + ' (dpkg)' : '--'],
    ['Shell', stats.shell || 'bash'],
    ['Resolution', stats.resolution && stats.resolution !== 'unknown' ? stats.resolution : '--'],
    ['DE', 'Termux'],
    ['CPU', (stats.cpu_model || '--') + ' \u00b7 ' + cores + ' cores @ ' + (stats.cpu_freq_mhz || 0) + ' MHz'],
    ['GPU', stats.gpu || '--'],
    ['Memory', fmtBytes(stats.mem_used) + ' / ' + fmtBytes(stats.mem_total) +
      ' (' + Math.round(pct(stats.mem_percent)) + '%)'],
    ['Disk', fmtBytes(stats.disk_used) + ' / ' + fmtBytes(stats.disk_total) +
      ' (' + Math.round(pct(stats.disk_percent)) + '%)'],
    ['Battery', (battery === null || battery === undefined ? '--' : battery + '%') +
      (stats.battery_status ? ' \u00b7 ' + stats.battery_status : '')],
    ['Tailscale', stats.ip || '--']
  ]);
}

/* ---------- stats ---------- */
async function refreshStats() {
  if (refreshingStats || document.hidden) return;
  refreshingStats = true;
  if (statsAbort) statsAbort.abort();
  const controller = new AbortController();
  statsAbort = controller;
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const [statsRes, healthRes] = await Promise.all([
      fetch('/api/stats', { cache: 'no-store', signal: controller.signal }),
      fetch('/api/health', { cache: 'no-store', signal: controller.signal }).catch(() => null)
    ]);
    if (!statsRes.ok) throw new Error('stats');
    const stats = await statsRes.json();
    let health = null;
    if (healthRes && healthRes.ok) health = await healthRes.json().catch(() => null);

    if (health && health.version) { state.version = health.version; setText(ui.fVersion, health.version); }
    if (health && Number.isFinite(Number(health.uptime_secs))) state.healthUptime = Number(health.uptime_secs);
    if (health && Number.isFinite(Number(health.files_max_bytes))) state.maxBytes = Number(health.files_max_bytes);

    const cores = Number(stats.cpu_cores) || 1;
    const load = Number(stats.load1) || 0;
    const loadPct = pct((load / cores) * 100);

    setText(ui.cpu, load.toFixed(2));
    setWidth(ui.cpuBar, loadPct);
    const cpuParts = [cores + ' cores'];
    if (stats.cpu_freq_mhz) cpuParts.push(stats.cpu_freq_mhz + ' MHz');
    if (stats.cpu_percent !== null && stats.cpu_percent !== undefined) cpuParts.push(Math.round(stats.cpu_percent) + '% CPU');
    if (stats.load5 !== undefined) cpuParts.push('5m ' + Number(stats.load5).toFixed(2));
    if (stats.load15 !== undefined) cpuParts.push('15m ' + Number(stats.load15).toFixed(2));
    setText(ui.cpuSub, cpuParts.join(' \u00b7 '));

    setText(ui.ram, pct(stats.mem_percent).toFixed(0) + '%');
    setText(ui.ramDetail, fmtBytes(stats.mem_used) + ' / ' + fmtBytes(stats.mem_total));
    setWidth(ui.ramBar, stats.mem_percent);

    setText(ui.disk, pct(stats.disk_percent).toFixed(0) + '%');
    setText(ui.diskDetail, fmtBytes(stats.disk_used) + ' / ' + fmtBytes(stats.disk_total));
    setWidth(ui.diskBar, stats.disk_percent);

    const swapTotal = Number(stats.swap_total) || 0;
    const swapUsed = Number(stats.swap_used) || 0;
    const swapPct = swapTotal ? (swapUsed / swapTotal) * 100 : 0;
    setText(ui.swap, swapTotal ? pct(swapPct).toFixed(0) + '%' : 'N/A');
    setText(ui.swapDetail, swapTotal ? fmtBytes(swapUsed) + ' / ' + fmtBytes(swapTotal) : 'No swap device');
    setWidth(ui.swapBar, swapPct);

    const up = fmtUptime(stats.uptime_secs);
    setText(ui.uptime, up);
    setText(ui.uptimeSub, 'Since Android boot \u00b7 ' + (stats.hostname || 'termux'));
    setText(ui.temp, stats.temperature_c !== null && stats.temperature_c !== undefined ? stats.temperature_c + ' \u00b0C' : 'N/A');
    setText(ui.tempSub, stats.temperature_c !== null && stats.temperature_c !== undefined ? 'Thermal zone reading' : 'Sensor unavailable');

    setText(ui.fDevice, stats.device || 'Android');
    setText(ui.fUptime, up);
    setText(ui.fLoad, load.toFixed(2) + ' / ' + cores + ' cores');
    setText(ui.fMem, pct(stats.mem_percent).toFixed(0) + '% \u00b7 ' + fmtBytes(stats.mem_used));
    setText(ui.fIp, stats.ip || 'Unavailable');
    setText(ui.rodName, stats.device || 'Android node');
    setText(ui.nHost, stats.hostname || '--');
    setText(ui.nDevice, stats.device || '--');
    setText(ui.nAndroid, stats.android || '--');
    setText(ui.nCores, String(cores));
    setText(ui.nFreq, stats.cpu_freq_mhz ? stats.cpu_freq_mhz + ' MHz' : '--');
    setText(ui.nCpu, stats.cpu_percent !== null && stats.cpu_percent !== undefined ? Math.round(stats.cpu_percent) + '%' : 'Unavailable (Android)');
    setText(ui.nIp, stats.ip || '--');
    setText(ui.nTemp, stats.temperature_c !== null && stats.temperature_c !== undefined ? stats.temperature_c + ' \u00b0C' : '--');
    setText(ui.nUptime, up);
    setText(ui.nUpdated, new Date().toLocaleTimeString());
    if (ui.footerCounter && stats.uptime_secs) setText(ui.footerCounter, String(Math.floor(stats.uptime_secs)).padStart(6, '0'));

    state.stats = stats;
    updateTicker();
    updateFastfetch(stats);
    setStatus(true);
  } catch (error) {
    if (error && error.name === 'AbortError') return;
    setStatus(false);
  } finally {
    clearTimeout(timeout);
    if (statsAbort === controller) statsAbort = null;
    refreshingStats = false;
    scheduleStats();
  }
}

function scheduleStats() {
  if (statsTimer !== null) clearTimeout(statsTimer);
  statsTimer = setTimeout(() => { if (!document.hidden) refreshStats(); }, 10000);
}

/* ---------- files ---------- */
function renderFiles(files, maxBytes) {
  const body = ui.filesBody;
  setText(ui.filesCount, files.length + ' file' + (files.length === 1 ? '' : 's'));
  if (!files.length) {
    body.innerHTML = '<tr><td colspan="4" class="muted">No files uploaded yet. Use the form above to add the first one.</td></tr>';
  } else {
    body.innerHTML = files.map(f => `
      <tr>
        <td class="fname">${escapeHtml(f.name)}</td>
        <td class="num">${fmtBytes(f.size)}</td>
        <td class="num" title="${escapeHtml(fmtTime(f.mtime))}">${fmtDay(f.mtime)}<br><span class="muted">${ago(f.mtime)}</span></td>
        <td class="act"><div class="btn-row">
          <a class="mini-btn" href="${escapeHtml(f.url)}" download>Download</a>
          <button class="mini-btn danger" type="button" data-delete="${escapeHtml(f.name)}">Delete</button>
        </div></td>
      </tr>`).join('');
  }
  setText(ui.filesMeta,
    files.length + ' file' + (files.length === 1 ? '' : 's') + ' stored \u00b7 ' +
    fmtBytes(files.reduce((sum, f) => sum + (Number(f.size) || 0), 0)) + ' total \u00b7 max upload ' +
    (maxBytes ? fmtBytes(maxBytes) : '512 MB'));

  const rows = [];
  rows.push('<li><span class="d">[LIVE]</span><span class="n">ONLINE</span><a href="/api/health" target="_blank" rel="noopener">PocketPanel v' +
    escapeHtml(state.version) + ' serving from this node' +
    '</a><span class="ago">' + escapeHtml(fmtUptime(state.healthUptime)) + '</span></li>');
  files.slice(0, 7).forEach(f => {
    rows.push('<li><span class="d">' + fmtDay(f.mtime) + '</span>' +
      '<a href="' + escapeHtml(f.url) + '" download>' + escapeHtml(f.name) + '</a>' +
      '<span class="ago">' + fmtBytes(f.size) + ' \u00b7 ' + ago(f.mtime) + '</span></li>');
  });
  if (!files.length) {
    rows.push('<li><span class="d">[EMPTY]</span><a href="#files">No uploaded files on this node yet</a><span class="ago">awaiting first upload</span></li>');
  }
  ui.activityLog.innerHTML = rows.join('');
}

async function refreshFiles() {
  try {
    const response = await fetch('/api/files', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || 'Failed');
    state.files = Array.isArray(data.files) ? data.files : [];
    if (Number.isFinite(Number(data.max_bytes))) state.maxBytes = Number(data.max_bytes);
    renderFiles(state.files, state.maxBytes);
    updateTicker();
    setSignal(ui.dotFiles, ui.sigFiles, true, 'ONLINE');
    if (state.maxBytes) setText(ui.fileStatus, 'Max upload size: ' + fmtBytes(state.maxBytes) + '.');
  } catch (error) {
    ui.filesBody.innerHTML = '<tr><td colspan="4" class="muted">Could not load files.</td></tr>';
    setSignal(ui.dotFiles, ui.sigFiles, false, 'DOWN');
    setText(ui.fileStatus, 'Could not load files: ' + (error.message || 'error'));
  }
}

function fileStatus(message, kind) {
  ui.fileStatus.textContent = message;
  ui.fileStatus.className = 'status-line' + (kind ? ' ' + kind : '');
}

ui.fileForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const file = ui.fileInput.files && ui.fileInput.files[0];
  if (!file) return;
  const button = ui.fileForm.querySelector('button[type=submit]');
  if (button) button.disabled = true;
  fileStatus('Uploading ' + file.name + '\u2026 (' + fmtBytes(file.size) + ')');
  const form = new FormData();
  form.append('file', file);
  try {
    const response = await fetch('/api/files/upload', { method: 'POST', body: form });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Upload failed');
    fileStatus('Uploaded: ' + data.file.name, 'ok');
    ui.fileInput.value = '';
    await refreshFiles();
    refreshStats();
  } catch (error) {
    fileStatus('Upload failed: ' + (error.message || 'error'), 'err');
  } finally {
    if (button) button.disabled = false;
  }
});

ui.filesRefresh.addEventListener('click', () => {
  fileStatus('Refreshing file list\u2026');
  refreshFiles();
});

ui.filesBody.addEventListener('click', async (event) => {
  const button = event.target.closest('[data-delete]');
  if (!button) return;
  const name = button.getAttribute('data-delete');
  if (!confirm('Delete "' + name + '" from the node?')) return;
  try {
    const response = await fetch('/api/files/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name })
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'Delete failed');
    fileStatus('Deleted: ' + name, 'ok');
    await refreshFiles();
    refreshStats();
  } catch (error) {
    fileStatus('Delete failed: ' + (error.message || 'error'), 'err');
  }
});

/* ---------- nav + lifecycle ---------- */
document.querySelectorAll('.bar a[href^="#"]').forEach(link => {
  link.addEventListener('click', () => {
    document.querySelectorAll('.bar a[href^="#"]').forEach(other => other.classList.remove('on'));
    link.classList.add('on');
  });
});

document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    if (statsTimer !== null) { clearTimeout(statsTimer); statsTimer = null; }
    if (statsAbort) { statsAbort.abort(); statsAbort = null; }
  } else {
    refreshStats();
  }
});
window.addEventListener('pagehide', () => {
  if (statsTimer !== null) clearTimeout(statsTimer);
  if (statsAbort) statsAbort.abort();
});

refreshStats();
refreshFiles();
