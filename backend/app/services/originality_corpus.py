"""The comparison corpus: only text CiteWise already holds lawfully for this owner.

Sources are the project's approved publications and its reference paper, read from the owner's own index (the same
chunks Research Q&A and Studio use). Approved records without an indexed PDF contribute their abstract when the
discovery record carries one. Nothing is fetched, nothing crosses owners, and no manuscript text leaves the server.
"""
from __future__ import annotations

from .originality import SourceDoc, corpus_fingerprint
from .verification_gates import ready_for_research

MAX_CHUNKS_PER_PAPER = 400


def _chunks(vectors, owner: str, paper_id: str) -> list[dict]:
    result = vectors.collection.get(where=vectors.paper_filter(owner, paper_id), include=["documents", "metadatas"],
                                    limit=MAX_CHUNKS_PER_PAPER)
    rows = [{"text": text, **metadata} for text, metadata in zip(result.get("documents") or [], result.get("metadatas") or [])]
    return sorted(rows, key=lambda row: row.get("chunk_index", 0))


def project_sources(project: dict) -> list[dict]:
    """Approved candidates plus the reference paper, each once, with the role it plays."""
    approved = set(project.get("approved") or [])
    rows = [{**row, "role": "source"} for row in project.get("candidates") or [] if row.get("id") in approved]
    reference = project.get("reference")
    if isinstance(reference, dict) and (reference.get("paperId") or reference.get("abstract")):
        if not any(row.get("paperId") and row.get("paperId") == reference.get("paperId") for row in rows):
            rows.append({**reference, "id": reference.get("id") or f"reference:{reference.get('paperId') or 'abstract'}",
                         "role": "reference"})
    return rows


def build_corpus(ingestion, owner: str, project: dict, papers: dict) -> tuple[list[SourceDoc], dict]:
    """Docs to compare against and an honest account of what was and was not available.

    ``papers`` maps paper id to the owner's own paper record (already owner-scoped by the caller).
    """
    docs: list[SourceDoc] = []
    available, abstract_only, unavailable = [], [], []
    vectors = ingestion.vectors
    for source in project_sources(project):
        paper = papers.get(source.get("paperId") or "")
        title = (((paper or {}).get("publication_identity") or {}).get("title") or source.get("title") or
                 (paper or {}).get("filename") or "Untitled source")
        doi = ((paper or {}).get("publication_identity") or {}).get("doi") or source.get("doi") or ""
        url = f"https://doi.org/{doi}" if doi else source.get("url") or source.get("landingUrl") or ""
        kind = "reference" if source["role"] == "reference" else "source"
        entry = {"source_id": source.get("id"), "title": title, "doi": doi, "role": source["role"]}
        paper_id = source.get("paperId") or ""  # the owner's own paper record, looked up by this id
        chunks = _chunks(vectors, owner, paper_id) if paper and ready_for_research(paper) else []
        if chunks:
            for row in chunks:
                docs.append(SourceDoc(id=f"{paper_id}:{row.get('chunk_index')}", kind=kind, text=row["text"],
                                      source_id=source.get("id") or "", paper_id=paper_id, title=title, doi=doi, url=url,
                                      page=row.get("page_number"), source_section=str(row.get("section") or "")[:120]).prepare())
            available.append({**entry, "paper_id": paper_id, "chunks": len(chunks), "basis": "indexed full text"})
        elif str(source.get("abstract") or "").strip():
            docs.append(SourceDoc(id=f"abstract:{source.get('id')}", kind="abstract", text=source["abstract"],
                                  source_id=source.get("id") or "", title=title, doi=doi, url=url).prepare())
            abstract_only.append({**entry, "basis": "abstract only"})
        else:
            unavailable.append({**entry, "reason": "No accessible full text or abstract was available to CiteWise."})
    total = len(available) + len(abstract_only) + len(unavailable)
    coverage = {"sources_total": total, "text_sources": len(available) + len(abstract_only),
                "full_text_sources": len(available), "abstract_only_sources": len(abstract_only),
                "unavailable_sources": len(unavailable), "coverage_ratio": round(len(available) / total, 3) if total else 0.0,
                "available": available, "abstract_only": abstract_only, "unavailable": unavailable,
                "scope": "Approved project sources and the reference paper held in your own CiteWise index, plus earlier "
                         "sections of this manuscript. No external similarity service or other users' documents were used.",
                "fingerprint": corpus_fingerprint(docs)}
    return docs, coverage
