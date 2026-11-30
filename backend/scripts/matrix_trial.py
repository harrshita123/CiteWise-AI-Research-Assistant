"""Compare rule-based and model-assisted literature matrix extraction on an isolated test project.

Local testing only: reads a ``citewise_e2e_*`` database and its local index, calls local Ollama once per paper.
  .venv/bin/python scripts/matrix_trial.py --database citewise_e2e_agri --storage storage/e2e/agri --project <id> --out m.json
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_isolated_studio import configure_isolation  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--storage", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    configure_isolation("mongodb://127.0.0.1:27017", args.database, args.storage)
    from pymongo import MongoClient
    from app.config import get_settings
    from app.providers.ollama_studio import OllamaRESTTransport
    from app.services.ingestion import IngestionService
    from app.services.literature_matrix import FIELDS, assisted_cells, candidate_sentences, extract_paper, guard
    from app.services.orchestra_agents import OrchestraAgents

    db = MongoClient()[args.database]
    record = db.studio_projects.find_one({"project.id": args.project})
    owner, project = record["owner_id"], record["project"]
    ingestion = IngestionService(get_settings())
    transport = OllamaRESTTransport()
    transport.preflight()
    agents = OrchestraAgents(transport)
    rows, totals = [], {"calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0}
    for source in project["candidates"]:
        paper = db.papers.find_one({"_id": source.get("paperId"), "status": "ready"}) if source.get("paperId") else None
        if not paper or source["id"] not in project["approved"]:
            continue
        rules, _ = extract_paper(ingestion, owner, paper)
        rules = {field: cell["quote"] for field, cell in rules.items()}
        guarded = {field: quote for field, quote in rules.items() if guard(field, quote, None)}
        candidates, _ = candidate_sentences(ingestion, owner, paper)
        started = time.monotonic()
        response = agents.run("matrix", {"passages": [{"id": key, "text": row["quote"]} for key, row in candidates.items()]}, "trial")
        seconds = time.monotonic() - started
        cells = assisted_cells(candidates, [{"column": row["column"], "extract_id": row["passage_id"]} for row in response["cells"]])
        usage = agents.usage
        totals["calls"] += usage.get("dispatch_count") or 0
        totals["input_tokens"] += usage.get("input_tokens") or 0
        totals["output_tokens"] += usage.get("output_tokens") or 0
        totals["seconds"] += seconds
        rows.append({"title": source["title"][:90], "candidates": len(candidates), "rules": rules, "rules_after_guard": guarded,
                     "assisted": {field: {"quote": cell["quote"], "page": cell["page"], "section": cell["section"]}
                                  for field, cell in cells.items()}, "seconds": round(seconds, 1)})
        print(json.dumps({"title": source["title"][:60], "candidates": len(candidates), "rule_fields": len(rules),
                          "guarded_rule_fields": len(guarded), "assisted_fields": len(cells), "seconds": round(seconds, 1)}), flush=True)
    filled = lambda key: sum(len(row[key]) for row in rows)
    summary = {"papers": len(rows), "fields_per_paper": len(FIELDS), "rule_cells": filled("rules"),
               "rule_cells_after_guard": filled("rules_after_guard"), "assisted_cells": filled("assisted"), **totals}
    Path(args.out).write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
