"""Report generation for the data-cleaning pipeline (agent A4 owns this file).

Public API:
    generate_report(job_id, raw_df, clean_df, quality_before, quality_after, audit) -> dict

Writes a standalone HTML report and an XLSX workbook under
``config.OUTPUT_DIR / <job_id> / ("report.html", "report.xlsx")`` and returns
``{"html_path": str, "xlsx_path": str, "summary": dict, "summary_json": dict}``
(``summary_json`` is an alias of ``summary``; A5/A10 read either key).
The summary dict is what ``GET /api/jobs/{id}/summary`` serves to the UI.

Everything is defensive: missing keys / wrong types fall back to defaults.
"""

from __future__ import annotations

import html
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import xlsxwriter

from . import config, store

DIMENSIONS = ("completeness", "uniqueness", "consistency", "validity", "accuracy")
TOP_CATEGORICAL_COLS = 3
TOP_VALUES = 8
CLEAN_ROWS_CAP = 5000
RAW_ROWS_CAP = 500
MAX_CATEGORY_CARDINALITY = 50
XLSX_CELL_LIMIT = 32000


# --------------------------------------------------------------------------- #
# Small defensive helpers
# --------------------------------------------------------------------------- #
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_id(job_id: Any) -> str:
    """Sanitize a job id for use as a path segment."""
    s = "".join(ch for ch in str(job_id) if ch.isalnum() or ch in "-_")
    return s or "job"


def _job_meta(job_id: str) -> dict[str, Any]:
    """Best-effort lookup of the job row for the report header; never raises."""
    try:
        return store.get_job(job_id) or {}
    except Exception:
        return {}


def _as_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _overall(q: Any) -> float:
    return _as_float(q.get("overall"), 0.0) if isinstance(q, dict) else 0.0


def _dims(q: Any) -> dict[str, float]:
    out = {d: 0.0 for d in DIMENSIONS}
    if isinstance(q, dict) and isinstance(q.get("dimensions"), dict):
        for d in DIMENSIONS:
            out[d] = _as_float(q["dimensions"].get(d), 0.0)
    return out


def _issues(q: Any) -> list[dict[str, Any]]:
    if isinstance(q, dict) and isinstance(q.get("issues"), list):
        return [i for i in q["issues"] if isinstance(i, dict)]
    return []


def _audit_rows(audit: Any) -> list[dict[str, Any]]:
    if isinstance(audit, list):
        return [a for a in audit if isinstance(a, dict)]
    return []


def _is_missing(v: Any) -> bool:
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return v is None


def _cell_str(v: Any) -> str:
    """Human-readable string for any dataframe cell."""
    if v is None or _is_missing(v):
        return ""
    if isinstance(v, (pd.Timestamp, datetime)):
        return v.isoformat(sep=" ", timespec="seconds")
    if hasattr(v, "item"):  # numpy scalar -> python scalar
        try:
            v = v.item()
        except (ValueError, AttributeError):
            pass
    return str(v)


def _esc(v: Any) -> str:
    return html.escape(v if isinstance(v, str) else _cell_str(v), quote=True)


def _pctw(x: float) -> str:
    return f"{max(0.0, min(1.0, x)) * 100:.1f}%"


def _pctv(x: float) -> str:
    return f"{x * 100:.1f}%"


def _signed_pts(delta: float) -> str:
    return f"{'+' if delta >= 0 else ''}{delta * 100:.2f} pts"


def _categorical_columns(df: pd.DataFrame, max_cols: int = TOP_CATEGORICAL_COLS) -> list[str]:
    """Pick up to `max_cols` low-cardinality non-numeric columns, most categorical first."""
    if df is None or len(df) == 0 or len(df.columns) == 0:
        return []
    ranked: list[tuple[int, str]] = []
    for col in df.columns:
        s = df[col]
        if (
            pd.api.types.is_numeric_dtype(s)
            or pd.api.types.is_bool_dtype(s)
            or pd.api.types.is_datetime64_any_dtype(s)
        ):
            continue
        try:
            nun = int(s.nunique(dropna=True))
        except Exception:
            continue
        if 2 <= nun <= min(MAX_CATEGORY_CARDINALITY, max(2, len(df))):
            ranked.append((nun, str(col)))
    ranked.sort()
    return [c for _, c in ranked[:max_cols]]


def _top_values(df: pd.DataFrame, col: str, n: int = TOP_VALUES) -> list[dict[str, Any]]:
    """Top-n value counts of a column as JSON-friendly [{"value", "count"}]."""
    out: list[dict[str, Any]] = []
    try:
        vc = df[col].value_counts(dropna=True).head(n)
    except Exception:
        return out
    for val, cnt in vc.items():
        v = val.item() if hasattr(val, "item") else val
        if isinstance(v, float) and math.isnan(v):
            continue
        if not isinstance(v, (str, int, float, bool)):
            v = _cell_str(v)
        out.append({"value": v, "count": int(cnt)})
    return out


# --------------------------------------------------------------------------- #
# HTML rendering (standalone: inline CSS, inline SVG, no JS, no external refs)
# --------------------------------------------------------------------------- #
_CSS = """
:root { color-scheme: dark; }
body { font-family: -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
       background: #0f1420; color: #e6e9f2; margin: 0; padding: 24px; }
.wrap { max-width: 980px; margin: 0 auto; }
h1 { font-size: 22px; margin: 0 0 6px; }
h2 { font-size: 15px; margin: 30px 0 10px; padding-bottom: 6px;
     border-bottom: 1px solid #2a3350; text-transform: uppercase; letter-spacing: .04em; }
h3 { font-size: 13px; margin: 0 0 8px; color: #aab3cc; }
.muted { color: #8b93ad; font-size: 13px; }
.header-meta { color: #8b93ad; font-size: 13px; }
.header-meta b { color: #e6e9f2; }
table { border-collapse: collapse; width: 100%; font-size: 13px; margin-top: 4px; }
th, td { border: 1px solid #2a3350; padding: 6px 10px; text-align: left; vertical-align: top; }
th { background: #1a2138; font-weight: 600; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
.kpi td:first-child { font-weight: 600; }
.barwrap { display: inline-block; width: 170px; height: 12px; background: #1a2138;
           border-radius: 4px; overflow: hidden; vertical-align: middle; margin-right: 8px; }
.bar { display: block; height: 100%; }
.bar.before { background: #e0a34a; }
.bar.after { background: #4f8cff; }
.pos { color: #5fd39a; }
.neg { color: #ff7b72; }
.sev-high { color: #ff7b72; font-weight: 600; }
.sev-medium { color: #e0a34a; }
.sev-low { color: #8b93ad; }
.charts { display: flex; flex-wrap: wrap; gap: 20px; }
.chart { background: #151b2e; border: 1px solid #2a3350; border-radius: 8px; padding: 12px 14px; }
.svg-label { fill: #e6e9f2; font-size: 12px; font-family: inherit; }
.svg-count { fill: #8b93ad; font-size: 11px; font-family: inherit; }
footer { margin-top: 34px; padding-top: 10px; border-top: 1px solid #2a3350;
         color: #8b93ad; font-size: 12px; }
"""


def _svg_bar_chart(items: list[dict[str, Any]], width: int = 620, row_h: int = 22,
                   label_w: int = 190, color: str = "#4f8cff") -> str:
    """Inline SVG horizontal bar chart (no JS)."""
    if not items:
        return '<p class="muted">No values.</p>'
    max_c = max((int(i["count"]) for i in items), default=1) or 1
    bar_area = max(40, width - label_w - 60)
    height = len(items) * row_h + 8
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        'xmlns="http://www.w3.org/2000/svg" role="img" aria-label="bar chart">'
    ]
    y = 4
    for it in items:
        label = _cell_str(it.get("value"))
        if len(label) > 30:
            label = label[:29] + "…"
        w = max(2, round(bar_area * int(it["count"]) / max_c))
        parts.append(f'<text x="0" y="{y + 15}" class="svg-label">{_esc(label)}</text>')
        parts.append(
            f'<rect x="{label_w}" y="{y + 3}" width="{w}" height="{row_h - 8}" '
            f'rx="3" fill="{color}"></rect>'
        )
        parts.append(
            f'<text x="{label_w + w + 6}" y="{y + 15}" class="svg-count">{int(it["count"])}</text>'
        )
        y += row_h
    parts.append("</svg>")
    return "".join(parts)


def _kpi_table(summary: dict[str, Any], issues_before: int, issues_after: int) -> str:
    rem = summary["rows_removed"]
    d = summary["delta"]
    rows = [
        ("Rows", str(summary["rows_before"]), str(summary["rows_after"]),
         f"-{rem} removed" if rem > 0 else ("no change" if rem == 0 else f"+{abs(rem)} added")),
        ("Quality overall", _pctv(summary["quality_before"]), _pctv(summary["quality_after"]),
         f'<span class="{"pos" if d >= 0 else "neg"}">{_signed_pts(d)}</span>'),
        ("Issues", str(issues_before), str(issues_after),
         f"-{summary['issues_fixed']} fixed" if summary["issues_fixed"] > 0 else "no change"),
    ]
    body = "".join(
        f'<tr><td>{m}</td><td class="num">{b}</td><td class="num">{a}</td><td>{c}</td></tr>'
        for m, b, a, c in rows
    )
    return (
        '<table class="kpi"><thead><tr><th>Metric</th><th>Before</th><th>After</th>'
        f"<th>Change</th></tr></thead><tbody>{body}</tbody></table>"
    )


def _dims_table(qb: Any, qa: Any) -> str:
    bd, ad = _dims(qb), _dims(qa)
    rows = []
    for dim in DIMENSIONS:
        b, a = bd[dim], ad[dim]
        delta = a - b
        cls = "pos" if delta >= 0 else "neg"
        rows.append(
            f"<tr><td>{_esc(dim)}</td>"
            f'<td><span class="barwrap"><span class="bar before" style="width:{_pctw(b)}"></span></span>{_pctv(b)}</td>'
            f'<td><span class="barwrap"><span class="bar after" style="width:{_pctw(a)}"></span></span>{_pctv(a)}</td>'
            f'<td class="{cls}">{_signed_pts(delta)}</td></tr>'
        )
    b_all, a_all = _overall(qb), _overall(qa)
    d_all = a_all - b_all
    rows.append(
        f'<tr><td><b>overall</b></td>'
        f'<td class="num"><b>{_pctv(b_all)}</b></td>'
        f'<td class="num"><b>{_pctv(a_all)}</b></td>'
        f'<td class="{"pos" if d_all >= 0 else "neg"}"><b>{_signed_pts(d_all)}</b></td></tr>'
    )
    return (
        "<table><thead><tr><th>Dimension</th><th>Before</th><th>After</th>"
        f"<th>Delta</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _issues_table(issues: list[dict[str, Any]], stage: str) -> str:
    if not issues:
        return f'<p class="muted">No issues detected ({stage}).</p>'
    rows = []
    for it in issues:
        sev = str(it.get("severity") or "low").lower()
        col = it.get("column")
        rows.append(
            "<tr>"
            f'<td class="sev-{sev}">{_esc(sev)}</td>'
            f"<td>{_esc(it.get('dimension') or '')}</td>"
            f"<td>{_esc(col) if col is not None else '—'}</td>"
            f'<td class="num">{int(_as_float(it.get("count"), 0))}</td>'
            f"<td>{_esc(it.get('message') or '')}</td>"
            "</tr>"
        )
    return (
        "<table><thead><tr><th>Severity</th><th>Dimension</th><th>Column</th>"
        f"<th>Count</th><th>Message</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _audit_table(audit: list[dict[str, Any]]) -> str:
    if not audit:
        return '<p class="muted">No cleaning rules were applied.</p>'
    rows = []
    for a in audit:
        col = a.get("column")
        rows.append(
            "<tr>"
            f"<td>{_esc(a.get('rule') or '')}</td>"
            f"<td>{_esc(col) if col is not None else '—'}</td>"
            f'<td class="num">{int(_as_float(a.get("affected"), 0))}</td>'
            f"<td>{_esc(a.get('detail') or '')}</td>"
            "</tr>"
        )
    return (
        "<table><thead><tr><th>Rule</th><th>Column</th><th>Affected</th>"
        f"<th>Detail</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _charts_section(top_columns: dict[str, list[dict[str, Any]]]) -> str:
    if not top_columns:
        return '<p class="muted">No categorical columns detected in the cleaned data.</p>'
    cards = "".join(
        f'<div class="chart"><h3>{_esc(col)} — top {TOP_VALUES} values</h3>'
        f"{_svg_bar_chart(items)}</div>"
        for col, items in top_columns.items()
    )
    return f'<div class="charts">{cards}</div>'


def _render_html(job_id: str, meta: dict[str, Any], qb: Any, qa: Any,
                 audit: list[dict[str, Any]], summary: dict[str, Any],
                 top_columns: dict[str, list[dict[str, Any]]]) -> str:
    name = str(meta.get("name") or f"Job {job_id}")
    source = str(meta.get("source") or "unknown")
    created = meta.get("created_at")
    issues_b, issues_a = _issues(qb), _issues(qa)
    created_html = f" · Job created: {_esc(created)}" if created else ""
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>Data Cleaning Report — {_esc(name)}</title>\n"
        f"<style>{_CSS}</style>\n</head>\n<body>\n<div class=\"wrap\">\n"
        "<header>\n"
        "<h1>Data Cleaning Report</h1>\n"
        f"<div class=\"header-meta\">Job: <b>{_esc(name)}</b> · ID: {_esc(job_id)} · "
        f"Source: {_esc(source)} · Generated: {_esc(summary['generated_at'])}{created_html} · "
        f"Rows: {summary['rows_before']} → {summary['rows_after']}</div>\n"
        "</header>\n"
        f"<h2>Key metrics</h2>\n{_kpi_table(summary, len(issues_b), len(issues_a))}\n"
        "<h2>Quality dimensions (before → after)</h2>\n" + _dims_table(qb, qa) + "\n"
        f"<h2>Issues before cleaning ({len(issues_b)})</h2>\n" + _issues_table(issues_b, "before") + "\n"
        f"<h2>Issues after cleaning ({len(issues_a)})</h2>\n" + _issues_table(issues_a, "after") + "\n"
        f"<h2>Cleaning audit log ({len(audit)} rules)</h2>\n" + _audit_table(audit) + "\n"
        "<h2>Top values by categorical column</h2>\n" + _charts_section(top_columns) + "\n"
        f"<footer>Generated by data-cleaning-reporting-automation · {_esc(summary['generated_at'])} · "
        f"job {_esc(job_id)} · standalone report (no external assets)</footer>\n"
        "</div>\n</body>\n</html>\n"
    )


# --------------------------------------------------------------------------- #
# XLSX rendering (xlsxwriter)
# --------------------------------------------------------------------------- #
def _write_cell(ws: Any, r: int, c: int, v: Any) -> None:
    try:
        if v is None or _is_missing(v):
            ws.write_blank(r, c, None)
        elif isinstance(v, (bool, np.bool_)):
            ws.write_boolean(r, c, bool(v))
        elif isinstance(v, (int, float, np.integer, np.floating)):
            f = float(v)
            if math.isfinite(f):
                ws.write_number(r, c, f)
            else:
                ws.write_blank(r, c, None)
        elif isinstance(v, (pd.Timestamp, datetime)):
            ws.write_string(r, c, v.isoformat(sep=" ", timespec="seconds"))
        else:
            if hasattr(v, "item"):
                try:
                    v = v.item()
                except (ValueError, AttributeError):
                    pass
            s = str(v)
            if len(s) > XLSX_CELL_LIMIT:
                s = s[:XLSX_CELL_LIMIT] + "…"
            ws.write_string(r, c, s)
    except Exception:
        try:
            ws.write_string(r, c, str(v)[:XLSX_CELL_LIMIT])
        except Exception:
            ws.write_blank(r, c, None)


def _write_df_sheet(wb: Any, name: str, df: pd.DataFrame, cap: int, header_fmt: Any) -> None:
    ws = wb.add_worksheet(name)
    cols = list(df.columns)
    for j, c in enumerate(cols):
        ws.write(0, j, str(c), header_fmt)
    body = df.head(cap)
    for i, (_, row) in enumerate(body.iterrows(), start=1):
        for j, c in enumerate(cols):
            _write_cell(ws, i, j, row[c])
    if len(df) > cap:
        ws.write(len(body) + 1, 0, f"… truncated: showing first {cap} of {len(df)} rows")
    if cols:
        ws.freeze_panes(1, 0)
        ws.autofilter(0, 0, max(1, len(body)), len(cols) - 1)
        ws.set_column(0, len(cols) - 1, 16)


def _write_kv_sheet(wb: Any, name: str, pairs: list[tuple[str, Any]], header_fmt: Any) -> None:
    ws = wb.add_worksheet(name)
    ws.write(0, 0, "Field", header_fmt)
    ws.write(0, 1, "Value", header_fmt)
    for i, (k, v) in enumerate(pairs, start=1):
        ws.write_string(i, 0, str(k))
        if isinstance(v, (bool, np.bool_)):
            ws.write_boolean(i, 1, bool(v))
        elif isinstance(v, (int, float, np.integer, np.floating)):
            f = float(v)
            if math.isfinite(f):
                ws.write_number(i, 1, f)
            else:
                ws.write_blank(i, 1, None)
        else:
            ws.write_string(i, 1, str(v))
    ws.set_column(0, 0, 22)
    ws.set_column(1, 1, 90)


def _write_xlsx(path: Path, job_id: str, meta: dict[str, Any], raw_df: pd.DataFrame,
                clean_df: pd.DataFrame, qb: Any, qa: Any, audit: list[dict[str, Any]],
                summary: dict[str, Any]) -> None:
    import json as _json

    wb = xlsxwriter.Workbook(str(path))
    try:
        header_fmt = wb.add_format({"bold": True, "bg_color": "#1A2138",
                                    "font_color": "#E6E9F2", "border": 1})
        # Summary
        _write_kv_sheet(wb, "Summary", [
            ("job_id", summary["job_id"]),
            ("name", meta.get("name") or f"Job {job_id}"),
            ("source", meta.get("source") or "unknown"),
            ("generated_at", summary["generated_at"]),
            ("rows_before", summary["rows_before"]),
            ("rows_after", summary["rows_after"]),
            ("rows_removed", summary["rows_removed"]),
            ("quality_before", summary["quality_before"]),
            ("quality_after", summary["quality_after"]),
            ("delta", summary["delta"]),
            ("issues_before", len(_issues(qb))),
            ("issues_after", len(_issues(qa))),
            ("issues_fixed", summary["issues_fixed"]),
            ("audit_rules", summary["audit_rules"]),
            ("top_columns", _json.dumps(summary["top_columns"], default=str)),
        ], header_fmt)
        # Quality
        ws = wb.add_worksheet("Quality")
        for j, h in enumerate(("Dimension", "Before", "After", "Delta")):
            ws.write(0, j, h, header_fmt)
        bd, ad = _dims(qb), _dims(qa)
        r = 1
        for dim in DIMENSIONS:
            ws.write_string(r, 0, dim)
            ws.write_number(r, 1, bd[dim])
            ws.write_number(r, 2, ad[dim])
            ws.write_number(r, 3, ad[dim] - bd[dim])
            r += 1
        ws.write_string(r, 0, "overall")
        ws.write_number(r, 1, _overall(qb))
        ws.write_number(r, 2, _overall(qa))
        ws.write_number(r, 3, _overall(qa) - _overall(qb))
        ws.set_column(0, 0, 16)
        ws.set_column(1, 3, 12)
        # Issues (before + after, tagged by stage)
        ws = wb.add_worksheet("Issues")
        for j, h in enumerate(("Stage", "Severity", "Dimension", "Column", "Count", "Message")):
            ws.write(0, j, h, header_fmt)
        r = 1
        for stage, q in (("before", qb), ("after", qa)):
            for it in _issues(q):
                ws.write_string(r, 0, stage)
                ws.write_string(r, 1, str(it.get("severity") or "low"))
                ws.write_string(r, 2, str(it.get("dimension") or ""))
                col = it.get("column")
                ws.write_string(r, 3, "" if col is None else str(col))
                ws.write_number(r, 4, _as_float(it.get("count"), 0))
                ws.write_string(r, 5, str(it.get("message") or ""))
                r += 1
        ws.set_column(0, 4, 18)
        ws.set_column(5, 5, 70)
        # Audit Log
        ws = wb.add_worksheet("Audit Log")
        for j, h in enumerate(("Rule", "Column", "Affected", "Detail")):
            ws.write(0, j, h, header_fmt)
        for i, a in enumerate(audit, start=1):
            ws.write_string(i, 0, str(a.get("rule") or ""))
            col = a.get("column")
            ws.write_string(i, 1, "" if col is None else str(col))
            ws.write_number(i, 2, _as_float(a.get("affected"), 0))
            ws.write_string(i, 3, str(a.get("detail") or ""))
        ws.set_column(0, 0, 24)
        ws.set_column(1, 1, 18)
        ws.set_column(2, 2, 10)
        ws.set_column(3, 3, 70)
        # Data sheets
        _write_df_sheet(wb, "Cleaned Data", clean_df, CLEAN_ROWS_CAP, header_fmt)
        _write_df_sheet(wb, "Raw Sample", raw_df, RAW_ROWS_CAP, header_fmt)
    finally:
        wb.close()


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #
def generate_report(
    job_id: str,
    raw_df: pd.DataFrame,
    clean_df: pd.DataFrame,
    quality_before: dict,
    quality_after: dict,
    audit: list,
) -> dict:
    """Generate report.html + report.xlsx for a job and return paths + summary.

    Returns ``{"html_path": str, "xlsx_path": str, "summary": dict,
    "summary_json": dict}`` — ``summary_json`` is an alias of ``summary``.
    Files land in ``config.OUTPUT_DIR / job_id /`` as ``report.html`` /
    ``report.xlsx``; returned paths are absolute strings.
    """
    safe = _safe_id(job_id)
    out_dir = Path(config.OUTPUT_DIR) / safe
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "report.html"
    xlsx_path = out_dir / "report.xlsx"

    raw_df = raw_df if isinstance(raw_df, pd.DataFrame) else pd.DataFrame()
    clean_df = clean_df if isinstance(clean_df, pd.DataFrame) else pd.DataFrame()
    qb = quality_before if isinstance(quality_before, dict) else {}
    qa = quality_after if isinstance(quality_after, dict) else {}
    audit_list = _audit_rows(audit)

    rows_before = int(len(raw_df))
    rows_after = int(len(clean_df))
    q_before = _overall(qb)
    q_after = _overall(qa)
    issues_b = _issues(qb)
    issues_a = _issues(qa)
    generated_at = _now_iso()
    meta = _job_meta(str(job_id))

    src_df = clean_df if len(clean_df) > 0 else raw_df
    top_cols = _categorical_columns(src_df, TOP_CATEGORICAL_COLS)
    top_columns = {c: _top_values(src_df, c, TOP_VALUES) for c in top_cols}

    summary = {
        "job_id": str(job_id),
        "rows_before": rows_before,
        "rows_after": rows_after,
        "rows_removed": rows_before - rows_after,
        "quality_before": q_before,
        "quality_after": q_after,
        "delta": q_after - q_before,
        "issues_fixed": max(0, len(issues_b) - len(issues_a)),
        "audit_rules": len(audit_list),
        "generated_at": generated_at,
        "top_columns": top_columns,
    }

    html_doc = _render_html(str(job_id), meta, qb, qa, audit_list, summary, top_columns)
    html_path.write_text(html_doc, encoding="utf-8")
    _write_xlsx(xlsx_path, str(job_id), meta, raw_df, clean_df, qb, qa, audit_list, summary)

    return {
        "html_path": str(html_path),
        "xlsx_path": str(xlsx_path),
        "summary": summary,
        "summary_json": summary,  # alias: CONTRACT.md names this key, task spec uses "summary"
    }
