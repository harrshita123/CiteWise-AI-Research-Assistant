"""Seed an isolated CiteWise API for the originality download staging check.

Creates two password accounts, uploads one public, openly licensed research PDF for the owner through the normal
upload endpoint (validation, extraction and indexing run as in production) and saves a Studio project whose manuscript
copies one uncited sentence from page 5 of that paper next to original text. No model is called.

Source: Experiment 1 of the audiovisual Stroop study, https://doi.org/10.1371/journal.pone.0210736 (CC BY 4.0).

Usage: python seed-originality-staging.py <api-base> <pdf-path> <state-json>
"""
import hashlib
import json
import secrets
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

PDF_SHA256 = "c550105965e08b766189a0fe7d454344b35ad22a6cfa94587a77f1737645bdca"
DOI = "10.1371/journal.pone.0210736"
COPIED = "Participants completed an AV Stroop task adapted from Donohue et al. [45], with four conditions"
OWN = ("We summarise how incongruent spoken words slowed colour naming across the experiments and discuss "
       "why accuracy stayed high while response times changed. Our review compares these findings with "
       "studies of attention in noisy classrooms and proposes questions for future work with older readers.")


def account(base, label):
    client = httpx.Client(base_url=base, timeout=60)
    email, password = f"staging-{label}-{secrets.token_hex(4)}@example.com", secrets.token_urlsafe(18)
    response = client.post("/api/v1/auth/signup", json={"name": f"Staging {label}", "email": email, "password": password})
    response.raise_for_status()
    return client, {"email": email, "password": password}


def main(base, pdf, state_path):
    content = Path(pdf).read_bytes()
    if hashlib.sha256(content).hexdigest() != PDF_SHA256:
        raise SystemExit("The downloaded public PDF does not match the pinned file.")
    owner, owner_login = account(base, "owner")
    _, intruder_login = account(base, "intruder")
    started = time.monotonic()
    # The first upload on a new server also downloads the local embedding model.
    response = owner.post("/api/v1/papers", files={"file": ("pone.0210736.pdf", content, "application/pdf")}, timeout=600)
    response.raise_for_status()
    paper = response.json().get("paper", response.json())
    while paper.get("status") not in ("ready", "failed", "not_research", "needs_review"):
        if time.monotonic() - started > 420:
            raise SystemExit(f"Indexing did not finish: {paper.get('status')}")
        time.sleep(3)
        paper = owner.get(f"/api/v1/papers/{paper['id']}").json()
    if paper["status"] != "ready" or not paper.get("chunk_count"):
        raise SystemExit(f"The public PDF was not indexed: {paper.get('status')}")
    print(f"Indexed the public PDF: {paper['chunk_count']} chunks in {time.monotonic() - started:.1f}s", flush=True)

    project_id, source_id = str(uuid.uuid4()), f"doi:{DOI}"
    now = datetime.now(timezone.utc).isoformat()
    project = {
        "id": project_id, "mode": "new", "step": 5, "stage": "Originality Check", "updated": now, "editor": True,
        "title": "Audiovisual interference in colour naming: a short review", "topic": "Audiovisual Stroop interference",
        "current": "", "paperType": "Literature review", "ratings": {},
        "sections": [
            {"id": "intro", "title": "Introduction", "body": f"{OWN} {COPIED}, and the incongruent condition was the slowest."},
            {"id": "discussion", "title": "Discussion", "body": OWN},
        ],
        "approved": [source_id],
        "candidates": [{"id": source_id, "title": "Audiovisual Stroop interference", "paperId": paper["id"], "doi": DOI}],
        "trace": [], "followed": [], "gaps": [], "claims": [], "suggestions": [], "versions": [],
    }
    response = owner.post(f"/api/v1/studio/projects/{project_id}/save", json={"version": 0, "project": project})
    response.raise_for_status()
    state = {"project": project_id, "version": response.json()["version"], "paper": paper["id"],
             "owner": owner_login, "intruder": intruder_login}
    Path(state_path).write_text(json.dumps(state))
    Path(state_path).chmod(0o600)
    print(f"Saved project {project_id} version {state['version']}", flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
