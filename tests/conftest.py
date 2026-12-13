from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import os
import tempfile

os.environ.setdefault("TNX_DATA_DIR", tempfile.mkdtemp(prefix="tnx-test-"))

from fastapi.testclient import TestClient  # noqa: E402

from app import store  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    store.init_db()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def messy_rows() -> list[dict]:
    """A small deliberately messy dataset used by cleaning/quality/API tests."""
    return [
        {"Customer ID": "c-001", " Name ": "  Alice   Smith ", "Email": "ALICE@EXAMPLE.COM ", "Age": "34", "Category": "electronics ", "Spend": "120.50", "Signup": "2024-01-15", "Rating": "4.5"},
        {"Customer ID": "C-001", " Name ": "Alice Smith", "Email": "alice@example.com", "Age": "34", "Category": "Electronics", "Spend": "120.5", "Signup": "15/01/2024", "Rating": "4.5"},  # duplicate
        {"Customer ID": "c-002", " Name ": "Bob", "Email": "bob@example.com", "Age": "", "Category": "HOME", "Spend": "-5", "Signup": "Jan 20, 2024", "Rating": "9"},  # missing age, bad spend/rating
        {"Customer ID": "c-003", " Name ": "", "Email": "", "Age": "notanumber", "Category": "", "Spend": "", "Signup": "", "Rating": ""},  # mostly empty
        {"Customer ID": "c-004", " Name ": "Dana", "Email": "dana@example.com", "Age": "29", "Category": "books", "Spend": "42.00", "Signup": "2024-03-02", "Rating": "3"},
    ]


@pytest.fixture()
def seeded_job(client, messy_rows):
    """Insert a raw job (no cleaning yet) and return its id."""
    from datetime import datetime, timezone

    from app import config, store

    store.init_db()
    job_id = config.new_id()
    store.create_job(job_id, "seeded", "upload", datetime.now(timezone.utc).isoformat())
    conn = store.get_conn()
    try:
        store.insert_rows(conn, f"raw_{job_id}", list(messy_rows[0].keys()), messy_rows, raw=True)
        conn.commit()
        store.update_job(job_id, {"raw_count": len(messy_rows), "raw_columns_json": list(messy_rows[0].keys())})
    finally:
        conn.close()
    return job_id
