"""Release only public, allowlisted data from reviewed fixture snapshots."""
import gzip
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

root = Path(__file__).resolve().parents[1]
public = root / "public/demo"
sample = root.parent / "backend/app/fixtures/neves-et-al-2022.index.json.gz"
with gzip.open(sample, "rt") as file:
    source = json.load(file)
(public / "sample-chunks-v2.json").write_text(json.dumps(source["chunks"], ensure_ascii=False))
keys = """
mode step stage updated editor title topic problem objectives assumptions unknowns contribution domain decisions
comparison findings paperType trace tracePartial followed approved gaps sections current claims keywords scope
researchQuestions direction planningTopic rejectedSources replacedSources literatureReview preparedOutline verification
references tables orchestraMaterials
""".split()
for kind, path in zip(("social", "rag"), sys.argv[1:], strict=True):
    value = json.loads(Path(path).read_text())
    project = value.get("saved", {}).get("project") or value
    out = {key: project[key] for key in keys if key in project}
    out.update(id=f"00000000-0000-4000-8000-00000000000{1 if kind == 'social' else 2}", stage="Write",
               briefTopic=project["topic"], suggestions=[], versions=[], feedback="", ratings={}, reference=None,
               autoRecoverEvidence=False)
    candidates = []
    for s in project["candidates"]:
        row = {k: v for k, v in s.items() if k in {"id", "title", "authors", "date", "identity", "provenance", "doi", "venue",
               "abstract", "providers", "methods", "matches", "categories", "registryId", "publicationType",
               "fullTextStatus", "fullTextReason", "access"}}
        url = urlsplit(s.get("url") or "")
        row["url"] = "https://doi.org/" + s["doi"] if s.get("doi") and s["doi"].startswith("10.") else (
            url._replace(query="", fragment="").geturl() if url.scheme == "https" and url.hostname in {"arxiv.org", "aclanthology.org"} else "")
        if s.get("paperId"):
            row["paperId"] = row["id"]
        candidates.append(row)
    out["candidates"] = candidates
    # Keep claim-to-source edges and quoted evidence. Drop nested runtime trace metadata.
    out["claims"] = [{k: v for k, v in c.items() if k in {"passageId", "identity", "sectionId", "origin", "runId",
                      "supportingQuote", "reason", "hash", "sourceFormat", "id", "text", "sourceId", "locator",
                      "passage", "status", "revisedFrom"}} for c in project["claims"]]
    if kind == "rag":
        out["mode"] = "similar"
        out["reference"] = candidates[2]
    (public / f"{kind}-project-v2.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n")
