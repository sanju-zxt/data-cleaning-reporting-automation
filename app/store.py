"""SQLite storage layer. FROZEN - other agents import from here, never edit."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from . import config

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  name TEXT,
  source TEXT,
  raw_count INTEGER,
  clean_count INTEGER,
  raw_columns_json TEXT,
  clean_columns_json TEXT,
  quality_before_json TEXT,
  quality_after_json TEXT,
  audit_json TEXT,
  report_html_path TEXT,
  report_xlsx_path TEXT,
  created_at TEXT
);
"""


def get_conn(db_path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path or config.DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(db_path: Path | None = None) -> None:
    with _lock:
        conn = get_conn(db_path)
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()


def create_job(
    job_id: str,
    name: str,
    source: str,
    created_at: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    with _lock:
        conn = get_conn(db_path)
        try:
            conn.execute(
                "INSERT INTO jobs (id, name, source, created_at) VALUES (?,?,?,?)",
                (job_id, name, source, created_at),
            )
            conn.commit()
        finally:
            conn.close()
    return get_job(job_id, db_path) or {}


def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for k in (
        "raw_columns_json",
        "clean_columns_json",
        "quality_before_json",
        "quality_after_json",
        "audit_json",
    ):
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except (json.JSONDecodeError, TypeError):
                pass
    return d


def get_job(job_id: str, db_path: Path | None = None) -> dict[str, Any] | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None
    finally:
        conn.close()


def list_jobs(db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC"
        ).fetchall()
        return [_row_to_job(r) for r in rows]
    finally:
        conn.close()


def update_job(job_id: str, fields: dict[str, Any], db_path: Path | None = None) -> None:
    """Update job columns. List/dict values are JSON-encoded automatically."""
    if not fields:
        return
    cols = []
    vals: list[Any] = []
    for k, v in fields.items():
        cols.append(f"{k}=?")
        if isinstance(v, (list, dict)):
            v = json.dumps(v)
        vals.append(v)
    vals.append(job_id)
    with _lock:
        conn = get_conn(db_path)
        try:
            conn.execute(
                f"UPDATE jobs SET {', '.join(cols)} WHERE id=?", vals
            )
            conn.commit()
        finally:
            conn.close()


def delete_job(job_id: str, db_path: Path | None = None) -> bool:
    with _lock:
        conn = get_conn(db_path)
        try:
            cur = conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            conn.execute(f"DROP TABLE IF EXISTS raw_{job_id}")
            conn.execute(f"DROP TABLE IF EXISTS clean_{job_id}")
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def insert_rows(
    conn: sqlite3.Connection,
    table: str,
    columns: Iterable[str],
    rows: Iterable[dict[str, Any]],
    raw: bool = False,
) -> int:
    """Create (if needed) and fill a per-job table. Raw tables store everything as TEXT."""
    columns = list(columns)
    col_defs = ", ".join(
        f'"{c}" TEXT' if raw else f'"{c}"' for c in columns
    )
    conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute(f"CREATE TABLE {table} ({col_defs})")
    if not rows:
        return 0
    rows = list(rows)
    placeholders = ", ".join("?" for _ in columns)
    if raw:
        conn.executemany(
            f"INSERT INTO {table} ({', '.join(chr(34)+c+chr(34) for c in columns)}) VALUES ({placeholders})",
            [[("" if r.get(c) is None else str(r.get(c))) for c in columns] for r in rows],
        )
    else:
        conn.executemany(
            f"INSERT INTO {table} ({', '.join(chr(34)+c+chr(34) for c in columns)}) VALUES ({placeholders})",
            [[r.get(c) for c in columns] for r in rows],
        )
    return len(rows)


def read_table(
    conn: sqlite3.Connection, table: str, limit: int | None = None
) -> list[dict[str, Any]]:
    try:
        q = f"SELECT * FROM {table}"
        if limit:
            q += f" LIMIT {int(limit)}"
        cur = conn.execute(q)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    except sqlite3.OperationalError:
        return []


def table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    try:
        cur = conn.execute(f"SELECT * FROM {table} LIMIT 0")
        return [d[0] for d in cur.description]
    except sqlite3.OperationalError:
        return []


def table_count(conn: sqlite3.Connection, table: str) -> int:
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    except sqlite3.OperationalError:
        return 0
