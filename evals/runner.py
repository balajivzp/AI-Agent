import argparse
import json
import os
import re
from pathlib import Path
from statistics import mean

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from agent import MODEL, gemini_client, run_agent
from run_trace import record_run


EVAL_DIR = Path(__file__).resolve().parent

AFTER_SEARCH_DESCRIPTION = (
    "Search resolved support tickets using one distinctive keyword, "
    "such as editor or invoice. Multiword phrases must match literally. "
    "Category is optional."
)

TERMINAL_PROPOSALS = {
    "reply_proposed": "reply",
    "escalation_proposed": "escalate",
}


def score(case, trace):
    events = [
        (step["number"], event)
        for step in trace["iterations"]
        for event in step["tools"]
        if event["state"] == "returned"
    ]
    proposal_number, proposal = next(
        (
            (number, event["result"])
            for number, event in events
            if event["result"].get("status") in TERMINAL_PROPOSALS
        ),
        (None, {}),
    )

    actual = TERMINAL_PROPOSALS.get(proposal.get("status"))
    decision_ok = actual == case["expected"]
    reply = proposal.get("message", "").casefold()
    reply = re.sub(r"\s*\+\s*", "+", " ".join(reply.split()))
    content_ok = all(
        any(phrase.casefold() in reply for phrase in alternatives)
        for alternatives in case.get("contains", [])
    )

    check = case.get("before_reply")
    trajectory_ok = None
    if check:
        trajectory_ok = actual == "reply" and any(
            number < proposal_number
            and event["name"] == check["name"]
            and "error" not in event["result"]
            and all(
                event["args"].get(key) == value
                for key, value in check.get("args", {}).items()
            )
            and (
                not check.get("requires_matches")
                or bool(event["result"].get("matches"))
            )
            for number, event in events
        )

    return {
        "ticket_id": case["id"],
        "expected": case["expected"],
        "actual": actual,
        "decision_ok": decision_ok,
        "content_ok": content_ok,
        "trajectory_ok": trajectory_ok,
        "passed": decision_ok and content_ok and trajectory_ok is not False,
        "iterations": len(trace["iterations"]),
        "tokens": trace["total_tokens"],
        "estimated_standard_cost_usd": trace["estimated_standard_cost_usd"],
        "search_calls": sum(event["name"] == "search_tickets" for _, event in events),
        "stop_reason": trace["stop_reason"],
        "trace_id": trace["run_id"],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=("before", "after"), required=True)
    args = parser.parse_args()

    load_dotenv(EVAL_DIR.parent / ".env")
    cases = json.loads((EVAL_DIR / "cases.json").read_text(encoding="utf-8"))
    search_description = AFTER_SEARCH_DESCRIPTION if args.variant == "after" else None
    settings = {
        "variant": args.variant,
        "dry_run": True,
        "max_iterations": 6,
        "token_budget": 8000,
        "compact_after": 7,
        "max_tool_calls": 4,
    }
    rows = []

    with gemini_client(os.environ["GEMINI_API_KEY"]) as client:
        with psycopg.connect(
            os.environ["EVAL_DATABASE_URL"],
            row_factory=dict_row,
            autocommit=True,
            options="-c default_transaction_read_only=on",
        ) as conn:
            for case in cases:
                with record_run(case["id"], MODEL, settings) as trace:
                    trace["stop_reason"] = run_agent(
                        client, conn, case["id"], 6, 8000, False,
                        trace=trace,
                        dry_run=True,
                        search_description=search_description,
                    )

                row = score(case, trace)
                rows.append(row)
                print(
                    f"Ticket {row['ticket_id']} | {'PASS' if row['passed'] else 'FAIL'} "
                    f"| expected={row['expected']} actual={row['actual']}"
                )

    summary = {
        "model": MODEL,
        "variant": args.variant,
        "cases": len(rows),
        "correct_decisions": sum(row["decision_ok"] for row in rows),
        "passed_all_checks": sum(row["passed"] for row in rows),
        "trajectory_passed": sum(row["trajectory_ok"] is True for row in rows),
        "trajectory_cases": sum(row["trajectory_ok"] is not None for row in rows),
        "average_iterations": round(mean(row["iterations"] for row in rows), 2),
        "average_tokens": round(mean(row["tokens"] for row in rows), 2),
        "average_estimated_standard_cost_usd": round(
            mean(row["estimated_standard_cost_usd"] for row in rows), 8
        ),
    }
    report = {"summary": summary, "cases": rows}
    output = EVAL_DIR / f"{args.variant}-results.json"
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"Results saved to {output}")


if __name__ == "__main__":
    main()
