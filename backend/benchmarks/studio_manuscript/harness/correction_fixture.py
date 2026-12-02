"""Controlled Correct-from-Evidence fixture (local isolated DB only): copy a project and overstate one verified
generated sentence by adding absolute scope, with a matching purpose-review issue. Prints the new project id."""
import json, sys, uuid, requests
from datetime import datetime, timezone
api, source_id, email = sys.argv[1], sys.argv[2], sys.argv[3]
s = requests.Session(); s.headers["Origin"] = "http://localhost:5180"
s.post(api + "/api/v1/auth/login", json={"email": email, "password": "local-e2e-password"}).raise_for_status()
base = api + "/api/v1/studio/projects"
project = s.get(f"{base}/{source_id}").json()["project"]
project.update(id=str(uuid.uuid4()), title="[controlled correction] " + project["title"], updated=datetime.now(timezone.utc).isoformat())
target = next(c for c in project["claims"] if c.get("origin") == "generated" and c.get("status") == "Supported" and c.get("passageId")
              and any(sec["id"] == c["sectionId"] and c["text"] in sec["body"] and sec["title"] not in ("Abstract", "Conclusion") for sec in project["sections"]))
section = next(sec for sec in project["sections"] if sec["id"] == target["sectionId"])
wrong = target["text"].rstrip(".") + " in all cases."
section["body"] = section["body"].replace(target["text"], wrong, 1)
target.update(text=wrong, status="Partially supported", reason="scope_overgeneralized")
project["review"] = {"runId": "controlled", "sections": [section["id"]], "issues": [{"sectionId": section["id"], "kind": "unsupported_causality",
                     "excerpt": " ".join(wrong.split())[:200], "suggestion": "The source does not say this holds in all cases."}]}
saved = s.post(f"{base}/{project['id']}/save", json={"version": 0, "project": project}); saved.raise_for_status()
print(json.dumps({"project": project["id"], "section": section["title"], "wrong": wrong, "original": target["text"].replace(" in all cases.", ".")}))
