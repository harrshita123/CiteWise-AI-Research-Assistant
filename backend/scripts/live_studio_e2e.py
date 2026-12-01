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
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests


def now():
    return datetime.now(timezone.utc).isoformat()


class Client:
    def __init__(self, api):
        self.api = api.rstrip("/")
        self.session = requests.Session()
        self.credentials = None
        self.session.trust_env = False
        self.session.headers["Origin"] = os.environ.get("CITEWISE_E2E_ORIGIN", "http://localhost:5180")

    def call(self, method, path, body=None, expect=(200, 201, 202), timeout=900):
        response = self.session.request(method, self.api + path, json=body, timeout=timeout, allow_redirects=False)
        if response.status_code == 401 and self.credentials and path.startswith("/api/v1/studio/"):
            self.call("POST", "/api/v1/auth/login", self.credentials, timeout=30)
            response = self.session.request(method, self.api + path, json=body, timeout=timeout, allow_redirects=False)
        if response.status_code not in expect:
            raise RuntimeError(f"{method} {path} -> {response.status_code}: {response.text[:400]}")
        return response

    def authenticate(self, email, *, signup=False):
        endpoint = urlsplit(self.api)
        if (endpoint.scheme not in {"http", "https"} or endpoint.hostname not in {"localhost", "127.0.0.1"}
                or endpoint.username or endpoint.password or not email.endswith("@example.com")):
            raise ValueError("The live test requires loopback and an example.com test account.")
        self.credentials = {"email": email, "password": "local-e2e-password"}
        if signup:
            reply = self.call("POST", "/api/v1/auth/signup", {"name": "E2E Researcher", **self.credentials},
                              expect=(201, 409))
            if reply.status_code == 201:
                return
        self.call("POST", "/api/v1/auth/login", self.credentials)


def blank_project(topic, mode="new"):
    return {"id": str(uuid.uuid4()), "mode": mode, "step": 2, "stage": "Research", "updated": now(), "editor": False,
            "title": topic, "topic": topic, "problem": "", "objectives": "", "assumptions": "", "unknowns": "",
            "contribution": "", "domain": "", "researchQuestions": "", "direction": "", "decisions": "",
            "comparison": "", "findings": "", "paperType": "Review",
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
    parser.add_argument("--cancel-after", type=int, default=0,
                        help="lifecycle check: cancel after N stages, re-read the saved project, then resume")
    parser.add_argument("--reference-pdf", default="", help="Write Similar Research Paper: upload this reference PDF first")
    parser.add_argument("--evidence-target", type=int, default=8, help="indexed full texts to aim for before writing")
    parser.add_argument("--length", choices=("concise", "standard", "detailed"), default="standard")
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
    client.authenticate(email, signup=True)
    reference_sources = []
    if args.reference_pdf:
        # Write Similar Research Paper: upload the reference, then let CiteWise suggest original topics from it.
        started = time.monotonic()
        with open(args.reference_pdf, "rb") as handle:
            response = client.session.post(client.api + "/api/v1/papers", files={"file": (os.path.basename(args.reference_pdf), handle,
                                                                                    "application/pdf")}, timeout=900)
        if response.status_code == 409:
            papers = client.call("GET", "/api/v1/papers?limit=50&offset=0").json()
            rows = papers.get("papers", papers) if isinstance(papers, dict) else papers
            paper = next(row for row in rows if row["filename"] == os.path.basename(args.reference_pdf))
        else:
            if response.status_code != 201:
                raise RuntimeError(f"upload -> {response.status_code}: {response.text[:300]}")
            paper = response.json()["paper"]
        mark("reference_upload", started, paper_id=paper["id"], status=paper["status"], pages=paper.get("page_count"),
             chunks=paper.get("chunk_count"))
        started = time.monotonic()
        topics = client.call("GET", f"/api/v1/studio/projects/reference-topics/{paper['id']}").json()
        mark("reference_topics", started, origin=topics["origin"], model_calls=topics.get("model_dispatch_count"),
             directions=[{key: row[key] for key in ("topic", "paperType", "gap", "approach")} for row in topics["directions"]],
             literature=topics.get("literature_count"))
        if not topics["directions"]:
            raise RuntimeError("No research direction passed the evidence checks.")
        idea = topics["directions"][0]
        args.topic = idea["topic"]
        report["topic"] = idea["topic"]
        reference = {"id": f"library:{paper['id']}", "paperId": paper["id"], "title": paper.get("filename", ""), "authors": "",
                     "date": "", "url": "", "identity": (paper.get("publication_identity") or {}).get("status", "library_record"),
                     "provenance": "Library"}
        reference_sources = [source_from(row) for row in idea["sources"]]
    run = Run(client, blank_project(args.topic, "similar" if args.reference_pdf else "new"), report)
    if args.reference_pdf:
        run.project.update(reference=reference, direction=idea["approach"], contribution=idea["contribution"],
                           paperType=idea["paperType"] or "Review", step=4,
                           gaps=[{"id": str(uuid.uuid4()), "kind": "Potential gap", "sourceId": reference["id"],
                                  "description": idea["gap"]}])
    run.save()
    report["project_id"] = run.project["id"]
    save_report()
    base = f"/api/v1/studio/projects/{run.project['id']}"

    if args.mode == "unified":
        started = time.monotonic()
        understood = client.call("POST", base + "/understand", {"version": run.version}).json()
        keep = {"paperType", "direction"} if args.reference_pdf else set()
        run.project.update({key: value for key, value in understood["plan"].items()
                            if (key in run.project or key in {"keywords", "scope"}) and key not in keep})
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
    chosen_ids = {row["id"] for row in chosen}
    run.project["candidates"] = [row for row in reference_sources if row["registryId"] not in chosen_ids][:2] + [source_from(row) for row in chosen]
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
    if args.mode == "unified" and indexed < args.evidence_target:
        # The Research stage's "Find more accessible sources" action: bounded server-side evidence recovery.
        for row in run.project["candidates"]:
            row.setdefault("fullTextReason", None)
        run.save()
        recovered = client.call("POST", base + "/recover-evidence", {"version": run.version, "target": args.evidence_target,
                                                                     "auto_approve": False}).json()
        fresh = [row for row in recovered["sources"] if row["id"] not in {item["id"] for item in run.project["candidates"]}]
        run.project["candidates"] += fresh
        run.project["approved"] += [row["id"] for row in fresh]
        run.save()
        replacements = [row["status"] for row in recovered["attempts"]]
        indexed = recovered["indexed_after"]
        report["coverage"] = recovered["coverage"]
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
                                                         "venue": "article", "prepare_matrix": True,
                                                         **({"length": args.length} if args.mode == "unified" else {})}).json()
    seen_cursor = -1
    lifecycle = {}
    while True:
        job = client.call("GET", base + f"/orchestra/runs/{job['id']}").json()
        if args.cancel_after and not lifecycle and job["cursor"] >= args.cancel_after and job["status"] in {"pending", "running"}:
            def saved_state():
                row = client.call("GET", base).json()
                return {"version": row["version"], "filled": sum(bool(s["body"].strip()) for s in row["project"]["sections"]),
                        "words": sum(len(s["body"].split()) for s in row["project"]["sections"])}
            before = saved_state()
            cancelled = client.call("POST", base + f"/orchestra/runs/{job['id']}/cancel").json()
            for _ in range(120):  # the in-flight step may finish; a cancelled run must not save it
                state = client.call("GET", base + f"/orchestra/runs/{job['id']}").json()
                if state["status"] == "cancelled":
                    break
                time.sleep(3)
            time.sleep(5)
            after_cancel = saved_state()
            resumed = client.call("POST", base + f"/orchestra/runs/{job['id']}/retry").json()
            lifecycle = {"cancelled_at_cursor": cancelled["cursor"], "status_after_cancel": state["status"],
                         "saved_before_cancel": before, "saved_after_cancel_refresh": after_cancel,
                         "resumed_status": resumed["status"], "resumed_cursor": resumed["cursor"]}
            report["lifecycle"] = lifecycle
            print(f"  lifecycle {lifecycle}", flush=True)
            save_report()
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
    per_role = {}
    for artifact in job.get("artifacts", []):
        item = per_role.setdefault(artifact["role"], {"stages": 0, "calls": 0, "input_tokens": 0, "output_tokens": 0,
                                                       "seconds": 0, "decode_tokens": 0, "decode_seconds": 0})
        item["stages"] += 1
        for entry in [artifact.get("usage") or {}, *((artifact.get("usage") or {}).get("batches") or [])]:
            item["calls"] += entry.get("dispatch_count") or 0
            item["input_tokens"] += entry.get("input_tokens") or 0
            item["output_tokens"] += entry.get("output_tokens") or 0
            item["seconds"] += round((entry.get("duration_ms") or 0) / 1000, 1)
            if entry.get("decode_ms"):
                item["decode_tokens"] += entry.get("output_tokens") or 0
                item["decode_seconds"] += entry["decode_ms"] / 1000
    totals = {key: sum(row[key] for row in per_role.values()) for key in ("calls", "input_tokens", "output_tokens", "seconds")}
    decode_seconds = sum(row["decode_seconds"] for row in per_role.values())
    if decode_seconds:
        totals["decode_tokens_per_second"] = round(sum(row["decode_tokens"] for row in per_role.values()) / decode_seconds, 2)
    mark("manuscript", started, status=job["status"], reason=job.get("reason"), stages=job["stages"],
         dispatches_admitted=job["dispatches"], expected=job["expected_dispatches"], retries=job.get("retry_count"),
         per_role=per_role, totals=totals, measured_calls=totals["calls"])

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
    save_report()
    print(json.dumps({key: report[key] for key in ("total_seconds",)}), flush=True)


if __name__ == "__main__":
    main()
