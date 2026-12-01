"""Matched-input engine comparison: reconstructed old engine vs the unified engine.

``--engine legacy`` reconstructs the pre-unification plan (draft -> verify, once per section). The
original implementation is not in git history; this reconstruction reuses the still-present
per-draft verification stage (``draft_cursor``) of the same worker, prompts and model.
``--engine unified`` runs the current Generate Full Manuscript job on an identical clone.

Local benchmarking only, against scripts/run_isolated_studio.py. The script clones a project that
``live_studio_e2e.py --mode unified`` already prepared (same topic, plan, approved indexed sources,
outline and literature matrix), clears its text, and queues an Orchestra job whose stages follow the
old plan: every drafted section is followed by its own verification call and no batched final
verification runs. The isolated worker executes it with the same local model. The job is written
directly to the isolated ``citewise_e2e_*`` database because the product API no longer offers that plan.

Measured: model calls, real input/output tokens, wall time, and the words the old client would have
inserted (only claims its per-section check marked Supported, as the old review step required).

  .venv/bin/python scripts/compare_engines_e2e.py --engine legacy --from-project <id> --email e2e-rag@example.com \
      --database citewise_e2e_final --out legacy.json
"""
import argparse
import json
import re
import sys
import time
import uuid
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from pymongo import MongoClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from live_studio_e2e import Client, now  # noqa: E402
from app.providers.ollama_studio import OllamaRESTTransport  # noqa: E402
from app.routers.orchestra import Materials, StartRun  # noqa: E402
from app.services.orchestra_runs import NO_MODEL, new_job, stable_hash  # noqa: E402
from app.services.verification_gates import ready_for_research  # noqa: E402


def legacy_stages(stages):
    """Old plan: each model-drafted section is immediately followed by its own verification call."""
    result = []
    for stage in stages:
        if stage["role"] == "final_verify" or stage.get("retry"):
            continue
        result.append(stage)
        if stage["role"] in {"section", "literature"}:
            result.append({"role": "verify", "draft_cursor": len(result) - 1, "section": stage["section"]})
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8010")
    parser.add_argument("--mongo", default="mongodb://127.0.0.1:27017")
    parser.add_argument("--database", required=True)
    parser.add_argument("--from-project", required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--engine", choices=("legacy", "unified"), required=True)
    parser.add_argument("--resume-project", default="", help="Collect (and resume if interrupted) an existing comparison run")
    parser.add_argument("--resume-run", default="")
    args = parser.parse_args()
    if (not args.database.startswith("citewise_e2e_")
            or not re.fullmatch(r"mongodb://(?:127\.0\.0\.1|localhost):[0-9]+", args.mongo)):
        sys.exit("Only an isolated loopback citewise_e2e_* database is allowed.")
    client = Client(args.api)
    client.authenticate(args.email)
    owner = client.call("GET", "/api/v1/auth/me").json()["id"]
    source = client.call("GET", f"/api/v1/studio/projects/{args.from_project}").json()["project"]
    if args.resume_project:
        project = client.call("GET", f"/api/v1/studio/projects/{args.resume_project}").json()["project"]
        job = {"_id": args.resume_run}
        base = f"/api/v1/studio/projects/{project['id']}"
        while True:
            state = client.call("GET", base + f"/orchestra/runs/{job['_id']}").json()
            if state["status"] in {"failed", "cancelled"}:
                print(f"resuming after {state.get('reason')} at stage {state['cursor']}", flush=True)
                client.call("POST", base + f"/orchestra/runs/{job['_id']}/retry")
                break
            if state["status"] in {"completed", "awaiting_review"}:
                break
            print(f"  waiting: {state['status']} {state.get('reason')}", flush=True)
            time.sleep(15)
        return collect(client, args, project, job)

    project = deepcopy(source)
    project.update(id=str(uuid.uuid4()), updated=now(), claims=[], suggestions=[], versions=[], references=[],
                   title=source["title"] + f" ({args.engine} engine comparison)")
    project.pop("verification", None)
    for section in project["sections"]:
        section["body"] = ""
        section.pop("generated", None)
    version = client.call("POST", f"/api/v1/studio/projects/{project['id']}/save",
                          {"version": 0, "project": project}).json()["version"]

    if args.engine == "unified":
        job = client.call("POST", f"/api/v1/studio/projects/{project['id']}/orchestra/runs", {
            "version": version, "task": "manuscript", "instructions": "", "venue": "article", "prepare_matrix": True}).json()
        job["_id"] = job["id"]
        print(f"started unified job {job['_id']} stages={job['stages']}", flush=True)
    else:
        database = MongoClient(args.mongo)[args.database]
        approved = set(project["approved"])
        ids = [row["paperId"] for row in project["candidates"] if row["id"] in approved and row.get("paperId")]
        papers = {row["_id"]: row for row in database.papers.find({"owner_id": owner, "_id": {"$in": ids}}) if ready_for_research(row)}
        transport = OllamaRESTTransport()
        transport.preflight()  # Reads the installed model digest only; no generation.
        request = StartRun(version=version, task="manuscript", instructions="", venue="article",
                           materials=Materials.model_validate(project.get("orchestraMaterials", {})))
        job = new_job(owner, project["id"], {"version": version, "project": project}, request, papers, transport.budget_version)
        job["stages"] = legacy_stages(job["stages"])
        # The legacy client collected verified artifacts before inserting text. Do not progressively save old-plan drafts.
        job["request"]["task"] = "legacy_benchmark"
        job["expected_dispatches"] = sum(stage["role"] not in NO_MODEL for stage in job["stages"])
        job["_id"] = stable_hash([job["_id"], "legacy-baseline", uuid.uuid4().hex])
        job["request_id"] = None
        database.orchestra_runs.insert_one(job)
        print(f"queued legacy job {job['_id']} stages={[stage['role'] for stage in job['stages']]}", flush=True)

    return collect(client, args, project, job)


def collect(client, args, project, job):
    started = time.monotonic()
    base = f"/api/v1/studio/projects/{project['id']}"
    seen = -1
    while True:
        run = client.call("GET", base + f"/orchestra/runs/{job['_id']}").json()
        if run["cursor"] != seen:
            seen = run["cursor"]
            print(f"  run {run['status']} {run['cursor']}/{len(run['stages'])} dispatches={run['dispatches']} "
                  f"t={round(time.monotonic() - started)}s", flush=True)
        if run["status"] in {"awaiting_review", "completed", "failed", "cancelled"}:
            break
        time.sleep(3)
    elapsed = (datetime.fromisoformat(run["updated"]) - datetime.fromisoformat(run["created"])).total_seconds()
    polling_seconds = time.monotonic() - started
    calls = input_tokens = output_tokens = 0
    model_ms = 0.0
    for artifact in run["artifacts"]:
        usage = artifact.get("usage") or {}
        for entry in [usage, *(usage.get("batches") or [])]:
            calls += entry.get("dispatch_count") or 0
            input_tokens += entry.get("input_tokens") or 0
            output_tokens += entry.get("output_tokens") or 0
            model_ms += entry.get("duration_ms") or 0
    titles = {row["id"]: row["title"] for row in project["sections"]}
    statuses, inserted = {}, {}
    saved = client.call("GET", base).json()["project"]
    if args.engine == "legacy":
        # The old client inserted only claims its per-section check marked Supported.
        for artifact in run["artifacts"]:
            data = artifact["data"]
            if artifact["role"] == "verify":
                for claim in data.get("claims", []) + data.get("withheld", []):
                    statuses[claim["status"]] = statuses.get(claim["status"], 0) + 1
                supported = [claim["text"] for claim in data.get("claims", []) if claim["status"] == "Supported" and claim.get("support")]
                if supported:
                    inserted[titles.get(artifact["section"], artifact["section"])] = " ".join(supported)
            elif artifact["role"] in {"keywords", "search_methods"} and data.get("text"):
                inserted[titles.get(artifact["section"], artifact["section"])] = data["text"]
    else:
        inserted = {row["title"]: row["body"] for row in saved["sections"] if row["body"].strip()}
        bodies = {row["id"]: row["body"] for row in saved["sections"]}
        for claim in saved.get("claims", []):
            if claim.get("text") and claim["text"] in bodies.get(claim.get("sectionId"), ""):
                statuses[claim["status"]] = statuses.get(claim["status"], 0) + 1
    words = {title: len(text.split()) for title, text in inserted.items()}
    sources_used = sorted({claim.get("sourceId") for claim in saved.get("claims", []) if claim.get("status") == "Supported"}) \
        if args.engine == "unified" else sorted({alias for artifact in run["artifacts"] if artifact["role"] == "verify"
                                                 for claim in artifact["data"].get("claims", []) if claim["status"] == "Supported"
                                                 for alias in [row["source_id"] for row in artifact["data"].get("evidence", [])
                                                               if row["alias"] in claim["passages"]]})
    report = {"engine": args.engine, "reconstructed": args.engine == "legacy", "from_project": args.from_project,
              "project_id": project["id"], "status": run["status"], "reason": run.get("reason"),
              "stages": run["stages"], "seconds": round(elapsed, 1), "polling_seconds": round(polling_seconds, 1),
              "model_seconds": round(model_ms / 1000, 1), "dispatches_admitted": run["dispatches"],
              "retries": run.get("retry_count"), "calls": calls, "input_tokens": input_tokens,
              "output_tokens": output_tokens, "claim_statuses": statuses, "words": words,
              "total_words": sum(words.values()), "sections_filled": len(inserted),
              "evidence_sources_used": len(sources_used), "verification": saved.get("verification"), "bodies": inserted}
    Path(args.out).write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps({key: report[key] for key in ("status", "calls", "input_tokens", "output_tokens", "seconds", "total_words")}))


if __name__ == "__main__":
    main()
