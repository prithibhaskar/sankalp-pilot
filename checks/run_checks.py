"""Run the check set and compare each result with what was agreed by hand. Run from the repo root:

    python checks/run_checks.py            # email cases need OPENROUTER_API_KEY (in .env); others run without a model

The 19 records and their agreed answers are in checks/hand_check_worksheet.md. Each case passes only if:
- one of the results' recommendations starts with `expected` (a lane can return several, e.g. share and return);
- for an already processed claim, the checks' verdict (`review`) starts with `expected_review`;
- the set of checks that did not pass equals `expected_not_passed` (claims and emails);
- every " | "-separated item of `expected_contains` appears in the results the screen shows.
"""
import csv
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
from agent import allocation, data, expiry, scheme  # noqa: E402
from agent.graph import run  # noqa: E402

HERE = Path(__file__).resolve().parent


def not_passed(r: dict) -> set[str]:
    out = {c["rule"] for c in r.get("checks", []) if c["passed"] is not True}
    text = " ".join(r.get("reasons", []))
    if "predates the data" in text:
        out.add("batch predates the data")
    if "not found in the batch master" in text:
        out.add("batch not found")
    return out


def results_for(case: dict, emails: dict) -> tuple[list[dict], object]:
    """The results, and everything the screen shows (for claims and emails, the injection flags too)."""
    kind, key, scope = case["input"], case["id"], case["scope"] or None
    if kind == "email":
        e = emails[key]
        stk = e["stockist_code_by_mailbox_rule"] if isinstance(e["stockist_code_by_mailbox_rule"], str) else None
        out = run(text=e["body"], claim_date=str(e["received_date"])[:10], stockist_code=stk)
        return out["results"], out
    if kind == "claim_no":
        out = run(claim_no=key, approval=case["approval"] or None)
        return out["results"], out
    if kind == "scheme":
        res = scheme.results(sku_code=key, stockist_code=scope)
    elif kind == "allocation":
        res = allocation.results(cnf_code=scope, sku_code=key)
    elif kind == "expiry":
        res = expiry.results(cnf_code=scope, sku_code=key)
    else:
        raise ValueError(f"unknown input {kind}")
    return res, res


def check(case: dict, res: list[dict], everything) -> list[str]:
    """What is wrong with this result; empty when it matches the agreed answer."""
    wrong = []
    recs = [r.get("recommendation", "") for r in res]
    want = case["expected"]
    lane = case["input"] in ("claim_no", "email")
    hit = any(g.startswith(want) for g in recs)
    if not hit:
        wrong.append(f"recommendation: expected '{want}…', got {recs}")
    if case["expected_review"]:
        got = [r.get("review", "") for r in res]
        if not any(g.startswith(case["expected_review"]) for g in got):
            wrong.append(f"review: expected '{case['expected_review']}…', got {got}")
    if lane:
        got_np = set().union(*[not_passed(r) for r in res]) if res else set()
        want_np = {x for x in case["expected_not_passed"].split(";") if x}
        if got_np != want_np:
            wrong.append(f"checks not passed: expected {sorted(want_np)}, got {sorted(got_np)}")
    shown = json.dumps(everything, ensure_ascii=False, default=str)
    for item in [x.strip() for x in case["expected_contains"].split(" | ") if x.strip()]:
        if item not in shown:
            wrong.append(f"not shown: {item}")
    return wrong


def main() -> int:
    emails = {e["email_id"]: e for e in data.table("claim_emails").to_dict("records")}
    has_key = bool(os.getenv("OPENROUTER_API_KEY"))
    passed = failed = skipped = 0
    for case in csv.DictReader(open(HERE / "check_set.csv", encoding="utf-8")):
        label = f"{case['record']:>2}  {case['id']:15} {case['case']}"
        if case["input"] == "email" and not has_key:
            skipped += 1
            print(f"SKIP  {label}  (needs the model: no OPENROUTER_API_KEY)")
            continue
        wrong = check(case, *results_for(case, emails))
        passed += not wrong
        failed += bool(wrong)
        print(f"{'PASS' if not wrong else 'FAIL'}  {label}")
        for w in wrong:
            print(f"        {w}")
    print(f"\n{passed} passed, {failed} failed, {skipped} skipped, of {passed + failed + skipped}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
