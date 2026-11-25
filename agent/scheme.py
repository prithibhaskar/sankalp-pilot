"""Evidence for the December quarter-end scheme (SC/26/12), per SKU, and the stockist 2.5-month warning list.

Same rules as analysis/p1_sku_december.py (the appendix to the discovery note). Code computes every number; the
thresholds live in config.py and the yes/no rules in agent/rules.py. The National Sales Manager proposes and the CFO
approves above the 3% cap: this lane only applies the stated rules so the evidence is consistent.

Every SKU stays on the circular, with checks on how it is filled and who gets it. The claim rate flags an SKU for
review; it never drops one (one bad December is weak evidence: compare it with the other quarter-ends).

Per Tier A/B SKU it answers three questions:
  1. Does its scheme stock come back as expiry?  claim rate on stock bought on each quarter-end's scheme, December
                                                 against the others, with whether each claim window has closed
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


# ---------- 1. claim rate on scheme stock, by the scheme it was bought on ----------
@lru_cache(maxsize=None)
def claim_rates() -> pd.DataFrame:
    """sku_code x scheme code: scheme packs received, near-expiry/expired packs claimed on them (pro rata), rate.
    Only stockist-batch pairs whose near-expiry window had opened by the extract end. `complete` = every batch the
    scheme was filled from has passed the end of its claim window (expiry + 90 days) by the extract end; otherwise
    the rate is to date and `closes` says when the last window closes."""
    ps, ec, bm = data.table("primary_sales"), data.table("expiry_claims"), data.table("batch_master")
    r = ps[ps.batch_no.notna() & ps.sku_code.isin(TIERS)].copy()
    r["code"] = r.scheme_code.str[:9]
    r["qe"] = r.code.str[8].map(QUARTER_END)
    r["packs"] = r.invoiced_qty + r.free_qty
    recv = r.groupby(["stockist_code", "batch_no"]).packs.sum().rename("received")
    sq = (r[r.qe.notna()].groupby(["stockist_code", "batch_no", "sku_code", "code", "qe"]).packs.sum()
          .rename("scheme_packs").reset_index())
    cl = (ec[ec.claim_type.isin(["Near expiry", "Expired"])].groupby(["stockist_code", "batch_no"]).qty_claimed.sum()
          .rename("claimed"))
    x = sq.join(recv, on=["stockist_code", "batch_no"]).join(cl, on=["stockist_code", "batch_no"]).fillna({"claimed": 0})
    x = x.merge(bm[["batch_no", "expiry_date"]], on="batch_no")
    closes = x.groupby(["sku_code", "code"]).expiry_date.max() + pd.Timedelta(days=C.EXPIRED_DAYS_AFTER_EXPIRY)
    s = r[r.code.notna()].merge(bm[["batch_no", "expiry_date"]], on="batch_no")
    s["wm"] = (s.expiry_date - s.invoice_date).dt.days / 30.44 * s.packs
    left = (s.groupby(["sku_code", "code"]).wm.sum() / s.groupby(["sku_code", "code"]).packs.sum()).round(1)
    x = x[x.expiry_date <= C.NE_WINDOW_OPEN_BY]
    x["attributed"] = x.claimed * x.scheme_packs / x.received
    g = x.groupby(["sku_code", "code", "qe"]).agg(pairs=("batch_no", "size"), scheme_packs=("scheme_packs", "sum"),
                                                  claimed_pro_rata=("attributed", "sum")).reset_index()
    g["rate"] = g.claimed_pro_rata / g.scheme_packs
    g["closes"] = [closes[(s, c)] for s, c in zip(g.sku_code, g.code)]
    g["months_left"] = [left[(s, c)] for s, c in zip(g.sku_code, g.code)]   # shelf life left at invoice, pack-weighted
    g["complete"] = g.closes <= pd.Timestamp(C.EXTRACT_END)
    g = g.merge(loading()[["sku_code", "code", "load_median"]], on=["sku_code", "code"], how="left")
    return g.sort_values(["sku_code", "code"]).reset_index(drop=True)


@lru_cache(maxsize=None)
def next_dec_window(sku_code: str) -> pd.Timestamp | None:
    """When the Dec 2025 scheme stock of an SKU starts reaching its near-expiry window: the first date to re-check."""
    ps, bm = data.table("primary_sales"), data.table("batch_master")
    d = ps[(ps.sku_code == sku_code) & ps.scheme_code.fillna("").str.startswith(C.DEC_LAST_YEAR) & ps.batch_no.notna()]
    e = bm[bm.batch_no.isin(d.batch_no)].expiry_date
    return None if e.empty else e.min() - pd.Timedelta(days=C.NE_DAYS_BEFORE_EXPIRY)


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
    fresh = [rules.fresh_for_december(e.date(), m) for e, m in zip(last.expiry_date, last.shelf_life_months)]
    last = last.assign(usable=last.qty_on_hand_packs.where(ok, 0), fresh=last.qty_on_hand_packs.where(fresh, 0))
    st = last.groupby(["sku_code", "cnf_code"]).agg(stock_30sep=("qty_on_hand_packs", "sum"),
                                                    usable_for_dec=("usable", "sum"),
                                                    fresh_for_dec=("fresh", "sum")).reset_index()
    cs = cs.merge(st, on=["sku_code", "cnf_code"], how="left").fillna({"stock_30sep": 0, "usable_for_dec": 0,
                                                                         "fresh_for_dec": 0})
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


@lru_cache(maxsize=None)
def stock_position() -> pd.DataFrame:
    """Every stockist x scheme SKU it has bought: estimated stock when the Dec 2026 window opens, from Pfizer's invoices.
    Packs received on the latest scheme (Sep 2026, paid + free) less its normal month (paid, non-scheme, the 3
    non-quarter-end months before: Aug, Jul, May 2026) for each month from the end of the data to 22 Dec. Also the
    largest order that keeps it within 2.5 months, and last December's order with whether it had enough history."""
    ps, ol, stk = data.table("primary_sales"), data.table("order_lines"), data.table("stockist_master")
    idx = _normal_month_index()
    gap = (pd.Timestamp(C.DEC_WINDOW_OPENS) - pd.Timestamp(C.EXTRACT_END)).days / 30.44
    months = base_months(pd.Period(C.EXTRACT_END, "M"))
    sep = ol[ol.scheme_code.fillna("").str.startswith(C.SEP_SCHEME) & ol.sku_code.isin(TIERS)]
    sep = sep.groupby(["stockist_code", "sku_code"]).agg(sep_ordered_paid=("ordered_paid_qty", "sum"),
                                                         sep_paid=("invoiced_qty", "sum"), sep_free=("free_qty", "sum"))
    bought = ps[ps.sku_code.isin(TIERS) & (ps.invoiced_qty > 0)]
    first = bought.groupby(["stockist_code", "sku_code"]).invoice_date.min()
    cnf = bought.sort_values("invoice_date").groupby(["stockist_code", "sku_code"]).cnf_code.last()
    dec = stockist_cover().set_index(["stockist_code", "sku_code"])
    rows = []
    for (s, k), f in first.items():
        per = {str(m): int(idx.get((s, k, m), 0)) for m in months}
        normal = sum(per.values()) / 3
        got = sep.loc[(s, k)] if (s, k) in sep.index else None
        received = 0 if got is None else int(got.sep_paid + got.sep_free)
        packs, est = rules.stock_at_window(received, normal, gap)
        d = dec.loc[(s, k)] if (s, k) in dec.index else None
        dec_months = None if d is None else d.cover_months_est
        dec_ok = d is not None and f.to_period("M") <= min(pd.Period(m, "M") for m in d.base_months)
        rows.append({"stockist_code": s, "sku_code": k, "cnf_code": cnf[(s, k)], "first_bought": f.date().isoformat(),
                     "normal_now": round(normal, 1), "normal_from": per,
                     "sep_ordered_paid": 0 if got is None else int(got.sep_ordered_paid),
                     "sep_received": received, "est_packs": round(packs), "est_months": est,
                     "not_offered": rules.over_cover(est),
                     "max_order": rules.max_scheme_order(normal, packs, C.FREE_PER_PAID[TIERS[k]]) if normal else None,
                     "dec_months": dec_months, "dec_reliable": bool(dec_ok),
                     "dec_over": bool(dec_ok and rules.over_cover(dec_months)),
                     "dec_ordered_paid": None if d is None else int(d.dec25_ordered_paid),  # cast again below
                     "dec_normal": None if d is None else d.normal_month,
                     "dec_rows": None if d is None else d.src_rows})
    out = pd.DataFrame(rows).merge(stk[["stockist_code", "stockist_name", "city"]], on="stockist_code", how="left")
    out["months_to_window"] = round(gap, 1)
    out["dec_ordered_paid"] = out.dec_ordered_paid.astype("Int64")
    return out


# ---------- loading on every past scheme: how much stockists ordered against a normal month ----------
@lru_cache(maxsize=None)
def loading() -> pd.DataFrame:
    """sku_code x scheme code: median, across stockists, of paid packs ordered on the scheme / the stockist's normal
    month (the same base as the 2.5-month check: the 3 non-quarter-end months before, paid and non-scheme). Base months
    before the sales extract starts are left out; a stockist with no base purchase is left out."""
    ol = data.table("order_lines")
    idx = _normal_month_index()
    first = data.table("primary_sales").invoice_date.min().to_period("M")
    s = ol[ol.scheme_code.notna() & ol.sku_code.isin(TIERS)].copy()
    s["code"] = s.scheme_code.str[:9]
    s["m"] = s.invoice_date.dt.to_period("M")
    rows = []
    for (sku, code, stk), g in s.groupby(["sku_code", "code", "stockist_code"]):
        months = [m for m in base_months(g.m.min()) if m >= first]
        normal = sum(int(idx.get((stk, sku, m), 0)) for m in months) / len(months) if months else 0
        cover = rules.cover_months(g.ordered_paid_qty.sum(), normal)
        if cover is not None:
            rows.append((sku, code, cover))
    d = pd.DataFrame(rows, columns=["sku_code", "code", "cover"])
    out = d.groupby(["sku_code", "code"]).cover.agg(load_median="median", stockists="size").reset_index()
    out["load_median"] = out.load_median.round(1)
    return out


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
OWNER_WARN = "Regional Sales Manager (§4.5: no scheme on an SKU to a stockist above 2.5 months' stock)"
OWNER_STK = "Regional Sales Manager (§4.5: no scheme on an SKU to a stockist above 2.5 months' stock)"


def _clause(key: str) -> dict:
    return {"clause": C.CLAUSES[key][0], "text": C.CLAUSES[key][1]}


def _pct(v):
    return None if v is None else round(100 * v, 1)


def _g(v) -> str:
    return f"{round(100 * v, 1):g}"


def _day(ts) -> str:
    return pd.Timestamp(ts).strftime("%-d %b %Y")


def rate_rows(sku_code: str) -> pd.DataFrame:
    r = claim_rates()
    return r[r.sku_code == sku_code]


def last_december(rows: pd.DataFrame):
    """The latest December scheme with stock in its near-expiry window: the one the review is judged on."""
    d = rows[rows.qe == "Dec"]
    return None if d.empty else d.iloc[-1]


def rate_text(row) -> str:
    """'14%' when the claim window has closed; '10% to date (last claim window closes 29 Nov 2026)' when not."""
    s = f"{_g(row.rate)}%"
    return s if row.complete else f"{s} to date (last claim window closes {_day(row.closes)})"


def sku_result(sku_code: str) -> dict:
    rows = rate_rows(sku_code)
    decr = last_december(rows)
    dec = None if decr is None else float(decr.rate)
    others = rows[(rows.qe != "Dec") & rows.complete]
    pattern = rules.review_pattern(dec, [float(x) for x in others.rate])
    sup = cfa_supply()
    sup = sup[sup.sku_code == sku_code]
    short = list(sup[sup.short].cnf_code)
    can = int((~sup.short).sum())
    supplied = {c.cnf_code: round(100 * c.sep26_paid_supplied / c.sep26_paid_ordered) if c.sep26_paid_ordered else None
                for c in sup.itertuples()}
    by_cnf = dec_rate_by_cnf()
    dec_cnf = {c.cnf_code: float(c.rate) for c in by_cnf[by_cnf.sku_code == sku_code].itertuples()}
    pos = stock_position()
    pos = pos[pos.sku_code == sku_code]
    n_stk, n_over = int(pos.stockist_code.nunique()), int(pos.not_offered.sum())
    n_cap = int((pos.dec_over & ~pos.not_offered).sum())
    sch = scheme_12m().set_index("sku_code")
    call = rules.proposed_call(can, short)

    g = lambda v: f"{v:g}"
    dec_codes = (decr.code,) if decr is not None else ()
    not_yet = [c for c in schemes_in_data("Dec") if c not in set(rows.code)]
    later = (f" {_which(not_yet)} stock has not reached its near-expiry window yet, so it is not counted."
             if not_yet else "")
    checks = [
        rules.check("Expiry from December scheme stock", "review",
                    None if dec is None else not rules.review_by_claim_rate(dec),
                    "No December scheme stock has reached its near-expiry window yet." if dec is None else
                    f"{rate_text(decr)} of the packs stockists bought on the {_which(dec_codes)} scheme came back as "
                    f"near-expiry or expired claims; the rule flags the SKU for review at "
                    f"{g(_pct(C.REVIEW_IF_DEC_RATE))}% or more." + later),
        rules.check("C&F supply", "supply", not short,
                    (f"{len(short)} of {len(sup)} C&Fs were short (under {g(_pct(C.SHORT_BELOW))}% of paid packs "
                     f"ordered) on the {SEP} scheme, the latest in the data: {_supplied(short, supplied)}."
                     if short else
                     f"All {len(sup)} C&Fs supplied at least {g(_pct(C.SHORT_BELOW))}% of the paid packs ordered on "
                     f"the {SEP} scheme, the latest in the data.")),
        rules.check("2.5-month stock", "4.5", n_over == 0,
                    f"From Pfizer's invoices, {n_over} of the {n_stk} stockists who buy it will still hold more than "
                    f"{C.COVER_LIMIT_MONTHS} months' stock on {_day(C.DEC_WINDOW_OPENS)} (Sep 2026 scheme stock less a "
                    f"normal month for each month to the window): not offered. {n_cap} more over-ordered last December "
                    f"({DEC_LAST} scheme): each can take it up to the order that keeps it within "
                    f"{C.COVER_LIMIT_MONTHS} months."),
    ]
    sm = data.sku(sku_code)
    life = float(sm["values"]["shelf_life_months"]) if sm else float("nan")
    ev = [sm] if sm else []
    table_rows = []
    for q in rows.itertuples():
        ev.append({"file": "primary_sales.csv · expiry_claims.csv · batch_master.csv", "row": None,
                   "values": {"bought_on": f"{label(q.code)} scheme", "stockist_batch_pairs": int(q.pairs),
                              "scheme_packs_received": int(q.scheme_packs),
                              "ne_expired_packs_pro_rata": round(float(q.claimed_pro_rata), 1),
                              "claim_rate_%": _pct(float(q.rate)),
                              "shelf_life_left_at_invoice_months": float(q.months_left),
                              "order_vs_normal_month_median": None if pd.isna(q.load_median) else float(q.load_median),
                              "claim_window": "closed" if q.complete else f"open until {_day(q.closes)}"}})
        table_rows.append([label(q.code), f"{int(q.scheme_packs):,}",
                           "-" if pd.isna(q.load_median) else f"{q.load_median:g}x", f"{q.months_left:g}",
                           f"{round(float(q.claimed_pro_rata)):,}", f"{_g(q.rate)}%",
                           "Closed: final" if q.complete else f"To date: closes {_day(q.closes)}"])
    for c in not_yet:
        table_rows.append([label(c), "-", "-", "-", "-", "-", "Not yet in its near-expiry window"])
    for _, c in sup.iterrows():
        ev.append({"file": "order_lines.csv · snapshot_by_batch.csv", "row": None,
                   "values": {"cnf_code": c.cnf_code, "scheme": SEP, "order_lines": int(c.order_lines),
                              "paid_packs_ordered": int(c.sep26_paid_ordered),
                              "paid_packs_supplied": int(c.sep26_paid_supplied),
                              "supplied_%": round(100 * c.sep26_paid_supplied / c.sep26_paid_ordered) if c.sep26_paid_ordered else None,
                              "short": bool(c.short),
                              f"{_which(dec_codes) or 'December'} scheme stock claimed_%":
                                  _pct(dec_cnf[c.cnf_code]) if c.cnf_code in dec_cnf else None,
                              f"stock_on_{pd.Timestamp(c.snapshot_date).strftime('%d_%b_%Y')}": int(c.stock_30sep),
                              f"of_which_60%_shelf_life_on_{pd.Timestamp(C.DEC_WINDOW_OPENS).strftime('%d_%b_%Y')}_§7.1":
                                  int(c.usable_for_dec),
                              f"of_which_{C.FRESH_MONTHS_LEFT}_months_left_on_{pd.Timestamp(C.DEC_WINDOW_OPENS).strftime('%d_%b_%Y')}":
                                  int(c.fresh_for_dec)}})
    if sku_code in sch.index:
        r = sch.loc[sku_code]
        ev.append({"file": "order_lines.csv · sku_master.csv", "row": None,
                   "values": {"period": f"last 12 months, {_month(C.LAST_12M_FROM)} to {_month(C.EXTRACT_END)}",
                              "scheme_lines": int(r.scheme_lines),
                              "unsupplied_lines": int(r.unsupplied_lines),
                              "free_goods_at_pts_inr": round(float(r.free_goods_12m)),
                              "scheme_paid_sales_inr": round(float(r.scheme_paid_sales_12m))}})
    headline, reasons = explain_call(sku_code, call, decr, others, pattern, short, len(sup), n_over, n_stk, supplied, life,
                                     dec_cnf, n_cap)
    usable, fresh = int(sup.usable_for_dec.sum()), int(sup.fresh_for_dec.sum())
    if usable and fresh < usable:
        snap = _day(sup.snapshot_date.iloc[0])
        reasons.insert(len(reasons) - 1,
                       f"Fresh stock: of the {usable:,} packs at the C&Fs on {snap} that still meet §7.1 on "
                       f"{_day(C.DEC_WINDOW_OPENS)}, {fresh:,} have {C.FRESH_MONTHS_LEFT} months left"
                       + (", so the scheme needs new batches from the CDC before it opens." if fresh == 0 else "."))
    return {"kind": "scheme sku", "sku_code": sku_code, "tier": TIERS[sku_code],
            "product": sm["values"]["product_description"] if sm else None,
            "recommendation": headline, "call": call, "review": pattern, "cause": CAUSES.get(sku_code) if pattern else None,
            "dec_codes": list(dec_codes),
            "owner": OWNER_SKU, "checks": checks, "reasons": reasons,
            "claim_rates_%": {label(q.code): _pct(float(q.rate)) for q in rows.itertuples()},
            "table": {"title": "Claim rate by quarter-end scheme",
                      "headers": ["Scheme", "Scheme packs counted", "Order vs normal month (median stockist)",
                                  f"Shelf life left at invoice (months, of {life:g})",
                                  "Near-expiry / expired packs (pro rata)", "Claim rate", "Claim window"],
                      "rows": table_rows},
            "cfas_short": short, "stockists": n_stk, "stockists_not_offered": n_over, "stockists_capped": n_cap,
            "evidence": ev, "clauses": [_clause("review"), _clause("fresh"), _clause("supply"), _clause("4.5"),
                                        _clause("7.1")]}


def _supplied(cnfs: list[str], supplied: dict) -> str:
    """'N01 supplied 0% of paid orders, N02 0%, S01 33%': the real share, not just 'under 90%'."""
    parts = [f"{c.replace('CF-', '')} {supplied.get(c)}%" for c in cnfs]
    return (parts[0].replace(" ", " supplied ", 1) + " of paid orders" + "".join(f", {p}" for p in parts[1:])) if parts else ""


CAUSES: dict[str, str] = {}   # sku_code -> cause named on its card (filled by explain_call)

LEVER = {
    "shelf life": f"Cause: older stock. Lever: fill scheme orders only from batches with at least {C.FRESH_MONTHS_LEFT} "
                  "months' shelf life left.",
    "loading": "Cause: heavier loading. Lever: the 2.5-month stock check (§4.5) before accepting each scheme order.",
    "both": "Cause: heavy loading on stock with too little shelf life left. Levers: the 2.5-month stock check (§4.5) "
            f"and the {C.FRESH_MONTHS_LEFT}-month freshness rule, together.",
}


def _cause_text(focus, closed: pd.DataFrame, life: float, dec_cnf: dict, dec_label: str) -> tuple[str, list[str]]:
    """Why the SKU's scheme stock came back high, always naming a cause (rules.cause_call): the trend across the closed
    quarter-ends first, then like-for-like pairs for the worst quarter, then where the stock went. The tool states the
    evidence and the call; it never asks the team to go and find it."""
    name = lambda q: label(q.code).split(" (")[0]
    f = name(focus)
    pct = lambda v: f"{_g(v)}%"
    closed = closed.dropna(subset=["load_median"])
    peers = closed[closed.code != focus.code]
    st = rules.rank_corr(list(closed.months_left), list(closed.rate.astype(float)))
    lt = rules.rank_corr(list(closed.load_median), list(closed.rate.astype(float)))
    evidence = []
    shelf_pair = load_pair = False
    if st is not None and st <= -C.TREND_RANK_CORR:
        s = closed.sort_values("months_left")
        evidence.append("Across the closed quarter-ends, the rate falls as shelf life left at invoice rises: "
                        + ", ".join(f"{name(q)} {q.months_left:g} months {pct(q.rate)}{'' if q.complete else ' to date'}"
                                   for q in s.itertuples()) + ".")
    if lt is not None and lt >= C.TREND_RANK_CORR:
        s = closed.sort_values("load_median")
        evidence.append("Across the closed quarter-ends, the rate rises with loading: "
                        + ", ".join(f"{name(q)} {q.load_median:g}x {pct(q.rate)}{'' if q.complete else ' to date'}"
                                   for q in s.itertuples()) + ".")
    if not evidence and not peers.empty:
        lp = peers.loc[(peers.load_median - focus.load_median).abs().idxmin()]
        sp = peers.loc[(peers.months_left - focus.months_left).abs().idxmin()]
        shelf_pair = rules.older_stock(focus.months_left, lp.months_left) and rules.rate_gap(focus.rate, lp.rate)
        load_pair = rules.heavier_loading(focus.load_median, sp.load_median) and rules.rate_gap(focus.rate, sp.rate)
        if shelf_pair:
            evidence.append(f"Against {name(lp)}, loaded about the same ({lp.load_median:g}x against {focus.load_median:g}x), "
                            f"{f} stock had {round(lp.months_left - focus.months_left, 1):g} months less shelf life left "
                            f"({focus.months_left:g} against {lp.months_left:g}) and came back at {pct(focus.rate)} "
                            f"against {pct(lp.rate)}.")
        if load_pair:
            evidence.append(f"Against {name(sp)}, with about the same shelf life left ({sp.months_left:g} months against "
                            f"{focus.months_left:g}), {f} was loaded at {focus.load_median:g}x against "
                            f"{sp.load_median:g}x and came back at {pct(focus.rate)} against {pct(sp.rate)}.")
    cause = rules.cause_call(st, lt, shelf_pair, load_pair)
    by = sorted(dec_cnf.items(), key=lambda kv: -kv[1])
    top = by[0][0].replace("CF-", "") if by else None
    if cause == "where it went":
        lead = (f"Cause: where the stock went. Shelf life and loading do not separate {f} from the other quarter-ends; "
                f"{dec_label} claims sit at {top} ({pct(by[0][1])}) against {by[-1][0].replace('CF-', '')} "
                f"({pct(by[-1][1])}). Lever: the stock checks at {top} first." if by else
                "Cause: shelf life and loading do not separate the quarter-ends, and there is no C&F split to show.")
        out = [lead]
    else:
        out = [" ".join(evidence + [LEVER[cause]])]
    if by and cause != "where it went":
        out.append(f"Where: by C&F, {dec_label} scheme stock came back at "
                   + ", ".join(f"{c.replace('CF-', '')} {pct(v)}" for c, v in by) + f". Start the stock checks at {top}.")
    return cause, out


def _others_text(others: pd.DataFrame) -> str:
    return ", ".join(f"{label(q.code).split(' (')[0]} {_g(q.rate)}%" for q in others.itertuples())


def explain_call(sku_code: str, call: str, decr, others: pd.DataFrame, pattern: str | None, short: list[str],
                 n_cfa: int, n_over: int, n_stk: int, supplied: dict, life: float = float("nan"),
                 dec_cnf: dict | None = None, n_cap: int = 0) -> tuple[str, list[str]]:
    """The proposal in plain words: keep with checks, what to do, and whether the claim rate needs a review."""
    cfas = ", ".join(c.replace("CF-", "") for c in short)
    dec_label = None if decr is None else label(decr.code)
    dec_short = None if decr is None else dec_label.split(" (")[0]
    fresh = (f"fill {NEXT_SHORT} scheme orders only from batches with at least {C.FRESH_MONTHS_LEFT} months' shelf life "
             f"left on {_day(C.DEC_WINDOW_OPENS)} (never under 60%, §7.1)")
    supply = (f"send stock first to the C&Fs that were short on the {SEP} scheme ({_supplied(short, supplied)})"
              if short and len(short) < n_cfa else
              f"allocate stock before the scheme opens, because every C&F was short on the {SEP} scheme "
              f"({_supplied(short, supplied)})" if short else "")
    warn = "; ".join(x for x in [
        f"do not offer it to the {n_over} stockist{'s' if n_over != 1 else ''} estimated to hold over "
        f"{C.COVER_LIMIT_MONTHS} months' stock on {_day(C.DEC_WINDOW_OPENS)}" if n_over else "",
        f"accept the {n_cap} stockists who over-ordered last December only up to the order that keeps them within "
        f"{C.COVER_LIMIT_MONTHS} months" if n_cap else ""] if x)
    warn = warn + "; list below" if warn else ""
    todo = [x for x in [fresh, supply, warn] if x]
    then = "To do: " + "; ".join(todo) + "."
    cmp = _others_text(others)

    if decr is None:
        why = ("Why keep: no December scheme stock of this SKU has reached its near-expiry window yet, so its claim "
               "rate cannot be tested.")
    else:
        why = (f"Claim rate: {rate_text(decr)} of the packs stockists bought on the {dec_label} scheme came back as "
               f"near-expiry or expired claims" + (f"; other quarter-end schemes whose claim window has closed: {cmp}."
                                                  if cmp else "; no other quarter-end scheme has finished its claim window."))
    if pattern is None:
        headline = ("Proposed: keep only if stock is allocated" if call.startswith("Keep only if") else
                    f"Proposed: keep, sending stock first to {cfas}" if short else "Proposed: keep")
        headline += f"; not offered to {n_over} stockist{'s' if n_over != 1 else ''}" if n_over else ""
        headline += f"; cap {n_cap} stockists' orders" if n_cap else ""
        if decr is not None:
            why += f" Under the {_g(C.REVIEW_IF_DEC_RATE)}% review limit."
        return headline, [why, then]

    review = []
    if pattern == "december":
        headline = (f"Proposed: keep with checks; review: {dec_short} scheme stock came back at {_g(decr.rate)}%"
                    + (f", against at most {_g(others.rate.max())}% on other quarter-ends" if cmp else ""))
        review.append("Review: December stands out for this SKU, but only one December can be measured, so this is "
                      "weak evidence that December schemes return badly as a rule.")
    elif pattern == "every quarter-end":
        headline = (f"Proposed: keep with checks; review its scheme for every quarter-end ({_g(C.REVIEW_IF_DEC_RATE)}% "
                    "or more on other quarter-ends too)")
        review.append("Review: this SKU's scheme stock comes back at 8% or more on other quarter-ends too, so the problem "
                      "is not December. The cause and its lever follow.")
    else:
        headline = f"Proposed: keep with checks; review: {dec_short} scheme stock came back at {_g(decr.rate)}%"
        review.append("Review: no other quarter-end scheme of this SKU has finished its claim window, so December "
                      "cannot be compared yet.")
    closed = pd.concat([others, decr.to_frame().T]) if decr.complete else others
    for col in ("rate", "months_left", "load_median"):
        closed[col] = closed[col].astype(float)
    focus = (closed.loc[closed.rate.idxmax()] if pattern == "every quarter-end" and len(closed) > 1 else decr)
    cause, lines = _cause_text(focus, closed if decr.complete or pattern == "every quarter-end"
                               else pd.concat([closed, decr.to_frame().T]).astype({"rate": float}), life,
                               dec_cnf or {}, dec_short)
    review += lines
    CAUSES[sku_code] = cause
    if not decr.complete:
        review.append(f"The {dec_short} rate is to date and will rise: its last claim window closes "
                      f"{_day(decr.closes)}.")
    if pattern != "every quarter-end":
        review.append(f"If the National Sales Manager wants to be cautious: dropping it from the {NEXT} scheme is "
                      "defensible, as a precaution, not as proof.")
    nxt = next_dec_window(sku_code)
    if nxt is not None:
        review.append(f"Re-check when {DEC_LAST} scheme stock reaches its near-expiry window, from {_day(nxt)}"
                      + (": the first test of whether December repeats." if pattern != "every quarter-end" else "."))
    return headline, [why] + review + [then]


def _call_text(r) -> str:
    if r.not_offered:
        return "Not offered on this SKU"
    if r.dec_over:
        return f"Can take it, up to {r.max_order:,} paid packs"
    return "Can take it"


def warning_result(sku_code: str | None = None, stockist_code: str | None = None) -> dict:
    """The Regional Sales Manager's list for the Dec 2026 scheme: stockist-SKU lines not offered (estimated stock over
    2.5 months when the window opens) and lines that over-ordered last December, each with its order limits."""
    w = stock_position()
    w = w[w.not_offered | w.dec_over]
    if sku_code:
        w = w[w.sku_code == sku_code]
    if stockist_code:
        w = w[w.stockist_code == stockist_code]
    w = w.sort_values(["not_offered", "sku_code", "dec_months"], ascending=[False, True, False])
    mins = {(r.stockist_code, r.sku_code): min_order(r.stockist_code, r.sku_code)[0] for r in w.itertuples()}
    gap = f"{w.months_to_window.iloc[0]:g}" if len(w) else ""
    ev = [{"file": "order_lines.csv · primary_sales.csv", "row": int(str(r.dec_rows).split("|")[0]) if r.dec_rows else None,
           "values": {"stockist_code": r.stockist_code, "stockist_name": _py(r.stockist_name), "city": _py(r.city),
                      "sku_code": r.sku_code, "cnf_code": r.cnf_code, "call": _call_text(r),
                      "sep_2026_scheme_packs_received": r.sep_received,
                      "normal_month_packs": r.normal_now,
                      "normal_month_from": ", ".join(f"{_month(m)}: {q}" for m, q in r.normal_from.items()),
                      f"est_stock_months_on_{pd.Timestamp(C.DEC_WINDOW_OPENS).strftime('%d_%b_%Y')}": r.est_months,
                      "dec_2025_order_months": r.dec_months, "first_bought": r.first_bought,
                      "minimum_order_paid_packs": mins[(r.stockist_code, r.sku_code)],
                      "largest_order_within_2_5_months_paid_packs": r.max_order,
                      "sales_rows": r.dec_rows or "none"}}
          for r in w.itertuples()]
    table = {"title": f"Stockist calls for the {NEXT_SHORT} scheme",
             "headers": ["Stockist", "Name", "City", "SKU", "C&F", "Call",
                         f"Est. stock on {_day(C.DEC_WINDOW_OPENS)} (months)", "Sep 2026 scheme packs received",
                         "Normal month (packs)", f"{DEC_LAST.split(' (')[0]} order (months)",
                         "Minimum order (paid packs)", "Largest order within 2.5 months (paid packs)"],
             "rows": [[r.stockist_code, _py(r.stockist_name) or "", _py(r.city) or "", r.sku_code, r.cnf_code,
                       _call_text(r), f"{r.est_months:g}" if r.est_months is not None else "-", f"{r.sep_received:,}",
                       f"{r.normal_now:,g}", f"{r.dec_months:g}" if r.dec_months is not None else "-",
                       f"{mins[(r.stockist_code, r.sku_code)]:,}",
                       f"{r.max_order:,}" if r.max_order is not None else "-"] for r in w.itertuples()]}
    no, cap = int(w.not_offered.sum()), int((~w.not_offered).sum())
    scope = " · ".join(x for x in [sku_code, stockist_code] if x) or "all scheme SKUs"
    parts = [f"Not offered to {no} stockist-SKU line{'s' if no != 1 else ''}" if no else "",
             f"{cap} line{'s' if cap != 1 else ''} that over-ordered last December can take it up to a 2.5-month order"
             if cap else ""]
    rec = ("; ".join(x for x in parts if x) if (no or cap) else
           f"Every stockist of this SKU can take the {NEXT_SHORT} scheme: none is estimated above "
           f"{C.COVER_LIMIT_MONTHS} months' stock, and none over-ordered last December")
    return {"kind": "stockist warning", "scope": scope, "recommendation": rec, "owner": OWNER_WARN, "checks": [],
            "reasons": [x for x, keep in [(f"Not offered: §4.5 says no scheme on an SKU to a stockist holding more than "
                        f"{C.COVER_LIMIT_MONTHS} months' stock. Estimated stock on {_day(C.DEC_WINDOW_OPENS)} = packs "
                        f"received on the {SEP} scheme (paid + free) less the stockist's normal month for each of the "
                        f"{gap} months from the end of the data, assuming it buys nothing more in October and November.",
                         no > 0),
                        (f"Up to a 2.5-month order: these stockists ordered more than {C.COVER_LIMIT_MONTHS} months of "
                        f"their normal month on the {DEC_LAST} scheme. The largest order keeps the stockist's stock, free "
                        f"packs included, within {C.COVER_LIMIT_MONTHS} months after it lands (a proposed reading of §4.5 "
                        "for order size, not policy). Stockists that first bought the SKU inside last December's base "
                        "months are left out: one or two months of purchases are too little to judge.", cap > 0),
                        (f"Normal month = average paid, non-scheme purchase in the 3 non-quarter-end months before: "
                        f"Aug, Jul and May 2026 for the stock estimate. Minimum order = 1.5x the average paid purchase "
                        f"over the latest 3 months in the data (Annexure B). All figures come from Pfizer's invoices; "
                        "a stockist's own stock count is not in the data.", no > 0 or cap > 0)] if keep],
            "table": table, "evidence": ev, "clauses": [_clause("4.5"), _clause("B")]}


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


def min_order(stockist_code: str, sku_code: str) -> tuple[int, str]:
    """Annexure B minimum scheme order for one stockist x SKU, and the months it is based on."""
    recent, months = _recent_paid()
    rp = recent[(recent.stockist_code == stockist_code) & (recent.sku_code == sku_code)]
    avg = rp.packs.sum() / C.MIN_ORDER_MONTHS
    return rules.min_scheme_order(avg), f"{_month(months[0])} to {_month(months[-1])}"


def stockist_sku_result(stockist_code: str, sku_code: str, stk: dict) -> dict:
    """Can this stockist take the coming scheme on this SKU? Decided on the data, never left to someone to check."""
    call, headline, first = _sku_call(sku_code)
    pos = stock_position()
    hit = pos[(pos.stockist_code == stockist_code) & (pos.sku_code == sku_code)]
    p = hit.iloc[0] if len(hit) else None
    bought = p is not None
    rec = rules.stockist_call(None if p is None else p.est_months, bought)
    minimum, span = min_order(stockist_code, sku_code)
    window = _day(C.DEC_WINDOW_OPENS)

    checks = [rules.check(f"SKU on the {NEXT_SHORT} circular", "4.1", True, f"{headline}. {first}")]
    reasons = []
    if not bought:
        checks.append(rules.check(f"Stock under {C.COVER_LIMIT_MONTHS} months", "4.5", True,
                                  f"{stockist_code} has bought none of {sku_code} from Pfizer, so it holds none of "
                                  "Pfizer's stock of it."))
    else:
        nf = ", ".join(f"{_month(m)} {q:,}" for m, q in p.normal_from.items())
        got = (f"it received {p.sep_received:,} packs on the {SEP} scheme" if p.sep_received else
               f"it received none on the {SEP} scheme" + (f" (its order of {p.sep_ordered_paid:,} paid packs was not "
                                                         "supplied)" if p.sep_ordered_paid else ""))
        detail = (f"Normal month {p.normal_now:,g} packs (paid, non-scheme: {nf}); {got}. "
                  + (f"Less {p.months_to_window:g} normal months to {window}, that leaves about {p.est_packs:,} packs = "
                     f"{p.est_months:g} months" if p.est_months is not None else
                     "No purchase in those months, so no stock is estimated")
                  + (f", over the {C.COVER_LIMIT_MONTHS}-month limit." if p.not_offered else
                     f", within the {C.COVER_LIMIT_MONTHS}-month limit."))
        checks.append(rules.check(f"Stock under {C.COVER_LIMIT_MONTHS} months on {window}", "4.5", not p.not_offered,
                                  detail))
        if p.dec_months is not None:
            if p.dec_reliable:
                reasons.append(f"Last December, on the {DEC_LAST} scheme, it ordered {p.dec_ordered_paid:,} paid packs = "
                               f"{p.dec_months:g} months of its normal month then ({p.dec_normal:g} packs)"
                               + (f", over {C.COVER_LIMIT_MONTHS}." if p.dec_over else "."))
            else:
                reasons.append(f"Last December's order ({p.dec_ordered_paid:,} paid packs, {p.dec_months:g} months of "
                               f"{p.dec_normal:g} packs) is not used: {stockist_code} first bought {sku_code} on "
                               f"{_day(p.first_bought)}, so that normal month rests on too little history. Its normal "
                               f"month now is {p.normal_now:,g} packs.")
        if not p.not_offered:
            reasons.append(f"Fill its order only from batches with at least {C.FRESH_MONTHS_LEFT} months' shelf life "
                           f"left on {window} (never under 60%, §7.1).")
            reasons.append(f"Minimum scheme order (Annexure B): {minimum:,} paid packs = {C.MIN_ORDER_MULTIPLE:g} x its "
                           f"average paid purchase, {span}.")
            if p.max_order is not None:
                reasons.append(f"Largest order that keeps it within {C.COVER_LIMIT_MONTHS} months' stock: "
                               f"{p.max_order:,} paid packs (free packs included in the stock; a proposed reading of "
                               "§4.5, not policy)." + (" It is below the minimum, so it can take the scheme only at "
                                                       "the minimum." if p.max_order < minimum else ""))
    sm = data.sku(sku_code)
    ev = [stk] + ([sm] if sm else [])
    if bought:
        ev.append({"file": "order_lines.csv · primary_sales.csv",
                   "row": int(str(p.dec_rows).split("|")[0]) if p.dec_rows else None,
                   "values": {"first_bought": p.first_bought, "normal_month_now": p.normal_now,
                              "normal_month_from": ", ".join(f"{_month(m)}: {q}" for m, q in p.normal_from.items()),
                              "sep_2026_scheme_paid_ordered": p.sep_ordered_paid,
                              "sep_2026_scheme_packs_received": p.sep_received,
                              f"est_stock_packs_on_{C.DEC_WINDOW_OPENS}": p.est_packs, "est_stock_months": p.est_months,
                              "dec_2025_order_paid": p.dec_ordered_paid, "dec_2025_months": p.dec_months,
                              "dec_2025_estimate_used": p.dec_reliable, "minimum_order": minimum,
                              "largest_order_within_2_5_months": p.max_order, "sales_rows": p.dec_rows or "none"}})
    return {"kind": "stockist sku", "stockist_code": stockist_code, "sku_code": sku_code, "tier": TIERS[sku_code],
            "product": sm["values"]["product_description"] if sm else None, "recommendation": rec,
            "sku_call": call, "bought_before": bought, "est_months": None if p is None else p.est_months,
            "min_order": minimum if bought else None, "max_order": None if p is None else p.max_order,
            "owner": OWNER_STK, "checks": checks, "reasons": reasons,
            "evidence": ev, "clauses": [_clause("4.1"), _clause("4.5"), _clause("B"), _clause("fresh")]}


ORDER = {"Not offered": 0, "Can take the scheme: estimated": 1, "Can take the scheme: it has": 2}


def stockist_results(stockist_code: str, sku_code: str | None) -> list[dict]:
    stk = data.stockist(stockist_code)
    if sku_code:
        return [stockist_sku_result(stockist_code, sku_code, stk)]
    cards = [stockist_sku_result(stockist_code, s, stk) for s in TIERS]
    never = sorted(c["sku_code"] for c in cards if not c["bought_before"])
    cards = [c for c in cards if c["bought_before"]]
    cards.sort(key=lambda c: (next(v for k, v in ORDER.items() if c["recommendation"].startswith(k)),
                              -(c["est_months"] or 0)))
    if never:
        cards.append({"kind": "stockist sku", "stockist_code": stockist_code, "checks": [], "owner": OWNER_STK,
                      "recommendation": f"Never bought {len(never)} of the {len(TIERS)} scheme SKUs",
                      "reasons": [f"{', '.join(never)}: it has bought none of these from Pfizer, so it holds no "
                                  f"Pfizer stock of them and can take the scheme on them (minimum order 0)."],
                      "evidence": [stk], "never_bought": never})
    return cards


def _plain(o):
    """numpy / pandas scalars -> plain Python, so the API can return the cards as JSON."""
    import numpy as np
    if isinstance(o, dict):
        return {k: _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    if o is pd.NA or (isinstance(o, float) and o != o):
        return None
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return None if np.isnan(o) else float(o)
    return o


def results(sku_code: str | None = None, stockist_code: str | None = None) -> list[dict]:
    return _plain(_results(sku_code, stockist_code))


def _results(sku_code: str | None = None, stockist_code: str | None = None) -> list[dict]:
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
    return out + [warning_result(sku_code, stockist_code)]


def sku_result_rate(sku_code: str) -> float | None:
    d = last_december(rate_rows(sku_code))
    return None if d is None else float(d.rate)


CAUSE_WORDS = {"shelf life": "older stock (freshness rule)", "loading": "heavier loading (2.5-month check)",
               "both": "heavy loading on short-dated stock (both checks)",
               "where it went": "concentrated at one C&F (stock checks there first)"}


def open_december(sku_codes: list[str]) -> list[tuple[str, float, pd.Timestamp]]:
    """SKUs whose last measurable December's claim window is still open: (sku, rate to date, window closes), by date.
    Their rate can still rise, so the review call is re-run once the window closes and that data is loaded."""
    out = []
    for k in sku_codes:
        d = last_december(rate_rows(k))
        if d is not None and not d.complete:
            out.append((k, float(d.rate), d.closes))
    return sorted(out, key=lambda x: (x[2], x[0]))


def recheck_text(rows: list[tuple[str, float, pd.Timestamp]]) -> str:
    if not rows:
        return ""
    limit = round(100 * C.REVIEW_IF_DEC_RATE)
    items = "; ".join(f"{k} {_g(r)}% to date, closes {_day(c)}" for k, r, c in rows)
    return (f"Re-check after the claim windows close: {len(rows)} SKU{'s' if len(rows) > 1 else ''} with December "
            f"scheme stock still in its claim window ({items}). These rates can still rise; once the claims to the "
            f"closing date are loaded, any SKU at {limit}% or more is reviewed.")


def summary(res: list[dict]) -> str:
    """One paragraph for the top of the screen, from the results only: the proposal, why, and who decides."""
    if any(r["kind"] == "stockist sku" for r in res):
        return stockist_summary(res)
    skus = [r for r in res if r["kind"] == "scheme sku"]
    warn = next((r for r in res if r["kind"] == "stockist warning"), None)
    parts = []
    if len(skus) > 1:
        alloc = [r["sku_code"] for r in skus if r["call"].startswith("Keep only if")]
        first = [r["sku_code"] for r in skus if r["cfas_short"] and not r["call"].startswith("Keep only if")]
        dec = [r for r in skus if r["review"] == "december"]
        every = [r for r in skus if r["review"] == "every quarter-end"]
        none = [r for r in skus if r["review"] == "no comparison"]
        flagged = dec + every + none
        codes = sorted({c for r in flagged for c in r.get("dec_codes", ())})
        ids = lambda rs: ", ".join(r["sku_code"] for r in rs)
        parts.append(f"Proposal for the {NEXT} scheme: keep all {len(skus)} SKUs, with checks on every order: fill "
                     f"only from batches with at least {C.FRESH_MONTHS_LEFT} months' shelf life left on "
                     f"{_day(C.DEC_WINDOW_OPENS)}; no scheme to stockists estimated above {C.COVER_LIMIT_MONTHS} "
                     f"months' stock that day, and orders from stockists who over-ordered last December capped at "
                     f"{C.COVER_LIMIT_MONTHS} months (§4.5); send stock first to the C&Fs that were short on the {SEP} scheme."
                     + (f" Keep {', '.join(alloc)} only if stock is allocated first: every C&F was short." if alloc else "")
                     + (f" For {', '.join(first)}, send stock first to the C&Fs that were short." if first else ""))
        if flagged:
            parts.append(f"Review {len(flagged)} SKUs whose {_which(codes)} scheme stock came back at "
                         f"{round(100 * C.REVIEW_IF_DEC_RATE):g}% or more:"
                         + (f" December stands out for {ids(dec)} (one December only: weak evidence; dropping is a "
                            "precaution, not proof)." if dec else "")
                         + (f" {ids(every)} also came back at {round(100 * C.REVIEW_IF_DEC_RATE):g}% or more on other "
                            "quarter-ends, so the problem is not December." if every else "")
                         + (f" {ids(none)} cannot be compared yet." if none else "")
                         + " Cause, from the data: " + "; ".join(
                             f"{r['sku_code']} {CAUSE_WORDS[r['cause']]}" for r in flagged if r.get("cause")) + "."
                         + f" Re-check each when its {DEC_LAST} scheme stock reaches its near-expiry window.")
        again = recheck_text(open_december([r["sku_code"] for r in skus]))
        if again:
            parts.append(again)
    elif skus:
        r = skus[0]
        what = r["recommendation"].replace("Proposed: ", "")
        parts.append(f"Proposal for {r['sku_code']} ({r['product']}): {what}. " + " ".join(r["reasons"]))
        again = recheck_text(open_december([r["sku_code"]]))
        if again:
            parts.append(again)
    if warn and (len(skus) != 1):
        parts.append(f"Stockists: {warn['recommendation'][0].lower() + warn['recommendation'][1:]} (estimated stock "
                     f"on {_day(C.DEC_WINDOW_OPENS)} from Pfizer's invoices; list below).")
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
        bits += [ch["detail"] for ch in c["checks"][1:]]
        bits += c["reasons"]
        return " ".join(bits) + " Who acts: the Regional Sales Manager applies §4.5 on these figures."
    group = lambda k: [c["sku_code"] for c in cards if c["recommendation"].startswith(k)]
    parts = [f"{who} on the {NEXT} scheme:"]
    for k, text in [("Not offered", f"Not offered (estimated stock over {C.COVER_LIMIT_MONTHS} months on "
                                     f"{_day(C.DEC_WINDOW_OPENS)})"),
                    ("Can take", f"Can take it (estimated stock within {C.COVER_LIMIT_MONTHS} months)")]:
        if group(k):
            parts.append(f"{text}: {', '.join(group(k))}.")
    never = next((r["never_bought"] for r in res if r.get("never_bought")), [])
    if never:
        parts.append(f"Never bought, so can take it: {', '.join(never)}.")
    parts.append("Who acts: the Regional Sales Manager applies §4.5 on these figures.")
    return " ".join(parts)
