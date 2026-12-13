"""HTML + Excel report generation for cleaned-data jobs.

Owned by A4. Only this file may be edited by A4. Imports app.config and
app.store (frozen). Never edits frozen files.

Public API:
    generate_report(job_id, raw_df, clean_df, quality_before, quality_after, audit)
        -> {"html_path": str, "xlsx_path": str, "summary": dict}
"""

from __future__ import annotations

import html
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from app import config, store

__all__ = ["generate_report"]

# ---- small defensive helpers ------------------------------------------------

def _is_df(obj: Any) -> bool:
    return isinstance(obj, pd.DataFrame)


def _safe_df(obj: Any) -> pd.DataFrame:
    return obj if _is_df(obj) else pd.DataFrame()


def _num(v: Any, default: float = 0.0) -> float:
    try:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _int(v: Any, default: int = 0) -> int:
    try:
        if v is None:
            return default
        return int(v)
    except (TypeError, ValueError):
        return default


def _qget(q: Any, key: str, default: Any = 0) -> Any:
    if not isinstance(q, dict):
        return default
    return q.get(key, default)


def _issues(q: Any) -> list[dict]:
    if not isinstance(q, dict):
        return []
    issues = q.get("issues")
    return issues if isinstance(issues, list) else []


def _esc(text: Any) -> str:
    return html.escape("" if text is None else str(text), quote=True)


def _fmt_int(v: Any) -> str:
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return str(v) if v is not None else "0"


def _cell_val(v: Any) -> Any:
    """Coerce a dataframe cell into an xlsxwriter-safe value (NaN/Inf -> None)."""
    if v is None:
        return None
    try:
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return None
    except (TypeError, ValueError):
        pass
    return v


def _fmt_pct(v: Any) -> str:
    try:
        return f"{float(v):.1f}%"
    except (TypeError, ValueError):
        return "0.0%"


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


# ---- job meta lookup (defensive) -------------------------------------------

def _job_meta(job_id: str) -> dict[str, str]:
    """Best-effort name/source/created_at from the store; defaults otherwise."""
    try:
        job = store.get_job(job_id)
    except Exception:
        job = None
    if isinstance(job, dict):
        return {
            "name": job.get("name") or job_id,
            "source": job.get("source") or "",
            "created_at": job.get("created_at") or "",
        }
    return {"name": job_id, "source": "", "created_at": ""}


# ---- categorical detection + top values ------------------------------------

def _categorical_columns(df: pd.DataFrame) -> list[str]:
    """Text-like columns (object / StringDtype / category / bool)."""
    if df is None or df.shape[1] == 0:
        return []
    import pandas.api.types as ptypes

    cats: list[str] = []
    for c in df.columns:
        try:
            dtype = df[c].dtype
        except Exception:
            continue
        if ptypes.is_string_dtype(dtype) or str(dtype) == "category" or dtype == bool:
            cats.append(c)
    # Rank by cardinality (more distinctive first), stable for ties.
    def nunique(c: str) -> int:
        try:
            return int(df[c].nunique(dropna=True))
        except Exception:
            return 0

    cats.sort(key=nunique, reverse=True)
    return cats


def _top_values(df: pd.DataFrame, col: str, limit: int = 8) -> list[tuple[str, int]]:
    try:
        vc = df[col].astype(str).value_counts(dropna=True)
    except Exception:
        return []
    pairs: list[tuple[str, int]] = []
    for label, cnt in vc.head(limit).items():
        pairs.append((_esc(label), int(cnt)))
    return pairs


def _top_columns(df: pd.DataFrame, n_cols: int = 3, n_values: int = 8) -> dict[str, list[tuple[str, int]]]:
    result: dict[str, list[tuple[str, int]]] = {}
    for col in _categorical_columns(df)[:n_cols]:
        result[str(col)] = _top_values(df, col, limit=n_values)
    return result


# ---- SVG bar chart ----------------------------------------------------------

def _svg_bar_chart(
    title: str,
    pairs: list[tuple[str, int]],
    width: int = 520,
    height: int = 170,
) -> str:
    """Inline SVG bar chart (no JS, no external assets)."""
    if not pairs:
        labels, values = [""], [0]
    else:
        labels = [p[0] for p in pairs]
        values = [p[1] for p in pairs]
    max_v = max(values) if values else 0
    bar_w = max(40, (width - 140) // max(len(labels), 1))
    gap = 14
    parts: list[str] = [
        f'<svg width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" '
        'role="img" aria-label="{esc_title}">'.format(esc_title=_esc(title)),
        f'<rect width="{width}" height="{height}" fill="#ffffff" rx="6" />',
        f'<text x="{width // 2}" y="24" text-anchor="middle" font-family="system-ui,Segoe UI,sans-serif" '
        'font-size="14" font-weight="600" fill="#1f2937">{esc_title}</text>',
    ]
    if max_v <= 0:
        parts.append(
            f'<text x="{width // 2}" y="{height // 2 + 5}" text-anchor="middle" '
            'font-family="system-ui,Segoe UI,sans-serif" font-size="13" fill="#6b7280">No data</text>'
        )
    else:
        scale = (height - 70) / max_v
        for i, (label, value) in enumerate(zip(labels, values)):
            x = 60 + i * (bar_w + gap)
            bh = max(6, value * scale)
            y = height - 40 - bh
            parts.append(
                f'<rect x="{x}" y="{y}" width="{bar_w}" height="{bh}" '
                'fill="#2563eb" rx="2" />'
            )
            parts.append(
                f'<text x="{x + bar_w / 2}" y="{height - 26}" text-anchor="middle" '
                'font-family="system-ui,Segoe UI,sans-serif" font-size="11" fill="#1f2937">{esc_label}</text>'
                .format(esc_label=_esc(label[:18]))
            )
            parts.append(
                f'<text x="{x + bar_w / 2}" y="{y - 6}" text-anchor="middle" '
                'font-family="system-ui,Segoe UI,sans-serif" font-size="10" fill="#6b7280">{value}</text>'
            )
    parts.append("</svg>")
    return "\n".join(parts)


# ---- HTML report ------------------------------------------------------------

def _html_report(
    job_id: str,
    meta: dict[str, str],
    rows_before: int,
    rows_after: int,
    rows_removed: int,
    qb: dict,
    qa: dict,
    issues_before: list[dict],
    issues_after: list[dict],
    audit: list[dict],
    top_columns: dict[str, list[tuple[str, int]]],
    generated_at: str,
) -> str:
    qb_overall = _num(_qget(qb, "overall", 0))
    qa_overall = _num(_qget(qa, "overall", 0))
    delta = qa_overall - qb_overall

    bdims = _qget(qb, "dimensions", {}) or {}
    adims = _qget(qa, "dimensions", {}) or {}
    dims = ["completeness", "uniqueness", "consistency", "validity", "accuracy"]
    dim_labels = {
        "completeness": "Completeness",
        "uniqueness": "Uniqueness",
        "consistency": "Consistency",
        "validity": "Validity",
        "accuracy": "Accuracy",
    }

    # KPI rows
    kpi_rows = [
        ("Rows before", _fmt_int(rows_before), _fmt_int(rows_before)),
        ("Rows after", _fmt_int(rows_after), _fmt_int(rows_after)),
        ("Rows removed", _fmt_int(rows_removed), _fmt_int(rows_removed)),
        ("Quality overall", _fmt_pct(qb_overall * 100), _fmt_pct(qa_overall * 100)),
        ("Quality delta", f"{delta:+.1f} pts", f"{delta:+.1f} pts"),
        ("Issues fixed", _fmt_int(max(0, len(issues_before) - len(issues_after))), _fmt_int(max(0, len(issues_before) - len(issues_after)))),
    ]
    kpi_html = "\n".join(
        f"<tr><td>{_esc(k)}</td><td class='before'>{_esc(before)}</td><td class='after'>{_esc(after)}</td></tr>"
        for k, before, after in kpi_rows
    )

    # Dimension bars (before vs after)
    bar_html = []
    for d in dims:
        b = _num(bdims.get(d, 0)) * 100
        a = _num(adims.get(d, 0)) * 100
        bar_html.append(
            f"<tr>"
            f"<td>{_esc(dim_labels[d])}</td>"
            f"<td class='dim-cell'><div class='bar-track'><div class='bar bar-before' style='width:{b:.1f}%'></div>"
            f"<span class='bar-val'>{b:.1f}%</span></div></td>"
            f"<td class='dim-cell'><div class='bar-track'><div class='bar bar-after' style='width:{a:.1f}%'></div>"
            f"<span class='bar-val'>{a:.1f}%</span></div></td>"
            f"</tr>"
        )
    dims_html = "\n".join(bar_html)

    # Issues table
    def issue_rows(issues: list[dict]) -> str:
        out = []
        for it in issues:
            if not isinstance(it, dict):
                continue
            out.append(
                f"<tr>"
                f"<td>{_esc(it.get('severity',''))}</td>"
                f"<td>{_esc(it.get('dimension',''))}</td>"
                f"<td>{_esc(it.get('column',''))}</td>"
                f"<td>{_fmt_int(it.get('count',0))}</td>"
                f"<td>{_esc(it.get('message',''))}</td>"
                f"</tr>"
            )
        return "\n".join(out) or "<tr><td colspan='5' class='muted'>None recorded.</td></tr>"

    # Audit log table
    def audit_rows(audit_list: list[dict]) -> str:
        out = []
        for a in audit_list:
            if not isinstance(a, dict):
                continue
            out.append(
                f"<tr>"
                f"<td>{_esc(a.get('rule',''))}</td>"
                f"<td>{_esc(a.get('column',''))}</td>"
                f"<td>{_fmt_int(a.get('affected',0))}</td>"
                f"<td>{_esc(a.get('detail',''))}</td>"
                f"</tr>"
            )
        return "\n".join(out) or "<tr><td colspan='4' class='muted'>No audit entries.</td></tr>"

    # Top category charts
    chart_blocks = []
    for col, pairs in top_columns.items():
        chart_blocks.append(
            f"<div class='chart-card'><h4>{_esc(col)}</h4>{_svg_bar_chart(f'Top values — {_esc(col)}', pairs)}</div>"
        )
    charts_html = "\n".join(chart_blocks) or "<p class='muted'>No categorical columns found.</p>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Data Cleaning Report — {_esc(job_id)}</title>
<style>
  :root{{
    --bg:#f3f4f6; --panel:#ffffff; --border:#e5e7eb; --text:#111827;
    --muted:#6b7280; --accent:#2563eb; --accent-2:#1d4ed8; --good:#16a34a;
    --bad:#dc2626; --warn:#d97706; --radius:8px;
  }}
  *{{box-sizing:border-box}}
  body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; color:var(--text);
       background:var(--bg); margin:0; padding:24px; line-height:1.5}}
  .wrap{{max-width:1100px; margin:0 auto}}
  header{{background:var(--panel); border:1px solid var(--border); border-radius:var(--radius);
         padding:20px 24px; margin-bottom:18px; display:flex; justify-content:space-between; align-items:flex-start; gap:16px}}
  .job-title{{font-size:20px; font-weight:700; letter-spacing:-0.4px}}
  .job-meta{{font-size:13px; color:var(--muted)}}
  .meta-chip{{font-size:12px; padding:2px 8px; border-radius:999px; background:#eef2ff;
             color:#1d4ed8; border:1px solid #bfdbfe}}
  h2{{font-size:15px; margin:24px 0 10px; color:var(--text); border-bottom:2px solid var(--border);
     padding-bottom:6px}}
  table{{width:100%; border-collapse:collapse; background:var(--panel); border:1px solid var(--border);
         border-radius:var(--radius); overflow:hidden; margin-bottom:16px}}
  th,td{{padding:8px 12px; text-align:left; border-bottom:1px solid var(--border); font-size:13px}}
  th{{background:#f9fafb; font-weight:600; color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.4px}}
  tr:last-child td{{border-bottom:none}}
  tr:hover td{{background:#f3f4f6}}
  .before{{color:var(--muted)}}.after{{font-weight:600; color:var(--accent-2)}}
  .delta-pos{{color:var(--good)}}.delta-neg{{color:var(--bad)}}
  .dim-cell{{width:33%}}
  .bar-track{{height:14px; background:#e5e7eb; border-radius:7px; width:100%; position:relative; overflow:hidden}}
  .bar{{height:100%; border-radius:7px}}
  .bar-before{{background:#cbd5e1}}.bar-after{{background:var(--accent)}}
  .bar-val{{position:absolute; right:6px; top:50%; transform:translateY(-50%); font-size:11px;
           font-weight:700; color:var(--muted); white-space:nowrap}}
  .muted{{color:var(--muted); font-size:12px}}
  .chart-card{{background:var(--panel); border:1px solid var(--border); border-radius:var(--radius);
               padding:14px 16px; margin-bottom:16px}}
  footer{{margin-top:30px; padding-top:16px; border-top:1px solid var(--border);
         font-size:12px; color:var(--muted)}}
  .grid2{{display:grid; grid-template-columns:1fr 1fr; gap:16px}}
  @media (max-width:768px){{.grid2{{grid-template-columns:1fr}} body{{padding:12px}}}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <div class="job-title">Data Cleaning Report</div>
      <div class="job-meta">
        <strong>Job:</strong> {_esc(meta['name'])}&nbsp;|&nbsp;
        <strong>ID:</strong> {_esc(job_id)}&nbsp;|&nbsp;
        <strong>Source:</strong> {_esc(meta['source'])}&nbsp;|&nbsp;
        <strong>Generated:</strong> {_esc(generated_at)}
      </div>
    </div>
    <span class="meta-chip">CLEANED</span>
  </header>

  <h2>Key metrics</h2>
  <table>
    <thead><tr><th>Metric</th><th>Before</th><th>After</th></tr></thead>
    <tbody>{kpi_html}</tbody>
  </table>

  <div class="grid2">
    <div>
      <h2>Quality dimension bars</h2>
      <table>
        <thead><tr><th>Dimension</th><th>Before</th><th>After</th></tr></thead>
        <tbody>{dims_html}</tbody>
      </table>
    </div>
    <div>
      <h2>Issues</h2>
      <table>
        <thead><tr><th>Severity</th><th>Dimension</th><th>Column</th><th>Count</th><th>Message</th></tr></thead>
        <tbody>{issue_rows(issues_before)}</tbody>
      </table>
      <p class="muted" style="margin-top:8px">{_fmt_int(len(issues_before))} issue(s) before cleaning ·
         {_fmt_int(len(issues_after))} after.</p>
    </div>
  </div>

  <h2>Cleaning audit log</h2>
  <table>
    <thead><tr><th>Rule</th><th>Column</th><th>Affected</th><th>Detail</th></tr></thead>
    <tbody>{audit_rows(audit)}</tbody>
  </table>

  <h2>Top category values</h2>
  <div class="grid2">{charts_html}</div>

  <footer>
    Data Cleaning &amp; Reporting Automation · Job {_esc(job_id)} · Generated {_esc(generated_at)} UTC
  </footer>
</div>
</body>
</html>"""


# ---- XLSX report ------------------------------------------------------------

def _xlsx_report(
    path: Path,
    job_id: str,
    meta: dict[str, str],
    rows_before: int,
    rows_after: int,
    rows_removed: int,
    qb: dict,
    qa: dict,
    issues_before: list[dict],
    issues_after: list[dict],
    audit: list[dict],
    raw_df: pd.DataFrame,
    clean_df: pd.DataFrame,
    generated_at: str,
) -> None:
    import xlsxwriter

    workbook = xlsxwriter.Workbook(str(path))
    title_fmt = workbook.add_format({"bold": True, "font_size": 14})
    hdr_fmt = workbook.add_format({"bold": True, "bg_color": "#dbeafe", "border": 1})
    cell_fmt = workbook.add_format({"border": 1})
    num_fmt = workbook.add_format({"border": 1, "num_format": "#,##0"})

    def write_table(ws, name, headers, rows, start_row=0):
        ws.write(start_row, 0, name, title_fmt)
        r = start_row + 2
        for c, h in enumerate(headers):
            ws.write(r, c, h, hdr_fmt)
        r += 1
        for row in rows:
            for c, val in enumerate(row):
                ws.write(r, c, _cell_val(val), cell_fmt)
            r += 1
        return r

    # ---- Summary sheet ----
    ws = workbook.add_worksheet("Summary")
    qb_overall = _num(_qget(qb, "overall", 0))
    qa_overall = _num(_qget(qa, "overall", 0))
    delta = qa_overall - qb_overall
    summary_rows = [
        ("Job ID", job_id),
        ("Job name", meta["name"]),
        ("Source", meta["source"]),
        ("Generated at", generated_at),
        ("Rows before", rows_before),
        ("Rows after", rows_after),
        ("Rows removed", rows_removed),
        ("Quality before (overall)", round(qb_overall, 4)),
        ("Quality after (overall)", round(qa_overall, 4)),
        ("Quality delta", round(delta, 4)),
        ("Issues before", len(issues_before)),
        ("Issues after", len(issues_after)),
        ("Issues fixed", max(0, len(issues_before) - len(issues_after))),
        ("Audit rules", len(audit) if isinstance(audit, list) else 0),
    ]
    for i, (k, v) in enumerate(summary_rows):
        ws.write(i, 0, k, hdr_fmt)
        ws.write(i, 1, v, cell_fmt)
    ws.set_column(0, 0, 30)
    ws.set_column(1, 1, 60)

    # ---- Quality sheet ----
    ws = workbook.add_worksheet("Quality")
    bdims = _qget(qb, "dimensions", {}) or {}
    adims = _qget(qa, "dimensions", {}) or {}
    dims = ["completeness", "uniqueness", "consistency", "validity", "accuracy"]
    labels = {"completeness": "Completeness", "uniqueness": "Uniqueness", "consistency": "Consistency",
              "validity": "Validity", "accuracy": "Accuracy"}
    q_rows = [[labels[d], round(_num(bdims.get(d, 0)), 4), round(_num(adims.get(d, 0)), 4)]
              for d in dims]
    write_table(ws, "Quality dimensions (before / after)", ["Dimension", "Before", "After"], q_rows)

    # ---- Issues sheet ----
    ws = workbook.add_worksheet("Issues")
    all_issues = []
    for src, lst in (("before", issues_before), ("after", issues_after)):
        for it in lst:
            if not isinstance(it, dict):
                continue
            all_issues.append([src, it.get("severity", ""), it.get("dimension", ""),
                               it.get("column", ""), it.get("count", 0), it.get("message", "")])
    write_table(ws, "Issues (before / after)", ["Phase", "Severity", "Dimension", "Column", "Count", "Message"], all_issues)

    # ---- Audit Log sheet ----
    ws = workbook.add_worksheet("Audit Log")
    audit_rows_x = []
    for a in (audit if isinstance(audit, list) else []):
        if not isinstance(a, dict):
            continue
        audit_rows_x.append([a.get("rule", ""), a.get("column", ""), a.get("affected", 0), a.get("detail", "")])
    write_table(ws, "Cleaning audit log", ["Rule", "Column", "Affected", "Detail"], audit_rows_x)

    # ---- Cleaned Data sheet (cap 5000) ----
    ws = workbook.add_worksheet("Cleaned Data")
    clean = _safe_df(clean_df)
    cols = [str(c) for c in clean.columns]
    r = 0
    ws.write(r, 0, "Cleaned Data (first 5000 rows)", title_fmt)
    r += 2
    for c, h in enumerate(cols):
        ws.write(r, c, h, hdr_fmt)
    r += 1
    for _, row in clean.head(5000).iterrows():
        for c, h in enumerate(cols):
            ws.write(r, c, _cell_val(row.get(h, "")), cell_fmt)
        r += 1

    # ---- Raw Sample sheet (cap 500) ----
    ws = workbook.add_worksheet("Raw Sample")
    raw = _safe_df(raw_df)
    cols = [str(c) for c in raw.columns]
    r = 0
    ws.write(r, 0, "Raw Sample (first 500 rows)", title_fmt)
    r += 2
    for c, h in enumerate(cols):
        ws.write(r, c, h, hdr_fmt)
    r += 1
    for _, row in raw.head(500).iterrows():
        for c, h in enumerate(cols):
            ws.write(r, c, _cell_val(row.get(h, "")), cell_fmt)
        r += 1

    workbook.close()


# ---- public API -------------------------------------------------------------

def generate_report(job_id: str, raw_df, clean_df, quality_before: dict, quality_after: dict, audit: list) -> dict:
    """Build a standalone HTML report + an xlsx workbook for a cleaned job.

    Writes files under config.OUTPUT_DIR / job_id / ("report.html", "report.xlsx")
    and returns {"html_path", "xlsx_path", "summary"} with absolute path strings.
    All inputs are treated defensively: missing keys / wrong types -> defaults.
    """
    job_id = str(job_id)
    raw_df = _safe_df(raw_df)
    clean_df = _safe_df(clean_df)
    qb = quality_before if isinstance(quality_before, dict) else {}
    qa = quality_after if isinstance(quality_after, dict) else {}
    audit = audit if isinstance(audit, list) else []

    meta = _job_meta(job_id)
    generated_at = _iso_now()

    rows_before = int(len(raw_df))
    rows_after = int(len(clean_df))
    rows_removed = max(0, rows_before - rows_after)

    issues_before = _issues(qb)
    issues_after = _issues(qa)
    issues_fixed = max(0, len(issues_before) - len(issues_after))

    qb_overall = _num(_qget(qb, "overall", 0))
    qa_overall = _num(_qget(qa, "overall", 0))
    delta = qa_overall - qb_overall

    top_columns = _top_columns(clean_df, n_cols=3, n_values=8)
    top_columns_summary = {k: [{"value": v, "count": c} for v, c in pairs] for k, pairs in top_columns.items()}

    summary = {
        "job_id": job_id,
        "rows_before": rows_before,
        "rows_after": rows_after,
        "rows_removed": rows_removed,
        "quality_before": round(qb_overall, 4),
        "quality_after": round(qa_overall, 4),
        "delta": round(delta, 4),
        "issues_fixed": issues_fixed,
        "audit_rules": len(audit),
        "generated_at": generated_at,
        "top_columns": top_columns_summary,
    }

    out_dir = config.OUTPUT_DIR / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "report.html"
    xlsx_path = out_dir / "report.xlsx"

    html_text = _html_report(
        job_id, meta, rows_before, rows_after, rows_removed,
        qb, qa, issues_before, issues_after, audit, top_columns, generated_at,
    )
    html_path.write_text(html_text, encoding="utf-8")

    _xlsx_report(
        xlsx_path, job_id, meta, rows_before, rows_after, rows_removed,
        qb, qa, issues_before, issues_after, audit, raw_df, clean_df, generated_at,
    )

    return {
        "html_path": str(html_path.resolve()),
        "xlsx_path": str(xlsx_path.resolve()),
        "summary_json": summary,
        "summary": summary,
    }
