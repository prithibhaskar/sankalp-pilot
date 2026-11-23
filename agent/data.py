"""Loads the cleaned CSVs once and answers exact lookups. Every result carries its file and row.

The CSVs in data/ were produced by the analysis cleaning script (see data/cleaning_log.md).
`src_row` in every file is the line number in the raw extract, so evidence points back to the client's own data.
"""
import re
from functools import lru_cache
from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"


@lru_cache(maxsize=None)
def table(name: str) -> pd.DataFrame:
    dates = {
        "batch_master": ["mfg_date", "expiry_date"],
        "primary_sales": ["invoice_date"],
        "expiry_claims": ["claim_date", "credit_note_date", "expiry_date_as_claimed"],
        "claim_emails": ["received_date"],
        "order_lines": ["invoice_date"],
        "snapshot_by_batch": ["snapshot_date", "expiry_date"],
    }.get(name, [])
    return pd.read_csv(DATA / f"{name}.csv", parse_dates=dates, low_memory=False)


def _ev(file: str, row: pd.Series, cols: list[str]) -> dict:
    """One evidence item: file, raw row number and the values used."""
    vals = {c: (row[c].date().isoformat() if isinstance(row[c], pd.Timestamp) else
                (None if pd.isna(row[c]) else row[c].item() if hasattr(row[c], "item") else row[c])) for c in cols}
    return {"file": f"{file}.csv", "row": int(row["src_row"]), "values": vals}


# ---------- normalising what people type ----------
def norm_batch(text: str | None) -> str | None:
    return re.sub(r"\s+", "", text).upper() if text else None


def norm_invoice(text: str | None) -> str | None:
    """INV-S02-2510-053444, inv/s02/2510/053444 -> INV/S02/2510/053444."""
    if not text:
        return None
    t = re.sub(r"\s+", "", text).upper()
    m = re.fullmatch(r"INV[-/](\w{3})[-/](\d{4})[-/](\d{6})", t)
    return f"INV/{m[1]}/{m[2]}/{m[3]}" if m else t


def norm_claim_no(text: str | None) -> str | None:
    return re.sub(r"\s+", "", text).upper() if text else None


# ---------- lookups ----------
def sku(code: str) -> dict | None:
    t = table("sku_master")
    r = t[t.sku_code == code]
    return None if r.empty else _ev("sku_master", r.iloc[0], ["sku_code", "product_description", "pack", "shelf_life_months", "pts_inr"])


def batch(batch_no: str) -> dict | None:
    t = table("batch_master")
    r = t[t.batch_no == norm_batch(batch_no)]
    return None if r.empty else _ev("batch_master", r.iloc[0], ["batch_no", "sku_code", "mfg_date", "expiry_date"])


def near_batches(batch_no: str) -> list[str]:
    """Codes one look-alike character away (O/0, I/1, S/5, B/8). Shown to a person, never used automatically."""
    swaps = {"O": "0", "0": "O", "I": "1", "1": "I", "S": "5", "5": "S", "B": "8", "8": "B"}
    b = norm_batch(batch_no) or ""
    known = set(table("batch_master").batch_no)
    out = {b[:i] + swaps[ch] + b[i + 1:] for i, ch in enumerate(b) if ch in swaps}
    return sorted(out & known)


def stockist(code: str | None) -> dict | None:
    if not code:
        return None
    t = table("stockist_master")
    r = t[t.stockist_code == code.strip().upper()]
    return None if r.empty else _ev("stockist_master", r.iloc[0], ["stockist_code", "stockist_name", "cnf_code", "city"])


def invoice_lines(invoice_no: str) -> list[dict]:
    t = table("primary_sales")
    r = t[t.invoice_no == norm_invoice(invoice_no)]
    cols = ["invoice_no", "invoice_date", "cnf_code", "stockist_code", "sku_code", "batch_no", "invoiced_qty", "free_qty"]
    return [_ev("primary_sales", row, cols) for _, row in r.iterrows()]


def received(stockist_code: str, batch_no: str) -> dict:
    """Packs of this batch Pfizer invoiced to this stockist: paid + free (§5.5), with the rows."""
    t = table("primary_sales")
    r = t[(t.stockist_code == stockist_code) & (t.batch_no == norm_batch(batch_no))]
    cols = ["invoice_no", "invoice_date", "cnf_code", "invoiced_qty", "free_qty"]
    return {"paid": int(r.invoiced_qty.sum()), "free": int(r.free_qty.sum()),
            "total": int(r.invoiced_qty.sum() + r.free_qty.sum()),
            "rows": [_ev("primary_sales", row, cols) for _, row in r.iterrows()]}


CLAIM_COLS = ["claim_no", "claim_date", "stockist_code", "cnf_code", "sku_code", "batch_no", "expiry_date_as_claimed",
              "qty_claimed", "claim_type", "original_invoice_ref", "status", "credit_note_no", "credit_note_date",
              "credit_value_inr"]


def claim(claim_no: str) -> dict | None:
    t = table("expiry_claims")
    r = t[t.claim_no == norm_claim_no(claim_no)]
    return None if r.empty else _ev("expiry_claims", r.iloc[0], CLAIM_COLS)


def claims_for(stockist_code: str, batch_no: str) -> list[dict]:
    t = table("expiry_claims")
    r = t[(t.stockist_code == stockist_code) & (t.batch_no == norm_batch(batch_no))].sort_values(["claim_date", "claim_no"])
    return [_ev("expiry_claims", row, CLAIM_COLS) for _, row in r.iterrows()]


def find_sku_by_name(text: str) -> list[dict]:
    """SKUs whose description contains every word typed (e.g. 'amlo 5' -> Amlodipine 5 mg)."""
    t = table("sku_master")
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 0]
    hit = t[t.product_description.str.lower().apply(lambda d: all(w in d for w in words))]
    return [_ev("sku_master", row, ["sku_code", "product_description", "pack"]) for _, row in hit.iterrows()]


def invoices_for(stockist_code: str, sku_code: str) -> list[dict]:
    """This stockist's supplied lines of one SKU: the candidates when a claim has no batch."""
    t = table("primary_sales")
    r = t[(t.stockist_code == stockist_code) & (t.sku_code == sku_code) & t.batch_no.notna()].sort_values("invoice_date")
    cols = ["invoice_no", "invoice_date", "batch_no", "invoiced_qty", "free_qty"]
    return [_ev("primary_sales", row, cols) for _, row in r.iterrows()]
