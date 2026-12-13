/* format.js — display formatting helpers. Exposes window.DCR.fmt */
(function () {
  'use strict';

  const fmt = {
    /* HTML-escape a value for safe interpolation into innerHTML. */
    escapeHtml(s) {
      return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, (c) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
      }[c]));
    },

    /* Locale number with Indian digit grouping (en-IN). Null/NaN -> em dash. */
    num(n, digits) {
      if (n === null || n === undefined || n === '' || Number.isNaN(Number(n))) return '—';
      const d = digits === undefined ? (Number.isInteger(Number(n)) ? 0 : 2) : digits;
      return Number(n).toLocaleString('en-IN', { minimumFractionDigits: d, maximumFractionDigits: d });
    },

    /* Currency amount, symbol defaults to ₹ (override per call). */
    money(n, digits = 2, symbol = '₹') {
      if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
      return symbol + fmt.num(n, digits);
    },

    /* Fraction 0..1 -> "79.8%". Null -> em dash. */
    pct(x, digits = 1) {
      if (x === null || x === undefined || Number.isNaN(Number(x))) return '—';
      return (Number(x) * 100).toFixed(digits) + '%';
    },

    /* ISO-ish string -> "13 Dec 2026, 14:32". Unparseable -> raw string. */
    date(s) {
      if (!s) return '—';
      const d = new Date(s);
      if (Number.isNaN(d.getTime())) return String(s);
      return d.toLocaleString('en-GB', {
        day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
      });
    },

    /* Bytes -> human readable (1024 base). */
    bytes(n) {
      if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
      const units = ['B', 'KB', 'MB', 'GB', 'TB'];
      let v = Number(n); let i = 0;
      while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
      return (i === 0 ? fmt.num(v, 0) : v.toFixed(1)) + ' ' + units[i];
    },

    /* Colored +/- delta of a-b (HTML span, classes pos/neg/zero). */
    delta(a, b, digits = 2) {
      if (a === null || a === undefined || b === null || b === undefined) return '<span class="delta zero">—</span>';
      const d = Number(a) - Number(b);
      const cls = d > 1e-12 ? 'pos' : d < -1e-12 ? 'neg' : 'zero';
      const sign = d > 1e-12 ? '+' : d < -1e-12 ? '−' : '±';
      return '<span class="delta ' + cls + '">' + sign + fmt.num(Math.abs(d), digits) + '</span>';
    },

    /* Colored delta of two fractions, in percentage points. */
    deltaPct(a, b, digits = 1) {
      if (a === null || a === undefined || b === null || b === undefined) return '<span class="delta zero">—</span>';
      const d = (Number(a) - Number(b)) * 100;
      const cls = d > 1e-9 ? 'pos' : d < -1e-9 ? 'neg' : 'zero';
      const sign = d > 1e-9 ? '+' : d < -1e-9 ? '−' : '±';
      return '<span class="delta ' + cls + '">' + sign + Math.abs(d).toFixed(digits) + ' pts</span>';
    },

    /* Yes/No badge. */
    bool(v) {
      return v ? '<span class="bool yes">Yes</span>' : '<span class="bool no">No</span>';
    },

    /* Truncate with ellipsis. */
    truncate(s, n = 40) {
      const str = String(s === null || s === undefined ? '' : s);
      return str.length > n ? str.slice(0, Math.max(0, n - 1)) + '…' : str;
    },
  };

  window.DCR = window.DCR || {};
  window.DCR.fmt = fmt;
})();
