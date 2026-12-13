"""Quality scoring for raw vs cleaned dataframes. Agent A3 — see CONTRACT.md 'Quality scoring'."""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date, datetime

import numpy as np
import pandas as pd

from .config import RANGE_CHECKS

__all__ = ["score_dataframe", "compare_quality", "DIMENSION_WEIGHTS", "MAX_ISSUES"]

DIMENSION_WEIGHTS = {
    "completeness": 0.3,
    "uniqueness": 0.2,
    "consistency": 0.2,
    "validity": 0.2,
    "accuracy": 0.1,
}

MAX_ISSUES = 50

_MISSING_TOKENS = {"", "na", "n/a", "null", "none", "nan"}
_INT_RE = re.compile(r"^[+-]?\d+$")
_BOOL_TOKENS = {"true", "false", "yes", "no"}
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%m-%d-%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
)
_TYPE_PRIORITY = ("numeric", "date", "bool", "string")
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}


def _is_missing(v: object) -> bool:
    """True for None/NaN/NaT/NA and empty or null-like strings."""
    if v is None:
        return True
    if isinstance(v, (bool, np.bool_)):
        return False
    if isinstance(v, (float, np.floating)):
        return not math.isfinite(float(v))
    try:
        if bool(pd.isna(v)):
            return True
    except (TypeError, ValueError):
        pass
    if isinstance(v, str):
        return v.strip().lower() in _MISSING_TOKENS
    return False


def _classify_scalar(v: object) -> str:
    """Best-effort type label for one non-missing value: numeric|date|bool|string."""
    if isinstance(v, (bool, np.bool_)):
        return "bool"
    if isinstance(v, (int, float, np.integer, np.floating)):
        return "numeric" if math.isfinite(float(v)) else "string"
    if isinstance(v, (datetime, date, pd.Timestamp)):
        return "date"
    s = str(v).strip()
    if _INT_RE.match(s):
        return "numeric"
    try:
        if math.isfinite(float(s)):
            return "numeric"
    except ValueError:
        pass
    if s.lower() in _BOOL_TOKENS:
        return "bool"
    if len(s) >= 6:
        for fmt in _DATE_FORMATS:
            try:
                datetime.strptime(s, fmt)
                return "date"
            except ValueError:
                continue
    return "string"


def _range_checks_for(column: str) -> list[tuple[float | None, float | None, str]]:
    """RANGE_CHECKS entries whose key is a substring of the (stripped, lowered) column name."""
    name = column.strip().lower()
    return [(lo, hi, label) for key, (lo, hi, label) in RANGE_CHECKS.items() if key in name]


def _coerced_numeric(values: list) -> pd.Series:
    """Numeric coercion of raw values, non-numeric -> NaN, NaN dropped."""
    return pd.to_numeric(pd.Series(values, dtype="object"), errors="coerce").dropna()


def score_dataframe(df: pd.DataFrame) -> dict:
    """Score a dataframe per CONTRACT.md: overall, 5 dimensions, issues, column_stats."""
    rows, ncols = df.shape
    issues: list[dict] = []
    column_stats: dict[str, dict] = {}
    profiles: dict[str, dict] = {}

    for col in df.columns:
        name = str(col)
        s = df[col]
        values = list(s)
        missing = sum(1 for v in values if _is_missing(v))
        nm = [v for v in values if not _is_missing(v)]
        counts = Counter(_classify_scalar(v) for v in nm)
        if nm:
            dominant = max(counts, key=lambda t: (counts[t], -_TYPE_PRIORITY.index(t)))
            consistency = counts[dominant] / len(nm)
            mismatches = len(nm) - counts[dominant]
        else:
            dominant, consistency, mismatches = "none", 1.0, 0
        unique = int(pd.Series(nm, dtype="object").nunique()) if nm else 0
        pct = round(100.0 * missing / rows, 2) if rows else 0.0
        column_stats[name] = {
            "dtype": str(s.dtype),
            "missing": missing,
            "missing_pct": pct,
            "unique": unique,
            "duplicates": max(0, len(nm) - unique),
        }
        profiles[name] = {
            "missing": missing,
            "pct": pct,
            "dominant": dominant,
            "consistency": consistency,
            "mismatches": mismatches,
            "nm": nm,
        }
        if rows and pct > 10.0:
            issues.append(
                {
                    "severity": "high" if pct > 30.0 else "medium",
                    "dimension": "completeness",
                    "column": name,
                    "count": missing,
                    "message": f"Column '{name}' has {missing}/{rows} missing values ({pct:.1f}%)",
                }
            )
        if mismatches:
            issues.append(
                {
                    "severity": "medium",
                    "dimension": "consistency",
                    "column": name,
                    "count": mismatches,
                    "message": f"Column '{name}': {mismatches} value(s) do not match dominant type '{dominant}'",
                }
            )

    # completeness = 1 - missing cells / total cells
    total_cells = rows * ncols
    missing_cells = sum(p["missing"] for p in profiles.values())
    completeness = 1.0 - missing_cells / total_cells if total_cells else 1.0

    # uniqueness = 1 - duplicate rows / rows
    dup_rows = int(df.duplicated().sum()) if rows else 0
    uniqueness = 1.0 - dup_rows / rows if rows else 1.0
    if dup_rows:
        issues.append(
            {
                "severity": "medium",
                "dimension": "uniqueness",
                "column": None,
                "count": dup_rows,
                "message": f"{dup_rows} duplicate row(s) detected",
            }
        )

    # consistency = mean fraction of values matching the column's dominant inferred type
    consistency = (
        sum(p["consistency"] for p in profiles.values()) / ncols if ncols else 1.0
    )

    # validity = fraction passing RANGE_CHECKS among non-missing values of checked columns
    valid_fracs: list[float] = []
    for name, p in profiles.items():
        if not p["nm"]:
            continue
        for lo, hi, label in _range_checks_for(name):
            num = pd.to_numeric(pd.Series(p["nm"], dtype="object"), errors="coerce")
            n = len(num)
            bad = int(num.isna().sum())
            if lo is not None:
                bad += int((num < lo).sum())
            if hi is not None:
                bad += int((num > hi).sum())
            valid_fracs.append(1.0 - bad / n)
            if bad:
                issues.append(
                    {
                        "severity": "high",
                        "dimension": "validity",
                        "column": name,
                        "count": bad,
                        "message": f"Column '{name}': {bad} value(s) outside valid range ({label})",
                    }
                )
    validity = sum(valid_fracs) / len(valid_fracs) if valid_fracs else 1.0

    # accuracy = 1 - mean IQR outlier ratio over numeric-dominant columns (capped 0..1)
    ratios: list[float] = []
    for name, p in profiles.items():
        if p["dominant"] != "numeric":
            continue
        num = _coerced_numeric(p["nm"])
        if len(num) < 4:
            continue
        q1, q3 = float(num.quantile(0.25)), float(num.quantile(0.75))
        iqr = q3 - q1
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        out = int(((num < lo) | (num > hi)).sum())
        ratio = out / len(num)
        ratios.append(ratio)
        if ratio > 0.05:
            issues.append(
                {
                    "severity": "low",
                    "dimension": "accuracy",
                    "column": name,
                    "count": out,
                    "message": f"Column '{name}': {out} outlier(s) "
                    f"({100 * ratio:.1f}% of numeric values, IQR method)",
                }
            )
    accuracy = 1.0 - (sum(ratios) / len(ratios)) if ratios else 1.0
    accuracy = min(1.0, max(0.0, accuracy))

    dimensions = {
        "completeness": round(min(1.0, max(0.0, completeness)), 4),
        "uniqueness": round(min(1.0, max(0.0, uniqueness)), 4),
        "consistency": round(min(1.0, max(0.0, consistency)), 4),
        "validity": round(min(1.0, max(0.0, validity)), 4),
        "accuracy": round(accuracy, 4),
    }
    overall = round(
        sum(DIMENSION_WEIGHTS[d] * dimensions[d] for d in DIMENSION_WEIGHTS), 4
    )
    overall = min(1.0, max(0.0, overall))

    issues.sort(
        key=lambda i: (
            _SEVERITY_RANK[i["severity"]],
            -i["count"],
            str(i["column"]),
            i["dimension"],
        )
    )
    issues = issues[:MAX_ISSUES]

    return {
        "overall": overall,
        "dimensions": dimensions,
        "issues": issues,
        "column_stats": column_stats,
    }


def compare_quality(before: dict, after: dict) -> dict:
    """Delta between two score_dataframe() results (raw vs cleaned).

    fixed_issues = offending items in `before` that are gone or reduced in `after`,
    matched on (dimension, column) with per-issue counts.
    """
    dims_b, dims_a = before.get("dimensions", {}), after.get("dimensions", {})
    dimensions_delta = {
        d: round(dims_a.get(d, 0.0) - dims_b.get(d, 0.0), 4) for d in DIMENSION_WEIGHTS
    }
    after_counts = {
        (i.get("dimension"), i.get("column")): i.get("count", 0)
        for i in after.get("issues", [])
    }
    fixed = sum(
        max(0, i.get("count", 0) - after_counts.get((i.get("dimension"), i.get("column")), 0))
        for i in before.get("issues", [])
    )
    ob, oa = float(before.get("overall", 0.0)), float(after.get("overall", 0.0))
    return {
        "overall_before": ob,
        "overall_after": oa,
        "delta": round(oa - ob, 4),
        "fixed_issues": int(fixed),
        "dimensions_delta": dimensions_delta,
    }
