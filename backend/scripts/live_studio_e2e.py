"""Drive a complete Research Studio workflow over HTTP and record measured usage.

Local testing only: run against scripts/run_isolated_studio.py (isolated MongoDB,
local storage, local Ollama). No paid provider is contacted. Academic discovery
uses the free Crossref/OpenAlex/Unpaywall/NCBI APIs already used by CiteWise.

  .venv/bin/python scripts/live_studio_e2e.py --api http://127.0.0.1:8010 \
      --topic "Retrieval-augmented generation for hallucination mitigation" --mode unified --out report.json

Modes: ``legacy`` reproduces the pre-unification client steps (prepare -> outline ->
manuscript run awaiting review). ``unified`` uses Understand -> Research -> Generate
Full Manuscript with server-side progressive saving and batched final verification.
"""
import argparse
import json
import time
import uuid
from datetime import datetime, timezone

import requests


def now():
    return datetime.now(timezone.utc).isoformat()


class Client:
    def __init__(self, api):
        self.api = api.rstrip("/")
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["Origin"] = "http://localhost:5180"

    def call(self, method, path, body=None, expect=(200, 201, 202), timeout=900):
        response = self.session.request(method, self.api + path, json=body, timeout=timeout)
        if response.status_code not in expect:
            raise RuntimeError(f"{method} {path} -> {response.status_code}: {response.text[:400]}")
        return response


def blank_project(topic, mode="new"):
    return {"id": str(uuid.uuid4()), "mode": mode, "step": 2, "stage": "Research", "updated": now(), "editor": False,
            "title": topic, "topic": topic, "problem": "", "objectives": "", "assumptions": "", "unknowns": "",
            "contribution": "", "domain": "", "decisions": "", "comparison": "", "findings": "", "paperType": "Review",
            "reference": None, "trace": [], "tracePartial": False, "followed": [], "candidates": [], "approved": [],
            "gaps": [], "sections": [], "current": "", "claims": [], "suggestions": [], "versions": [], "feedback": "",
            "ratings": {}}


def source_from(record):
    return {"id": record.get("paper_id") or record["id"], "paperId": record.get("paper_id"), "title": record["title"],
            "authors": ", ".join(record.get("authors", [])), "date": str(record.get("year") or ""),
            "url": record.get("landing_url") or "", "doi": record.get("doi"), "venue": record.get("venue"),
            "abstract": record.get("abstract"), "pdfUrl": record.get("pdf_url"), "identity": record["status"],
            "provenance": "Academic discovery", "registryId": record["id"],
            "fullTextGrant": record.get("full_text_grant"), "access": record.get("access"),
            "publicationType": record.get("publication_type")}


class Run:
    def __init__(self, client, project, log):
        self.client, self.project, self.version, self.log = client, project, 0, log

    def save(self):
        self.project["updated"] = now()
        self.version = self.client.call("POST", f"/api/v1/studio/projects/{self.project['id']}/save",
                                        {"version": self.version, "project": self.project}).json()["version"]
        return self.version

    def reload(self):
        row = self.client.call("GET", f"/api/v1/studio/projects/{self.project['id']}").json()
        self.project, self.version = row["project"], row["version"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8010")
    parser.add_argument("--topic", required=True)
    parser.add_argument("--mode", choices=("legacy", "unified"), default="unified")
    parser.add_argument("--sources", type=int, default=6)
    parser.add_argument("--out", required=True)
    parser.add_argument("--email", default="")
    args = parser.parse_args()
    report = {"topic": args.topic, "mode": args.mode, "started": now(), "stages": {}}
    started_all = time.monotonic()

    def mark(name, started, **fields):
        report["stages"][name] = {"seconds": round(time.monotonic() - started, 1), **fields}
        print(f"[{name}] {report['stages'][name]}", flush=True)
        save_report()

    def save_report():
        with open(args.out, "w") as handle:
            json.dump(report, handle, indent=2, default=str)

    client = Client(args.api)
    email = args.email or f"e2e-{uuid.uuid4().hex[:10]}@example.com"
    client.call("POST", "/api/v1/auth/signup", {"name": "E2E Researcher", "email": email, "password": "local-e2e-password"},
                expect=(201, 409))
    if client.session.cookies.get_dict() == {}:
        client.call("POST", "/api/v1/auth/login", {"email": email, "password": "local-e2e-password"})
    run = Run(client, blank_project(args.topic), report)
    run.save()
    base = f"/api/v1/studio/projects/{run.project['id']}"

    if args.mode == "unified":
        started = time.monotonic()
        understood = client.call("POST", base + "/understand", {"version": run.version}).json()
        run.project.update({key: value for key, value in understood["plan"].items() if key in run.project or key in {"keywords", "scope"}})
        run.save()
        mark("understand", started, plan=understood["plan"], model_calls=understood.get("model_dispatch_count"),
             usage=understood.get("usage"))

    started = time.monotonic()
    search = {"topic": args.topic, "domain": run.project.get("domain", ""), "objectives": run.project.get("objectives", ""),
              "problem": run.project.get("problem", "")}
    if args.mode == "unified":
        search["keywords"] = run.project.get("keywords", [])
    discovered = client.call("POST", "/api/v1/discovery/studio", search).json()["results"]
    if args.mode == "unified":
        chosen = [row for row in discovered if row.get("access") in {"open_pdf", "arxiv", "open_access", "library"}][:args.sources]
    else:
        chosen = [row for row in discovered if row.get("full_text_grant") or row.get("paper_id")][:args.sources]
    run.project["candidates"] = [source_from(row) for row in chosen]
    run.project["approved"] = [row["id"] for row in run.project["candidates"]]
    run.save()
    mark("discovery", started, result_count=len(discovered), approved=len(chosen),
         access=[row.get("access") for row in chosen], titles=[row["title"][:90] for row in chosen])

    started = time.monotonic()
    ids = [row["id"] for row in run.project["candidates"] if row.get("fullTextGrant") and not row.get("paperId")]
    acquired = client.call("POST", base + "/acquire", {"version": run.version, "source_ids": ids[:8]}).json()["sources"] if ids else []
    by_id = {row["source_id"]: row for row in acquired}
    for row in run.project["candidates"]:
        if row["id"] in by_id:
            row.update(fullTextStatus=by_id[row["id"]]["status"], paperId=by_id[row["id"]].get("paper_id"))
    run.save()
    indexed = sum(row["status"] == "evidence_indexed" for row in acquired)
    replacements = []
    if args.mode == "unified" and indexed < 3:
        # Mirror the UI's "Add accessible alternatives" action for sources whose full text was refused.
        approved = {row["registryId"] for row in run.project["candidates"]}
        spare = [row for row in discovered if row["id"] not in approved
                 and row.get("access") in {"open_pdf", "arxiv", "open_access"}][:args.sources]
        extra = [source_from(row) for row in spare]
        run.project["candidates"] += extra
        run.project["approved"] += [row["id"] for row in extra]
        run.save()
        ids = [row["id"] for row in extra if row.get("fullTextGrant")][:8]
        more = client.call("POST", base + "/acquire", {"version": run.version, "source_ids": ids}).json()["sources"] if ids else []
        by_id = {row["source_id"]: row for row in more}
        for row in run.project["candidates"]:
            if row["id"] in by_id:
                row.update(fullTextStatus=by_id[row["id"]]["status"], paperId=by_id[row["id"]].get("paper_id"))
        run.save()
        replacements = [row["status"] for row in more]
        indexed += sum(row["status"] == "evidence_indexed" for row in more)
    mark("acquisition", started, results=[row["status"] for row in acquired], alternatives=replacements, indexed=indexed)

    started = time.monotonic()
    prepared = client.call("POST", base + "/prepare", {"version": run.version}).json()
    plan = prepared.get("plan") or {}
    run.project.update({key: value for key, value in plan.items() if isinstance(value, str)})
    run.project["gaps"] = [{"id": str(uuid.uuid4()), **item} for item in prepared["opportunities"]]
    run.project["preparedOutline"] = prepared["outline"]
    if prepared.get("matrix"):
        run.project["literatureReview"] = prepared["matrix"]
    run.project["sections"] = [{"id": str(uuid.uuid4()), "title": title, "body": ""} for title in prepared["outline"]]
    run.project.update(stage="Write", editor=True, current=run.project["sections"][0]["id"] if run.project["sections"] else "")
    run.save()
    mark("prepare", started, model_calls=prepared.get("model_dispatch_count"), passages=len(prepared["evidence"]),
         outline=prepared["outline"], domain=plan.get("domain"), gaps=len(prepared["opportunities"]),
         matrix_rows=len((prepared.get("matrix") or {}).get("notes", {})), error=prepared.get("model_error"))

    started = time.monotonic()
    job = client.call("POST", base + "/orchestra/runs", {"version": run.version, "task": "manuscript", "instructions": "",
                                                         "venue": "article", "prepare_matrix": True}).json()
    seen_cursor = -1
    while True:
        job = client.call("GET", base + f"/orchestra/runs/{job['id']}").json()
        if job["cursor"] != seen_cursor:
            seen_cursor = job["cursor"]
            stage = job["stages"][job["cursor"]] if job["cursor"] < len(job["stages"]) else "done"
            print(f"  run {job['status']} {job['cursor']}/{len(job['stages'])} next={stage} "
                  f"dispatches={job['dispatches']} t={round(time.monotonic() - started)}s", flush=True)
        if job["status"] in {"awaiting_review", "completed", "failed", "cancelled"}:
            break
        if job["status"] == "pending" and job.get("reason") and job.get("retry_at"):
            print(f"  deferred: {job['reason']}", flush=True)
        time.sleep(3)
    usage = [row.get("usage") or {} for row in job.get("artifacts", [])]
    calls = [row for row in usage if row.get("dispatch_count")]
    per_role = {}
    for artifact in job.get("artifacts", []):
        item = per_role.setdefault(artifact["role"], {"stages": 0, "calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0})
        item["stages"] += 1
        for entry in [artifact.get("usage") or {}, *((artifact.get("usage") or {}).get("batches") or [])]:
            item["calls"] += entry.get("dispatch_count") or 0
            item["input_tokens"] += entry.get("input_tokens") or 0
            item["output_tokens"] += entry.get("output_tokens") or 0
            item["seconds"] += round((entry.get("duration_ms") or 0) / 1000, 1)
    totals = {key: sum(row[key] for row in per_role.values()) for key in ("calls", "input_tokens", "output_tokens", "seconds")}
    mark("manuscript", started, status=job["status"], reason=job.get("reason"), stages=job["stages"],
         dispatches_admitted=job["dispatches"], expected=job["expected_dispatches"], retries=job.get("retry_count"),
         per_role=per_role, totals=totals, measured_calls=len(calls))

    if args.mode == "legacy" and job["status"] == "awaiting_review":
        # The legacy client inserts only verify artifacts whose claims are all supported.
        filled = {}
        for artifact in job["artifacts"]:
            data = artifact["data"]
            if artifact["role"] == "verify" and data.get("claims") and all(c["status"] == "Supported" for c in data["claims"]):
                filled[artifact["section"]] = data["text"]
        for section in run.project["sections"]:
            if section["id"] in filled and not section["body"]:
                section["body"] = filled[section["id"]]
        run.save()
    else:
        run.reload()
    sections = run.project["sections"]
    words = {row["title"]: len(row["body"].split()) for row in sections}
    claims = run.project.get("claims", [])
    statuses = {}
    for claim in claims:
        statuses[claim["status"]] = statuses.get(claim["status"], 0) + 1
    report["manuscript"] = {"sections": len(sections), "filled": sum(bool(row["body"].strip()) for row in sections),
                            "words": words, "total_words": sum(words.values()), "claim_statuses": statuses,
                            "markers_in_body": sum(row["body"].count("[@source-") for row in sections),
                            "bodies": {row["title"]: row["body"] for row in sections}}
    started = time.monotonic()
    try:
        response = client.call("POST", base + "/orchestra/export", {"version": run.version, "venue": "article",
                                                                   "format": "docx", "figures": [], "disclosure": "AI-assisted draft."})
        report["export"] = {"docx_bytes": len(response.content), "verification": response.headers.get("X-CiteWise-Verification")}
    except RuntimeError as exc:
        report["export"] = {"error": str(exc)}
    mark("export", started, **report["export"])
    report["total_seconds"] = round(time.monotonic() - started_all, 1)
    report["project_id"] = run.project["id"]
    save_report()
    print(json.dumps({key: report[key] for key in ("total_seconds",)}), flush=True)


if __name__ == "__main__":
    main()
