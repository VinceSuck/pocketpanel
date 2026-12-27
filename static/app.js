(function () {
  'use strict';

  const GITHUB_USER = 'VinceSuck';
  const STATS_REFRESH_MS = 10 * 1000;
  const GITHUB_REFRESH_MS = 10 * 60 * 1000;

  const els = {
    statusDot: document.getElementById('statusDot'),
    statusText: document.getElementById('statusText'),
    status: document.getElementById('status'),
    repoList: document.getElementById('repoList'),
    repoFoot: document.getElementById('repoFoot'),
    refreshBtn: document.getElementById('refreshBtn'),

    memValue: document.getElementById('memValue'),
    memDetail: document.getElementById('memDetail'),
    memBar: document.getElementById('memBar'),

    diskValue: document.getElementById('diskValue'),
    diskDetail: document.getElementById('diskDetail'),
    diskBar: document.getElementById('diskBar'),

    batteryValue: document.getElementById('batteryValue'),
    batteryDetail: document.getElementById('batteryDetail'),
    batteryBar: document.getElementById('batteryBar'),

    infoHostname: document.getElementById('infoHostname'),
    infoModel: document.getElementById('infoModel'),
    infoAndroid: document.getElementById('infoAndroid'),
    infoKernel: document.getElementById('infoKernel'),
    infoArch: document.getElementById('infoArch'),
    infoCpu: document.getElementById('infoCpu'),
    infoLoad: document.getElementById('infoLoad'),
    infoTemp: document.getElementById('infoTemp'),
    infoUptime: document.getElementById('infoUptime'),
    statsUpdated: document.getElementById('statsUpdated'),
  };

  let repos = [];
  let statsTimer = null;
  let githubTimer = null;
  let statsInFlight = false;
  let githubInFlight = false;

  /* --- helpers ----------------------------------------------------------- */

  function esc(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function setStatus(state, label) {
    const dot = els.statusDot;
    dot.className = 'status-dot ' + (state || '');
    els.statusText.textContent = label;
  }

  function fmtBytes(bytes) {
    if (bytes == null || !Number.isFinite(Number(bytes))) return 'N/A';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let v = Number(bytes);
    let i = 0;
    while (v >= 1024 && i < units.length - 1) {
      v /= 1024;
      i += 1;
    }
    const digits = i === 0 ? 0 : v >= 100 ? 0 : v >= 10 ? 1 : 2;
    return v.toFixed(digits) + ' ' + units[i];
  }

  function fmtPercent(v) {
    if (v == null || !Number.isFinite(Number(v))) return 'N/A';
    return Math.round(Number(v)) + '%';
  }

  function fmtUptime(seconds) {
    if (seconds == null || !Number.isFinite(Number(seconds))) return 'N/A';
    let s = Math.max(0, Math.floor(Number(seconds)));
    const d = Math.floor(s / 86400);
    s %= 86400;
    const h = Math.floor(s / 3600);
    s %= 3600;
    const m = Math.floor(s / 60);
    const parts = [];
    if (d > 0) parts.push(d + 'd');
    if (h > 0 || d > 0) parts.push(h + 'h');
    parts.push(m + 'm');
    return parts.join(' ');
  }

  function clampPct(v) {
    if (v == null || !Number.isFinite(Number(v))) return null;
    return Math.max(0, Math.min(100, Number(v)));
  }

  function setBar(el, value) {
    const pct = clampPct(value);
    el.style.width = pct === null ? '0%' : pct + '%';
    el.className = 'bar-fill';
    if (pct !== null) {
      if (pct >= 90) el.classList.add('red');
      else if (pct >= 75) el.classList.add('amber');
      else if (pct >= 50) el.classList.add('green');
    }
  }

  function relativeTime(iso) {
    if (!iso) return 'unknown';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return 'unknown';
    const diffMs = Date.now() - date.getTime();
    const abs = Math.abs(Math.round(diffMs / 1000));
    const future = diffMs < 0;
    const units = [
      ['year', 365 * 24 * 3600],
      ['month', 30 * 24 * 3600],
      ['day', 24 * 3600],
      ['hour', 3600],
      ['minute', 60],
    ];
    for (const [name, size] of units) {
      if (abs >= size || name === 'minute') {
        const n = Math.max(1, Math.floor(abs / size));
        const label = n + ' ' + name + (n === 1 ? '' : 's');
        return future ? 'in ' + label : label + ' ago';
      }
    }
    return 'just now';
  }

  function formatLocal(iso) {
    if (!iso) return 'never';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return 'never';
    return date.toLocaleString(undefined, {
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  function setPair(labelId, value, naLabel) {
    const el = els[labelId];
    if (!el) return;
    if (value == null || value === '') {
      el.textContent = naLabel || 'N/A';
      el.className = 'pair-value na';
    } else {
      el.textContent = String(value);
      el.className = 'pair-value';
    }
  }

  function langColor(name) {
    if (!name) return '#8e8e93';
    const n = String(name).toLowerCase();
    const map = {
      rust: '#dea584',
      cpp: '#5175c2',
      c: '#555555',
      python: '#3572a5',
      javascript: '#f1e05a',
      typescript: '#2b7489',
      html: '#e34c26',
      css: '#264de4',
      shell: '#4f9ad6',
      go: '#00add8',
      swift: '#ffac45',
      kotlin: '#7f52ff',
      ruby: '#701516',
      java: '#cc3e44',
      php: '#4f5d95',
      csharp: '#68217a',
      dart: '#0075c2',
    };
    return map[n] || '#8e8e93';
  }

  /* --- GitHub ------------------------------------------------------------- */

  function renderReposLoading() {
    els.repoList.innerHTML = `
      <div class="table-row placeholder">
        <span class="spinner" aria-hidden="true"></span>
        <span>Loading repositories…</span>
      </div>
    `;
    els.repoFoot.textContent = '';
  }

  function renderReposError(message) {
    els.repoList.innerHTML = `
      <div class="table-row placeholder">
        <div class="error-box">
          <p class="error-title">Couldn&#8217;t load projects</p>
          <p class="error-sub">${esc(message || 'GitHub is unreachable right now.')}</p>
          <button class="refresh error-retry" type="button" id="retryReposBtn">Try again</button>
        </div>
      </div>
    `;
    els.repoFoot.textContent = '';
    const btn = document.getElementById('retryReposBtn');
    if (btn) btn.addEventListener('click', () => loadRepos(true));
  }

  function renderRepos() {
    if (!repos.length) {
      els.repoList.innerHTML = `
        <div class="table-row placeholder">
          No public repositories found.
        </div>
      `;
      els.repoFoot.textContent = '';
      return;
    }

    const items = repos.slice().sort((a, b) => {
      return String(b.updated_at || '').localeCompare(String(a.updated_at || ''));
    });

    els.repoFoot.textContent = items.length + ' public repo' + (items.length === 1 ? '' : 's');

    const html = items.map((repo) => {
      const name = esc(repo.name || 'untitled');
      const desc = (repo.description || '').trim()
        ? esc(repo.description)
        : '<span style="color:#8e8e93">No description</span>';
      const lang = repo.language ? esc(repo.language) : null;
      const langHtml = lang
        ? '<span class="lang-dot" style="background:' + langColor(repo.language) + '"></span>' + lang
        : '<span style="color:#8e8e93">No language</span>';
      const stars = Number(repo.stars || 0);
      const forks = Number(repo.forks || 0);
      const updated = esc(relativeTime(repo.updated_at));
      const url = esc(repo.html_url || ('https://github.com/' + GITHUB_USER));

      return `
        <a class="repo table-row" href="${url}" target="_blank" rel="noopener noreferrer">
          <div class="repo-inner">
            <div class="repo-main">
              <div class="repo-name">${name}</div>
              <div class="repo-desc">${desc}</div>
              <div class="repo-meta">${langHtml} &middot; ${stars} &middot; ${forks} &middot; updated ${updated}</div>
            </div>
            <span class="chevron">&rsaquo;</span>
          </div>
        </a>
      `;
    }).join('');

    els.repoList.innerHTML = html;
  }

  async function loadRepos(force) {
    if (githubInFlight) return;
    githubInFlight = true;
    if (!repos.length) renderReposLoading();
    try {
      const url = '/api/github' + (force ? '?refresh=1' : '');
      const data = await fetchJSON(url);
      if (!data || data.ok !== true) {
        throw new Error((data && data.error) || 'GitHub data unavailable');
      }
      repos = Array.isArray(data.repos) ? data.repos : [];
      renderRepos();
    } catch (err) {
      if (repos.length) {
        els.repoFoot.textContent = repos.length + ' public repo' + (repos.length === 1 ? '' : 's') + ' (refresh failed)';
        console.warn('GitHub refresh failed:', err);
      } else {
        renderReposError(err && err.message ? err.message : 'Network error.');
      }
    } finally {
      githubInFlight = false;
    }
  }

  /* --- stats --------------------------------------------------------------- */

  function setText(el, value, fallback) {
    if (value == null || value === '') {
      el.textContent = fallback || 'N/A';
      return;
    }
    el.textContent = String(value);
  }

  function renderStats(data) {
    const mem = data && data.memory;
    if (mem && typeof mem.total_bytes === 'number') {
      els.memValue.textContent = fmtPercent(mem.percent);
      setBar(els.memBar, mem.percent);
      els.memDetail.textContent = fmtBytes(mem.used_bytes) + ' / ' + fmtBytes(mem.total_bytes);
    } else {
      els.memValue.textContent = 'N/A';
      setBar(els.memBar, null);
      els.memDetail.textContent = '—';
    }

    const disk = data && data.storage;
    if (disk && typeof disk.total_bytes === 'number') {
      els.diskValue.textContent = fmtPercent(disk.percent);
      setBar(els.diskBar, disk.percent);
      els.diskDetail.textContent = fmtBytes(disk.used_bytes) + ' / ' + fmtBytes(disk.total_bytes);
    } else {
      els.diskValue.textContent = 'N/A';
      setBar(els.diskBar, null);
      els.diskDetail.textContent = '—';
    }

    const bat = data && data.battery;
    if (bat && typeof bat.percent === 'number') {
      els.batteryValue.textContent = bat.percent + '%';
      setBar(els.batteryBar, bat.percent);
      els.batteryDetail.textContent = bat.status ? String(bat.status) : '—';
    } else {
      els.batteryValue.textContent = 'N/A';
      setBar(els.batteryBar, null);
      els.batteryDetail.textContent = '—';
    }

    setPair('infoHostname', data && data.hostname);
    setPair('infoModel', data && data.device_model);
    setPair('infoAndroid', data && data.android_version);
    setPair('infoKernel', data && data.kernel);
    setPair('infoArch', data && data.arch);

    const cpu = data && data.cpu;
    let cpuText = '';
    if (cpu && typeof cpu.cores === 'number') {
      cpuText += cpu.cores + ' core' + (cpu.cores === 1 ? '' : 's');
    }
    if (cpu && cpu.percent != null) {
      cpuText = cpuText ? cpuText + ' &middot; ' + fmtPercent(cpu.percent) : fmtPercent(cpu.percent);
    }
    els.infoCpu.innerHTML = cpuText || 'N/A';

    const load = cpu && cpu.load;
    if (load && typeof load['1m'] === 'number') {
      els.infoLoad.innerHTML = load['1m'].toFixed(2) + ' / ' + load['5m'].toFixed(2) + ' / ' + load['15m'].toFixed(2);
    } else {
      els.infoLoad.textContent = 'N/A';
    }

    const temp = data && data.temperature;
    if (temp && typeof temp.celsius === 'number') {
      els.infoTemp.textContent = temp.celsius.toFixed(1) + '\u00b0C' + (temp.label ? ' (' + temp.label + ')' : '');
    } else {
      els.infoTemp.textContent = 'N/A';
    }

    setPair('infoUptime', data && data.uptime_seconds ? fmtUptime(data.uptime_seconds) : null);

    const updated = data && data.generated_at ? data.generated_at : new Date().toISOString();
    els.statsUpdated.textContent = formatLocal(updated);

    setStatus('ok', 'online');
  }

  async function loadStats(manual) {
    if (statsInFlight) return;
    statsInFlight = true;
    if (manual && els.refreshBtn) els.refreshBtn.textContent = 'Refreshing…';
    try {
      const data = await fetchJSON('/api/stats');
      if (!data || data.ok !== true) throw new Error((data && data.error) || 'Stats unavailable');
      renderStats(data);
    } catch (err) {
      console.warn('Stats refresh failed:', err);
      setStatus('warn', 'stats issue');
      els.statsUpdated.textContent = 'update failed';
    } finally {
      statsInFlight = false;
      if (els.refreshBtn) els.refreshBtn.textContent = 'Refresh';
    }
  }

  /* --- generic fetch ------------------------------------------------------- */

  async function fetchJSON(url) {
    const res = await fetch(url, {
      headers: { 'Accept': 'application/json' },
      cache: 'no-store',
    });
    const text = await res.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch (_) {
      data = null;
    }
    if (!res.ok) {
      const err = new Error((data && (data.error || data.message)) || 'HTTP ' + res.status);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  /* --- timers -------------------------------------------------------------- */

  function startTimers() {
    if (statsTimer) clearInterval(statsTimer);
    if (githubTimer) clearInterval(githubTimer);
    statsTimer = setInterval(() => loadStats(false), STATS_REFRESH_MS);
    githubTimer = setInterval(() => loadRepos(false), GITHUB_REFRESH_MS);
  }

  /* --- init ---------------------------------------------------------------- */

  function init() {
    if (els.refreshBtn) {
      els.refreshBtn.addEventListener('click', () => loadStats(true));
    }

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) {
        loadStats(false);
      }
    });

    setStatus('', 'connecting');
    renderReposLoading();
    loadRepos(false);
    loadStats(false);
    startTimers();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
