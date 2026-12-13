"""Shared configuration for the Data Cleaning & Reporting Automation app."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Data directory (raw uploads, sqlite db, generated reports). Override for tests.
DATA_DIR = Path(os.environ.get("TNX_DATA_DIR", BASE_DIR / "data")).resolve()
DB_PATH = DATA_DIR / "app.db"
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "outputs"
SAMPLE_DIR = BASE_DIR / "data" / "sample"
WEB_DIR = BASE_DIR / "web"

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".xls"}

# Known range validations: column-name substring -> (min, max, human label)
RANGE_CHECKS = {
    "age": (0, 120, "age 0-120"),
    "quantity": (0, None, "quantity >= 0"),
    "price": (0, None, "price >= 0"),
    "discount": (0, 1, "discount 0-1"),
    "rating": (0, 5, "rating 0-5"),
    "percent": (0, 100, "percent 0-100"),
}

for _d in (DATA_DIR, UPLOAD_DIR, OUTPUT_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def new_id() -> str:
    import secrets

    return secrets.token_hex(4)
