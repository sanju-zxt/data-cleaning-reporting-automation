# Architecture

## Pipeline stages

```
 CSV / XLSX upload                (or POST /api/jobs/demo -> data/sample/messy_customers.csv)
        |
        v
+-------------+   raw rows (all TEXT)    +--------------+
|   INGEST    | -----------------------> |   raw_<id>   |   SQLite per-job table
| (routers +  |                          |  + jobs row  |   (app/store.py)
|  store.py)  |                          +--------------+
+------+------+                                 |
       v                                        v
+-------------+   score_dataframe(raw_df)   +---------------------+
|  QUALITY    | --------------------------> | quality_before_json |  stored on the jobs row
|  (before)   |                             +---------------------+
| (quality.py)|                                      |
+------+------+                                     v
       v                                  +---------------------------+
+---------------------+  (clean_df,      | CLEAN - 11 rules          |  clean_<id> table
| CLEAN               |  audit_log) ---> | (app/cleaning.py)         |  + audit_json on jobs row
| (app/cleaning.py)   |                  +---------------------------+
+---------------------+                              |
       v                                             v
+-------------+   score_dataframe(clean_df)  +---------------------+
|  QUALITY    | --------------------------> | quality_after_json  |
|  (after)    |                             +---------------------+
+------+------+
       v
+--------------------+   data/outputs/<id>.html / .xlsx / summary.json
| REPORT             |   (app/report.py: standalone HTML w/ inline SVG,
| (HTML/XLSX/JSON)   |    xlsxwriter workbook, summary JSON for the UI)
+------+-------------+
       v
+--------------------+   web/ dashboard: KPI cards, before/after quality
| UI (web/ + vendored|   gauges, issues + audit tables, 3 ECharts charts,
|  ECharts, no build)|   raw/clean preview tabs, report downloads
+--------------------+
```

Every API read is served from SQLite (the `jobs` row plus the `raw_<id>` / `clean_<id>`
tables) and the files under `data/outputs/`; nothing is recomputed on read except
LIMIT'ed previews. The pipeline itself runs once, inside `POST /api/jobs/upload` and
`POST /api/jobs/demo`.

## File responsibilities (from the CONTRACT.md ownership map)

| Path | Owner | Responsibility |
| --- | --- | --- |
| `CONTRACT.md`, `app/config.py`, `app/store.py`, `app/models.py`, `tests/conftest.py`, `requirements.txt`, `.gitignore` | orchestrator (frozen) | paths/limits/range checks, SQLite storage layer, pydantic schemas, test fixtures, deps |
| `scripts/generate_messy_data.py`, `data/sample/*` | A1 | demo dataset generator + sample CSV |
| `app/cleaning.py`, `tests/test_cleaning.py` | A2 | the 11 cleaning rules + `CleanConfig` |
| `app/quality.py`, `tests/test_quality.py` | A3 | 5-dimension quality scoring + issues list |
| `app/report.py` | A4 | HTML report, XLSX workbook, summary JSON |
| `app/main.py`, `app/routers/*.py`, `tests/test_api.py` | A5 | FastAPI app + all `/api/*` routes + static `web/` serving |
| `web/index.html`, `web/css/styles.css` | A6 | dashboard shell + theme tokens |
| `web/js/format.js`, `web/js/api.js`, `web/js/state.js`, `web/js/app.js` | A7 | formatting, API client, state, boot |
| `web/js/quality.js`, `web/js/charts.js`, `web/js/report.js` | A8 | quality gauges, ECharts charts, report downloads |
| `web/vendor/echarts.min.js` | vendored | chart library, served locally (fully offline) |
| `README.md`, `run.ps1`, `run.sh`, `docs/*`, `Dockerfile`, `.github/workflows/ci.yml`, `scripts/smoke_test.py` | A9 | docs, run scripts, Docker, CI, smoke test |
| `scripts/verify_all.py` | A10 | end-to-end verifier |

## Request flow example

`POST /api/jobs/demo`:

1. router ensures `data/sample/messy_customers.csv` exists (A1's generator if missing)
2. reads it with pandas -> `raw_df`, inserts rows into `raw_<id>` (all TEXT) via `store.insert_rows`
3. `quality.score_dataframe(raw_df)` -> `quality_before`
4. `cleaning.clean_dataframe(raw_df, CleanConfig())` -> `(clean_df, audit_log)`, inserted into `clean_<id>`
5. `quality.score_dataframe(clean_df)` -> `quality_after`
6. `report.generate_report(...)` -> `data/outputs/<id>.{html,xlsx}` + summary JSON
7. `store.update_job(...)` fills counts/quality/audit/report paths on the `jobs` row
8. response: job meta (`{job: {...}}`)
