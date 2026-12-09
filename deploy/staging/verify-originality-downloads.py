"""Check downloaded originality reports against the report the API returned (staging check, no model calls).

Usage: python verify-originality-downloads.py <out-dir>
Reads report.json, report.md, report.pdf and simultaneous-*.pdf written by staging-originality-downloads.mjs.
"""
import json
import sys
from pathlib import Path

import pymupdf


def pdf_text(path):
    with pymupdf.open(path) as document:
        return len(document), " ".join(" ".join(page.get_text().split()) for page in document)


def main(out):
    out = Path(out)
    report = json.loads((out / "report.json").read_text())
    markdown = (out / "report.md").read_text()
    metrics, summary = report["metrics"], report["summary"]
    expected = [
        "Plagiarism & Originality report",
        f"project version {report['project_version']}",
        f"Unresolved matches {summary['open_issues']}",
        f"{metrics['adjusted_similarity']}% ({metrics['matched_words_adjusted']} of {metrics['eligible_words']} words)",
        report["status_label"],
        report["id"],
    ]
    expected += [row["source"]["title"] for row in report["matches"] if row["source"].get("title")]
    pages, text = pdf_text(out / "report.pdf")
    # Typesetting may hyphenate or break long values across lines, so compare without spaces or hyphens.
    flat = lambda value: "".join(value.split()).replace("-", "").replace("\u2010", "")
    missing = [value for value in expected if flat(value) not in flat(text)]
    if missing:
        raise SystemExit(f"The downloaded PDF does not describe the current report: missing {missing}")
    if f"| Unresolved matches | {summary['open_issues']} |" not in markdown or report["id"] not in markdown:
        raise SystemExit("The Markdown download does not describe the current report.")
    for copy in sorted(out.glob("simultaneous-*.pdf")):
        if pdf_text(copy)[1] != text:
            raise SystemExit(f"{copy.name} differs in text from the browser download.")
    print(json.dumps({"pdf_pages": pages, "pdf_bytes": (out / "report.pdf").stat().st_size, "report": report["id"],
                      "status": report["status"], "similarity": metrics["adjusted_similarity"],
                      "unresolved": summary["open_issues"], "simultaneous_copies": len(list(out.glob("simultaneous-*.pdf")))}))


if __name__ == "__main__":
    main(sys.argv[1])
