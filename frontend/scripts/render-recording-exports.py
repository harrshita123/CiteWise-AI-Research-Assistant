"""Regenerate the static recording artifacts with CiteWise's normal export services.

Run from this worktree with the backend virtual environment. Requires pdfLaTeX and BibTeX.
This script reads reviewed local fixtures and never starts the backend or calls a provider.
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from app.services.orchestra_docx import manuscript_docx
from app.services.orchestra_export import archive, manuscript_files, reference_records, with_claim_citations

PUBLIC = Path(__file__).resolve().parents[1] / "public" / "demo"


def render(scenario):
    project = json.loads((PUBLIC / f"{scenario}-project-v3.json").read_text())
    verified = {item["sourceId"] for item in project["references"] if item["verified"]}
    metadata = {
        source["paperId"]: {"publication_identity": {
            "title": source["title"],
            "authors": source["authors"].split(", "),
            "year": int(re.search(r"\d{4}", source["date"]).group()),
            "venue": source["venue"],
            "doi": source["doi"],
            "url": source["url"],
            "status": "verified_preprint" if source["doi"].startswith("10.48550/arxiv.") else "verified_fulltext",
        }}
        for source in project["candidates"] if source["id"] in verified
    }
    citations = reference_records(with_claim_citations(project), metadata)
    if list(citations) != [ref["sourceId"] for ref in project["references"]]:
        raise ValueError("Prepared bibliography order differs from in-text citations.")
    disclosure = project["recordingExport"]["disclosure"]
    files = manuscript_files(project, metadata, "article", disclosure=disclosure)
    # Keep the general article bibliography in the same order used by native DOCX and Markdown.
    files["manuscript.tex"] = files["manuscript.tex"].replace(b"\\bibliographystyle{plain}", b"\\bibliographystyle{unsrt}")
    with tempfile.TemporaryDirectory(prefix="citewise-recording-tex-") as directory:
        work = Path(directory)
        for name, contents in files.items():
            (work / name).write_bytes(contents)
        latex = ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "manuscript.tex"]
        for command in (latex, ["bibtex", "manuscript"], latex, latex):
            proc = subprocess.run(command, cwd=work, capture_output=True, text=True)
            if proc.returncode:
                raise RuntimeError(proc.stdout[-4500:] + proc.stderr)
        log = (work / "manuscript.log").read_text(errors="replace")
        if "undefined citations" in log or "Citation `" in log:
            raise ValueError("Unresolved citations in the compiled PDF.")
        (PUBLIC / f"{scenario}-manuscript.pdf").write_bytes((work / "manuscript.pdf").read_bytes())
    (PUBLIC / f"{scenario}-manuscript.docx").write_bytes(manuscript_docx(project, metadata, disclosure=disclosure))
    (PUBLIC / f"{scenario}-manuscript.tex").write_bytes(files["manuscript.tex"])
    (PUBLIC / f"{scenario}-references.bib").write_bytes(files["references.bib"])
    (PUBLIC / f"{scenario}-manuscript-source.zip").write_bytes(archive(files))


if __name__ == "__main__":
    for name in sys.argv[1:] or ("rag", "social"):
        render(name)
