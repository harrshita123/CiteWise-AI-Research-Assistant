"""Summarize a Research Studio manuscript run from an isolated ``citewise_e2e_*`` database.

Reports per-stage model calls, measured input/output tokens and durations (from recorded usage), the
saved manuscript (sections, words, claim statuses), and efficiency ratios. Read-only.

  .venv/bin/python scripts/studio_run_report.py --database citewise_e2e_powercheck --run d8f40f4b11 [--out r.json] [--text]
"""
import argparse
import json
import re
from pymongo import MongoClient


def usage_entries(artifact):
    usage = artifact.get("usage") or {}
    return [usage, *(usage.get("batches") or [])]


def report(database, run_prefix, mongo="mongodb://127.0.0.1:27017"):
    if not database.startswith("citewise_e2e_"):
        raise SystemExit("Only isolated citewise_e2e_* databases are read.")
    db = MongoClient(mongo)[database]
    run = db.orchestra_runs.find_one({"_id": {"$regex": "^" + re.escape(run_prefix)}})
    record = db.studio_projects.find_one({"_id": f"{run['owner']}:{run['project']}"})
    project = record["project"]
    stages = []
    totals = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0}
    for artifact in run["artifacts"]:
        row = {"role": artifact["role"], "calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0}
        for entry in usage_entries(artifact):
            row["calls"] += entry.get("dispatch_count") or 0
            row["input_tokens"] += entry.get("input_tokens") or 0
            row["output_tokens"] += entry.get("output_tokens") or 0
            row["seconds"] += (entry.get("duration_ms") or 0) / 1000
        data = artifact.get("data") or {}
        if artifact["role"] == "final_verify":
            row.update({key: data.get(key) for key in ("claim_count", "batch_count", "failed_batches", "revision_attempts", "revised")},
                       removed=len(data.get("removed") or []))
        if artifact["role"] in {"section", "literature"}:
            row["written"] = data.get("written")
        row["seconds"] = round(row["seconds"], 1)
        stages.append(row)
        for key in totals:
            totals[key] += row[key]
    totals["seconds"] = round(totals["seconds"], 1)
    bodies = {row["id"]: row.get("body", "") for row in project["sections"]}
    live = [claim for claim in project.get("claims", []) if claim.get("text") and claim["text"] in bodies.get(claim.get("sectionId"), "")]
    statuses = {}
    for claim in live:
        statuses[claim["status"]] = statuses.get(claim["status"], 0) + 1
    model_sections = [row for row in project["sections"] if (row.get("generated") or {}).get("state") not in
                      {"deterministic", "references", "author_supplied"} and row["title"] not in {"Keywords", "References", "Literature Search and Selection"}]
    words = sum(len(row["body"].split()) for row in project["sections"])
    generated_words = sum(len(row["body"].split()) for row in model_sections)
    verified = statuses.get("Supported", 0) + statuses.get("Partially supported", 0)
    supported = statuses.get("Supported", 0)
    tokens = totals["input_tokens"] + totals["output_tokens"]
    return {
        "database": database, "run": run["_id"][:12], "status": run["status"], "reason": run.get("reason"),
        "topic": project["topic"], "admitted_dispatches": run["dispatches"], "expected_dispatches": run["expected_dispatches"],
        "request_limit": run["request_limit"], "retry_count": run.get("retry_count"),
        "elapsed_seconds": round((run["updated"] - run["created"]).total_seconds(), 1)
        if run.get("updated") and run.get("created") else None,
        "measured": totals, "stages": stages,
        "manuscript": {"sections": len(project["sections"]), "filled": sum(bool(v.strip()) for v in bodies.values()),
                       "words": words, "model_written_words": generated_words, "claim_statuses": statuses,
                       "verification": {k: (project.get("verification") or {}).get(k) for k in ("status", "counts", "failedBatches")},
                       "removed": len((project.get("verification") or {}).get("removed") or []),
                       "revised": len((project.get("verification") or {}).get("revised") or []),
                       "references": len(project.get("references") or []),
                       "unverified_references": sum(not row.get("verified") for row in project.get("references") or []),
                       "citation_markers_in_text": sum(len(re.findall(r"\[@source-|\[\d+\]|doi\.org|\bdoi:", v)) for k, v in bodies.items()
                                                       if not any(r["id"] == k and r["title"] == "References" for r in project["sections"]))},
        "efficiency": {"tokens_total": tokens,
                       "tokens_per_supported_claim": round(tokens / supported, 1) if supported else None,
                       "tokens_per_model_written_word": round(tokens / generated_words, 1) if generated_words else None,
                       "tokens_per_verified_claim": round(tokens / verified, 1) if verified else None,
                       "calls_per_verified_claim": round(totals["calls"] / verified, 3) if verified else None},
        "sections": [{"title": row["title"], "state": (row.get("generated") or {}).get("state"), "words": len(row["body"].split()),
                      "missing": (row.get("generated") or {}).get("missing")} for row in project["sections"]],
        "text": {row["title"]: row["body"] for row in project["sections"]},
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--mongo", default="mongodb://127.0.0.1:27017")
    parser.add_argument("--out")
    parser.add_argument("--text", action="store_true", help="print manuscript text")
    args = parser.parse_args()
    result = report(args.database, args.run, args.mongo)
    if args.out:
        with open(args.out, "w") as handle:
            json.dump(result, handle, indent=2, default=str)
    shown = dict(result)
    if not args.text:
        shown.pop("text")
    print(json.dumps(shown, indent=1, default=str))


if __name__ == "__main__":
    main()
