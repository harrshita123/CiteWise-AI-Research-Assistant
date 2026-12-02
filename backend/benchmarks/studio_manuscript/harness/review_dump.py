"""Read-only: dump every verifier decision of one benchmark manuscript with its full cited evidence, for human-style review."""
import os
import json, re, sys
from difflib import SequenceMatcher
from pymongo import MongoClient
pid, out = sys.argv[1], sys.argv[2]
db = MongoClient(os.environ.get("CITEWISE_BENCH_MONGO", "mongodb://127.0.0.1:27017"))[os.environ.get("CITEWISE_BENCH_DB", "citewise_e2e_quality")]
p = next(d for d in db.studio_projects.find() if (d.get("project") or {}).get("id") == pid)["project"]
jobs = list(db.orchestra_runs.find({"project": pid}).sort("created", 1))  # drafts may come from any job of the project
titles = {s["id"]: s["title"] for s in p["sections"]}
profiles = {c["id"]: " ".join(str(c.get(k) or "") for k in ("title", "authors", "date")) for c in p.get("candidates", [])}
body = {s["id"]: s["body"] for s in p["sections"]}
drafts = []
for a in (artifact for job in jobs for artifact in job["artifacts"]):
    d = a.get("data") or {}
    if a["role"] in {"section", "literature"}:
        ev = {row["alias"]: row for row in d.get("evidence", []) if isinstance(row, dict)}
        for c in d.get("claims", []):
            drafts.append((c["text"], [ev[x]["text"] for x in c.get("passages", []) if x in ev]))
rows = []
for c in p["claims"]:
    if not c.get("passageId") or not c.get("text") or c["text"] not in body.get(c.get("sectionId"), ""):
        continue
    ev = c.get("evidencePassages") or []
    rows.append({"decision": "accepted", "status": c["status"], "reason": c.get("reason"), "section": titles.get(c["sectionId"]),
                 "claim": c["text"], "quote": c.get("supportingQuote"), "evidence": [e.get("text", "") for e in ev] or [c.get("passage")],
                 "sourceId": c.get("sourceId"), "profile": profiles.get(c.get("sourceId"), "")})
for r in (p.get("verification") or {}).get("removed", []):
    best = max(drafts, key=lambda d: SequenceMatcher(None, d[0][:300], r["text"][:300]).ratio(), default=("", []))
    rows.append({"decision": "removed", "status": r.get("status"), "reason": r.get("reason"), "section": titles.get(r.get("sectionId")),
                 "claim": r["text"], "evidence": best[1], "match": round(SequenceMatcher(None, best[0][:300], r["text"][:300]).ratio(), 2)})
json.dump(rows, open(out, "w"), indent=1)
from collections import Counter
print(len(rows), Counter((r["decision"], r["status"]) for r in rows))
