"""Claim rules from CO-POL-014, as plain functions of values. No data access, no model: each has tests.

Every check returns {rule, clause, passed, detail}:
  passed True  = the rule holds
  passed False = the rule is broken
  passed None  = it cannot be tested from the data (a person decides)
The tool never rejects: anything not True goes to a person with the reason.
"""
import re
from datetime import date

import config as C

EXPIRY_TYPES = ("Near expiry", "Expired")
TRANSIT_TYPES = ("Breakage in transit", "Short supply")
MONTHS = "ABCDEFGHJKLM"  # batch code letter = month of manufacture (no I); next two digits = year


def check(rule: str, clause: str, passed: bool | None, detail: str) -> dict:
    return {"rule": rule, "clause": C.CLAUSES[clause][0], "passed": passed, "detail": detail}


def expiry_claim_type(claim_date: date, expiry_date: date) -> str:
    """Near expiry before the expiry date, Expired from it (the label follows the dates, §5.2)."""
    return "Near expiry" if claim_date < expiry_date else "Expired"


def window_check(claim_type: str, claim_date: date, expiry_date: date | None, invoice_date: date | None) -> dict:
    """§5.2: NE and Expired together run from 90 days before to 90 days after expiry; transit 7 days from invoice."""
    if claim_type in TRANSIT_TYPES:
        if invoice_date is None:
            return check("window", "5.2", None, "No invoice date to count the 7 days from")
        days = (claim_date - invoice_date).days
        ok = 0 <= days <= C.TRANSIT_DAYS_FROM_INVOICE
        return check("window", "5.2", ok, f"Claimed {days} days after the invoice; limit {C.TRANSIT_DAYS_FROM_INVOICE}")
    if expiry_date is None:
        return check("window", "5.2", None, "No expiry date for this batch")
    days = (claim_date - expiry_date).days  # negative = before expiry
    ok = -C.NE_DAYS_BEFORE_EXPIRY <= days <= C.EXPIRED_DAYS_AFTER_EXPIRY
    when = f"{-days} days before expiry" if days < 0 else f"{days} days after expiry"
    return check("window", "5.2", ok, f"Claimed {when}; window is {C.NE_DAYS_BEFORE_EXPIRY} days before to "
                                      f"{C.EXPIRED_DAYS_AFTER_EXPIRY} days after")


def invoice_check(*, stockist_code: str, cnf_code: str | None, batch_no: str, invoice_ref: str | None,
                  invoice_rows: list[dict], received_total: int, claim_no: str | None, approval_text: str | None) -> dict:
    """§5.3 / §5.1 / §8.3 with an invoice reference; §5.4 without one."""
    if invoice_ref:
        yymm = re.search(r"INV/\w{3}/(\d{4})/", invoice_ref)
        if yymm and yymm[1] < "2404":
            return check("invoice", "5.3", None, f"{invoice_ref} is dated before the sales extract (Apr 2024)")
        if not invoice_rows:
            return check("invoice", "5.3", False, f"{invoice_ref} not found in primary sales")
        billed_to = {r["values"]["stockist_code"] for r in invoice_rows}
        if stockist_code not in billed_to:
            return check("invoice", "8.3", False, f"{invoice_ref} was billed to {', '.join(sorted(billed_to))}, not {stockist_code}")
        billed_at = {r["values"]["cnf_code"] for r in invoice_rows}
        if cnf_code and cnf_code not in billed_at:
            return check("invoice", "5.1", False, f"Claimed at {cnf_code}; {invoice_ref} was billed by {', '.join(sorted(billed_at))}")
        if batch_no not in {r["values"]["batch_no"] for r in invoice_rows}:
            return check("invoice", "5.3", False, f"Batch {batch_no} is not on {invoice_ref}")
        return check("invoice", "5.3", True, f"{invoice_ref} billed batch {batch_no} to {stockist_code}")
    # §5.4: no invoice reference
    if received_total <= 0:
        return check("invoice", "5.4", False, f"No invoice reference, and batch {batch_no} was never invoiced to {stockist_code}")
    if not claim_no:
        return check("invoice", "5.4", None, "No invoice reference: needs an Area Manager approval that names the claim "
                                             "number, so it can only be checked once the claim is logged")
    if not approval_text or claim_no not in re.sub(r"\s+", "", approval_text).upper():
        return check("invoice", "5.4", None, f"No invoice reference: needs a written Area Manager approval naming {claim_no}")
    # Sender assumed to be a valid Area Manager: trusted users paste the email (discovery note A-07).
    return check("invoice", "5.4", True, f"No invoice reference; batch invoiced to {stockist_code} and the approval names {claim_no}")


def quantity_check(qty_claimed: int | None, received_total: int, earlier_claimed: int) -> dict:
    """§5.5: this claim plus earlier live claims on the batch must not exceed packs invoiced, free included."""
    if qty_claimed is None:
        return check("quantity", "5.5", None, "Quantity could not be read in packs")
    left = received_total - earlier_claimed
    ok = qty_claimed <= left
    return check("quantity", "5.5", ok, f"Claimed {qty_claimed}; invoiced {received_total} packs incl. free, "
                                        f"{earlier_claimed} already claimed, {max(left, 0)} left")


def earlier_claim_check(earlier: list[dict]) -> dict:
    """§5.6: any earlier claim on the same stockist and batch that was not rejected goes to a person."""
    live = [e for e in earlier if e["values"]["status"] != "Rejected"]
    if not live:
        return check("earlier claim", "5.6", True, "No earlier claim on this stockist and batch")
    desc = "; ".join(f'{e["values"]["claim_no"]} ({e["values"]["status"]}, {e["values"]["qty_claimed"]} packs)' for e in live)
    return check("earlier claim", "5.6", False, f"Earlier claim on this stockist and batch: {desc}. Never credit the same goods twice")


def batch_predates_data(batch_no: str) -> bool:
    """A well-formed code made before the batch master starts (Oct 2023): escalate, never reject."""
    m = re.fullmatch(r"([A-HJ-M])(\d{2})\d{5}", batch_no or "")
    if not m:
        return False
    made = (2000 + int(m[2]), MONTHS.index(m[1]) + 1)
    start = tuple(int(x) for x in C.BATCH_MASTER_FROM.split("-")[:2])
    return made < start


def to_packs(qty: float | None, unit: str | None, per_box: float | None, pack: str) -> int | None:
    """Claims are in packs (one strip, bottle or tube). 'Strip of 6' -> 6 tablets per pack.
    Boxes need the strips per box stated; anything unclear -> None (a person)."""
    if qty is None:
        return None
    u = (unit or "").strip().lower()
    if u in ("", "null", "none", "qty"):  # no unit written: a claim quantity is in packs
        return int(qty)
    if u in ("pack", "packs", "strip", "strips", "bottle", "bottles", "tube", "tubes", "unit", "units"):
        return int(qty)
    if u in ("box", "boxes", "carton", "cartons"):
        return int(qty * per_box) if per_box else None
    if u in ("tablet", "tablets", "capsule", "capsules", "tabs", "caps"):
        m = re.search(r"(\d+)", pack or "")
        size = int(m[1]) if m else 0
        return int(qty // size) if size and qty % size == 0 else None
    return None


def decide(checks: list[dict]) -> dict:
    """Straight through only if every check passed; otherwise a person, with the reasons."""
    failed = [c for c in checks if c["passed"] is not True]
    if checks and not failed:
        return {"recommendation": "Straight through: recommend credit note", "owner": "Commercial Finance claims executive",
                "reasons": []}
    return {"recommendation": "Needs a person", "owner": "Commercial Finance claims executive",
            "reasons": [f'{c["rule"]} ({c["clause"]}): {c["detail"]}' for c in failed]}
