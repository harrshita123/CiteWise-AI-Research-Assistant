"""Recheck the two discovered grouping gaps, the title collision, and two fresh editions."""
import json
from pathlib import Path
from benchmarks.identity_generalization.run import main
from app.services.paper_discovery import AcademicClient, PaperDiscoveryService

directory = Path(__file__).parent
service = PaperDiscoveryService(AcademicClient())
records = json.loads((directory / "results.json").read_text())
checks = []
for pair in json.loads((directory / "group_pairs.json").read_text()):
    query = next(r["query"] for r in records if r["intended"] == pair["arxiv"])
    response = service.search(query, 0, 5)
    groups = {r["id"]: r.get("version_group") for r in response["results"]}
    group = "arxiv:" + pair["arxiv"]
    checks.append({**pair, "grouped": groups.get("doi:" + pair["doi"]) == group
                   and any(k.startswith("arxiv:") and g == group for k,g in groups.items()),
                   "provider_errors":response["provider_errors"]})
attention = service.search("Attention Is All You Need", 0, 5)
(directory / "group_recheck.json").write_text(json.dumps(dict(pairs=checks, title_regression=attention),indent=2))
main([
    ("Computer science", "https://arxiv.org/abs/1409.0473", "1409.0473", "preprint"),
    ("Physics", "https://arxiv.org/abs/0704.0646", "0704.0646", "preprint"),
], output="fresh_editions.json")
