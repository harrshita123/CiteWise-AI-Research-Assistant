"""Controlled final-export check (local isolated DB only; the export gate is unchanged).

Copies a project and, acting as the author, deletes the sentences whose statements cite sources with unverified
publication identity, are not fully or partly supported, or contain leaked internal labels. Then requests a FINAL
export (no draft allowance) in every format and inspects the downloaded documents."""
import io, json, re, sys, uuid, zipfile
from datetime import datetime, timezone
import requests

api, source_id, email, out = sys.argv[1:5]
s = requests.Session(); s.headers["Origin"] = "http://localhost:5180"
s.post(api + "/api/v1/auth/login", json={"email": email, "password": "local-e2e-password"}).raise_for_status()
base = api + "/api/v1/studio/projects"
project = s.get(f"{base}/{source_id}").json()["project"]
project.update(id=str(uuid.uuid4()), title="[final export fixture] " + project["title"], updated=datetime.now(timezone.utc).isoformat())
verified_sources = {row["sourceId"] for row in project.get("references", []) if row.get("verified")}
leak = re.compile(r"\b[pekr]\d{1,2}\b(?:\s*,\s*[pekr]\d{1,2})+|\bID\s*[:#]?\s*[pekr]\d")
removed = 0
for section in project["sections"]:
    if section["title"].strip().lower() in {"references", "keywords"} or (section.get("generated") or {}).get("state") == "deterministic":
        continue
    claims = [c for c in project["claims"] if c.get("sectionId") == section["id"] and c.get("text") and c["text"] in section["body"]]
    for claim in claims:
        bad = (claim.get("passageId") and (claim.get("status") not in {"Supported", "Partially supported"} or claim.get("sourceId") not in verified_sources))
        if bad or leak.search(claim["text"]):
            section["body"] = section["body"].replace(claim["text"], "").strip(); removed += 1
    # Any remaining sentence with a leaked label (older drafts) is deleted by the author as well.
    sentences = re.split(r"(?<=[.!?])\s+", section["body"])
    kept = [x for x in sentences if not leak.search(x)]
    removed += len(sentences) - len(kept)
    section["body"] = "\n\n".join(p for p in " ".join(kept).split("\n\n") if p.strip())
project["claims"] = [c for c in project["claims"] if any(c.get("text") and c["text"] in sec["body"] for sec in project["sections"] if sec["id"] == c.get("sectionId"))]
saved = s.post(f"{base}/{project['id']}/save", json={"version": 0, "project": project}); saved.raise_for_status()
version = saved.json()["version"]
# References are rebuilt from the remaining citations by the existing verify/references stage (no model call when nothing is pending).
results = {"project": project["id"], "author_deleted_sentences": removed}
for fmt in ("docx", "latex", "bibtex", "archive", "pdf"):
    r = s.post(f"{base}/{project['id']}/orchestra/export", json={"version": version, "venue": "article", "format": fmt, "figures": [],
               "disclosure": "Drafted with AI assistance in CiteWise.", "citation_style": "numeric"})
    row = {"status": r.status_code, "verification": r.headers.get("X-CiteWise-Verification"), "bytes": len(r.content)}
    if r.ok:
        ext = {"docx": "docx", "latex": "tex", "bibtex": "bib", "archive": "zip", "pdf": "pdf"}[fmt]
        open(f"{out}/final.{ext}", "wb").write(r.content)
        if fmt == "docx":
            text = re.sub(r"<[^>]+>", " ", zipfile.ZipFile(io.BytesIO(r.content)).read("word/document.xml").decode())
            row.update(draft_notice="DRAFT" in text, citations=len(re.findall(r"\[\d+\]", text)))
        if fmt == "latex":
            text = r.content.decode(); row.update(draft_notice="DRAFT" in text, cites=len(re.findall(r"\\cite\{", text)))
    else:
        row["detail"] = r.text[:300]
    results[fmt] = row
print(json.dumps(results, indent=1))
