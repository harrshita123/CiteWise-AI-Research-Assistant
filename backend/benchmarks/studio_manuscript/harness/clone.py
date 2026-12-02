"""Copy a saved Studio project (all sections, claims, sources) under a new id in the isolated test DB, via the API."""
import sys, uuid, json, requests
from datetime import datetime, timezone
api, src, label = sys.argv[1], sys.argv[2], sys.argv[3]
s = requests.Session(); s.headers["Origin"] = "http://localhost:5180"
s.post(api + "/api/v1/auth/login", json={"email": "browser-new@example.com", "password": "local-e2e-password"}).raise_for_status()
base = api + "/api/v1/studio/projects"
p = s.get(f"{base}/{src}").json()["project"]
p.update(id=str(uuid.uuid4()), title=f"[{label}] " + p["title"].split("] ", 1)[-1], updated=datetime.now(timezone.utc).isoformat())
r = s.post(f"{base}/{p['id']}/save", json={"version": 0, "project": p}); r.raise_for_status()
print(p["id"])
