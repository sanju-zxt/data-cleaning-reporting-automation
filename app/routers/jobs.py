"""Job API routes + the ingest -> clean -> quality -> report pipeline.

The pipeline modules (app.cleaning / app.quality / app.report, owned by other
agents) are imported lazily inside run_pipeline/_ensure_pipeline, so the app
boots fine before they exist; upload/demo then return 503.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from app import config, models, store

router = APIRouter(tags=["jobs"])

XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class PipelineUnavailable(RuntimeError):
    """Raised when app.cleaning / app.quality / app.report are not importable yet."""


def _load_pipeline_modules() -> tuple[Any, Any, Any]:
    """Lazy import of the A2/A3/A4 modules (they may not exist yet or be mid-write)."""
    try:
        from app import cleaning, quality, report
    except Exception as exc:  # ImportError, SyntaxError while A2 is writing, ...
        raise PipelineUnavailable(str(exc)) from exc
    return cleaning, quality, report


def _ensure_pipeline() -> None:
    try:
        _load_pipeline_modules()
    except PipelineUnavailable as exc:
        raise HTTPException(status_code=503, detail="cleaning engine not ready") from exc


def _sqlval(v: Any) -> Any:
    """Convert a pandas/numpy scalar into something sqlite3 can bind."""
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, np.generic):
        return v.item()
    if isinstance(v, (datetime, date, pd.Timestamp)):
        return v.isoformat()
    return v


def run_pipeline(job_id: str, raw_df: pd.DataFrame, source: str, name: str) -> dict[str, Any]:
    """Create the job row, ingest raw rows, clean, score before/after, report, persist all."""
    cleaning, quality, report = _load_pipeline_modules()
    created_at = datetime.now(timezone.utc).isoformat()
    store.create_job(job_id, name, source, created_at)

    raw_df = raw_df.where(pd.notna(raw_df), "")
    raw_cols = [str(c) for c in raw_df.columns]
    conn = store.get_conn()
    try:
        store.insert_rows(conn, f"raw_{job_id}", raw_cols, raw_df.to_dict(orient="records"), raw=True)
        conn.commit()
    finally:
        conn.close()

    try:
        clean_cfg = cleaning.CleanConfig()
    except TypeError:
        clean_cfg = cleaning.CleanConfig(
            fill_strategy={"numeric": "median", "categorical": "mode"},
            outlier_action="clip",
            dedup_keys=[],
            date_formats=[],
        )
    clean_df, audit = cleaning.clean_dataframe(raw_df, clean_cfg)
    clean_cols = [str(c) for c in clean_df.columns]
    clean_rows = [
        {c: _sqlval(r.get(c)) for c in clean_cols} for r in clean_df.to_dict(orient="records")
    ]
    conn = store.get_conn()
    try:
        store.insert_rows(conn, f"clean_{job_id}", clean_cols, clean_rows, raw=False)
        conn.commit()
    finally:
        conn.close()

    quality_before = quality.score_dataframe(raw_df)
    quality_after = quality.score_dataframe(clean_df)
    rep = report.generate_report(job_id, raw_df, clean_df, quality_before, quality_after, audit)

    out_dir = config.OUTPUT_DIR / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = rep.get("summary_json") or {}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    clean_df.to_csv(out_dir / "clean.csv", index=False)

    store.update_job(
        job_id,
        {
            "raw_count": int(len(raw_df)),
            "clean_count": int(len(clean_df)),
            "raw_columns_json": raw_cols,
            "clean_columns_json": clean_cols,
            "quality_before_json": quality_before,
            "quality_after_json": quality_after,
            "audit_json": audit,
            "report_html_path": str(rep.get("html_path") or ""),
            "report_xlsx_path": str(rep.get("xlsx_path") or ""),
        },
    )
    return store.get_job(job_id) or {}


def _read_table_bytes(data: bytes, ext: str) -> pd.DataFrame:
    """Parse an uploaded file to an all-string DataFrame (RAW view)."""
    if ext == ".csv":
        return pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False)
    return pd.read_excel(io.BytesIO(data), dtype=str)


def _overall(q: Any) -> float | None:
    if isinstance(q, dict) and q.get("overall") is not None:
        return float(q["overall"])
    return None


def _summary(job: dict[str, Any]) -> models.JobSummary:
    return models.JobSummary(
        id=job["id"],
        name=job.get("name") or "",
        source=job.get("source") or "",
        raw_count=job.get("raw_count"),
        clean_count=job.get("clean_count"),
        quality_before=_overall(job.get("quality_before_json")),
        quality_after=_overall(job.get("quality_after_json")),
        created_at=job.get("created_at"),
    )


def _detail(job: dict[str, Any]) -> models.JobDetail:
    qb = job.get("quality_before_json")
    qa = job.get("quality_after_json")
    return models.JobDetail(
        **_summary(job).model_dump(),
        raw_columns=job.get("raw_columns_json") or [],
        clean_columns=job.get("clean_columns_json") or [],
        quality_before_json=qb if isinstance(qb, dict) else None,
        quality_after_json=qa if isinstance(qa, dict) else None,
        audit=job.get("audit_json") or [],
        report_html_path=job.get("report_html_path") or None,
        report_xlsx_path=job.get("report_xlsx_path") or None,
    )


# --- routes (literal paths BEFORE the {job_id} ones so they win matching) ---


@router.get("/api/jobs", response_model=list[models.JobSummary])
def list_jobs() -> list[models.JobSummary]:
    return [_summary(j) for j in store.list_jobs()]


@router.post("/api/jobs/upload", response_model=models.UploadResponse)
async def upload_job(
    file: UploadFile = File(...), name: str | None = Form(default=None)
) -> models.UploadResponse:
    filename = file.filename or "upload"
    ext = Path(filename).suffix.lower()
    if ext not in config.ALLOWED_EXTENSIONS:
        raise HTTPException(
            400, f"unsupported file type '{ext or '(none)'}' - allowed: {sorted(config.ALLOWED_EXTENSIONS)}"
        )
    data = await file.read()
    if not data:
        raise HTTPException(400, "empty file")
    if len(data) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"file too large ({len(data)} bytes > {config.MAX_UPLOAD_BYTES})")
    _ensure_pipeline()
    try:
        raw_df = _read_table_bytes(data, ext)
    except Exception as exc:
        raise HTTPException(400, f"could not parse {filename}: {exc}") from exc
    if raw_df.empty or raw_df.shape[1] == 0:
        raise HTTPException(400, "file has no data rows/columns")

    job_id = config.new_id()
    dest = config.UPLOAD_DIR / f"{job_id}{ext}"
    dest.write_bytes(data)
    try:
        run_pipeline(job_id, raw_df, "upload", name or filename)
    except PipelineUnavailable as exc:
        raise HTTPException(503, "cleaning engine not ready") from exc
    except Exception as exc:
        store.delete_job(job_id)
        shutil.rmtree(config.OUTPUT_DIR / job_id, ignore_errors=True)
        dest.unlink(missing_ok=True)
        raise HTTPException(500, f"pipeline failed: {exc}") from exc
    return models.UploadResponse(job=_summary(store.get_job(job_id) or {}))


@router.post("/api/jobs/demo", response_model=models.UploadResponse)
def demo_job() -> models.UploadResponse:
    sample = config.SAMPLE_DIR / "messy_customers.csv"
    if not sample.is_file():
        gen = config.BASE_DIR / "scripts" / "generate_messy_data.py"
        if gen.is_file():
            subprocess.run([sys.executable, str(gen)], capture_output=True, text=True)
    if not sample.is_file():
        raise HTTPException(
            503, "demo data not available (data/sample/messy_customers.csv missing, no generator script)"
        )
    _ensure_pipeline()
    raw_df = pd.read_csv(sample, dtype="string", keep_default_na=False)
    if raw_df.empty:
        raise HTTPException(503, "demo data is empty")
    job_id = config.new_id()
    try:
        run_pipeline(job_id, raw_df, "demo", f"demo: {sample.name}")
    except PipelineUnavailable as exc:
        raise HTTPException(503, "cleaning engine not ready") from exc
    except Exception as exc:
        store.delete_job(job_id)
        shutil.rmtree(config.OUTPUT_DIR / job_id, ignore_errors=True)
        raise HTTPException(500, f"pipeline failed: {exc}") from exc
    return models.UploadResponse(job=_summary(store.get_job(job_id) or {}))


@router.get("/api/jobs/{job_id}", response_model=models.JobDetail)
def job_detail(job_id: str) -> models.JobDetail:
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return _detail(job)


@router.delete("/api/jobs/{job_id}", response_model=models.MessageResponse)
def delete_job(job_id: str) -> models.MessageResponse:
    if not store.delete_job(job_id):
        raise HTTPException(404, "job not found")
    shutil.rmtree(config.OUTPUT_DIR / job_id, ignore_errors=True)
    for f in config.UPLOAD_DIR.glob(f"{job_id}.*"):
        try:
            f.unlink()
        except OSError:
            pass
    return models.MessageResponse(detail="deleted")


@router.get("/api/jobs/{job_id}/preview", response_model=models.PreviewResponse)
def preview(
    job_id: str,
    side: Literal["raw", "clean"] = "raw",
    limit: int = Query(50, ge=1, le=500),
) -> models.PreviewResponse:
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    table = f"{side}_{job_id}"
    conn = store.get_conn()
    try:
        cols = store.table_columns(conn, table)
        rows = store.read_table(conn, table, limit=limit)
        total = store.table_count(conn, table)
    finally:
        conn.close()
    return models.PreviewResponse(side=side, columns=cols, rows=rows, total=total, limit=limit)


@router.get("/api/jobs/{job_id}/summary")
def job_summary(job_id: str) -> Any:
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    p = config.OUTPUT_DIR / job_id / "summary.json"
    if not p.is_file():
        raise HTTPException(404, "summary not available for this job")
    return json.loads(p.read_text(encoding="utf-8"))


def _report_response(job_id: str, field: str, media_type: str, filename: str) -> FileResponse:
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    raw = job.get(field)
    if not raw:
        raise HTTPException(404, "report not generated for this job")
    p = Path(str(raw))
    if not p.is_absolute():
        p = config.BASE_DIR / p
    if not p.is_file():
        raise HTTPException(404, "report file missing on disk")
    return FileResponse(p, media_type=media_type, filename=filename)


@router.get("/api/jobs/{job_id}/report.html")
def report_html(job_id: str) -> FileResponse:
    return _report_response(job_id, "report_html_path", "text/html", f"{job_id}-report.html")


@router.get("/api/jobs/{job_id}/report.xlsx")
def report_xlsx(job_id: str) -> FileResponse:
    return _report_response(job_id, "report_xlsx_path", XLSX_MEDIA, f"{job_id}-report.xlsx")


@router.get("/api/jobs/{job_id}/clean.csv")
def clean_csv(job_id: str) -> Any:
    job = store.get_job(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    p = config.OUTPUT_DIR / job_id / "clean.csv"
    if p.is_file():
        return FileResponse(p, media_type="text/csv", filename=f"{job_id}-clean.csv")
    conn = store.get_conn()
    try:
        cols = store.table_columns(conn, f"clean_{job_id}")
        if not cols:
            raise HTTPException(404, "clean table not available for this job")
        rows = store.read_table(conn, f"clean_{job_id}")
    finally:
        conn.close()
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{job_id}-clean.csv"'},
    )
