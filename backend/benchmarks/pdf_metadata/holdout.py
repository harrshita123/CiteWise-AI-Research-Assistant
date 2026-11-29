"""Public metadata holdout. Run from backend with PYTHONPATH=. and network access."""
import hashlib
import json
import os
from difflib import SequenceMatcher
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin

import pymupdf
import requests

from app.services.document_classification import classify_document
from app.services.paper_discovery import AcademicClient, PaperDiscoveryService, normalize_doi, normalized_title
from app.services.publication_identity import extract_identity_input, extracted_paper_metadata, verify_identity_input
from app.services.publication_metadata import names_agree
from benchmarks.publication_holdout.check import Metadata

CASES = [
    ("CS conference", "https://aclanthology.org/P19-1356/"),
    ("Psychiatry", "https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0080051"),
    ("Biology", "https://journals.plos.org/plosbiology/article?id=10.1371/journal.pbio.3000066"),
    ("Physics", "https://arxiv.org/abs/1904.12782"),
    ("Mathematics", "https://arxiv.org/abs/math/0307245"),
    ("Engineering", "https://arxiv.org/abs/1801.06146"),
    ("Social sciences", "https://arxiv.org/abs/1703.02769"),
    ("Review", "https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0204156"),
]

# Live registry calls are restricted to three editions. Others are extraction checks.
LIVE = {"CS conference", "Psychiatry", "Social sciences"}


def fetch(case):
    discipline, url, *overrides = case
    result = {"discipline": discipline, "reference": url}
    try:
        cache = Path(os.environ["CITEWISE_HOLDOUT_CACHE"]) if os.getenv("CITEWISE_HOLDOUT_CACHE") else None
        cached_html = cache / (discipline + ".html") if cache else None
        cached_pdf = cache / (discipline + ".pdf") if cache else None
        if cached_html and cached_html.is_file():
            landing_html = cached_html.read_text(errors="replace")
        else:
            landing = requests.get(url, timeout=18)
            landing.raise_for_status()
            landing_html = landing.text
        meta = Metadata()
        meta.feed(landing_html)
        title = (meta.meta.get("citation_title") or meta.meta.get("eprints.title") or meta.meta.get("dc.title") or [None])[0]
        authors = meta.meta.get("citation_author") or meta.meta.get("eprints.creators_name") or meta.meta.get("dc.creator") or []
        doi = next((d for word in meta.meta.get("citation_doi", []) if (d := normalize_doi(word))), None)
        pdf_url = overrides[0] if overrides else (url.replace("/abs/", "/pdf/") if "arxiv.org" in url else
                   url.replace("article?id=", "article/file?id=") + "&type=printable"
                   if "journals.plos.org" in url else urljoin(url, meta.meta["citation_pdf_url"][0]))
        if cached_pdf and cached_pdf.is_file():
            content = cached_pdf.read_bytes()
        else:
            response = requests.get(pdf_url, timeout=24)
            response.raise_for_status()
            content = response.content
        if not content.startswith(b"%PDF-"):
            raise ValueError("expected PDF bytes")
        identity = extract_identity_input(content, include_tail=True)
        outcome, category = classify_document(identity)
        data = extracted_paper_metadata(identity)
        with pymupdf.open(stream=content, filetype="pdf") as doc:
            pages = doc.page_count
        summary_words = normalized_title(data.get("abstract", "")).split()
        official_abstract = next(iter(meta.meta.get("citation_abstract", [])), "")
        expected_words = normalized_title(official_abstract).split()
        boundary_size = min(12, len(expected_words) // 3)
        boundary_match = None
        if boundary_size >= 5:
            boundary_match = bool(summary_words) and all(
                SequenceMatcher(None, expected, observed, autojunk=False).ratio() >= .75
                for expected, observed in ((expected_words[:boundary_size], summary_words[:boundary_size]),
                                           (expected_words[-boundary_size:], summary_words[-boundary_size:]))
            )
        year_match = re.search(r"\b(?:19|20)\d{2}\b", " ".join(
            meta.meta.get("citation_publication_date", []) + meta.meta.get("citation_date", [])))
        venue = next(iter(meta.meta.get("citation_journal_title", []) or
                          meta.meta.get("citation_conference_title", [])), None)
        result.update(correct_abstract=boundary_match,
                      expected_year=int(year_match[0]) if year_match else None,
                      expected_venue=venue, front_page=identity.get("front_page"),
                      correct_year=data.get("year") == int(year_match[0]) if year_match else None,
                      correct_venue=normalized_title(data.get("venue") or "") == normalized_title(venue) if venue else None,
                      title=title, authors=authors, doi=doi, pdf_url=pdf_url, pages=pages,
                      sha256=hashlib.sha256(content).hexdigest(), classification=outcome,
                      extracted={**data, "abstract": bool(data.get("abstract"))},
                      correct_title=normalized_title(title) == normalized_title(data.get("title", "")) if title else None,
                      corroborated_author_count=sum(any(names_agree(found, expected) for expected in authors)
                                                    for found in data.get("authors", [])),
                      correct_doi=data.get("doi") == doi if doi else None)
        return result, identity
    except (requests.RequestException, RuntimeError, ValueError, KeyError, IndexError) as exc:
        result["error"] = str(exc)[:220]
        return result, None


def main():
    service = PaperDiscoveryService(AcademicClient())
    with ThreadPoolExecutor(max_workers=4) as pool:
        combined = list(pool.map(fetch, CASES))
    for row, identity in combined:
        if identity and row["discipline"] in LIVE and row["classification"] == "research_paper":
            result = verify_identity_input(identity, service)
            row["verification"] = result
            if "arxiv.org/abs/" in row["reference"]:
                expected = row["reference"].split("/abs/")[1]
                row["correct_identity"] = (result.get("arxiv_id") or "").split("v")[0] == expected
            elif row.get("doi"):
                row["correct_identity"] = result.get("doi") == row["doi"]
        print(row["discipline"], row.get("classification", row.get("error")),
              row.get("verification", {}).get("status"), flush=True)
    Path(__file__).with_name("results.json").write_text(json.dumps([row for row, _ in combined], indent=2) + "\n")


if __name__ == "__main__":
    main()
