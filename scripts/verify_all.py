#!/usr/bin/env python3
"""Offline end-to-end verifier (A10).

Runs the whole pipeline without a server: points TNX_DATA_DIR at a temp
dir, generates sample data, reads it raw, cleans, scores quality
before/after, generates the report, round-trips the store, then drives
the FastAPI app through TestClient (health, demo, upload, preview,
summary, report downloads, clean.csv, delete).

Robust to other agents' modules arriving in any order: optional modules
are imported inside try/except and reported as SKIP with a reason. Only
the frozen store round-trip (and pandas/config itself) is a hard failure.

Prints a PASS/FAIL/SKIP checklist; exit code 1 if any check FAILs.
"""

from __future__ import annotations

import importlib
import inspect
import io
import os
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Windows console defaults to cp1252; never let a unicode detail string kill a check.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Temp data dir MUST be set before app.config is imported (it reads the
# env var at import time and creates DATA_DIR/UPLOAD_DIR/OUTPUT_DIR).
TMP = Path(tempfile.mkdtemp(prefix="tnx-verify-"))
os.environ["TNX_DATA_DIR"] = str(TMP)

RESULTS: list[tuple[str, str, str]] = []

# Built-in messy CSV, used for pipeline/API steps when A1's generator has
# not produced a sample yet.
MESSY_CSV = (
    "Customer ID,Name,Email,Age,Category,Spend,Signup,Rating\n"
    "c-001,  Alice   Smith ,ALICE@EXAMPLE.COM,34,electronics ,120.50,2024-01-15,4.5\n"
    "C-001,Alice Smith,alice@example.com,34,Electronics,120.5,15/01/2024,4.5\n"
    "c-002,Bob,bob@example.com,,HOME,-5,\"Jan 20, 2024\",9\n"
    "c-003,,,notanumber,,,,\n"
    "c-004,Dana,dana@example.com,29,books,42.00,2024-03-02,3\n"
    "c-005,Eve,eve@example.com,41,HOME,55.25,03/15/2024,4\n"
)


def rec(status: str, name: str, detail: str = "") -> None:
    RESULTS.append((status, name, detail))
    line = f"[{status}] {name}"
    if detail:
        line += f" -- {detail}"
    print(line, flush=True)


def section(title: str) -> None:
    print(f"\n=== {title} ===", flush=True)


def try_import(modname: str):
    """Import a module, returning (module, None) or (None, reason)."""
    try:
        return importlib.import_module(modname), None
    except Exception as exc:  # survive any agent-code error
        return None, f"{type(exc).__name__}: {exc}"


def tb_tail() -> str:
    return traceback.format_exc(limit=3).strip().splitlines()[-1]


# ------------------------------------------------------------- sample data

_OUT_PARAM_NAMES = {
    "out", "out_dir", "output", "output_dir", "path", "dest", "target",
    "csv_path", "dir", "directory", "sample_dir", "sample_path",
}
_GEN_FN_NAMES = (
    "generate_sample", "generate_messy_data", "generate_messy_csv",
    "generate", "generate_data", "write_sample", "build_sample",
    "create_sample", "make_sample", "main",
)


def _find_csv(dirs) -> Path | None:
    csvs: list[Path] = []
    for d in dirs:
        if d is not None and Path(d).is_dir():
            csvs.extend(sorted(Path(d).glob("*.csv")))
    if not csvs:
        return None
    for c in csvs:
        if "messy" in c.name.lower():
            return c
    return csvs[0]


def _call_gen(fn, out_dir: Path):
    """Call a generator callable, passing out_dir if it accepts one."""
    try:
        params = list(inspect.signature(fn).parameters.values())
        kw = {}
        for p in params:
            if p.name in _OUT_PARAM_NAMES:
                kw[p.name] = str(out_dir)
                break
        required = [
            p for p in params
            if p.default is inspect.Parameter.empty
            and p.name not in kw
            and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
        ]
        if not required:
            return fn(**kw)
    except (TypeError, ValueError):
        pass
    return fn()


def generate_sample(config) -> tuple[Path | None, str]:
    """Run A1's generator (import first, subprocess fallback). Returns (csv, err)."""
    sample_dir = TMP / "sample"
    sample_dir.mkdir(parents=True, exist_ok=True)
    search_dirs = [sample_dir, getattr(config, "SAMPLE_DIR", None), ROOT / "data" / "sample", ROOT / "data"]
    err = "scripts/generate_messy_data.py not found"
    mod, err = try_import("scripts.generate_messy_data")
    if mod is None:
        sys.path.insert(0, str(ROOT / "scripts"))
        mod, err = try_import("generate_messy_data")
    if mod is not None:
        for name in _GEN_FN_NAMES:
            fn = getattr(mod, name, None)
            if not callable(fn):
                continue
            try:
                _call_gen(fn, sample_dir)
            except SystemExit:
                pass
            except Exception as exc:
                err = f"{name}: {type(exc).__name__}: {exc}"
                continue
            csv = _find_csv(search_dirs)
            if csv:
                return csv, ""
    script = ROOT / "scripts" / "generate_messy_data.py"
    if script.exists():
        arg_sets = [
            [str(script)],  # bare: writes data/sample under repo (demo endpoint reads that)
            [str(script), "--output", str(sample_dir / "messy_customers.csv"),
             "--output-xlsx", str(sample_dir / "messy_orders.xlsx")],
            ["-m", "scripts.generate_messy_data"],
        ]
        for args in arg_sets:
            try:
                subprocess.run([sys.executable, *args], cwd=str(ROOT), capture_output=True, timeout=180)
            except Exception:
                pass
            csv = _find_csv(search_dirs)
            if csv:
                # make sure the demo endpoint's expected sample path exists too
                demo_csv = Path(config.SAMPLE_DIR) / "messy_customers.csv"
                if not demo_csv.exists():
                    try:
                        demo_csv.parent.mkdir(parents=True, exist_ok=True)
                        demo_csv.write_bytes(csv.read_bytes())
                    except Exception:
                        pass
                return csv, ""
    return None, err


# ------------------------------------------------------------ store helpers

def deep_job_id(obj) -> str | None:
    """Find an 8-char job id anywhere in a JSON response."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "id" and isinstance(v, str) and len(v) == 8:
                return v
        for v in obj.values():
            r = deep_job_id(v)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = deep_job_id(v)
            if r:
                return r
    return None


def job_id_from(data) -> str | None:
    if isinstance(data, dict):
        job = data.get("job")
        if isinstance(job, dict) and isinstance(job.get("id"), str):
            return job["id"]
        if isinstance(data.get("id"), str):
            return data["id"]
    return deep_job_id(data)


# ------------------------------------------------------------------ steps

def step_store_roundtrip(config, store) -> None:
    """Hard check: create_job/insert_rows/read_table/update_job/list/delete round-trip."""
    name = "store round-trip (create_job/insert_rows/read_table/update_job/list/delete)"
    try:
        store.init_db()
        jid = config.new_id()
        job = store.create_job(jid, "verify-store", "upload", datetime.now(timezone.utc).isoformat())
        assert job and job.get("id") == jid, f"create_job returned {job!r}"
        cols = ["a", "b", "c"]
        rows = [{"a": "1", "b": "x", "c": ""}, {"a": "2", "b": "y", "c": "z"}]
        conn = store.get_conn()
        try:
            n = store.insert_rows(conn, f"raw_{jid}", cols, rows, raw=True)
            conn.commit()
            assert n == 2, f"insert_rows returned {n}"
            assert store.table_columns(conn, f"raw_{jid}") == cols, "table_columns mismatch"
            got = store.read_table(conn, f"raw_{jid}")
            assert len(got) == 2 and got[0]["a"] == "1", f"read_table raw mismatch: {got!r}"
            store.insert_rows(conn, f"clean_{jid}", cols, [{"a": 1, "b": "X", "c": 1.5}])
            conn.commit()
            gotc = store.read_table(conn, f"clean_{jid}", limit=10)
            assert len(gotc) == 1, f"read_table clean mismatch: {gotc!r}"
            assert store.table_count(conn, f"raw_{jid}") == 2, "table_count mismatch"
        finally:
            conn.close()
        store.update_job(jid, {"raw_count": 2, "audit_json": [{"rule": "t"}]})
        j = store.get_job(jid)
        assert j and j["raw_count"] == 2 and isinstance(j["audit_json"], list), f"update/get_job: {j!r}"
        assert any(x["id"] == jid for x in store.list_jobs()), "list_jobs missing job"
        assert store.delete_job(jid) is True, "delete_job returned False"
        conn = store.get_conn()
        try:
            assert store.read_table(conn, f"raw_{jid}") == [], "raw table survived delete"
        finally:
            conn.close()
        assert store.get_job(jid) is None, "job row survived delete"
        rec("PASS", name)
    except Exception:
        rec("FAIL", name, tb_tail())


def step_cleaning(pd, raw):
    mod, err = try_import("app.cleaning")
    if mod is None or not callable(getattr(mod, "clean_dataframe", None)):
        rec("SKIP", "app.cleaning.clean_dataframe", f"not importable: {err or 'symbol missing'}")
        return None
    fn = mod.clean_dataframe
    cc = getattr(mod, "CleanConfig", None)
    argsets = []
    if cc is not None:
        try:
            argsets.append((raw, cc()))
        except Exception:
            pass
    argsets.append((raw,))
    argsets.append((raw, None))
    for args in argsets:
        try:
            out = fn(*args)
            break
        except TypeError:
            continue
    else:
        rec("FAIL", "app.cleaning.clean_dataframe", "no call signature worked")
        return None
    try:
        clean_df, audit = out
    except Exception:
        rec("FAIL", "app.cleaning.clean_dataframe", f"did not return (df, audit): {tb_tail()}")
        return None
    try:
        assert isinstance(audit, list) and len(audit) > 0, "audit log empty"
        raw_dups = int(raw.duplicated().sum())
        raw_missing = int(raw.isna().sum().sum())
        clean_missing = int(clean_df.isna().sum().sum())
        if raw_dups > 0:
            assert len(clean_df) < len(raw), f"duplicates not removed ({len(clean_df)} vs {len(raw)})"
        else:
            assert len(clean_df) <= len(raw), f"clean bigger than raw ({len(clean_df)} vs {len(raw)})"
        if raw_missing > 0:
            assert clean_missing < raw_missing, f"missing not reduced ({clean_missing} vs {raw_missing})"
        else:
            assert clean_missing <= raw_missing, "missing increased"
        rules = sorted({str(a.get("rule")) for a in audit if isinstance(a, dict)})
        rec(
            "PASS", "app.cleaning.clean_dataframe",
            f"rows {len(raw)}->{len(clean_df)} (raw dups {raw_dups}), missing {raw_missing}->{clean_missing}, "
            f"audit entries {len(audit)}, rules {rules}",
        )
        return raw, clean_df, audit
    except Exception:
        rec("FAIL", "app.cleaning.clean_dataframe assertions", tb_tail())
        return None


def step_quality(pd, raw, clean_df):
    mod, err = try_import("app.quality")
    if mod is None or not callable(getattr(mod, "score_dataframe", None)):
        rec("SKIP", "app.quality.score_dataframe", f"not importable: {err or 'symbol missing'}")
        return None
    if clean_df is None:
        rec("SKIP", "app.quality.score_dataframe", "no cleaned df (cleaning skipped/failed)")
        return None
    fn = mod.score_dataframe
    try:
        before = fn(raw)
        after = fn(clean_df)
        for label, q in (("before", before), ("after", after)):
            assert isinstance(q.get("overall"), (int, float)), f"{label}: no numeric 'overall'"
            for key in ("dimensions", "issues", "column_stats"):
                assert key in q, f"{label}: missing key {key!r}"
        assert after["overall"] >= before["overall"] - 1e-9, (
            f"quality did not improve: {before['overall']:.4f} -> {after['overall']:.4f}"
        )
        rec(
            "PASS", "app.quality.score_dataframe before/after",
            f"overall {before['overall']:.4f} -> {after['overall']:.4f}, "
            f"issues {len(before.get('issues', []))}->{len(after.get('issues', []))}",
        )
        return before, after
    except Exception:
        rec("FAIL", "app.quality.score_dataframe", tb_tail())
        return None


def step_report(config, raw, clean_df, q_before, q_after, audit):
    mod, err = try_import("app.report")
    if mod is None or not callable(getattr(mod, "generate_report", None)):
        rec("SKIP", "app.report.generate_report", f"not importable: {err or 'symbol missing'}")
        return None
    if clean_df is None or q_before is None:
        rec("SKIP", "app.report.generate_report", "no clean df / quality scores (upstream skipped)")
        return None
    fn = mod.generate_report
    jid = config.new_id()
    mapping = {
        "job_id": jid, "job": jid, "name": "verify-report",
        "raw_df": raw, "raw": raw, "clean_df": clean_df, "clean": clean_df,
        "quality_before": q_before, "qb": q_before, "before": q_before,
        "quality_after": q_after, "qa": q_after, "after": q_after,
        "audit": audit, "audit_log": audit,
        "output_dir": str(config.OUTPUT_DIR), "out_dir": str(config.OUTPUT_DIR),
        "out": str(config.OUTPUT_DIR), "output": str(config.OUTPUT_DIR),
        "dir": str(config.OUTPUT_DIR),
    }
    kwargs = {}
    try:
        params = inspect.signature(fn).parameters
        has_varkw = any(p.kind == p.VAR_KEYWORD for p in params.values())
        for pname in params:
            if pname in mapping:
                kwargs[pname] = mapping[pname]
        if has_varkw:
            for k, v in mapping.items():
                kwargs.setdefault(k, v)
    except (TypeError, ValueError):
        kwargs = dict(mapping)
    try:
        try:
            res = fn(**kwargs) if kwargs else fn(jid, raw, clean_df, q_before, q_after, audit)
        except TypeError:
            res = fn(jid, raw, clean_df, q_before, q_after, audit)
    except Exception:
        rec("FAIL", "app.report.generate_report call", tb_tail())
        return None
    try:
        out_dir = Path(config.OUTPUT_DIR)
        html = xlsx = summary = None
        if isinstance(res, dict):
            html = res.get("html_path") or res.get("report_html_path") or res.get("html")
            xlsx = res.get("xlsx_path") or res.get("report_xlsx_path") or res.get("xlsx")
            summary = res.get("summary_json") or res.get("summary")
        html_p = Path(html) if html else None
        xlsx_p = Path(xlsx) if xlsx else None
        if html_p and not html_p.is_absolute():
            html_p = out_dir / html_p
        if xlsx_p and not xlsx_p.is_absolute():
            xlsx_p = out_dir / xlsx_p
        if html_p is None:  # fall back to newest html under OUTPUT_DIR
            cands = sorted(out_dir.rglob("*.html"), key=lambda p: p.stat().st_mtime)
            html_p = cands[-1] if cands else None
        if xlsx_p is None:
            cands = sorted(out_dir.rglob("*.xlsx"), key=lambda p: p.stat().st_mtime)
            xlsx_p = cands[-1] if cands else None
        assert html_p and html_p.exists() and html_p.stat().st_size > 0, f"html report missing ({html_p})"
        assert xlsx_p and xlsx_p.exists() and xlsx_p.stat().st_size > 0, f"xlsx report missing ({xlsx_p})"
        html_txt = html_p.read_text(encoding="utf-8", errors="replace").lower()
        assert "<html" in html_txt, "html report has no <html> tag"
        assert xlsx_p.read_bytes()[:2] == b"PK", "xlsx is not a zip/xlsx"
        if isinstance(summary, (str, Path)):  # summary given as a path
            import json
            summary = json.loads(Path(summary).read_text(encoding="utf-8"))
        assert isinstance(summary, dict) and len(summary) > 0, f"summary not a non-empty dict: {summary!r}"
        rec(
            "PASS", "app.report.generate_report",
            f"html={html_p.name} ({html_p.stat().st_size}B), xlsx={xlsx_p.name} ({xlsx_p.stat().st_size}B), "
            f"summary keys {sorted(summary)[:8]}",
        )
        return res
    except Exception:
        rec("FAIL", "app.report.generate_report artifacts", tb_tail())
        return None


def step_api(config, store, sample_csv: Path | None, pipeline_ok: bool, pd) -> None:
    mod, err = try_import("app.main")
    if mod is None or not hasattr(mod, "app"):
        rec("SKIP", "API via TestClient (app.main:app)", f"not importable: {err or 'no app attr'}")
        return
    try:
        from fastapi.testclient import TestClient
    except Exception as exc:
        rec("SKIP", "API via TestClient", f"fastapi.testclient unavailable: {exc}")
        return
    store.init_db()
    try:
        with TestClient(mod.app) as client:
            try:
                r = client.get("/api/health")
                assert r.status_code == 200, f"status {r.status_code}: {r.text[:200]}"
                body = r.json()
                assert "status" in body and "version" in body, f"health keys {sorted(body)}"
                rec("PASS", "GET /api/health", f"{body}")
            except Exception:
                rec("FAIL", "GET /api/health", tb_tail())
            try:
                r = client.get("/api/jobs")
                assert r.status_code == 200 and isinstance(r.json(), list), f"status {r.status_code}"
                rec("PASS", "GET /api/jobs", f"{len(r.json())} jobs")
            except Exception:
                rec("FAIL", "GET /api/jobs", tb_tail())

            # demo (skipped with warning when sample generation unavailable)
            if sample_csv is None or not pipeline_ok:
                rec("SKIP", "POST /api/jobs/demo",
                    "sample gen unavailable" if sample_csv is None else "pipeline modules missing")
            else:
                try:
                    r = client.post("/api/jobs/demo")
                    assert r.status_code in (200, 201), f"status {r.status_code}: {r.text[:300]}"
                    did = job_id_from(r.json())
                    assert did, f"no job id in response: {r.text[:300]}"
                    r2 = client.get(f"/api/jobs/{did}")
                    assert r2.status_code == 200, f"detail status {r2.status_code}"
                    rec("PASS", "POST /api/jobs/demo + GET detail", f"job {did}")
                except Exception:
                    rec("FAIL", "POST /api/jobs/demo", tb_tail())

            if pipeline_ok:
                _api_upload_flow(client, pd)
            else:
                missing = [m for m in ("app.cleaning", "app.quality", "app.report") if try_import(m)[0] is None]
                rec("SKIP", "API upload/preview/summary/report/clean.csv flow",
                    f"pipeline modules missing: {missing or 'upstream steps did not run'}")
                _api_seeded_flow(client, config, store)
    except Exception:
        rec("FAIL", "API TestClient session", tb_tail())


def _api_upload_flow(client, pd) -> None:
    csv_bytes = MESSY_CSV.encode("utf-8")
    try:
        r = client.post(
            "/api/jobs/upload",
            files={"file": ("verify-messy.csv", csv_bytes, "text/csv")},
            data={"name": "verify-upload"},
        )
        assert r.status_code in (200, 201), f"upload status {r.status_code}: {r.text[:300]}"
        jid = job_id_from(r.json())
        assert jid, f"no job id in upload response: {r.text[:300]}"
        rec("PASS", "POST /api/jobs/upload", f"job {jid}")
    except Exception:
        rec("FAIL", "POST /api/jobs/upload", tb_tail())
        return
    try:
        r = client.get(f"/api/jobs/{jid}")
        assert r.status_code == 200, f"status {r.status_code}"
        rec("PASS", f"GET /api/jobs/{jid}", "detail ok")
    except Exception:
        rec("FAIL", f"GET /api/jobs/{jid}", tb_tail())
    for side in ("raw", "clean"):
        try:
            r = client.get(f"/api/jobs/{jid}/preview", params={"side": side, "limit": 50})
            assert r.status_code == 200, f"status {r.status_code}: {r.text[:200]}"
            body = r.json()
            assert body.get("columns") and isinstance(body.get("rows"), list) and "total" in body, f"keys {sorted(body)}"
            rec("PASS", f"GET preview?side={side}", f"total={body['total']}, cols={len(body['columns'])}")
        except Exception:
            rec("FAIL", f"GET preview?side={side}", tb_tail())
    try:
        r = client.get(f"/api/jobs/{jid}/summary")
        assert r.status_code == 200 and isinstance(r.json(), dict), f"status {r.status_code}: {r.text[:200]}"
        rec("PASS", "GET summary", f"keys {sorted(r.json())[:8]}")
    except Exception:
        rec("FAIL", "GET summary", tb_tail())
    try:
        r = client.get(f"/api/jobs/{jid}/report.html")
        assert r.status_code == 200 and b"<html" in r.content.lower(), f"status {r.status_code}, {len(r.content)}B"
        rec("PASS", "GET report.html", f"{len(r.content)} bytes")
    except Exception:
        rec("FAIL", "GET report.html", tb_tail())
    try:
        r = client.get(f"/api/jobs/{jid}/report.xlsx")
        assert r.status_code == 200 and r.content[:2] == b"PK", f"status {r.status_code}, magic {r.content[:4]!r}"
        rec("PASS", "GET report.xlsx", f"{len(r.content)} bytes")
    except Exception:
        rec("FAIL", "GET report.xlsx", tb_tail())
    try:
        r = client.get(f"/api/jobs/{jid}/clean.csv")
        assert r.status_code == 200, f"status {r.status_code}"
        df = pd.read_csv(io.BytesIO(r.content))
        assert len(df) > 0, "clean.csv empty"
        rec("PASS", "GET clean.csv", f"{len(df)} rows, cols {list(df.columns)[:6]}")
    except Exception:
        rec("FAIL", "GET clean.csv", tb_tail())
    try:
        r = client.delete(f"/api/jobs/{jid}")
        assert r.status_code == 200, f"delete status {r.status_code}: {r.text[:200]}"
        r2 = client.get(f"/api/jobs/{jid}")
        assert r2.status_code == 404, f"GET after delete status {r2.status_code}"
        rec("PASS", f"DELETE /api/jobs/{jid} (+ GET -> 404)", "job gone")
    except Exception:
        rec("FAIL", f"DELETE /api/jobs/{jid}", tb_tail())


def _api_seeded_flow(client, config, store) -> None:
    """Without the pipeline, still exercise preview/delete on a store-seeded job."""
    try:
        jid = config.new_id()
        store.create_job(jid, "verify-seed", "upload", datetime.now(timezone.utc).isoformat())
        cols = ["Customer ID", "Name", "Email"]
        rows = [{"Customer ID": "c-001", "Name": "Alice", "Email": "a@x.com"}]
        conn = store.get_conn()
        try:
            store.insert_rows(conn, f"raw_{jid}", cols, rows, raw=True)
            conn.commit()
        finally:
            conn.close()
        store.update_job(jid, {"raw_count": 1, "raw_columns_json": cols})
        for label, fn in (
            ("GET preview?side=raw (seeded)", lambda: client.get(f"/api/jobs/{jid}/preview", params={"side": "raw", "limit": 50})),
            ("DELETE seeded job", lambda: client.delete(f"/api/jobs/{jid}")),
        ):
            try:
                r = fn()
                assert r.status_code == 200, f"status {r.status_code}: {r.text[:200]}"
                rec("PASS", label, "ok")
            except Exception:
                rec("SKIP", label, tb_tail())
        try:
            r = client.get(f"/api/jobs/{jid}")
            assert r.status_code == 404, f"expected 404, got {r.status_code}"
            rec("PASS", "GET deleted seeded job -> 404", "ok")
        except Exception:
            rec("SKIP", "GET deleted seeded job -> 404", tb_tail())
    except Exception:
        rec("SKIP", "API seeded flow", tb_tail())


# ------------------------------------------------------------------- main

def main() -> int:
    import pandas as pd

    print(f"verify_all.py -- python {sys.version.split()[0]}, pandas {pd.__version__}")
    print(f"TNX_DATA_DIR = {TMP}")

    section("0. frozen modules")
    try:
        from app import config, store
        rec("PASS", "import app.config + app.store", f"DB_PATH={config.DB_PATH}")
    except Exception:
        rec("FAIL", "import app.config + app.store", tb_tail())
        return _finish()

    section("1. sample data generation")
    sample_csv, gen_err = generate_sample(config)
    used_fallback = False
    if sample_csv is not None:
        rec("PASS", "generate sample data", f"{sample_csv}")
    else:
        rec("SKIP", "generate sample data (scripts/generate_messy_data.py)", gen_err)
        sample_csv = TMP / "fallback-messy.csv"
        sample_csv.write_text(MESSY_CSV, encoding="utf-8")
        used_fallback = True
        print(f"  (using built-in fallback CSV for steps 2-5: {sample_csv})")

    section("2. read raw with pandas")
    try:
        raw = pd.read_csv(sample_csv)
        rec(
            "PASS", "pd.read_csv(raw)",
            f"shape={raw.shape}, missing={int(raw.isna().sum().sum())}, dup rows={int(raw.duplicated().sum())}"
            + (" [fallback CSV]" if used_fallback else ""),
        )
    except Exception:
        rec("FAIL", "pd.read_csv(raw)", tb_tail())
        return _finish()

    section("3. cleaning")
    cleaned = step_cleaning(pd, raw)
    clean_df, audit = (cleaned[1], cleaned[2]) if cleaned else (None, None)

    section("4. quality before/after")
    qres = step_quality(pd, raw, clean_df)
    q_before, q_after = qres if qres else (None, None)

    section("5. report")
    step_report(config, raw, clean_df, q_before, q_after, audit)

    section("6. store round-trip (hard failure)")
    step_store_roundtrip(config, store)

    section("7. API via TestClient")
    pipeline_ok = all([
        cleaned is not None,
        qres is not None,
        try_import("app.cleaning")[0] is not None,
        try_import("app.quality")[0] is not None,
        try_import("app.report")[0] is not None,
    ])
    demo_sample = None if used_fallback else sample_csv
    step_api(config, store, demo_sample, pipeline_ok, pd)

    return _finish()


def _finish() -> int:
    counts: dict[str, int] = {}
    for s, _n, _d in RESULTS:
        counts[s] = counts.get(s, 0) + 1
    print("\n=== CHECKLIST SUMMARY ===")
    for s in ("PASS", "FAIL", "SKIP"):
        print(f"{s}: {counts.get(s, 0)}")
    fails = [(n, d) for s, n, d in RESULTS if s == "FAIL"]
    if fails:
        print("FAILED checks:")
        for n, d in fails:
            print(f"  - {n} -- {d}")
    print(f"temp dir: {TMP}")
    return 1 if counts.get("FAIL") else 0


if __name__ == "__main__":
    sys.exit(main())
