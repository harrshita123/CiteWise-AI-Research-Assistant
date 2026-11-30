"""Drive individual Research Studio actions over HTTP against an isolated test API.

Local testing only (scripts/run_isolated_studio.py; local Ollama; no paid providers). Used for the
lifecycle checks that the full journey script does not cover: continuing a manuscript, cancelling,
resuming, re-reading the saved project mid-run (refresh) and exporting every format.

  .venv/bin/python scripts/studio_actions.py --email e2e@example.com --project <id> continue --wait
  .venv/bin/python scripts/studio_actions.py --email e2e@example.com --project <id> cancel-after --stages 2
  .venv/bin/python scripts/studio_actions.py --email e2e@example.com --project <id> resume --wait
  .venv/bin/python scripts/studio_actions.py --email e2e@example.com --project <id> export --out-dir exports/
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_studio_e2e import Client  # noqa: E402


def login(client, email):
    client.call("POST", "/api/v1/auth/login", {"email": email, "password": "local-e2e-password"})


def project(client, project_id):
    return client.call("GET", f"/api/v1/studio/projects/{project_id}").json()


def latest_run(client, project_id):
    runs = client.call("GET", f"/api/v1/studio/projects/{project_id}/orchestra/runs").json()
    runs = [row for row in runs if row["task"] == "manuscript"]
    return max(runs, key=lambda row: row["created"]) if runs else None


def snapshot(saved):
    sections = saved["project"]["sections"]
    return {"version": saved["version"], "filled": sum(bool(row["body"].strip()) for row in sections),
            "words": sum(len(row["body"].split()) for row in sections),
            "states": {row["title"]: (row.get("generated") or {}).get("state") for row in sections}}


def wait(client, project_id, run_id, until=None):
    base = f"/api/v1/studio/projects/{project_id}/orchestra/runs/{run_id}"
    seen = None
    while True:
        run = client.call("GET", base).json()
        if run["cursor"] != seen:
            seen = run["cursor"]
            stage = run["stages"][run["cursor"]] if run["cursor"] < len(run["stages"]) else "done"
            print(json.dumps({"status": run["status"], "cursor": run["cursor"], "stages": len(run["stages"]), "next": stage,
                              "dispatches": run["dispatches"], "reason": run.get("reason"),
                              "saved": snapshot(project(client, project_id))}), flush=True)
        if run["status"] in {"completed", "failed", "cancelled", "awaiting_review"}:
            return run
        if until is not None and run["cursor"] >= until:
            return run
        time.sleep(3)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8010")
    parser.add_argument("--email", required=True)
    parser.add_argument("--project", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("continue", help="Generate Full Manuscript / Write remaining sections")
    start.add_argument("--wait", action="store_true")
    cancel = commands.add_parser("cancel-after", help="start (or follow) a run and cancel it after N completed stages")
    cancel.add_argument("--stages", type=int, default=2)
    resume = commands.add_parser("resume")
    resume.add_argument("--wait", action="store_true")
    commands.add_parser("status")
    export = commands.add_parser("export")
    export.add_argument("--out-dir", required=True)
    export.add_argument("--formats", default="docx,latex,bibtex,archive,pdf")
    args = parser.parse_args()

    client = Client(args.api)
    login(client, args.email)
    base = f"/api/v1/studio/projects/{args.project}"
    if args.command in {"continue", "cancel-after"}:
        saved = project(client, args.project)
        run = client.call("POST", base + "/orchestra/runs", {"version": saved["version"], "task": "manuscript", "instructions": "",
                                                             "venue": "article", "prepare_matrix": True}).json()
        print(json.dumps({"started": run["id"][:12], "stages": run["stages"], "expected_dispatches": run["expected_dispatches"]}), flush=True)
        if args.command == "cancel-after":
            run = wait(client, args.project, run["id"], until=run["cursor"] + args.stages)
            before = snapshot(project(client, args.project))
            cancelled = client.call("POST", base + f"/orchestra/runs/{run['id']}/cancel").json()
            time.sleep(5)
            after = snapshot(project(client, args.project))
            print(json.dumps({"cancelled": cancelled["status"], "cursor": cancelled["cursor"], "before_cancel": before,
                              "after_cancel": after}), flush=True)
        elif args.wait:
            wait(client, args.project, run["id"])
    elif args.command == "resume":
        run = latest_run(client, args.project)
        resumed = client.call("POST", base + f"/orchestra/runs/{run['id']}/retry").json()
        print(json.dumps({"resumed": resumed["status"], "cursor": resumed["cursor"]}), flush=True)
        if args.wait:
            wait(client, args.project, run["id"])
    elif args.command == "status":
        run = latest_run(client, args.project)
        print(json.dumps({"run": run and {k: run[k] for k in ("id", "status", "cursor", "dispatches", "reason")},
                          "saved": snapshot(project(client, args.project))}, indent=1))
    elif args.command == "export":
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        saved = project(client, args.project)
        for fmt in args.formats.split(","):
            response = client.session.post(client.api + base + "/orchestra/export", json={
                "version": saved["version"], "venue": "article", "format": fmt, "figures": [],
                "disclosure": "Drafted with AI assistance (local model) and checked against the cited sources; reviewed by the author.",
                "citation_style": "numeric"}, timeout=300)
            name = {"docx": "manuscript.docx", "latex": "manuscript.tex", "bibtex": "references.bib",
                    "archive": "manuscript-source.zip", "pdf": "manuscript.pdf"}[fmt]
            if response.ok:
                (out / name).write_bytes(response.content)
            print(json.dumps({"format": fmt, "status": response.status_code, "bytes": len(response.content),
                              "verification": response.headers.get("X-CiteWise-Verification"),
                              "unverified": response.headers.get("X-CiteWise-Unverified"),
                              "detail": None if response.ok else response.text[:160]}), flush=True)


if __name__ == "__main__":
    os.environ.setdefault("CITEWISE_E2E_ORIGIN", "http://localhost:5180")
    main()
