"""Audit Studio source discovery and full-text acquisition for one topic against an isolated test API.

Local testing only (scripts/run_isolated_studio.py). Mirrors the UI: understand the topic, discover
sources, approve the top N, acquire full text, and report every source's access label, outcome and
failure reason. One local-model call (understand) unless --no-understand is given.

  .venv/bin/python scripts/acquisition_audit.py --email audit@example.com --approve 9 --out audit.json \
      --topic "The Role of Artificial Intelligence in Precision Agriculture: ..."
"""
import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_studio_e2e import Client, blank_project, source_from  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8010")
    parser.add_argument("--email", required=True)
    parser.add_argument("--topic", required=True)
    parser.add_argument("--approve", type=int, default=9, help="approve the top N discovered sources, as a user would")
    parser.add_argument("--no-understand", action="store_true")
    parser.add_argument("--recover", type=int, default=0, help="then run bounded evidence recovery to this target")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    client = Client(args.api)
    client.call("POST", "/api/v1/auth/signup", {"name": "Audit", "email": args.email, "password": "local-e2e-password"},
                expect=(201, 409))
    client.call("POST", "/api/v1/auth/login", {"email": args.email, "password": "local-e2e-password"})
    project = blank_project(args.topic)
    version = client.call("POST", f"/api/v1/studio/projects/{project['id']}/save",
                          {"version": 0, "project": project}).json()["version"]
    base = f"/api/v1/studio/projects/{project['id']}"
    report = {"topic": args.topic, "project_id": project["id"]}
    if not args.no_understand:
        started = time.monotonic()
        plan = client.call("POST", base + "/understand", {"version": version}).json()["plan"]
        project.update({key: value for key, value in plan.items() if key in project or key in {"keywords", "scope", "researchQuestions"}})
        version = client.call("POST", base + "/save", {"version": version, "project": project}).json()["version"]
        report["understand"] = {"seconds": round(time.monotonic() - started, 1), "plan": plan}
    started = time.monotonic()
    search = {"topic": args.topic, "domain": project.get("domain", ""), "objectives": project.get("objectives", ""),
              "problem": project.get("problem", ""), "keywords": project.get("keywords", [])}
    discovered = client.call("POST", "/api/v1/discovery/studio", search).json()["results"]
    report["discovery"] = {"seconds": round(time.monotonic() - started, 1), "count": len(discovered),
                           "access": dict(Counter(row.get("access") for row in discovered))}
    chosen = discovered[:args.approve]
    project["candidates"] = [source_from(row) for row in chosen]
    project["approved"] = [row["id"] for row in project["candidates"]]
    version = client.call("POST", base + "/save", {"version": version, "project": project}).json()["version"]
    ids = [row["id"] for row in project["candidates"] if row.get("fullTextGrant")]
    started = time.monotonic()
    results = []
    for start in range(0, len(ids), 8):
        results += client.call("POST", base + "/acquire", {"version": version, "source_ids": ids[start:start + 8]}).json()["sources"]
    by_id = {row["source_id"]: row for row in results}
    rows = []
    for source, record in zip(project["candidates"], chosen):
        outcome = by_id.get(source["id"], {"status": "no_full_text_grant"})
        rows.append({"title": source["title"][:100], "year": source.get("date"), "doi": source.get("doi"),
                     "access_label": record.get("access"), "pdf_url": bool(record.get("pdf_url")),
                     "publication_type": record.get("publication_type"), "identity": record.get("status"),
                     "outcome": outcome["status"], "reason": outcome.get("reason")})
    report["acquisition"] = {"seconds": round(time.monotonic() - started, 1),
                             "outcomes": dict(Counter(row["outcome"] for row in rows)), "sources": rows}
    for source in project["candidates"]:
        if source["id"] in by_id:
            outcome = by_id[source["id"]]
            source.update(fullTextStatus=outcome["status"], paperId=outcome.get("paper_id"), fullTextReason=outcome.get("reason"))
    version = client.call("POST", base + "/save", {"version": version, "project": project}).json()["version"]
    if args.recover:
        started = time.monotonic()
        recovered = client.call("POST", base + "/recover-evidence", {"version": version, "target": args.recover,
                                                                     "auto_approve": True}).json()
        report["recovery"] = {"seconds": round(time.monotonic() - started, 1), **{key: recovered[key] for key in (
            "indexed_before", "indexed_after", "target", "met_target", "attempts", "coverage")},
            "added": [row["title"][:100] for row in recovered["sources"]]}
    Path(args.out).write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps({key: value for key, value in report.items() if key != "understand"}, indent=1, default=str))


if __name__ == "__main__":
    main()
