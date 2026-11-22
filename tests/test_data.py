"""Lookups read the cleaned extracts and always say where a value came from."""
from agent import data


def test_normalise_codes():
    assert data.norm_invoice("inv-s02-2510-053444") == "INV/S02/2510/053444"
    assert data.norm_invoice("INV/S02/2510/053444") == "INV/S02/2510/053444"
    assert data.norm_batch(" k2300101 ") == "K2300101"


def test_batch_found_or_not_found():
    assert data.batch("K2300101")["values"]["sku_code"] == "PFL1001"
    assert data.batch("ZZ999") is None


def test_near_match_is_suggested_not_used():
    assert data.batch("K23O0830") is None
    assert data.near_batches("K23O0830") == ["K2300830"]


def test_received_counts_paid_and_free_with_rows():
    r = data.received("STK0025", "F2440122")
    assert r["total"] == r["paid"] + r["free"] == 2457
    assert all(x["file"] == "primary_sales.csv" and x["row"] for x in r["rows"])


def test_claims_and_register():
    assert [c["values"]["claim_no"] for c in data.claims_for("STK0025", "F2440122")] == ["CLM-2603-01616", "CLM-2605-04488"]
    assert data.claim("clm-2607-02627")["values"]["stockist_code"] == "STK0143"
    assert data.claim("CLM-2609-99999") is None
