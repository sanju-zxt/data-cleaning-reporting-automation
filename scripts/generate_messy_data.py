"""Generate deliberately messy sample datasets for the cleaning demo pipeline.

Writes a messy customers CSV (--output) and a messy orders XLSX (--output-xlsx)
with realistic dirt: whitespace-padded strings, mixed-case emails, ~3% duplicate
rows, exact-duplicate keys, ~8% missing cells, category case/whitespace variants,
mixed date formats (YYYY-MM-DD, DD/MM/YYYY, MM/DD/YYYY, "Jan 5, 2024"),
out-of-range values (age -5/250, rating 9, discount 3.5, negative spend),
type-mixed numerics ("1,234.00" strings), fully empty rows, and inconsistent
header casing (Pascal / padded / camel / lower). Deterministic for a given --seed.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

# Header casing is deliberately inconsistent (rule 11 rename_columns cleans it).
CUSTOMER_COLUMNS = [
    "Customer ID", " Name ", "Email", "Age", "Gender", "Category",
    "signupDate", "Spend", "Quantity", "discount", "Rating", "City",
]
ORDER_COLUMNS = [
    "Order ID", "Customer ID", "Product", "Category", "orderDate",
    "Amount", "Quantity", "Discount", "Rating", "City",
]

FIRST = ["Aarav", "Priya", "Rahul", "Sneha", "Vikram", "Ananya", "Karthik", "Divya",
         "Arjun", "Meera", "Rohan", "Kavya", "Aditya", "Lakshmi", "Nikhil", "Pooja",
         "Sanjay", "Ritu", "Manoj", "Deepa", "Harish", "Nisha", "Vivek", "Anita"]
LAST = ["Sharma", "Iyer", "Reddy", "Nair", "Patel", "Gowda", "Shetty", "Kumar",
        "Das", "Bose", "Hegde", "Menon", "Rao", "Pillai", "Joshi", "Verma"]
CITIES = ["Bengaluru", "Mumbai", "Delhi", "Chennai", "Hyderabad", "Pune",
          "Kolkata", "Ahmedabad"]
CATEGORIES = ["Electronics", "Clothing", "Home & Kitchen", "Books", "Groceries",
              "Sports", "Beauty", "Toys"]
GENDERS = ["Male", "Female", "Other"]
DOMAINS = ["gmail.com", "yahoo.com", "outlook.com", "example.com"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
          "Nov", "Dec"]
PRODUCTS = [
    ("Wireless Earbuds", "Electronics"), ("Smart Watch", "Electronics"),
    ("Bluetooth Speaker", "Electronics"), ("USB-C Cable", "Electronics"),
    ("Cotton T-Shirt", "Clothing"), ("Denim Jeans", "Clothing"),
    ("Running Shoes", "Sports"), ("Yoga Mat", "Sports"),
    ("Non-Stick Pan", "Home & Kitchen"), ("Mixer Grinder", "Home & Kitchen"),
    ("Paperback Novel", "Books"), ("Cookbook", "Books"),
    ("Basmati Rice 5kg", "Groceries"), ("Olive Oil 1L", "Groceries"),
    ("Face Cream", "Beauty"), ("Shampoo 350ml", "Beauty"),
    ("Board Game", "Toys"), ("Building Blocks", "Toys"),
]
# Mostly blank, occasionally an explicit NA token (all parsed as NaN by read_csv).
MISSING_TOKENS = ["", "", "", "", "", "", "", "N/A", "N/A", "null"]

# Per-column missing probability for customers (averages ~8%).
CUST_MISSING = {"Customer ID": .02, " Name ": .05, "Email": .09, "Age": .08,
                "Gender": .08, "Category": .07, "signupDate": .09, "Spend": .09,
                "Quantity": .09, "discount": .10, "Rating": .12, "City": .06}


def _pad(rng: np.random.Generator, s: str) -> str:
    """Randomly wrap a string in leading/trailing whitespace."""
    if s and rng.random() < 0.15:
        return " " * int(rng.integers(1, 3)) + s + " " * int(rng.integers(1, 3))
    return s


def _maybe_missing(rng: np.random.Generator, p: float):
    """Return a missing token with probability p, else None (keep value)."""
    return str(rng.choice(MISSING_TOKENS)) if rng.random() < p else None


def _dirty_category(rng: np.random.Generator, cat: str) -> str:
    """Case/whitespace/typo variants of one canonical category."""
    r = rng.random()
    if r < 0.22:
        return cat.lower()
    if r < 0.38:
        return cat.upper()
    if r < 0.52:
        return cat + " "
    if r < 0.62:
        return " " + cat
    if r < 0.68 and cat == "Home & Kitchen":
        return "Home and Kitchen"
    return cat


def _dirty_place(rng: np.random.Generator, city: str) -> str:
    """Case/whitespace variants of a city name."""
    r = rng.random()
    if r < 0.2:
        return city.lower()
    if r < 0.32:
        return city.upper()
    if r < 0.42:
        return city + " "
    return city


def _dirty_gender(rng: np.random.Generator) -> str:
    """Inconsistent gender encodings (Male/male/M/Female/F...)."""
    g = str(rng.choice(GENDERS))
    r = rng.random()
    if r < 0.18:
        return g.lower()
    if r < 0.28:
        return g.upper()
    if r < 0.40:
        return g[0]
    return g


def _dirty_date(rng: np.random.Generator, d: date) -> str:
    """Render a date in one of four mixed formats."""
    r = rng.random()
    if r < 0.45:
        return d.strftime("%Y-%m-%d")
    if r < 0.70:
        return d.strftime("%d/%m/%Y")
    if r < 0.85:
        return d.strftime("%m/%d/%Y")
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"  # "Jan 5, 2024"


def _email(rng: np.random.Generator, first: str, last: str) -> str:
    """Mixed-case email address."""
    local = f"{first}.{last}{int(rng.integers(1, 999))}".lower()
    r = rng.random()
    if r < 0.3:
        local = local.upper()
    elif r < 0.5:
        local = local.capitalize()
    return f"{local}@{rng.choice(DOMAINS)}"


def _money(rng: np.random.Generator, v: float, comma_p: float = 0.10):
    """Type-mixed money: ~10% become comma-formatted strings like '1,234.00'."""
    if rng.random() < comma_p:
        return f"{v:,.2f}"
    return round(v, 2)


def _customer_rows(rng: np.random.Generator, n: int) -> list[list]:
    """Build n messy customer rows (list-of-lists, aligned to CUSTOMER_COLUMNS)."""
    rows: list[list] = []
    ids: list[str] = []
    for i in range(n):
        first, last = str(rng.choice(FIRST)), str(rng.choice(LAST))
        name = f"{first} {last}"
        r = rng.random()
        if r < 0.05:
            name = name.upper()
        elif r < 0.10:
            name = name.replace(" ", "  ", 1)
        cid = f"CUST-{i + 1:04d}"
        if rng.random() < 0.08:
            cid = cid.lower()
        ids.append(cid)
        email = _email(rng, first, last)
        age = int(rng.integers(18, 81))
        if rng.random() < 0.012:  # out-of-range ages
            age = int(rng.choice([-5, 250, 0, 999]))
        if rng.random() < 0.10:
            age = str(age)  # type-mixed
        spend = round(float(np.exp(rng.normal(7.2, 0.9))), 2)
        spend = min(max(spend, 20.0), 20000.0)
        if rng.random() < 0.01:
            spend = -round(float(rng.uniform(50, 500)), 2)  # negative spend
        qty = int(rng.integers(1, 11))
        if rng.random() < 0.01:
            qty = -int(rng.integers(1, 5))  # negative quantity
        if rng.random() < 0.08:
            qty = f"{float(qty)}"  # "3.0" string
        disc = round(float(rng.random()) * 0.5, 2)
        if rng.random() < 0.012:  # out-of-range discounts
            disc = float(rng.choice([3.5, 9.99, -0.2, 1.5]))
        rating = int(rng.choice([1, 2, 3, 3, 4, 4, 4, 5, 5, 5]))
        if rng.random() < 0.015:  # out-of-range ratings
            rating = int(rng.choice([9, 0, -1, 6]))
        d = date(2023, 1, 1) + timedelta(days=int(rng.integers(0, 1095)))
        row = {
            "Customer ID": cid, " Name ": name, "Email": email, "Age": age,
            "Gender": _dirty_gender(rng),
            "Category": _dirty_category(rng, str(rng.choice(CATEGORIES))),
            "signupDate": _dirty_date(rng, d), "Spend": _money(rng, spend),
            "Quantity": qty, "discount": disc, "Rating": rating,
            "City": _dirty_place(rng, str(rng.choice(CITIES))),
        }
        # Missing values (~8% overall) + whitespace padding on string cells.
        for col, val in row.items():
            miss = _maybe_missing(rng, CUST_MISSING[col])
            if miss is not None:
                row[col] = miss
            elif isinstance(row[col], str):
                row[col] = _pad(rng, row[col])
        rows.append([row[c] for c in CUSTOMER_COLUMNS])
    # Exact-duplicate keys: ~2% of rows reuse another row's Customer ID.
    n_dup_keys = max(1, int(n * 0.02))
    for i in rng.choice(n, size=n_dup_keys, replace=False):
        rows[int(i)][0] = str(rng.choice(ids))
    return rows


def _order_rows(rng: np.random.Generator, n: int, customer_ids: list[str]) -> list[list]:
    """Build n messy order rows (aligned to ORDER_COLUMNS)."""
    rows: list[list] = []
    for i in range(n):
        product, cat = PRODUCTS[int(rng.integers(0, len(PRODUCTS)))]
        if rng.random() < 0.10:
            product = _pad(rng, product)
        amount = min(max(round(float(np.exp(rng.normal(6.6, 0.9))), 2), 10.0), 8000.0)
        if rng.random() < 0.01:
            amount = -round(float(rng.uniform(20, 300)), 2)
        qty = int(rng.integers(1, 6))
        if rng.random() < 0.08:
            qty = f"{float(qty)}"
        disc = round(float(rng.random()) * 0.4, 2)
        if rng.random() < 0.012:
            disc = float(rng.choice([3.5, -0.1, 2.0]))
        rating = int(rng.choice([1, 2, 3, 4, 4, 5, 5, 5]))
        if rng.random() < 0.015:
            rating = int(rng.choice([9, 0]))
        d = date(2024, 1, 1) + timedelta(days=int(rng.integers(0, 720)))
        row = {
            "Order ID": f"ORD-{i + 1:05d}",
            "Customer ID": str(rng.choice(customer_ids)),
            "Product": product,
            "Category": _dirty_category(rng, cat),
            "orderDate": _dirty_date(rng, d),
            "Amount": _money(rng, amount),
            "Quantity": qty, "Discount": disc, "Rating": rating,
            "City": _dirty_place(rng, str(rng.choice(CITIES))),
        }
        for col, val in row.items():
            miss = _maybe_missing(rng, 0.08)
            if miss is not None:
                row[col] = miss
            elif isinstance(row[col], str):
                row[col] = _pad(rng, row[col])
        rows.append([row[c] for c in ORDER_COLUMNS])
    return rows


def _add_duplicate_rows(df: pd.DataFrame, rng: np.random.Generator, frac: float) -> pd.DataFrame:
    """Insert exact duplicate rows (~frac of the data) at random positions."""
    n_dup = max(1, int(len(df) * frac))
    idxs = rng.choice(len(df), size=n_dup, replace=False)
    dups = df.iloc[idxs].copy()
    df = df.copy()
    df["__pos"] = np.arange(len(df), dtype=float)
    dups["__pos"] = rng.integers(0, len(df) + 1, size=n_dup).astype(float) + np.arange(n_dup) * 1e-4
    out = pd.concat([df, dups], ignore_index=True).sort_values("__pos")
    return out.drop(columns="__pos").reset_index(drop=True)


def _add_empty_rows(df: pd.DataFrame, rng: np.random.Generator, k: int) -> pd.DataFrame:
    """Insert k fully-empty rows (read back as all-NaN)."""
    empties = pd.DataFrame([[""] * len(df.columns)] * k, columns=df.columns)
    df = df.copy()
    df["__pos"] = np.arange(len(df), dtype=float)
    empties["__pos"] = rng.integers(0, len(df) + 1, size=k).astype(float)
    out = pd.concat([df, empties], ignore_index=True).sort_values("__pos")
    return out.drop(columns="__pos").reset_index(drop=True)


def build_customers(rng: np.random.Generator, n: int) -> pd.DataFrame:
    """Messy customers frame: base rows + duplicate keys + dup rows + empty rows."""
    df = pd.DataFrame(_customer_rows(rng, n), columns=CUSTOMER_COLUMNS)
    df = _add_duplicate_rows(df, rng, frac=0.03)
    df = _add_empty_rows(df, rng, k=max(3, n // 250))
    return df


def build_orders(rng: np.random.Generator, n: int, customer_ids: list[str]) -> pd.DataFrame:
    """Messy orders frame (XLSX target)."""
    df = pd.DataFrame(_order_rows(rng, n, customer_ids), columns=ORDER_COLUMNS)
    df = _add_duplicate_rows(df, rng, frac=0.03)
    df = _add_empty_rows(df, rng, k=3)
    return df


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--n", type=int, default=1200, help="number of customer rows")
    ap.add_argument("--seed", type=int, default=42, help="RNG seed (deterministic)")
    ap.add_argument("--output", default="data/sample/messy_customers.csv")
    ap.add_argument("--output-xlsx", default="data/sample/messy_orders.xlsx")
    args = ap.parse_args()

    rng = np.random.default_rng(args.seed)
    customers = build_customers(rng, args.n)
    orders = build_orders(rng, max(200, int(args.n * 0.75)),
                          customers["Customer ID"].tolist())

    out_csv = Path(args.output)
    out_xlsx = Path(args.output_xlsx)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    out_xlsx.parent.mkdir(parents=True, exist_ok=True)
    customers.to_csv(out_csv, index=False)
    orders.to_excel(out_xlsx, index=False, engine="openpyxl")

    probe = pd.read_csv(out_csv)
    print(f"customers -> {out_csv}  rows={len(customers)} cols={len(customers.columns)}")
    print(f"  missing cells: {probe.isna().sum().sum()} ({probe.isna().mean().mean() * 100:.1f}%)")
    print(f"  duplicate rows: {int(probe.duplicated().sum())} "
          f"({probe.duplicated().mean() * 100:.1f}%)")
    keys = probe["Customer ID"].dropna().str.strip().str.upper()
    print(f"  duplicate keys (Customer ID): {int(keys.duplicated().sum())}")
    print(f"orders    -> {out_xlsx}  rows={len(orders)} cols={len(orders.columns)}")


if __name__ == "__main__":
    main()
