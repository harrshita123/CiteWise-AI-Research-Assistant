"""Regenerate the static recording artifacts with CiteWise's normal export services.

Run from this worktree with the backend virtual environment. Requires pdfLaTeX and BibTeX.
This script reads reviewed local fixtures and never starts the backend or calls a provider.
"""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import tempfile

from app.services.orchestra_materials import render_figure
from app.services.orchestra_docx import manuscript_docx
from app.services.orchestra_export import archive, manuscript_files, reference_records, with_claim_citations

PUBLIC = Path(__file__).resolve().parents[1] / "public" / "demo"


def render(scenario, include_figure=False, author_reviewed=False):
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
    name_prefix = scenario
    figures = []
    if include_figure:
        approved = [s for s in project["candidates"] if s["id"] in project["approved"]]
        counts = [
            f"Found: {len(project['candidates'])}", f"Approved: {len(approved)}",
            f"Indexed: {sum(bool(s.get('fullTextStatus') == 'evidence_indexed' or s.get('paperId')) for s in approved)}",
            f"Verified references: {len(verified.intersection(project['approved']))}",
        ]
        figure = render_figure(dict(chart="conceptual", title="Source selection",
            caption="Counts from this prepared project’s saved source records.", concepts="\n".join(counts)))
        png = base64.b64decode(figure["image_png"])
        if not author_reviewed:
            (PUBLIC / f"{scenario}-source-selection.png").write_bytes(png)
        figures = [(figure, png)]
        name_prefix += "-with-figure"
    if author_reviewed:
        disclosure = disclosure.strip() + " The author reviewed and edited the content."
        name_prefix += "-author-reviewed"
    files = manuscript_files(project, metadata, "article", figures=figures, disclosure=disclosure)
    # Keep the general article bibliography in the same order used by native DOCX and Markdown.
    files["manuscript.tex"] = files["manuscript.tex"].replace(b"\\bibliographystyle{plain}", b"\\bibliographystyle{unsrt}")
    with tempfile.TemporaryDirectory(prefix="citewise-recording-tex-") as directory:
        work = Path(directory)
        for name, contents in files.items():
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(contents)
        latex = ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "manuscript.tex"]
        for command in (latex, ["bibtex", "manuscript"], latex, latex):
            proc = subprocess.run(command, cwd=work, capture_output=True, text=True)
            if proc.returncode:
                raise RuntimeError(proc.stdout[-4500:] + proc.stderr)
        log = (work / "manuscript.log").read_text(errors="replace")
        if "undefined citations" in log or "Citation `" in log:
            raise ValueError("Unresolved citations in the compiled PDF.")
        (PUBLIC / f"{name_prefix}-manuscript.pdf").write_bytes((work / "manuscript.pdf").read_bytes())
    (PUBLIC / f"{name_prefix}-manuscript.docx").write_bytes(manuscript_docx(project, metadata, figures=figures, disclosure=disclosure))
    (PUBLIC / f"{name_prefix}-manuscript.tex").write_bytes(files["manuscript.tex"])
    (PUBLIC / f"{name_prefix}-references.bib").write_bytes(files["references.bib"])
    (PUBLIC / f"{name_prefix}-manuscript-source.zip").write_bytes(archive(files))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenarios", nargs="*", default=("rag", "social"))
    parser.add_argument("--author-reviewed", action="store_true")
    args = parser.parse_args()
    for name in args.scenarios:
        if args.author_reviewed:
            render(name, author_reviewed=True)
        render(name, include_figure=True, author_reviewed=args.author_reviewed)
