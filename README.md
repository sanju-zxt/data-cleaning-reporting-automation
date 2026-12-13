# Data Cleaning & Reporting Automation

Upload a messy CSV or Excel file and get back a **cleaned dataset, a before/after quality score, a full audit log of every fix, and downloadable reports** — plus a dashboard UI to explore all of it.

Pipeline: **ingest → clean (11 deterministic rules) → quality score (before & after) → reports (HTML / XLSX / CSV / JSON) → dashboard UI**.

Works **fully offline** at runtime: the only frontend dependency, ECharts, is vendored at `web/vendor/echarts.min.js`. There is no build step — the UI is plain HTML/CSS/JS.

## Stack

Python 3.12 · FastAPI · pandas · SQLite (stdlib `sqlite3`) · xlsxwriter / openpyxl · uvicorn.
Deliberately **no sklearn, no SQLAlchemy** — blocked by the Application Control policy on this machine. The ORM need is covered by a small stdlib storage layer (`app/store.py`), and the ML-ish steps (median fill, IQR outliers, type inference) are hand-rolled in pure pandas.

## Quickstart

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

or just `.\run.ps1` (does all three steps).

Linux / macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

or just `./run.sh`.

Then open **http://127.0.0.1:8000/** and click **"Load demo data"** (`POST /api/jobs/demo`) to run the whole pipeline on the bundled sample dataset — no upload needed. The demo CSV (`data/sample/messy_customers.csv`) is auto-generated on first use if missing. Use **Upload** for your own CSV/XLSX (≤ 25 MB).

## What you get per job

- before/after row counts and column lists
- quality score **before → after** (overall + 5 dimensions) with an issues list
- the cleaning **audit log** — every rule that fired, on which column, how many rows affected
- raw vs clean preview table
- charts: missing-% per column, quality before/after, top categories
- downloads: `report.html` (standalone), `report.xlsx` (6 sheets), `clean.csv`

## API

Base URL `http://127.0.0.1:8000`. Errors are `{"detail": ...}` with a 4xx status.

| Method | Path | Description |
| --- | --- | --- |
| GET | `/` | Dashboard UI (served from `web/`) |
| GET | `/api/health` | `{status, version, jobs}` |
| GET | `/api/jobs` | List all jobs (summaries) |
| POST | `/api/jobs/upload` | Multipart `file` (+ optional `name`); runs the full pipeline, returns job meta |
| POST | `/api/jobs/demo` | Runs the pipeline on the sample dataset |
| GET | `/api/jobs/{id}` | Full job detail: quality before/after, audit log, summary, counts |
| DELETE | `/api/jobs/{id}` | Deletes the job, its row tables and report files |
| GET | `/api/jobs/{id}/preview?side=raw\|clean&limit=50` | `{columns, rows, total, limit}` |
| GET | `/api/jobs/{id}/summary` | Report summary JSON (drives the charts) |
| GET | `/api/jobs/{id}/report.html` | Standalone HTML report (inline CSS/SVG, no external assets) |
| GET | `/api/jobs/{id}/report.xlsx` | Excel workbook: Summary, Quality, Issues, Audit Log, Cleaned Data, Raw Sample |
| GET | `/api/jobs/{id}/clean.csv` | Cleaned data as CSV |

## Architecture

```
CSV/XLSX ─► INGEST ─► QUALITY(before) ─► CLEAN (11 rules) ─► QUALITY(after) ─► REPORT ─► UI
              │            │                   │                   │            │
         raw_<id>     score(raw_df)      clean_<id> + audit     score(clean)   HTML/XLSX/JSON
         (SQLite)                           (SQLite)                            │
                                                                      jobs row ──► web/ dashboard
```

File tree (see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the stage diagram and per-file responsibilities):

```
data-cleaning-reporting-automation/
├── CONTRACT.md                  # frozen contract: ownership map, API, rules, storage schema
├── requirements.txt
├── run.ps1 / run.sh             # one-command local setup + server
├── Dockerfile / .dockerignore
├── .github/workflows/ci.yml
├── app/
│   ├── config.py  models.py  store.py   # frozen core: paths/limits, pydantic schemas, SQLite
│   ├── cleaning.py              # 11-rule deterministic cleaning pipeline
│   ├── quality.py               # quality scoring (5 dimensions) + issues list
│   ├── report.py                # HTML / XLSX / JSON summary generation
│   ├── main.py                  # FastAPI app, static serving of web/
│   └── routers/                 # /api/health, /api/jobs/...
├── web/                         # build-free dashboard (plain HTML/CSS/JS)
│   ├── index.html, css/, js/
│   └── vendor/echarts.min.js    # vendored — fully offline
├── data/
│   ├── app.db                   # SQLite: jobs + per-job raw/clean tables (gitignored)
│   ├── uploads/  outputs/       # raw uploads, generated reports (gitignored)
│   └── sample/                  # demo CSV (auto-generated if missing)
├── scripts/
│   ├── generate_messy_data.py   # builds the demo dataset
│   ├── smoke_test.py            # end-to-end API smoke test (needs a running server)
│   └── verify_all.py            # full end-to-end verifier
├── tests/                       # pytest: test_cleaning / test_quality / test_api
└── docs/
    ├── ARCHITECTURE.md
    └── CLEANING-RULES.md
```

## Cleaning rules

Applied in a fixed order; every rule that fires is written to the audit log as `{rule, column, detail, affected}`:

1. `trim_whitespace` — strip + collapse internal whitespace in strings
2. `standardize_case` — lower-case emails, upper-case id-like columns, display case kept for names
3. `type_inference` — per column: int → float → bool → date → string
4. `parse_dates` — `YYYY-MM-DD`, `DD/MM/YYYY`, `MM/DD/YYYY` (day-first if first component > 12), `Jan 5, 2024`, Excel serials
5. `normalize_categories` — case/whitespace variants merged to one canonical label
6. `fill_missing` — numeric → median, categorical → mode, text → `""`, dates left empty + flagged
7. `drop_duplicates` — exact duplicate rows (+ configured key columns)
8. `fix_outliers` — IQR winsorize (clip) or flag, per `outlier_action`
9. `range_validation` — age 0–120, discount 0–1, price/quantity ≥ 0, rating 0–5, percent 0–100
10. `drop_empty_rows` — all-null rows removed
11. `rename_columns` — lower snake_case, collisions get suffixes

Details + config: [docs/CLEANING-RULES.md](docs/CLEANING-RULES.md).

## Quality scoring

Five dimensions, scored on the raw and on the cleaned frame:

| Dimension | Formula |
| --- | --- |
| completeness | `1 − missing_cells / total_cells` |
| uniqueness | `1 − duplicate_rows / row_count` |
| consistency | fraction of values matching the column's inferred dominant type/format |
| validity | fraction of non-missing values passing range checks |
| accuracy | `1 − outlier_ratio` (IQR), capped to [0, 1] |
| **overall** | weighted mean: completeness .30, uniqueness .20, consistency .20, validity .20, accuracy .10 |

Plus an issues list (`severity` high/medium/low, dimension, column, count, message). Details: [docs/CLEANING-RULES.md](docs/CLEANING-RULES.md).

## Testing

```bash
.venv\Scripts\python -m pytest tests -q     # Windows
.venv/bin/python -m pytest tests -q         # Linux / macOS
```

End-to-end smoke test against a running server (exit code 0 = every step passed):

```bash
# with the server running on 127.0.0.1:8000:
.venv\Scripts\python scripts\smoke_test.py                                            # Windows
.venv/bin/python scripts/smoke_test.py                                                # Linux/macOS
$env:DCR_BASE="http://127.0.0.1:8000"; .venv\Scripts\python scripts\smoke_test.py    # Windows, custom base
DCR_BASE=http://127.0.0.1:8000 .venv/bin/python scripts/smoke_test.py                 # Linux, custom base
```

It walks the full lifecycle: health → demo job → list → detail → raw/clean preview → summary → `report.html` → `report.xlsx` → `clean.csv` → delete.

## Docker

```bash
docker build -t dcr-app .
docker run -p 8000:8000 -v dcr-data:/app/data dcr-app
# open http://127.0.0.1:8000/
```

The image is `python:3.12-slim` + `requirements.txt`, copies `app/`, `web/`, `data/`, `scripts/`, and serves `app.main:app` on `0.0.0.0:8000`.

## Configuration

- `TNX_DATA_DIR` — overrides the data directory (SQLite db, uploads, outputs); tests use it to isolate state.
- Upload limit 25 MB; allowed extensions `.csv`, `.xlsx`, `.xls` (see `app/config.py`).

## Repo layout & ownership

`CONTRACT.md` is the frozen contract — it defines the ownership map (which agent owns which files), the API, the cleaning rules and the storage schema. The tree above follows it; [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) documents the pipeline stages and per-file responsibilities.

## License

MIT License — Copyright 2026 Sanju.
