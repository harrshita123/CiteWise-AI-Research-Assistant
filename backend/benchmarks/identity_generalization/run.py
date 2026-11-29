"""Live holdout. Run from backend with PYTHONPATH=. Network failures stay in the ledger."""
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urljoin

import pymupdf
import requests

from benchmarks.publication_holdout.check import Metadata
from app.services.paper_discovery import AcademicClient, PaperDiscoveryService, normalize_doi
from app.services.publication_identity import verify_pdf_identity

# Fixed before running; labels describe the edition at the cited landing page.
CASES = [
    ("Computer science", "https://aclanthology.org/N19-1423/", "10.18653/v1/n19-1423", "conference"),
    ("Mathematics", "https://arxiv.org/abs/math/0303109", "math/0303109", "preprint"),
    ("Physics", "https://arxiv.org/abs/1001.0785", "1001.0785", "preprint"),
    ("Engineering", "https://arxiv.org/abs/1506.01497", "1506.01497", "preprint"),
    ("Medicine", "https://journals.plos.org/plosmedicine/article?id=10.1371/journal.pmed.0020124", "10.1371/journal.pmed.0020124", "journal"),
    ("Biology", "https://journals.plos.org/plosbiology/article?id=10.1371/journal.pbio.1002195", "10.1371/journal.pbio.1002195", "journal"),
    ("Social sciences", "https://www.aeaweb.org/articles?id=10.1257/aer.90.4.847", "10.1257/aer.90.4.847", "journal"),
    ("Interdisciplinary", "https://journals.plos.org/ploscompbiol/article?id=10.1371/journal.pcbi.1001745", "10.1371/journal.pcbi.1001745", "journal"),
]


# Reserve for a landing-page access failure; retain the failed row in the report.
RESERVE = ("Interdisciplinary", "https://journals.plos.org/ploscompbiol/article?id=10.1371/journal.pcbi.1003285",
           "10.1371/journal.pcbi.1003285", "journal")


def main(cases=None, rows=None, output="results.json"):
    service = PaperDiscoveryService(AcademicClient())
    rows = [] if rows is None else rows
    for discipline, url, identifier, kind in cases or CASES:
        row = dict(discipline=discipline, source=url, intended=identifier, expected_type=kind)
        try:
            landing = requests.get(url, timeout=25)
            landing.raise_for_status()
            page = Metadata()
            page.feed(landing.text)
            query = page.meta["citation_title"][0]
            if kind != "preprint" and not any(normalize_doi(d) == identifier for d in page.meta.get("citation_doi", [])):
                raise ValueError("Publisher DOI could not be confirmed")
            row["query"] = query
            response = service.search(query, 0, 5)
            row["provider_errors"] = response["provider_errors"]
            row["results"] = [{k: r.get(k) for k in ("id", "doi", "arxiv_id", "title", "status", "sources", "version_group", "publication_type")} for r in response["results"]]
            def intended(record):
                return record.get("doi") == identifier or re.sub(r"v\d+$", "", record.get("arxiv_id") or "") == identifier
            row["rank"] = next((i for i,r in enumerate(row["results"],1) if intended(r)), None)
            pdf = (url.replace("/abs/","/pdf/") if kind == "preprint" else
                   url.replace("article?id=", "article/file?id=") + "&type=printable" if "journals.plos.org" in url else
                   urljoin(url,page.meta["citation_pdf_url"][0]))
            doc = requests.get(pdf, timeout=30)
            doc.raise_for_status()
            if b"%PDF-" not in doc.content[:1024]:
                row["pdf_unavailable"] = "Publisher returned an HTML or other non-PDF download."
                if kind != "preprint":
                    # Publisher citation metadata was checked above. Record an
                    # exact registry lookup separately from a PDF identity check.
                    known = next((r for r in row["results"] if intended(r)), None)
                    if known is None:
                        lookup = service.search(identifier, 0, 1)
                        row["metadata_provider_errors"] = lookup["provider_errors"]
                        known = next((r for r in lookup["results"] if intended(r)), None)
                    row["publisher_metadata"] = {"doi": identifier, "title": query, "registry_record": known}
                rows.append(row)
                Path(__file__).with_name(output).write_text(json.dumps(rows, indent=2))
                print(discipline, row.get("rank"), row["pdf_unavailable"], flush=True)
                continue
            row["sha256"] = hashlib.sha256(doc.content).hexdigest()
            with pymupdf.open(stream=doc.content,filetype="pdf") as parsed:
                row["pages"] = parsed.page_count
            actual = verify_pdf_identity(doc.content, service)
            row["pdf_result"] = actual
            row["pdf_identifier_match"] = intended(actual)
        except (requests.RequestException, ValueError, KeyError, IndexError, RuntimeError) as exc:
            row["error"] = str(exc)[:240]
        rows.append(row)
        Path(__file__).with_name(output).write_text(json.dumps(rows, indent=2))
        print(discipline, row.get("rank"), row.get("pdf_result",{}).get("status"), row.get("error"), flush=True)


if __name__ == "__main__":
    main()
    results = json.loads(Path(__file__).with_name("results.json").read_text())
    if "query" not in results[-1]:
        main([RESERVE], results)
