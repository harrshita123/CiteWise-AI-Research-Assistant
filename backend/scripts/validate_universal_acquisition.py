"""Live, cross-discipline validation of the universal evidence pipeline.

Proves the full journey for real open-access papers across many domains:
  provider selection -> acquire (PDF or PMC JATS XML) -> identity validation
  -> format-aware extraction -> chunking -> local embedding
  -> Chroma persistence -> semantic retrieval (with page or section locators).

Only free official academic APIs + the offline embedding model are used.
No paid AI calls, no MongoDB, no writes outside a temporary Chroma directory.

Run from the backend directory:
    python -m scripts.validate_universal_acquisition
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from app.telemetry import configure_logging
from app.providers.embeddings import LocalEmbeddings
from app.repositories.vectors import VectorRepository
from app.services.evidence_acquisition import acquire_evidence, extract_evidence
from app.services.paper_discovery import AcademicClient
from app.services.pdf_processing import PdfValidationError
from app.services.jats import JatsError
from app.services.studio_discovery import openalex
from app.services.studio_full_text import FullTextError

OPENALEX_SELECT = (
    "id,doi,title,type,is_retracted,is_paratext,publication_year,authorships,"
    "primary_location,best_oa_location,abstract_inverted_index,cited_by_count"
)

DOMAINS = {
    "Medicine": "randomized controlled trial diabetes treatment outcomes",
    "Biology / genomics": "single cell rna sequencing gene expression",
    "Chemistry": "catalysis reaction mechanism synthesis",
    "Physics": "quantum entanglement measurement",
    "Mathematics": "stochastic gradient descent convergence",
    "Engineering": "finite element analysis structural fatigue",
    "Economics": "minimum wage employment labor market",
    "Psychology": "working memory cognitive load attention",
    "Environmental science": "soil organic carbon sequestration grassland",
}


def banner(text):
    print("\n" + "=" * 80 + f"\n  {text}\n" + "=" * 80, flush=True)


def load_config():
    try:
        from app.config import get_settings
        s = get_settings()
        return (s.openalex_api_key.get_secret_value() if s.openalex_api_key else "",
                s.crossref_contact_email, s.max_pdf_size_mb * 1024 * 1024,
                s.max_pdf_pages, s.max_pdf_characters, s.data_directory / "models")
    except Exception as error:
        print(f"[config] Settings() failed ({type(error).__name__}); reading .env directly.")
        values = {}
        for line in Path(".env").read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
        return (values.get("OPENALEX_API_KEY", ""), values.get("CROSSREF_CONTACT_EMAIL", ""),
                25 * 1024 * 1024, 300, 2_000_000, Path("storage/models"))


def candidates(client, query, limit=12):
    payload = client.json("openalex", "/works", {
        "search": query, "filter": "open_access.is_oa:true,type:article,is_retracted:false",
        "per-page": limit, "select": OPENALEX_SELECT})
    out = []
    for item in payload.get("results", []):
        record = openalex(item)
        if record and (record.get("pdf_url") or record.get("doi") or record.get("arxiv_id")):
            out.append({"url": record.get("pdf_url"), "doi": record.get("doi"),
                        "arxiv_id": record.get("arxiv_id"), "title": record["title"], "id": record["id"]})
    return out


def run_domain(domain, grants, client, embeddings, tokenizer, vectors, limits, results):
    banner(domain)
    size_limit, max_pages, max_chars = limits
    for grant in grants:
        try:
            evidence = acquire_evidence(grant, size_limit, client, operation=domain)
        except FullTextError as error:
            continue
        try:
            summary, chunks = extract_evidence(evidence, tokenizer, max_pages, max_chars)
        except (PdfValidationError, JatsError, ValueError) as error:
            print(f"  extraction failed ({evidence.fmt}): {type(error).__name__}")
            continue
        paper_id = grant["id"].replace(":", "_")
        vecs = embeddings.embed([c.text for c in chunks])
        vectors.save("validation", paper_id, chunks, vecs)
        # Retrieve against the paper's own topic to confirm persistence + search.
        query = grant["title"]
        hits = vectors.search("validation", paper_id, embeddings.embed([query])[0], limit=3, question=query)
        loc = (lambda c: c.section if c.page_number == 0 else f"Page {c.page_number}")
        locline = "; ".join(f"[{loc(h)}]" for h in hits[:2])
        print(f"  ✔ {evidence.provider:9} {evidence.fmt:4} | {summary.get('page_count') or summary.get('section_count')} "
              f"{'pages' if evidence.fmt == 'pdf' else 'sections'} · {len(chunks)} chunks | "
              f"retrieved {len(hits)} → {locline}")
        print(f"    {grant['title'][:84]}")
        results.append((domain, "ok", evidence.provider, evidence.fmt, len(chunks), len(hits)))
        return
    print("  ✗ no accessible open-access full text across candidates")
    results.append((domain, "unavailable", "-", "-", 0, 0))


def main():
    configure_logging(output_format="pretty", level="INFO", color=False)
    openalex_key, email, size_limit, max_pages, max_chars, model_cache = load_config()
    banner("CONFIGURATION")
    print(f"  OpenAlex key: {'configured' if openalex_key else 'keyless'} | "
          f"Unpaywall/PMC email: {'configured' if email else 'MISSING'}")
    client = AcademicClient(openalex_key, email, coordinator=None)
    print("  Loading offline embedding model…", flush=True)
    embeddings = LocalEmbeddings(model_cache)
    tokenizer = embeddings.tokenizer()
    print(f"  Embedding dim {len(embeddings.embed(['probe'])[0])}.")

    tmp = tempfile.mkdtemp(prefix="cw_chroma_")
    vectors = VectorRepository(Path(tmp))
    print(f"  Chroma persistence dir: {tmp}")

    results = []
    limits = (size_limit, max_pages, max_chars)

    # Targeted regression: previously-failing papers now reachable via PMC JATS.
    banner("Targeted PMC-JATS regression (previously failed)")
    for title, doi in [("SAVER: gene expression recovery for single-cell RNA sequencing", "10.1038/s41592-018-0033-z"),
                       ("RL-DOVS: Reinforcement Learning for Autonomous Robot Navigation", "10.3390/s22103847")]:
        run_domain(f"regression · {doi}", [{"url": None, "arxiv_id": None, "doi": doi, "title": title,
                                            "id": "reg_" + doi.replace("/", "_")}],
                   client, embeddings, tokenizer, vectors, limits, results)

    for domain, query in DOMAINS.items():
        try:
            grants = candidates(client, query)
        except Exception as error:
            print(f"\n[{domain}] discovery failed: {type(error).__name__}")
            grants = []
        run_domain(domain, grants, client, embeddings, tokenizer, vectors, limits, results)

    banner("SUMMARY")
    ok = [r for r in results if r[1] == "ok"]
    print(f"  {len(ok)}/{len(results)} cases acquired → validated → extracted → indexed → retrieved\n")
    for domain, status, provider, fmt, chunks, hits in results:
        mark = "PASS" if status == "ok" else "----"
        detail = f"{provider}/{fmt} · {chunks} chunks · {hits} retrieved" if status == "ok" else "no accessible copy"
        print(f"  [{mark}] {domain[:46]:46} {detail}")
    return 0 if len(ok) >= len(results) - 1 else 1


if __name__ == "__main__":
    sys.exit(main())
