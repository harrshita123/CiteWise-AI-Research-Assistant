"""Generate escaped LaTeX and BibTeX from existing, approved manuscript data."""
from io import BytesIO
import re
from zipfile import ZIP_DEFLATED, ZipFile

from .orchestra_materials import TEMPLATES
from .studio_writing import WritingProviderError

_ESCAPES = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$", "&": r"\&",
            "#": r"\#", "%": r"\%", "_": r"\_", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
_CITATION = re.compile(r"\[@source-([^\]\n]{1,256})\]")
_VENUES = {"article": ("article", "", "plain"),
           "cvpr2025": ("[10pt,twocolumn,letterpaper]{article}",
                        "\\usepackage{cvpr}\n\\input{preamble}\n\\definecolor{cvprblue}{rgb}{0.21,0.49,0.74}\n"
                        "\\usepackage[pagebackref,breaklinks,colorlinks,allcolors=cvprblue]{hyperref}\n",
                        "ieeenat_fullname"),
           "iclr2025": ("article", "\\usepackage{iclr2025_conference,times}\n\\input{math_commands.tex}\n"
                        "\\usepackage{hyperref}\n\\usepackage{url}\n", "iclr2025_conference")}


def escape(value):
    return "".join(_ESCAPES.get(char, char) for char in str(value) if ord(char) >= 32 or char in "\n\t")


CITING_STATUSES = {"Supported", "Partially supported", "Not checked"}


def with_claim_citations(project):
    """Return a copy whose section text carries citation markers derived from stored claim mappings.

    The editor keeps manuscript text clean; mappings live in ``project["claims"]``. Legacy
    inline markers are kept as they are.
    """
    approved = set(project.get("approved", []))
    sections = []
    for section in project.get("sections", []):
        body = section.get("body", "")
        for claim in project.get("claims", []):
            if (not section.get("id") or claim.get("sectionId") != section.get("id") or claim.get("status") not in CITING_STATUSES
                    or claim.get("sourceId") not in approved or not claim.get("text")):
                continue
            start = body.find(claim["text"])
            if start < 0:
                continue
            end = start + len(claim["text"])
            marker = f" [@source-{claim['sourceId']}]"
            insert_at = end - 1 if body[end - 1:end] in {".", "!", "?"} else end
            if marker not in body[insert_at:insert_at + len(marker) + 2]:
                body = body[:insert_at] + marker + body[insert_at:]
        sections.append({**section, "body": body})
    return {**project, "sections": sections}


def verification_state(project):
    """Count generated statements that have not passed final verification."""
    bodies = {row.get("id"): row.get("body", "") for row in project.get("sections", [])}
    unresolved = [row for row in project.get("claims", []) if row.get("text") and row["text"] in bodies.get(row.get("sectionId"), "")
                  and row.get("status") in {"Not checked", "Unsupported", "Conflicting"}]
    recorded = (project.get("verification") or {}).get("status")
    return ("incomplete" if unresolved or recorded == "incomplete" else "complete"), len(unresolved)


def draft_notice(project):
    state, count = verification_state(project)
    if state == "complete":
        return ""
    return (f"DRAFT — final evidence verification is incomplete ({count} statement{'s' if count != 1 else ''} "
            "not verified). Review before submission.")


def reference_records(project, paper_meta):
    approved = set(project["approved"])
    sources = {item["id"]: item for item in project["candidates"] if item["id"] in approved}
    records = {}
    for section in project["sections"]:
        if section["title"].strip().casefold() in {"references", "bibliography"}:
            continue
        for match in _CITATION.finditer(section["body"]):
            source_id = match[1]
            if source_id in records:
                continue
            source = sources.get(source_id)
            identity = paper_meta.get((source or {}).get("paperId"), {}).get("publication_identity") or {}
            verified = identity.get("status") in {"verified_published", "verified_preprint", "corroborated_metadata"}
            verified_fulltext = identity.get("status") == "verified_fulltext" and identity.get("doi")
            if not identity.get("title") or not (verified or verified_fulltext):
                raise WritingProviderError("unverified_export_reference")
            records[source_id] = (len(records) + 1, identity)
    return records


def manuscript_files(project, paper_meta, venue, figures=(), disclosure="", citation_style="numeric"):
    notice = draft_notice(project)
    project = with_claim_citations(project)
    records = reference_records(project, paper_meta)
    bib = []
    for number, identity in records.values():
        authors = identity.get("authors") or []
        fields = {"title": identity["title"], "author": " and ".join(authors) if isinstance(authors, list) else "",
                  "year": identity.get("year"), "howpublished": identity.get("venue"), "doi": identity.get("doi")}
        bib.append(f"@misc{{ref{number},\n" + ",\n".join(
            f"  {name} = {{{escape(value)}}}" for name, value in fields.items() if value) + "\n}")

    def text_with_cites(body):
        parts, cursor = [], 0
        for match in _CITATION.finditer(body):
            number, _ = records[match[1]]
            parts.extend((escape(body[cursor:match.start()].rstrip(" ") if citation_style == "none" else body[cursor:match.start()]),
                          "" if citation_style == "none" else f"\\cite{{ref{number}}}"))
            cursor = match.end()
        return "".join(parts) + escape(body[cursor:])

    docclass, packages, bibstyle = _VENUES[venue]
    docclass = docclass if docclass.startswith("[") else "{" + docclass + "}"
    title = escape(project.get("title") or project["topic"])
    tex = ["\\documentclass" + docclass, packages, "\\usepackage{graphicx}", "\\title{" + title + "}",
           "\\author{}", "\\begin{document}", "\\maketitle"]
    if notice:
        tex.append("\\noindent\\textbf{" + escape(notice) + "}")
    for section in project["sections"]:
        if section["title"].strip().casefold() == "abstract":
            tex.extend(("\\begin{abstract}", text_with_cites(section["body"]), "\\end{abstract}"))
    for section in project["sections"]:
        if section["title"].strip().casefold() in {"abstract", "references", "bibliography"}:
            continue
        tex.extend(("\\section{" + escape(section["title"]) + "}", text_with_cites(section["body"])))
    files = {}
    for index, (figure, content) in enumerate(figures, 1):
        name = f"figures/figure-{index}.png"
        files[name] = content
        caption = figure["caption"] or figure["title"]
        tex.extend(("\\begin{figure}[htbp]", "\\centering", "\\includegraphics[width=\\linewidth]{" + name + "}",
                    "\\caption{" + escape(caption) + "}", "\\end{figure}"))
    if disclosure:
        tex.extend(("\\section*{AI assistance disclosure}", escape(disclosure)))
    if bib:
        if citation_style == "none":
            tex.append("\\nocite{*}")
        tex.extend(("\\bibliographystyle{" + bibstyle + "}", "\\bibliography{references}"))
    tex.append("\\end{document}")
    files["manuscript.tex"] = "\n\n".join(tex).encode()
    files["references.bib"] = "\n\n".join(bib).encode()
    if venue != "article":
        allow = {"cvpr.sty", "ieeenat_fullname.bst", "preamble.tex",
                 "iclr2025_conference.sty", "iclr2025_conference.bst", "math_commands.tex", "guidelines.md"}
        for file in (TEMPLATES / venue).iterdir():
            if file.name in allow:
                files[file.name] = file.read_bytes()
        files["LICENSE-PaperOrchestra"] = (TEMPLATES.parent / "LICENSE").read_bytes()
        files["NOTICE-PaperOrchestra"] = (TEMPLATES.parent / "NOTICE").read_bytes()
        files["UPSTREAM"] = (TEMPLATES.parent / "UPSTREAM").read_bytes()
    return files


def archive(files):
    target = BytesIO()
    with ZipFile(target, "w", ZIP_DEFLATED) as package:
        for name, content in files.items():
            package.writestr(name, content)
    return target.getvalue()
