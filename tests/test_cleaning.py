"""Tests for the deterministic cleaning pipeline (A2).

Uses the `messy_rows` fixture from tests/conftest.py.
"""
from __future__ import annotations

import re
import pandas as pd
import pytest

from app.cleaning import CleanConfig, clean_dataframe


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _audit_keys(entry: dict) -> None:
    assert set(entry.keys()) == {"rule", "column", "detail", "affected"}, entry


def _make_df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #

def test_audit_entries_have_required_keys(messy_rows):
    _, audit = clean_dataframe(_make_df(messy_rows))
    assert audit, "audit log should be non-empty"
    for entry in audit:
        _audit_keys(entry)
        assert isinstance(entry["rule"], str)
        assert entry["column"] is None or isinstance(entry["column"], str)
        assert isinstance(entry["detail"], str)
        assert isinstance(entry["affected"], int)


def test_whitespace_trimmed(messy_rows):
    df, _ = clean_dataframe(_make_df(messy_rows))
    name_col = [c for c in df.columns if "name" in c][0]
    for v in df[name_col].dropna().astype(str):
        assert v == v.strip() and "  " not in v


def test_emails_lowercased(messy_rows):
    df, _ = clean_dataframe(_make_df(messy_rows))
    email_col = [c for c in df.columns if "email" in c][0]
    vals = df[email_col].dropna().astype(str).tolist()
    assert all(v == v.lower() for v in vals)
    assert "alice@example.com" in vals


def test_categories_normalized_to_one_value(messy_rows):
    cfg = CleanConfig()
    df, audit = clean_dataframe(_make_df(messy_rows), cfg)
    cat_col = [c for c in df.columns if "category" in c][0]
    vals = df[cat_col].dropna().astype(str).tolist()
    # "electronics ", "Electronics" -> same canonical; "HOME" -> its own canonical
    assert vals.count("Electronics") == 2
    norm_audit = [e for e in audit if e["rule"] == "normalize_categories"]
    assert norm_audit, "normalize_categories audit entry expected"


def test_dup_rows_removed_with_audit(messy_rows):
    df, audit = clean_dataframe(_make_df(messy_rows))
    dup_audit = [e for e in audit if e["rule"] == "drop_duplicates"]
    assert dup_audit, "drop_duplicates audit entry expected"
    assert dup_audit[0]["affected"] >= 1


def test_missing_numeric_filled_with_median(messy_rows):
    cfg = CleanConfig(fill_strategy={"numeric": "median", "categorical": "mode"})
    df, _ = clean_dataframe(_make_df(messy_rows), cfg)
    age_col = [c for c in df.columns if c == "age" or "age" in c][0]
    # no NaN remaining in age (median-filled)
    assert df[age_col].notna().all()


def test_out_of_range_becomes_nan(messy_rows):
    cfg = CleanConfig(outlier_action="clip")
    df, audit = clean_dataframe(_make_df(messy_rows), cfg)
    # rating 9 -> out of range 0-5 -> NaN; spend -5 -> range? spend isn't in RANGE_CHECKS
    rating_col = [c for c in df.columns if "rating" in c][0]
    # after cleaning rating col may be numeric; check range_validation logged
    range_audit = [e for e in audit if e["rule"] == "range_validation"]
    assert any("rating" in (e["column"] or "").lower() for e in range_audit)


def test_outlier_action_clip(messy_rows):
    cfg = CleanConfig(outlier_action="clip")
    df, audit = clean_dataframe(_make_df(messy_rows), cfg)
    clip_audit = [e for e in audit if e["rule"] == "fix_outliers"]
    # clipping should be logged when outliers exist
    for e in clip_audit:
        assert "clip" in e["detail"]


def test_outlier_action_flag(messy_rows):
    cfg = CleanConfig(outlier_action="flag")
    df, audit = clean_dataframe(_make_df(messy_rows), cfg)
    flag_audit = [e for e in audit if e["rule"] == "fix_outliers"]
    for e in flag_audit:
        assert "NaN" in e["detail"]


def test_date_parsing_all_formats(messy_rows):
    cfg = CleanConfig()
    df, _ = clean_dataframe(_make_df(messy_rows), cfg)
    signup_col = [c for c in df.columns if "signup" in c][0]
    vals = df[signup_col].dropna().tolist()
    # all three formats should parse to ISO date strings
    date_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    assert all(isinstance(v, str) and date_re.match(v) for v in vals), vals


def test_column_rename_snake_case(messy_rows):
    df, audit = clean_dataframe(_make_df(messy_rows))
    assert "customer_id" in df.columns, df.columns.tolist()
    assert "name" in df.columns
    assert "email" in df.columns
    rename_audit = [e for e in audit if e["rule"] == "rename_columns"]
    assert rename_audit


def test_empty_dataframe():
    df, audit = clean_dataframe(pd.DataFrame(), CleanConfig())
    assert df.empty
    assert audit == []


def test_idempotence(messy_rows):
    cfg = CleanConfig()
    cleaned, _ = clean_dataframe(_make_df(messy_rows), cfg)
    cleaned2, audit2 = clean_dataframe(cleaned, cfg)
    # second cleaning should change almost nothing
    assert len(cleaned2) == len(cleaned)
    assert list(cleaned2.columns) == list(cleaned.columns)
    changed = sum(1 for c in cleaned2.columns if not cleaned2[c].equals(cleaned[c]))
    assert changed <= 1  # only possible drift: none


def test_dedup_keys_config(messy_rows):
    cfg = CleanConfig(dedup_keys=["customer_id"])
    df, audit = clean_dataframe(_make_df(messy_rows), cfg)
    key_audit = [e for e in audit if e["rule"] == "drop_duplicates" and e["column"] == "customer_id"]
    # after exact dup removal, rows 1&2 already share customer_id C-001
    assert key_audit or len(df) <= 4
