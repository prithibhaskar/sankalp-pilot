"""The expiry_watch lane: each threshold at, below and above its limit, then the lane against the analysis
(analysis/p4_p6_fefo_rsl.py and the F4 sizing: Kolkata 72–91% shipped out of FEFO order Apr–Sep 2026; ₹27.02 lakh of
Kolkata stock expiring by Jun 2027; short-dated dispatch 7.6–10.7% in FY25, 2.4% in Q2 FY27)."""
from datetime import date, timedelta

from fastapi.testclient import TestClient

import config as C
from agent import expiry as E
from agent import rules
from app import app

client = TestClient(app)
ON, LIFE = date(2026, 9, 30), 24
DAYS = LIFE * 30.44


def at(share: float, extra: int = 0) -> date:
    return ON + timedelta(days=int(share * DAYS) + extra)


# ---------- thresholds ----------
def test_batch_status_bands():
    assert rules.batch_status(at(0.71, 1), ON, LIFE) is None                 # above 70%: not watched
    assert rules.batch_status(at(0.70, -1), ON, LIFE) == "Pick first"       # at 70% or just under
    assert rules.batch_status(at(0.60, 1), ON, LIFE) == "Pick first"        # just above 60%
    assert rules.batch_status(at(0.60, -1), ON, LIFE) == "Short-dated"      # just under 60%
    assert rules.batch_status(ON + timedelta(days=60), ON, LIFE) == "Short-dated"   # 60 days: not yet blocked
    assert rules.batch_status(ON + timedelta(days=59), ON, LIFE) == "Blocked"       # under 60 days


def test_fefo_rule():
    assert rules.fefo_broken(0) is False
    assert rules.fefo_broken(1) is True


# ---------- the lane against the analysis ----------
def test_fefo_shipments_match_the_analysis():
    f = E.fefo_shipments()
    kol = f.loc["2026-04":"2026-09", "CF-E01"].tolist()
    assert kol == [90.5, 72.0, 84.2, 91.0, 81.4, 80.9]
    assert f.loc["2026-04":"2026-09"].drop(columns="CF-E01").max().max() <= 56.3   # the others' noise level


def test_only_kolkata_still_holds_its_oldest_batches():
    o = E.oldest_still_on_hand()
    by = o.groupby("cnf_code").still.sum().to_dict()
    assert by["CF-E01"] == 23 and sum(v for k, v in by.items() if k != "CF-E01") == 0


def test_kolkata_stock_expiring_by_june_2027():
    b = E.batches()
    k = b[(b.cnf_code == "CF-E01") & (b.expiry_date <= "2027-06-30")]
    assert round(k.value.sum() / 1e5, 2) == 27.02
    assert b.write_off_qty.sum() == 0          # F4: nothing reaches the 60-day block if picked first


def test_short_dated_dispatch_by_quarter():
    s = E.short_dispatch_share()
    assert s["2025Q1"] == 7.62 and s["2025Q2"] == 10.68 and s.iloc[-1] == 2.40


# ---------- cards ----------
def test_kolkata_cards():
    res = E.results(cnf_code="cf-e01", sku_code="PFL1205")
    assert res[0]["recommendation"] == "FEFO broken: give the C&F an oldest-first pick list in writing"
    pick = next(r for r in res if r["kind"] == "expiry picklist")
    first = pick["evidence"][0]["values"]
    assert first["pick"] == "FIRST" and first["batch_no"] == "E2520531" and first["packs"] == 3705
    row = pick["table"]["rows"][0]
    assert row[0] == "PFL1205" and row[2:6] == ["E2520531", "30 Apr 2027", "3,705", "29%"]
    assert row[7] == "K2520534 (exp Sep 2027), M2520535 (exp Nov 2027)"


def test_pick_table_has_one_row_per_sku_most_urgent_first():
    pick = next(r for r in E.results(cnf_code="CF-E01") if r["kind"] == "expiry picklist")
    rows = pick["table"]["rows"]
    assert len(rows) == 29 and len({r[0] for r in rows}) == 29
    left = [int(r[5].rstrip("%")) for r in rows]
    assert left == sorted(left)


def test_gurugram_fefo_holding():
    res = E.results(cnf_code="CF-N01")
    assert res[0]["recommendation"] == "FEFO holding"
    assert not any(r["kind"] == "expiry picklist" for r in res)


def test_watch_rows_say_what_to_do_and_point_at_rows():
    w = next(r for r in E.results() if r["kind"] == "expiry watch")
    assert w["batches"] == 118
    assert all(e["file"] == "snapshot_by_batch.csv" and e["row"] and e["values"]["what_to_do"] for e in w["evidence"])


def test_annapurna_short_dated_dispatch_is_caught():
    d = E.dispatches()
    r = d[(d.invoice_no == "INV/E01/2606/076199") & (d.batch_no == "E2540483")].iloc[0]
    assert r.short and round(100 * r.rsl) == 43


def test_expiry_api_needs_no_model(monkeypatch):
    import agent.graph as g
    monkeypatch.setattr(g, "get_llm", lambda: (_ for _ in ()).throw(ValueError("no key")))
    body = client.post("/api/expiry", json={}).json()
    assert body["model_calls"] == 0
    assert body["summary"].startswith("FEFO broken at CF-E01 Kolkata")


def test_watch_and_dispatch_cards_have_readable_tables():
    res = E.results(cnf_code="CF-E01")
    w = next(r for r in res if r["kind"] == "expiry watch")
    d = next(r for r in res if r["kind"] == "expiry dispatch")
    assert len(w["table"]["rows"]) == w["batches"] == 80
    assert w["table"]["rows"][0][9] in ("Blocked: do not pick", "Flag any dispatch (§7.1)")   # most urgent first
    assert len(d["table"]["rows"]) == len(d["evidence"]) and d["table"]["headers"][3] == "Stockist"


def test_watch_return_call():
    assert rules.watch_return_call("Short-dated", 0, False, ["CF-N02"]) == "Cannot return: under 60% already"
    assert rules.watch_return_call("Pick first", 0, True, ["CF-N02"]) == "-"                 # sells in time
    assert rules.watch_return_call("Pick first", 100, False, ["CF-N02"]).startswith("Too late to return")
    assert rules.watch_return_call("Pick first", 100, True, ["CF-N02"]) == "Check a return to the CDC"
    assert rules.watch_return_call("Pick first", 100, True, []).startswith("Check other stockists first")


def test_last_return_date_keeps_60_percent_on_arrival():
    last = rules.last_return_date(date(2028, 6, 30), 24)
    assert rules.returnable_batch(date(2028, 6, 30), last, 24) is True
    assert rules.returnable_batch(date(2028, 6, 30), last + timedelta(days=1), 24) is False   # a day later: too late


def test_watch_table_has_return_column_and_estimate_labels():
    w = next(r for r in E.results() if r["kind"] == "expiry watch")
    h = w["table"]["headers"]
    assert h[-3] == "Packs likely to turn short-dated (estimate at current outward)"
    assert h[-2] == "Packs likely unsold at 60-day block (estimate at current outward)" and h[-1] == "Return to the CDC"
    col = [row[-1] for row in w["table"]["rows"]]
    assert sum(c.startswith("Check a return to the CDC") for c in col) == 8
    assert sum(c.startswith("Check other stockists first") for c in col) == 25
    assert all("send by" in c for c in col if c.startswith("Check a return"))
