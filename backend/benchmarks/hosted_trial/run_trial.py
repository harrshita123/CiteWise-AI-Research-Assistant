"""Bounded hosted DeepSeek trial runner. Billable: it refuses to start without explicit approval.

It drives a running, isolated CiteWise API (hosted routes configured, concurrency 1, no paid fallback) and reads
the hosted usage ledger before every case. A case starts only if the dispatches already made plus its ceiling stay
within the trial total, and the committed spend plus its worst-case reserve stays within the trial budget. A case
that needs more dispatches than its ceiling stops the trial. The ledger's own daily cap (DEEPSEEK_LIMITS_JSON)
remains the hard spending limit.

  CITEWISE_TRIAL_APPROVED=yes python benchmarks/hosted_trial/run_trial.py --api https://staging.example \\
      --email trial@example.com --password-env TRIAL_PASSWORD --mongo-env MONGODB_URI --database citewise_staging \\
      --account <DEEPSEEK_BILLING_ACCOUNT> --project <studio project id> --section <section id> --out trial.json \\
      --i-have-approval

Correctness and citation accuracy are judged by a reviewer from the saved output against ``expected``.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from pymongo import MongoClient

HERE = Path(__file__).resolve().parent


def ledger_totals(database, account, since):
    attempts = list(database["hosted_usage_attempts"].find({"account": account, "created": {"$gte": since}}))
    # An open reservation counts as dispatched until it is settled; only a recorded non-dispatch is excluded.
    dispatched = [row for row in attempts if row.get("dispatched", True) is not False]
    return {"dispatches": len(dispatched), "micros": sum(row.get("accounted_micros", row.get("reserved_micros", 0)) for row in attempts),
            "rows": attempts}


def usage_of(rows):
    keys = ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens", "total_tokens")
    return {"models": sorted({row["model"] for row in rows}), "dispatches": sum(row.get("dispatched") is not False for row in rows),
            **{key: sum(row.get(key) or 0 for row in rows) for key in keys},
            "calculated_micros": sum(row.get("calculated_micros") or 0 for row in rows),
            "accounted_micros": sum(row.get("accounted_micros") or 0 for row in rows),
            "usage_unknown": sum(row.get("state") == "usage_unknown" for row in rows),
            "categories": sorted({row.get("category") or "" for row in rows})}


def main():
    parser = argparse.ArgumentParser()
    for name in ("api", "email", "password-env", "mongo-env", "database", "account", "out"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--project")
    parser.add_argument("--section")
    parser.add_argument("--worst-case-micros", type=int, default=40000, help="largest single-case reserve to keep free")
    parser.add_argument("--i-have-approval", action="store_true")
    args = parser.parse_args()
    if os.environ.get("CITEWISE_TRIAL_APPROVED") != "yes" or not args.i_have_approval:
        sys.exit("Refusing to run: this trial makes billable calls. Set CITEWISE_TRIAL_APPROVED=yes and pass "
                 "--i-have-approval only after the owner has approved it.")
    plan = json.loads((HERE / "plan.json").read_text())
    limits = plan["limits"]
    database = MongoClient(os.environ[args.mongo_env])[args.database]
    since = datetime.now(timezone.utc)
    session = requests.Session()
    session.headers["Origin"] = args.api
    session.post(f"{args.api}/api/v1/auth/login", json={"email": args.email, "password": os.environ[args.password_env]},
                 timeout=30).raise_for_status()
    library = session.get(f"{args.api}/api/v1/papers?status=ready", timeout=30).json()
    library = library.get("papers", library) if isinstance(library, dict) else library
    papers = {key: next((row["id"] for row in library if name.casefold() in (row.get("filename") or "").casefold()
                         or name.casefold() in ((row.get("publication_identity") or {}).get("title") or "").casefold()), None)
              for key, name in plan["papers"].items()}
    results, stopped = [], None
    for case in plan["cases"]:
        before = ledger_totals(database, args.account, since)
        if before["dispatches"] + case["ceiling"] > limits["max_dispatches"]:
            stopped = f"{case['id']}: dispatch total would exceed {limits['max_dispatches']}"
            break
        if before["micros"] + args.worst_case_micros > limits["max_micros"]:
            stopped = f"{case['id']}: budget headroom below one worst-case reserve"
            break
        started = time.monotonic()
        if case["kind"] == "ask":
            body = {"paper_id": papers[case["paper"]], "question": case["question"],
                    "allow_external": bool(case.get("allow_external"))}
            reply = session.post(f"{args.api}/api/v1/research/ask", json=body, timeout=900)
        elif case["kind"] == "compare":
            reply = session.post(f"{args.api}/api/v1/research/compare", timeout=900,
                                 json={"paper_ids": [papers[key] for key in case["papers"]], "question": case["question"]})
        else:
            if not args.project or not args.section:
                stopped = f"{case['id']}: --project and --section are required for Studio cases"
                break
            base = f"{args.api}/api/v1/studio/projects/{args.project}"
            version = session.get(base, timeout=30).json()["version"]
            body = {"version": version, "task": case["task"], "section_id": args.section, "request_limit": case["ceiling"],
                    **({"action": case["action"]} if case.get("action") else {})}
            run = session.post(f"{base}/orchestra/runs", json=body, timeout=60)
            reply = run
            if run.ok:
                run_id = run.json()["id"]
                while True:
                    time.sleep(3)
                    reply = session.get(f"{base}/orchestra/runs/{run_id}", timeout=30)
                    if reply.json().get("status") in {"completed", "awaiting_review", "failed", "cancelled"}:
                        break
        after = ledger_totals(database, args.account, since)
        own = [row for row in after["rows"] if row["_id"] not in {item["_id"] for item in before["rows"]}]
        payload = reply.json() if reply.content else {}
        usage = usage_of(own)
        results.append({"id": case["id"], "http_status": reply.status_code, "seconds": round(time.monotonic() - started, 1),
                        "expected": case["expected"], "checks": case["checks"], "ceiling": case["ceiling"], "usage": usage,
                        "status": payload.get("status"), "answer": payload.get("answer"), "claims": payload.get("claims"),
                        "sources": [{key: row.get(key) for key in ("id", "page_number", "highlight_text", "document_name")}
                                    for row in payload.get("sources") or []],
                        "external_sources": payload.get("external_sources"), "reason": payload.get("reason"),
                        "correct": None, "citations_correct": None, "billed_micros": None})
        if usage["dispatches"] > case["ceiling"]:
            stopped = f"{case['id']}: used {usage['dispatches']} dispatches, ceiling {case['ceiling']}"
            break
    total = ledger_totals(database, args.account, since)
    report = {"started": since.isoformat(), "limits": limits, "stopped": stopped, "cases": results,
              "total": usage_of(total["rows"]), "note": "billed_micros stays null until reconciled with the provider invoice"}
    Path(args.out).write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str))
    print(json.dumps({"stopped": stopped, "total": report["total"]}, indent=1, default=str))


if __name__ == "__main__":
    main()
