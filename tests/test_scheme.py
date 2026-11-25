"""The scheme_evidence lane: each threshold at, below and above its limit, then the lane against the analysis
(analysis/p1_sku_december.py: the same 6 SKUs reach 8% on Dec 2024 stock; 183 warning lines across 108 stockists).
Every SKU stays on with checks; the claim rate flags a review, it never drops an SKU."""
from datetime import date

import pandas as pd

from fastapi.testclient import TestClient

import config as C
from agent import rules, scheme
from app import app

client = TestClient(app)


# ---------- thresholds ----------
def test_review_rule_at_below_above_8_percent():
    assert rules.review_by_claim_rate(0.08) is True        # at the limit: review
    assert rules.review_by_claim_rate(0.0799) is False
    assert rules.review_by_claim_rate(0.081) is True
    assert rules.review_by_claim_rate(None) is None        # no December stock to judge


def test_review_pattern_december_or_every_quarter_end():
    assert rules.review_pattern(0.07, [0.02]) is None                          # under 8%: no review
    assert rules.review_pattern(0.14, [0.072, 0.082, 0.07]) == "december"     # 14% >= 1.5 x 8.2%: stands out
    assert rules.review_pattern(0.12, [0.08]) == "december"                   # exactly 1.5x: stands out
    assert rules.review_pattern(0.1199, [0.08]) == "every quarter-end"        # just under 1.5x
    assert rules.review_pattern(0.10, [0.081]) == "every quarter-end"         # another 8%+ and Dec under 1.5x
    assert rules.review_pattern(0.10, [0.079]) == "december"                  # no other quarter-end reaches 8%
    assert rules.review_pattern(0.10, []) == "no comparison"


def test_fresh_batches_need_12_months_and_60_percent():
    from datetime import timedelta
    opens = date.fromisoformat(C.DEC_WINDOW_OPENS)
    assert rules.fresh_for_december(opens + timedelta(days=round(12 * 30.44) + 1), 18) is True
    assert rules.fresh_for_december(opens + timedelta(days=round(12 * 30.44) - 1), 18) is False   # under 12 months
    assert rules.fresh_for_december(opens + timedelta(days=round(13 * 30.44)), 24) is False        # 54%: under §7.1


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


def test_proposed_call_is_always_keep_with_checks():
    assert rules.proposed_call(0, ["CF-E01"]).startswith("Keep only if stock is allocated")
    assert rules.proposed_call(5, ["CF-N02"]) == "Keep; allocate to N02 first; 2.5-month check"
    assert rules.proposed_call(6, []) == "Keep, with 2.5-month check"


def test_base_months_skip_quarter_ends():
    import pandas as pd
    assert [str(m) for m in scheme.base_months(pd.Period("2025-12", "M"))] == ["2025-11", "2025-10", "2025-08"]


# ---------- the lane against the appendix ----------
def test_review_list_matches_the_appendix_and_nothing_is_dropped():
    res = scheme.results()
    skus = [r for r in res if r["kind"] == "scheme sku"]
    assert len(skus) == 15 and all(r["call"].startswith("Keep") for r in skus)
    assert [r["sku_code"] for r in skus if r["review"]] == \
        ["PFL1103", "PFL1303", "PFL1101", "PFL1105", "PFL1301", "PFL1002"]   # highest December claim rate first
    assert [r["sku_code"] for r in skus if r["review"] == "december"] == ["PFL1103", "PFL1301"]
    top = skus[0]
    assert top["claim_rates_%"]["Dec 2024 (FY25 Q3)"] == 14.0 and top["checks"][0]["passed"] is False


def test_rates_per_scheme_with_window_status():
    rows = {r[0]: r for r in scheme.sku_result("PFL1103")["table"]["rows"]}
    assert rows["Mar 2025 (FY25 Q4)"][5:] == ["7%", "Closed: final"]
    assert rows["Jun 2025 (FY26 Q1)"][5:] == ["6.4%", "To date: closes 29 Nov 2026"]
    assert rows["Dec 2025 (FY26 Q3)"][6] == "Not yet in its near-expiry window"
    assert rows["Jun 2024 (FY25 Q1)"][5] == "7.2%"          # Jun 2024 and Jun 2025 kept apart, not pooled


def test_lucknow_short_on_13_of_15_skus():
    sup = scheme.cfa_supply()
    assert int(sup[sup.cnf_code == "CF-N02"].short.sum()) == 13


def test_unknown_inputs_are_named():
    assert scheme.results(sku_code="PFL1500")[0]["recommendation"] == "Not on the scheme list"
    assert scheme.results(stockist_code="STK9999")[0]["recommendation"] == "Not found"


def test_scheme_api_needs_no_model(monkeypatch):
    import agent.graph as g
    monkeypatch.setattr(g, "get_llm", lambda: (_ for _ in ()).throw(ValueError("no key")))
    body = client.post("/api/scheme", json={"sku_code": "PFL1103"}).json()
    assert body["results"][0]["review"] == "december" and body["model_calls"] == 0
    assert body["summary"].startswith(
        "Proposal for PFL1103 (Methylcobalamin 1500 mcg tablets): keep with checks; review: Dec 2024 scheme stock "
        "came back at 14%, against at most 8.2% on other quarter-ends.")
    assert "Who decides: the National Sales Manager" in body["summary"]


def test_headline_says_what_to_do():
    assert scheme.sku_result("PFL1103")["recommendation"] == ("Proposed: keep with checks; review: Dec 2024 scheme stock "
                                                              "came back at 14%, against at most 8.2% on other quarter-ends")
    assert scheme.sku_result("PFL1101")["recommendation"].startswith("Proposed: keep with checks; review its scheme for "
                                                                     "every quarter-end")
    assert scheme.sku_result("PFL1004")["recommendation"] == "Proposed: keep, sending stock first to N02, W01"
    assert scheme.sku_result("PFL1001")["recommendation"] == "Proposed: keep only if stock is allocated; cap 8 stockists' orders"
    r = scheme.sku_result("PFL1103")["reasons"]
    assert r[-1].startswith("To do: fill Dec 2026 scheme orders only from batches with at least 12 months' shelf life")
    assert "send stock first to the C&Fs that were short" in r[-1]
    assert any(x.startswith("If the National Sales Manager wants to be cautious") for x in r)
    assert any(x.startswith("Re-check when Dec 2025 (FY26 Q3) scheme stock reaches its near-expiry window, from 30 Nov 2026")
               for x in r)
    assert not any(x.startswith("If the National") for x in scheme.sku_result("PFL1101")["reasons"])


def test_labels_name_month_year_and_fiscal_quarter():
    assert scheme.label("QS-FY25Q3") == "Dec 2024 (FY25 Q3)"   # FY runs April to March
    assert scheme.label("QS-FY25Q4") == "Mar 2025 (FY25 Q4)"
    assert scheme.label("QS-FY27Q2") == "Sep 2026 (FY27 Q2)"


def test_december_rate_says_which_december_counts():
    d = scheme.sku_result("PFL1103")["checks"][0]["detail"]
    assert scheme.sku_result("PFL1103")["reasons"][0].startswith("Claim rate: 14% of the packs stockists bought on the Dec 2024")
    assert "Jun 2024 7.2%, Sep 2024 8.2%, Mar 2025 7%" in scheme.sku_result("PFL1103")["reasons"][0]
    assert d.startswith("14% of the packs stockists bought on the Dec 2024 (FY25 Q3) scheme")
    assert "Dec 2025 (FY26 Q3) stock has not reached its near-expiry window yet" in d


def test_supply_shows_the_real_share_not_just_under_90():
    r = scheme.sku_result("PFL1103")
    assert r["checks"][1]["detail"].endswith("N01 supplied 0% of paid orders, N02 0%, S01 33%, S02 0%.")
    assert "(N01 supplied 0% of paid orders, N02 0%, S01 33%, S02 0%)" in r["reasons"][-1]


def test_incomplete_december_rate_says_to_date():
    r = scheme.sku_result("PFL1301")
    assert r["review"] == "december" and "10% to date (last claim window closes 29 Oct 2026)" in r["reasons"][0]
    assert "The Dec 2024 rate is to date and will rise" in " ".join(r["reasons"])


def test_no_fresh_stock_says_new_batches_are_needed():
    r = scheme.sku_result("PFL1103")["reasons"]
    assert "0 have 12 months left, so the scheme needs new batches from the CDC" in r[-2]
    assert not any(x.startswith("Fresh stock") for x in scheme.sku_result("PFL1401")["reasons"])


def test_cnf_split_adds_up_to_the_sku_rate():
    by = scheme.dec_rate_by_cnf()
    by = by[by.sku_code == "PFL1103"]
    assert round(100 * by.claimed_pro_rata.sum() / by.scheme_packs.sum(), 1) == 14.0


def test_minimum_order_is_1_5x_rounded_up():
    assert rules.min_scheme_order(100) == 150       # exactly 1.5x
    assert rules.min_scheme_order(100.1) == 151     # rounded up, never down
    assert rules.min_scheme_order(0) == 0           # no purchase in the base months


def test_review_gives_the_evidence_itself_and_always_names_a_cause():
    r = scheme.sku_result("PFL1103")
    assert not any("Look at" in x or "Neither" in x for x in r["reasons"])
    line = next(x for x in r["reasons"] if x.startswith("Against Mar 2025"))
    assert "Dec 2024 stock had 0.8 months less shelf life left (11.4 against 12.2) and came back at 14% against 7%" in line
    assert "Against Sep 2024, with about the same shelf life left (11.5 months against 11.4), Dec 2024 was loaded at 2x" in line
    assert line.endswith("Levers: the 2.5-month stock check (§4.5) and the 12-month freshness rule, together.")
    assert next(x for x in r["reasons"] if x.startswith("Where")).startswith(
        "Where: by C&F, Dec 2024 scheme stock came back at E01 17.9%, N01 16.7%")
    assert r["table"]["headers"][2:4] == ["Order vs normal month (median stockist)",
                                          "Shelf life left at invoice (months, of 18)"]


def test_cause_for_every_flagged_sku():
    causes = {r["sku_code"]: r["cause"] for r in scheme.results() if r["kind"] == "scheme sku" and r["review"]}
    assert causes == {"PFL1103": "both", "PFL1301": "loading", "PFL1303": "shelf life", "PFL1101": "shelf life",
                      "PFL1105": "where it went", "PFL1002": "shelf life"}
    trend = next(x for x in scheme.sku_result("PFL1101")["reasons"] if x.startswith("Across"))
    assert trend.startswith("Across the closed quarter-ends, the rate falls as shelf life left at invoice rises: "
                            "Jun 2024 10.1 months 17.3%, Sep 2024 10.1 months 14%, Dec 2024 11.1 months 10.3%, "
                            "Mar 2025 11.7 months 7.9%.")
    where = next(x for x in scheme.sku_result("PFL1105")["reasons"] if x.startswith("Cause"))
    assert where.startswith("Cause: where the stock went") and "S02 (19.2%)" in where


def test_cause_rule_order():
    assert rules.cause_call(-0.7, None, False, False) == "shelf life"     # trend at the limit wins
    assert rules.cause_call(-0.69, None, True, False) == "shelf life"     # no trend: the pair decides
    assert rules.cause_call(-0.9, 0.8, False, False) == "both"
    assert rules.cause_call(None, 0.7, False, False) == "loading"
    assert rules.cause_call(-0.4, 0.2, True, True) == "both"
    assert rules.cause_call(-0.4, 0.2, False, False) == "where it went"
    assert rules.rank_corr([1, 2], [2, 1]) is None                        # 2 points: no trend
    assert rules.rate_gap(0.12, 0.10) is True and rules.rate_gap(0.1199, 0.10) is False
    assert rules.older_stock(11.5, 12.0) is True and rules.older_stock(11.6, 12.0) is False


def test_loading_thresholds():
    l = scheme.loading()
    v = l[(l.sku_code == "PFL1301") & (l.code == "QS-FY25Q3")].load_median.iloc[0]
    assert v == 2.6 and v >= C.HEAVIER_LOAD_MULTIPLE * 1.1                 # vs Jun 2024's 1.1x: heavier
    assert not (2.0 >= C.HEAVIER_LOAD_MULTIPLE * 1.9)                     # PFL1103: 2.0x vs 1.9x is not heavier


# ---------- the stockist question: decided on the data, never "go and check" ----------
def test_stock_at_window_and_order_ceiling():
    assert rules.stock_at_window(1000, 100, 2.7) == (730, 7.3)
    assert rules.stock_at_window(200, 100, 2.7) == (0.0, 0.0)          # sold through by the window
    assert rules.stock_at_window(500, 0, 2.7) == (0.0, None)           # no normal month: nothing estimated
    assert rules.max_scheme_order(100, 0, 0.2) == 208                  # 250 packs room / 1.2
    assert rules.max_scheme_order(100, 300, 0.2) == 0                  # already over 2.5 months


def test_stockist_call_order():
    assert rules.stockist_call(None, False).startswith("Can take the scheme: it has bought none")
    assert rules.stockist_call(2.6, True).startswith("Not offered on this SKU")
    assert rules.stockist_call(2.5, True).startswith("Can take the scheme: estimated stock within")   # at the limit
    assert rules.stockist_call(None, True).startswith("Can take the scheme: estimated stock within")


def test_no_card_asks_anyone_to_check():
    texts = []
    for res in [scheme.results(), scheme.results(stockist_code="STK0151"),
                scheme.results(sku_code="PFL1001", stockist_code="STK0151")]:
        for r in res:
            texts += [r["recommendation"], r.get("owner", "")] + r.get("reasons", []) + [c["detail"] for c in r["checks"]]
        texts.append(scheme.summary(res))
    assert not any("RSM confirms" in x or "confirm stock" in x.lower() or "confirms the stockist" in x for x in texts)


def test_new_stockist_judged_on_its_latest_scheme_not_a_thin_december_base():
    r = scheme.results(sku_code="PFL1001", stockist_code="STK0151")[0]
    assert r["recommendation"] == "Can take the scheme: estimated stock within 2.5 months when the scheme opens"
    assert r["checks"][1]["passed"] is True
    assert ("Normal month 739 packs (paid, non-scheme: Aug 2026 986, Jul 2026 433, May 2026 798); it received none on "
            "the Sep 2026 (FY27 Q2) scheme (its order of 1,508 paid packs was not supplied)") in r["checks"][1]["detail"]
    assert any("is not used: STK0151 first bought PFL1001 on 14 Nov 2025" in x for x in r["reasons"])
    assert r["min_order"] == 710 and r["max_order"] == 1539          # 2.5 x 739 / 1.2 (10+2)


def test_stockist_list_calls_and_limits():
    w = scheme.results()[-1]
    assert w["recommendation"] == ("Not offered to 5 stockist-SKU lines; 163 lines that over-ordered last December can "
                                   "take it up to a 2.5-month order")
    rows = w["table"]["rows"]
    assert len(rows) == 168 and all(r[5] == "Not offered on this SKU" for r in rows[:5])
    stk0034 = next(r for r in rows if r[0] == "STK0034")
    assert stk0034[3] == "PFL1303" and stk0034[6] == "9.1"
    assert not any(r[0] == "STK0151" and r[3] == "PFL1001" for r in rows)     # thin December base: left out


def test_one_sku_with_no_flagged_stockists():
    w = scheme.results(sku_code="PFL1401")[-1]
    assert w["recommendation"].startswith("Every stockist of this SKU can take the Dec 2026 scheme")
    assert w["reasons"] == []


def test_stockist_within_the_limit_can_take_it():
    r = scheme.results(sku_code="PFL1401", stockist_code="STK0025")[0]
    assert r["recommendation"] == "Can take the scheme: estimated stock within 2.5 months when the scheme opens"
    assert r["min_order"] == 1228 and r["max_order"] == 1846


def test_stockist_without_sku_covers_all_15():
    r = scheme.results(stockist_code="STK0151")
    per = [c for c in r if c.get("sku_code")]
    never = r[-1]["never_bought"]
    assert len(per) + len(never) == 15 and len(never) == 5
    assert all(c["recommendation"].startswith("Can take the scheme") for c in per)


def test_stockist_summary_names_the_stockist():
    body = client.post("/api/scheme", json={"sku_code": "PFL1103", "stockist_code": "STK0151"}).json()
    assert body["summary"].startswith("STK0151 (Om Pharma Distributors, Varanasi, CF-N02) on the Dec 2026 (FY27 Q3) "
                                      "scheme, PFL1103 (Methylcobalamin 1500 mcg tablets): Can take the scheme: it has "
                                      "bought none of this SKU from Pfizer")


def test_scheme_api_returns_json_for_every_view():
    for body in [{}, {"sku_code": "PFL1001"}, {"stockist_code": "STK0151"},
                 {"sku_code": "PFL1001", "stockist_code": "STK0151"}, {"sku_code": "PFL1303", "stockist_code": "STK0034"}]:
        r = client.post("/api/scheme", json=body)
        assert r.status_code == 200, body


def test_open_december_windows_are_named_for_a_recheck():
    """An SKU whose December scheme stock is still in its claim window has a rate to date that can still rise:
    the proposal names it, with the date its window closes."""
    rows = scheme.open_december(["PFL1001", "PFL1103"])
    assert [k for k, _, _ in rows] == ["PFL1001"]          # PFL1103's Dec 2024 window has closed
    k, rate, closes = rows[0]
    assert round(100 * rate, 1) == 6.9 and closes == pd.Timestamp("2026-12-29")
    text = scheme.summary(scheme.results(sku_code="PFL1001"))
    assert "Re-check after the claim windows close" in text and "PFL1001 6.9% to date, closes 29 Dec 2026" in text
    assert "Re-check after the claim windows close" not in scheme.summary(scheme.results(sku_code="PFL1103"))
