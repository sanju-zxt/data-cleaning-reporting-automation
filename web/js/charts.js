/* charts.js — agent A8.
 * ECharts visualizations:
 *   #chartColumns   — bar chart of missing_pct per column (top 12, quality_before)
 *   #chartQuality   — grouped bar, before vs after per quality dimension
 *   #chartCategories— horizontal bar of top value counts from summary.top_columns
 * Loaded after vendor/echarts.min.js and after format/api/state, before app.js.
 * Exposes window.DCR.charts = { render(job, summary), resize() }.
 * Defensive: missing elements / missing echarts / empty data are all no-ops or
 * show an inline "no data" message; instances are disposed before re-render.
 */
(function () {
  'use strict';
  window.DCR = window.DCR || {};

  var DIMENSIONS = ['completeness', 'uniqueness', 'consistency', 'validity', 'accuracy'];
  var live = {}; /* element id -> live echarts instance */
  var ro = null; /* shared ResizeObserver, created lazily */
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
      panel2: cssVar('--panel-2', '#1d2130'),
      accent: cssVar('--accent', '#6c8cff'),
      accent2: cssVar('--accent-2', '#22d3ee'),
      good: cssVar('--good', '#34d399'),
      bad: cssVar('--bad', '#f87171'),
      warn: cssVar('--warn', '#fbbf24')
    };
  }

  /* Normalize a 0..1 fraction or a 0..100 number to a 0..100 percent number. */
  function pct100(v) {
    var n = Number(v);
    if (!isFinite(n)) return 0;
    return n <= 1 ? n * 100 : n;
  }

  function cap(s) { s = String(s || ''); return s.charAt(0).toUpperCase() + s.slice(1); }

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

  function initChart(id) {
    var el = $(id);
    if (!el || !window.echarts || !window.echarts.init) return null;
    if (!el.clientWidth || !el.clientHeight) el.style.minHeight = '280px';
    if (window.echarts.getInstanceByDom) {
      var old = window.echarts.getInstanceByDom(el);
      if (old) old.dispose();
    }
    delete live[id];
    var chart = window.echarts.init(el);
    live[id] = chart;
    if (window.ResizeObserver) {
      if (!ro) ro = new window.ResizeObserver(function () { resizeAll(); });
      try { ro.observe(el); } catch (e) { /* ignore */ }
    }
    return chart;
  }

  function emptyChart(id, msg) {
    var el = $(id);
    if (!el) return;
    if (window.echarts && window.echarts.getInstanceByDom) {
      var old = window.echarts.getInstanceByDom(el);
      if (old) old.dispose();
    }
    delete live[id];
    var t = theme();
    el.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;min-height:200px;' +
      'height:100%;color:' + t.muted + ';font-size:13px">' + esc(msg) + '</div>';
  }

  function tooltip(t) {
    return {
      trigger: 'axis',
      backgroundColor: t.panel2 || t.panel,
      borderColor: t.border,
      textStyle: { color: t.text, fontSize: 12 },
      axisPointer: { type: 'shadow', shadowStyle: { color: 'rgba(128,140,180,0.10)' } }
    };
  }

  function catX(labels, t, rotate) {
    return {
      type: 'category', data: labels,
      axisLabel: { color: t.muted, fontSize: 11, rotate: rotate || 0, interval: 0 },
      axisLine: { lineStyle: { color: t.border } },
      axisTick: { show: false }
    };
  }

  function valY(t, isPct) {
    return {
      type: 'value', min: 0, max: isPct ? 100 : undefined,
      axisLabel: { color: t.muted, fontSize: 11, formatter: isPct ? '{value}%' : '{value}' },
      splitLine: { lineStyle: { color: t.border } }
    };
  }

  /* #chartColumns — missing_pct per column, top 12 by missing share. */
  function renderColumns(job) {
    var id = 'chartColumns';
    var qb = qualityOf(job, 'before');
    var stats = (qb && qb.column_stats && typeof qb.column_stats === 'object') ? qb.column_stats : {};
    var entries = Object.keys(stats).map(function (col) {
      var s = stats[col] || {};
      return { col: col, pct: pct100(s.missing_pct != null ? s.missing_pct : 0) };
    });
    entries.sort(function (a, b) { return b.pct - a.pct; });
    entries = entries.slice(0, 12);
    if (!entries.length) { emptyChart(id, 'No column stats available'); return; }
    var chart = initChart(id);
    if (!chart) return;
    var t = theme();
    var labels = entries.map(function (e) { return e.col; });
    var data = entries.map(function (e) {
      return { value: +e.pct.toFixed(1), itemStyle: { color: e.pct >= 20 ? t.bad : e.pct >= 5 ? t.warn : t.accent } };
    });
    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: tooltip(t),
      grid: { left: 8, right: 16, top: 24, bottom: 4, containLabel: true },
      xAxis: catX(labels, t, labels.length > 6 ? 45 : 0),
      yAxis: valY(t, true),
      series: [{
        type: 'bar', data: data, barMaxWidth: 28,
        itemStyle: { borderRadius: [4, 4, 0, 0] },
        label: {
          show: entries.length <= 8, position: 'top', color: t.muted, fontSize: 10,
          formatter: function (p) { return Number(p.value).toFixed(1) + '%'; }
        }
      }]
    });
  }

  /* #chartQuality — grouped bars: each dimension, before vs after (percent). */
  function renderQuality(job) {
    var id = 'chartQuality';
    var qb = qualityOf(job, 'before');
    var qa = qualityOf(job, 'after');
    var dimsB = (qb && qb.dimensions) || {};
    var dimsA = (qa && qa.dimensions) || {};
    var dims = DIMENSIONS.filter(function (d) { return d in dimsB || d in dimsA; });
    if (!dims.length) { emptyChart(id, 'No quality dimensions available'); return; }
    var chart = initChart(id);
    if (!chart) return;
    var t = theme();
    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: tooltip(t),
      legend: { data: ['Before', 'After'], textStyle: { color: t.text, fontSize: 12 }, top: 0, right: 0 },
      grid: { left: 8, right: 16, top: 36, bottom: 4, containLabel: true },
      xAxis: catX(dims.map(cap), t, 0),
      yAxis: valY(t, true),
      series: [
        {
          name: 'Before', type: 'bar', barMaxWidth: 22,
          data: dims.map(function (d) { return +pct100(dimsB[d]).toFixed(1); }),
          itemStyle: { color: t.accent, borderRadius: [4, 4, 0, 0] }
        },
        {
          name: 'After', type: 'bar', barMaxWidth: 22,
          data: dims.map(function (d) { return +pct100(dimsA[d]).toFixed(1); }),
          itemStyle: { color: t.good, borderRadius: [4, 4, 0, 0] }
        }
      ]
    });
  }

  /* First categorical column of summary.top_columns, normalized to [{label,count}]. */
  function topColumn(summary) {
    var tc = summary && summary.top_columns;
    if (!tc || typeof tc !== 'object') return null;
    var keys = Object.keys(tc);
    if (!keys.length) return null;
    var col = keys[0];
    var raw = tc[col];
    var entries = [];
    if (Array.isArray(raw)) {
      raw.forEach(function (e) {
        if (Array.isArray(e)) {
          entries.push({ label: String(e[0]), count: Number(e[1]) || 0 });
        } else if (e && typeof e === 'object') {
          var label = e.value != null ? e.value : (e.label != null ? e.label : e.name);
          var count = e.count != null ? e.count : e.n;
          entries.push({ label: String(label), count: Number(count) || 0 });
        } else if (e != null) {
          entries.push({ label: String(e), count: 1 });
        }
      });
    } else if (raw && typeof raw === 'object') {
      Object.keys(raw).forEach(function (k) {
        entries.push({ label: k, count: Number(raw[k]) || 0 });
      });
    }
    if (!entries.length) return null;
    entries.sort(function (a, b) { return b.count - a.count; });
    return { column: col, entries: entries.slice(0, 10) };
  }

  /* #chartCategories — horizontal bar of the top values of the first categorical column. */
  function renderCategories(summary) {
    var id = 'chartCategories';
    var top = topColumn(summary);
    if (!top) { emptyChart(id, 'No categorical column data in the summary'); return; }
    var chart = initChart(id);
    if (!chart) return;
    var t = theme();
    /* reverse so the largest count sits on top */
    var labels = top.entries.map(function (e) { return e.label; }).reverse();
    var values = top.entries.map(function (e) { return e.count; }).reverse();
    chart.setOption({
      backgroundColor: 'transparent',
      title: { text: 'Top values — ' + top.column, textStyle: { color: t.text, fontSize: 13, fontWeight: 600 }, top: 0, left: 0 },
      tooltip: tooltip(t),
      grid: { left: 8, right: 44, top: 34, bottom: 4, containLabel: true },
      xAxis: { type: 'value', axisLabel: { color: t.muted, fontSize: 11 }, splitLine: { lineStyle: { color: t.border } } },
      yAxis: {
        type: 'category', data: labels,
        axisLabel: { color: t.muted, fontSize: 11 },
        axisLine: { lineStyle: { color: t.border } },
        axisTick: { show: false }
      },
      series: [{
        type: 'bar', data: values, barMaxWidth: 20,
        itemStyle: { color: t.accent2, borderRadius: [0, 4, 4, 0] },
        label: { show: true, position: 'right', color: t.muted, fontSize: 10, formatter: function (p) { return Number(p.value).toLocaleString(); } }
      }]
    });
  }

  function _render(job, summary) {
    renderColumns(job);
    renderQuality(job);
    renderCategories(summary);
  }

  function render(job, summary) {
    lastJob = job || null;
    lastSummary = summary || null;
    _render(lastJob, lastSummary);
  }

  function resizeAll() {
    Object.keys(live).forEach(function (id) {
      var c = live[id];
      if (c && !(c.isDisposed && c.isDisposed())) c.resize();
    });
  }

  /* Re-render with theme-aware colors when [data-theme] flips; resize live charts. */
  if (window.MutationObserver && document.documentElement) {
    new window.MutationObserver(function () {
      if (lastJob || lastSummary) _render(lastJob, lastSummary);
    }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }
  window.addEventListener('resize', resizeAll);

  window.DCR.charts = { render: render, resize: resizeAll };
})();
