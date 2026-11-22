"""One test per rule, at, just inside and just outside each limit. Numbers come from config.py."""
from datetime import date, timedelta

import config as C
from agent import rules

EXP = date(2026, 9, 30)


def ev(**v):
    return {"file": "x.csv", "row": 1, "values": v}


# ---------- §5.2 window ----------
def test_expiry_window_edges():
    before = lambda d: rules.window_check("Near expiry", EXP - timedelta(days=d), EXP, None)["passed"]
    after = lambda d: rules.window_check("Expired", EXP + timedelta(days=d), EXP, None)["passed"]
    assert before(C.NE_DAYS_BEFORE_EXPIRY) is True
    assert before(C.NE_DAYS_BEFORE_EXPIRY + 1) is False
    assert after(C.EXPIRED_DAYS_AFTER_EXPIRY) is True
    assert after(C.EXPIRED_DAYS_AFTER_EXPIRY + 1) is False
    assert after(0) is True


def test_transit_window_edges():
    inv = date(2026, 5, 1)
    w = lambda d: rules.window_check("Breakage in transit", inv + timedelta(days=d), EXP, inv)["passed"]
    assert w(C.TRANSIT_DAYS_FROM_INVOICE) is True
    assert w(C.TRANSIT_DAYS_FROM_INVOICE + 1) is False
    assert rules.window_check("Short supply", inv, EXP, None)["passed"] is None  # no invoice date: a person


def test_claim_type_follows_dates():
    assert rules.expiry_claim_type(EXP - timedelta(days=1), EXP) == "Near expiry"
    assert rules.expiry_claim_type(EXP, EXP) == "Expired"


# ---------- §5.3 / §5.1 / §8.3 / §5.4 invoice ----------
ROWS = [ev(stockist_code="STK0001", cnf_code="CF-N01", batch_no="K2300101", invoice_date="2026-01-05")]


def inv(**kw):
    base = dict(stockist_code="STK0001", cnf_code="CF-N01", batch_no="K2300101", invoice_ref="INV/N01/2601/000001",
                invoice_rows=ROWS, received_total=100, claim_no=None, approval_text=None)
    return rules.invoice_check(**{**base, **kw})


def test_invoice_with_reference():
    assert inv()["passed"] is True
    assert inv(invoice_rows=[])["passed"] is False                             # not found
    assert inv(stockist_code="STK0002")["passed"] is False                     # billed to someone else (§8.3)
    assert inv(cnf_code="CF-E01")["passed"] is False                           # claimed at the wrong C&F (§5.1)
    assert inv(batch_no="K2300102")["passed"] is False                         # batch not on the invoice
    assert inv(invoice_ref="INV/N01/2403/000001")["passed"] is None            # before the extract: a person


def test_no_invoice_reference_needs_all_three():
    no_ref = dict(invoice_ref=None, invoice_rows=[])
    assert inv(**no_ref, received_total=0, claim_no="CLM-2607-00001", approval_text="Approved CLM-2607-00001")["passed"] is False
    assert inv(**no_ref)["passed"] is None                                     # email: no claim number yet
    assert inv(**no_ref, claim_no="CLM-2607-00001", approval_text="Approved.")["passed"] is None
    assert inv(**no_ref, claim_no="CLM-2607-00001", approval_text="Approved CLM-2607-00002")["passed"] is None
    assert inv(**no_ref, claim_no="CLM-2607-00001", approval_text="Approved: clm-2607-00001, AM North")["passed"] is True


# ---------- §5.5 quantity ----------
def test_quantity_limit_includes_earlier_claims():
    assert rules.quantity_check(60, 100, 40)["passed"] is True                 # exactly at the limit
    assert rules.quantity_check(61, 100, 40)["passed"] is False
    assert rules.quantity_check(59, 100, 40)["passed"] is True
    assert rules.quantity_check(None, 100, 0)["passed"] is None


# ---------- §5.6 earlier claim ----------
def test_earlier_claim():
    assert rules.earlier_claim_check([])["passed"] is True
    assert rules.earlier_claim_check([ev(claim_no="C1", status="Rejected", qty_claimed=5)])["passed"] is True
    assert rules.earlier_claim_check([ev(claim_no="C1", status="Credited", qty_claimed=5)])["passed"] is False
    assert rules.earlier_claim_check([ev(claim_no="C1", status="Pending", qty_claimed=5)])["passed"] is False


# ---------- data limits and units ----------
def test_batch_predates_data():
    assert rules.batch_predates_data("J2300001") is True    # Sep 2023
    assert rules.batch_predates_data("K2300101") is False   # Oct 2023: in the batch master
    assert rules.batch_predates_data("L2200185") is True
    assert rules.batch_predates_data("K23O0830") is False   # malformed: not found, not old


def test_to_packs():
    assert rules.to_packs(43, "boxes", 10, "Strip of 10") == 430
    assert rules.to_packs(43, "boxes", None, "Strip of 10") is None    # strips per box unknown: a person
    assert rules.to_packs(241, "strips", None, "Strip of 6") == 241
    assert rules.to_packs(142, "null", None, "Strip of 6") == 142
    assert rules.to_packs(60, "tablets", None, "Strip of 6") == 10
    assert rules.to_packs(61, "tablets", None, "Strip of 6") is None


def test_decide_straight_through_only_if_all_pass():
    ok = {"rule": "r", "clause": "§", "passed": True, "detail": ""}
    assert rules.decide([ok, ok])["recommendation"].startswith("Straight through")
    assert rules.decide([ok, {**ok, "passed": None}])["recommendation"] == "Needs a person"
    assert rules.decide([ok, {**ok, "passed": False}])["recommendation"] == "Needs a person"
    assert rules.decide([])["recommendation"] == "Needs a person"
