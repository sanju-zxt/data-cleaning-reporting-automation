/* app.js — wiring: topbar buttons, upload modal, job loading, KPI cards,
   before/after preview table, audit/issues fallback tables, download buttons.
   A8 modules (quality/charts/report) are invoked defensively via
   window.DCR.<name>.render(...) and never required for the page to work. */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  let fmt, api, state;

  /* ---------- generic helpers ---------- */

  /* Show/hide: toggles both .show and .open classes and keeps the hidden
     attribute in sync, so it works with either CSS convention. */
  function setVisible(el, on) {
    if (!el) return;
    el.classList.toggle('show', !!on);
    el.classList.toggle('open', !!on);
    if (on) el.removeAttribute('hidden'); else el.setAttribute('hidden', '');
  }

  function numOrNull(v) {
    return v === null || v === undefined || v === '' || Number.isNaN(Number(v)) ? null : Number(v);
  }

  /* Overall quality score: flat field wins, else quality_*_json.overall. */
  function qualityOverall(flat, json) {
    if (numOrNull(flat) !== null) return Number(flat);
    if (json && numOrNull(json.overall) !== null) return Number(json.overall);
    return null;
  }

  function issuesOf(json) {
    return json && Array.isArray(json.issues) ? json.issues : null;
  }

  /* Call an A8 module's render() if it exists; never let it break the page. */
  function safeRender(name, ...args) {
    try {
      const mod = window.DCR && window.DCR[name];
      if (mod && typeof mod.render === 'function') mod.render(...args);
    } catch (e) {
      console.error('DCR.' + name + '.render failed:', e);
    }
  }

  /* ---------- theme ---------- */

  function initTheme() {
    state.applyTheme();
    updateThemeBtn();
  }

  function toggleTheme() {
    const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
    state.setTheme(next);
    updateThemeBtn();
  }

  function updateThemeBtn() {
    const b = $('btnTheme');
    if (b) b.textContent = document.documentElement.dataset.theme === 'light' ? '🌙 Dark mode' : '☀️ Light mode';
  }

  /* ---------- job list ---------- */

  async function refreshJobs() {
    const sel = $('jobSelect');
    let jobs = [];
    try {
      jobs = await state.refreshJobs();
    } catch (e) {
      state.notify('Could not load jobs: ' + e.message, 'error');
    }
    if (sel) {
      sel.innerHTML = '';
      if (!jobs.length) {
        const o = document.createElement('option');
        o.value = '';
        o.textContent = 'No jobs yet — run demo or upload';
        sel.appendChild(o);
      }
      for (const j of jobs) {
        const o = document.createElement('option');
        o.value = j.id;
        o.textContent = (j.name || j.id) + (j.source ? ' · ' + j.source : '');
        sel.appendChild(o);
      }
    }
    return jobs;
  }

  function showEmpty() { setVisible($('emptyState'), true); }
  function hideEmpty() { setVisible($('emptyState'), false); }

  /* ---------- demo / upload / delete ---------- */

  async function runDemo() {
    state.showLoading(true);
    try {
      const res = await api.post('/api/jobs/demo');
      const job = res && res.job ? res.job : res;
      await refreshJobs();
      await loadJob(job.id);
      state.notify('Demo dataset cleaned — job ' + job.id, 'success');
    } catch (e) {
      state.notify('Demo failed: ' + e.message, 'error');
    } finally {
      state.showLoading(false);
    }
  }

  function openUpload() {
    setVisible($('uploadModal'), true);
    const s = $('uploadStatus');
    if (s) s.textContent = '';
  }

  function closeUpload() { setVisible($('uploadModal'), false); }

  async function submitUpload(ev) {
    ev.preventDefault();
    const fileInput = $('uploadFile');
    const file = fileInput && fileInput.files && fileInput.files[0];
    const nameInput = $('uploadName');
    const name = nameInput ? String(nameInput.value || '').trim() : '';
    const status = $('uploadStatus');
    if (!file) {
      if (status) status.textContent = 'Pick a .csv / .xlsx / .xls file first.';
      return;
    }
    if (status) status.textContent = 'Uploading & cleaning ' + file.name + ' …';
    state.showLoading(true);
    try {
      const res = await api.upload(file, name || undefined);
      const job = res && res.job ? res.job : res;
      closeUpload();
      ev.target.reset();
      await refreshJobs();
      await loadJob(job.id);
      state.notify('Uploaded & cleaned: ' + (job.name || job.id), 'success');
    } catch (e) {
      if (status) status.textContent = 'Error: ' + e.message;
      state.notify('Upload failed: ' + e.message, 'error');
    } finally {
      state.showLoading(false);
    }
  }

  function bindDropZone() {
    const drop = $('uploadDrop');
    const fileInput = $('uploadFile');
    const status = $('uploadStatus');
    if (!drop) return;
    drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('drag'); });
    drop.addEventListener('dragleave', (e) => { e.preventDefault(); drop.classList.remove('drag'); });
    drop.addEventListener('drop', (e) => {
      e.preventDefault();
      drop.classList.remove('drag');
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length && fileInput) {
        fileInput.files = files; // DataTransfer assignment is supported in modern browsers
        if (status) status.textContent = 'Selected: ' + files[0].name;
      }
    });
  }

  async function deleteCurrentJob() {
    const job = state.currentJob;
    if (!job) { state.notify('No job selected', 'warn'); return; }
    if (!window.confirm('Delete job "' + (job.name || job.id) + '" and all its data?')) return;
    state.showLoading(true);
    try {
      await api.del('/api/jobs/' + encodeURIComponent(job.id));
      state.setJob(null);
      const jobs = await refreshJobs();
      state.notify('Job deleted', 'success');
      if (jobs.length) await loadJob(jobs[0].id);
      else showEmpty();
    } catch (e) {
      state.notify('Delete failed: ' + e.message, 'error');
    } finally {
      state.showLoading(false);
    }
  }

  /* ---------- KPI cards ---------- */

  function renderKpis(job) {
    const grid = $('kpiGrid');
    if (!grid) return;
    const rawN = numOrNull(job.raw_count);
    const cleanN = numOrNull(job.clean_count);
    const qb = qualityOverall(job.quality_before, job.quality_before_json);
    const qa = qualityOverall(job.quality_after, job.quality_after_json);
    const issuesB = issuesOf(job.quality_before_json);
    const issuesA = issuesOf(job.quality_after_json);
    const removed = rawN !== null && cleanN !== null ? rawN - cleanN : null;
    const cards = [
      {
        label: 'Rows in',
        value: rawN !== null ? fmt.num(rawN) : '—',
        sub: (job.source || 'upload') + (job.created_at ? ' · ' + fmt.date(job.created_at) : ''),
      },
      {
        label: 'Rows out',
        value: cleanN !== null ? fmt.num(cleanN) : '—',
        sub: 'after cleaning pipeline',
      },
      {
        label: 'Rows removed',
        value: removed !== null ? fmt.num(removed) : '—',
        cls: removed && removed > 0 ? 'warn' : '',
        sub: rawN ? fmt.pct(removed / rawN, 1) + ' of input' : '',
      },
      {
        label: 'Quality score',
        value: qa !== null ? fmt.pct(qa, 1) : '—',
        cls: 'accent',
        sub: (qb !== null ? fmt.pct(qb, 1) + ' before · ' : '') + fmt.deltaPct(qa, qb),
      },
      {
        label: 'Issues fixed',
        value: issuesB && issuesA ? fmt.num(issuesB.length - issuesA.length) : '—',
        cls: issuesB && issuesA && issuesA.length < issuesB.length ? 'pos' : '',
        sub: (issuesB ? fmt.num(issuesB.length) : '—') + ' before → ' + (issuesA ? fmt.num(issuesA.length) : '—') + ' after',
      },
    ];
    grid.innerHTML = cards.map((c) =>
      '<div class="kpi"><div class="kpi-label">' + fmt.escapeHtml(c.label) + '</div>' +
      '<div class="kpi-value ' + (c.cls || '') + '">' + c.value + '</div>' +
      '<div class="kpi-sub">' + (c.sub || '') + '</div></div>'
    ).join('');
  }

  /* ---------- preview table (raw/clean) ---------- */

  function cellHtml(v) {
    if (v === null || v === undefined) return '<span class="cell-null">—</span>';
    if (typeof v === 'number') return fmt.num(v, Number.isInteger(v) ? 0 : 2);
    if (typeof v === 'boolean') return fmt.bool(v);
    const s = String(v);
    return s === '' ? '<span class="cell-null">—</span>' : fmt.escapeHtml(s);
  }

  function renderPreviewTable(p) {
    const table = $('previewTable');
    if (!table || !p) return;
    const head = $('previewHead');
    const body = $('previewBody');
    const cols = p.columns || [];
    const headRow = '<tr>' + cols.map((c) => '<th>' + fmt.escapeHtml(String(c)) + '</th>').join('') + '</tr>';
    const bodyRows = (p.rows || []).map((r) =>
      '<tr>' + cols.map((c) => '<td>' + cellHtml(r[c]) + '</td>').join('') + '</tr>'
    ).join('');
    if (head && body && (head.tagName === 'THEAD' || head.tagName === 'TBODY' || head.tagName === 'TABLE')) {
      if (head.tagName === 'TABLE') head.innerHTML = '<thead>' + headRow + '</thead><tbody>' + bodyRows + '</tbody>';
      else { head.innerHTML = headRow; body.innerHTML = bodyRows; }
    } else {
      table.innerHTML = '<thead>' + headRow + '</thead><tbody>' + bodyRows + '</tbody>';
    }
    const info = $('previewInfo');
    if (info) {
      info.textContent = 'Showing ' + fmt.num((p.rows || []).length) + ' of ' + fmt.num(p.total) +
        ' rows · ' + (p.side === 'clean' ? 'cleaned' : 'raw') + ' · limit ' + p.limit;
    }
  }

  function renderPreviewTabs() {
    const wrap = $('previewTabs');
    if (!wrap) return;
    wrap.querySelectorAll('.tab').forEach((t) => {
      t.classList.toggle('active', !!(t.dataset && t.dataset.side === state.previewSide));
    });
  }

  function bindPreviewTabs() {
    const wrap = $('previewTabs');
    if (!wrap) return;
    wrap.addEventListener('click', (e) => {
      const tab = e.target.closest('.tab');
      if (!tab) return;
      const side = tab.dataset && tab.dataset.side;
      if (side && side !== state.previewSide) {
        state.previewSide = side;
        renderPreviewTabs();
        loadPreview();
      }
    });
  }

  async function loadPreview() {
    const job = state.currentJob;
    if (!job) return;
    try {
      const p = await api.get('/api/jobs/' + encodeURIComponent(job.id) +
        '/preview?side=' + state.previewSide + '&limit=' + state.previewLimit);
      renderPreviewTable(p);
    } catch (e) {
      state.notify('Preview failed: ' + e.message, 'error');
    }
  }

  /* ---------- audit + issues fallback tables ----------
     If A8 (quality.js / report.js) already filled these containers we leave
     them alone; otherwise we render simple tables from the job payload. */

  function ensureAuditList(job) {
    const el = $('auditList');
    if (!el) return;
    if (el.children.length) return;
    const audit = Array.isArray(job.audit) ? job.audit : (Array.isArray(job.audit_json) ? job.audit_json : []);
    if (!audit.length) { el.innerHTML = '<div class="muted">No audit entries for this job.</div>'; return; }
    const rows = audit.map((a) =>
      '<tr><td>' + fmt.escapeHtml(String(a.rule != null ? a.rule : '')) + '</td>' +
      '<td>' + fmt.escapeHtml(String(a.column != null ? a.column : '—')) + '</td>' +
      '<td>' + fmt.escapeHtml(String(a.detail != null ? a.detail : '')) + '</td>' +
      '<td class="num">' + (a.affected != null ? fmt.num(a.affected) : '') + '</td></tr>'
    ).join('');
    el.innerHTML = '<table class="data-table"><thead><tr><th>Rule</th><th>Column</th><th>Detail</th><th>Affected</th></tr></thead><tbody>' + rows + '</tbody></table>';
  }

  function ensureIssuesList(job) {
    const el = $('issuesList');
    if (!el) return;
    if (el.children.length) return;
    const issues = issuesOf(job.quality_before_json) || [];
    if (!issues.length) { el.innerHTML = '<div class="muted">No issues detected in the raw data.</div>'; return; }
    const rows = issues.map((i) =>
      '<tr><td><span class="sev sev-' + fmt.escapeHtml(String(i.severity || 'low')) + '">' +
      fmt.escapeHtml(String(i.severity || '—')) + '</span></td>' +
      '<td>' + fmt.escapeHtml(String(i.dimension || '')) + '</td>' +
      '<td>' + fmt.escapeHtml(String(i.column != null ? i.column : '—')) + '</td>' +
      '<td class="num">' + (i.count != null ? fmt.num(i.count) : '') + '</td>' +
      '<td>' + fmt.escapeHtml(String(i.message || '')) + '</td></tr>'
    ).join('');
    el.innerHTML = '<table class="data-table"><thead><tr><th>Severity</th><th>Dimension</th><th>Column</th><th>Count</th><th>Message</th></tr></thead><tbody>' + rows + '</tbody></table>';
  }

  /* ---------- downloads ---------- */

  const DOWNLOADS = [
    ['btnReportHtml', 'report.html'],
    ['btnReportXlsx', 'report.xlsx'],
    ['btnCleanCsv', 'clean.csv'],
  ];

  function setupDownloads(job) {
    const id = encodeURIComponent(job.id);
    for (const [bid, path] of DOWNLOADS) {
      const el = $(bid);
      if (!el) continue;
      const url = '/api/jobs/' + id + '/' + path;
      el.dataset.downloadUrl = url;
      if (el.tagName === 'A') el.href = url;
    }
  }

  function bindDownloadClicks() {
    for (const [bid] of DOWNLOADS) {
      const el = $(bid);
      if (!el) continue;
      el.addEventListener('click', (e) => {
        const url = el.dataset.downloadUrl;
        if (url && el.tagName !== 'A') {
          e.preventDefault();
          window.location.assign(url);
        }
      });
    }
  }

  /* ---------- load one job ---------- */

  async function loadJob(id) {
    if (!id) return;
    state.showLoading(true);
    try {
      const job = await api.get('/api/jobs/' + encodeURIComponent(id));
      let summary = null;
      try {
        summary = await api.get('/api/jobs/' + encodeURIComponent(id) + '/summary');
      } catch (e) { summary = null; } // A8 charts can fall back to job payload
      state.setJob(job);
      hideEmpty();
      const sel = $('jobSelect');
      if (sel) sel.value = id;
      renderKpis(job);
      renderPreviewTabs();
      await loadPreview();
      safeRender('quality', job, summary);
      safeRender('charts', job, summary);
      safeRender('report', job, summary);
      ensureAuditList(job);
      ensureIssuesList(job);
      setupDownloads(job);
    } catch (e) {
      state.notify('Failed to load job: ' + e.message, 'error');
    } finally {
      state.showLoading(false);
    }
  }

  /* ---------- init ---------- */

  document.addEventListener('DOMContentLoaded', () => {
    if (!window.DCR || !window.DCR.fmt || !window.DCR.api || !window.DCR.state) {
      console.error('DCR globals missing — check script order: format, api, state must load before app.');
      return;
    }
    fmt = window.DCR.fmt;
    api = window.DCR.api;
    state = window.DCR.state;

    initTheme();

    const bTheme = $('btnTheme'); if (bTheme) bTheme.addEventListener('click', toggleTheme);
    const bDemo = $('btnDemo'); if (bDemo) bDemo.addEventListener('click', runDemo);
    const bEmptyDemo = $('emptyDemoBtn'); if (bEmptyDemo) bEmptyDemo.addEventListener('click', runDemo);
    const bUpload = $('btnUpload'); if (bUpload) bUpload.addEventListener('click', openUpload);
    const bClose = $('uploadClose'); if (bClose) bClose.addEventListener('click', closeUpload);
    const form = $('uploadForm'); if (form) form.addEventListener('submit', submitUpload);
    const modal = $('uploadModal');
    if (modal) modal.addEventListener('click', (e) => { if (e.target === modal) closeUpload(); });
    const sel = $('jobSelect');
    if (sel) sel.addEventListener('change', (e) => { if (e.target.value) loadJob(e.target.value); });
    const bDel = $('btnDeleteJob'); if (bDel) bDel.addEventListener('click', deleteCurrentJob);

    bindDropZone();
    bindPreviewTabs();
    bindDownloadClicks();

    (async () => {
      const jobs = await refreshJobs();
      if (jobs && jobs.length) await loadJob(jobs[0].id);
      else showEmpty();
    })();
  });
})();
