# Project Sankalp pilot: claim check

A LangGraph workflow that checks a stockist's expiry, breakage or short-supply claim against the returns policy
(CO-POL-014 v4.2 §5) and tells the Commercial Finance claims executive whether it can go straight through or needs a
person, with every number traced to a file and row. Fictional teaching material: keep this repository private.

**Live:** https://sankalp-pilot-prithi4.vercel.app (no log-in; `/api/health` reports whether the model key is set)

## What it does
Four lanes: claim checks (below), the December scheme evidence, allocation and the expiry watch (next sections).

- **Claim number** (from the claims register): runs the four checks with no model needed.
- **Pasted email**: hides personal data, reads the claim lines with the model, then runs the same checks per line.

| Check | Rule | Policy |
|---|---|---|
| window | Near expiry / expired: 90 days before to 90 days after expiry. Breakage / short supply: 7 days from the invoice | §5.2 p.3 |
| invoice | Invoice exists, billed this batch to this stockist at this C&F. No reference: batch invoiced to the stockist **and** an Area Manager approval naming the claim number. Without the approval it goes to a person, with the stockist's invoices of that batch named in the check | §5.3, §5.1, §8.3, §5.4 p.3–4 |
| quantity | This claim plus earlier live claims ≤ packs invoiced incl. free | §5.5 p.3 |
| earlier claim | Any earlier claim on the same stockist and batch goes to a person | §5.6 p.4 |

Straight through only if all four pass. Anything that cannot be tested goes to a person with the reason; the tool
never rejects. Batches made before Oct 2023 are escalated as "batch predates the data". A claim the register already
shows as credited or rejected gets the headline "Already credited: <credit note> on <date>, no new credit note" (or
"Already rejected"); the four checks still run as a review of that decision (`review` in the result).

## December scheme lane (scheme_evidence)
Code only, no model, no key needed. Its claim rates reproduce the discovery-note appendix
(`analysis/p1_sku_december.py`). Every SKU stays on the circular with checks; the claim rate flags an SKU for review and
never drops it, because only one December (Dec 2024) can be measured and it is compared with the other quarter-ends.
It answers the two questions the policy separates:

1. **Should an SKU be on the Dec 2026 circular?** (SKU only, or blank for all 15.) A circular lists SKUs for every
   stockist (§4.1, Annexure B); the National Sales Manager proposes, the CFO approves above the 3% cap.
2. **Can this stockist take the scheme on an SKU?** (Add a stockist code.) §4.5: no scheme on an SKU to a stockist
   holding more than 2.5 months' stock. The lane decides it from Pfizer's invoices and states the figures.

| Question | Rule | Source |
|---|---|---|
| SKU's scheme stock coming back as expiry | Review (not drop) if 8% or more of the last measurable December's scheme packs came back near expiry or expired. December "stands out" if it is at least 1.5x every other quarter-end whose claim window has closed; otherwise the SKU's scheme volume or terms are the question | proposal, `config.REVIEW_IF_DEC_RATE`, `STANDS_OUT_MULTIPLE` |
| Cause of a flagged SKU's claims | Always named: a trend across closed quarter-ends (rank correlation 0.7+), else like-for-like quarter pairs, else where the stock went. | proposal, `config.TREND_RANK_CORR`, `RATE_GAP` |
| Fresh stock for the scheme | Fill orders only from batches with at least 12 months' shelf life left on 22 Dec (never under 60%) | proposal, `config.FRESH_MONTHS_LEFT` |
| Can the C&Fs supply it? | A C&F is short if it supplied under 90% of paid Sep 2026 scheme orders | proposal, `config.SHORT_BELOW` |
| Stockist over 2.5 months? | Estimated stock on 22 Dec = Sep 2026 scheme packs received less a normal month (paid, non-scheme, Aug, Jul, May 2026) per month to the window. Over 2.5: not offered. Over-ordered last December: can take it up to the order that keeps it within 2.5 months. A December figure built on less history than its base months is not used | §4.5 p.3; estimate and ceiling are proposals |
| Minimum scheme order | 1.5x the stockist's average monthly paid purchase over the last 3 months | Annexure B p.5 |
| Stock usable in December | Only batches with at least 60% shelf life left on 22 Dec | §7.1 p.4 |

SKU view: one card per SKU (proposed call, the checks, a table of claim rates per quarter-end scheme with whether each
claim window has closed, supply, fresh stock and claim rate per C&F) and
the stockist calls (not offered, or up to a 2.5-month order) with each one's estimated stock, minimum and largest order. Stockist view: one card per scheme SKU it
buys (on the circular? stock estimate, minimum order) and the SKUs it has never bought. Result today: all 15 kept with checks; 6 flagged
for review (December stands out for PFL1103 and PFL1301; PFL1303, PFL1101, PFL1105 and PFL1002 are 8% or more on
other quarter-ends too); 5 stockist-SKU lines not offered and 163 capped at a 2.5-month order.

## Allocation lane (allocation_check)
For supply chain. Code only, no model. Same rules as `analysis/p2_allocation.py`; it reproduces the analysis figures
(₹4.96 cr above 2 months' cover on 30 Sep 2026, Kolkata ₹2.41 cr; 100 of 504 SKU-dates short at one C&F and long at
another). Two questions, two owners (C&F agreement SC-AGR-CF-003, Schedule 2):

1. **Is each C&F's allocation share right?** Shares follow orders (incl. free packs), H1 FY27. The current split is
   not in the extracts, so it is estimated as each C&F's share of stock received (supplied + change in stock).
   Demand Planning sets shares (Sch 2 §2.2). Today: raise Lucknow (20.8% of orders, ~18.6% of stock received) and
   Chennai; lower Kolkata (13.3% vs ~15.2%) and Bhiwandi.
2. **What should go back to the CDC?** No C&F-to-C&F transfer (Sch 2 §2.5). Stock above 2 months' cover goes back
   only when another C&F is out of that SKU, and only batches that keep at least 60% shelf life after the 14-day
   return (§7.1), freshest first. The Regional Distribution Manager requests, the Head of Supply Chain approves.
   Today: 56 return requests, ₹2.19 cr.

Filter by C&F (a short C&F also gets the SKUs it is out of and the returns that could refill them) or by SKU.

## Expiry watch lane (expiry_watch)
Weekly, per Regional Distribution Manager region. Code only, no model. Same rules as `analysis/p4_p6_fefo_rsl.py` and
the F4 sizing; it reproduces those figures (Kolkata 72–91% of packs shipped out of FEFO order Apr–Sep 2026; ₹27.02
lakh of Kolkata stock expiring by Jun 2027, all sellable if picked first; short-dated dispatch 7.6–10.7% in FY25,
2.4% in Q2 FY27). Three questions:

1. **Is each C&F picking first-expiry-first-out?** (C&F agreement 6.3.) Proposed rule: FEFO is broken if any SKU's
   oldest batch of six months ago is still on hand; at five C&Fs none is, at Kolkata 23 of 31 SKUs. Where broken, an
   oldest-first pick list the Head of Supply Chain can give the C&F in writing (6.3 allows a written batch instruction).
2. **Which batches are running out of shelf life?** At 70% shelf life left: pick first. Under 60%: a dispatch breaks
   §7.1, so it is flagged, not blocked. Under 60 days: blocked (Sch 2 §2.3). For each batch, how much would still
   turn short-dated, or reach the block unsold, if it is picked first at current outward.
3. **Which recent dispatches broke §7.1?** Last month's invoice lines below 60% shelf life, with the raw sales row.

## Layout
```
app.py              API routes only
config.py           every policy number, with its page reference
agent/data.py       loads the CSVs once; lookups with file and row
agent/rules.py      the §5 rules, plain Python
agent/scheme.py     December scheme lane: per-SKU evidence and the stockist checks
agent/allocation.py allocation lane: shares vs orders, returns to the CDC
agent/expiry.py     expiry watch lane: FEFO, batches losing shelf life, short-dated dispatch
agent/screen.py     input checks before the model
agent/prompts.py    prompts and the email schema
agent/tools.py      @tool wrappers for the investigate loop
agent/graph.py      state, nodes and edges
agent/llm.py        the model provider (OpenRouter), in one place
data/               cleaned extracts (data/cleaning_log.md)
public/             the screen: index.html, app.js, style.css
tests/              pytest, no API key needed
checks/             check_set.csv and run_checks.py
```

## Run it
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt uvicorn pytest httpx
cp .env.example .env               # put your OpenRouter key in .env
pytest -q                          # no key needed
python checks/run_checks.py        # email cases are skipped without a key
uvicorn app:app --reload           # http://127.0.0.1:8000
```

## Check set
`checks/check_set.csv` holds the 19 records agreed by hand in `checks/hand_check_worksheet.md`: 11 register claims,
4 mailbox emails, 2 scheme records, 1 allocation and 1 expiry watch. Each case checks the recommendation, which checks
did not pass, and the figures the worksheet agreed. `python checks/run_checks.py` runs them (emails need
`OPENROUTER_API_KEY`): 19 of 19 pass.

## Deploy
Follow the Build and Deploy Guide §04: private GitHub repo under the owner's account, import into Vercel (FastAPI preset),
set `OPENROUTER_API_KEY` and `MODEL`, deploy, check `/api/health`, move the function to `bom1` (Mumbai).
