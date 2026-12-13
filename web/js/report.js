/* report.js — agent A8.
 * Wires the download links to the job's report endpoints and renders an optional
 * summary panel into #reportSection when that element exists.
 *   #btnReportHtml -> /api/jobs/{id}/report.html
 *   #btnReportXlsx -> /api/jobs/{id}/report.xlsx
 *   #btnCleanCsv   -> /api/jobs/{id}/clean.csv
 * Loaded after vendor/echarts.min.js and after format/api/state, before app.js.
 * Exposes window.DCR.report = { render(job, summary) }.
 * Defensive: missing elements are skipped; non-anchor buttons get a click handler.
 */
(function () {
  'use strict';
  window.DCR = window.DCR || {};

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
      radius: cssVar('--radius', '12px')
    };
  }

  function pct100(v) {
    var n = Number(v);
    if (!isFinite(n)) return null;
    return n <= 1 ? n * 100 : n;
  }

  function pickNum() {
    for (var i = 0; i < arguments.length; i++) {
      var v = Number(arguments[i]);
      if (isFinite(v)) return v;
    }
    return null;
  }

  function qualityOf(job, side) {
    if (!job) return null;
    var key = side === 'after' ? 'quality_after_json' : 'quality_before_json';
    var q = job[key];
    if (q && typeof q === 'object') return q;
    return null;
  }

  function fileStem(job) {
    var base = String((job && (job.name || job.id)) || 'report')
      .replace(/[^\w.-]+/g, '-').replace(/^-+|-+$/g, '');
    return base || 'report';
  }

  function setLink(id, url, filename) {
    var el = $(id);
    if (!el) return;
    if (el.tagName === 'A') {
      el.setAttribute('href', url);
      el.setAttribute('download', filename);
    } else {
      el.onclick = function () { window.location.href = url; };
    }
  }

  function kpi(label, valueHtml, t) {
    return '<div style="min-width:130px;padding:10px 12px;background:' + t.panel + ';border:1px solid ' + t.border +
      ';border-radius:' + t.radius + '">' +
      '<div style="font-size:11px;color:' + t.muted + ';text-transform:uppercase;letter-spacing:.04em">' + esc(label) + '</div>' +
      '<div style="font-size:16px;font-weight:600;color:' + t.text + ';margin-top:2px">' + valueHtml + '</div></div>';
  }

  function renderPanel(el, job, summary) {
    var t = theme();
    var id = job.id;
    var base = '/api/jobs/' + encodeURIComponent(id);
    var qb = qualityOf(job, 'before');
    var qa = qualityOf(job, 'after');

    var rowsBefore = pickNum(summary && summary.rows_before, job.raw_count);
    var rowsAfter = pickNum(summary && summary.rows_after, job.clean_count);
    var qBefore = pct100(pickNum(summary && summary.quality_before, qb && qb.overall, job.quality_before));
    var qAfter = pct100(pickNum(summary && summary.quality_after, qa && qa.overall, job.quality_after));
    var issB = (qb && Array.isArray(qb.issues)) ? qb.issues.length : pickNum(summary && summary.issues_before);
    var issA = (qa && Array.isArray(qa.issues)) ? qa.issues.length : pickNum(summary && summary.issues_after);

    var rowsHtml = (rowsBefore != null && rowsAfter != null)
      ? rowsBefore.toLocaleString() + ' &rarr; ' + rowsAfter.toLocaleString() +
        ' <span style="font-size:12px;color:' + t.muted + '">(' + Math.max(0, rowsBefore - rowsAfter).toLocaleString() + ' removed)</span>'
      : '&mdash;';

    var qHtml = '&mdash;';
    if (qBefore != null && qAfter != null) {
      var d = qAfter - qBefore;
      qHtml = qBefore.toFixed(1) + '% &rarr; ' + qAfter.toFixed(1) + '% ' +
        '<span style="font-size:12px;color:' + (d >= 0 ? t.good : t.bad) + '">(' + (d >= 0 ? '+' : '') + d.toFixed(1) + ' pts)</span>';
    }

    var issHtml = '&mdash;';
    if (issB != null && issA != null) {
      issHtml = issB + ' &rarr; ' + issA +
        ' <span style="font-size:12px;color:' + t.muted + '">(' + Math.max(0, issB - issA) + ' fixed)</span>';
    }

    var links = [
      { href: base + '/report.html', name: 'HTML report', desc: 'Standalone report (KPIs, quality bars, issues table, audit log, top values) — opens in a new tab.' },
      { href: base + '/report.xlsx', name: 'Excel workbook (.xlsx)', desc: 'Sheets: Summary, Quality, Issues, Audit Log, Cleaned Data, Raw Sample.' },
      { href: base + '/clean.csv', name: 'Cleaned CSV', desc: 'The full cleaned dataset as a CSV file.' }
    ];

    var html = '<h3 style="margin:0 0 12px;font-size:14px;font-weight:600;color:' + t.text + '">Report</h3>' +
      '<div style="display:flex;flex-wrap:wrap;gap:10px;margin-bottom:14px">' +
      kpi('Rows', rowsHtml, t) + kpi('Quality', qHtml, t) + kpi('Issues', issHtml, t) +
      '</div>' +
      '<div style="display:flex;flex-direction:column;gap:8px">';
    links.forEach(function (l) {
      html += '<div style="display:flex;align-items:baseline;gap:10px;flex-wrap:wrap">' +
        '<a href="' + esc(l.href) + '" target="_blank" rel="noopener" style="color:' + t.accent + ';font-size:13px;font-weight:600;text-decoration:none">' +
        esc(l.name) + '</a>' +
        '<span style="color:' + t.muted + ';font-size:12px">' + esc(l.desc) + '</span></div>';
    });
    html += '</div>';
    el.innerHTML = html;
  }

  function render(job, summary) {
    if (!job || !job.id) return;
    var id = job.id;
    var base = '/api/jobs/' + encodeURIComponent(id);
    var stem = fileStem(job);
    setLink('btnReportHtml', base + '/report.html', stem + '-report.html');
    setLink('btnReportXlsx', base + '/report.xlsx', stem + '-report.xlsx');
    setLink('btnCleanCsv', base + '/clean.csv', stem + '-clean.csv');
    var sec = $('reportSection');
    if (sec) renderPanel(sec, job, summary || null);
  }

  window.DCR.report = { render: render };
})();
