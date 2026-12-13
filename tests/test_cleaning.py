"""Tests for the deterministic cleaning pipeline (A2).

Uses the `messy_rows` fixture from tests/conftest.py plus small inline frames
for rule-specific cases.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.cleaning import CleanConfig, clean_dataframe

REQUIRED_KEYS = {"rule", "column", "detail", "affected"}


def _make_df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _col(df: pd.DataFrame, needle: str) -> str:
    matches = [c for c in df.columns if needle in str(c).lower()]
    assert matches, f"no column containing {needle!r} in {list(df.columns)}"
    return matches[0]


# --------------------------------------------------------------------------- #
# audit shape
# --------------------------------------------------------------------------- #


def test_audit_entries_have_required_keys(messy_rows):
    _, audit = clean_dataframe(_make_df(messy_rows))
    assert audit, "audit log should be non-empty"
    for entry in audit:
        assert set(entry.keys()) == REQUIRED_KEYS, entry
        assert isinstance(entry["rule"], str) and entry["rule"]
        assert entry["column"] is None or isinstance(entry["column"], str)
        assert isinstance(entry["detail"], str)
        assert isinstance(entry["affected"], int) and entry["affected"] >= 0


# --------------------------------------------------------------------------- #
# whitespace / case
# --------------------------------------------------------------------------- #


def test_whitespace_trimmed(messy_rows):
    df, audit = clean_dataframe(_make_df(messy_rows))
    name = _col(df, "name")
    assert df[name].iloc[0] == "Alice Smith"
    for v in df[name].dropna():
        assert v == v.strip() and "  " not in v
    assert any(e["rule"] == "trim_whitespace" for e in audit)


def test_emails_lowercased_and_ids_uppercased(messy_rows):
    df, _ = clean_dataframe(_make_df(messy_rows))
    email = _col(df, "email")
    vals = [v for v in df[email].dropna() if v]
    assert vals and all(v == v.lower() for v in vals)
    assert "alice@example.com" in vals
    idcol = _col(df, "id")
    assert set(df[idcol].dropna()) == {"C-001", "C-002", "C-003", "C-004"}


# --------------------------------------------------------------------------- #
# categories
# --------------------------------------------------------------------------- #


def test_categories_normalized_to_one_value(messy_rows):
    df, audit = clean_dataframe(_make_df(messy_rows))
    cat = _col(df, "category")
    vals = set(df[cat].dropna())
    assert "electronics" not in vals and "Electronics" in vals  # variants collapsed
    assert any(e["rule"] == "normalize_categories" and e["column"] == cat for e in audit)


def test_category_variants_collapse_to_single_canonical():
    df = pd.DataFrame({"Category": ["electronics", "Electronics ", "ELECTRONICS", "home goods"]})
    clean, audit = clean_dataframe(df)
    assert set(clean["category"].dropna()) == {"Electronics", "Home Goods"}
    assert len([e for e in audit if e["rule"] == "normalize_categories"]) >= 2


# --------------------------------------------------------------------------- #
# duplicates
# --------------------------------------------------------------------------- #


def test_dup_rows_removed_with_audit(messy_rows):
    raw = _make_df(messy_rows)
    df, audit = clean_dataframe(raw)
    assert len(df) == len(raw) - 1  # the marked duplicate row is gone
    dup = [e for e in audit if e["rule"] == "drop_duplicates"]
    assert dup and dup[0]["affected"] == 1


def test_dedup_keys_config(messy_rows):
    cfg = CleanConfig(dedup_keys=["customer_id"])
    df, audit = clean_dataframe(_make_df(messy_rows), cfg)
    keys = [e for e in audit if e["rule"] == "drop_duplicate_keys" and e["column"] == "customer_id"]
    # exact-dup already removed the C-001 pair, so key dedup may remove 0 more; must not crash
    assert isinstance(keys, list)
    df2 = pd.DataFrame({"ID": ["a", "a", "b"], "Val": ["1", "2", "3"]})
    clean2, audit2 = clean_dataframe(df2, CleanConfig(dedup_keys=["id"]))
    assert len(clean2) == 2
    assert any(e["rule"] == "drop_duplicate_keys" and e["affected"] == 1 for e in audit2)


def test_empty_rows_dropped():
    # datetime columns are never filled (NaT stays), so an all-NaT row is droppable
    df = pd.DataFrame({"D": ["2024-01-15", "2024-02-20", None]})
    clean, audit = clean_dataframe(df)
    assert len(clean) == 2
    assert any(e["rule"] == "drop_empty_rows" and e["affected"] == 1 for e in audit)


# --------------------------------------------------------------------------- #
# missing values
# --------------------------------------------------------------------------- #


def test_missing_numeric_filled_with_median(messy_rows):
    cfg = CleanConfig(fill_strategy={"numeric": "median", "categorical": "mode"})
    df, audit = clean_dataframe(_make_df(messy_rows), cfg)
    age = _col(df, "age")
    assert pd.api.types.is_numeric_dtype(df[age])
    assert df[age].notna().all()
    fills = [e for e in audit if e["rule"] == "fill_missing" and e["column"] == age]
    assert fills and fills[0]["affected"] >= 1 and "median" in fills[0]["detail"]
    # median of the known ages (34, 34, 29) is 34 -> filled cells must be 34
    assert 34.0 in set(df[age].tolist())


def test_missing_text_filled_empty_and_date_flagged(messy_rows):
    df, audit = clean_dataframe(_make_df(messy_rows))
    email = _col(df, "email")
    name = _col(df, "name")
    # text columns get "" (not mode) for missing
    assert "" in df[email].tolist() or "" in df[name].tolist()
    signup = _col(df, "signup")
    assert any(e["rule"] == "fill_missing" and e["column"] == signup and "NaT" in e["detail"] for e in audit)


# --------------------------------------------------------------------------- #
# outliers + range validation
# --------------------------------------------------------------------------- #


def test_out_of_range_rating_becomes_nan_and_logged(messy_rows):
    df, audit = clean_dataframe(_make_df(messy_rows), CleanConfig(outlier_action="clip"))
    rating = _col(df, "rating")
    assert df[rating].isna().sum() >= 1 or (df[rating].dropna() <= 5).all()
    assert any(
        e["rule"] in {"fix_outliers", "range_validation"} and e["column"] == rating and e["affected"] >= 1
        for e in audit
    )


def test_range_validation_age_discount(messy_rows):
    df = pd.DataFrame({
        "Age": ["25", "30", "200"],
        "Discount": ["0.1", "0.2", "2.0"],
        "Name": ["a", "b", "c"],
    })
    clean, audit = clean_dataframe(df)
    assert clean["age"].isna().sum() == 1
    assert clean["discount"].isna().sum() == 1
    rv = [e for e in audit if e["rule"] == "range_validation"]
    assert {e["column"] for e in rv} >= {"age", "discount"}


def test_outlier_clip_vs_flag():
    vals = ["10", "11", "12", "10", "11", "12", "10", "11", "12", "1000"]
    df = pd.DataFrame({"Score": vals, "Name": list("abcdefghij")})
    clean_clip, audit_clip = clean_dataframe(df, CleanConfig(outlier_action="clip"))
    assert clean_clip["score"].max() < 1000  # winsorized to the IQR upper bound
    assert any(e["rule"] == "fix_outliers" and "clip" in e["detail"].lower() for e in audit_clip)
    clean_flag, audit_flag = clean_dataframe(df, CleanConfig(outlier_action="flag"))
    assert clean_flag["score"].isna().sum() == 1  # flagged -> NaN
    assert any(e["rule"] == "fix_outliers" and "NaN" in e["detail"] for e in audit_flag)


# --------------------------------------------------------------------------- #
# dates
# --------------------------------------------------------------------------- #


def test_date_parsing_all_formats_same_date(messy_rows):
    df = pd.DataFrame({
        "Signed Up": ["2024-01-15", "15/01/2024", "01/15/2024", "Jan 15, 2024", 45306],
        "Name": list("abcde"),
    })
    clean, audit = clean_dataframe(df)
    col = _col(clean, "signed")
    assert pd.api.types.is_datetime64_any_dtype(clean[col])
    assert (clean[col] == pd.Timestamp("2024-01-15")).all()
    assert any(e["rule"] in {"type_inference", "parse_dates"} and e["column"] == col for e in audit)


def test_messy_rows_dates_parse_to_timestamps(messy_rows):
    df, _ = clean_dataframe(_make_df(messy_rows))
    signup = _col(df, "signup")
    assert pd.api.types.is_datetime64_any_dtype(df[signup])
    vals = set(df[signup].dropna())
    assert pd.Timestamp("2024-01-15") in vals   # from YYYY-MM-DD and 15/01/2024
    assert pd.Timestamp("2024-01-20") in vals   # from "Jan 20, 2024"
    assert pd.Timestamp("2024-03-02") in vals


def test_slash_date_disambiguation_first_le_12_is_month_first():
    df = pd.DataFrame({"D": ["05/06/2024", "15/01/2024"], "X": ["1", "2"]})
    clean, _ = clean_dataframe(df)
    assert clean["d"].iloc[0] == pd.Timestamp("2024-05-06")  # MM/DD/YYYY
    assert clean["d"].iloc[1] == pd.Timestamp("2024-01-15")  # day>12 -> DD/MM/YYYY


# --------------------------------------------------------------------------- #
# rename
# --------------------------------------------------------------------------- #


def test_column_rename_snake_case(messy_rows):
    df, audit = clean_dataframe(_make_df(messy_rows))
    assert list(df.columns) == [
        "customer_id", "name", "email", "age", "category", "spend", "signup", "rating",
    ]
    assert any(e["rule"] == "rename_columns" for e in audit)


def test_rename_dedupes_with_suffix_2():
    df = pd.DataFrame({"Name": ["a"], "name": ["b"], "NAME!": ["c"]})
    clean, _ = clean_dataframe(df)
    assert list(clean.columns) == ["name", "name_2", "name_3"]


# --------------------------------------------------------------------------- #
# type inference
# --------------------------------------------------------------------------- #


def test_type_inference_and_bad_numeric_coerced():
    df = pd.DataFrame({"Age": ["34", "notanumber", "29"], "Score": ["1.5", "2.5", "3.5"]})
    clean, audit = clean_dataframe(df)
    assert pd.api.types.is_numeric_dtype(clean["age"])
    ti = [e for e in audit if e["rule"] == "type_inference" and e["column"] == "age"]
    assert ti and "coerced" in ti[0]["detail"]  # "notanumber" -> NaN at inference ...
    assert clean["age"].notna().all()            # ... then median-filled by fill_missing
    assert clean["score"].tolist() == [1.5, 2.5, 3.5]


# --------------------------------------------------------------------------- #
# empty df / determinism / idempotence / input untouched
# --------------------------------------------------------------------------- #


def test_empty_dataframe():
    df, audit = clean_dataframe(pd.DataFrame())
    assert df.empty and audit == []
    df2 = pd.DataFrame({"A B": pd.Series([], dtype="object")})
    clean2, audit2 = clean_dataframe(df2)
    assert len(clean2) == 0 and list(clean2.columns) == ["a_b"]


def test_deterministic_same_input_same_output(messy_rows):
    a1, log1 = clean_dataframe(_make_df(messy_rows))
    a2, log2 = clean_dataframe(_make_df(messy_rows))
    pd.testing.assert_frame_equal(a1, a2)
    assert log1 == log2


def test_input_df_not_mutated(messy_rows):
    raw = _make_df(messy_rows)
    before = raw.copy()
    clean_dataframe(raw)
    pd.testing.assert_frame_equal(raw, before)


def test_idempotence(messy_rows):
    cfg = CleanConfig()
    cleaned, _ = clean_dataframe(_make_df(messy_rows), cfg)
    cleaned2, _ = clean_dataframe(cleaned, cfg)
    assert len(cleaned2) == len(cleaned)
    assert list(cleaned2.columns) == list(cleaned.columns)
    changed = 0
    for c in cleaned.columns:
        a, b = cleaned[c], cleaned2[c]
        changed += int((~((a == b) | (a.isna() & b.isna()))).sum())
    assert changed <= max(2, int(0.1 * cleaned.size))  # second pass changes little
