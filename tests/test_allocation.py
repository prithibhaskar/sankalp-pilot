"""The allocation_check lane: each threshold at, below and above its limit, then the lane against the analysis
(analysis/p2_allocation.py and findings Round 3: ₹4.96 cr above 2 months, Kolkata ₹2.41 cr; 100 of 504 SKU-dates)."""
from datetime import date, timedelta

from fastapi.testclient import TestClient

import config as C
from agent import allocation as A
from agent import rules
from app import app

client = TestClient(app)


# ---------- thresholds ----------
def test_share_call_tolerance_half_a_point():
    assert rules.share_call(20.0, 19.5) == "Raise"      # at 0.5 points: change it
    assert rules.share_call(20.0, 19.6) == "Keep"       # under 0.5 points: leave it
    assert rules.share_call(13.3, 15.2) == "Lower"


def test_excess_above_two_months():
    assert rules.excess_over_cover(200, 100) == 0       # exactly 2 months: nothing to return
    assert rules.excess_over_cover(199, 100) == 0
    assert rules.excess_over_cover(250, 100) == 50
    assert rules.excess_over_cover(500, 0) == 0         # no outward: cover cannot be measured


def test_returnable_batch_keeps_60_percent_after_14_days():
    on, life = date(2026, 9, 30), 24
    need = 0.60 * life * 30.44                          # days of shelf life that must remain
    assert rules.returnable_batch(on + timedelta(days=C.RETURN_DAYS + int(need) + 1), on, life) is True
    assert rules.returnable_batch(on + timedelta(days=C.RETURN_DAYS + int(need) - 1), on, life) is False
    assert rules.returnable_batch(on + timedelta(days=int(need) + 1), on, life) is False   # the 14 days count


def test_return_call_order():
    assert rules.return_call(0, 0, ["CF-N02"]) == "Within 2 months' cover"
    assert rules.return_call(100, 0, ["CF-N02"]).startswith("Cannot return")
    assert rules.return_call(100, 50, ["CF-N02"]) == "Request a return to the CDC"
    assert rules.return_call(100, 50, []).startswith("Above 2 months, no C&F out of stock")


# ---------- the lane against the analysis ----------
def test_order_shares_match_the_head_of_supply_chain_table():
    t = A.shares()
    assert t["orders_%"].to_dict() == {"CF-E01": 13.3, "CF-N01": 18.2, "CF-N02": 20.8, "CF-S01": 17.7,
                                       "CF-S02": 15.0, "CF-W01": 15.0}
    assert t.loc["CF-E01", "avg_stock_%"] == 27.4 and t.loc["CF-N02", "avg_stock_%"] == 4.3


def test_excess_above_two_months_on_30_sep_2026():
    rt = A.returns()
    by = (rt.groupby("cnf_code").excess_value.sum() / 1e7).round(2).to_dict()
    assert round(rt.excess_value.sum() / 1e7, 2) == 4.96
    assert by["CF-E01"] == 2.41 and "CF-N02" not in by     # Kolkata ₹2.41 cr, Lucknow nil


def test_short_and_long_100_of_504():
    sl = A.short_and_long()
    assert sl[["snapshot_date", "sku_code"]].drop_duplicates().shape[0] == 100
    assert ((sl.cnf_code_short == "CF-N02") & (sl.cnf_code_long == "CF-E01")).sum() == 95


def test_returned_packs_never_exceed_the_excess_and_keep_shelf_life():
    rt = A.returns()
    assert (rt.returnable <= rt.excess).all()
    req = rt[rt.call == "Request a return to the CDC"]
    assert len(req) and all(r.short_cnfs for r in req.itertuples())
    assert all(sum(b[2] for b in r.batches) == r.returnable for r in rt.itertuples())


# ---------- cards ----------
def test_lucknow_raise_share_and_out_of_stock_card():
    res = A.results(cnf_code="cf-n02")
    assert res[0]["recommendation"] == "Raise the share to 20.8% from about 18.6%"
    short = next(r for r in res if r["kind"] == "allocation short")
    assert short["recommendation"].startswith("Out of 23 SKUs on 30 Sep 2026")
    assert res[-1]["recommendation"] == "No return to the CDC needed on this stock"


def test_kolkata_lower_share_and_return_request():
    res = A.results(cnf_code="CF-E01", sku_code="PFL1004")
    assert res[0]["share_call"] == "Lower"
    ev = res[-1]["evidence"][0]["values"]
    assert ev["what_to_do"] == "Request a return to the CDC" and "CF-N02 Lucknow" in ev["out_of_stock_at"]
    assert ev["batches_to_return"].startswith("G2600471")     # freshest batch first


def test_unknown_cnf_is_named():
    assert A.results(cnf_code="CF-X99")[0]["recommendation"] == "Not found"


def test_allocation_api_needs_no_model(monkeypatch):
    import agent.graph as g
    monkeypatch.setattr(g, "get_llm", lambda: (_ for _ in ()).throw(ValueError("no key")))
    body = client.post("/api/allocation", json={}).json()
    assert body["model_calls"] == 0 and len([r for r in body["results"] if r["kind"] == "allocation share"]) == 6
    assert body["summary"].startswith("Allocation shares across all SKUs, H1 FY27: raise CF-N02 Lucknow")
