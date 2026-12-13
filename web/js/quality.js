/* quality.js — agent A8.
 * Renders the overall quality gauges (#gaugeBefore / #gaugeAfter), the five
 * dimension cards (#qualityGrid) and the pre-cleaning issues table (#issuesList).
 * Loaded after vendor/echarts.min.js and after format/api/state, before app.js.
 * Exposes window.DCR.quality = { render(job, summary) }.
 * Defensive: every lookup is guarded; missing echarts falls back to plain text.
 */
(function () {
  'use strict';
  window.DCR = window.DCR || {};

  var DIMENSIONS = ['completeness', 'uniqueness', 'consistency', 'validity', 'accuracy'];
  var SEV_KEY = { high: 'bad', medium: 'warn', low: 'accent2' };
  var lastJob = null;
  var lastSummary = null;

  function $(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function cssVar(name, fallback) {
    try {
      var v = getComputedStyle(document.documentElement).getPropertyValue(name);
      v = (v || '').trim();
      return v || fallback;
    } catch (e) { return fallback; }
  }

  function theme() {
    return {
      text: cssVar('--text', '#e8eaf2'),
      muted: cssVar('--muted', '#8b90a7'),
      border: cssVar('--border', 'rgba(255,255,255,0.08)'),
      panel: cssVar('--panel', '#171a26'),
      accent: cssVar('--accent', '#6c8cff'),
      accent2: cssVar('--accent-2', '#22d3ee'),
      good: cssVar('--good', '#34d399'),
      bad: cssVar('--bad', '#f87171'),
      warn: cssVar('--warn', '#fbbf24'),
      radius: cssVar('--radius', '12px')
    };
  }

  /* Normalize a 0..1 fraction or a 0..100 number to a 0..100 percent number. */
  function pct100(v) {
    var n = Number(v);
    if (!isFinite(n)) return 0;
    return n <= 1 ? n * 100 : n;
  }

  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

  function cap(s) { s = String(s || ''); return s.charAt(0).toUpperCase() + s.slice(1); }

  /* Accept both job.quality_before_json (object) and job.quality_before (scalar). */
  function qualityOf(job, side) {
    if (!job) return null;
    var key = side === 'after' ? 'quality_after_json' : 'quality_before_json';
    var q = job[key];
    if (q && typeof q === 'object') return q;
    var scalarKey = side === 'after' ? 'quality_after' : 'quality_before';
    if (typeof job[scalarKey] === 'number') {
      return { overall: job[scalarKey], dimensions: {}, issues: [], column_stats: {} };
    }
    return null;
  }

  function scoreColor(v, t) { return v >= 80 ? t.good : v >= 50 ? t.warn : t.bad; }

  function initGauge(el) {
    if (!el || !window.echarts || !window.echarts.init) return null;
    if (!el.clientWidth || !el.clientHeight) el.style.minHeight = '220px';
    if (window.echarts.getInstanceByDom) {
      var old = window.echarts.getInstanceByDom(el);
      if (old) old.dispose();
    }
    return window.echarts.init(el);
  }

  function gaugeOption(value, label, t) {
    return {
      backgroundColor: 'transparent',
      series: [{
        type: 'gauge',
        min: 0, max: 100,
        startAngle: 225, endAngle: -45,
        progress: { show: true, width: 14, roundCap: true, itemStyle: { color: scoreColor(value, t) } },
        axisLine: { roundCap: true, lineStyle: { width: 14, color: [[1, t.border]] } },
        pointer: { show: false },
        axisTick: { show: false },
        splitLine: { length: 10, lineStyle: { color: t.muted, width: 2 } },
        axisLabel: { distance: 16, color: t.muted, fontSize: 10 },
        anchor: { show: false },
        title: { show: true, offsetCenter: [0, '34%'], fontSize: 12, color: t.muted },
        detail: {
          offsetCenter: [0, '2%'], fontSize: 30, fontWeight: 700, color: t.text,
          formatter: function (v) { return Math.round(v); }
        },
        data: [{ value: clamp(value, 0, 100), name: label }]
      }]
    };
  }

  function renderGauge(elId, q, label) {
    var el = $(elId);
    if (!el) return;
    var t = theme();
    var value = q ? pct100(q.overall) : 0;
    var chart = initGauge(el);
    if (!chart) {
      /* echarts unavailable: plain-text fallback so the score is still visible */
      el.innerHTML =
        '<div style="display:flex;flex-direction:column;align-items:center;justify-content:center;' +
        'min-height:200px;height:100%;color:' + t.text + '">' +
        '<div style="font-size:32px;font-weight:700;color:' + scoreColor(value, t) + '">' + Math.round(value) + '</div>' +
        '<div style="font-size:12px;color:' + t.muted + '">' + esc(label) + ' (0-100)</div></div>';
      return;
    }
    chart.setOption(gaugeOption(value, label, t));
  }

  function barRow(label, v, color, t) {
    return '<div style="display:flex;align-items:center;gap:8px;margin-top:6px">' +
      '<span style="width:44px;flex:none;font-size:11px;color:' + t.muted + '">' + esc(label) + '</span>' +
      '<div style="flex:1;height:8px;border-radius:99px;background:' + t.border + ';overflow:hidden">' +
      '<div style="height:100%;width:' + clamp(v, 0, 100).toFixed(1) + '%;background:' + color + ';border-radius:99px"></div>' +
      '</div>' +
      '<span style="width:52px;flex:none;text-align:right;font-size:11px;color:' + t.text + '">' + v.toFixed(1) + '%</span>' +
      '</div>';
  }

  function dimCard(name, before, after, t) {
    var b = pct100(before);
    var a = pct100(after);
    var delta = a - b;
    var deltaColor = delta >= 0 ? t.good : t.bad;
    var deltaText = (delta >= 0 ? '+' : '') + delta.toFixed(1) + ' pts';
    return '<div style="background:' + t.panel + ';border:1px solid ' + t.border + ';border-radius:' + t.radius + ';padding:12px 14px">' +
      '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px">' +
      '<span style="font-size:13px;font-weight:600;color:' + t.text + '">' + esc(cap(name)) + '</span>' +
      '<span style="font-size:11px;font-weight:700;color:' + deltaColor + '">' + esc(deltaText) + '</span>' +
      '</div>' +
      barRow('Before', b, scoreColor(b, t), t) +
      barRow('After', a, scoreColor(a, t), t) +
      '</div>';
  }

  function renderGrid(job) {
    var el = $('qualityGrid');
    if (!el) return;
    var qb = qualityOf(job, 'before');
    var qa = qualityOf(job, 'after');
    if (!qb && !qa) { el.innerHTML = ''; return; }
    var t = theme();
    var dimsB = (qb && qb.dimensions) || {};
    var dimsA = (qa && qa.dimensions) || {};
    el.innerHTML = DIMENSIONS.map(function (d) {
      return dimCard(d, dimsB[d], dimsA[d], t);
    }).join('');
    /* layout fallback only if styles.css left the container unstyled */
    try {
      if (getComputedStyle(el).display === 'block') {
        el.style.display = 'grid';
        el.style.gridTemplateColumns = 'repeat(auto-fit, minmax(180px, 1fr))';
        el.style.gap = '12px';
      }
    } catch (e) { /* ignore */ }
  }

  function th(label, t, alignRight) {
    return '<th style="text-align:' + (alignRight ? 'right' : 'left') + ';padding:8px 10px;font-size:11px;' +
      'text-transform:uppercase;letter-spacing:.04em;color:' + t.muted + ';border-bottom:1px solid ' + t.border + '">' +
      esc(label) + '</th>';
  }

  function renderIssues(job) {
    var el = $('issuesList');
    if (!el) return;
    var t = theme();
    var qb = qualityOf(job, 'before');
    var issues = (qb && Array.isArray(qb.issues)) ? qb.issues : [];
    var html = '<h3 style="margin:0 0 10px;font-size:14px;font-weight:600;color:' + t.text + '">' +
      'Issues detected (before cleaning)</h3>';
    if (!issues.length) {
      html += '<div style="color:' + t.muted + ';font-size:13px;padding:6px 0">No issues detected in the raw data.</div>';
    } else {
      html += '<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:13px">' +
        '<thead><tr>' + th('Severity', t) + th('Dimension', t) + th('Column', t) + th('Count', t, true) + th('Message', t) + '</tr></thead><tbody>';
      for (var i = 0; i < issues.length; i++) {
        var iss = issues[i] || {};
        var sev = String(iss.severity || 'low').toLowerCase();
        var color = t[SEV_KEY[sev] || 'accent2'] || t.accent2;
        var count = iss.count == null ? '—' : Number(iss.count).toLocaleString();
        html += '<tr style="border-top:1px solid ' + t.border + '">' +
          '<td style="padding:8px 10px;white-space:nowrap"><span style="display:inline-block;padding:2px 10px;border-radius:99px;' +
          'font-size:11px;font-weight:700;color:#10131c;background:' + color + '">' + esc(sev) + '</span></td>' +
          '<td style="padding:8px 10px;color:' + t.muted + '">' + esc(iss.dimension || '—') + '</td>' +
          '<td style="padding:8px 10px;color:' + t.text + '">' + esc(iss.column || '—') + '</td>' +
          '<td style="padding:8px 10px;color:' + t.text + ';text-align:right">' + esc(count) + '</td>' +
          '<td style="padding:8px 10px;color:' + t.muted + '">' + esc(iss.message || '') + '</td>' +
          '</tr>';
      }
      html += '</tbody></table></div>';
    }
    el.innerHTML = html;
  }

  function _render(job, summary) {
    var qb = qualityOf(job, 'before');
    var qa = qualityOf(job, 'after');
    renderGauge('gaugeBefore', qb, 'Before cleaning');
    renderGauge('gaugeAfter', qa, 'After cleaning');
    renderGrid(job);
    renderIssues(job);
  }

  function render(job, summary) {
    lastJob = job || null;
    lastSummary = summary || null;
    _render(lastJob, lastSummary);
  }

  /* Re-render on theme toggle ([data-theme] on <html>) and on window resize. */
  if (window.MutationObserver && document.documentElement) {
    new window.MutationObserver(function () {
      if (lastJob) _render(lastJob, lastSummary);
    }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }
  window.addEventListener('resize', function () {
    if (!window.echarts || !window.echarts.getInstanceByDom) return;
    ['gaugeBefore', 'gaugeAfter'].forEach(function (id) {
      var el = $(id);
      if (el) {
        var c = window.echarts.getInstanceByDom(el);
        if (c) c.resize();
      }
    });
  });

  window.DCR.quality = { render: render };
})();
