/* state.js — shared UI state, theme (localStorage 'dcr-theme'), toast (#toast)
   and loading overlay (#loading). Exposes window.DCR.state */
(function () {
  'use strict';

  const THEME_KEY = 'dcr-theme';

  const state = {
    currentJob: null,
    previewSide: 'raw',   // 'raw' | 'clean'
    previewLimit: 50,
    jobs: [],
    theme: 'dark',
    _toastTimer: null,

    setJob(job) { state.currentJob = job; },

    /* GET /api/jobs -> cached in state.jobs, returns the list. */
    async refreshJobs() {
      const data = await window.DCR.api.get('/api/jobs');
      state.jobs = Array.isArray(data) ? data : (data && Array.isArray(data.jobs) ? data.jobs : []);
      return state.jobs;
    },

    getTheme() { return localStorage.getItem(THEME_KEY) || 'dark'; },
    setTheme(t) {
      state.theme = t;
      try { localStorage.setItem(THEME_KEY, t); } catch (e) { /* storage unavailable */ }
      document.documentElement.dataset.theme = t;
    },
    applyTheme() {
      const t = state.getTheme();
      state.theme = t;
      document.documentElement.dataset.theme = t;
    },

    /* Toast message; type is one of info|success|error|warn (styled via .show.<type>). */
    notify(msg, type = 'info') {
      const el = document.getElementById('toast');
      if (!el) { console.log('[toast]', type, msg); return; }
      el.textContent = msg;
      el.classList.remove('show', 'info', 'success', 'error', 'warn');
      el.classList.add('show', type);
      el.removeAttribute('hidden');
      clearTimeout(state._toastTimer);
      state._toastTimer = setTimeout(() => el.classList.remove('show'), 3800);
    },

    /* Loading overlay toggle (#loading gets .show). */
    showLoading(on) {
      const el = document.getElementById('loading');
      if (!el) return;
      el.classList.toggle('show', !!on);
      if (on) el.removeAttribute('hidden'); else el.setAttribute('hidden', '');
    },
  };

  window.DCR = window.DCR || {};
  window.DCR.state = state;
})();
