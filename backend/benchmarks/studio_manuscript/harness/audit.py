"""Audit a benchmark manuscript from its saved project and job records (read-only)."""
import os
import json, re, sys
from collections import Counter
from pymongo import MongoClient
bench = json.load(open(sys.argv[1]))
db = MongoClient(os.environ.get("CITEWISE_BENCH_MONGO", "mongodb://127.0.0.1:27017"))[os.environ.get("CITEWISE_BENCH_DB", "citewise_e2e_quality")]
project = next(d for d in db.studio_projects.find() if (d.get("project") or {}).get("id") == bench["project"])["project"]
job = db.orchestra_runs.find_one({"project": bench["project"]}, sort=[("created", -1)])
drafted = rejected = 0
for artifact in job["artifacts"]:
    data = artifact.get("data") or {}
    if artifact["role"] in {"section", "literature"} and "written" in data:
        drafted += len(data.get("claims", []))
        w = data.get("written") or {}
        rejected += sum(w.get(k, 0) or 0 for k in ("duplicates_removed", "fragments_removed", "source_voice_removed", "meta_removed", "off_purpose_removed"))
leak = re.compile(r"(?<![\w-])[pekr]\d{1,2}(?![\w-])")
dangling = re.compile(r"\b(?:as|by|in|of|to|and|or|the|with|from|for|that|according to|such as)\s*[.!?]$", re.I)
leaks, broken, sentences = [], [], []
rows = []
for s in project["sections"]:
    if s["title"].strip().lower() == "references":
        continue
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", s["body"]) if p.strip()]
    sentences += [(s["title"], p) for p in parts]
    leaks += [(s["title"], p) for p in parts if leak.search(p)]
    broken += [(s["title"], p) for p in parts if dangling.search(p) or not re.search(r"[.!?][\"”)]?$", p)]
    live = [c for c in project["claims"] if c.get("sectionId") == s["id"] and c.get("text") and c["text"] in s["body"] and c.get("passageId")]
    st = Counter(c["status"] for c in live); a = sum(st[k] for k in ("Supported", "Partially supported", "Unsupported", "Conflicting"))
    rows.append((s["title"][:38], len(s["body"].split()), round(100 * st["Supported"] / a) if a else None, dict(st)))
seen, repeats = {}, []
for title, p in sentences:
    key = " ".join(sorted(set(re.findall(r"[a-z]{4,}", p.lower()))))
    if len(key) > 40 and key in seen and seen[key] != title: repeats.append((title, p))
    seen.setdefault(key, title)
v = project.get("verification") or {}
retained = sum(1 for c in project["claims"] if c.get("passageId") and c.get("status") in ("Supported", "Partially supported")
               and any(c["text"] in s["body"] for s in project["sections"] if s["id"] == c.get("sectionId")))
print(json.dumps({"label": bench["label"], "drafted": drafted, "rejected_by_writing_checks": rejected, "removed_by_verification": len(v.get("removed", [])),
    "corrected": len(v.get("revised") or []), "retained_supported_or_partial": retained, "fully_supported": bench["supported"],
    "original_generation_support_pct": round(100 * bench["supported"] / drafted) if drafted else None,
    "id_leaks": len(leaks), "broken_sentences": len(broken), "cross_section_repeats": len(repeats), "words": bench["words"]}, indent=1))
for r in rows: print(r)
for t, p in (leaks + broken)[:6]: print("ISSUE", t, "|", p[:160])
