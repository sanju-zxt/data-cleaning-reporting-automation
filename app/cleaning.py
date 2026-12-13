"""Deterministic data cleaning pipeline (A2).

Public API (frozen by CONTRACT.md):
  CleanConfig                  -- dataclass with the cleaning knobs
  clean_dataframe(df, config)  -> (cleaned_df, audit_log)

Each audit entry is {"rule": str, "column": str|None, "detail": str, "affected": int}.
Rules run in a fixed order; every rule that changes data appends entries, so the
whole pipeline is deterministic. app/config.py (RANGE_CHECKS) is imported read-only.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd

from . import config as _cfg  # frozen: RANGE_CHECKS only


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #


@dataclass
class CleanConfig:
    fill_strategy: dict[str, str] = field(
        default_factory=lambda: {"numeric": "median", "categorical": "mode"}
    )
    outlier_action: str = "clip"  # "clip" (winsorize to IQR bounds) | "flag" (-> NaN)
    dedup_keys: list[str] = field(default_factory=list)
    date_formats: list[str] | None = None  # extra strptime formats tried by parse_dates


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

_EMPTY_TOKENS = {"", "na", "n/a", "nan", "none", "null", "nil", "-", "--"}
_INT_RE = re.compile(r"[+-]?\d+")
_BOOL_WORDS = {
    "true": True, "false": False, "yes": True, "no": False,
    "y": True, "n": False, "t": True, "f": False, "on": True, "off": False,
}
_EXCEL_EPOCH = pd.Timestamp("1899-12-30")
_SERIAL_MAX = 2958465  # Excel serial for 9999-12-31


def _entry(rule: str, column: str | None, detail: str, affected: int) -> dict:
    return {"rule": rule, "column": column, "detail": detail, "affected": int(affected)}


def _is_text_dtype(dt: Any) -> bool:
    """True for object or pandas StringDtype (pandas 3.x default for text)."""
    return dt == object or isinstance(dt, pd.StringDtype)


def _is_missing_val(v: Any) -> bool:
    if v is None or v is pd.NaT:
        return True
    if isinstance(v, (float, np.floating)) and np.isnan(v):
        return True
    if isinstance(v, str) and v.strip().lower() in _EMPTY_TOKENS:
        return True
    return False


def _as_text(s: pd.Series) -> pd.Series:
    """Coerce a series to str/NaN values so .str accessors are safe.

    StringDtype columns are already str/NaN; object columns may hold raw
    numbers (mixed uploads) which must be stringified, not NaN'd by .str.
    """
    if isinstance(s.dtype, pd.StringDtype):
        return s
    return s.map(lambda v: np.nan if _is_missing_val(v) else (v if isinstance(v, str) else str(v)))


def _is_bool_series(s: pd.Series) -> bool:
    if pd.api.types.is_bool_dtype(s.dtype):
        return True
    if s.dtype == object:
        vals = s.dropna()
        return len(vals) > 0 and all(isinstance(v, (bool, np.bool_)) for v in vals)
    return False


def _is_numeric(s: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(s.dtype) and not pd.api.types.is_bool_dtype(s.dtype)


def _to_snake(name: Any) -> str:
    s = str(name).strip()
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)  # camelCase -> camel_case
    s = re.sub(r"[^0-9A-Za-z]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_").lower()
    return s or "col"


def _changed_mask(new: pd.Series, old: pd.Series) -> pd.Series:
    return ~((new == old) | (new.isna() & old.isna()))


# --------------------------------------------------------------------------- #
# Date parsing (YYYY-MM-DD, DD/MM|MM/DD/YYYY disambiguated on first>12,
# "Mon D, YYYY", Excel serials, plus any configured extra strptime formats)
# --------------------------------------------------------------------------- #


def _parse_date_value(v: Any, formats: list[str]) -> tuple[pd.Timestamp, str] | None:
    if v is None or v is pd.NaT or isinstance(v, bool):
        return None
    if isinstance(v, (pd.Timestamp, datetime, date)):
        return pd.Timestamp(v), "datetime"
    if isinstance(v, (int, float, np.integer, np.floating)):
        if isinstance(v, (float, np.floating)) and np.isnan(v):
            return None
        f = float(v)
        if f.is_integer() and 1 <= f <= _SERIAL_MAX:
            return _EXCEL_EPOCH + pd.Timedelta(days=int(f)), "excel_serial"
        return None
    s = str(v).strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?", s)
    if m:
        try:
            return pd.Timestamp(int(m[1]), int(m[2]), int(m[3])), "YYYY-MM-DD"
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        if a > 12:  # unambiguous day-first
            d, mo, label = a, b, "DD/MM/YYYY"
        else:  # ambiguous -> month-first per contract
            mo, d, label = a, b, "MM/DD/YYYY"
        try:
            return pd.Timestamp(y, mo, d), label
        except ValueError:
            return None
    m = re.fullmatch(r"([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})", s)
    if m:
        mon, d, y = m[1], int(m[2]), int(m[3])
        for fmt in ("%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y"):
            try:
                return pd.Timestamp(datetime.strptime(f"{mon} {d}, {y}", fmt)), "Mon D, YYYY"
            except ValueError:
                continue
        return None
    try:  # Excel serial given as a string
        f = float(s)
        if f.is_integer() and 1 <= f <= _SERIAL_MAX:
            return _EXCEL_EPOCH + pd.Timedelta(days=int(f)), "excel_serial"
    except ValueError:
        pass
    for fmt in formats:  # configured extras
        try:
            return pd.Timestamp(datetime.strptime(s, fmt)), fmt
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- #
# Rule 1: rename_columns (snake_case lower, dedupe suffix _2, _3, ...)
# --------------------------------------------------------------------------- #


def _rule_rename_columns(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    seen: dict[str, int] = {}
    new_cols: list[str] = []
    for c in df.columns:
        base = _to_snake(c)
        seen[base] = seen.get(base, 0) + 1
        n = seen[base]
        new = base if n == 1 else f"{base}_{n}"
        new_cols.append(new)
        if str(c) != new:
            suffix = f" (duplicate name -> suffix _{n})" if n > 1 else ""
            audit.append(_entry("rename_columns", str(c), f"'{c}' -> '{new}'{suffix}", 1))
    if new_cols != [str(c) for c in df.columns]:
        df.columns = new_cols
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 2: trim_whitespace (strip ends, collapse inner runs, empty -> NaN)
# --------------------------------------------------------------------------- #


def _rule_trim_whitespace(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        s = df[col]
        if not _is_text_dtype(s.dtype):
            continue
        s = _as_text(s)
        t = s.str.strip().str.replace(r"\s+", " ", regex=True)
        t = t.mask(t.str.lower().isin(_EMPTY_TOKENS))
        n = int(_changed_mask(t, s).sum())
        if n:
            df[col] = t
            audit.append(_entry("trim_whitespace", col, "stripped ends + collapsed inner whitespace (empty tokens -> NaN)", n))
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 3: standardize_case (email -> lower, id-like -> upper)
# --------------------------------------------------------------------------- #


def _rule_standardize_case(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        s = df[col]
        if not _is_text_dtype(s.dtype):
            continue
        name = str(col).lower()
        tokens = set(re.split(r"[^a-z0-9]+", name))
        if "email" in name:
            t = _as_text(s).str.strip().str.lower()
            detail = "emails lowercased"
        elif "id" in tokens:
            t = _as_text(s).str.strip().str.upper()
            detail = "id-like values uppercased"
        else:
            continue
        n = int(_changed_mask(t, s).sum())
        if n:
            df[col] = t
            audit.append(_entry("standardize_case", col, detail, n))
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 4: type_inference (int -> float -> bool -> date -> str, per column)
# --------------------------------------------------------------------------- #


def _rule_type_inference(df: pd.DataFrame, formats: list[str]) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        s = df[col]
        if not _is_text_dtype(s.dtype):
            continue
        s = _as_text(s)
        nm = s.dropna()
        if len(nm) == 0:
            df[col] = s
            continue
        strs = nm.astype(str).str.strip()

        if strs.str.fullmatch(_INT_RE).all():  # int
            num = pd.to_numeric(strs)
            if s.isna().any():
                out = num.reindex(s.index).astype("float64")
                dtype_name = "float64"
            else:
                out = num.astype("int64")
                dtype_name = "int64"
            df[col] = out
            audit.append(_entry("type_inference", col, f"str -> {dtype_name}", len(nm)))
            continue

        num = pd.to_numeric(strs, errors="coerce")
        if num.notna().all() or num.notna().mean() >= 0.5:  # float (majority-tolerant)
            coerced = int(num.isna().sum())
            out = num.reindex(s.index).astype("float64")
            df[col] = out
            detail = "str -> float64" + (f" (coerced {coerced} non-numeric -> NaN)" if coerced else "")
            audit.append(_entry("type_inference", col, detail, len(nm)))
            continue

        low = strs.str.lower()
        if low.isin(list(_BOOL_WORDS)).all():  # bool
            out = low.map(_BOOL_WORDS).reindex(s.index)
            df[col] = out.astype(object)
            audit.append(_entry("type_inference", col, "str -> bool", len(nm)))
            continue

        parsed = [(i, _parse_date_value(v, formats)) for i, v in nm.items()]
        if all(p is not None for _, p in parsed):  # date
            out = pd.Series(pd.NaT, index=s.index, dtype="datetime64[ns]")
            for i, p in parsed:
                out[i] = p[0]
            df[col] = out
            labels = sorted({p[1] for _, p in parsed})
            audit.append(_entry("type_inference", col, f"str -> datetime64 ({', '.join(labels)})", len(nm)))
            continue

        df[col] = s  # stays text
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 5: parse_dates (tolerant: >=70% of non-missing values must parse)
# --------------------------------------------------------------------------- #


def _rule_parse_dates(df: pd.DataFrame, formats: list[str]) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        s = df[col]
        if not _is_text_dtype(s.dtype):
            continue
        s = _as_text(s)
        nm = s.dropna()
        if len(nm) == 0:
            continue
        parsed: dict[Any, pd.Timestamp] = {}
        labels: set[str] = set()
        for i, v in nm.items():
            p = _parse_date_value(v, formats)
            if p is not None:
                parsed[i] = p[0]
                labels.add(p[1])
        if parsed and len(parsed) / len(nm) >= 0.7:
            out = pd.Series(pd.NaT, index=s.index, dtype="datetime64[ns]")
            for i, ts in parsed.items():
                out[i] = ts
            df[col] = out
            audit.append(
                _entry("parse_dates", col, f"parsed {len(parsed)}/{len(nm)} values as dates ({', '.join(sorted(labels))})", len(parsed))
            )
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 6: normalize_categories (case/whitespace variants -> one Title-case value)
# --------------------------------------------------------------------------- #

_CAT_HINTS = (
    "category", "segment", "type", "status", "gender", "country", "region",
    "state", "city", "department", "plan", "tier", "channel", "group", "level",
    "priority", "method", "currency", "source",
)
_NON_CAT_TOKENS = {
    "name", "email", "phone", "address", "url", "uri", "path", "description",
    "desc", "comment", "note", "notes", "title", "id", "code", "sku", "serial",
    "account", "key",
}


def _is_categorical(col: Any, s: pd.Series) -> bool:
    name = str(col).lower()
    tokens = set(re.split(r"[^a-z0-9]+", name))
    if tokens & _NON_CAT_TOKENS:
        return False
    if any(key in name for key in _cfg.RANGE_CHECKS):  # numeric-checked cols stay numeric
        return False
    if any(h in name for h in _CAT_HINTS):
        return True
    nun = int(s.nunique(dropna=True))
    return 0 < nun <= max(8, int(np.ceil(0.25 * len(s))))


def _rule_normalize_categories(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        s = df[col]
        if not _is_text_dtype(s.dtype) or not _is_categorical(col, s):
            continue
        s = _as_text(s)
        mapping: dict[str, str] = {}
        counts: dict[tuple[str, str], int] = {}
        out: list[Any] = []
        for v in s:
            if _is_missing_val(v):
                out.append(np.nan)
                continue
            t = re.sub(r"\s+", " ", str(v)).strip()
            key = t.lower()
            canon = mapping.get(key)
            if canon is None:
                canon = key.title()  # canonical Title-case form
                mapping[key] = canon
            out.append(canon)
            if t != canon:
                counts[(t, canon)] = counts.get((t, canon), 0) + 1
        if counts:
            df[col] = pd.Series(out, index=s.index)
            for (t, canon), n in sorted(counts.items()):
                audit.append(_entry("normalize_categories", col, f"'{t}' -> '{canon}'", n))
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 7: fill_missing (numeric strategy, categorical mode, date NaT flag, text "")
# --------------------------------------------------------------------------- #


def _rule_fill_missing(df: pd.DataFrame, config: CleanConfig) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    strat = dict(config.fill_strategy or {})
    num_strat = strat.get("numeric", "median")
    cat_strat = strat.get("categorical", "mode")
    for col in df.columns:
        s = df[col]
        missing = int(s.isna().sum())
        if missing == 0:
            continue
        if _is_numeric(s):
            vals = s.dropna()
            if num_strat == "mean":
                fill = vals.mean()
            elif num_strat in ("zero", "constant"):
                fill = 0
            elif num_strat == "min":
                fill = vals.min()
            elif num_strat == "max":
                fill = vals.max()
            else:
                fill = vals.median()
            if pd.isna(fill):
                audit.append(_entry("fill_missing", col, "all values missing; left NaN", missing))
                continue
            df[col] = s.fillna(fill)
            audit.append(_entry("fill_missing", col, f"numeric filled with {num_strat}={fill}", missing))
        elif _is_bool_series(s):
            mode = s.dropna().mode()
            if len(mode):
                df[col] = s.fillna(mode.iloc[0])
                audit.append(_entry("fill_missing", col, f"bool filled with mode={mode.iloc[0]}", missing))
        elif pd.api.types.is_datetime64_any_dtype(s.dtype):
            audit.append(_entry("fill_missing", col, "datetime missing left as NaT (flagged)", missing))
        else:
            if _is_categorical(col, s) and cat_strat == "mode":
                mode = s.dropna().mode()
                if len(mode):
                    df[col] = s.fillna(mode.iloc[0])
                    audit.append(_entry("fill_missing", col, f"categorical filled with mode={mode.iloc[0]!r}", missing))
                    continue
            fill = "unknown" if cat_strat == "unknown" else ""
            df[col] = s.fillna(fill)
            audit.append(_entry("fill_missing", col, f"text filled with {fill!r}", missing))
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 8: drop_duplicates (exact rows, then configured key columns)
# --------------------------------------------------------------------------- #


def _rule_drop_duplicates(df: pd.DataFrame, config: CleanConfig) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    before = len(df)
    df = df.drop_duplicates(keep="first").reset_index(drop=True)
    removed = before - len(df)
    if removed:
        audit.append(_entry("drop_duplicates", None, "exact duplicate rows removed (keep first)", removed))
    for key in config.dedup_keys or []:
        if key in df.columns and len(df) > 1:
            before = len(df)
            df = df.drop_duplicates(subset=[key], keep="first").reset_index(drop=True)
            removed = before - len(df)
            if removed:
                audit.append(_entry("drop_duplicate_keys", key, f"duplicate key {key!r} rows removed (keep first)", removed))
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 9: drop_empty_rows (all-null rows)
# --------------------------------------------------------------------------- #


def _rule_drop_empty_rows(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    before = len(df)
    df = df.dropna(how="all").reset_index(drop=True)
    removed = before - len(df)
    if removed:
        audit.append(_entry("drop_empty_rows", None, "all-null rows removed", removed))
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 10: fix_outliers (IQR winsorize-clip or flag->NaN, per config, numeric cols)
# --------------------------------------------------------------------------- #


def _rule_fix_outliers(df: pd.DataFrame, config: CleanConfig) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    action = config.outlier_action or "clip"
    for col in df.columns:
        s = df[col]
        if not _is_numeric(s):
            continue
        vals = s.dropna()
        if len(vals) < 4:
            continue
        q1, q3 = vals.quantile(0.25), vals.quantile(0.75)
        iqr = q3 - q1
        if iqr <= 0:
            continue
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        mask = (s < lo) | (s > hi)
        n = int(mask.sum())
        if not n:
            continue
        if action == "flag":
            df[col] = s.mask(mask)
            detail = f"outliers -> NaN (IQR bounds [{lo:.6g}, {hi:.6g}])"
        else:
            df[col] = s.clip(lower=lo, upper=hi)
            detail = f"outliers clipped to IQR bounds [{lo:.6g}, {hi:.6g}]"
        audit.append(_entry("fix_outliers", col, detail, n))
    return df, audit


# --------------------------------------------------------------------------- #
# Rule 11: range_validation (app.config.RANGE_CHECKS on column-name substrings)
# --------------------------------------------------------------------------- #


def _rule_range_validation(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    audit: list[dict] = []
    for col in df.columns:
        s = df[col]
        if not _is_numeric(s):
            continue
        name = str(col).lower()
        checks = [(mn, mx, label) for key, (mn, mx, label) in _cfg.RANGE_CHECKS.items() if key in name]
        if not checks:
            continue
        bad = pd.Series(False, index=s.index)
        labels: list[str] = []
        for mn, mx, label in checks:
            ok = pd.Series(True, index=s.index)
            if mn is not None:
                ok &= s >= mn
            if mx is not None:
                ok &= s <= mx
            b = (~ok) & s.notna()
            if b.any():
                labels.append(label)
            bad |= b
        n = int(bad.sum())
        if n:
            df[col] = s.mask(bad)
            audit.append(_entry("range_validation", col, f"{', '.join(labels)}: {n} value(s) out of range -> NaN", n))
    return df, audit


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def clean_dataframe(df: pd.DataFrame, config: CleanConfig | None = None) -> tuple[pd.DataFrame, list[dict]]:
    """Run the deterministic cleaning pipeline.

    Returns (cleaned_df, audit_log); the input df is not modified. Rules run in
    fixed order: rename_columns, trim_whitespace, standardize_case, type_inference,
    parse_dates, normalize_categories, fill_missing, drop_duplicates (+dedup_keys),
    drop_empty_rows, fix_outliers, range_validation.
    """
    if config is None:
        config = CleanConfig()
    df = df.copy()
    if df.empty:
        df, audit = _rule_rename_columns(df)
        return df, audit

    formats = list(config.date_formats or [])
    audit: list[dict] = []

    df, a = _rule_rename_columns(df)
    audit += a
    df, a = _rule_trim_whitespace(df)
    audit += a
    df, a = _rule_standardize_case(df)
    audit += a
    df, a = _rule_type_inference(df, formats)
    audit += a
    df, a = _rule_parse_dates(df, formats)
    audit += a
    df, a = _rule_normalize_categories(df)
    audit += a
    df, a = _rule_fill_missing(df, config)
    audit += a
    df, a = _rule_drop_duplicates(df, config)
    audit += a
    df, a = _rule_drop_empty_rows(df)
    audit += a
    df, a = _rule_fix_outliers(df, config)
    audit += a
    df, a = _rule_range_validation(df)
    audit += a

    return df, audit
