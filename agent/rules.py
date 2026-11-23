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


# ======================= December scheme (scheme_evidence lane) =======================
def review_by_claim_rate(dec_rate: float | None) -> bool | None:
    """Proposal rule: flag for review (not drop) if last December's scheme stock came back as expiry at 8% or more."""
    return None if dec_rate is None else dec_rate >= C.REVIEW_IF_DEC_RATE


def review_pattern(dec_rate: float | None, other_rates: list[float]) -> str | None:
    """For a flagged SKU, is December the problem or the SKU's scheme stock in general?
    'december': December is at least 1.5x every other complete quarter-end, or none of them reaches 8%.
    'every quarter-end': another complete quarter-end also reaches 8% and December does not stand out.
    'no comparison': no other quarter-end has finished its claim window. None: not flagged."""
    if not review_by_claim_rate(dec_rate):
        return None
    if not other_rates:
        return "no comparison"
    stands_out = dec_rate >= C.STANDS_OUT_MULTIPLE * max(other_rates)
    if stands_out or not any(review_by_claim_rate(r) for r in other_rates):
        return "december"
    return "every quarter-end"


def cfa_short(paid_supplied: float, paid_ordered: float) -> bool:
    """A C&F is short on an SKU if it supplied under 90% of the paid packs ordered on the September scheme."""
    return paid_supplied < C.SHORT_BELOW * paid_ordered


def cover_months(ordered_paid: float, normal_month: float) -> float | None:
    """Estimated months of cover from a scheme order: paid packs / a normal (non-scheme) month. None = no base."""
    return round(ordered_paid / normal_month, 1) if normal_month and normal_month > 0 else None


def over_cover(months: float | None) -> bool:
    """§4.5: above 2.5 months' cover (on the rounded estimate, as the analysis does)."""
    return months is not None and months > C.COVER_LIMIT_MONTHS


def usable_in_december(expiry: date, shelf_life_months: float) -> bool:
    """§7.1: a batch can go out on the December scheme only if >= 60% shelf life is left when the window opens."""
    left = (expiry - date.fromisoformat(C.DEC_WINDOW_OPENS)).days
    return left / (shelf_life_months * 30.44) >= C.MIN_RSL_SHARE


def rank_corr(xs: list[float], ys: list[float]) -> float | None:
    """Spearman rank correlation (ties share a rank). None with fewer than 3 points."""
    import pandas as pd
    if len(xs) < 3:
        return None
    return float(pd.Series(xs).rank().corr(pd.Series(ys).rank()))


def cause_call(shelf_trend: float | None, load_trend: float | None, shelf_pair: bool, load_pair: bool) -> str:
    """Why a SKU's scheme stock came back high. Always names a cause.
    1. Trend across the closed quarter-ends: the rate falls as shelf life left rises (rank corr <= -0.7) -> shelf life;
       the rate rises with loading (>= 0.7) -> loading.
    2. Otherwise like-for-like pairs for the worst quarter: against the quarter with the most similar loading it had
       older stock and a 20%+ higher rate -> shelf life counts; against the one with the most similar shelf life it had
       heavier loading and a 20%+ higher rate -> loading counts.
    3. If nothing separates the quarters, the claims are where the stock went: the C&F with the highest rate."""
    shelf = shelf_trend is not None and shelf_trend <= -C.TREND_RANK_CORR
    load = load_trend is not None and load_trend >= C.TREND_RANK_CORR
    if not (shelf or load):
        shelf, load = shelf_pair, load_pair
    if shelf and load:
        return "both"
    if shelf:
        return "shelf life"
    if load:
        return "loading"
    return "where it went"


def older_stock(months_left: float, than: float) -> bool:
    return months_left <= than - C.OLDER_STOCK_MONTHS


def heavier_loading(load: float, than: float) -> bool:
    return load >= C.HEAVIER_LOAD_MULTIPLE * than


def rate_gap(rate: float, than: float) -> bool:
    return than >= 0 and rate >= (1 + C.RATE_GAP) * than


def fresh_for_december(expiry: date, shelf_life_months: float) -> bool:
    """Proposal rule: scheme orders are filled only from batches with 12+ months left on 22 Dec, never under 60% (§7.1)."""
    left = (expiry - date.fromisoformat(C.DEC_WINDOW_OPENS)).days / 30.44
    return left >= C.FRESH_MONTHS_LEFT and usable_in_december(expiry, shelf_life_months)


def proposed_call(cfas_can_supply: int, cfas_short: list[str]) -> str:
    """Every SKU stays on, with checks: supply first (where to send stock), then the 2.5-month stock check (§4.5).
    The claim rate never drops an SKU; it flags it for review. The National Sales Manager decides."""
    if cfas_can_supply == 0:
        return "Keep only if stock is allocated (all six short); 2.5-month check"
    if cfas_short:
        return f"Keep; allocate to {', '.join(c.replace('CF-', '') for c in cfas_short)} first; 2.5-month check"
    return "Keep, with 2.5-month check"


def min_scheme_order(avg_monthly_paid: float) -> int:
    """Annexure B: a scheme order must be at least 1.5x the stockist's average monthly purchase (paid packs, rounded
    up). No purchase in the base months -> 0: the minimum is met by any order."""
    import math
    return math.ceil(C.MIN_ORDER_MULTIPLE * avg_monthly_paid - 1e-9) if avg_monthly_paid > 0 else 0


def stock_at_window(received: float, normal_month: float, months_to_window: float) -> tuple[float, float | None]:
    """Estimated stock on the day the scheme opens, from Pfizer's invoices: packs received on the latest scheme less a
    normal month's sales for each month until the window, never below 0. (packs, months of normal month)."""
    if not normal_month or normal_month <= 0:
        return 0.0, None
    packs = max(0.0, received - normal_month * months_to_window)
    return packs, round(packs / normal_month, 1)


def max_scheme_order(normal_month: float, stock_packs: float, free_per_paid: float) -> int:
    """Largest paid order that keeps the stockist within 2.5 months' stock after it lands, free packs included
    (a proposed reading of §4.5 for the size of the order, not policy)."""
    import math
    room = C.COVER_LIMIT_MONTHS * normal_month - stock_packs
    return max(0, math.floor(room / (1 + free_per_paid) + 1e-9))


def stockist_call(est_months: float | None, bought_before: bool) -> str:
    """Can this stockist take the coming scheme on this SKU? §4.5: no scheme on an SKU to a stockist holding more than
    2.5 months' stock. Decided on the estimated stock when the window opens; never asks anyone to go and check."""
    if not bought_before:
        return "Can take the scheme: it has bought none of this SKU from Pfizer"
    if over_cover(est_months):
        return "Not offered on this SKU: estimated stock over 2.5 months when the scheme opens"
    return "Can take the scheme: estimated stock within 2.5 months when the scheme opens"


# ======================= Allocation and returns (allocation_check lane) =======================
def share_call(order_share: float, current_share: float) -> str:
    """Head of Supply Chain: shares follow orders. Within the tolerance, leave the share as it is."""
    gap = order_share - current_share
    if abs(gap) < C.SHARE_TOLERANCE_POINTS:
        return "Keep"
    return "Raise" if gap > 0 else "Lower"


def excess_over_cover(qty: float, monthly_outward: float) -> float:
    """Packs above 2 months' cover (0 if within, or if the SKU has no outward to measure cover against)."""
    if not monthly_outward or monthly_outward <= 0:
        return 0.0
    return max(0.0, qty - C.RETURN_ABOVE_MONTHS * monthly_outward)


def returnable_batch(expiry: date, on: date, shelf_life_months: float) -> bool:
    """§7.1 via the Head of Supply Chain: a returned batch must still have >= 60% shelf life once it is back at the
    CDC (10 to 14 days, Sch 2 §2.5), so it can be redispatched and billed."""
    from datetime import timedelta
    left = (expiry - (on + timedelta(days=C.RETURN_DAYS))).days
    return left / (shelf_life_months * 30.44) >= C.MIN_RSL_SHARE


def return_call(excess: float, returnable: float, short_cnfs: list[str]) -> str:
    if excess <= 0:
        return "Within 2 months' cover"
    if returnable <= 0:
        return "Cannot return: under 60% shelf life after the move"
    if short_cnfs:
        return "Request a return to the CDC"
    return "Above 2 months, no C&F out of stock: no return needed now"


# ======================= Expiry watch (expiry_watch lane) =======================
def rsl_share(expiry: date, on: date, shelf_life_months: float) -> float:
    """Residual shelf life as a share of total shelf life (§7.1 works on this)."""
    return (expiry - on).days / (shelf_life_months * 30.44)


def batch_status(expiry: date, on: date, shelf_life_months: float) -> str | None:
    """Where a batch at a C&F stands on the count date. None = not on the watch list yet."""
    if (expiry - on).days < C.BLOCK_DAYS:
        return "Blocked"            # Sch 2 §2.3: under 60 days, must not be picked
    share = rsl_share(expiry, on, shelf_life_months)
    if share < C.MIN_RSL_SHARE:
        return "Short-dated"        # §7.1: billing it to a stockist breaks the 60% rule (flagged, not blocked)
    if share <= C.WATCH_RSL_SHARE:
        return "Pick first"         # weekly alert: 70% or less left
    return None


def fefo_broken(oldest_still_on_hand: int) -> bool:
    """Proposed rule: FEFO is broken at a C&F if any SKU's oldest batch of 6 months ago is still on hand. Picking
    first-expiry-first-out clears the oldest batch first; at the other five C&Fs none is left."""
    return oldest_still_on_hand > 0


def last_return_date(expiry: date, shelf_life_months: float) -> date:
    """Last day a batch can be sent back to the CDC and still have 60% shelf life when it arrives (14 days later)."""
    import math
    from datetime import timedelta
    need = math.ceil(C.MIN_RSL_SHARE * shelf_life_months * 30.44)   # whole days of shelf life it must keep
    return expiry - timedelta(days=need + C.RETURN_DAYS)


def watch_return_call(status: str, likely_short_dated: float, returnable: bool, needed_at: list[str]) -> str:
    """The return column of the expiry watch. A screen for the supply chain team to check, not a decision: the
    'likely short-dated' packs are an estimate at current outward."""
    if status != "Pick first":
        return "Cannot return: under 60% already"
    if likely_short_dated <= 0:
        return "-"
    if not returnable:
        return "Too late to return: sell it here"
    if needed_at:
        return "Check a return to the CDC"
    return "Check other stockists first; return still possible"
