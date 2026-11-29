"""Opt-in live PDF check. Run in backend with PYTHONPATH=. and independent public records."""
import hashlib
import json
import re
import time
from pathlib import Path
from html.parser import HTMLParser

import pymupdf
import requests

from app.services.paper_discovery import AcademicClient, PaperDiscoveryService, normalized_title
from app.services.publication_identity import verify_pdf_identity

# Test-only holdout. Expected metadata comes from publisher landing pages, never from the matcher.
papers = [
    ("Computer science", "https://arxiv.org/abs/1412.6980"),
    ("Mathematics", "https://arxiv.org/abs/math/0211159"),
    ("Physics", "https://arxiv.org/abs/1602.03837"),
    ("Engineering", "https://arxiv.org/abs/1609.08144"),
    ("Medicine", "https://journals.plos.org/plosmedicine/article?id=10.1371/journal.pmed.1000097"),
    ("Biology", "https://journals.plos.org/plosbiology/article?id=10.1371/journal.pbio.1000412"),
    ("Social sciences", "https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0069841"),
]


class Metadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "meta":
            self.meta.setdefault(fields.get("name", "").lower(), []).append(fields.get("content", ""))


def run():
    service = PaperDiscoveryService(AcademicClient())
    report = []
    for discipline, url in papers:
        row = {"discipline": discipline, "record": url}
        try:
            response = requests.get(url, timeout=20)
            response.raise_for_status()
            meta = Metadata()
            meta.feed(response.text)
            title = meta.meta["citation_title"][0]
            authors = meta.meta["citation_author"]
            pdf_url = (url.replace("/abs/", "/pdf/") if "arxiv.org" in url else
                       url.replace("article?id=", "article/file?id=") + "&type=printable")
            row.update(expected_title=title, expected_authors=authors[:3], pdf=pdf_url)
            response = requests.get(pdf_url, timeout=45)
            response.raise_for_status()
            content = response.content
            row["sha256"] = hashlib.sha256(content).hexdigest()
            with pymupdf.open(stream=content, filetype="pdf") as doc:
                row["pages"] = doc.page_count
            result = verify_pdf_identity(content, service)
            row["actual"] = result
            row["title_matches_independent_record"] = normalized_title(result.get("title", "")) == normalized_title(title)
            row["author_matches_independent_record"] = any(
                set(normalized_title(a).split()) <= set(normalized_title(b).split()) or
                set(normalized_title(b).split()) <= set(normalized_title(a).split())
                for a in authors for b in result.get("evidence", {}).get("authors_matched", []))
        except Exception as exc:
            row["failure"] = type(exc).__name__ + ": " + str(exc)[:200]
        report.append(row)
        Path(__file__).with_name("results.json").write_text(json.dumps(report, indent=2))
        print(discipline, row.get("actual", {}).get("status", row.get("failure")), flush=True)
        time.sleep(3)


if __name__ == "__main__":
    run()
