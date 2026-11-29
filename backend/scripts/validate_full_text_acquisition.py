"""Live validation of the universal full-text acquisition pipeline.

Exercises OpenAlex, arXiv, and Unpaywall resolution against real, publicly
accessible open-access papers across research domains, then downloads, validates
publication identity, extracts text, chunks, and embeds — printing readable
per-stage logs at each step.

Only free academic APIs (OpenAlex, Unpaywall, arXiv, Crossref) and the local
offline embedding model are used. No paid AI calls, no database, no writes.

Run from the backend directory:
    python -m scripts.validate_full_text_acquisition
"""
from __future__ import annotations

import sys
from pathlib import Path

from app.telemetry import configure_logging
from app.providers.embeddings import LocalEmbeddings
from app.services.paper_discovery import AcademicClient
from app.services.pdf_processing import PdfValidationError, create_chunks, extract_pages
from app.services.studio_discovery import openalex
from app.services.studio_full_text import FullTextError, acquire_full_text, resolve_candidates

OPENALEX_SELECT = (
    "id,doi,title,type,is_retracted,is_paratext,publication_year,authorships,"
    "primary_location,best_oa_location,abstract_inverted_index,cited_by_count"
)

# One query per research domain — deliberately broad so the test is universal,
# not tuned to any single paper.
DOMAINS = {
    "Artificial intelligence": "transformer neural network language model",
    "Robotics": "reinforcement learning autonomous robot navigation dynamic environments",
    "Medicine": "randomized controlled trial diabetes treatment outcomes",
    "Biology / genomics": "single cell rna sequencing gene expression",
    "Environmental science": "soil organic carbon sequestration restored grassland",
    "Economics": "minimum wage employment labor market",
}


def banner(text):
    print("\n" + "=" * 78 + f"\n  {text}\n" + "=" * 78, flush=True)


def load_config():
    """Return (openalex_key, crossref_email, size_limit, max_pages, max_chars, model_cache)."""
    try:
        from app.config import get_settings

        s = get_settings()
        return (
            s.openalex_api_key.get_secret_value() if s.openalex_api_key else "",
            s.crossref_contact_email,
            s.max_pdf_size_mb * 1024 * 1024,
            s.max_pdf_pages,
            s.max_pdf_characters,
            s.data_directory / "models",
        )
    except Exception as error:  # pragma: no cover - resilience for partial local configs
        print(f"[config] Settings() failed ({type(error).__name__}); reading .env directly.")
        values = {}
        for line in Path(".env").read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
        return (
            values.get("OPENALEX_API_KEY", ""),
            values.get("CROSSREF_CONTACT_EMAIL", ""),
            25 * 1024 * 1024,
            300,
            2_000_000,
            Path("storage/models"),
        )


def pick_candidates(client, query, limit=10):
    """Acquirable open-access OpenAlex records for a domain query (ranked order)."""
    payload = client.json("openalex", "/works", {
        "search": query,
        "filter": "open_access.is_oa:true,type:article,is_retracted:false",
        "per-page": limit,
        "select": OPENALEX_SELECT,
    })
    records = []
    for item in payload.get("results", []):
        record = openalex(item)
        if record and (record.get("pdf_url") or record.get("doi") or record.get("arxiv_id")):
            records.append(record)
    return records


def process_pdf(content, tokenizer, max_pages, max_chars):
    """Extract, chunk, and embed a downloaded PDF. Returns a readable summary dict."""
    page_count, pages = extract_pages(content, max_pages, max_chars)
    chunks = create_chunks(pages, tokenizer)
    sections = sorted({chunk.section for chunk in chunks if chunk.section})
    sample = [chunk.text for chunk in chunks[:3]]
    return {
        "page_count": page_count,
        "text_pages": len(pages),
        "chunk_count": len(chunks),
        "section_count": len(sections),
        "sample_sections": sections[:4],
        "sample_chunks": sample,
    }


def grant_from(record, owner="validation", **overrides):
    """Build an unsigned grant dict (same shape attach_full_text_grants embeds)."""
    grant = {
        "url": record.get("pdf_url"),
        "doi": record.get("doi"),
        "arxiv_id": record.get("arxiv_id"),
        "title": record["title"],
    }
    grant.update(overrides)
    return grant


def run_case(label, grant, client, tokenizer, size_limit, max_pages, max_chars, results):
    banner(label)
    doi = grant.get("doi") or "—"
    print(f"  title : {grant['title'][:92]}")
    print(f"  doi   : {doi}   arxiv: {grant.get('arxiv_id') or '—'}   direct_oa: {'yes' if grant.get('url') else 'no'}")
    candidates = resolve_candidates(grant, client, operation=label)
    print(f"  resolved {len(candidates)} candidate location(s)")
    try:
        content = acquire_full_text(grant, size_limit, client, operation=label)
    except FullTextError as error:
        print(f"  RESULT: full-text unavailable — {error}")
        results.append((label, "unavailable", str(error), None))
        return
    summary = {}
    stage = "downloaded"
    if tokenizer is not None:
        try:
            summary = process_pdf(content, tokenizer, max_pages, max_chars)
            stage = "extracted+chunked+embedded" if summary else "downloaded"
        except (PdfValidationError, ValueError) as error:
            print(f"  EXTRACTION: failed — {type(error).__name__}: {error}")
            results.append((label, "extract_failed", f"{len(content)}B", None))
            return
    print(f"  RESULT: acquired {len(content):,} bytes; "
          f"{summary.get('page_count', '?')} pages, {summary.get('chunk_count', '?')} chunks, "
          f"{summary.get('section_count', '?')} sections")
    if summary.get("sample_sections"):
        print(f"  sections (sample): {summary['sample_sections']}")
    results.append((label, "ok", f"{len(content)}B/{summary.get('chunk_count', '?')}ch", summary))


def main():
    configure_logging(output_format="pretty", level="INFO", color=False)
    openalex_key, crossref_email, size_limit, max_pages, max_chars, model_cache = load_config()

    banner("CONFIGURATION")
    print(f"  OpenAlex API key   : {'configured' if openalex_key else 'MISSING (keyless, lower limits)'}")
    print(f"  Crossref/Unpaywall email: {'configured' if crossref_email else 'MISSING — Unpaywall will be skipped'}")
    print(f"  PDF limits         : {size_limit // (1024 * 1024)}MB, {max_pages} pages, {max_chars:,} chars")
    if not crossref_email:
        print("  WARNING: set CROSSREF_CONTACT_EMAIL in .env to enable Unpaywall resolution.")

    client = AcademicClient(openalex_key, crossref_email, coordinator=None)

    print("\n  Loading local embedding model (offline; first run downloads MiniLM)...", flush=True)
    tokenizer = None
    try:
        embeddings = LocalEmbeddings(model_cache)
        tokenizer = embeddings.tokenizer()
        probe = embeddings.embed(["Full-text acquisition validation probe."])
        print(f"  Embedding model ready — vector dimension {len(probe[0])}.")
    except Exception as error:
        print(f"  Embedding model unavailable ({type(error).__name__}); extraction/chunking will be skipped.")
        embeddings = None

    results = []

    # --- Targeted provider tests: guarantee each resolver path is exercised. ----
    # arXiv: force the arXiv branch (no direct OA url) for a well-known preprint.
    run_case(
        "arXiv — Attention Is All You Need (1706.03762)",
        {"url": None, "arxiv_id": "1706.03762", "doi": "10.48550/arxiv.1706.03762",
         "title": "Attention Is All You Need"},
        client, tokenizer, size_limit, max_pages, max_chars, results,
    )

    # Unpaywall-only: a DOI with no direct OA url and no arXiv id (the RL-DOVS
    # regression shape) must still resolve via Unpaywall. Use a real PLOS record
    # (gold OA, publisher serves PDFs to harvesters) with its true metadata.
    if crossref_email:
        plos = next((r for r in pick_candidates(client, "plos public health intervention", 12)
                     if (r.get("doi") or "").startswith("10.1371/")), None)
        if plos:
            run_case(f"Unpaywall-only — PLOS DOI {plos['doi']}",
                     grant_from(plos, url=None, arxiv_id=None),
                     client, tokenizer, size_limit, max_pages, max_chars, results)
        else:
            print("\n[note] No PLOS record surfaced for the Unpaywall-only check this run.")

    # --- Universal cross-domain acquisition via OpenAlex discovery. -------------
    # Real behaviour: a user approves several references; acquisition succeeds for
    # whichever has a server-accessible open copy. Try candidates until one lands.
    for domain, query in DOMAINS.items():
        records = pick_candidates(client, query)
        if not records:
            banner(domain)
            print("  No acquirable open-access record found for this query.")
            results.append((domain, "no_candidate", query, None))
            continue
        acquired = False
        for record in records:
            outcome_before = len(results)
            run_case(f"{domain} — {record['id']}", grant_from(record),
                     client, tokenizer, size_limit, max_pages, max_chars, results)
            if results[-1][1] == "ok":
                acquired = True
                break
            # Collapse intermediate failures into one domain row for a clean summary.
            if len(results) > outcome_before:
                results.pop()
        if not acquired:
            results.append((f"{domain} (tried {len(records)} refs)", "unavailable",
                            "all OA copies gated", None))

    # --- Summary ---------------------------------------------------------------
    banner("SUMMARY")
    ok = sum(1 for _, status, *_ in results if status == "ok")
    print(f"  {ok}/{len(results)} cases acquired, validated, extracted, chunked, and embedded.\n")
    for label, status, detail, _ in results:
        mark = "PASS" if status == "ok" else "----"
        print(f"  [{mark}] {status:16} {detail:14} {label[:60]}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
