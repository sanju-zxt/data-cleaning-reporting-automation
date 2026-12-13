# CONTRACT — Data Cleaning & Reporting Automation

**Frozen contract. Read first.** Stack: Python 3.12 + FastAPI + pandas + SQLite, build-free frontend (plain HTML/CSS/JS + vendored ECharts at `web/vendor/echarts.min.js`). Fully offline at runtime.

## Ownership map (nobody edits another agent's files)

```
CONTRACT.md, app/config.py, app/store.py, app/models.py, tests/conftest.py, requirements.txt, .gitignore  (orchestrator - FROZEN)
scripts/generate_messy_data.py, data/sample/*                         (A1)
app/cleaning.py, tests/test_cleaning.py                                (A2)
app/quality.py, tests/test_quality.py                                  (A3)
app/report.py                                                          (A4)
app/main.py, app/routers/*.py, tests/test_api.py                       (A5)
web/index.html, web/css/styles.css                                     (A6)
web/js/format.js, web/js/api.js, web/js/state.js, web/js/app.js        (A7)
web/js/quality.js, web/js/charts.js, web/js/report.js                  (A8)
README.md, run.ps1, run.sh, docs/*, Dockerfile, .github/workflows/ci.yml, scripts/smoke_test.py (A9)
scripts/verify_all.py (end-to-end verifier)                            (A10)
```

## Pipeline concept

Upload a messy CSV/Excel → **ingest** raw → **clean** with a deterministic rule pipeline producing (cleaned_df, audit_log) → **quality score** before/after → **report** (HTML + XLSX + JSON summary) → UI shows before/after preview, quality gauges, issues, charts, report download.

## Canonical "job" storage (`app/store.py`, frozen)

SQLite at `data/app.db` (env override `TNX_DATA_DIR` for tests). Tables:

```sql
CREATE TABLE jobs (
  id TEXT PRIMARY KEY,            -- 8-hex
  name TEXT, source TEXT,          -- 'upload' | 'demo'
  raw_count INTEGER, clean_count INTEGER,
  raw_columns_json TEXT, clean_columns_json TEXT,
  quality_before_json TEXT, quality_after_json TEXT,
  audit_json TEXT,                 -- cleaning audit log (list of {rule, column, detail, affected})
  report_html_path TEXT, report_xlsx_path TEXT,
  created_at TEXT
)
```

Raw rows in `raw_<id>`, cleaned rows in `clean_<id>` — both plain tables with TEXT/REAL columns decided at insert (store as TEXT for raw, typed for clean). `store.py` exposes: `init_db()`, `get_conn()`, `create_job(...)`, `get_job(id)`, `list_jobs()`, `delete_job(id)`, `insert_rows(conn, table, columns, rows)`, `read_table(conn, table, limit=None)`, `table_columns(conn, table)`.

## Cleaning rules (A2 — `app/cleaning.py`)

`clean_dataframe(df: pd.DataFrame, config: CleanConfig) -> tuple[pd.DataFrame, list[dict]]`

Deterministic rules, each logged as `{"rule": str, "column": str|null, "detail": str, "affected": int}`:
1. `trim_whitespace` — strip strings, collapse internal multi-spaces
2. `standardize_case` — title-case known categoricals? NO: lowercase emails/ids; keep display case for names. Rule: columns whose name contains email → lower; id-like → upper strip.
3. `type_inference` — per column try int, float, bool, date (multiple formats), else string. Log conversions.
4. `parse_dates` — accept `YYYY-MM-DD`, `DD/MM/YYYY`, `MM/DD/YYYY` (disambiguate: if first >12 it's DD/MM), `Jan 5, 2024`, Excel serials. Log format detected per column.
5. `normalize_categories` — map case/whitespace variants of the same category to one canonical (e.g. "electronics", "Electronics ", "ELECTRONICS" → "Electronics"). Log mappings.
6. `fill_missing` — numeric → median, categorical → mode, date → leave NaT + flag, text → "" . Configurable strategy; log counts per column.
7. `drop_duplicates` — exact dup rows removed; log count. Also `drop_duplicate_keys` on configured key columns if present.
8. `fix_outliers` — numeric columns: IQR method, values outside [Q1-1.5IQR, Q3+1.5IQR] → clipped to bounds (winsorize) OR set NaN (config `outlier_action`: "clip"|"flag"). Log per column.
9. `range_validation` — known columns: age 0..120, discount 0..1, quantity >=0, price >=0. Invalid → NaN + logged.
10. `drop_empty_rows` — rows all-null removed.
11. `rename_columns` — snake_case lower, dedupe suffixes.

`CleanConfig` dataclass in cleaning.py: `{fill_strategy: {numeric:'median', categorical:'mode'}, outlier_action:'clip', dedup_keys: list[str], date_formats: list[str]}`.

## Quality scoring (A3 — `app/quality.py`)

`score_dataframe(df) -> dict`:
```json
{"overall": 0.0, "dimensions": {"completeness": .., "uniqueness": .., "consistency": .., "validity": .., "accuracy": ..},
 "issues": [{"severity": "high|medium|low", "dimension": str, "column": str|null, "count": int, "message": str}],
 "column_stats": {col: {"dtype": str, "missing": int, "missing_pct": float, "unique": int, "duplicates": int}}}
```
- completeness = 1 - missing/total cells
- uniqueness = 1 - dup_rows/rows
- consistency = fraction of values in a column matching its inferred dominant type/format
- validity = fraction of values passing range checks (age etc.) among non-missing
- accuracy = heuristic: 1 - outlier_ratio (IQR) capped
- overall = weighted mean (completeness .3, uniqueness .2, consistency .2, validity .2, accuracy .1)
Issues list: top problems (missing >10%, duplicates >0, type mismatches, outliers, range violations) with counts and human messages.

## Report (A4 — `app/report.py`)

`generate_report(job_id, raw_df, clean_df, quality_before, quality_after, audit) -> dict{html_path, xlsx_path, summary_json}`
- HTML report: standalone (inline CSS, no external), sections: header w/ job name+date, KPI table (rows before/after, issues fixed, quality before→after with delta), quality dimension bars, issues table, audit log table, top-N value counts per categorical column, embedded mini bar charts via inline SVG (no JS needed in report).
- XLSX (xlsxwriter): sheets `Summary`, `Quality`, `Issues`, `Audit Log`, `Cleaned Data` (first 5000 rows), `Raw Sample`.
- summary_json: same KPIs for the API/UI.

## API (A5)

- `GET /api/health` → {status, version, jobs}
- `GET /api/jobs` → list
- `POST /api/jobs/upload` (multipart `file`, optional `name`) → job meta (runs full pipeline: ingest→clean→quality→report)
- `POST /api/jobs/demo` → loads `data/sample/messy_customers.csv` (generated by A1 if missing), runs pipeline
- `GET /api/jobs/{id}` → full job detail incl. quality before/after, audit, summary
- `DELETE /api/jobs/{id}`
- `GET /api/jobs/{id}/preview?side=raw|clean&limit=50` → {columns, rows, total}
- `GET /api/jobs/{id}/summary` → report summary JSON (for charts)
- `GET /api/jobs/{id}/report.html` → HTML report download
- `GET /api/jobs/{id}/report.xlsx` → Excel download
- `GET /api/jobs/{id}/clean.csv` → cleaned CSV download
Errors: `{"detail": ...}` 4xx.

## Frontend contract

`web/index.html` script order: `vendor/echarts.min.js`, `js/format.js`, `js/api.js`, `js/state.js`, `js/quality.js`, `js/charts.js`, `js/report.js`, `js/app.js`.
Globals: `window.DCR = { fmt, api, state, quality, charts, report }`.
Required IDs:

| id | purpose |
|----|---------|
| `#jobSelect`, `#btnDemo`, `#btnUpload`, `#btnTheme`, `#btnDeleteJob` | topbar |
| `#uploadModal`, `#uploadForm`, `#uploadFile`, `#uploadName`, `#uploadDrop`, `#uploadClose`, `#uploadStatus` | upload modal |
| `#emptyState`, `#emptyDemoBtn` | empty state |
| `#kpiGrid` | KPI cards (rows in/out, rows removed, quality before→after, issues fixed) |
| `#qualityGrid` | 5 dimension gauges before vs after (rendered by quality.js) |
| `#gaugeBefore`, `#gaugeAfter` | overall score donut charts |
| `#issuesList` | issues table (before) |
| `#auditList` | cleaning audit log table |
| `#chartColumns` | missing% per column bar chart |
| `#chartQuality` | dimension comparison bar (before vs after) |
| `#chartCategories` | top categories bar |
| `#previewTabs` | `.tab[data-side=raw|clean]` |
| `#previewTable`, `#previewHead`, `#previewBody`, `#previewInfo` | before/after table |
| `#btnReportHtml`, `#btnReportXlsx`, `#btnCleanCsv` | downloads |
| `#loading`, `#toast` | overlays |

CSS tokens same family as before: `--bg/--panel/--panel-2/--border/--text/--muted/--accent/--accent-2/--good/--bad/--warn/--radius`, dark default + `[data-theme="light"]`.

## Environment gotchas
- pandas 3.1.2 (no applymap/append). Application Control policy blocks compiled wheels — pure-python deps only. SQLAlchemy NOT available.
- Python: `C:\Users\Sanju\Projects\data-cleaning-reporting-automation\.venv\Scripts\python.exe`
- Tests: `.venv\Scripts\python.exe -m pytest tests -q` from project root. conftest sets `TNX_DATA_DIR` to a temp dir and provides `client` fixture + `seeded_job` (builds a small messy→clean job via store+cleaning if A2 done, else raw insert).

## Definition of done
- Your tests pass; no edits outside your files; short docstrings; report back files + verification output + wiring notes.