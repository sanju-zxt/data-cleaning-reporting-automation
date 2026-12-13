# Cleaning rules & quality dimensions

`CONTRACT.md` is the source of truth; this doc is the human-readable version.

## The 11 cleaning rules (`app/cleaning.py`)

`clean_dataframe(df, config) -> (clean_df, audit_log)` — fully deterministic:
same input always produces the same cleaned frame and the same audit log.

Every audit entry has the shape `{"rule": str, "column": str | null, "detail": str, "affected": int}`.

Rules run in this fixed order:

| # | Rule | What it does |
| --- | --- | --- |
| 1 | `trim_whitespace` | Strips leading/trailing whitespace in string cells and collapses internal runs of spaces to one. |
| 2 | `standardize_case` | Columns whose name contains `email` are lower-cased; id-like columns are upper-cased and stripped; display case (names, etc.) is kept. |
| 3 | `type_inference` | Per column, try int → float → bool → date, else keep string. Conversions are logged. |
| 4 | `parse_dates` | Accepts `YYYY-MM-DD`, `DD/MM/YYYY`, `MM/DD/YYYY` (if the first component > 12 it is read day-first), `Jan 5, 2024`, and Excel serial numbers. The detected format is logged per column. |
| 5 | `normalize_categories` | Case/whitespace variants of the same category collapse to one canonical label, e.g. `"electronics"`, `"Electronics "`, `"ELECTRONICS"` → `"Electronics"`. Mappings are logged. |
| 6 | `fill_missing` | Numeric → median, categorical → mode, text → `""`, dates → left empty and flagged. Counts logged per column. |
| 7 | `drop_duplicates` | Exact duplicate rows are removed; `drop_duplicate_keys` additionally removes rows that duplicate the configured key columns. |
| 8 | `fix_outliers` | Numeric columns, IQR method: values outside `[Q1 − 1.5·IQR, Q3 + 1.5·IQR]` are clipped to the bound (`outlier_action="clip"`) or set to NaN (`"flag"`). Logged per column. |
| 9 | `range_validation` | Known columns (`RANGE_CHECKS` in `app/config.py`): age 0–120, discount 0–1, price ≥ 0, quantity ≥ 0, rating 0–5, percent 0–100. Violations → NaN + logged. |
| 10 | `drop_empty_rows` | Rows where every cell is null/empty are removed. |
| 11 | `rename_columns` | Column names become lower snake_case; collisions get numeric suffixes. |

### `CleanConfig`

```python
@dataclass
class CleanConfig:
    fill_strategy: dict[str, str] = {"numeric": "median", "categorical": "mode"}
    outlier_action: str = "clip"      # "clip" | "flag"
    dedup_keys: list[str] = []        # extra key columns for drop_duplicate_keys
    date_formats: list[str] = []      # extra strptime formats tried by parse_dates
```

## Quality dimensions (`app/quality.py`)

`score_dataframe(df) -> {"overall", "dimensions", "issues", "column_stats"}`

| Dimension | Formula |
| --- | --- |
| completeness | `1 − missing_cells / total_cells` |
| uniqueness | `1 − duplicate_rows / row_count` |
| consistency | fraction of values in a column matching its inferred dominant type/format |
| validity | fraction of non-missing values passing the range checks |
| accuracy | `1 − outlier_ratio` (IQR-based), capped to [0, 1] |
| **overall** | weighted mean — completeness 0.30, uniqueness 0.20, consistency 0.20, validity 0.20, accuracy 0.10 |

- `issues`: the top problems as `{severity, dimension, column, count, message}` with
  severity `high | medium | low`. Triggers include missing > 10% of a column, any
  duplicate rows, type mismatches, outliers, and range violations.
- `column_stats`: per column `{dtype, missing, missing_pct, unique, duplicates}`.

The API stores both runs on the job row (`quality_before_json`, `quality_after_json`);
the dashboard renders before/after gauges and the delta, and the HTML report shows the
same numbers in its KPI table.
