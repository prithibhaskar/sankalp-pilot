"""Evidence for the December quarter-end scheme (SC/26/12), per SKU, and the stockist 2.5-month warning list.

Same rules as analysis/p1_sku_december.py (the appendix to the discovery note). Code computes every number; the
thresholds live in config.py and the yes/no rules in agent/rules.py. The National Sales Manager proposes the keep/drop
call and the CFO approves above the 3% cap: this lane only applies the stated rule so the evidence is consistent.

Per Tier A/B SKU it answers three questions:
  1. Does its scheme stock come back as expiry?  claim rate on stock bought on each quarter-end's scheme
  2. Can the C&Fs supply it in December?        share of paid September-scheme orders each C&F supplied
  3. Which stockists are already loaded?        Dec 2025 scheme orders above 2.5 months' estimated cover (§4.5)

Aggregates name the files and filters they come from; the warning list points at raw sales rows (src_row).
"""
from functools import lru_cache

import pandas as pd

import config as C
from agent import data, rules

TIERS = {**{s: "A" for s in C.TIER_A}, **{s: "B" for s in C.TIER_B}}
QUARTER_END = {"1": "Jun", "2": "Sep", "3": "Dec", "4": "Mar"}


def label(code: str) -> str:
    """Scheme code -> month, calendar year and fiscal quarter: QS-FY25Q3 -> 'Dec 2024 (FY25 Q3)'.
    Pfizer's fiscal year runs April to March, so Q1-Q3 fall in the calendar year before the FY's number."""
    fy, q = int(code[5:7]), code[8]
    year = 2000 + fy - (0 if q == "4" else 1)
    return f"{QUARTER_END[q]} {year} (FY{fy} Q{q})"


NEXT = label(C.NEXT_SCHEME)          # Dec 2026 (FY27 Q3)
SEP = label(C.SEP_SCHEME)            # Sep 2026 (FY27 Q2)
DEC_LAST = label(C.DEC_LAST_YEAR)    # Dec 2025 (FY26 Q3)
NEXT_SHORT = NEXT.split(" (")[0]     # Dec 2026


def _month(p) -> str:
    return pd.Period(p, "M").strftime("%b %Y")


def _py(v):
    if isinstance(v, pd.Timestamp):
        return v.date().isoformat()
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return None
    return v.item() if hasattr(v, "item") else v


# ---------- 1. claim rate on scheme stock, by the quarter-end it was bought on ----------
@lru_cache(maxsize=None)
def claim_rates() -> pd.DataFrame:
    """sku_code x quarter-end: scheme packs received, near-expiry/expired packs claimed on them (pro rata), rate.
    Only stockist-batch pairs whose near-expiry window had opened by the extract end."""
    ps, ec, bm = data.table("primary_sales"), data.table("expiry_claims"), data.table("batch_master")
    r = ps[ps.batch_no.notna() & ps.sku_code.isin(TIERS)].copy()
    r["qe"] = r.scheme_code.str.extract(r"QS-FY\d\dQ(\d)")[0].map(QUARTER_END)
    r["packs"] = r.invoiced_qty + r.free_qty
    r["code"] = r.scheme_code.str[:9]
    recv = r.groupby(["stockist_code", "batch_no"]).packs.sum().rename("received")
    sq = (r[r.qe.notna()].groupby(["stockist_code", "batch_no", "sku_code", "qe"])
          .agg(scheme_packs=("packs", "sum"), codes=("code", lambda c: frozenset(c))).reset_index())
    cl = (ec[ec.claim_type.isin(["Near expiry", "Expired"])].groupby(["stockist_code", "batch_no"]).qty_claimed.sum()
          .rename("claimed"))
    x = sq.join(recv, on=["stockist_code", "batch_no"]).join(cl, on=["stockist_code", "batch_no"]).fillna({"claimed": 0})
    x = x.merge(bm[["batch_no", "expiry_date"]], on="batch_no")
    x = x[x.expiry_date <= C.NE_WINDOW_OPEN_BY]
    x["attributed"] = x.claimed * x.scheme_packs / x.received
    g = x.groupby(["sku_code", "qe"]).agg(pairs=("batch_no", "size"), scheme_packs=("scheme_packs", "sum"),
                                          claimed_pro_rata=("attributed", "sum"),
                                          codes=("codes", lambda c: tuple(sorted(frozenset().union(*c))))).reset_index()
    g["rate"] = g.claimed_pro_rata / g.scheme_packs
    return g


@lru_cache(maxsize=None)
def dec_rate_by_cnf() -> pd.DataFrame:
    """sku_code x cnf_code: the same December claim rate, split by the C&F that supplied the stock (each stockist-batch
    is supplied by one C&F). Answers "why not keep the scheme only where the C&F can supply?"."""
    ps, ec, bm = data.table("primary_sales"), data.table("expiry_claims"), data.table("batch_master")
    r = ps[ps.batch_no.notna() & ps.sku_code.isin(TIERS)].copy()
    r["packs"] = r.invoiced_qty + r.free_qty
    recv = r.groupby(["stockist_code", "batch_no"]).packs.sum().rename("received")
    dec = r[r.scheme_code.str.extract(r"QS-FY\d\dQ(\d)")[0] == "3"]
    sq = dec.groupby(["stockist_code", "batch_no", "sku_code", "cnf_code"]).packs.sum().rename("scheme_packs").reset_index()
    cl = (ec[ec.claim_type.isin(["Near expiry", "Expired"])].groupby(["stockist_code", "batch_no"]).qty_claimed.sum()
          .rename("claimed"))
    x = sq.join(recv, on=["stockist_code", "batch_no"]).join(cl, on=["stockist_code", "batch_no"]).fillna({"claimed": 0})
    x = x.merge(bm[["batch_no", "expiry_date"]], on="batch_no")
    x = x[x.expiry_date <= C.NE_WINDOW_OPEN_BY]
    x["attributed"] = x.claimed * x.scheme_packs / x.received
    g = x.groupby(["sku_code", "cnf_code"]).agg(pairs=("batch_no", "size"), scheme_packs=("scheme_packs", "sum"),
                                                claimed_pro_rata=("attributed", "sum")).reset_index()
    g["rate"] = g.claimed_pro_rata / g.scheme_packs
    return g


# ---------- 2. can the C&Fs supply it? ----------
@lru_cache(maxsize=None)
def cfa_supply() -> pd.DataFrame:
    """sku_code x cnf_code: paid packs ordered and supplied on the September 2026 scheme, short or not, and stock on the
    last snapshot (context only: it is the low point straight after the September scheme)."""
    ol, ss, sk = data.table("order_lines"), data.table("snapshot_by_batch"), data.table("sku_master")
    sep = ol[ol.scheme_code.fillna("").str.startswith(C.SEP_SCHEME) & ol.sku_code.isin(TIERS)]
    cs = sep.groupby(["sku_code", "cnf_code"]).agg(order_lines=("order_line", "size"),
                                                    sep26_paid_ordered=("ordered_paid_qty", "sum"),
                                                    sep26_paid_supplied=("invoiced_qty", "sum")).reset_index()
    cs["short"] = [rules.cfa_short(a, b) for a, b in zip(cs.sep26_paid_supplied, cs.sep26_paid_ordered)]
    last = ss[(ss.snapshot_date == ss.snapshot_date.max()) & ss.batch_no.notna() & ss.sku_code.isin(TIERS)]
    last = last.merge(sk[["sku_code", "shelf_life_months"]], on="sku_code")
    ok = [rules.usable_in_december(e.date(), m) for e, m in zip(last.expiry_date, last.shelf_life_months)]
    last = last.assign(usable=last.qty_on_hand_packs.where(ok, 0))
    st = last.groupby(["sku_code", "cnf_code"]).agg(stock_30sep=("qty_on_hand_packs", "sum"),
                                                    usable_for_dec=("usable", "sum")).reset_index()
    cs = cs.merge(st, on=["sku_code", "cnf_code"], how="left").fillna({"stock_30sep": 0, "usable_for_dec": 0})
    cs["snapshot_date"] = ss.snapshot_date.max().date().isoformat()
    return cs


# ---------- 3. stockists already loaded last December ----------
@lru_cache(maxsize=None)
def _normal_month_index() -> pd.Series:
    """Paid, non-scheme packs per stockist x SKU x month (the 'normal month' base, Arjun Sethi's proxy)."""
    ps = data.table("primary_sales")
    paid = ps[(ps.invoiced_qty > 0) & ps.scheme_code.isna()]
    return paid.groupby(["stockist_code", "sku_code", paid.invoice_date.dt.to_period("M")]).invoiced_qty.sum()


def base_months(month: pd.Period) -> list[pd.Period]:
    """The last 3 non-quarter-end months before the scheme month (Dec 2025 -> Nov, Oct, Aug 2025)."""
    return [month - k for k in range(1, 7) if (month - k).month not in (3, 6, 9, 12)][:3]


@lru_cache(maxsize=None)
def stockist_cover() -> pd.DataFrame:
    """stockist x SKU x C&F for the Dec 2025 scheme: paid packs ordered, the normal month, estimated cover."""
    ol, stk = data.table("order_lines"), data.table("stockist_master")
    idx = _normal_month_index()
    dl = ol[ol.scheme_code.fillna("").str.startswith(C.DEC_LAST_YEAR) & ol.sku_code.isin(TIERS)].copy()
    dl["m"] = dl.invoice_date.dt.to_period("M")
    rows = []
    for (stk_code, sku_code, cnf), g in dl.groupby(["stockist_code", "sku_code", "cnf_code"], sort=False):
        months = base_months(g.m.iloc[0])
        per = {str(p): int(idx.get((stk_code, sku_code, p), 0)) for p in months}
        normal = sum(per.values()) / 3
        cover = rules.cover_months(g.ordered_paid_qty.sum(), normal)
        rows.append({"stockist_code": stk_code, "sku_code": sku_code, "cnf_code": cnf,
                     "dec25_ordered_paid": int(g.ordered_paid_qty.sum()), "normal_month": round(normal, 1),
                     "base_months": per, "cover_months_est": cover, "over": rules.over_cover(cover),
                     "src_rows": "|".join(str(x).replace(";", "|") for x in g.src_rows)})
    out = pd.DataFrame(rows).merge(stk[["stockist_code", "stockist_name", "city"]], on="stockist_code", how="left")
    return out.sort_values(["sku_code", "cover_months_est"], ascending=[True, False], na_position="last")


# ---------- last 12 months of scheme sales per SKU ----------
@lru_cache(maxsize=None)
def scheme_12m() -> pd.DataFrame:
    ol, sk = data.table("order_lines"), data.table("sku_master")
    s = ol[ol.scheme_code.notna() & (ol.invoice_date >= C.LAST_12M_FROM) & ol.sku_code.isin(TIERS)]
    s = s.merge(sk[["sku_code", "pts_inr"]].rename(columns={"pts_inr": "pts_m"}), on="sku_code")
    s = s.assign(free_value=s.free_qty * s.pts_m, unsupplied=s.invoiced_qty == 0)
    return s.groupby("sku_code").agg(scheme_lines=("order_line", "size"), unsupplied_lines=("unsupplied", "sum"),
                                     free_goods_12m=("free_value", "sum"),
                                     scheme_paid_sales_12m=("net_value_inr", "sum")).reset_index()


@lru_cache(maxsize=None)
def schemes_in_data(qe: str) -> tuple:
    """Every scheme code of one quarter-end month in the sales data, oldest first."""
    codes = data.table("primary_sales").scheme_code.dropna().str[:9].unique()
    return tuple(sorted(c for c in codes if QUARTER_END[c[8]] == qe))


def _which(codes) -> str:
    return " and ".join(label(c) for c in codes)


# ---------- results for the graph ----------
OWNER_SKU = "National Sales Manager proposes; CFO approves above the 3% cap"
OWNER_WARN = "Regional Sales Manager (confirms each stockist's closing stock before accepting its scheme order, §4.5)"
OWNER_STK = "Regional Sales Manager (§4.5: confirms the stockist's closing stock before accepting a scheme order)"


def _clause(key: str) -> dict:
    return {"clause": C.CLAUSES[key][0], "text": C.CLAUSES[key][1]}


def sku_result(sku_code: str) -> dict:
    rates = claim_rates()
    rates = rates[rates.sku_code == sku_code].set_index("qe")
    dec = float(rates.loc["Dec", "rate"]) if "Dec" in rates.index else None
    sup = cfa_supply()
    sup = sup[sup.sku_code == sku_code]
    short = list(sup[sup.short].cnf_code)
    can = int((~sup.short).sum())
    supplied = {c.cnf_code: round(100 * c.sep26_paid_supplied / c.sep26_paid_ordered) if c.sep26_paid_ordered else None
                for c in sup.itertuples()}
    by_cnf = dec_rate_by_cnf()
    dec_cnf = {c.cnf_code: float(c.rate) for c in by_cnf[by_cnf.sku_code == sku_code].itertuples()}
    pairs = {c.cnf_code: int(c.pairs) for c in by_cnf[by_cnf.sku_code == sku_code].itertuples()}
    cov = stockist_cover()
    cov = cov[cov.sku_code == sku_code]
    n_stk, n_over = cov.stockist_code.nunique(), cov[cov.over].stockist_code.nunique()
    sch = scheme_12m().set_index("sku_code")
    call = rules.proposed_call(dec, can, short)

    pct = lambda v: None if v is None else round(100 * v, 1)
    g = lambda v: f"{v:g}"
    dec_codes = tuple(rates.loc["Dec", "codes"]) if dec is not None else ()
    not_yet = [c for c in schemes_in_data("Dec") if c not in dec_codes]
    later = (f" {_which(not_yet)} stock has not reached its near-expiry window yet, so it is not counted."
             if not_yet else "")
    checks = [
        rules.check("Expiry from December scheme stock", "drop",
                    None if dec is None else not rules.drop_by_claim_rate(dec),
                    "No December scheme stock has reached its near-expiry window yet." if dec is None else
                    f"{g(pct(dec))}% of the packs stockists bought on the {_which(dec_codes)} scheme came back as "
                    f"near-expiry or expired claims; the rule drops the SKU at {g(pct(C.DROP_IF_DEC_RATE))}% or more."
                    + later),
        rules.check("C&F supply", "supply", not short,
                    (f"{len(short)} of {len(sup)} C&Fs were short (under {g(pct(C.SHORT_BELOW))}% of paid packs "
                     f"ordered) on the {SEP} scheme, the latest in the data: {_supplied(short, supplied)}."
                     if short else
                     f"All {len(sup)} C&Fs supplied at least {g(pct(C.SHORT_BELOW))}% of the paid packs ordered on "
                     f"the {SEP} scheme, the latest in the data.")),
        rules.check("2.5-month cover", "4.5", n_over == 0,
                    f"On the {DEC_LAST} scheme, {n_over} of {n_stk} stockists ordered more than "
                    f"{C.COVER_LIMIT_MONTHS} months of their normal purchase."),
    ]
    sm = data.sku(sku_code)
    ev = [sm] if sm else []
    for qe in ["Jun", "Sep", "Dec", "Mar"]:
        if qe in rates.index:
            q = rates.loc[qe]
            ev.append({"file": "primary_sales.csv · expiry_claims.csv · batch_master.csv", "row": None,
                       "values": {"bought_on": f"{_which(q.codes)} scheme", "stockist_batch_pairs": int(q.pairs),
                                  "scheme_packs_received": int(q.scheme_packs),
                                  "ne_expired_packs_pro_rata": round(float(q.claimed_pro_rata), 1),
                                  "claim_rate_%": pct(float(q.rate))}})
    for _, c in sup.iterrows():
        ev.append({"file": "order_lines.csv · snapshot_by_batch.csv", "row": None,
                   "values": {"cnf_code": c.cnf_code, "scheme": SEP, "order_lines": int(c.order_lines),
                              "paid_packs_ordered": int(c.sep26_paid_ordered),
                              "paid_packs_supplied": int(c.sep26_paid_supplied),
                              "supplied_%": round(100 * c.sep26_paid_supplied / c.sep26_paid_ordered) if c.sep26_paid_ordered else None,
                              "short": bool(c.short),
                              f"{_which(dec_codes) or 'December'} scheme stock claimed_%":
                                  pct(dec_cnf[c.cnf_code]) if c.cnf_code in dec_cnf else None,
                              f"stock_on_{pd.Timestamp(c.snapshot_date).strftime('%d_%b_%Y')}": int(c.stock_30sep),
                              f"of_which_60%_shelf_life_on_{pd.Timestamp(C.DEC_WINDOW_OPENS).strftime('%d_%b_%Y')}_§7.1":
                                  int(c.usable_for_dec)}})
    if sku_code in sch.index:
        r = sch.loc[sku_code]
        ev.append({"file": "order_lines.csv · sku_master.csv", "row": None,
                   "values": {"period": f"last 12 months, {_month(C.LAST_12M_FROM)} to {_month(C.EXTRACT_END)}",
                              "scheme_lines": int(r.scheme_lines),
                              "unsupplied_lines": int(r.unsupplied_lines),
                              "free_goods_at_pts_inr": round(float(r.free_goods_12m)),
                              "scheme_paid_sales_inr": round(float(r.scheme_paid_sales_12m))}})
    headline, reasons = explain_call(call, dec, dec_codes, not_yet, short, len(sup), n_over, n_stk, supplied, dec_cnf, pairs)
    return {"kind": "scheme sku", "sku_code": sku_code, "tier": TIERS[sku_code],
            "product": sm["values"]["product_description"] if sm else None,
            "recommendation": headline, "call": call, "dec_codes": list(dec_codes), "owner": OWNER_SKU, "checks": checks, "reasons": reasons,
            "claim_rates_%": {qe: pct(float(rates.loc[qe, "rate"])) if qe in rates.index else None
                              for qe in ["Jun", "Sep", "Dec", "Mar"]},
            "cfas_short": short, "stockists_dec25": int(n_stk), "stockists_over_2_5m": int(n_over),
            "evidence": ev, "clauses": [_clause("drop"), _clause("supply"), _clause("4.5"), _clause("7.1")]}


def _supplied(cnfs: list[str], supplied: dict) -> str:
    """'N01 supplied 0% of paid orders, N02 0%, S01 33%': the real share, not just 'under 90%'."""
    parts = [f"{c.replace('CF-', '')} {supplied.get(c)}%" for c in cnfs]
    return (parts[0].replace(" ", " supplied ", 1) + " of paid orders" + "".join(f", {p}" for p in parts[1:])) if parts else ""


def explain_call(call: str, dec: float | None, dec_codes, not_yet, short: list[str], n_cfa: int,
                 n_over: int, n_stk: int, supplied: dict, dec_cnf: dict, pairs: dict) -> tuple[str, list[str]]:
    """The proposal in plain words: what to do, why, and what follows from it. `call` is the stated rule's output."""
    g = lambda v: f"{round(100 * v, 1):g}"
    cfas = ", ".join(c.replace("CF-", "") for c in short)
    warn = (f"confirm stock first with the {n_over} of {n_stk} stockists who over-ordered last December (more than "
            f"{C.COVER_LIMIT_MONTHS} months' stock on the {DEC_LAST} scheme) before accepting their {NEXT_SHORT} "
            "scheme orders; list below") if n_over else ""
    if dec is None:
        why = "Why keep: no December scheme stock of this SKU has reached its near-expiry window yet, so the drop " \
              "rule cannot be tested."
    else:
        verb = ("over" if dec > C.DROP_IF_DEC_RATE else "at") if rules.drop_by_claim_rate(dec) else "under"
        why = (f"Why: {g(dec)}% of the packs stockists bought on the {_which(dec_codes)} scheme came back as "
               f"near-expiry or expired claims, {verb} the {g(C.DROP_IF_DEC_RATE)}% drop limit.")
        if not_yet:
            why += f" {_which(not_yet)} stock is not counted yet: it has not reached its near-expiry window."
    supply = (f"send stock first to the C&Fs that were short on the {SEP} scheme ({_supplied(short, supplied)})"
              if short and len(short) < n_cfa else
              f"allocate stock before the scheme opens, because every C&F was short on the {SEP} scheme "
              f"({_supplied(short, supplied)})" if short else "")
    todo = [x for x in [supply, warn] if x]
    then = ("; ".join(todo)[0].upper() + "; ".join(todo)[1:] + ".") if todo else ""
    if call == "Drop":
        headline = f"Proposed: drop from the {NEXT} scheme"
        reasons = [why]
        reasons += [f"If the National Sales Manager keeps it anyway: {'; '.join(todo)}."] if todo else []
        reasons += [_only_where_supplied(short, supplied, dec_cnf, _which(dec_codes), pairs)]
    else:
        headline = ("Proposed: keep only if stock is allocated" if call.startswith("Keep only if") else
                    f"Proposed: keep, sending stock first to {cfas}" if short else "Proposed: keep")
        headline += f"; confirm {n_over} stockist{'s' if n_over != 1 else ''}' stock first" if n_over else ""
        reasons = [why] + ([f"To do: {then[0].lower() + then[1:]}"] if then else [])
    return headline, reasons


def _only_where_supplied(short: list[str], supplied: dict, dec_cnf: dict, dec_label: str, pairs: dict) -> str:
    """For a drop: why not run the scheme only through the C&Fs that could supply it?"""
    g = lambda v: f"{round(100 * v, 1):g}"
    ok = [c for c in supplied if c not in short]
    if not ok:
        return (f"Why not keep it at some C&Fs only: every C&F was short on the {SEP} scheme, so none could carry it.")
    name = lambda c: c.replace("CF-", "")
    known = [c for c in ok if c in dec_cnf]
    over = [c for c in known if rules.drop_by_claim_rate(dec_cnf[c])]
    under = [c for c in known if c not in over]
    rates = ", ".join(f"{name(c)} {g(dec_cnf[c])}%" for c in known)
    pcts = {supplied[c] for c in ok}
    share = (f"{pcts.pop()}%" if len(pcts) == 1 else ", ".join(f"{name(c)} {supplied[c]}%" for c in ok))
    names = [name(c) for c in ok]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    head = f"Why not keep it only at {listed}, which supplied {share} of paid {SEP} orders: "
    if known and not under:
        return head + (f"their stockists' {dec_label} scheme stock came back at {rates}, also over the "
                       f"{g(C.DROP_IF_DEC_RATE)}% limit, so the expiry problem is there too.")
    if under:
        return head + (f"their stockists' {dec_label} scheme stock came back at {rates}. "
                       f"{', '.join(name(c) for c in under)} {'is' if len(under) == 1 else 'are'} under the "
                       f"{g(C.DROP_IF_DEC_RATE)}% limit ({'; '.join(f'{name(c)}: {pairs[c]} stockist-batch pairs' for c in under) if len(under) > 1 else f'based on {pairs[under[0]]} stockist-batch pairs'}). "
                       "But the policy has no C&F-level scheme: a circular lists SKUs for every stockist (§4.1, "
                       f"Annexure B), so keeping it only at {', '.join(name(c) for c in under)} would need a new kind "
                       "of circular. A question for the National Sales Manager, not an option today.")
    return head + f"no {dec_label or 'December'} scheme stock from them has reached its near-expiry window, so it cannot be judged."


def warning_result(sku_code: str | None = None, stockist_code: str | None = None) -> dict:
    w = stockist_cover()
    w = w[w.over]
    if sku_code:
        w = w[w.sku_code == sku_code]
    if stockist_code:
        w = w[w.stockist_code == stockist_code]
    ev = [{"file": "primary_sales.csv", "row": int(str(r.src_rows).split("|")[0]),
           "values": {"stockist_code": r.stockist_code, "stockist_name": _py(r.stockist_name), "city": _py(r.city),
                      "sku_code": r.sku_code, "cnf_code": r.cnf_code,
                      f"paid_packs_ordered_{DEC_LAST.split(' (')[0].replace(' ', '_')}_scheme": r.dec25_ordered_paid,
                      "normal_month_packs": r.normal_month,
                      "normal_month_from": ", ".join(f"{_month(m)}: {q}" for m, q in r.base_months.items()),
                      "months_of_cover_est": r.cover_months_est, "sales_rows": r.src_rows}}
          for r in w.itertuples()]
    n, k = len(w), w.stockist_code.nunique()
    scope = " · ".join(x for x in [sku_code, stockist_code] if x) or "all scheme SKUs"
    lines = f" ({n} stockist-SKU lines)" if n != k else ""
    rec = (f"Confirm stock first with {k} stockist{'s' if k != 1 else ''}{lines} before accepting "
           f"{NEXT} scheme orders" if n else
           f"No stockist of this SKU ordered more than {C.COVER_LIMIT_MONTHS} months' stock on the {DEC_LAST} scheme")
    return {"kind": "stockist warning", "scope": scope, "recommendation": rec, "owner": OWNER_WARN, "checks": [],
            "reasons": [f"Why these stockists: last December, on the {DEC_LAST} scheme, each ordered more than "
                        f"{C.COVER_LIMIT_MONTHS} months of its normal purchase, so a repeat on the {NEXT} scheme is the "
                        "risk.",
                        f"What to do: §4.5 says the scheme must not be offered on an SKU to a stockist holding more "
                        f"than {C.COVER_LIMIT_MONTHS} months' stock, and the Regional Sales Manager confirms the "
                        "stockist's closing stock before accepting a scheme order. Start with these stockists. If one "
                        "is above the limit, it does not get the scheme on that SKU.",
                        "Normal month = average paid, non-scheme purchase in the 3 months before the scheme, skipping "
                        "quarter-end months (for Dec 2025: Nov, Oct and Aug 2025). An estimate from Pfizer's own sales: "
                        "closing stock is not in the data."] if n else [],
            "evidence": ev, "clauses": [_clause("4.5")]}


@lru_cache(maxsize=None)
def _sku_call(sku_code: str) -> tuple[str, str, str]:
    """(stated rule's call, headline, first reason) for one SKU."""
    r = sku_result(sku_code)
    return r["call"], r["recommendation"], r["reasons"][0]


@lru_cache(maxsize=None)
def _recent_paid() -> tuple[pd.DataFrame, list[str]]:
    """Paid packs per stockist x SKU x month for the last 3 months in the data (the minimum-order base)."""
    ps = data.table("primary_sales")
    end = pd.Period(C.EXTRACT_END, "M")
    months = [end - k for k in range(C.MIN_ORDER_MONTHS - 1, -1, -1)]
    r = ps[(ps.invoiced_qty > 0) & ps.invoice_date.dt.to_period("M").isin(months)]
    g = r.groupby(["stockist_code", "sku_code", r.invoice_date.dt.to_period("M")]).agg(
        packs=("invoiced_qty", "sum"), rows=("src_row", lambda x: "|".join(str(v) for v in x))).reset_index()
    return g, [str(m) for m in months]


def stockist_sku_result(stockist_code: str, sku_code: str, stk: dict) -> dict:
    """Can this stockist take the coming scheme on this SKU?"""
    call, headline, first = _sku_call(sku_code)
    ps = data.table("primary_sales")
    bought = bool(((ps.stockist_code == stockist_code) & (ps.sku_code == sku_code)).any())
    cov = stockist_cover()
    cov = cov[(cov.stockist_code == stockist_code) & (cov.sku_code == sku_code)]
    last = cov.iloc[0] if len(cov) else None
    cover = None if last is None else last.cover_months_est
    rec = rules.stockist_call(call, cover, bought)

    recent, months = _recent_paid()
    rp = recent[(recent.stockist_code == stockist_code) & (recent.sku_code == sku_code)]
    per = {m: int(rp[rp.invoice_date.astype(str) == m].packs.sum()) for m in months}
    avg = sum(per.values()) / C.MIN_ORDER_MONTHS
    minimum = rules.min_scheme_order(avg)
    span = f"{_month(months[0])} to {_month(months[-1])}"

    on = call != "Drop"
    checks = [rules.check(f"SKU on the {NEXT_SHORT} circular", "4.1", on,
                          f"{headline.replace('Proposed: ', 'Proposed: ')}. {first}")]
    if not bought:
        checks.append(rules.check(f"Stock under {C.COVER_LIMIT_MONTHS} months", "4.5", None,
                                  f"{stockist_code} has never bought {sku_code}: nothing to estimate from."))
    elif last is None:
        checks.append(rules.check(f"Stock under {C.COVER_LIMIT_MONTHS} months", "4.5", None,
                                  f"{stockist_code} did not order {sku_code} on the {DEC_LAST} scheme, so there is no "
                                  "December estimate: the RSM confirms its stock with the stockist."))
    else:
        checks.append(rules.check(
            f"Stock under {C.COVER_LIMIT_MONTHS} months", "4.5", not rules.over_cover(cover),
            f"Last December, on the {DEC_LAST} scheme, it ordered {last.dec25_ordered_paid:,} paid packs = "
            f"{cover:g} months of its normal purchase ({last.normal_month:g} packs a month)"
            + (f", over the {C.COVER_LIMIT_MONTHS}-month limit." if rules.over_cover(cover) else
               f", within the {C.COVER_LIMIT_MONTHS}-month limit.")))

    reasons = []
    if not on:
        reasons.append(f"No stockist gets the {NEXT} scheme on {sku_code} if the drop is approved. "
                       f"If the National Sales Manager keeps it, this is how {stockist_code} stands:")
    if bought and last is not None and rules.over_cover(cover):
        reasons.append(f"Before accepting a {NEXT_SHORT} scheme order, the RSM confirms {stockist_code}'s closing "
                       f"stock of {sku_code}. If it is above {C.COVER_LIMIT_MONTHS} months, the scheme is not offered "
                       "on this SKU (§4.5).")
    elif bought:
        reasons.append(f"The RSM still confirms closing stock before accepting the order (§4.5); the data shows no "
                       "sign of overstock.")
    if bought:
        reasons.append(f"Minimum scheme order (Annexure B): {minimum:,} paid packs = {C.MIN_ORDER_MULTIPLE:g} x "
                       f"{round(avg, 1):g} packs a month, {span}, the latest 3 months in the data. Recompute on Sep to Nov 2026 "
                       "before the scheme opens.")
    sm = data.sku(sku_code)
    ev = [stk] + ([sm] if sm else [])
    if last is not None:
        ev.append({"file": "primary_sales.csv", "row": int(str(last.src_rows).split("|")[0]),
                   "values": {"scheme": DEC_LAST, "paid_packs_ordered": int(last.dec25_ordered_paid),
                              "normal_month_packs": last.normal_month,
                              "normal_month_from": ", ".join(f"{_month(m)}: {q}" for m, q in last.base_months.items()),
                              "months_of_cover_est": cover, "sales_rows": last.src_rows}})
    if bought:
        rows = "|".join(x for x in rp.rows if x)
        ev.append({"file": "primary_sales.csv", "row": int(rows.split("|")[0]) if rows else None,
                   "values": {**{f"paid_packs_{_month(m).replace(' ', '_')}": q for m, q in per.items()},
                              "avg_per_month": round(avg, 1), "minimum_scheme_order": minimum,
                              "sales_rows": rows or "none"}})
    return {"kind": "stockist sku", "stockist_code": stockist_code, "sku_code": sku_code, "tier": TIERS[sku_code],
            "product": sm["values"]["product_description"] if sm else None, "recommendation": rec,
            "sku_call": call, "bought_before": bought, "cover_months_est": cover,
            "min_order": minimum if bought else None, "owner": OWNER_STK, "checks": checks, "reasons": reasons,
            "evidence": ev, "clauses": [_clause("4.1"), _clause("4.5"), _clause("B")]}


ORDER = {"Confirm": 0, "Can take": 1, "No purchase": 2, "Not offered": 3}


def stockist_results(stockist_code: str, sku_code: str | None) -> list[dict]:
    stk = data.stockist(stockist_code)
    if sku_code:
        return [stockist_sku_result(stockist_code, sku_code, stk)]
    cards = [stockist_sku_result(stockist_code, s, stk) for s in TIERS]
    never = sorted(c["sku_code"] for c in cards if not c["bought_before"])
    cards = [c for c in cards if c["bought_before"]]
    cards.sort(key=lambda c: (next(v for k, v in ORDER.items() if c["recommendation"].startswith(k)),
                              -(c["cover_months_est"] or 0)))
    if never:
        cards.append({"kind": "stockist sku", "stockist_code": stockist_code, "checks": [], "owner": OWNER_STK,
                      "recommendation": f"Never bought {len(never)} of the {len(TIERS)} scheme SKUs",
                      "reasons": [f"{', '.join(never)}: no purchase history, so the data says nothing about its "
                                  "stock. The RSM decides on the stockist's stock if it orders them on the scheme."],
                      "evidence": [stk], "never_bought": never})
    return cards


def results(sku_code: str | None = None, stockist_code: str | None = None) -> list[dict]:
    """The lane's output: one card per SKU (all 15, or the one asked for) and the warning list."""
    sku_code = (sku_code or "").strip().upper() or None
    stockist_code = (stockist_code or "").strip().upper() or None
    if sku_code and sku_code not in TIERS:
        known = data.sku(sku_code)
        return [{"kind": "input", "sku_code": sku_code, "checks": [], "recommendation": "Not on the scheme list",
                 "owner": "user", "evidence": [known] if known else [],
                 "reasons": [f"{sku_code} is {'not a Tier A or B scheme SKU' if known else 'not in the SKU master'} "
                             f"(Annexure B p.5 lists {len(TIERS)} SKUs)."]}]
    if stockist_code and data.stockist(stockist_code) is None:
        return [{"kind": "input", "stockist_code": stockist_code, "checks": [], "recommendation": "Not found",
                 "owner": "user", "evidence": [], "reasons": [f"{stockist_code} is not in the stockist master."]}]
    if stockist_code:  # the RSM's question: can this stockist take the scheme, SKU by SKU?
        return stockist_results(stockist_code, sku_code)
    skus = [sku_code] if sku_code else sorted(TIERS, key=lambda s: -(sku_result_rate(s) or -1))
    out = [sku_result(s) for s in skus]
    warn = warning_result(sku_code, stockist_code)
    if sku_code and out[0]["call"] == "Drop" and warn["evidence"]:
        warn["reasons"].insert(0, f"Needed only if {sku_code} stays on the {NEXT} scheme: the proposal is to drop it.")
    return out + [warn]


def sku_result_rate(sku_code: str) -> float | None:
    r = claim_rates()
    r = r[(r.sku_code == sku_code) & (r.qe == "Dec")]
    return None if r.empty else float(r.rate.iloc[0])


def summary(res: list[dict]) -> str:
    """One paragraph for the top of the screen, from the results only: the proposal, why, and who decides."""
    if any(r["kind"] == "stockist sku" for r in res):
        return stockist_summary(res)
    skus = [r for r in res if r["kind"] == "scheme sku"]
    warn = next((r for r in res if r["kind"] == "stockist warning"), None)
    parts = []
    if len(skus) > 1:
        drop = [r["sku_code"] for r in skus if r["call"] == "Drop"]
        keep = [r for r in skus if r["call"] != "Drop"]
        alloc = [r["sku_code"] for r in keep if r["call"].startswith("Keep only if")]
        first = [r["sku_code"] for r in keep if r["cfas_short"] and not r["call"].startswith("Keep only if")]
        codes = sorted({c for r in skus for c in r.get("dec_codes", ())})
        parts.append(f"Proposal for the {NEXT} scheme: drop {len(drop)} of {len(skus)} SKUs ({', '.join(drop) or 'none'}): "
                     f"{round(100 * C.DROP_IF_DEC_RATE):g}% or more of the packs stockists bought on the "
                     f"{_which(codes)} scheme came back as expiry claims. Keep the other {len(keep)}."
                     + (f" Keep {', '.join(alloc)} only if stock is allocated first: every C&F was short on the {SEP} "
                        "scheme." if alloc else "")
                     + (f" For {', '.join(first)}, send stock first to the C&Fs that were short." if first else ""))
    elif skus:
        r = skus[0]
        what = r["recommendation"].replace("Proposed: ", "")
        parts.append(f"Proposal for {r['sku_code']} ({r['product']}): {what}. " + " ".join(r["reasons"]))
    if warn and (len(skus) != 1):
        parts.append(f"{warn['recommendation']}: each ordered more than {C.COVER_LIMIT_MONTHS} months' stock last "
                     f"December, on the {DEC_LAST} scheme." if warn["evidence"] else f"{warn['recommendation']}.")
    parts.append("Who decides: the National Sales Manager; the CFO approves free goods above the 3% cap." if skus else
                 "Who acts: the Regional Sales Manager checks the stockist's scheme order before it is supplied.")
    return " ".join(parts)


def stockist_summary(res: list[dict]) -> str:
    cards = [r for r in res if r["kind"] == "stockist sku" and r.get("sku_code")]
    stk = next((r["evidence"][0] for r in res if r["evidence"]), None)
    v = stk["values"] if stk else {}
    who = f"{v.get('stockist_code')} ({v.get('stockist_name')}, {v.get('city')}, {v.get('cnf_code')})"
    if len(cards) == 1 and not any(r.get("never_bought") for r in res):
        c = cards[0]
        bits = [f"{who} on the {NEXT} scheme, {c['sku_code']} ({c['product']}): {c['recommendation']}."]
        dropped = c["sku_call"] == "Drop"
        bits += c["reasons"][:1] if dropped else []
        bits += [ch["detail"] for ch in c["checks"][1:]]
        bits += c["reasons"][1:] if dropped else c["reasons"]
        return " ".join(bits) + " Who acts: the Regional Sales Manager (§4.5)."
    group = lambda k: [c["sku_code"] for c in cards if c["recommendation"].startswith(k)]
    parts = [f"{who} on the {NEXT} scheme:"]
    for k, text in [("Confirm", "Confirm stock closely before accepting (over-ordered last December)"),
                    ("Can take", "Can take it after the usual stock confirmation"),
                    ("Not offered", "Not offered, the SKU is proposed for drop")]:
        if group(k):
            parts.append(f"{text}: {', '.join(group(k))}.")
    never = next((r["never_bought"] for r in res if r.get("never_bought")), [])
    if never:
        parts.append(f"Never bought: {', '.join(never)}.")
    parts.append("Who acts: the Regional Sales Manager confirms closing stock before accepting each scheme order (§4.5).")
    return " ".join(parts)
