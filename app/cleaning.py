"""Deterministic data cleaning pipeline (A2).

Frozen contract: CleanConfig + clean_dataframe. Import app/config.py and
app/store.py only for reading (never edit them).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd

from . import config


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

@dataclass
class CleanConfig:
    fill_strategy: dict[str, str] = field(default_factory=lambda: {"numeric": "median", "categorical": "mode"})
    outlier_action: str = "clip"          # "clip" | "flag"
    dedup_keys: list[str] = field(default_factory=list)
    date_formats: list[str] | None = None


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

_EMPTY_TOKENS = {"", "nan", "na", "none", "null", "n/a", "na/", "-", "\u2014"}


def _is_empty(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and np.isnan(val):
        return True
    if isinstance(val, str) and val.strip().lower() in _EMPTY_TOKENS:
        return True
    return False


def _is_str_dtype(dtype: Any) -> bool:
    return str(dtype) in ("object", "string") or pd.api.types.is_string_dtype(dtype)


def _clean_str(val: Any) -> str:
    """Strip and collapse internal whitespace."""
    if val is None:
        return ""
    s = str(val)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _to_snake(name: str) -> str:
    s = name.strip().lower()
    s = re.sub(r"[^0-9a-z]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "col"


def _unique_columns(cols: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for c in cols:
        if c in seen:
            seen[c] += 1
            out.append(f"{c}_{seen[c]}")
        else:
            seen[c] = 0
            out.append(c)
    return out


# --------------------------------------------------------------------------- #
# Rule 1: trim_whitespace
# --------------------------------------------------------------------------- #

def _rule_trim_whitespace(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    affected = 0
    for col in df.columns:
        if not _is_str_dtype(df[col].dtype):
            continue
        before = df[col].copy()
        cleaned = df[col].map(_clean_str, na_action="ignore")
        changed = cleaned.ne(before.fillna(""))
        affected += int(changed.sum())
        df[col] = cleaned
    if affected:
        audit.append({"rule": "trim_whitespace", "column": None, "detail": "stripped + collapsed internal whitespace", "affected": affected})
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 2: standardize_case
# --------------------------------------------------------------------------- #

def _rule_standardize_case(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        if not _is_str_dtype(df[col].dtype):
            continue
        name = col.lower()
        changed = 0
        if "email" in name:
            before = df[col].copy()
            df[col] = df[col].map(lambda v: v.strip().lower() if isinstance(v, str) else v, na_action="ignore")
            changed = int(df[col].ne(before.fillna("")).sum())
            detail = "emails lowercased"
        elif "id" in name:
            before = df[col].copy()
            df[col] = df[col].map(lambda v: v.strip().upper() if isinstance(v, str) else v, na_action="ignore")
            changed = int(df[col].ne(before.fillna("")).sum())
            detail = "id-like uppercased + stripped"
        else:
            continue
        if changed:
            audit.append({"rule": "standardize_case", "column": col, "detail": detail, "affected": changed})
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 3: type_inference
# --------------------------------------------------------------------------- #

_INT_RE = re.compile(r"^[+-]?\d+$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_BOOL_TRUE = {"true", "t", "yes", "y", "1", "on"}
_BOOL_FALSE = {"false", "f", "no", "n", "0", "off"}


def _infer_scalar(val: Any) -> Any:
    if _is_empty(val):
        return np.nan
    s = str(val).strip()
    if _INT_RE.match(s):
        try:
            return int(s)
        except ValueError:
            pass
    if _FLOAT_RE.match(s):
        try:
            return float(s)
        except ValueError:
            pass
    low = s.lower()
    if low in _BOOL_TRUE:
        return True
    if low in _BOOL_FALSE:
        return False
    return s


def _rule_type_inference(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        if not _is_str_dtype(df[col].dtype):
            continue
        converted = df[col].map(_infer_scalar, na_action="ignore")
        changed = 0
        for orig, new in zip(df[col], converted):
            if _is_empty(orig):
                continue
            if type(orig) is not type(new) or (isinstance(new, str) and str(orig) != new):
                if not isinstance(new, str):
                    changed += 1
        if changed:
            audit.append({"rule": "type_inference", "column": col, "detail": "strings coerced to int/float/bool", "affected": changed})
        df[col] = converted
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 4: parse_dates
# --------------------------------------------------------------------------- #

_DEFAULT_DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%b %d, %Y", "%B %d, %Y"]


def _try_parse_date(val: Any, formats: list[str]) -> Any:
    if _is_empty(val):
        return np.nan
    if isinstance(val, (datetime, date)):
        return val
    s = str(val).strip()
    # Excel serial (numeric)
    try:
        f = float(s)
        if 1 <= f <= 2958465:  # sane excel serial range
            return (date(1899, 12, 30) + pd.to_timedelta(int(f), unit="D")).isoformat()
    except ValueError:
        pass
    for fmt in formats:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return s  # leave as string


def _rule_parse_dates(df: pd.DataFrame, formats: list[str]) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        if not _is_str_dtype(df[col].dtype):
            continue
        sampled = df[col].dropna().astype(str).str.strip()
        if sampled.empty:
            continue
        looks_date = False
        for s in sampled.head(20):
            if re.search(r"\d{4}-\d{2}-\d{2}|/\d{4}|,\s*\d{4}", s):
                looks_date = True
                break
        if not looks_date:
            continue
        parsed = sampled.map(lambda v: _try_parse_date(v, formats))
        converted = pd.Series(parsed, index=sampled.index)
        # only touch cells that became ISO date strings
        date_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
        changed = 0
        for idx, val in converted.items():
            orig = df.at[idx, col]
            if isinstance(val, str) and date_re.match(val) and not (
                isinstance(orig, str) and date_re.match(str(orig).strip())
            ):
                changed += 1
        if changed:
            df.loc[converted.index, col] = converted
            audit.append({"rule": "parse_dates", "column": col, "detail": f"parsed dates ({', '.join(formats)})", "affected": int(changed)})
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 5: normalize_categories
# --------------------------------------------------------------------------- #

_CATEGORICAL_HINTS = ("category", "type", "status", "gender", "department")


def _rule_normalize_categories(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        name = col.lower()
        if not any(h in name for h in _CATEGORICAL_HINTS):
            continue
        if not _is_str_dtype(df[col].dtype):
            continue
        mapping: dict[str, str] = {}
        changed = 0
        new_vals: list[Any] = []
        for val in df[col]:
            if _is_empty(val):
                new_vals.append(np.nan)
                continue
            s = _clean_str(val)
            key = s.lower()
            if key not in mapping:
                mapping[key] = s[:1].upper() + s[1:] if s else s  # title-case first seen
            canonical = mapping[key]
            new_vals.append(canonical)
            if str(val).strip() != canonical:
                changed += 1
        if changed:
            df[col] = new_vals
            detail = "mapped variants -> " + "; ".join(f"{k!r}->{v!r}" for k, v in mapping.items())
            audit.append({"rule": "normalize_categories", "column": col, "detail": detail, "affected": changed})
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 6: fill_missing
# --------------------------------------------------------------------------- #

def _rule_fill_missing(df: pd.DataFrame, config: CleanConfig) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    strat = config.fill_strategy
    num_strat = strat.get("numeric", "median")
    cat_strat = strat.get("categorical", "mode")

    for col in df.columns:
        if df[col].isna().all():
            continue
        missing = int(df[col].isna().sum())
        if missing == 0:
            continue

        if pd.api.types.is_numeric_dtype(df[col]):
            if num_strat == "median":
                fill = df[col].median()
            elif num_strat == "mean":
                fill = df[col].mean()
            elif num_strat == "constant":
                fill = 0
            else:
                fill = df[col].median()
            if pd.isna(fill):
                continue
            df[col] = df[col].fillna(fill)
            audit.append({"rule": "fill_missing", "column": col, "detail": f"numeric {num_strat}={fill}", "affected": missing})

        elif pd.api.types.is_bool_dtype(df[col]):
            mode = df[col].mode()
            if not mode.empty:
                df[col] = df[col].fillna(mode.iloc[0])
                audit.append({"rule": "fill_missing", "column": col, "detail": f"categorical mode={mode.iloc[0]}", "affected": missing})

        elif pd.api.types.is_datetime64_any_dtype(df[col]) or _is_str_dtype(df[col].dtype):
            # leave dates as NaT; text -> ""
            mode = df[col].mode(dropna=True)
            if cat_strat == "mode" and not mode.empty:
                df[col] = df[col].fillna(mode.iloc[0])
                detail = f"categorical mode={mode.iloc[0]}"
            else:
                df[col] = df[col].fillna("")
                detail = "text -> ''"
            audit.append({"rule": "fill_missing", "column": col, "detail": detail, "affected": missing})
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 7: drop_duplicates (+ key dedup)
# --------------------------------------------------------------------------- #

def _rule_drop_duplicates(df: pd.DataFrame, config: CleanConfig) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    before = len(df)
    df = df.drop_duplicates(keep="first").reset_index(drop=True)
    removed = before - len(df)
    if removed:
        audit.append({"rule": "drop_duplicates", "column": None, "detail": "exact duplicate rows removed", "affected": removed})

    for key in config.dedup_keys:
        if key in df.columns and len(df) > 1:
            before = len(df)
            df = df.drop_duplicates(subset=[key], keep="first").reset_index(drop=True)
            removed = before - len(df)
            if removed:
                audit.append({"rule": "drop_duplicates", "column": key, "detail": f"duplicate key {key!r} removed", "affected": removed})
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 8: fix_outliers
# --------------------------------------------------------------------------- #

def _rule_fix_outliers(df: pd.DataFrame, config: CleanConfig) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    action = config.outlier_action
    for col in df.columns:
        if not pd.api.types.is_numeric_dtype(df[col]):
            continue
        series = df[col].dropna()
        if len(series) < 4:
            continue
        q1 = series.quantile(0.25)
        q3 = series.quantile(0.75)
        iqr = q3 - q1
        if iqr == 0:
            continue
        lo = q1 - 1.5 * iqr
        hi = q3 + 1.5 * iqr
        mask = (df[col] < lo) | (df[col] > hi)
        affected = int(mask.sum())
        if affected == 0:
            continue
        if action == "flag":
            df.loc[mask, col] = np.nan
            detail = f"outliers -> NaN (IQR [{lo:.2g},{hi:.2g}])"
        else:
            df.loc[df[col] < lo, col] = lo
            df.loc[df[col] > hi, col] = hi
            detail = f"outliers clipped to IQR [{lo:.2g},{hi:.2g}]"
        audit.append({"rule": "fix_outliers", "column": col, "detail": detail, "affected": affected})
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 9: range_validation
# --------------------------------------------------------------------------- #

def _rule_range_validation(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        name = col.lower()
        matched = None
        for key, (mn, mx, label) in config.RANGE_CHECKS.items():
            if key in name:
                matched = (key, mn, mx, label)
                break
        if matched is None or not pd.api.types.is_numeric_dtype(df[col]):
            continue
        _, mn, mx, label = matched
        cond = pd.Series(True, index=df.index)
        if mn is not None:
            cond &= df[col] >= mn
        if mx is not None:
            cond &= df[col] <= mx
        bad = (~cond) & df[col].notna()
        affected = int(bad.sum())
        if affected:
            df.loc[bad, col] = np.nan
            audit.append({"rule": "range_validation", "column": col, "detail": f"{label}: invalid -> NaN", "affected": affected})
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 10: drop_empty_rows
# --------------------------------------------------------------------------- #

def _rule_drop_empty_rows(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    before = len(df)
    df = df.dropna(how="all").reset_index(drop=True)
    removed = before - len(df)
    if removed:
        audit.append({"rule": "drop_empty_rows", "column": None, "detail": "all-null rows removed", "affected": removed})
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 11: rename_columns
# --------------------------------------------------------------------------- #

def _rule_rename_columns(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    new_cols = _unique_columns([_to_snake(c) for c in df.columns])
    changed = [(old, new) for old, new in zip(df.columns, new_cols) if old != new]
    if changed:
        df.columns = new_cols
        detail = "snake_case + dedupe suffixes: " + "; ".join(f"{o!r}->{n!r}" for o, n in changed)
        audit.append({"rule": "rename_columns", "column": None, "detail": detail, "affected": len(changed)})
    return df, audit


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def clean_dataframe(df: pd.DataFrame, config: CleanConfig | None = None) -> tuple[pd.DataFrame, list[dict]]:
    """Run the deterministic cleaning pipeline.

    Returns (cleaned_df, audit_log). Each audit entry:
    {"rule": str, "column": str|None, "detail": str, "affected": int}.
    """
    if config is None:
        config = CleanConfig()

    df = df.copy()
    if df.empty:
        return df, []

    audit: list[dict] = []
    formats = config.date_formats or _DEFAULT_DATE_FORMATS

    df, a = _rule_trim_whitespace(df)
    audit.extend(a)
    df, a = _rule_standardize_case(df)
    audit.extend(a)
    df, a = _rule_type_inference(df)
    audit.extend(a)
    df, a = _rule_parse_dates(df, formats)
    audit.extend(a)
    df, a = _rule_normalize_categories(df)
    audit.extend(a)
    df, a = _rule_fill_missing(df, config)
    audit.extend(a)
    df, a = _rule_drop_duplicates(df, config)
    audit.extend(a)
    df, a = _rule_fix_outliers(df, config)
    audit.extend(a)
    df, a = _rule_range_validation(df)
    audit.extend(a)
    df, a = _rule_drop_empty_rows(df)
    audit.extend(a)
    df, a = _rule_rename_columns(df)
    audit.extend(a)

    return df, audit
