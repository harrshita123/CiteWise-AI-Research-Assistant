"""Rebuild the evidence index of an isolated test database after its local storage was lost.

Local testing only. For each ready paper in a ``citewise_e2e_*`` database whose vectors are missing
from ``--storage``, the original full text is acquired again through the same lawful resolver the
product uses (arXiv, open-access PDF, PMC JATS, Unpaywall) and accepted only when:

  * the downloaded document passes the existing publication-identity check, and
  * its SHA-256 equals the paper's recorded ``file_hash`` (the identical document), and
  * extraction yields the recorded ``chunk_count``.

Accepted documents are re-indexed under their existing paper ID, so stored passage IDs, claim
mappings and run source versions stay valid. MongoDB records are never modified. Papers that
cannot be re-acquired (for example a user-uploaded reference PDF) are reported and skipped.

  .venv/bin/python scripts/reindex_isolated_sources.py --mongo mongodb://127.0.0.1:27017 \
      --database citewise_e2e_powercheck --storage /path/to/isolated-storage
"""
import argparse
from hashlib import sha256
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_isolated_studio import configure_isolation  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mongo", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--storage", required=True)
    args = parser.parse_args()
    configure_isolation(args.mongo, args.database, args.storage)

    from pymongo import MongoClient
    from app.config import get_settings
    from app.services.evidence_acquisition import acquire_evidence, extract_evidence
    from app.services.ingestion import IngestionService
    from app.services.paper_discovery import AcademicClient
    from app.services.provider_coordination import ProviderCoordinator
    from app.services.studio_full_text import FullTextError

    settings = get_settings()
    database = MongoClient(args.mongo)[args.database]
    ingestion = IngestionService(settings)
    client = AcademicClient(settings.openalex_api_key.get_secret_value() if settings.openalex_api_key else "",
                            settings.crossref_contact_email, ProviderCoordinator(database["academic_provider_state"]),
                            ncbi_key=settings.ncbi_api_key.get_secret_value() if settings.ncbi_api_key else "")
    sources = {}
    for record in database.studio_projects.find():
        for candidate in record["project"].get("candidates", []):
            if candidate.get("paperId"):
                sources.setdefault((record["owner_id"], candidate["paperId"]), candidate)
    report = []
    for paper in database.papers.find({"status": "ready"}):
        owner, paper_id = paper["owner_id"], paper["_id"]
        row = {"paper_id": paper_id, "title": (paper.get("filename") or "")[:80]}
        if ingestion.vectors.preview(owner, paper_id, 0, 1):
            report.append({**row, "outcome": "already_indexed"})
            continue
        candidate = sources.get((owner, paper_id))
        if not candidate or not (candidate.get("doi") or candidate.get("pdfUrl")):
            report.append({**row, "outcome": "skipped", "reason": "no_resolvable_publication_identity"})
            continue
        grant = {"title": candidate["title"], "doi": candidate.get("doi"), "url": candidate.get("pdfUrl"),
                 "arxiv_id": None, "record": candidate.get("registryId")}
        try:
            evidence = acquire_evidence(grant, settings.max_pdf_size_mb * 1024 * 1024, client, "reindex")
        except FullTextError as error:
            report.append({**row, "outcome": "unavailable", "reason": str(error)})
            continue
        if sha256(evidence.content).hexdigest() != paper.get("file_hash"):
            report.append({**row, "outcome": "rejected", "reason": "content_differs_from_recorded_file_hash",
                           "provider": evidence.provider})
            continue
        if evidence.fmt == "pdf":
            counts = ingestion.process(owner, paper_id, evidence.content)
        else:
            _, chunks = extract_evidence(evidence, ingestion.embeddings.tokenizer(), settings.max_pdf_pages,
                                         settings.max_pdf_characters)
            if len(chunks) != paper.get("chunk_count"):
                report.append({**row, "outcome": "rejected", "reason": "chunk_count_changed"})
                continue
            counts = ingestion.index_sections(owner, paper_id, chunks)
        if counts["chunk_count"] != paper.get("chunk_count"):
            ingestion.vectors.remove(owner, paper_id)
            report.append({**row, "outcome": "rejected", "reason": "chunk_count_changed"})
            continue
        report.append({**row, "outcome": "reindexed", "format": evidence.fmt, "provider": evidence.provider,
                       "chunks": counts["chunk_count"]})
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
