"""Import an exported research project into an isolated local CiteWise preview, for testing on real manuscript text.

Export (read-only, nothing changes on the server): while signed in to CiteWise, open
    https://<your CiteWise address>/api/v1/studio/projects/<project id>
(the project id is the ``project=`` value in the Research Studio address) and save the page as a .json file.

Import into a LOCAL preview started with scripts/run_isolated_studio.py:
    python scripts/import_project_copy.py --api http://127.0.0.1:8097 --origin http://127.0.0.1:5219 --file project.json

The script refuses any API that is not on this computer, creates a new local preview account, and saves a copy of the
project under a new id with the text needed by Refine & Polish (sections, statements and their source passages, kept
terms). Revision history and server-side records are not copied. It prints the preview login, never manuscript text.
"""
import argparse
import json
import secrets
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

KEEP = ("title", "topic", "paperType", "sections", "claims", "candidates", "approved", "refineFrozen", "idea", "researchQuestions",
        "objectives", "domain")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", required=True, help="local preview API, for example http://127.0.0.1:8097")
    parser.add_argument("--origin", required=True, help="local preview web address, for example http://127.0.0.1:5219")
    parser.add_argument("--file", required=True, type=Path, help="the exported project .json")
    parser.add_argument("--login", type=Path, help="write the preview login here instead of printing it")
    args = parser.parse_args()
    if urlparse(args.api).hostname not in {"127.0.0.1", "localhost", "::1"}:
        sys.exit("Refusing: the import target must be a local preview on this computer.")
    exported = json.loads(args.file.read_text())
    source = exported.get("project", exported)
    if not isinstance(source.get("sections"), list) or not source["sections"]:
        sys.exit("This file does not contain a research project with sections.")

    client = httpx.Client(base_url=args.api, timeout=60, headers={"Origin": args.origin})
    if not client.get("/health").is_success:
        sys.exit("The local preview API is not running.")
    email, password = f"preview-{secrets.token_hex(4)}@example.com", secrets.token_urlsafe(16)
    client.post("/api/v1/auth/signup", json={"name": "Preview reviewer", "email": email, "password": password}).raise_for_status()
    project = {key: source[key] for key in KEEP if key in source}
    project.update(id=str(uuid.uuid4()), updated=datetime.now(timezone.utc).isoformat(), mode=source.get("mode", "new"),
                   step=source.get("step", 5), stage="Refine & Polish", editor=True, current="", ratings={}, trace=[],
                   followed=[], gaps=[], suggestions=[], versions=[], title=f"{source.get('title', 'Project')} [local test copy]")
    project.setdefault("claims", []); project.setdefault("candidates", []); project.setdefault("approved", [])
    client.post(f"/api/v1/studio/projects/{project['id']}/save", json={"version": 0, "project": project}).raise_for_status()
    login = {"email": email, "password": password, "project": project["id"],
             "open": f"{args.origin}/studio?project={project['id']}"}
    if args.login:
        args.login.write_text(json.dumps(login, indent=1))
        print(f"Imported {len(project['sections'])} sections. Login written to {args.login}.")
    else:
        print(f"Imported {len(project['sections'])} sections.", json.dumps(login, indent=1))


if __name__ == "__main__":
    main()
