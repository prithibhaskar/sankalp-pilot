"""Run the check set and compare each result with what was expected. Run from the repo root:

    python checks/run_checks.py            # claim-number cases; email cases too if OPENROUTER_API_KEY is set

PROVISIONAL: expected outcomes for register claims come from analysis/p3_claims.py (independent pandas code), and for
emails from reading them by hand. Replace with the 15 claims Neha Bansal's team agrees by hand (open question).
"""
import csv
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
from agent import data  # noqa: E402
from agent.graph import run  # noqa: E402

HERE = Path(__file__).resolve().parent


def not_passed(r: dict) -> set[str]:
    out = {c["rule"] for c in r["checks"] if c["passed"] is not True}
    text = " ".join(r["reasons"])
    if "predates the data" in text:
        out.add("batch predates the data")
    if "not found in the batch master" in text:
        out.add("batch not found")
    return out


def main() -> int:
    emails = {e["email_id"]: e for e in data.table("claim_emails").to_dict("records")}
    has_key = bool(os.getenv("OPENROUTER_API_KEY"))
    passed = failed = skipped = 0
    for case in csv.DictReader(open(HERE / "check_set.csv")):
        if case["input"] == "email":
            if not has_key:
                skipped += 1
                print(f"SKIP  {case['id']:15} needs the model (no OPENROUTER_API_KEY)")
                continue
            e = emails[case["id"]]
            stk = e["stockist_code_by_mailbox_rule"] if isinstance(e["stockist_code_by_mailbox_rule"], str) else None
            out = run(text=e["body"], claim_date=str(e["received_date"])[:10], stockist_code=stk)
        else:
            out = run(claim_no=case["id"], approval=case["approval"] or None)
        recs = [r.get("review", r["recommendation"]) for r in out["results"]]  # processed claims: the checks' verdict
        got_np = set().union(*[not_passed(r) for r in out["results"]]) if out["results"] else set()
        want_recs = [x.strip() for x in case["expected"].split("|")]
        want_np = {x for x in case["expected_not_passed"].split(";") if x}
        rec_ok = len(recs) == len(want_recs) if len(want_recs) > 1 else True
        rec_ok = rec_ok and all(any(g.startswith(w) for g in recs) for w in want_recs)
        ok = rec_ok and got_np == want_np
        passed += ok
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']:15} {case['case']}")
        if not ok:
            print(f"      expected {want_recs} not passed {sorted(want_np)}\n      got      {recs} not passed {sorted(got_np)}")
    print(f"\n{passed} passed, {failed} failed, {skipped} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
