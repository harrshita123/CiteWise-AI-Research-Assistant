"""Allowlist public fields from two saved Studio validation snapshots."""
import ast
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

app = Path(__file__).resolve().parents[1]
tree = ast.parse((app.parent / "backend/app/services/demo_research.py").read_text())
cases = next(node.value for node in tree.body if isinstance(node, ast.Assign)
             and any(isinstance(target, ast.Name) and target.id == "CASES" for target in node.targets))
questions = [dict(zip(("question", "page", "excerpt", "kind", "answer"),
                      (ast.literal_eval(value) for value in row.args))) for row in cases.elts]
(app / "src/demo/questions.json").write_text(json.dumps(questions, ensure_ascii=False, indent=2) + "\n")


def public_url(value, doi):
    url = urlsplit(value or "")
    if url.scheme == "https" and url.hostname in {
        "doi.org", "arxiv.org", "www.arxiv.org", "aclanthology.org", "www.ncbi.nlm.nih.gov",
        "pmc.ncbi.nlm.nih.gov", "www.mdpi.com", "journals.plos.org",
    }:
        return url._replace(query="", fragment="").geturl()
    return "https://doi.org/" + doi if doi and doi.startswith("10.") else ""


for name, path in zip(("social", "rag"), sys.argv[1:], strict=True):
    saved = json.loads(Path(path).read_text())
    p = saved.get("saved", {}).get("project") or saved
    refs = {row["sourceId"]: row for row in p["references"]}
    approved = set(p["approved"])
    sources = []
    for row in p["candidates"]:
        if row["id"] not in approved:
            continue
        reference = refs.get(row["id"], {})
        fields = {key: row.get(key) or "" for key in ("id", "title", "authors", "date", "venue", "doi")}
        if isinstance(fields["authors"], list):
            fields["authors"] = ", ".join(fields["authors"])
        sources.append({**fields, "url": public_url(row.get("url"), fields["doi"]),
                        "indexed": row.get("fullTextStatus") == "evidence_indexed" and bool(row.get("paperId")),
                        "verified": reference.get("verified") is True, "reference": reference.get("text", "")})
    source_ids = {row["id"] for row in sources}
    sections = [dict(id=s["id"], title=s["title"], body=s["body"]) for s in p["sections"]]
    # Prepared reference records are rendered from the citation mapping.
    sections = [s for s in sections if s["title"].casefold() not in {"references", "bibliography"}]
    claims = [{key: c.get(key) for key in ("sectionId", "status", "sourceId", "locator", "text", "supportingQuote")}
              for c in p["claims"] if c.get("passageId") and c.get("sourceId") in source_ids]
    review = p.get("verification") or {}
    fixture = {**{key: p.get(key) or "" for key in ("title", "topic", "domain", "paperType", "problem", "objectives", "researchQuestions", "direction")},
               "sources": sources, "sections": sections, "claims": claims,
               "removed": [{"sectionId": row.get("sectionId")} for row in review.get("removed", [])],
               "revisions": [{key: row.get(key) for key in ("sectionId", "original", "revised")}
                             for row in review.get("revised", [])],
               "verification": review.get("status", "incomplete"),
               "gaps": [row["description"] for row in p.get("gaps", [])],
               "matrix": {key: value for key, value in p["literatureReview"].get("notes", {}).items() if key in source_ids}}
    (app / f"public/demo/{name}-v1.json").write_text(json.dumps(fixture, ensure_ascii=False, separators=(",", ":")) + "\n")
