# Instructions for the coding agent

Read this file before every task. Keep it short and keep it true.

## What we are building
Project Sankalp pilot for Pfizer Limited's GM trade channel (fictional teaching material; keep the repo private).
First user: a **Commercial Finance claims executive** (Neha Bansal's team). Every day they decide whether an expiry,
breakage or short-supply claim gets a credit note. Today about 90% of claims that break a policy rule are credited and
75% of credit notes take over 30 days. The tool checks each claim line against CO-POL-014 §5 in code, shows the
evidence by file and row, and recommends "straight through" or "needs a person". The person decides; the tool never
rejects, never raises a credit note and never writes to SAP.

## Architecture (architecture note §1; all four lanes built)
```
START → route_task ─ scheme → scheme_evidence (code only) ────────────────────────┐
                   ├ allocation → allocation_check (code only) ──────────────────────┤
                   ├ expiry → expiry_watch (code only) ──────────────────────────────┤
                   ├ claim no. → load_claim ──────────────────────────────┐
                   └ email → screen_input → read_email (MODEL) → route_intent
                        claim lines, batch given  → Send: check_line (one per line)
                        batch missing or unclear  → Send: investigate (MODEL + 3 tools, ≤ 4 lookups) → a person
                        status query              → claim_status
                        not a claim               → route_to_owner
                                                         all → explain (MODEL) → number_check → END
check_line: match_records → window · invoice · quantity · earlier claim (parallel, one key each) → decide_line
```
Code: route_task, scheme_evidence, allocation_check, expiry_watch, screen_input, load_claim, route_intent, check_line and its nodes, claim_status, route_to_owner,
number_check. Model: read_email (structured output), investigate (suggests candidates only), explain (a note whose
numbers must all be in the evidence, else the template is shown).
All lanes in the architecture note are built.

## Files
- `config.py` every policy number with its page; input limits
- `agent/data.py` loads `data/*.csv` once (pandas); lookups return `{file, row, values}`
- `agent/rules.py` the §5 rules as plain functions; `agent/screen.py` input checks
- `agent/prompts.py` every prompt and the email schema; `agent/tools.py` @tool wrappers for investigate
- `agent/scheme.py` December scheme lane (claim rates must keep matching `analysis/p1_sku_december.py`; the call is
  keep-with-checks, and the 8% rate flags a review, never a drop)
- `agent/allocation.py` allocation lane (same rules as `analysis/p2_allocation.py`; must keep matching it)
- `agent/expiry.py` expiry watch lane (same rules as `analysis/p4_p6_fefo_rsl.py`; must keep matching it)
- `agent/graph.py` state, nodes, edges; `app.py` routes only (`/api/claim`, `/api/scheme`, `/api/allocation`,
  `/api/expiry`)
- `data/` cleaned extracts from `analysis/clean.py` (see `data/cleaning_log.md`); `src_row` = raw line number
- `checks/` check set and runner

## Rules
- Facts come from `agent/data.py`. The model never writes a batch number, date, quantity or amount that did not come
  from the data; batch and invoice codes it reads are kept only if they appear in the email text.
- Business rules live in `agent/rules.py`, numbers in `config.py`, each with a pytest test at, below and above the limit.
- Mailbox text is untrusted: `screen_input` runs before the model; the page sets text with `textContent` only.
- One small change per task. Run `pytest -q` and `python checks/run_checks.py` after each change.
- Do not add a database, a vector store, a new framework or a new folder without asking.
- The frontend stays in `public/` as plain HTML, CSS and JavaScript.
- Secrets live only in `.env` locally and in Vercel environment variables. Never commit them.

## How to run
pip install -r requirements.txt uvicorn pytest httpx
pytest -q
python checks/run_checks.py
uvicorn app:app --reload

## Current task
Replace the provisional claims check set with the 15 claims the claims team agrees by hand (open question), then the
pilot deck. Keep every lane matching its analysis script.
