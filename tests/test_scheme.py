"""The scheme_evidence lane: each threshold at, below and above its limit, then the lane against the analysis appendix
(analysis/p1_sku_december.py: 6 SKUs meet the drop rule, 183 warning lines across 108 stockists)."""
from datetime import date

from fastapi.testclient import TestClient

import config as C
from agent import rules, scheme
from app import app

client = TestClient(app)


# ---------- thresholds ----------
def test_drop_rule_at_below_above_8_percent():
    assert rules.drop_by_claim_rate(0.08) is True          # at the limit: drop
    assert rules.drop_by_claim_rate(0.0799) is False
    assert rules.drop_by_claim_rate(0.081) is True
    assert rules.drop_by_claim_rate(None) is None          # no December stock to judge


def test_cfa_short_below_90_percent():
    assert rules.cfa_short(90, 100) is False               # at 90%: not short
    assert rules.cfa_short(89, 100) is True
    assert rules.cfa_short(95, 100) is False
    assert rules.cfa_short(0, 100) is True


def test_cover_above_2_5_months_on_the_rounded_estimate():
    assert rules.cover_months(250, 100) == 2.5 and rules.over_cover(2.5) is False   # at the limit: no warning
    assert rules.over_cover(rules.cover_months(254, 100)) is False                  # 2.54 rounds to 2.5
    assert rules.over_cover(rules.cover_months(256, 100)) is True                   # 2.56 rounds to 2.6
    assert rules.over_cover(rules.cover_months(200, 100)) is False
    assert rules.cover_months(300, 0) is None and rules.over_cover(None) is False   # no normal month: no estimate


def test_usable_in_december_needs_60_percent_shelf_life():
    opens = date.fromisoformat(C.DEC_WINDOW_OPENS)
    from datetime import timedelta
    at = opens + timedelta(days=round(0.60 * 24 * 30.44) + 1)
    assert rules.usable_in_december(at, 24) is True
    assert rules.usable_in_december(opens + timedelta(days=round(0.59 * 24 * 30.44)), 24) is False
    assert rules.usable_in_december(opens + timedelta(days=24 * 30), 24) is True


def test_proposed_call_order_expiry_then_supply():
    assert rules.proposed_call(0.08, 6, []) == "Drop"                      # drop wins even with full supply
    assert rules.proposed_call(0.05, 0, ["CF-E01"]).startswith("Keep only if stock is allocated")
    assert rules.proposed_call(0.05, 5, ["CF-N02"]) == "Keep; allocate to N02 first; 2.5-month check"
    assert rules.proposed_call(0.05, 6, []) == "Keep, with 2.5-month check"
    assert rules.proposed_call(None, 6, []) == "Keep, with 2.5-month check"  # no December data: not dropped


def test_base_months_skip_quarter_ends():
    import pandas as pd
    assert [str(m) for m in scheme.base_months(pd.Period("2025-12", "M"))] == ["2025-11", "2025-10", "2025-08"]


# ---------- the lane against the appendix ----------
def test_drop_list_matches_the_appendix():
    res = scheme.results()
    skus = [r for r in res if r["kind"] == "scheme sku"]
    assert len(skus) == 15
    assert [r["sku_code"] for r in skus if r["call"] == "Drop"] == \
        ["PFL1103", "PFL1303", "PFL1101", "PFL1105", "PFL1301", "PFL1002"]   # highest December claim rate first
    top = skus[0]
    assert top["claim_rates_%"]["Dec"] == 14.0 and top["checks"][0]["passed"] is False


def test_lucknow_short_on_13_of_15_skus():
    sup = scheme.cfa_supply()
    assert int(sup[sup.cnf_code == "CF-N02"].short.sum()) == 13


def test_warning_list_183_lines_108_stockists_with_sales_rows():
    w = scheme.results()[-1]
    assert w["kind"] == "stockist warning" and len(w["evidence"]) == 183
    assert len({e["values"]["stockist_code"] for e in w["evidence"]}) == 108
    assert all(e["file"] == "primary_sales.csv" and e["row"] and e["values"]["months_of_cover_est"] > 2.5
               for e in w["evidence"])


def test_one_stockist_or_one_sku():
    sku = scheme.results(sku_code="PFL1401")
    assert sku[0]["call"] == "Keep, with 2.5-month check" and sku[0]["recommendation"] == "Proposed: keep"
    assert sku[1]["recommendation"].startswith("No stockist of this SKU ordered more than 2.5 months")  # 0 of 77


def test_unknown_inputs_are_named():
    assert scheme.results(sku_code="PFL1500")[0]["recommendation"] == "Not on the scheme list"
    assert scheme.results(stockist_code="STK9999")[0]["recommendation"] == "Not found"


def test_scheme_api_needs_no_model(monkeypatch):
    import agent.graph as g
    monkeypatch.setattr(g, "get_llm", lambda: (_ for _ in ()).throw(ValueError("no key")))
    body = client.post("/api/scheme", json={"sku_code": "PFL1103"}).json()
    assert body["results"][0]["call"] == "Drop" and body["model_calls"] == 0
    assert body["summary"].startswith(
        "Proposal for PFL1103 (Methylcobalamin 1500 mcg tablets): drop from the Dec 2026 (FY27 Q3) scheme. Why: 14%")
    assert "Who decides: the National Sales Manager" in body["summary"]


def test_headline_says_what_to_do():
    assert scheme.sku_result("PFL1103")["recommendation"] == "Proposed: drop from the Dec 2026 (FY27 Q3) scheme"
    assert scheme.sku_result("PFL1004")["recommendation"] == "Proposed: keep, sending stock first to N02, W01; confirm 2 stockists' stock first"
    assert scheme.sku_result("PFL1001")["recommendation"] == "Proposed: keep only if stock is allocated; confirm 9 stockists' stock first"
    drop = scheme.sku_result("PFL1103")["reasons"]
    assert drop[1].startswith("If the National Sales Manager keeps it anyway: send stock first to the C&Fs that were short")


def test_labels_name_month_year_and_fiscal_quarter():
    assert scheme.label("QS-FY25Q3") == "Dec 2024 (FY25 Q3)"   # FY runs April to March
    assert scheme.label("QS-FY25Q4") == "Mar 2025 (FY25 Q4)"
    assert scheme.label("QS-FY27Q2") == "Sep 2026 (FY27 Q2)"


def test_december_rate_says_which_december_counts():
    d = scheme.sku_result("PFL1103")["checks"][0]["detail"]
    assert scheme.sku_result("PFL1103")["reasons"][0].startswith("Why: 14% of the packs stockists bought on the Dec 2024")
    assert d.startswith("14% of the packs stockists bought on the Dec 2024 (FY25 Q3) scheme")
    assert "Dec 2025 (FY26 Q3) stock has not reached its near-expiry window yet" in d


def test_supply_shows_the_real_share_not_just_under_90():
    r = scheme.sku_result("PFL1103")
    assert r["checks"][1]["detail"].endswith("N01 supplied 0% of paid orders, N02 0%, S01 33%, S02 0%.")
    assert "(N01 supplied 0% of paid orders, N02 0%, S01 33%, S02 0%)" in r["reasons"][1]


def test_drop_says_why_not_only_at_the_cfas_that_could_supply():
    r = scheme.sku_result("PFL1103")["reasons"][2]
    assert r.startswith("Why not keep it only at E01 and W01, which supplied 100% of paid Sep 2026 (FY27 Q2) orders")
    assert "E01 17.9%, W01 11.7%, also over the 8% limit" in r
    r = scheme.sku_result("PFL1303")["reasons"][2]
    assert "W01 is under the 8% limit" in r and "the policy has no C&F-level scheme" in r and "not an option today" in r
    assert scheme.sku_result("PFL1002")["reasons"][2].startswith("Why not keep it at some C&Fs only: every C&F was short")


def test_cnf_split_adds_up_to_the_sku_rate():
    by = scheme.dec_rate_by_cnf()
    by = by[by.sku_code == "PFL1103"]
    assert round(100 * by.claimed_pro_rata.sum() / by.scheme_packs.sum(), 1) == 14.0


def test_check_list_is_about_the_coming_december_orders():
    w = scheme.results(sku_code="PFL1103")[-1]
    assert w["recommendation"] == "Confirm stock first with 8 stockists before accepting Dec 2026 (FY27 Q3) scheme orders"
    assert w["reasons"][0] == "Needed only if PFL1103 stays on the Dec 2026 (FY27 Q3) scheme: the proposal is to drop it."
    w = scheme.results(sku_code="PFL1004")[-1]
    assert w["reasons"][0].startswith("Why these stockists: last December, on the Dec 2025 (FY26 Q3) scheme")
    assert w["reasons"][1].startswith("What to do: §4.5 says the scheme must not be offered")
    assert "it does not get the scheme on that SKU" in w["reasons"][1]


# ---------- the stockist question: can this stockist take the scheme? ----------
def test_minimum_order_is_1_5x_rounded_up():
    assert rules.min_scheme_order(100) == 150       # exactly 1.5x
    assert rules.min_scheme_order(100.1) == 151     # rounded up, never down
    assert rules.min_scheme_order(0) == 0           # no purchase in the base months


def test_stockist_call_order():
    assert rules.stockist_call("Drop", 9.0, True).startswith("Not offered")            # a dropped SKU wins
    assert rules.stockist_call("Keep, with 2.5-month check", None, False).startswith("No purchase history")
    assert rules.stockist_call("Keep, with 2.5-month check", 2.6, True).startswith("Confirm stock closely")
    assert rules.stockist_call("Keep, with 2.5-month check", 2.5, True).startswith("Can take")   # at the limit
    assert rules.stockist_call("Keep, with 2.5-month check", None, True).startswith("Can take")  # no Dec order


def test_stockist_and_dropped_sku_it_never_bought():
    r = scheme.results(sku_code="PFL1103", stockist_code="stk0151")
    assert len(r) == 1 and r[0]["kind"] == "stockist sku"
    assert r[0]["recommendation"] == "Not offered: the SKU is proposed for drop"
    assert r[0]["checks"][0]["passed"] is False
    assert r[0]["checks"][1]["detail"] == "STK0151 has never bought PFL1103: nothing to estimate from."


def test_stockist_over_ordered_last_december():
    r = scheme.results(sku_code="PFL1001", stockist_code="STK0151")[0]
    assert r["recommendation"] == "Confirm stock closely before accepting: over-ordered last December"
    assert r["checks"][1]["passed"] is False and "1,211 paid packs = 9 months" in r["checks"][1]["detail"]
    assert r["min_order"] == 710
    assert any(e["file"] == "primary_sales.csv" and e["row"] for e in r["evidence"])


def test_stockist_within_the_limit_can_take_it():
    r = scheme.results(sku_code="PFL1401", stockist_code="STK0025")[0]
    assert r["recommendation"] == "Can take the scheme after the usual stock confirmation"
    assert r["checks"][1]["passed"] is True and r["min_order"] == 1228


def test_stockist_without_sku_covers_all_15():
    r = scheme.results(stockist_code="STK0151")
    per = [c for c in r if c.get("sku_code")]
    never = r[-1]["never_bought"]
    assert len(per) + len(never) == 15 and len(never) == 5
    assert [c["recommendation"].split(":")[0] for c in per[:5]] == ["Confirm stock closely before accepting"] * 5


def test_stockist_summary_names_the_stockist(monkeypatch):
    body = client.post("/api/scheme", json={"sku_code": "PFL1103", "stockist_code": "STK0151"}).json()
    assert body["summary"].startswith("STK0151 (Om Pharma Distributors, Varanasi, CF-N02) on the Dec 2026 (FY27 Q3) "
                                      "scheme, PFL1103 (Methylcobalamin 1500 mcg tablets): Not offered")
