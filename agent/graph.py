"""The Project Sankalp graph (architecture note §1): the claims lane and the scheme_evidence lane.

START → route_task ─ scheme ──→ scheme_evidence (code only: December per-SKU table + 2.5-month warning list) ┐
                   ├ allocation ──→ allocation_check (code only: shares vs orders + returns to the CDC)        ┤
                   ├ expiry ──→ expiry_watch (code only: FEFO, batches losing shelf life, short-dated dispatch) ┤
                   ├ claim no. ──→ load_claim ─────────────────┐
                   └ email ─→ screen_input → read_email (MODEL) → route_intent
                                 claim lines, batch given ──→ Send: check_line (one per line) ┐
                                 batch missing or unclear ──→ Send: investigate (MODEL ⟲ ≤4) ┤
                                 status query ──→ claim_status                               ┤
                                 not a claim ──→ route_to_owner                              ┤
                                                                       explain (MODEL) → number_check → END
check_line (subgraph): match_records → window · invoice · quantity · earlier claim (parallel) → decide_line

Code decides; the model only reads the email, suggests candidates for a line without a batch, and explains.
"""
import operator
import re
from datetime import date
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Send

import config as C
from agent import allocation, data, expiry, rules, scheme
from agent.llm import get_llm
from agent.prompts import EXPLAIN, INVESTIGATE, READ_EMAIL, EmailRead
from agent.screen import screen
from agent.tools import TOOLS

CLAIM_NO = re.compile(r"\bCLM-\d{4}-\d{5}\b", re.I)
TRANSIT_WORDS = re.compile(r"(?i)break|broken|damage|leak|crush|short|less (qty|quantity|received)|missing|not received")


class State(TypedDict, total=False):
    task: str               # "scheme" for the December scheme lane; else the claims lane
    sku_code: str           # scheme / allocation lanes: one SKU (blank = all)
    cnf_code: str           # allocation / expiry lanes: one C&F (blank = all six)
    text: str               # pasted email
    claim_no: str           # or a claim number from the register
    approval: str           # optional pasted Area Manager approval
    claim_date: str         # date the email claim was received (ISO); default today
    stockist_code: str      # stockist the mailbox rule maps the sender to
    screen: dict
    read: dict
    results: Annotated[list, operator.add]
    model_calls: Annotated[int, operator.add]
    summary: str
    summary_source: str


class LineState(TypedDict, total=False):
    line: dict
    stockist_code: str
    claim_no: str
    claim_date: str
    approval: str
    register: dict
    match: dict
    window: dict
    invoice: dict
    quantity: dict
    earlier: dict
    results: Annotated[list, operator.add]


class InvState(TypedDict, total=False):
    line: dict
    stockist_code: str
    messages: Annotated[list[AnyMessage], add_messages]
    trips: int
    results: Annotated[list, operator.add]
    model_calls: Annotated[int, operator.add]


def _d(iso: str | None) -> date | None:
    return date.fromisoformat(iso[:10]) if iso else None


def _alnum(s: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


# ======================= check_line subgraph =======================
def match_records(s: LineState) -> dict:
    """Exact joins only. Stops with a reason when there is nothing safe to check."""
    line, stk = s["line"], s.get("stockist_code")
    b_no = data.norm_batch(line.get("batch"))
    ev = []
    st = data.stockist(stk)
    if st is None:
        return {"match": {"stop": "Sender is not mapped to a stockist. A credit note can go only to the invoiced "
                                  "stockist (§8.3): a person confirms who sent it."}}
    ev.append(st)
    b = data.batch(b_no)
    if b is None:
        if rules.batch_predates_data(b_no):
            return {"match": {"stop": f"Batch {b_no} predates the data (batch master starts Oct 2023): escalate, "
                                      "do not reject.", "evidence": ev}}
        near = data.near_batches(b_no)
        hint = f" Near match: {', '.join(near)} (a person confirms; never auto-corrected)." if near else ""
        return {"match": {"stop": f"Batch {b_no} not found in the batch master.{hint}", "evidence": ev}}
    ev.append(b)
    sku = data.sku(b["values"]["sku_code"])
    ev.append(sku)
    rec = data.received(stk, b_no)
    ev += rec["rows"][:10]
    earlier = [e for e in data.claims_for(stk, b_no) if e["values"]["claim_no"] != s.get("claim_no")
               and (not s.get("claim_no") or e["values"]["claim_date"] <= s["claim_date"])]
    ev += earlier
    inv_ref = data.norm_invoice(line.get("invoice"))
    inv_rows = data.invoice_lines(inv_ref) if inv_ref else []
    ev += [r for r in inv_rows if r["values"]["batch_no"] == b_no]
    qty = line.get("qty_packs")
    if qty is None and line.get("quantity") is not None:
        qty = rules.to_packs(line["quantity"], line.get("unit"), line.get("strips_per_box"), sku["values"]["pack"])
    claim_date = s["claim_date"]
    live_dates = [e["values"]["claim_date"] for e in earlier if e["values"]["status"] != "Rejected"]
    judged_on = min([claim_date, *live_dates]) if line.get("resubmission") and live_dates else claim_date
    return {"match": {"stop": None, "batch_no": b_no, "sku": sku["values"], "expiry_date": b["values"]["expiry_date"],
                      "cnf_code": line.get("cnf_code") or st["values"]["cnf_code"], "received": rec["total"], "received_rows": rec["rows"],
                      "earlier": earlier, "invoice_ref": inv_ref, "invoice_rows": inv_rows, "qty_packs": qty,
                      "judged_on": judged_on, "evidence": ev}}


def after_match(s: LineState):
    return "decide_line" if s["match"]["stop"] else ["window", "invoice", "quantity", "earlier"]


def window_node(s: LineState) -> dict:
    m, line = s["match"], s["line"]
    claimed = _d(m["judged_on"])
    expiry = _d(m["expiry_date"])
    kind = {"breakage": "Breakage in transit", "short supply": "Short supply"}.get(line.get("kind"))
    kind = line.get("claim_type") if line.get("claim_type") in rules.TRANSIT_TYPES else kind
    claim_type = kind or rules.expiry_claim_type(claimed, expiry)
    inv_dates = [_d(r["values"]["invoice_date"]) for r in m["invoice_rows"] if r["values"]["batch_no"] == m["batch_no"]]
    anchor, note = (min(inv_dates), "") if inv_dates else (None, "")
    if anchor is None and claim_type in rules.TRANSIT_TYPES:  # no invoice reference: latest invoice of this batch before the claim
        before = [_d(r["values"]["invoice_date"]) for r in m["received_rows"] if _d(r["values"]["invoice_date"]) <= claimed]
        if before:
            anchor, note = max(before), f" (no invoice reference: counted from the latest invoice of this batch to the stockist, {max(before)})"
    c = rules.window_check(claim_type, claimed, expiry, anchor)
    c["detail"] += note
    if m["judged_on"] != s["claim_date"]:
        c["detail"] += f" (resubmission: judged on the original claim date {m['judged_on']})"
    return {"window": {**c, "claim_type": claim_type}}


def _matching_invoices(rows: list[dict], stockist_code: str, upto: int = 5) -> str:
    """No invoice reference: name the stockist's invoices of this batch so a person can approve against them (§5.4)."""
    def one(r):
        v = r["values"]
        return f'{v["invoice_no"]} ({str(v["invoice_date"])[:10]}, {int(v["invoiced_qty"]) + int(v["free_qty"])} packs)'
    more = f" and {len(rows) - upto} more" if len(rows) > upto else ""
    return f" Matching invoices of this batch to {stockist_code}: {'; '.join(one(r) for r in rows[:upto])}{more}."


def invoice_node(s: LineState) -> dict:
    m = s["match"]
    c = rules.invoice_check(stockist_code=s["stockist_code"], cnf_code=m["cnf_code"], batch_no=m["batch_no"],
                            invoice_ref=m["invoice_ref"], invoice_rows=m["invoice_rows"],
                            received_total=m["received"], claim_no=s.get("claim_no"),
                            approval_text=s.get("approval"))
    if not m["invoice_ref"] and m["received_rows"]:
        c["detail"] += _matching_invoices(m["received_rows"], s["stockist_code"])
    return {"invoice": c}


def quantity_node(s: LineState) -> dict:
    m = s["match"]
    already = sum(int(e["values"]["qty_claimed"]) for e in m["earlier"] if e["values"]["status"] != "Rejected")
    return {"quantity": rules.quantity_check(m["qty_packs"], m["received"], already)}


def earlier_node(s: LineState) -> dict:
    c = rules.earlier_claim_check(s["match"]["earlier"])
    if s["line"].get("repeat_of") is not None:
        c = rules.check("earlier claim", "5.6", False, f"Same line appears twice in this email (repeats line "
                        f"{s['line']['repeat_of'] + 1}). Never credit the same goods twice")
    return {"earlier": c}


def decide_line(s: LineState) -> dict:
    m, line = s["match"], s["line"]
    base = {"kind": "claim line", "claim_no": s.get("claim_no"), "stockist_code": s.get("stockist_code"),
            "batch_no": m.get("batch_no") or data.norm_batch(line.get("batch")), "product": line.get("product"),
            "qty_packs": m.get("qty_packs"), "evidence": m.get("evidence", [])}
    if m["stop"]:
        return {"results": [{**base, "checks": [], "recommendation": "Needs a person",
                             "owner": "Commercial Finance claims executive", "reasons": [m["stop"]]}]}
    checks = [s["window"], s["invoice"], s["quantity"], s["earlier"]]
    clauses = sorted({c["clause"] for c in checks})
    return {"results": [{**base, "product": m["sku"]["product_description"], "sku_code": m["sku"]["sku_code"],
                         "claim_date_used": m["judged_on"], "checks": checks, **rules.decide(checks),
                         "clauses": [{"clause": k, "text": next(v[1] for v in C.CLAUSES.values() if v[0] == k)} for k in clauses]}]}


_lb = StateGraph(LineState)
for name, fn in [("match_records", match_records), ("window", window_node), ("invoice", invoice_node),
                 ("quantity", quantity_node), ("earlier", earlier_node), ("decide_line", decide_line)]:
    _lb.add_node(name, fn)
_lb.add_edge(START, "match_records")
_lb.add_conditional_edges("match_records", after_match, ["window", "invoice", "quantity", "earlier", "decide_line"])
for n in ["window", "invoice", "quantity", "earlier"]:
    _lb.add_edge(n, "decide_line")
_lb.add_edge("decide_line", END)
_line_graph = _lb.compile()


def check_line(s: LineState) -> dict:
    """One claim line through the four checks. Returns only its result to the parent graph."""
    results = _line_graph.invoke(s)["results"]
    reg = s.get("register")
    if reg and reg["values"]["status"] != "Pending":
        results = [already_processed(r, reg) for r in results]
    return {"results": results}


def already_processed(r: dict, reg: dict) -> dict:
    """A register claim that is already credited or rejected: the headline says so, and the checks become a review of
    that decision (kept in `review`), never a fresh recommendation to credit."""
    v = reg["values"]
    if v["status"] == "Credited":
        rec = f"Already credited: {v['credit_note_no']} on {v['credit_note_date']}, no new credit note"
        note = "Already processed: do not raise a second credit note."
    else:
        rec = f"Already {v['status'].lower()} in the claims register, no action"
        note = "Already processed: the claims register shows this claim as " + v["status"].lower() + "."
    review = f"On review, the checks say: {r['recommendation']}."
    evidence = r["evidence"] if any(e == reg for e in r["evidence"]) else [reg, *r["evidence"]]
    return {**r, "recommendation": rec, "review": r["recommendation"], "register_status": v["status"],
            "reasons": [note, review, *r["reasons"]], "evidence": evidence}


# ======================= investigate subgraph (model + tools, capped) =======================
def inv_agent(s: InvState) -> dict:
    line = s["line"]
    msgs = s.get("messages") or [HumanMessage(f"Stockist: {s['stockist_code']}\nClaim line as read: product="
                                              f"{line.get('product')!r}, batch={line.get('batch')!r}, expiry={line.get('expiry')!r}")]
    reply = get_llm().bind_tools(TOOLS).invoke([SystemMessage(INVESTIGATE), *msgs])
    out = {"messages": ([] if s.get("messages") else msgs) + [reply], "model_calls": 1}
    if reply.tool_calls:
        out["trips"] = s.get("trips", 0) + len(reply.tool_calls)
    return out


def inv_tools(s: InvState) -> dict:
    by_name = {t.name: t for t in TOOLS}
    calls = s["messages"][-1].tool_calls
    return {"messages": [ToolMessage(content=str(by_name[c["name"]].invoke(c["args"])), tool_call_id=c["id"], name=c["name"])
                         for c in calls]}


def inv_route(s: InvState) -> str:
    last = s["messages"][-1]
    if getattr(last, "tool_calls", None) and s.get("trips", 0) <= C.MAX_TOOL_TRIPS:
        return "inv_tools"
    return "inv_done"


def inv_done(s: InvState) -> dict:
    line = s["line"]
    found = [m.content for m in s["messages"] if isinstance(m, ToolMessage)]
    last = s["messages"][-1]
    note = last.content if not getattr(last, "tool_calls", None) else f"Stopped after {C.MAX_TOOL_TRIPS} lookups."
    return {"results": [{"kind": "claim line", "stockist_code": s["stockist_code"], "product": line.get("product"),
                         "batch_no": data.norm_batch(line.get("batch")), "checks": [], "recommendation": "Needs a person",
                         "owner": "Commercial Finance claims executive",
                         "reasons": ["No batch we can match: a person confirms the batch before any check runs. "
                                     f"Suggested by the lookup: {note}"],
                         "evidence": [{"file": "tool result", "row": None, "values": {"result": f[:600]}} for f in found]}]}


_ib = StateGraph(InvState)
_ib.add_node("inv_agent", inv_agent)
_ib.add_node("inv_tools", inv_tools)
_ib.add_node("inv_done", inv_done)
_ib.add_edge(START, "inv_agent")
_ib.add_conditional_edges("inv_agent", inv_route, ["inv_tools", "inv_done"])
_ib.add_edge("inv_tools", "inv_agent")
_ib.add_edge("inv_done", END)
_inv_graph = _ib.compile()


def investigate(s: InvState) -> dict:
    out = _inv_graph.invoke(s)
    return {"results": out["results"], "model_calls": out.get("model_calls", 0)}


# ======================= main graph =======================
def route_task(s: State) -> str:
    if s.get("task") == "scheme":
        return "scheme_evidence"
    if s.get("task") == "allocation":
        return "allocation_check"
    if s.get("task") == "expiry":
        return "expiry_watch"
    return "load_claim" if s.get("claim_no") else "screen_input"


def expiry_watch(s: State) -> dict:
    """FEFO at each C&F, batches losing shelf life, short-dated dispatch. Code only, no model."""
    return {"results": expiry.results(s.get("cnf_code"), s.get("sku_code"))}


def allocation_check(s: State) -> dict:
    """Allocation shares vs orders per C&F, and returns to the CDC. Code only, no model."""
    return {"results": allocation.results(s.get("cnf_code"), s.get("sku_code"))}


def scheme_evidence(s: State) -> dict:
    """December quarter-end scheme: per-SKU evidence and the stockist warning list. Code only, no model."""
    return {"results": scheme.results(s.get("sku_code"), s.get("stockist_code"))}


def load_claim(s: State) -> dict:
    c = data.claim(s["claim_no"])
    if c is None:
        return {"results": [{"kind": "not found", "claim_no": data.norm_claim_no(s["claim_no"]), "checks": [],
                             "recommendation": "Not found", "owner": "Commercial Finance claims executive",
                             "reasons": [f"{data.norm_claim_no(s['claim_no'])} is not in the claims register "
                                         f"(searched expiry_claims.csv, {len(data.table('expiry_claims'))} claims)."],
                             "evidence": []}]}
    return {"read": {"register": c}}


def after_load(s: State):
    reg = (s.get("read") or {}).get("register")
    if not reg:
        return "explain"
    approval = screen(s["approval"], min_chars=0)["text"] if s.get("approval") else None  # a bare claim number is enough
    return [Send("check_line", register_line(reg, approval))]


def register_line(reg: dict, approval: str | None = None) -> dict:
    """A claim from the register, as one line for the four checks."""
    v = reg["values"]
    line = {"product": None, "batch": v["batch_no"], "qty_packs": int(v["qty_claimed"]), "invoice": v["original_invoice_ref"],
            "claim_type": v["claim_type"], "cnf_code": v["cnf_code"], "resubmission": False}
    return {"line": line, "stockist_code": v["stockist_code"], "claim_no": v["claim_no"], "claim_date": v["claim_date"],
            "approval": approval, "register": reg}


def screen_input(s: State) -> dict:
    r = screen(s.get("text", ""))
    if r["ok"]:
        return {"screen": r}
    return {"screen": r, "results": [{"kind": "input", "checks": [], "recommendation": "Not run", "owner": "user",
                                      "reasons": [r["reason"]], "evidence": []}]}


def after_screen(s: State) -> str:
    return "read_email" if s["screen"]["ok"] else "explain"


def read_email(s: State) -> dict:
    text = s["screen"]["text"]
    out = get_llm().with_structured_output(EmailRead).invoke([SystemMessage(READ_EMAIL), HumanMessage(text)])
    read = out.model_dump()
    seen = _alnum(text)
    for ln in read["lines"]:  # the model may only copy codes that are really in the text
        for key in ("batch", "invoice"):
            if ln[key] and _alnum(ln[key]) not in seen:
                ln[key] = None
        ln["resubmission"] = read["resubmission"]
        if ln["kind"] != "expiry" and not TRANSIT_WORDS.search(text):  # a transit claim must say so in the text
            ln["kind"] = "expiry"
    read["claim_numbers"] = sorted({m.upper() for m in CLAIM_NO.findall(text)})  # code, not the model, finds these
    return {"read": read, "model_calls": 1}


def route_intent(s: State):
    r = s["read"]
    base = {"stockist_code": s.get("stockist_code"), "claim_date": s.get("claim_date") or date.today().isoformat()}
    if r["intent"] == "status_query" or (r["claim_numbers"] and not r["lines"]):
        return "claim_status"
    if r["intent"] != "claim":
        return "route_to_owner"
    if not r["lines"]:
        return "no_lines"
    sends, seen = [], {}
    for i, ln in enumerate(r["lines"]):
        key = (data.norm_batch(ln.get("batch")), ln.get("quantity"), data.norm_invoice(ln.get("invoice")))
        ln = {**ln, "repeat_of": seen.get(key) if key[0] else None}
        seen.setdefault(key, i)
        b = data.norm_batch(ln.get("batch"))
        if not data.stockist(s.get("stockist_code")):  # unmapped sender: match_records stops with the §8.3 reason
            sends.append(Send("check_line", {**base, "line": ln, "approval": None}))
            continue
        # a code that is neither in the master nor an old batch is "unclear" only if it is not even well formed
        if b and (data.batch(b) or rules.batch_predates_data(b) or re.fullmatch(r"[A-HJ-M]\d{7}", b)):
            sends.append(Send("check_line", {**base, "line": ln, "approval": None}))
        elif b and data.near_batches(b):
            sends.append(Send("check_line", {**base, "line": ln, "approval": None}))  # shows the near match to a person
        else:
            sends.append(Send("investigate", {"line": ln, "stockist_code": s.get("stockist_code") or "unknown"}))
    return sends


def no_lines(s: State) -> dict:
    return {"results": [{"kind": "claim", "checks": [], "recommendation": "Needs a person", "owner": "Commercial Finance claims executive",
                         "reasons": ["The email reads as a claim but no claim line (product, batch, quantity) could be read."],
                         "evidence": []}]}


def _status_call(line: dict) -> str:
    """What the four checks say about a pending claim, in the words of the status reply."""
    if line["recommendation"].startswith("Straight through"):
        return "all checks pass: recommend credit note"
    failed = [c["rule"] for c in line.get("checks", []) if c["passed"] is not True]
    return "checks: needs a person" + (f" ({', '.join(failed)})" if failed else "")


def claim_status(s: State) -> dict:
    out = []
    for no in s["read"]["claim_numbers"] or [None]:
        c = data.claim(no) if no else None
        if c is None:
            out.append({"kind": "status", "claim_no": no, "checks": [], "recommendation": "Not found",
                        "owner": "Commercial Finance claims executive",
                        "reasons": [f"{no} is not in the claims register." if no else "No claim number in the email: ask the stockist for it."],
                        "evidence": []})
            continue
        v = c["values"]
        days = (_d(C.EXTRACT_END) - _d(v["claim_date"])).days
        status_clause = {"clause": C.CLAUSES["5.6"][0], "text": C.CLAUSES["5.6"][1]}
        if v["status"] == "Pending":
            late = days > C.CREDIT_NOTE_DAYS
            rec = f"Pending {days} days at {C.EXTRACT_END}" + (f": over the {C.CREDIT_NOTE_DAYS}-day limit, expedite" if late else "")
            # The same four checks as the claim-number tab, so the reply says what to do, not only how late it is.
            line = _line_graph.invoke(register_line(c))["results"][0]
            out.append({**line, "kind": "status", "status_days": days,
                        "recommendation": f"{rec}; {_status_call(line)}",
                        "reasons": [f"Pending since {v['claim_date']}: {days} days at {C.EXTRACT_END}, the last day in the "
                                    f"data (§5.6: credit note within {C.CREDIT_NOTE_DAYS} days).", *line["reasons"]],
                        "evidence": line["evidence"] if any(e == c for e in line["evidence"]) else [c, *line["evidence"]],
                        "clauses": [status_clause, *[k for k in line.get("clauses", []) if k != status_clause]]})
            continue
        if v["status"] == "Credited":
            rec = f"Credited: {v['credit_note_no']} on {v['credit_note_date']}"
        else:
            rec = "Rejected"
        out.append({"kind": "status", "claim_no": v["claim_no"], "checks": [], "recommendation": rec,
                    "owner": "Commercial Finance claims executive", "reasons": [], "evidence": [c],
                    "clauses": [status_clause]})
    return {"results": out}


OWNERS = {"mrp": ("Commercial Finance (price revisions, §6)", "MRP or price question"),
          "transit": ("Supply Chain (Kavita Rao)", "Delivery or transport issue"),
          "scheme": ("Sales Operations (Arjun Sethi)", "Scheme question"),
          "other": ("Claims mailbox owner", "Not a claim")}


def route_to_owner(s: State) -> dict:
    owner, what = OWNERS.get(s["read"].get("topic") or "other", OWNERS["other"])
    return {"results": [{"kind": "routed", "checks": [], "recommendation": f"Route to {owner}", "owner": owner,
                         "reasons": [f"{what}: not a claim, so no claim checks run."], "evidence": []}]}


def _template(results: list[dict]) -> str:
    parts = []
    for r in results:
        head = r.get("claim_no") or r.get("sku_code") or r.get("batch_no") or r.get("product") or r["kind"]
        why = "; ".join(r["reasons"]) if r["reasons"] else "every check passed"
        parts.append(f"{head}: {r['recommendation']} ({why}).")
    return " ".join(parts) or "Nothing to report."


NUM = re.compile(r"\d+(?:[.,]\d+)*")


def number_check(text: str, results: list[dict]) -> bool:
    """Every number in the model's note must appear somewhere in the evidence or results."""
    facts = str(results)
    known = {n.replace(",", "") for n in NUM.findall(facts)}
    return all(n.replace(",", "") in known or n.replace(",", "") in facts for n in NUM.findall(text))


def explain(s: State) -> dict:
    results = s.get("results", [])
    if any(r["kind"].startswith("expiry ") for r in results):
        return {"summary": expiry.summary(results), "summary_source": "template"}
    if any(r["kind"] in ("allocation share", "allocation return", "allocation short") for r in results):
        return {"summary": allocation.summary(results), "summary_source": "template"}
    if any(r["kind"] in ("scheme sku", "stockist warning", "stockist sku") for r in results):
        return {"summary": scheme.summary(results), "summary_source": "template"}
    template = _template(results)
    if not any(r["kind"] == "claim line" for r in results):
        return {"summary": template, "summary_source": "template"}
    facts = [{k: r.get(k) for k in ("claim_no", "batch_no", "product", "qty_packs", "recommendation", "reasons")} for r in results]
    try:
        note = get_llm().invoke([SystemMessage(EXPLAIN), HumanMessage(str(facts))]).content
    except Exception:  # no key or provider down: the template is always correct
        return {"summary": template, "summary_source": "template (model unavailable)"}
    if number_check(note, results):
        return {"summary": note, "summary_source": "model, numbers checked", "model_calls": 1}
    return {"summary": template, "summary_source": "template (model note had a number not in the evidence)", "model_calls": 1}


builder = StateGraph(State)
for name, fn in [("load_claim", load_claim), ("screen_input", screen_input), ("read_email", read_email),
                 ("check_line", check_line), ("investigate", investigate), ("no_lines", no_lines),
                 ("claim_status", claim_status), ("route_to_owner", route_to_owner), ("scheme_evidence", scheme_evidence),
                 ("allocation_check", allocation_check), ("expiry_watch", expiry_watch),
                 ("explain", explain)]:
    builder.add_node(name, fn)
builder.add_conditional_edges(START, route_task, ["scheme_evidence", "allocation_check", "expiry_watch", "load_claim",
                                                 "screen_input"])
builder.add_conditional_edges("load_claim", after_load, ["check_line", "explain"])
builder.add_conditional_edges("screen_input", after_screen, ["read_email", "explain"])
builder.add_conditional_edges("read_email", route_intent, ["check_line", "investigate", "claim_status", "route_to_owner", "no_lines"])
for n in ["check_line", "investigate", "no_lines", "claim_status", "route_to_owner", "scheme_evidence", "allocation_check",
          "expiry_watch"]:
    builder.add_edge(n, "explain")
builder.add_edge("explain", END)
graph = builder.compile()


def run(text: str | None = None, claim_no: str | None = None, approval: str | None = None,
        claim_date: str | None = None, stockist_code: str | None = None, task: str | None = None,
        sku_code: str | None = None, cnf_code: str | None = None) -> dict:
    state = {"results": [], "model_calls": 0}
    for k, v in {"task": task, "sku_code": sku_code, "cnf_code": cnf_code, "text": text, "claim_no": claim_no, "approval": approval,
                 "claim_date": claim_date,
                 "stockist_code": (stockist_code or "").strip().upper() or None}.items():
        if v:
            state[k] = v
    final = graph.invoke(state)
    sc = final.get("screen") or {}
    return {"results": final.get("results", []), "summary": final.get("summary"), "summary_source": final.get("summary_source"),
            "screen": {"hidden": sc.get("hidden", {}), "flags": sc.get("flags", [])}, "model_calls": final.get("model_calls", 0)}
