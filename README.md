# Project Sankalp pilot: claim check

A LangGraph workflow that checks a stockist's expiry, breakage or short-supply claim against the returns policy
(CO-POL-014 v4.2 §5) and tells the Commercial Finance claims executive whether it can go straight through or needs a
person, with every number traced to a file and row. Fictional teaching material: keep this repository private.

## What it does
- **Claim number** (from the claims register): runs the four checks with no model needed.
- **Pasted email**: hides personal data, reads the claim lines with the model, then runs the same checks per line.

| Check | Rule | Policy |
|---|---|---|
| window | Near expiry / expired: 90 days before to 90 days after expiry. Breakage / short supply: 7 days from the invoice | §5.2 p.3 |
| invoice | Invoice exists, billed this batch to this stockist at this C&F. No reference: batch invoiced to the stockist **and** an Area Manager approval naming the claim number | §5.3, §5.1, §8.3, §5.4 p.3–4 |
| quantity | This claim plus earlier live claims ≤ packs invoiced incl. free | §5.5 p.3 |
| earlier claim | Any earlier claim on the same stockist and batch goes to a person | §5.6 p.4 |

Straight through only if all four pass. Anything that cannot be tested goes to a person with the reason; the tool
never rejects. Batches made before Oct 2023 are escalated as "batch predates the data". A claim the register already
shows as credited or rejected gets the headline "Already credited: <credit note> on <date>, no new credit note" (or
"Already rejected"); the four checks still run as a review of that decision (`review` in the result).

## Layout
```
app.py              API routes only
config.py           every policy number, with its page reference
agent/data.py       loads the CSVs once; lookups with file and row
agent/rules.py      the §5 rules, plain Python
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
`checks/check_set.csv` holds 21 cases: 14 register claims and 7 mailbox emails. **Provisional:** expected outcomes for
register claims come from the independent analysis scripts (`analysis/p3_claims.py`), and for emails from reading them
by hand. To be replaced by the 15 claims the claims team agrees by hand.

## Deploy
Follow the Build and Deploy Guide §04: private GitHub repo under the owner's account, import into Vercel (FastAPI preset),
set `OPENROUTER_API_KEY` and `MODEL`, deploy, check `/api/health`, move the function to `bom1` (Mumbai).
