"""Tests for app/quality.py (agent A3). Self-contained fixtures — no conftest dependency."""

from __future__ import annotations

import pandas as pd
import pytest

from app.quality import DIMENSION_WEIGHTS, compare_quality, score_dataframe

DIMS = {"completeness", "uniqueness", "consistency", "validity", "accuracy"}


@pytest.fixture()
def perfect_df() -> pd.DataFrame:
    """Clean, fully valid, unique dataset -> should score ~1.0 with no issues."""
    return pd.DataFrame(
        {
            "Customer ID": ["C-001", "C-002", "C-003", "C-004"],
            "Name": ["Alice Smith", "Bob Jones", "Dana Lee", "Eve Park"],
            "Email": [
                "alice@example.com",
                "bob@example.com",
                "dana@example.com",
                "eve@example.com",
            ],
            "Age": [34, 29, 41, 25],
            "Category": ["Electronics", "Home", "Books", "Electronics"],
            "Spend": [120.50, 42.00, 75.25, 9.99],
            "Signup": ["2024-01-15", "2024-01-20", "2024-03-02", "2024-02-11"],
            "Rating": [4.5, 3.0, 4.0, 5.0],
        }
    )


@pytest.fixture()
def messy_rows() -> list[dict]:
    """Deliberately messy raw rows (same shape as conftest's, plus one exact duplicate)."""
    rows = [
        {"Customer ID": "c-001", " Name ": "  Alice   Smith ", "Email": "ALICE@EXAMPLE.COM ", "Age": "34", "Category": "electronics ", "Spend": "120.50", "Signup": "2024-01-15", "Rating": "4.5"},
        {"Customer ID": "C-001", " Name ": "Alice Smith", "Email": "alice@example.com", "Age": "34", "Category": "Electronics", "Spend": "120.5", "Signup": "15/01/2024", "Rating": "4.5"},
        {"Customer ID": "c-002", " Name ": "Bob", "Email": "bob@example.com", "Age": "", "Category": "HOME", "Spend": "-5", "Signup": "Jan 20, 2024", "Rating": "9"},
        {"Customer ID": "c-003", " Name ": "", "Email": "", "Age": "notanumber", "Category": "", "Spend": "", "Signup": "", "Rating": ""},
        {"Customer ID": "c-004", " Name ": "Dana", "Email": "dana@example.com", "Age": "29", "Category": "books", "Spend": "42.00", "Signup": "2024-03-02", "Rating": "3"},
    ]
    rows.append(dict(rows[-1]))  # exact duplicate row
    return rows


@pytest.fixture()
def messy_df(messy_rows) -> pd.DataFrame:
    return pd.DataFrame(messy_rows)


# ---------------------------------------------------------------- shape


def test_score_shape_matches_contract(perfect_df):
    r = score_dataframe(perfect_df)
    assert set(r) == {"overall", "dimensions", "issues", "column_stats"}
    assert set(r["dimensions"]) == DIMS == set(DIMENSION_WEIGHTS)
    assert 0.0 <= r["overall"] <= 1.0
    assert set(r["column_stats"]) == {str(c) for c in perfect_df.columns}
    for st in r["column_stats"].values():
        assert set(st) == {"dtype", "missing", "missing_pct", "unique", "duplicates"}
    for i in r["issues"]:
        assert set(i) == {"severity", "dimension", "column", "count", "message"}
        assert i["severity"] in {"high", "medium", "low"}
        assert isinstance(i["count"], int) and i["count"] >= 0


def test_empty_df_does_not_crash():
    r = score_dataframe(pd.DataFrame())
    assert r["overall"] == 1.0
    assert all(v == 1.0 for v in r["dimensions"].values())
    assert r["issues"] == [] and r["column_stats"] == {}


# ---------------------------------------------------------------- perfect


def test_perfect_df_scores_one_no_issues(perfect_df):
    r = score_dataframe(perfect_df)
    assert r["overall"] == pytest.approx(1.0, abs=1e-6)
    for d in DIMS:
        assert r["dimensions"][d] == pytest.approx(1.0, abs=1e-6), d
    assert r["issues"] == []


# ---------------------------------------------------------------- messy


def test_messy_df_scores_lower_and_has_issues(messy_df, perfect_df):
    r = score_dataframe(messy_df)
    p = score_dataframe(perfect_df)
    assert r["overall"] < 1.0
    assert r["overall"] < p["overall"]
    assert r["issues"], "messy df must produce issues"
    sevs = {i["severity"] for i in r["issues"]}
    assert "high" in sevs and "medium" in sevs
    # out-of-range Rating=9 and non-numeric Age -> high validity issues
    assert any(
        i["dimension"] == "validity" and i["column"] == "Rating" and i["severity"] == "high"
        for i in r["issues"]
    )
    assert any(
        i["dimension"] == "validity" and i["column"] == "Age" and i["severity"] == "high"
        for i in r["issues"]
    )
    # exact duplicate row -> medium uniqueness issue
    assert any(
        i["dimension"] == "uniqueness" and i["severity"] == "medium" and i["count"] == 1
        for i in r["issues"]
    )
    # ~17% missing per column -> medium completeness issues
    assert any(i["dimension"] == "completeness" and i["severity"] == "medium" for i in r["issues"])
    # type mismatch in Age ("notanumber")
    assert any(i["dimension"] == "consistency" and i["column"] == "Age" for i in r["issues"])
    # column stats
    assert r["column_stats"]["Age"]["missing"] == 1
    # case-sensitive: "c-001" != "C-001", so only the exact duplicate row counts
    assert r["column_stats"]["Customer ID"]["duplicates"] == 1
    # issues sorted high -> low
    ranks = {"high": 0, "medium": 1, "low": 2}
    order = [ranks[i["severity"]] for i in r["issues"]]
    assert order == sorted(order)


# ---------------------------------------------------------------- dimensions


def test_duplicate_rows_medium_issue():
    df = pd.DataFrame({"x": [1, 1, 2], "y": ["a", "a", "b"]})
    r = score_dataframe(df)
    u = [i for i in r["issues"] if i["dimension"] == "uniqueness"]
    assert len(u) == 1 and u[0]["severity"] == "medium" and u[0]["count"] == 1
    assert u[0]["column"] is None
    assert r["dimensions"]["uniqueness"] == pytest.approx(1 - 1 / 3, abs=1e-3)


def test_missing_severity_bands():
    df = pd.DataFrame({"a": ["x"] * 6 + [None] * 4, "b": ["y"] * 8 + [None] * 2})
    r = score_dataframe(df)
    comp = {i["column"]: i["severity"] for i in r["issues"] if i["dimension"] == "completeness"}
    assert comp["a"] == "high"  # 40% > 30%
    assert comp["b"] == "medium"  # 20% > 10%


def test_range_violation_is_high():
    df = pd.DataFrame({"Age": [34, 150, 29], "Name": ["a", "b", "c"]})
    r = score_dataframe(df)
    v = [i for i in r["issues"] if i["dimension"] == "validity"]
    assert v and all(i["severity"] == "high" for i in v)
    assert any(i["column"] == "Age" and i["count"] == 1 for i in v)
    assert r["dimensions"]["validity"] == pytest.approx(2 / 3, abs=1e-3)


def test_type_mismatch_is_medium():
    df = pd.DataFrame({"mixed": ["1", "2", "three", "4"]})
    r = score_dataframe(df)
    c = [i for i in r["issues"] if i["dimension"] == "consistency"]
    assert len(c) == 1 and c[0]["severity"] == "medium" and c[0]["count"] == 1
    assert r["dimensions"]["consistency"] == pytest.approx(0.75)


def test_outliers_flagged_low_when_over_5pct():
    df = pd.DataFrame({"value": [10.0] * 18 + [1000.0, 2000.0]})
    r = score_dataframe(df)
    acc = [i for i in r["issues"] if i["dimension"] == "accuracy"]
    assert len(acc) == 1 and acc[0]["severity"] == "low" and acc[0]["count"] == 2
    assert r["dimensions"]["accuracy"] == pytest.approx(0.9)


def test_issues_capped_at_50_and_high_first():
    data = {f"col{i}": ["x"] * 5 + [None] * 5 for i in range(60)}  # 50% missing -> high
    r = score_dataframe(pd.DataFrame(data))
    assert len(r["issues"]) <= 50
    assert r["issues"][0]["severity"] == "high"


# ---------------------------------------------------------------- compare + cleaning


def test_compare_quality_structure_and_delta(messy_df, perfect_df):
    b = score_dataframe(messy_df)
    a = score_dataframe(perfect_df)
    cmp = compare_quality(b, a)
    assert set(cmp) == {"overall_before", "overall_after", "delta", "fixed_issues", "dimensions_delta"}
    assert cmp["overall_before"] == b["overall"]
    assert cmp["overall_after"] == a["overall"]
    assert cmp["delta"] == pytest.approx(a["overall"] - b["overall"], abs=1e-4)
    assert cmp["delta"] > 0
    assert set(cmp["dimensions_delta"]) == DIMS
    assert isinstance(cmp["fixed_issues"], int) and cmp["fixed_issues"] > 0


def test_cleaning_improves_quality(messy_df):
    """Once A2 lands, clean_dataframe must not lower the quality score."""
    cleaning = pytest.importorskip("app.cleaning")
    clean_df, _audit = cleaning.clean_dataframe(messy_df.copy(), cleaning.CleanConfig())
    before = score_dataframe(messy_df)
    after = score_dataframe(clean_df)
    assert after["overall"] >= before["overall"]
    cmp = compare_quality(before, after)
    assert cmp["delta"] > 0
    assert cmp["overall_after"] == after["overall"]
