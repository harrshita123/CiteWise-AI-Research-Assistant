"""Run from backend with PYTHONPATH=. Public downloads and reproducible PDF controls."""
import hashlib
import json
from pathlib import Path

import pymupdf
import requests

from app.services.document_classification import classify_document
from app.services.publication_identity import extract_identity_input

PAPERS = {
    "Experimental astrophysics": "https://arxiv.org/pdf/1710.05832",
    "Short theoretical physics": "https://arxiv.org/pdf/1710.06168",
    "Qualitative clinical research": "https://journals.plos.org/plosone/article/file?id=10.1371/journal.pone.0194191&type=printable",
    "Geometric analysis": "https://arxiv.org/pdf/math/0312213",
}
CONTROLS = {
    "Workshop attendance certificate": ("not_research_paper",
        "Certificate of Attendance\nPresented to Jamie Stone in recognition of completing a three-day skills workshop."),
    "Travel expense receipt": ("not_research_paper",
        "Payment Receipt\nTotal paid includes service charges. The payment method was a company travel card."),
    "Volunteer application": ("not_research_paper",
        "Volunteer Application Form\nApplicant name and signature are required. The last field is for office use only."),
    "Sparse project note": ("inconclusive", "We should meet to discuss the early survey idea."),
    "Unlabeled technical memo": ("inconclusive",
        "Regional sensor readings are collected each month and then sent to the central archive for later use."),
}


def evaluate(label, expected, content, source=None):
    actual, category = classify_document(extract_identity_input(content, include_tail=True))
    return dict(document=label, source=source, expected=expected, actual=actual, category=category,
                sha256=hashlib.sha256(content).hexdigest() if source else None)


def main():
    rows = []
    for label, url in PAPERS.items():
        try:
            response = requests.get(url, timeout=30)
            response.raise_for_status()
            if not response.content.startswith(b"%PDF-"):
                raise ValueError("Download did not return a PDF")
            rows.append(evaluate(label, "research_paper", response.content, url))
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            rows.append(dict(document=label, source=url, expected="research_paper", download_error=str(exc)))
    for label, (expected, text) in CONTROLS.items():
        with pymupdf.open() as doc:
            doc.new_page().insert_textbox(pymupdf.Rect(40, 40, 550, 750), text)
            rows.append(evaluate(label, expected, doc.tobytes()))
    for row in rows:
        print(row["document"], row.get("actual", row.get("download_error")))
    Path(__file__).with_name("results.json").write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
