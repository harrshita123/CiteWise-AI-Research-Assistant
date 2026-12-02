"""Matched engine comparison on identical prepared sources (local testing only; isolated DB; local Ollama).

python compare.py --api http://127.0.0.1:8031 --source-project <id> --label current --out result.json
Clones the source project's prepared state (approved sources, outline, indexes) into a new project with empty
sections, no claims and an empty literature matrix, then runs one full manuscript job and reports measured usage.
"""
import os
import argparse, json, time, uuid
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone

import requests
from pymongo import MongoClient

parser = argparse.ArgumentParser()
parser.add_argument("--api", required=True)
parser.add_argument("--source-project", required=True)
parser.add_argument("--label", required=True)
parser.add_argument("--email", default="browser-new@example.com")
parser.add_argument("--out", required=True)
parser.add_argument("--engine", default="", help="engine label recorded with the result, e.g. v12 or commit 7994d70")
parser.add_argument("--fingerprint", default="", help="working-tree fingerprint of the engine that served the run")
args = parser.parse_args()

db = MongoClient(os.environ.get("CITEWISE_BENCH_MONGO", "mongodb://127.0.0.1:27017"))[os.environ.get("CITEWISE_BENCH_DB", "citewise_e2e_quality")]
session = requests.Session()
session.headers["Origin"] = "http://localhost:5180"
for attempt in range(60):  # the isolated API may still be starting after a database switch
    try:
        login = session.post(args.api + "/api/v1/auth/login", json={"email": args.email, "password": "local-e2e-password"})
        if login.status_code < 500:
            break
    except requests.ConnectionError:
        pass
    time.sleep(2)
login.raise_for_status()
base = args.api + "/api/v1/studio/projects"
source = session.get(f"{base}/{args.source_project}").json()["project"]
project = deepcopy(source)
project.update(id=str(uuid.uuid4()), title=f"[{args.label}] {source['title']}", updated=datetime.now(timezone.utc).isoformat(),
               claims=[], suggestions=[], versions=[], stage="Write", editor=True)
for key in ("verification", "references", "review", "tables"):
    project.pop(key, None)
for section in project["sections"]:
    section["body"] = ""
    section.pop("generated", None)
review = project.get("literatureReview") or {}
project["literatureReview"] = {"columns": [], "notes": {}}  # both engines extract the matrix themselves
saved = session.post(f"{base}/{project["id"]}/save", json={"version": 0, "project": project})
saved.raise_for_status()
version = saved.json()["version"]
def decode_speed():
    """Measured local decode speed just before the run (tokens/s); wall time is only comparable at similar speeds."""
    try:
        reply = requests.post("http://127.0.0.1:11434/api/generate", json={"model": "deepseek-r1:8b", "prompt": "Say OK.",
                              "stream": False, "think": False, "options": {"num_predict": 40}}, timeout=120).json()
        return round(reply["eval_count"] / reply["eval_duration"] * 1e9, 2)
    except Exception:
        return None
decode_before = decode_speed()
started = time.time()
run = session.post(f"{base}/{project['id']}/orchestra/runs", json={"version": version, "task": "manuscript", "instructions": "",
                   "venue": "article", "prepare_matrix": True, "length": "standard"})
run.raise_for_status()
run = run.json()
resumes = 0
while True:
    time.sleep(10)
    state = session.get(f"{base}/{project['id']}/orchestra/runs/{run['id']}").json()
    if state["status"] in {"completed", "cancelled"}:
        break
    if state["status"] == "failed":
        if state.get("reason") in {"ollama_timeout", "worker_interrupted", "ollama_queue_timeout", "ollama_empty_output", "stage_unavailable"} and resumes < 6:
            resumes += 1
            time.sleep(5)
            if session.post(f"{base}/{project['id']}/orchestra/runs/{run['id']}/retry").status_code >= 400:
                time.sleep(20)
            continue
        break
elapsed = time.time() - started
job = db.orchestra_runs.find_one({"_id": run["id"]})
final = session.get(f"{base}/{project['id']}").json()["project"]
calls = inp = out = 0
by_stage = Counter()
for artifact in job["artifacts"]:
    usage = artifact.get("usage") or {}
    for row in (usage.get("batches") if usage.get("batches") is not None else [usage]):
        calls += row.get("dispatch_count") or 0
        inp += row.get("input_tokens") or 0
        out += row.get("output_tokens") or 0
        by_stage[row.get("stage") or artifact["role"]] += (row.get("input_tokens") or 0) + (row.get("output_tokens") or 0)
sections, drafted, supported_total = [], 0, 0
for section in final["sections"]:
    live = [c for c in final["claims"] if c.get("sectionId") == section["id"] and c.get("text") and c["text"] in section["body"] and c.get("passageId")]
    counts = Counter(c["status"] for c in live)
    assessed = sum(counts[k] for k in ("Supported", "Partially supported", "Unsupported", "Conflicting"))
    tally = (section.get("generated") or {}).get("tally")
    drafted += (tally or {}).get("drafted", 0)
    supported_total += counts["Supported"]
    sections.append({"title": section["title"], "words": len(section["body"].split()), "state": (section.get("generated") or {}).get("state"),
                     "coverage": round(100 * counts["Supported"] / assessed) if assessed else None, "counts": dict(counts), "tally": tally})
result = {"label": args.label, "engine": args.engine, "fingerprint": args.fingerprint, "database": os.environ.get("CITEWISE_BENCH_DB", "citewise_e2e_quality"),
          "source_project": args.source_project, "decode_tokens_per_second_before": decode_before,
          "project": project["id"], "status": job["status"], "reason": job.get("reason"), "resumes": resumes,
          "dispatches_admitted": job["dispatches"], "recorded_calls": calls, "input_tokens": inp, "output_tokens": out,
          "tokens_by_stage": dict(by_stage), "wall_seconds": round(elapsed),
          # "words" counts every section including References (kept for comparison with earlier runs);
          # words_body excludes References; words_evidence also excludes sections built from records.
          "words": sum(row["words"] for row in sections),
          "words_body": sum(row["words"] for row in sections if row["title"].strip().lower() != "references"),
          "words_evidence": sum(row["words"] for row in sections if row["title"].strip().lower() != "references"
                                and row["state"] not in {"deterministic", "references", "author_supplied"}), "sections_with_text": sum(1 for row in sections if row["words"]),
          "sections_total": len(sections), "supported": supported_total, "drafted_recorded": drafted,
          "verification": final.get("verification", {}).get("counts"), "removed": len(final.get("verification", {}).get("removed", [])),
          "revised": len(final.get("verification", {}).get("revised") or []),
          "references": len(final.get("references") or []), "references_verified": sum(r["verified"] for r in final.get("references") or []),
          "sections": sections, "text": {s["title"]: s["body"] for s in final["sections"]}}
json.dump(result, open(args.out, "w"), indent=1)
print(json.dumps({k: v for k, v in result.items() if k not in {"sections", "text"}}))
