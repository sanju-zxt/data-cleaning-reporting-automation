"""API tests (A5: app/main.py + app/routers/*). Pipeline-dependent tests skip
gracefully while app.cleaning (A2) is not built yet."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from app import config

CSV_BYTES = (
    b"name,email,age,category,spend\n"
    b"  Alice ,ALICE@EXAMPLE.COM,34,electronics,120.50\n"
    b"Bob,bob@example.com,29,home,42.00\n"
    b"Dana,dana@example.com,31,books,9.99\n"
)


def _cleaning_ready() -> bool:
    try:
        import app.cleaning  # noqa: F401
    except Exception:
        return False
    return True


def test_root_serves_ui_or_graceful_404(client):
    r = client.get("/")
    assert r.status_code in (200, 404)


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert isinstance(data["jobs"], int)


def test_jobs_list_contains_seeded(client, seeded_job):
    r = client.get("/api/jobs")
    assert r.status_code == 200
    jobs = r.json()
    assert isinstance(jobs, list)
    match = [j for j in jobs if j["id"] == seeded_job]
    assert match, "seeded job should appear in the list"
    j = match[0]
    assert j["name"] == "seeded"
    assert j["source"] == "upload"
    assert j["raw_count"] == 5


def test_job_detail_404(client):
    r = client.get("/api/jobs/doesnotexist")
    assert r.status_code == 404
    assert "detail" in r.json()


def test_job_detail_seeded(client, seeded_job):
    r = client.get(f"/api/jobs/{seeded_job}")
    assert r.status_code == 200
    d = r.json()
    assert d["id"] == seeded_job
    assert d["raw_count"] == 5
    assert "Customer ID" in d["raw_columns"]


def test_preview_raw_returns_seeded_rows(client, seeded_job, messy_rows):
    r = client.get(f"/api/jobs/{seeded_job}/preview", params={"side": "raw", "limit": 50})
    assert r.status_code == 200
    p = r.json()
    assert p["side"] == "raw"
    assert p["total"] == 5
    assert len(p["rows"]) == 5
    assert p["columns"] == list(messy_rows[0].keys())
    assert p["rows"][0]["Customer ID"] == "c-001"


def test_preview_clean_missing_table_is_empty(client, seeded_job):
    r = client.get(f"/api/jobs/{seeded_job}/preview", params={"side": "clean"})
    assert r.status_code == 200
    assert r.json()["total"] == 0


def test_preview_bad_side_422(client, seeded_job):
    r = client.get(f"/api/jobs/{seeded_job}/preview", params={"side": "nope"})
    assert r.status_code == 422


def test_preview_missing_job_404(client):
    assert client.get("/api/jobs/deadbeef/preview").status_code == 404


def test_upload_bad_extension_400(client):
    r = client.post("/api/jobs/upload", files={"file": ("data.txt", io.BytesIO(b"hello"), "text/plain")})
    assert r.status_code == 400
    assert "detail" in r.json()


def test_upload_too_large(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_BYTES", 8)
    r = client.post("/api/jobs/upload", files={"file": ("big.csv", io.BytesIO(CSV_BYTES), "text/csv")})
    assert r.status_code in (400, 413)


def test_upload_engine_not_ready_503(client):
    if _cleaning_ready():
        pytest.skip("cleaning engine present - 503 path not applicable")
    r = client.post("/api/jobs/upload", files={"file": ("mini.csv", io.BytesIO(CSV_BYTES), "text/csv")})
    assert r.status_code == 503
    assert r.json()["detail"] == "cleaning engine not ready"


def test_upload_runs_full_pipeline(client):
    if not _cleaning_ready():
        pytest.skip("cleaning engine (A2) not built yet")
    r = client.post(
        "/api/jobs/upload",
        files={"file": ("mini.csv", io.BytesIO(CSV_BYTES), "text/csv")},
        data={"name": "mini"},
    )
    assert r.status_code == 200, r.text
    job = r.json()["job"]
    assert job["source"] == "upload"
    assert job["name"] == "mini"
    assert job["raw_count"] == 3
    assert job["clean_count"] is not None and job["clean_count"] >= 1
    jid = job["id"]

    detail = client.get(f"/api/jobs/{jid}").json()
    assert detail["clean_columns"]
    assert detail["quality_after_json"]["overall"] >= 0
    assert isinstance(detail["audit"], list)

    prev = client.get(f"/api/jobs/{jid}/preview", params={"side": "clean", "limit": 10}).json()
    assert prev["total"] == job["clean_count"]

    assert client.get(f"/api/jobs/{jid}/summary").status_code == 200
    assert client.get(f"/api/jobs/{jid}/report.html").status_code == 200
    assert client.get(f"/api/jobs/{jid}/report.xlsx").status_code == 200
    csv_r = client.get(f"/api/jobs/{jid}/clean.csv")
    assert csv_r.status_code == 200
    assert "name" in csv_r.text.splitlines()[0]


def test_demo_200_when_sample_exists(client):
    if not (config.SAMPLE_DIR / "messy_customers.csv").is_file():
        pytest.skip("sample data not generated yet")
    if not _cleaning_ready():
        pytest.skip("cleaning engine (A2) not built yet")
    r = client.post("/api/jobs/demo")
    assert r.status_code == 200, r.text
    job = r.json()["job"]
    assert job["source"] == "demo"
    assert job["raw_count"] > 0


def test_demo_503_without_sample(client):
    if (config.SAMPLE_DIR / "messy_customers.csv").is_file():
        pytest.skip("sample exists")
    # demo auto-generates sample data via scripts/generate_messy_data.py -> 200, not 503
    if Path("scripts/generate_messy_data.py").exists():
        pytest.skip("demo auto-generates sample data (A1) -> 200, not 503")
    r = client.post("/api/jobs/demo")
    assert r.status_code == 503


def test_summary_404_for_seeded_job(client, seeded_job):
    assert client.get(f"/api/jobs/{seeded_job}/summary").status_code == 404


def test_report_files_404_for_seeded_job(client, seeded_job):
    assert client.get(f"/api/jobs/{seeded_job}/report.html").status_code == 404
    assert client.get(f"/api/jobs/{seeded_job}/report.xlsx").status_code == 404
    assert client.get(f"/api/jobs/{seeded_job}/clean.csv").status_code == 404


def test_delete_job(client, seeded_job):
    r = client.delete(f"/api/jobs/{seeded_job}")
    assert r.status_code == 200
    assert r.json()["detail"] == "deleted"
    assert client.get(f"/api/jobs/{seeded_job}").status_code == 404
    assert client.delete(f"/api/jobs/{seeded_job}").status_code == 404
