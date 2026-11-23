"""Expiry watch (expiry_watch lane). Same rules as analysis/p4_p6_fefo_rsl.py and the F4 sizing in analysis/sizing.py.

Weekly, per Regional Distribution Manager region. Three questions:
  1. Is the C&F picking first-expiry-first-out?   C&F agreement 6.3. The oldest batch of each SKU six months ago should be
     gone; and how much was shipped while an older batch of the SKU sat on hand. Where FEFO is broken, an oldest-first
     pick list the Company can give the C&F in writing (6.3 allows a written batch instruction).
  2. Which batches are running out of shelf life?   Weekly alert at 70% shelf life left; under 60% a dispatch breaks
     §7.1 (flagged, not blocked); under 60 days the batch is blocked (Sch 2 §2.3). For each, whether it sells before
     those lines at the C&F's current outward if it is picked first.
  3. Which recent dispatches broke §7.1?            Invoices in the latest month below 60% shelf life.
Code only, no model. Thresholds in config.py, yes/no rules in agent/rules.py.
"""
from functools import lru_cache

import pandas as pd

import config as C
from agent import data, rules
from agent.allocation import CNF_NAMES, cover, name

OWNER_FEFO = "Head of Supply Chain instructs the C&F in writing (agreement 6.3); Regional Distribution Manager follows up"
OWNER_WATCH = "Regional Distribution Manager of the region (weekly)"
OWNER_DISPATCH = "Regional Distribution Manager; the stockist may refuse short-dated stock (§7.1)"


def _lakh(v: float) -> str:
    return f"₹{v / 1e7:.2f} cr" if v >= 1e7 else f"₹{v / 1e5:.1f} lakh"


def _clause(key: str) -> dict:
    return {"clause": C.CLAUSES[key][0], "text": C.CLAUSES[key][1]}


def _d(ts) -> str:
    return pd.Timestamp(ts).strftime("%d %b %Y")


# ---------- 2. batches on the latest count ----------
@lru_cache(maxsize=None)
def batches() -> pd.DataFrame:
    """Every batch at every C&F on the latest count, oldest expiry first per C&F x SKU, with shelf life left and how
    much of it will not sell before 60% shelf life / the 60-day block at current outward, if picked first."""
    ss, sk = data.table("snapshot_by_batch"), data.table("sku_master")
    when = ss.snapshot_date.max()
    b = ss[(ss.snapshot_date == when) & ss.batch_no.notna() & (ss.qty_on_hand_packs > 0)]
    b = b.merge(sk[["sku_code", "product_description", "shelf_life_months", "pts_inr"]], on="sku_code")
    b = b.sort_values(["cnf_code", "sku_code", "expiry_date"]).reset_index(drop=True)
    on = when.date()
    b["days_left"] = (b.expiry_date - when).dt.days
    b["rsl"] = [rules.rsl_share(e.date(), on, m) for e, m in zip(b.expiry_date, b.shelf_life_months)]
    b["status"] = [rules.batch_status(e.date(), on, m) for e, m in zip(b.expiry_date, b.shelf_life_months)]
    b["value"] = b.qty_on_hand_packs * b.pts_inr
    b["cum_qty"] = b.groupby(["cnf_code", "sku_code"]).qty_on_hand_packs.cumsum()
    out = b.avg_monthly_outward_packs_sku.clip(lower=0)
    days_to_60 = (b.rsl - C.MIN_RSL_SHARE) * b.shelf_life_months * 30.44
    days_to_block = b.days_left - C.BLOCK_DAYS
    for col, days in [("short_dated_qty", days_to_60), ("write_off_qty", days_to_block)]:
        sellable = (out * days.clip(lower=0) / 30.44)
        b[col] = (b.cum_qty - sellable).clip(lower=0).clip(upper=b.qty_on_hand_packs).round()
    b["days_to_60"] = days_to_60.round()
    b["region"] = b.cnf_code.map(C.REGIONS)
    return b


# ---------- 1. FEFO ----------
@lru_cache(maxsize=None)
def oldest_still_on_hand() -> pd.DataFrame:
    """Per C&F x SKU: the oldest batch on the count 6 months before the latest, and what is left of it now."""
    ss = data.table("snapshot_by_batch")
    when = ss.snapshot_date.max()
    target = when.to_period("M") - C.FEFO_LOOKBACK_MONTHS
    then = ss.snapshot_date[ss.snapshot_date.dt.to_period("M") <= target].max()
    m = ss[(ss.snapshot_date == then) & ss.batch_no.notna() & (ss.qty_on_hand_packs > 0)]
    old = m.loc[m.groupby(["cnf_code", "sku_code"]).expiry_date.idxmin()]
    now = ss[(ss.snapshot_date == when) & (ss.qty_on_hand_packs > 0)]
    j = old.merge(now[["cnf_code", "sku_code", "batch_no", "qty_on_hand_packs", "src_rows"]],
                  on=["cnf_code", "sku_code", "batch_no"], how="left", suffixes=("_then", "_now"))
    j["still"] = j.qty_on_hand_packs_now.notna()
    j["then"], j["now"] = then, when
    return j


@lru_cache(maxsize=None)
def fefo_shipments() -> pd.DataFrame:
    """Per month x C&F: % of packs shipped while an earlier-expiring batch of the SKU was on hand at the C&F's previous
    count (within 31 days). Same test as the analysis; other C&Fs show 15–55% as the noise level."""
    ps, ss, bm = data.table("primary_sales"), data.table("snapshot_by_batch"), data.table("batch_master")
    sup = ps[ps.batch_no.notna()].merge(bm[["batch_no", "expiry_date"]], on="batch_no").sort_values("invoice_date")
    snaps = pd.DataFrame({"snap": sorted(ss.snapshot_date.unique())})
    sup = pd.merge_asof(sup, snaps, left_on="invoice_date", right_on="snap", allow_exact_matches=False)
    sup.loc[(sup.invoice_date - sup.snap).dt.days > C.FEFO_SNAPSHOT_GAP_DAYS, "snap"] = pd.NaT
    on_hand = ss[ss.batch_no.notna() & (ss.qty_on_hand_packs > 0)]
    oldest = on_hand.groupby(["snapshot_date", "cnf_code", "sku_code"]).expiry_date.min().rename("oldest").reset_index()
    sup = sup.merge(oldest, left_on=["snap", "cnf_code", "sku_code"],
                    right_on=["snapshot_date", "cnf_code", "sku_code"], how="left")
    sup = sup[sup.oldest.notna()]
    sup["brk"] = sup.expiry_date > sup.oldest
    g = sup.groupby([sup.invoice_date.dt.to_period("M"), "cnf_code"])
    t = (100 * g.apply(lambda x: x.loc[x.brk, "invoiced_qty"].sum() / x.invoiced_qty.sum())).round(1)
    return t.unstack()


# ---------- 3. short-dated dispatch ----------
@lru_cache(maxsize=None)
def dispatches() -> pd.DataFrame:
    ps, bm, sk = data.table("primary_sales"), data.table("batch_master"), data.table("sku_master")
    d = ps[ps.batch_no.notna()].merge(bm[["batch_no", "expiry_date"]], on="batch_no")
    d = d.merge(sk[["sku_code", "shelf_life_months"]], on="sku_code")
    d["rsl"] = (d.expiry_date - d.invoice_date).dt.days / (d.shelf_life_months * 30.44)
    d["short"] = d.rsl < C.MIN_RSL_SHARE
    return d


def short_dispatch_share() -> pd.Series:
    """% of packs invoiced below 60% shelf life, by fiscal quarter (the analysis table)."""
    d = dispatches()
    q = d.invoice_date.dt.to_period("Q-MAR").astype(str)
    return (100 * d[d.short].groupby(q[d.short]).invoiced_qty.sum() / d.groupby(q).invoiced_qty.sum()).round(2)


# ---------- results ----------
def fefo_result(cnf: str) -> dict:
    o = oldest_still_on_hand()
    o = o[o.cnf_code == cnf]
    still = o[o.still]
    broken = rules.fefo_broken(len(still))
    f = fefo_shipments()
    recent = f[cnf].dropna().iloc[-C.FEFO_LOOKBACK_MONTHS:] if cnf in f else pd.Series(dtype=float)
    others = f.drop(columns=[cnf], errors="ignore").iloc[-C.FEFO_LOOKBACK_MONTHS:]
    b = batches()
    horizon = b.expiry_date.max() if b.empty else b.snapshot_date.max() + pd.DateOffset(months=C.WATCH_HORIZON_MONTHS)
    soon = b[(b.cnf_code == cnf) & (b.expiry_date <= horizon)]
    then, now = (o.then.iloc[0], o.now.iloc[0]) if len(o) else (None, None)
    rng = f"{recent.min():g}–{recent.max():g}%" if len(recent) else "n/a"
    noise = f"{others.min().min():g}–{others.max().max():g}%" if not others.empty else "n/a"
    rec = (f"FEFO broken: give the C&F an oldest-first pick list in writing" if broken else "FEFO holding")
    checks = [
        rules.check("Oldest batches cleared", "6.3", not broken,
                    f"{len(still)} of {len(o)} SKUs still hold some of the oldest batch they had on {_d(then)} "
                    f"(on {_d(now)})" if len(o) else "No count to compare"),
        rules.check("Shipped while an older batch was on hand", "6.3", None if broken else True,
                    f"{rng} of packs shipped in the last {len(recent)} months; the other C&Fs: {noise}"),
    ]
    reasons = []
    if broken:
        reasons.append(f"Why: picking first-expiry-first-out clears each SKU's oldest batch first. At {name(cnf)}, "
                       f"{len(still)} of {len(o)} SKUs still hold some of their oldest batch from {_d(then)}; at the "
                       f"other C&Fs, {_others_still(cnf)}. In the last {len(recent)} months, {rng} of its packs went "
                       f"out while an older batch of the same SKU sat on hand (other C&Fs: {noise}).")
        reasons.append(f"Stock expiring by {_d(horizon)}: {_lakh(soon.value.sum())} in {len(soon)} batches. At current "
                       "outward it sells in time only if it is picked first.")
        reasons.append("The agreement lets the Company instruct batch picking in writing (6.3), and a WMS change needs "
                       "30 days' notice and the Company's written sign-off on picking rules (4.3).")
    ev = [{"file": "snapshot_by_batch.csv", "row": int(str(r.src_rows_now).split(";")[0].split("|")[0]),
           "values": {"sku_code": r.sku_code, "batch_no": r.batch_no, "expiry": _d(r.expiry_date),
                      f"packs_on_{pd.Timestamp(r.then).strftime('%d_%b_%Y')}": int(r.qty_on_hand_packs_then),
                      f"packs_on_{pd.Timestamp(r.now).strftime('%d_%b_%Y')}": int(r.qty_on_hand_packs_now)}}
          for r in still.sort_values("expiry_date").itertuples()]
    ev.append({"file": "primary_sales.csv · snapshot_by_batch.csv · batch_master.csv", "row": None,
               "values": {f"{str(m)}": f"{v:g}%" for m, v in recent.items()}})
    return {"kind": "expiry fefo", "cnf_code": cnf, "region": C.REGIONS[cnf], "fefo_broken": broken,
            "recommendation": rec, "owner": OWNER_FEFO, "checks": checks, "reasons": reasons, "evidence": ev,
            "clauses": [_clause("6.3"), _clause("4.3a"), _clause("S2.3")]}


def _others_still(cnf: str) -> str:
    o = oldest_still_on_hand()
    o = o[o.cnf_code != cnf]
    n = int(o.still.sum())
    return "none" if n == 0 else f"{n} of {len(o)} SKUs"


def pick_list_result(cnf: str, sku_code: str | None) -> dict:
    b = batches()
    b = b[b.cnf_code == cnf]
    if sku_code:
        b = b[b.sku_code == sku_code]
    multi = b.groupby("sku_code").batch_no.transform("size") > 1
    b = b[multi]
    first = b.groupby("sku_code").head(1)
    ev = []
    for r in b.itertuples():
        is_first = r.Index in first.index
        ev.append({"file": "snapshot_by_batch.csv", "row": int(str(r.src_rows).split(";")[0].split("|")[0]),
                   "values": {"sku_code": r.sku_code, "pick": "FIRST" if is_first else "after the batch above",
                              "batch_no": r.batch_no, "expiry": _d(r.expiry_date), "packs": int(r.qty_on_hand_packs),
                              "shelf_life_left_%": round(100 * r.rsl), "outward_per_month":
                                  int(r.avg_monthly_outward_packs_sku)}})
    n = first.sku_code.nunique()
    rows = []
    for f in first.sort_values("rsl").itertuples():      # most urgent first: least shelf life left
        rest = b[(b.sku_code == f.sku_code) & (b.batch_no != f.batch_no)]
        out = f.avg_monthly_outward_packs_sku
        rows.append([f.sku_code, f.product_description, f.batch_no, _d(f.expiry_date), f"{int(f.qty_on_hand_packs):,}",
                     f"{round(100 * f.rsl)}%", f"{f.qty_on_hand_packs / out:.1f}" if out > 0 else "no outward",
                     ", ".join(f"{x.batch_no} (exp {pd.Timestamp(x.expiry_date).strftime('%b %Y')})"
                               for x in rest.itertuples())])
    table = {"title": "Pick in this order (most urgent first)",
             "headers": ["SKU", "Product", "Pick first: batch", "Expiry", "Packs", "Shelf life left",
                         "Months to clear at current outward", "Then, in this order"], "rows": rows}
    return {"kind": "expiry picklist", "cnf_code": cnf, "recommendation":
            f"Pick list: {n} SKU{'s' if n != 1 else ''} with more than one batch, oldest first", "owner": OWNER_FEFO,
            "checks": [], "evidence": ev, "table": table,
            "reasons": [f"Until the C&F's WMS picks first-expiry-first-out again, pick these batches in this order. Send it "
                        "to the C&F as a written instruction (agreement 6.3) with the date its batch rule goes live."],
            "clauses": [_clause("6.3")]}


SHORT_ACTION = {"Blocked": "Blocked: do not pick", "Short-dated": "Flag any dispatch (§7.1)", "Pick first": "Pick first"}
ACTION = {
    "Blocked": "Blocked: under 60 days to expiry, must not be picked (Sch 2 §2.3); destroyed under §7.2",
    "Short-dated": "Under 60% shelf life: a dispatch breaks §7.1, so it is flagged; offer it only to a stockist who "
                   "accepts it, oldest first",
    "Pick first": "60–70% shelf life left: pick it first, before it drops below 60%",
}


def watch_result(cnf: str | None, sku_code: str | None) -> dict:
    b = batches()
    w = b[b.status.notna()]
    if cnf:
        w = w[w.cnf_code == cnf]
    if sku_code:
        w = w[w.sku_code == sku_code]
    when = b.snapshot_date.max()
    rank = {"Blocked": 0, "Short-dated": 1, "Pick first": 2}
    w = w.assign(_r=w.status.map(rank)).sort_values(["_r", "region", "cnf_code", "expiry_date"])
    counts = w.groupby("status").agg(n=("batch_no", "size"), v=("value", "sum"))
    parts = [f"{int(counts.loc[s, 'n'])} {s.lower()} ({_lakh(counts.loc[s, 'v'])})" for s in rank if s in counts.index]
    turn = int(w.short_dated_qty.where(w.status == "Pick first", 0).sum())
    lost = int(w.write_off_qty.sum())
    rec = (f"{len(w)} batch{'es' if len(w) != 1 else ''} to watch: " + ", ".join(parts)) if len(w) else \
        "Nothing at 70% shelf life left or less"
    reasons = [f"Stock on {_d(when)}, the latest count. Weekly alert at {C.WATCH_RSL_SHARE:.0%} shelf life left; under "
               f"{C.MIN_RSL_SHARE:.0%} a dispatch breaks §7.1; under {C.BLOCK_DAYS} days the batch is blocked."]
    # the return column: a screen for supply chain to check (estimate at current outward), not a decision
    day = cover()[cover().snapshot_date == when]
    out = day[day.out_of_stock].groupby("sku_code").cnf_code.apply(list).to_dict()
    ret, by_date = [], []
    for r in w.itertuples():
        ok = rules.returnable_batch(r.expiry_date.date(), when.date(), r.shelf_life_months)
        need = [c for c in out.get(r.sku_code, []) if c != r.cnf_code]
        call = rules.watch_return_call(r.status, r.short_dated_qty, ok, need)
        last = rules.last_return_date(r.expiry_date.date(), r.shelf_life_months)
        detail = {"Check a return to the CDC": f"{call}: {', '.join(name(c) for c in need)} out of stock; "
                                               f"send by {_d(last)}",
                  "Check other stockists first; return still possible": f"{call} until {_d(last)}"}.get(call, call)
        ret.append(detail)
        by_date.append(call)
    w = w.assign(return_call=by_date, return_detail=ret)
    if len(w):
        by = w.groupby("region").agg(n=("batch_no", "size"), v=("value", "sum"))
        reasons.append("By region: " + "; ".join(f"{r} {int(x.n)} batches, {_lakh(x.v)}" for r, x in by.iterrows()) + ".")
        has_pick = bool((w.status == "Pick first").any())
        held = int(w.qty_on_hand_packs.where(w.status == "Pick first", 0).sum())
        reasons.append("Estimate at current outward, if each C&F picks oldest first: "
                       + (f"of the {held:,} packs in batches with {C.MIN_RSL_SHARE:.0%}–{C.WATCH_RSL_SHARE:.0%} shelf "
                          f"life left, about {turn:,} are likely to drop below {C.MIN_RSL_SHARE:.0%} before they sell; "
                          if has_pick else "")
                       + (f"{lost:,} packs are likely to reach the 60-day block unsold." if lost else
                          "nothing is likely to reach the 60-day block unsold.")
                       + " Outward is taken as flat: a scheme, seasonality or a new allocation can change it, so the "
                         "Regional Distribution Manager checks each flagged batch.")
        n_ret = int((w.return_call == "Check a return to the CDC").sum())
        n_sell = int((w.return_call == "Check other stockists first; return still possible").sum())
        n_late = int((w.return_call == "Too late to return: sell it here").sum())
        if has_pick:
            reasons.append(f"Return to the CDC (for batches likely to turn short-dated): {n_ret} to check for a return, "
                           f"because another C&F is out of that SKU; {n_sell} to offer to other stockists first while a "
                           f"return is still possible; {n_late} too late to return. A batch can go back only while it "
                           f"keeps {C.MIN_RSL_SHARE:.0%} shelf life after the {C.RETURN_DAYS}-day return (§7.1), so each "
                           "row gives the last date to send it. The Head of Supply Chain approves a return "
                           "(Sch 2 §2.5). Batches already under 60% cannot go back.")
    for st in rank:                      # what each label in the table means
        if (w.status == st).any():
            reasons.append(f"{SHORT_ACTION[st]}: {ACTION[st]}.")
    ev = [{"file": "snapshot_by_batch.csv", "row": int(str(r.src_rows).split(";")[0].split("|")[0]),
           "values": {"region": r.region, "cnf_code": name(r.cnf_code), "sku_code": r.sku_code,
                      "product": r.product_description, "batch_no": r.batch_no, "expiry": _d(r.expiry_date),
                      "packs": int(r.qty_on_hand_packs), "value": _lakh(r.value), "shelf_life_left_%": round(100 * r.rsl),
                      "what_to_do": ACTION[r.status],
                      "packs_likely_to_turn_short_dated_estimate": int(r.short_dated_qty) if r.status == "Pick first" else "-",
                      "packs_likely_unsold_at_60_day_block_estimate": int(r.write_off_qty),
                      "return_to_cdc": r.return_detail}} for r in w.itertuples()]
    table = {"title": "Batches to watch (most urgent first)",
             "headers": ["Region", "C&F", "SKU", "Product", "Batch", "Expiry", "Packs", "Value", "Shelf life left",
                         "What to do", "Packs likely to turn short-dated (estimate at current outward)",
                         "Packs likely unsold at 60-day block (estimate at current outward)", "Return to the CDC"],
             "rows": [[r.region, name(r.cnf_code), r.sku_code, r.product_description, r.batch_no, _d(r.expiry_date),
                       f"{int(r.qty_on_hand_packs):,}", _lakh(r.value), f"{round(100 * r.rsl)}%", SHORT_ACTION[r.status],
                       f"{int(r.short_dated_qty):,}" if r.status == "Pick first" else "-", f"{int(r.write_off_qty):,}",
                       r.return_detail] for r in w.itertuples()]}
    return {"kind": "expiry watch", "cnf_code": cnf, "sku_code": sku_code, "recommendation": rec, "owner": OWNER_WATCH,
            "checks": [], "reasons": reasons, "evidence": ev, "batches": int(len(w)), "table": table,
            "clauses": [_clause("7.1"), _clause("S2.3")]}


def dispatch_result(cnf: str | None, sku_code: str | None) -> dict:
    d = dispatches()
    month = d.invoice_date.max().to_period("M")
    x = d[d.short & (d.invoice_date.dt.to_period("M") == month)]
    if cnf:
        x = x[x.cnf_code == cnf]
    if sku_code:
        x = x[x.sku_code == sku_code]
    share = short_dispatch_share()
    lastq = share.index[-1]
    val = ((x.invoiced_qty + x.free_qty) * x.pts_inr).sum()
    rec = (f"{len(x)} dispatch line{'s' if len(x) != 1 else ''} below 60% shelf life in {month.strftime('%b %Y')} "
           f"({_lakh(val)})" if len(x) else f"No dispatch below 60% shelf life in {month.strftime('%b %Y')}")
    reasons = [f"§7.1: stock billed to a stockist must have at least {C.MIN_RSL_SHARE:.0%} of its shelf life left; the "
               "stockist may refuse it. These are flagged for follow-up, not blocked.",
               f"Nationally, {share.iloc[-1]:g}% of packs went out below 60% in the last quarter ({lastq}), down from "
               f"{share.iloc[:4].min():g}–{share.iloc[:4].max():g}% in FY25. Stockist-batches with a short-dated "
               "dispatch are claimed as expiry about four times as often."]
    ev = [{"file": "primary_sales.csv", "row": int(r.src_row),
           "values": {"invoice_no": r.invoice_no, "invoice_date": _d(r.invoice_date), "cnf_code": name(r.cnf_code),
                      "stockist_code": r.stockist_code, "sku_code": r.sku_code, "batch_no": r.batch_no,
                      "expiry": _d(r.expiry_date), "packs": int(r.invoiced_qty + r.free_qty),
                      "shelf_life_left_%": round(100 * r.rsl)}}
          for r in x.sort_values("rsl").itertuples()]
    names = data.table("stockist_master").set_index("stockist_code").stockist_name.to_dict()
    table = {"title": "Dispatches to follow up (least shelf life first)",
             "headers": ["Invoice", "Date", "C&F", "Stockist", "SKU", "Batch", "Expiry", "Packs", "Shelf life left"],
             "rows": [[r.invoice_no, _d(r.invoice_date), name(r.cnf_code),
                       f"{r.stockist_code} {names.get(r.stockist_code, '')}".strip(), r.sku_code, r.batch_no,
                       _d(r.expiry_date), f"{int(r.invoiced_qty + r.free_qty):,}", f"{round(100 * r.rsl)}%"]
                      for r in x.sort_values("rsl").itertuples()]}
    return {"kind": "expiry dispatch", "cnf_code": cnf, "recommendation": rec, "owner": OWNER_DISPATCH, "checks": [],
            "reasons": reasons, "evidence": ev, "table": table, "clauses": [_clause("7.1")]}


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
    cnfs = [cnf] if cnf else list(CNF_NAMES)
    fefo = [fefo_result(c) for c in cnfs]
    fefo.sort(key=lambda r: not r["fefo_broken"])
    picks = [pick_list_result(r["cnf_code"], sku_code) for r in fefo if r["fefo_broken"]]
    return fefo + picks + [watch_result(cnf, sku_code), dispatch_result(cnf, sku_code)]


def summary(res: list[dict]) -> str:
    fefo = [r for r in res if r["kind"] == "expiry fefo"]
    watch = next((r for r in res if r["kind"] == "expiry watch"), None)
    disp = next((r for r in res if r["kind"] == "expiry dispatch"), None)
    broken = [name(r["cnf_code"]) for r in fefo if r["fefo_broken"]]
    parts = [f"FEFO broken at {', '.join(broken)}: give the C&F an oldest-first pick list in writing." if broken else
             f"FEFO holding at {', '.join(name(r['cnf_code']) for r in fefo)}."]
    if watch:
        parts.append(f"{watch['recommendation']}.")
        parts += [x for x in watch["reasons"][1:] if not x.startswith(tuple(SHORT_ACTION.values()))]
    if disp:
        parts.append(f"{disp['recommendation']}.")
    parts.append("Who acts: the Regional Distribution Manager each week; the Head of Supply Chain for the pick list.")
    return " ".join(parts)
