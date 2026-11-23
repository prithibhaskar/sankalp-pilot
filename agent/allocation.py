"""Allocation and returns to the CDC (allocation_check lane). Same rules as analysis/p2_allocation.py.

Two questions, two owners (C&F agreement SC-AGR-CF-003, Schedule 2):
  1. Is each C&F's allocation share still right?   Demand Planning sets shares (Sch 2 §2.2). The Head of Supply Chain's
     rule: shares follow ORDERS (incl. free packs). The current split is not in the data, so it is estimated as each
     C&F's share of stock inflow (supplied + change in stock) over H1 FY27.
  2. What should go back to the CDC?               No C&F-to-C&F transfer; a return to the CDC needs the Regional
     Distribution Manager's request and the Head of Supply Chain's approval (Sch 2 §2.5). Candidate = stock above 2
     months' cover, only batches that keep >= 60% shelf life once back at the CDC (§7.1), and only when another C&F is
     out of that SKU.
Code only, no model. Every number is computed here; thresholds in config.py, yes/no rules in agent/rules.py.
"""
from functools import lru_cache

import pandas as pd

import config as C
from agent import data, rules

CNF_NAMES = {"CF-E01": "Kolkata", "CF-N01": "Gurugram", "CF-N02": "Lucknow", "CF-S01": "Chennai",
             "CF-S02": "Hyderabad", "CF-W01": "Bhiwandi"}
OWNER_SHARE = "Demand Planning sets shares; a C&F asks for a mid-year change through the Regional Distribution Manager"
OWNER_RETURN = "Regional Distribution Manager requests; Head of Supply Chain approves (Sch 2 §2.5)"


def name(c: str) -> str:
    return f"{c} {CNF_NAMES.get(c, '')}".strip()


def _month(d) -> str:
    return pd.Timestamp(d).strftime("%b %Y")


def _crore(v: float) -> str:
    return f"₹{v / 1e7:.2f} cr" if v >= 1e6 else f"₹{v / 1e5:.1f} lakh"


def _clause(key: str) -> dict:
    return {"clause": C.CLAUSES[key][0], "text": C.CLAUSES[key][1]}


# ---------- 1. shares ----------
def flag_repeat_orders(ol: pd.DataFrame) -> pd.Series:
    """Same rule as analysis/common.py: a short line whose previous order of that stockist and SKU was also short is a
    re-order (Sch 2 §2.4: the stockist reorders), counted once as the original order."""
    o = ol.sort_values(["stockist_code", "sku_code", "invoice_date", "order_line"])
    short = o.unfilled_qty > 0
    prev = short.groupby([o.stockist_code, o.sku_code]).shift(1).fillna(False).astype(bool)
    return (short & prev).reindex(ol.index)


@lru_cache(maxsize=None)
def shares(sku_code: str | None = None) -> pd.DataFrame:
    """Per C&F over H1 FY27: share of orders (incl. free), of orders with re-orders counted once, of stock inflow
    (the current split, estimated) and of average stock on hand."""
    ol, ss = data.table("order_lines"), data.table("snapshot_by_batch")
    h = ol[(ol.invoice_date >= C.ALLOC_FROM) & (ol.invoice_date <= C.ALLOC_TO)]
    if sku_code:
        h, ss = h[h.sku_code == sku_code], ss[ss.sku_code == sku_code]
    rep = flag_repeat_orders(ol).reindex(h.index)
    t = pd.DataFrame({"orders": h.groupby("cnf_code").ordered_qty.sum(),
                      "orders_no_reorders": h[~rep].groupby("cnf_code").ordered_qty.sum(),
                      "supplied": (h.invoiced_qty + h.free_qty).groupby(h.cnf_code).sum(),
                      "order_lines": h.groupby("cnf_code").size()})
    st = ss.groupby(["snapshot_date", "cnf_code"]).qty_on_hand_packs.sum().unstack().fillna(0)
    start = pd.Timestamp(C.ALLOC_FROM) - pd.Timedelta(days=1)
    in_period = st[(st.index > start) & (st.index <= C.ALLOC_TO)]
    t["stock_start"] = st.loc[start] if start in st.index else 0
    t["stock_end"] = st.loc[pd.Timestamp(C.ALLOC_TO)]
    t["inflow"] = t.supplied + t.stock_end - t.stock_start
    t["avg_stock"] = in_period.mean()
    t = t.fillna(0)
    for c in ["orders", "orders_no_reorders", "inflow", "avg_stock"]:
        t[f"{c}_%"] = (100 * t[c] / t[c].sum()).round(1) if t[c].sum() else 0.0
    t["snapshots"] = len(in_period)
    return t


# ---------- 2. stock cover and returns ----------
@lru_cache(maxsize=None)
def cover() -> pd.DataFrame:
    """C&F x SKU on every snapshot date: stock, monthly outward, months of cover, out of stock."""
    ss, sk = data.table("snapshot_by_batch"), data.table("sku_master")
    g = ss.groupby(["snapshot_date", "cnf_code", "sku_code"]).agg(
        qty=("qty_on_hand_packs", "sum"), outward=("avg_monthly_outward_packs_sku", "first")).reset_index()
    g["cover_m"] = g.qty / g.outward.where(g.outward > 0)
    g["out_of_stock"] = g.qty == 0
    return g.merge(sk[["sku_code", "pts_inr", "shelf_life_months", "product_description"]], on="sku_code")


@lru_cache(maxsize=None)
def returns(snapshot: str | None = None) -> pd.DataFrame:
    """C&F x SKU above 2 months' cover on one snapshot (default: the latest): excess, the part that can go back
    (freshest batches first, each keeping >= 60% shelf life after the return), and which C&Fs are out of that SKU."""
    cv = cover()
    when = pd.Timestamp(snapshot) if snapshot else cv.snapshot_date.max()
    day = cv[cv.snapshot_date == when]
    out = day[day.out_of_stock].groupby("sku_code").cnf_code.apply(list).to_dict()
    ss = data.table("snapshot_by_batch")
    ss = ss[(ss.snapshot_date == when) & ss.batch_no.notna() & (ss.qty_on_hand_packs > 0)]
    unfilled = _unfilled_in_month(when)
    rows = []
    for r in day.itertuples():
        excess = rules.excess_over_cover(r.qty, r.outward)
        if excess <= 0:
            continue
        b = ss[(ss.cnf_code == r.cnf_code) & (ss.sku_code == r.sku_code)].sort_values("expiry_date", ascending=False)
        b = b.assign(ok=[rules.returnable_batch(e.date(), when.date(), r.shelf_life_months) for e in b.expiry_date])
        left, picked = excess, []
        for x in b[b.ok].itertuples():          # freshest first: older batches stay to be sold first (FEFO)
            if left <= 0:
                break
            q = min(left, x.qty_on_hand_packs)
            picked.append((x.batch_no, x.expiry_date.date().isoformat(), int(q), str(x.src_rows)))
            left -= q
        returnable = excess - max(left, 0)
        short = [c for c in out.get(r.sku_code, []) if c != r.cnf_code]
        rows.append({"snapshot_date": when.date().isoformat(), "cnf_code": r.cnf_code, "sku_code": r.sku_code,
                     "product": r.product_description, "qty": int(r.qty), "outward": int(r.outward),
                     "cover_m": round(float(r.cover_m), 1), "excess": int(round(excess)),
                     "excess_value": float(excess * r.pts_inr), "returnable": int(round(returnable)),
                     "returnable_value": float(returnable * r.pts_inr), "batches": picked,
                     "short_cnfs": short, "short_unfilled": {c: unfilled.get((c, r.sku_code), 0) for c in short},
                     "call": rules.return_call(excess, returnable, short)})
    return pd.DataFrame(rows)


def _unfilled_in_month(when: pd.Timestamp) -> dict:
    """Paid packs ordered but not supplied, per C&F x SKU, in the snapshot's month: the unmet orders."""
    ol = data.table("order_lines")
    m = ol[ol.invoice_date.dt.to_period("M") == when.to_period("M")]
    return m.groupby(["cnf_code", "sku_code"]).unfilled_qty.sum().round().astype(int).to_dict()


@lru_cache(maxsize=None)
def short_and_long() -> pd.DataFrame:
    """Every snapshot: SKU out of stock at one C&F while another holds more than 2 months' cover."""
    cv = cover()
    s = cv[cv.out_of_stock][["snapshot_date", "sku_code", "cnf_code"]]
    lg = cv[cv.cover_m > C.RETURN_ABOVE_MONTHS][["snapshot_date", "sku_code", "cnf_code"]]
    return s.merge(lg, on=["snapshot_date", "sku_code"], suffixes=("_short", "_long"))


# ---------- results ----------
def share_result(cnf: str, t: pd.DataFrame, sku_code: str | None) -> dict:
    r = t.loc[cnf]
    call = rules.share_call(r["orders_%"], r["inflow_%"])
    gap = round(r["orders_%"] - r["inflow_%"], 1)
    whose = f"{name(cnf)}'s stockists"
    head = {"Raise": f"Raise the share to {r['orders_%']:g}% from about {r['inflow_%']:g}%",
            "Lower": f"Lower the share to {r['orders_%']:g}% from about {r['inflow_%']:g}%",
            "Keep": f"Keep the share (about {r['inflow_%']:g}%, orders {r['orders_%']:g}%)"}[call]
    period = f"{_month(C.ALLOC_FROM)} to {_month(C.ALLOC_TO)} (H1 FY27)"
    of = f"{sku_code} orders" if sku_code else "orders"
    reasons = [f"Why: {whose} placed {r['orders_%']:g}% of all {of} in {period}, but it received about "
               f"{r['inflow_%']:g}% of the stock sent to C&Fs ({'+' if gap > 0 else ''}{gap:g} points). Shares follow "
               "orders."]
    if abs(r["avg_stock_%"] - r["orders_%"]) >= 3:
        reasons.append(f"It held {r['avg_stock_%']:g}% of C&F stock on average over the period, against "
                       f"{r['orders_%']:g}% of orders.")
    if abs(r["orders_no_reorders_%"] - r["orders_%"]) >= 0.5:
        reasons.append(f"Its orders include re-orders of lines that were not filled (Sch 2 §2.4: the stockist "
                       f"reorders). Counting each re-order chain once, its share is {r['orders_no_reorders_%']:g}%.")
    reasons.append("The current split is estimated from the data (stock supplied plus change in stock): the planning "
                   "workbook is not in the extracts.")
    checks = [rules.check("Share of stock received vs share of orders", "S2.2", call == "Keep",
                          f"orders {r['orders_%']:g}%, stock received about {r['inflow_%']:g}%, "
                          f"average stock held {r['avg_stock_%']:g}%")]
    ev = [{"file": "order_lines.csv · snapshot_by_batch.csv", "row": None,
           "values": {"cnf_code": cnf, "period": period, **({"sku_code": sku_code} if sku_code else {}),
                      "order_lines": int(r.order_lines), "packs_ordered_incl_free": int(r.orders),
                      "orders_%": r["orders_%"], "orders_reorders_once_%": r["orders_no_reorders_%"],
                      "packs_supplied_incl_free": int(r.supplied), "stock_start": int(r.stock_start),
                      "stock_end": int(r.stock_end), "stock_received_%": r["inflow_%"],
                      f"avg_stock_{int(r.snapshots)}_month_ends_%": r["avg_stock_%"]}}]
    return {"kind": "allocation share", "cnf_code": cnf, "sku_code": sku_code, "share_call": call,
            "recommendation": head, "owner": OWNER_SHARE, "checks": checks, "reasons": reasons, "evidence": ev,
            "clauses": [_clause("S2.2"), _clause("S2.4")]}


def return_result(cnf: str | None, sku_code: str | None) -> dict:
    rt = returns()
    if rt.empty:
        rt = pd.DataFrame(columns=["cnf_code", "sku_code", "call"])
    if cnf:
        rt = rt[rt.cnf_code == cnf]
    if sku_code:
        rt = rt[rt.sku_code == sku_code]
    when = cover().snapshot_date.max()
    go = rt[rt.call == "Request a return to the CDC"]
    scope = " · ".join(x for x in [name(cnf) if cnf else None, sku_code] if x) or "all C&Fs"
    val = go.returnable_value.sum() if len(go) else 0
    rec = (f"Request {len(go)} return{'s' if len(go) != 1 else ''} to the CDC ({_crore(val)} at PTS)" if len(go) else
           "No return to the CDC needed on this stock")
    n = len(rt)
    reasons = [f"Stock on {when.strftime('%d %b %Y')}, the latest count. " +
               (f"Above {C.RETURN_ABOVE_MONTHS} months' cover: {n} C&F-SKU line{'s' if n != 1 else ''}, "
                f"{_crore(rt.excess_value.sum())} at PTS." if n else
                f"Nothing here is above {C.RETURN_ABOVE_MONTHS} months' cover.")]
    for call, why in [("Request a return to the CDC",
                       f"Return requests: another C&F is out of the SKU. Only batches that keep at least "
                       f"{C.MIN_RSL_SHARE:.0%} shelf life after the {C.RETURN_DAYS}-day return go back, freshest first, "
                       "so the C&F keeps its older batches to sell first."),
                      ("Above 2 months, no C&F out of stock: no return needed now",
                       f"No return: no C&F is out of these SKUs. The next monthly top-up to {C.TOP_UP_MONTHS} months "
                       "should send them little or nothing (Sch 2 §2.2)."),
                      ("Cannot return: under 60% shelf life after the move",
                       f"Cannot return: every batch above the limit would have under {C.MIN_RSL_SHARE:.0%} shelf life by "
                       "the time it is back at the CDC (§7.1); sell it locally first.")]:
        n = int((rt.call == call).sum())
        if n:
            amount = rt[rt.call == call].returnable_value.sum() if call.startswith("Request") else \
                rt[rt.call == call].excess_value.sum()
            label, rest = why.split(": ", 1)
            reasons.append(f"{label} ({n} line{'s' if n != 1 else ''}, {_crore(amount)}): {rest}")
    ev = []
    rank = {"Request a return to the CDC": 0, "Cannot return: under 60% shelf life after the move": 1}
    rt = rt.assign(_rank=[rank.get(c, 2) for c in rt.call]) if len(rt) else rt
    for r in (rt.sort_values(["_rank", "excess_value"], ascending=[True, False]) if len(rt) else rt).itertuples():
        rows = "|".join(b[3] for b in r.batches)
        ev.append({"file": "snapshot_by_batch.csv", "row": int(rows.split("|")[0].split(";")[0]) if rows else None,
                   "values": {"cnf_code": name(r.cnf_code), "sku_code": r.sku_code, "product": r.product,
                              "what_to_do": r.call, "stock_packs": r.qty, "outward_per_month": r.outward,
                              "months_of_cover": r.cover_m, f"above_{C.RETURN_ABOVE_MONTHS}_months_packs": r.excess,
                              "can_go_back_packs": r.returnable, "can_go_back_value": _crore(r.returnable_value),
                              "batches_to_return": ", ".join(f"{b[0]} (exp {b[1]}): {b[2]}" for b in r.batches) or "none",
                              "out_of_stock_at": ", ".join(f"{name(c)} ({u} packs unfilled in {when.strftime('%b %Y')})"
                                                           for c, u in r.short_unfilled.items()) or "none",
                              "snapshot_rows": rows or "none"}})
    return {"kind": "allocation return", "scope": scope, "recommendation": rec, "owner": OWNER_RETURN, "checks": [],
            "reasons": reasons, "evidence": ev, "returns": int(len(go)),
            "clauses": [_clause("S2.5"), _clause("7.1"), _clause("S2.2")]}


def short_result(cnf: str, sku_code: str | None) -> dict | None:
    """For one C&F: the SKUs it is out of on the latest count, and the returns elsewhere that could refill them."""
    cv = cover()
    when = cv.snapshot_date.max()
    day = cv[(cv.snapshot_date == when) & (cv.cnf_code == cnf) & cv.out_of_stock]
    if sku_code:
        day = day[day.sku_code == sku_code]
    if day.empty:
        return None
    rt = returns()
    unfilled = _unfilled_in_month(when)
    ev, covered = [], 0
    for r in day.sort_values("sku_code").itertuples():
        src = rt[(rt.sku_code == r.sku_code) & (rt.call == "Request a return to the CDC")] if len(rt) else rt
        src = src[[cnf in x for x in src.short_cnfs]] if len(src) else src
        covered += bool(len(src))
        ev.append({"file": "snapshot_by_batch.csv · order_lines.csv", "row": None,
                   "values": {"sku_code": r.sku_code, "product": r.product_description, "stock_packs": 0,
                              "outward_per_month": int(r.outward),
                              f"unfilled_paid_packs_{when.strftime('%b_%Y')}": unfilled.get((cnf, r.sku_code), 0),
                              "returns_that_could_refill_it": ", ".join(
                                  f"{name(x.cnf_code)} {x.returnable} packs" for x in src.itertuples()) or "none"}})
    n = len(day)
    rec = f"Out of {n} SKU{'s' if n != 1 else ''} on {when.strftime('%d %b %Y')}; returns elsewhere can refill {covered}"
    reasons = [f"No C&F may send stock to another (Sch 2 §2.5): the stock comes back to the CDC from a C&F above "
               f"{C.RETURN_ABOVE_MONTHS} months' cover, then goes out with the next allocation. A return takes "
               f"10 to {C.RETURN_DAYS} days."]
    if n > covered:
        reasons.append(f"{n - covered} of these SKUs have no C&F above {C.RETURN_ABOVE_MONTHS} months to return from: "
                       "they need stock from the CDC in the next allocation.")
    return {"kind": "allocation short", "cnf_code": cnf, "sku_code": sku_code, "recommendation": rec,
            "owner": OWNER_RETURN, "checks": [], "reasons": reasons, "evidence": ev,
            "clauses": [_clause("S2.5"), _clause("S2.2")]}


def results(cnf_code: str | None = None, sku_code: str | None = None) -> list[dict]:
    cnf = (cnf_code or "").strip().upper() or None
    sku_code = (sku_code or "").strip().upper() or None
    if cnf and cnf not in CNF_NAMES:
        return [{"kind": "input", "cnf_code": cnf, "checks": [], "recommendation": "Not found", "owner": "user",
                 "evidence": [], "reasons": [f"{cnf} is not a C&F. The six are: "
                                             + ", ".join(name(c) for c in CNF_NAMES) + "."]}]
    if sku_code and data.sku(sku_code) is None:
        return [{"kind": "input", "sku_code": sku_code, "checks": [], "recommendation": "Not found", "owner": "user",
                 "evidence": [], "reasons": [f"{sku_code} is not in the SKU master."]}]
    t = shares(sku_code)
    cnfs = [cnf] if cnf else sorted(t.index, key=lambda c: -abs(t.loc[c, "orders_%"] - t.loc[c, "inflow_%"]))
    out = [share_result(c, t, sku_code) for c in cnfs]
    short = short_result(cnf, sku_code) if cnf else None
    return out + ([short] if short else []) + [return_result(cnf, sku_code)]


def summary(res: list[dict]) -> str:
    sh = [r for r in res if r["kind"] == "allocation share"]
    rt = next((r for r in res if r["kind"] == "allocation return"), None)
    parts = []
    if len(sh) > 1:
        raise_ = [f"{name(r['cnf_code'])}" for r in sh if r["share_call"] == "Raise"]
        lower = [f"{name(r['cnf_code'])}" for r in sh if r["share_call"] == "Lower"]
        what = f"for {sh[0]['sku_code']}" if sh[0]["sku_code"] else "across all SKUs"
        parts.append(f"Allocation shares {what}, H1 FY27: raise {', '.join(raise_) or 'none'}; "
                     f"lower {', '.join(lower) or 'none'}. Shares follow orders.")
    elif sh:
        r = sh[0]
        parts.append(f"{name(r['cnf_code'])}{' · ' + r['sku_code'] if r['sku_code'] else ''}: {r['recommendation']}. "
                     + r["reasons"][0])
    sh_ = next((r for r in res if r["kind"] == "allocation short"), None)
    if sh_:
        parts.append(f"Stock-outs: {sh_['recommendation']}.")
    if rt:
        parts.append(f"Returns from here: {rt['recommendation']}. " + " ".join(rt["reasons"]) if len(sh) == 1 else
                     f"Returns: {rt['recommendation']}. " + " ".join(rt["reasons"]))
    parts.append("Who decides: Demand Planning sets shares; the Head of Supply Chain approves each return to the CDC.")
    return " ".join(parts)
