"""Universal, provider-independent evidence acquisition.

Given an authorized publication identity, locate legally accessible full text in
any supported format and return it with provenance. Sources are tried lazily in
an availability-driven order (not hardcoded by discipline), so a single esoteric
publisher gate never blocks a paper that has an open copy elsewhere:

  1. arXiv PDF            (preprint id present)
  2. direct open-access PDF (OpenAlex best_oa_location)
  3. PMC JATS XML         (structured full text via official NCBI efetch db=pmc)
  4. Unpaywall PDFs       (repository + publisher open copies)
  5. Landing pages        (the publisher's own citation_pdf_url declaration, from the DOI or Unpaywall)

PDFs yield page-level locators; JATS yields section-level locators. Every format
runs through the same downstream extraction → chunking → indexing. Only free,
official academic APIs and the existing SSRF-hardened downloader are used; nothing
bypasses bot or access controls.
"""
from dataclasses import dataclass
import re
from urllib.parse import quote

from ..telemetry import event
from .jats import create_jats_chunks, jats_units, matches_jats
from .pdf_processing import create_chunks, extract_pages
from .studio_full_text import (
    FullTextError, _candidate_provider, download_open_pdf, landing_pdf_urls, matches_publication, most_informative,
)

_PMCID = re.compile(r"\bPMC(\d+)\b", re.I)


@dataclass(frozen=True)
class AcquiredEvidence:
    fmt: str            # "pdf" | "jats"
    content: bytes      # raw PDF bytes, or JATS XML bytes
    provider: str       # arXiv | OpenAlex | Unpaywall | PMC
    locator_kind: str   # "page" | "section"
    source_ref: str     # host or PMC id — provenance only, never a signed URL


def _log(component, message, operation, **fields):
    event("evidence_acquisition", component=component, message=message, operation_id=operation, **fields)


def _unpaywall(grant, client, operation):
    """Return (pdf_urls, pmcid, landing_urls) from Unpaywall for the grant's DOI. One cached call."""
    doi = grant.get("doi")
    if not (doi and client is not None and getattr(client, "crossref_email", "")):
        if doi and client is not None:
            _log("FULL TEXT RESOLUTION", "Unpaywall skipped: no contact email configured", operation,
                 provider="Unpaywall", outcome="skipped")
        return [], None, []
    try:
        payload = client.json("unpaywall", "/v2/" + quote(doi, safe=""))
    except Exception as error:
        _log("FULL TEXT RESOLUTION", "Unpaywall lookup failed", operation, provider="Unpaywall",
             outcome="failed", reason=str(error)[:60] or type(error).__name__)
        return [], None, []
    urls, pmcid, seen, landing = [], None, set(), []
    if isinstance(payload, dict):
        for location in (payload.get("best_oa_location"), *(payload.get("oa_locations") or [])):
            if not isinstance(location, dict):
                continue
            pdf = location.get("url_for_pdf")
            if isinstance(pdf, str) and pdf and pdf not in seen:
                seen.add(pdf)
                urls.append(pdf)
            page = location.get("url_for_landing_page")
            if isinstance(page, str) and page.startswith(("https://", "http://")) and page not in landing:
                landing.append(page)
            for field in ("url_for_pdf", "url", "url_for_landing_page"):
                found = _PMCID.search(str(location.get(field) or ""))
                if found and not pmcid:
                    pmcid = "PMC" + found.group(1)
        _log("FULL TEXT RESOLUTION", "Unpaywall open locations resolved", operation, provider="Unpaywall",
             outcome="ok", is_oa=payload.get("is_oa"), pdf_count=len(urls), pmc_found=bool(pmcid),
             landing_count=len(landing))
    return urls, pmcid, landing


def _pmcid_via_esearch(doi, client, operation):
    """Map a DOI to a PMCID through the official NCBI esearch (db=pmc). One cached call."""
    try:
        payload = client.json("pubmed", "/entrez/eutils/esearch.fcgi",
                              {"db": "pmc", "term": f"{doi}[DOI]", "retmode": "json"})
    except Exception as error:
        _log("FULL TEXT RESOLUTION", "PMC id lookup failed", operation, provider="PMC",
             outcome="failed", reason=str(error)[:60] or type(error).__name__)
        return None
    idlist = (payload if isinstance(payload, dict) else {}).get("esearchresult", {}).get("idlist")
    if not isinstance(idlist, list) or not idlist or not str(idlist[0]).isdigit():
        return None
    return "PMC" + str(idlist[0])


def _fetch_jats(pmcid, client, limit, operation):
    """Fetch and size-check PMC JATS full text via efetch db=pmc."""
    uid = pmcid.upper().removeprefix("PMC")
    if not uid.isdigit():
        return None
    _log("XML FETCH", "Fetching PMC full text (JATS)", operation, provider="PMC", pmcid="PMC" + uid)
    try:
        content = client.get("pubmed", "/entrez/eutils/efetch.fcgi", {"db": "pmc", "id": uid})
    except Exception as error:
        _log("XML FETCH", "PMC full text unavailable", operation, provider="PMC", pmcid="PMC" + uid,
             outcome="failed", reason=str(error)[:60] or type(error).__name__)
        return None
    if not isinstance(content, (bytes, bytearray)) or len(content) > limit:
        _log("XML FETCH", "PMC full text rejected", operation, provider="PMC", pmcid="PMC" + uid,
             outcome="failed", reason="too_large" if content else "empty")
        return None
    return bytes(content)


def _try_pdf(url, grant, limit, operation, provider_hint=None):
    provider, host = _candidate_provider(url, grant)
    provider = provider_hint or provider
    try:
        content = download_open_pdf(url, limit)
    except FullTextError as error:
        _log("PDF DOWNLOAD", "Candidate download failed", operation, provider=provider, host=host,
             outcome="failed", reason=str(error))
        return None, str(error)
    _log("PDF DOWNLOAD", "Candidate downloaded", operation, provider=provider, host=host,
         outcome="ok", bytes=len(content))
    if not matches_publication(content, grant):
        _log("IDENTITY VALIDATION", "PDF identity did not match the record", operation,
             provider=provider, host=host, outcome="failed")
        return None, "publication_identity_mismatch"
    _log("IDENTITY VALIDATION", "PDF identity verified", operation, provider=provider, host=host, outcome="ok")
    return AcquiredEvidence("pdf", content, provider, "page", host), None


def acquire_evidence(grant, limit, client=None, operation=None):
    """Return the first accessible, identity-matched full text across formats."""
    _log("PROVIDER SELECTION", "Selecting providers for publication identity", operation,
         has_arxiv=bool(grant.get("arxiv_id")), has_direct_pdf=bool(grant.get("url")),
         has_doi=bool(grant.get("doi")), has_pmcid=bool(grant.get("pmcid")))
    failures = []
    attempted = False
    tried = set()

    # 1. arXiv preprint PDF.
    if grant.get("arxiv_id"):
        attempted = True
        tried.add("https://arxiv.org/pdf/" + grant["arxiv_id"])
        acquired, failure = _try_pdf("https://arxiv.org/pdf/" + grant["arxiv_id"], grant, limit, operation, "arXiv")
        failures.append(failure)
        if acquired:
            return _acquired(acquired, operation)

    # 2. Direct open-access PDF (OpenAlex).
    if grant.get("url"):
        attempted = True
        tried.add(grant["url"])
        acquired, failure = _try_pdf(grant["url"], grant, limit, operation)
        failures.append(failure)
        if acquired:
            return _acquired(acquired, operation)

    # 3. Resolve open locations (Unpaywall, one call) + a PMCID for structured XML.
    pdf_urls, pmcid, landing = [], grant.get("pmcid"), []
    if grant.get("doi"):
        pdf_urls, unpaywall_pmcid, landing = _unpaywall(grant, client, operation)
        pmcid = pmcid or unpaywall_pmcid
        if not pmcid:
            pmcid = _pmcid_via_esearch(grant["doi"], client, operation)

    # 4. PMC structured full text (JATS) — reliable where open, with section locators.
    if pmcid and client is not None:
        attempted = True
        content = _fetch_jats(pmcid, client, limit, operation)
        if content is not None:
            if matches_jats(content, grant):
                _log("IDENTITY VALIDATION", "JATS identity verified", operation, provider="PMC",
                     pmcid=pmcid, outcome="ok")
                return _acquired(AcquiredEvidence("jats", content, "PMC", "section", pmcid), operation)
            _log("IDENTITY VALIDATION", "JATS identity did not match the record", operation,
                 provider="PMC", pmcid=pmcid, outcome="failed")
            failures.append("publication_identity_mismatch")

    # 5. Remaining Unpaywall PDFs (repository + publisher copies).
    for url in pdf_urls:
        if url in tried:
            continue
        tried.add(url)
        attempted = True
        acquired, reason = _try_pdf(url, grant, limit, operation, "Unpaywall")
        if acquired:
            return _acquired(acquired, operation)
        failures.append(reason)

    # 6. Publisher landing pages: the page's own citation_pdf_url declaration (at most two pages).
    pages = list(dict.fromkeys([*landing, *(["https://doi.org/" + quote(grant["doi"], safe="/()")] if grant.get("doi") else [])]))
    for page in pages[:2]:
        links, reason = landing_pdf_urls(page)
        _log("FULL TEXT RESOLUTION", "Landing page checked for a declared PDF", operation, provider="Publisher page",
             outcome="ok" if links else "failed", reason=reason, link_count=len(links))
        if reason and reason != "no_pdf_link":
            failures.append(reason)
        for url in links:
            if url in tried:
                continue
            tried.add(url)
            attempted = True
            acquired, reason = _try_pdf(url, grant, limit, operation, "Publisher page")
            if acquired:
                return _acquired(acquired, operation)
            failures.append(reason)

    failure = most_informative(failures) if attempted or failures else "no_candidate"
    _log("FULL TEXT RESOLUTION", "No accessible full text found", operation, outcome="failed", reason=failure,
         attempts=len(tried))
    raise FullTextError(failure)


def _acquired(evidence: AcquiredEvidence, operation) -> AcquiredEvidence:
    _log("FULL TEXT RESOLUTION", "Full text acquired", operation, provider=evidence.provider,
         fmt=evidence.fmt, locator_kind=evidence.locator_kind, source=evidence.source_ref,
         bytes=len(evidence.content), outcome="ok")
    return evidence


def extract_evidence(evidence: AcquiredEvidence, tokenizer, max_pages: int, max_characters: int):
    """Format-aware extraction into the shared chunk shape. Returns (summary, chunks)."""
    if evidence.fmt == "jats":
        units = jats_units(evidence.content, max_characters)
        chunks = create_jats_chunks(units, tokenizer)
        sections = list(dict.fromkeys(locator for locator, _ in units))
        return {"locator_kind": "section", "section_count": len(sections), "page_count": 0,
                "chunk_count": len(chunks)}, chunks
    page_count, pages = extract_pages(evidence.content, max_pages, max_characters)
    chunks = create_chunks(pages, tokenizer)
    return {"locator_kind": "page", "page_count": page_count, "section_count": 0,
            "chunk_count": len(chunks)}, chunks
