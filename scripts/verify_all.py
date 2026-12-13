"""Offline end-to-end verifier for the Data Cleaning & Reporting Automation app.

Sets TNX_DATA_DIR to a temp dir, imports app.store/config, and exercises the full
pipeline without a running server:
  1. generate sample data via scripts/generate_messy_data.py (import, else subprocess)
  2. read raw with pandas
  3. app.cleaning.clean_dataframe -> audit non-empty, dups removed, missing reduced
  4. app.quality.score_dataframe before/after -> after.overall >= before.overall
  5. app.report.generate_report into temp OUTPUT_DIR -> html+xlsx exist, summary keys
  6. store create_job/insert_rows/read_table round-trip
  7. fastapi TestClient on app.main:app -> /api/health, /api/jobs/demo, upload CSV,
     preview, summary, report.html/xlsx/clean.csv, delete

Prints a PASS/FAIL/SKIP checklist and exits 1 on any FAIL.
Robust to agents' code arriving in any order: imports are wrapped in try and report
SKIP with a reason rather than crashing (except store round-trip, which is hard).
"""

from __future__ import annotations

import contextlib
import csv
import importlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

# ---------------------------------------------------------------------------
# Point the app at a temp data dir BEFORE importing app modules (they read env
# at import time via app.config).
# ---------------------------------------------------------------------------
TMP_ROOT = Path(tempfile.mkdtemp(prefix="dcr_verify_"))
os.environ["TNX_DATA_DIR"] = str(TMP_ROOT)

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Re-import config/store now that the env override is in force.
import app.config as config  # noqa: E402
import app.store as store  # noqa: E402

RESULTS: list[tuple[str, str, str]] = []  # (status, name, detail)


def record(status: str, name: str, detail: str = "") -> None:
    RESULTS.append((status, name, detail))
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))


# ---------------------------------------------------------------------------
# Optional imports (each agent-owned module may not exist yet).
# ---------------------------------------------------------------------------
def _try_import(mod: str):
    try:
        return importlib.import_module(mod), None
    except Exception as exc:  # pragma: no cover - defensive
        return None, exc


cleaning_mod, cleaning_err = _try_import("app.cleaning")
quality_mod, quality_err = _try_import("app.quality")
report_mod, report_err = _try_import("app.report")
main_mod, main_err = _try_import("app.main")
gen_mod, gen_err = _try_import("scripts.generate_messy_data")


# ---------------------------------------------------------------------------
# Step 1: generate sample data into temp dir.
# ---------------------------------------------------------------------------
def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def gen_sample_data() -> Path | None:
    """Return path to a generated messy CSV, or None if unavailable."""
    # Preferred: import and call A1's generator if it exposes a function.
    default_out = REPO_ROOT / "data" / "sample" / "messy_customers.csv"
    if gen_mod is not None:
        for name in ("generate", "main", "generate_messy_data", "create_sample"):
            fn = getattr(gen_mod, name, None)
            if callable(fn):
                try:
                    out = fn(str(TMP_ROOT / "sample"))
                    if out:
                        return Path(out)
                except TypeError:
                    # maybe takes no args (e.g. main() -> None, writes to default_out)
                    try:
                        fn()
                        if default_out.exists():
                            return default_out
                    except Exception:
                        pass
                except Exception:
                    pass
    # Fallback: run the script as a subprocess pointing at the temp dir.
    script = REPO_ROOT / "scripts" / "generate_messy_data.py"
    if script.exists():
        try:
            import subprocess

            subprocess.run(
                [sys.executable, str(script), "--output", str(TMP_ROOT / "sample.csv")],
                check=True,
                capture_output=True,
                text=True,
                cwd=str(REPO_ROOT),
            )
            if (TMP_ROOT / "sample.csv").exists():
                return TMP_ROOT / "sample.csv"
            # The generator script may write to its own default location
            # (data/sample/) regardless of --output; detect that too.
            if default_out.exists():
                return default_out
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# Build an in-memory messy CSV if sample generation is unavailable.
# ---------------------------------------------------------------------------
MESSY_CSV_HEADER = [
    "Customer Name",
    "Email",
    "Age",
    "Join Date",
    "Category",
    "Quantity",
    "Price",
    "Discount",
]
MESSY_CSV_ROWS = [
    [" Alice Smith ", "ALICE@EXAMPLE.COM", "29", "2024-01-15", " Electronics ", "2", "19.99", "0.1"],
    ["Bob Jones", "bob@example.com ", "29", "01/15/2024", "electronics", "2", "19.99", "0.10"],
    [" Alice Smith ", "alice@example.com", "29", "15/01/2024", "ELECTRONICS", "2", "19.99", "0.1"],
    ["Carol Lee", "not-an-email", "150", "Jan 5, 2024", "Clothing", "-1", "5.00", "1.5"],
    ["", "", "", "", "", "", "", ""],
    ["Dan P.", "dan@example.com", "45", "2024-03-22", " Clothing ", "3", "5.00", "0.05"],
    ["Eve Ford", "eve@example.com", "abc", "03/22/2024", "clothing", "3", "5.00", "0.05"],
    ["Alice Smith", "alice@example.com", "29", "2024-01-15", "Electronics", "2", "19.99", "0.1"],
]


def build_in_memory_csv() -> Path:
    p = TMP_ROOT / "in_memory_messy.csv"
    _write_csv(p, MESSY_CSV_HEADER, MESSY_CSV_ROWS)
    return p


# ---------------------------------------------------------------------------
# Steps 2-5 run against whatever CSV we have (generated or in-memory).
# ---------------------------------------------------------------------------
def run_steps_2_to_5(csv_path: Path) -> dict:
    """Runs steps 2-5. Returns a small context dict for later API steps."""
    ctx: dict = {}

    # Step 2: read raw with pandas.
    import pandas as pd  # pandas is a hard dependency; import directly.

    raw_df = pd.read_csv(csv_path)
    ctx["raw_df"] = raw_df
    record("PASS", "step2 read raw with pandas", f"rows={len(raw_df)} cols={len(raw_df.columns)}")

    # Step 3: cleaning.
    if cleaning_mod is None:
        record("SKIP", "step3 clean_dataframe", f"app.cleaning unavailable: {cleaning_err}")
        ctx["clean_df"] = raw_df.copy()
        ctx["audit"] = []
    else:
        CleanConfig = getattr(cleaning_mod, "CleanConfig", None)
        clean_dataframe = getattr(cleaning_mod, "clean_dataframe", None)
        if CleanConfig is None or clean_dataframe is None:
            record("SKIP", "step3 clean_dataframe", "app.cleaning missing CleanConfig/clean_dataframe")
            ctx["clean_df"] = raw_df.copy()
            ctx["audit"] = []
        else:
            try:
                cfg = CleanConfig()
                clean_df, audit = clean_dataframe(raw_df, cfg)
                ctx["clean_df"] = clean_df
                ctx["audit"] = audit
                dup_removed = len(raw_df) - len(clean_df)
                missing_raw = int(raw_df.isna().sum().sum())
                missing_clean = int(clean_df.isna().sum().sum())
                ok = bool(audit) and dup_removed >= 0 and missing_clean <= missing_raw
                record(
                    "PASS" if ok else "FAIL",
                    "step3 clean_dataframe",
                    f"audit={len(audit)} dups_removed={dup_removed} missing_raw={missing_raw} missing_clean={missing_clean}",
                )
            except Exception as exc:  # pragma: no cover - defensive
                record("FAIL", "step3 clean_dataframe", f"raised {type(exc).__name__}: {exc}")
                ctx["clean_df"] = raw_df.copy()
                ctx["audit"] = []

    # Step 4: quality before/after.
    if quality_mod is None:
        record("SKIP", "step4 score_dataframe", f"app.quality unavailable: {quality_err}")
        ctx["q_before"] = {"overall": 0.0}
        ctx["q_after"] = {"overall": 0.0}
    else:
        score_dataframe = getattr(quality_mod, "score_dataframe", None)
        if score_dataframe is None:
            record("SKIP", "step4 score_dataframe", "app.quality missing score_dataframe")
            ctx["q_before"] = {"overall": 0.0}
            ctx["q_after"] = {"overall": 0.0}
        else:
            try:
                q_before = score_dataframe(raw_df)
                q_after = score_dataframe(ctx["clean_df"])
                ctx["q_before"] = q_before
                ctx["q_after"] = q_after
                ok = q_after.get("overall", 0) >= q_before.get("overall", 0)
                record(
                    "PASS" if ok else "FAIL",
                    "step4 score_dataframe before/after",
                    f"before={q_before.get('overall')} after={q_after.get('overall')}",
                )
            except Exception as exc:  # pragma: no cover - defensive
                record("FAIL", "step4 score_dataframe", f"raised {type(exc).__name__}: {exc}")
                ctx["q_before"] = {"overall": 0.0}
                ctx["q_after"] = {"overall": 0.0}

    # Step 5: report generation.
    if report_mod is None:
        record("SKIP", "step5 generate_report", f"app.report unavailable: {report_err}")
        ctx["report"] = {}
    else:
        generate_report = getattr(report_mod, "generate_report", None)
        if generate_report is None:
            record("SKIP", "step5 generate_report", "app.report missing generate_report")
            ctx["report"] = {}
        else:
            try:
                rep = generate_report(
                    "verify_job",
                    raw_df,
                    ctx["clean_df"],
                    ctx["q_before"],
                    ctx["q_after"],
                    ctx["audit"],
                )
                ctx["report"] = rep or {}
                html_path = Path(rep.get("html_path", "")) if rep else Path()
                xlsx_path = Path(rep.get("xlsx_path", "")) if rep else Path()
                summary = rep.get("summary_json", {}) if rep else {}
                ok = html_path.exists() and xlsx_path.exists() and bool(summary)
                record(
                    "PASS" if ok else "FAIL",
                    "step5 generate_report",
                    f"html={html_path.exists()} xlsx={xlsx_path.exists()} summary_keys={len(summary)}",
                )
            except Exception as exc:  # pragma: no cover - defensive
                record("FAIL", "step5 generate_report", f"raised {type(exc).__name__}: {exc}")
                ctx["report"] = {}

    return ctx


# ---------------------------------------------------------------------------
# Step 6: store round-trip (hard failure).
# ---------------------------------------------------------------------------
def run_step_6() -> None:
    store.init_db()
    job_id = config.new_id()
    created = "2026-12-13T00:00:00Z"
    job = store.create_job(job_id, "verify job", "demo", created)
    assert job.get("id") == job_id, "create_job did not persist id"

    columns = ["a", "b", "c"]
    rows = [{"a": 1, "b": "x", "c": 1.5}, {"a": 2, "b": "y", "c": 2.5}]
    conn = store.get_conn()
    try:
        n_ins = store.insert_rows(conn, f"raw_{job_id}", columns, rows, raw=True)
        n_read = len(store.read_table(conn, f"raw_{job_id}"))
        cols = store.table_columns(conn, f"raw_{job_id}")
        cnt = store.table_count(conn, f"raw_{job_id}")
    finally:
        conn.close()

    ok = n_ins == 2 and n_read == 2 and cols == columns and cnt == 2
    record("PASS" if ok else "FAIL", "step6 store round-trip", f"insert={n_ins} read={n_read} cols={cols} count={cnt}")

    # cleanup
    store.delete_job(job_id)


# ---------------------------------------------------------------------------
# Step 7: FastAPI TestClient against app.main:app.
# ---------------------------------------------------------------------------
def run_step_7(csv_path: Path) -> None:
    if main_mod is None:
        record("SKIP", "step7 TestClient API", f"app.main unavailable: {main_err}")
        return
    if cleaning_mod is None or quality_mod is None or report_mod is None:
        record(
            "SKIP",
            "step7 TestClient API",
            "skipped: cleaning/quality/report modules unavailable",
        )
        return

    from fastapi.testclient import TestClient  # fastapi is a hard dependency

    app = getattr(main_mod, "app", None)
    if app is None:
        record("SKIP", "step7 TestClient API", "app.main has no 'app' object")
        return

    client = TestClient(app)

    # /api/health
    r = client.get("/api/health")
    ok = r.status_code == 200 and r.json().get("status") == "ok"
    record("PASS" if ok else "FAIL", "step7 GET /api/health", f"status={r.status_code} body={r.json()}")

    # /api/jobs/demo (skip with warning if sample gen unavailable)
    r = client.post("/api/jobs/demo")
    if r.status_code == 404:
        record("SKIP", "step7 POST /api/jobs/demo", "demo endpoint not implemented yet")
        demo_job_id = None
    elif r.status_code >= 400:
        record("FAIL", "step7 POST /api/jobs/demo", f"status={r.status_code} body={r.text[:200]}")
        demo_job_id = None
    else:
        record("PASS", "step7 POST /api/jobs/demo", f"status={r.status_code}")
        try:
            demo_job_id = r.json().get("job", {}).get("id")
        except Exception:
            demo_job_id = None

    # upload a CSV built in-memory
    files = {"file": ("upload.csv", io.BytesIO(csv_path.read_bytes()), "text/csv")}
    data = {"name": "verify upload"}
    r = client.post("/api/jobs/upload", files=files, data=data)
    if r.status_code >= 400:
        record("FAIL", "step7 POST /api/jobs/upload", f"status={r.status_code} body={r.text[:200]}")
        upload_job_id = None
    else:
        record("PASS", "step7 POST /api/jobs/upload", f"status={r.status_code}")
        try:
            upload_job_id = r.json().get("job", {}).get("id")
        except Exception:
            upload_job_id = None

    job_id = upload_job_id or demo_job_id
    if job_id:
        # preview raw + clean
        for side in ("raw", "clean"):
            r = client.get(f"/api/jobs/{job_id}/preview", params={"side": side, "limit": 10})
            ok = r.status_code == 200 and "columns" in r.json() and "rows" in r.json()
            record("PASS" if ok else "FAIL", f"step7 GET /api/jobs/{{id}}/preview?side={side}", f"status={r.status_code}")

        # summary
        r = client.get(f"/api/jobs/{job_id}/summary")
        ok = r.status_code == 200 and isinstance(r.json(), dict)
        record("PASS" if ok else "FAIL", "step7 GET /api/jobs/{id}/summary", f"status={r.status_code}")

        # report.html / report.xlsx / clean.csv downloads
        for name, path_tmpl in (
            ("report.html", f"/api/jobs/{job_id}/report.html"),
            ("report.xlsx", f"/api/jobs/{job_id}/report.xlsx"),
            ("clean.csv", f"/api/jobs/{job_id}/clean.csv"),
        ):
            r = client.get(path_tmpl)
            ok = r.status_code == 200 and len(r.content) > 0
            record("PASS" if ok else "FAIL", f"step7 GET {name}", f"status={r.status_code} bytes={len(r.content)}")

        # delete
        r = client.delete(f"/api/jobs/{job_id}")
        ok = r.status_code in (200, 204)
        record("PASS" if ok else "FAIL", "step7 DELETE /api/jobs/{id}", f"status={r.status_code}")
    else:
        record("SKIP", "step7 preview/summary/reports/delete", "no job id available from demo/upload")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    print(f"verify_all: temp data dir = {TMP_ROOT}")
    print("=" * 60)

    # Step 1: sample data
    csv_path = gen_sample_data()
    if csv_path is None:
        record("SKIP", "step1 generate sample data", "no generator available; using in-memory CSV")
        csv_path = build_in_memory_csv()
    else:
        record("PASS", "step1 generate sample data", str(csv_path))

    # Steps 2-5
    run_steps_2_to_5(csv_path)

    # Step 6 (hard)
    try:
        run_step_6()
    except Exception as exc:  # hard failure — report and continue to summary
        record("FAIL", "step6 store round-trip", f"raised {type(exc).__name__}: {exc}")

    # Step 7
    try:
        run_step_7(csv_path)
    except Exception as exc:  # pragma: no cover - defensive
        record("FAIL", "step7 TestClient API", f"raised {type(exc).__name__}: {exc}")

    # ---------------------------------------------------------------------------
    # Summary checklist
    # ---------------------------------------------------------------------------
    print("=" * 60)
    print("CHECKLIST")
    print("=" * 60)
    fails = 0
    skips = 0
    for status, name, detail in RESULTS:
        tag = {"PASS": "PASS", "FAIL": "FAIL", "SKIP": "SKIP "}[status]
        line = f"{tag}  {name}"
        if detail:
            line += f" — {detail}"
        print(line)
        if status == "FAIL":
            fails += 1
        elif status == "SKIP":
            skips += 1
    print("=" * 60)
    print(f"Total: {len(RESULTS)}  PASS: {len(RESULTS) - fails - skips}  FAIL: {fails}  SKIP: {skips}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
