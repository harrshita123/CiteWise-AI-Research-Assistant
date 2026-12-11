"""Generate escaped LaTeX and BibTeX from existing, approved manuscript data."""
from io import BytesIO
import re
from zipfile import ZIP_DEFLATED, ZipFile

from .manuscript_plan import agreed_edition_record, preprint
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


_GREEK = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho varsigma sigma tau upsilon phi chi psi omega".split()
# Scientific symbols pdfLaTeX cannot typeset from UTF-8 text, as their math-mode equivalents.
_MATH = {**{chr(0x3B1 + index): name for index, name in enumerate(_GREEK) if name not in {"omicron", "varsigma"}},
         **{chr(0x391 + index): name.capitalize() for index, name in enumerate(_GREEK)
            if name.capitalize() in {"Gamma", "Delta", "Theta", "Lambda", "Xi", "Pi", "Sigma", "Upsilon", "Phi", "Psi", "Omega"}},
         "∼": "sim", "≈": "approx", "≃": "simeq", "≤": "leq", "≥": "geq", "≠": "neq", "≪": "ll", "≫": "gg", "∝": "propto",
         "∞": "infty", "⊙": "odot", "⊕": "oplus", "→": "rightarrow", "←": "leftarrow", "↔": "leftrightarrow", "√": "surd",
         "∑": "sum", "∫": "int", "∂": "partial", "∇": "nabla", "∈": "in", "·": "cdot", "×": "times", "÷": "div", "±": "pm",
         "∓": "mp", "′": "prime", "°": "circ", "µ": "mu", "−": "-"}
_SUPERSCRIPTS = dict(zip("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-"))
_SUBSCRIPTS = dict(zip("₀₁₂₃₄₅₆₇₈₉", "0123456789"))
_TEXT_OK = set("–—‘’“”…•€™")
# Typographic hyphens and spaces common in registry metadata (author names such as "Freak‐Poli"), as plain LaTeX.
_TYPOGRAPHY = {"\u2010": "-", "\u2011": "-", "\u2012": "--", "\u2009": "\\,", "\u200a": "\\,", "\u202f": "\\,", "\u2007": "~",
               "\u200b": "", "\u2060": "", "\ufeff": "",
               # Section-path separator CiteWise writes in evidence locators ("Methods › Data analysis").
               "\u203a": "\\textgreater{}", "\u2039": "\\textless{}",
               # Presentation ligatures from PDF text extraction; the letters are the same words.
               "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl"}


def _latex_char(char):
    if char in _ESCAPES:
        return _ESCAPES[char]
    if char in _MATH:
        symbol = _MATH[char]
        return f"$^\\circ$" if char == "°" else f"${symbol}$" if symbol == "-" else f"$\\{symbol}$"
    if char in _TYPOGRAPHY:
        return _TYPOGRAPHY[char]
    if char in _SUPERSCRIPTS:
        return f"\\textsuperscript{{{_SUPERSCRIPTS[char]}}}"
    if char in _SUBSCRIPTS:
        return f"$_{{{_SUBSCRIPTS[char]}}}$"
    code = ord(char)
    if code < 0x250 or char in _TEXT_OK or 0xE000 <= code <= 0xF8FF:
        return char
    # Visible marker instead of a failed compile; the source text is unchanged elsewhere. The brackets are braced:
    # a marker opening a table row would otherwise follow "\\" and be read as its optional spacing argument.
    return f"{{[}}U+{code:04X}{{]}}"


def _cyrillic(char):
    return 0x0400 <= ord(char) <= 0x052F


def escape(value):
    """LaTeX-safe text. Runs of Cyrillic letters (author names, titles) are kept as typed and wrapped in \\cwcyr,
    which a document defines with cyrillic_preamble() only when its source contains them."""
    out, run = [], []
    for char in str(value):
        if ord(char) < 32 and char not in "\n\t":
            continue
        if _cyrillic(char):
            run.append(char)
            continue
        if run:
            out.append("\\cwcyr{" + "".join(run) + "}")
            run = []
        out.append(_latex_char(char))
    if run:
        out.append("\\cwcyr{" + "".join(run) + "}")
    return "".join(out)


def cyrillic_preamble(*sources, main_encoding):
    """Preamble lines that typeset \\cwcyr runs in T2A, keeping the document's own main font encoding.
    Empty when no source uses Cyrillic, so other documents are unchanged."""
    if not any("\\cwcyr{" in (source or "") for source in sources):
        return []
    return [f"\\usepackage[T2A,{main_encoding}]{{fontenc}}",
            "\\DeclareRobustCommand{\\cwcyr}[1]{{\\fontencoding{T2A}\\selectfont #1}}"]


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


def draft_notice(project, unverified_references=()):
    state, count = verification_state(project)
    parts = []
    if state != "complete":
        parts.append(f"final evidence verification is incomplete ({count} statement{'s' if count != 1 else ''} not verified)")
    if unverified_references:
        parts.append("publication metadata is unverified for: " + "; ".join(row["title"][:120] for row in unverified_references))
    return ("DRAFT: " + " and ".join(parts) + ". Review before submission.") if parts else ""


class UnverifiedReferences(WritingProviderError):
    """Cited sources whose publication identity is not verified, named so the author can resolve them."""

    def __init__(self, references):
        super().__init__("unverified_export_reference")
        self.references = references


def reference_records(project, paper_meta, allow_unverified=False):
    """Number the cited sources. Unverified publication metadata stops a final export and is listed; an explicitly
    requested draft keeps the reference, marked as unverified, and the draft notice names it."""
    approved = set(project["approved"])
    sources = {item["id"]: item for item in project["candidates"] if item["id"] in approved}
    records, unverified = {}, []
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
                agreed = {} if identity.get("title") else agreed_edition_record(identity)
                unverified.append({"sourceId": source_id, "paperId": (source or {}).get("paperId"),
                                   "title": identity.get("title") or agreed.get("title") or (source or {}).get("title")
                                   or "Untitled source", "status": identity.get("status") or "not_checked"})
                # Draft only: the approved record's own title and DOI, or the fields every candidate edition agrees
                # on, flagged; nothing is filled in or guessed.
                records[source_id] = (len(records) + 1, {**agreed, "title": unverified[-1]["title"],
                                                         "doi": (source or {}).get("doi"), "unverified": True})
                continue
            records[source_id] = (len(records) + 1, with_registry_metadata(identity, source or {}))
    if unverified and not allow_unverified:
        raise UnverifiedReferences(unverified)
    return records


_DOI = re.compile(r"10\.\d{4,9}/[^\s{}\\%#]+")


def escape_author(value):
    """Escape an author field but keep the braces that protect comma-containing names."""
    return "".join("{" if part == "\ue000" else "}" if part == "\ue001" else part for part in
                   escape(value.replace("{", "\ue000").replace("}", "\ue001")))


def _protected_title(title):
    """Escaped title with acronyms and capitalised mixed-case words braced, so sentence-case styles such as IEEEtran
    print "AI" or "CEBench" as written instead of lowering them."""
    return re.sub(r"(?<![\\{\w])([A-Za-z]*[A-Z][A-Za-z]*[A-Z][A-Za-z0-9]*)", r"{\1}", escape(title))


def bib_entry(number, identity, links="note"):
    """One BibTeX entry from validated metadata only. Journal articles use @article so standard styles print
    the venue; the DOI link goes in ``note`` because ``plain``-family styles ignore ``doi`` and ``url``."""
    from .manuscript_plan import person_names
    # Brace a name that still contains a comma so BibTeX does not split it into extra name parts.
    authors = [f"{{{name}}}" if "," in name else name for name in person_names(identity.get("authors") or [])]
    doi = str(identity.get("doi") or "").strip()
    arxiv = str(identity.get("arxiv_id") or "") if preprint(identity) else ""
    arxiv = arxiv if re.fullmatch(r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?", arxiv) else ""
    link = f"https://doi.org/{doi}" if _DOI.fullmatch(doi) else f"https://arxiv.org/abs/{arxiv}" if arxiv else ""
    venue = identity.get("venue")
    if arxiv and (not venue or str(venue).casefold() == "arxiv"):
        venue = None
        identity = {**identity, "howpublished": f"arXiv preprint arXiv:{arxiv}"}
    fields = {"author": " and ".join(authors), "title": identity["title"],
              "journal" if venue else "howpublished": venue or identity.get("howpublished"), "year": identity.get("year"),
              "doi": doi if _DOI.fullmatch(doi) else ""}
    lines = [f"  {name} = {{{_protected_title(value) if name == 'title' else escape(value)}}}" if name != "author"
             else f"  author = {{{escape_author(value)}}}" for name, value in fields.items() if value]
    notes = ["Publication metadata not yet verified"] if identity.get("unverified") else []
    # links: "note" for plain-family styles (they ignore doi and url), "url" for IEEEtran (prints url, ignores doi),
    # "doi" for splncs04 (prints the doi field itself; a url is added only when there is no DOI).
    if link and not (links == "doi" and lines and any(line.startswith("  doi =") for line in lines)):
        lines.append("  url = {" + link + "}")
        if links == "note":
            notes.append("\\url{" + link + "}")
    if notes:  # BibTeX keeps only one note field
        lines.append("  note = {" + ". ".join(notes) + "}")
    return f"@{'article' if venue else 'misc'}{{ref{number},\n" + ",\n".join(lines) + "\n}"


def with_registry_metadata(identity, source):
    """Fill missing bibliographic fields from the approved source's registry record (Crossref/OpenAlex).

    Only when that record carries the same DOI as the validated identity, so the fields describe the same
    publication. Values that the identity already has are never replaced, and nothing is generated.
    """
    doi = str(identity.get("doi") or "").casefold()
    if not doi or str(source.get("doi") or "").casefold() != doi:
        return identity
    filled = dict(identity)
    if not filled.get("authors") and source.get("authors"):
        filled["authors"] = [name.strip() for name in str(source["authors"]).split(",") if name.strip()][:20]
    if not filled.get("year") and re.match(r"(?:19|20)\d{2}$", str(source.get("date") or "")[:4]):
        filled["year"] = int(str(source["date"])[:4])
    if not filled.get("venue") and source.get("venue"):
        filled["venue"] = str(source["venue"])[:300]
    return filled


def accepted_tables(project):
    """Author-accepted tables with a safe, bounded shape (columns and rows of plain strings)."""
    tables = []
    for table in project.get("tables") or []:
        columns, rows = table.get("columns"), table.get("rows")
        if (not table.get("accepted") or not isinstance(columns, list) or not 2 <= len(columns) <= 8
                or not isinstance(rows, list) or not 1 <= len(rows) <= 40
                or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)):
            continue
        tables.append({"title": str(table.get("title") or "Table")[:200], "caption": str(table.get("caption") or "")[:600],
                       "columns": [str(value)[:120] for value in columns],
                       "rows": [[str(value)[:600] for value in row] for row in rows]})
    return tables


def table_placement(project):
    """Index of the section after which tables are placed: the comparative section, else the last body section."""
    from .manuscript_plan import section_role
    body = [index for index, row in enumerate(project["sections"])
            if section_role(row["title"]) not in {"abstract", "keywords", "references"}]
    comparative = [index for index in body if section_role(project["sections"][index]["title"]) == "comparative"]
    return (comparative or body or [len(project["sections"]) - 1])[-1]


def latex_table(table, two_column):
    width = f"{max(0.08, 0.92 / len(table['columns']) - 0.02):.3f}"
    spec = "".join(f"p{{{width}\\linewidth}}" for _ in table["columns"])
    header = " & ".join("\\textbf{" + escape(value) + "}" for value in table["columns"]) + " \\\\ \\hline"
    body = [" & ".join(escape(value) for value in row) + " \\\\" for row in table["rows"]]
    caption = "\\caption{" + escape(table["title"] + (". " + table["caption"] if table["caption"] else "")) + "}"
    if two_column:  # longtable is not allowed in two-column mode
        return "\n".join(["\\begin{table*}[t]", "\\footnotesize", "\\begin{tabular}{" + spec + "}", "\\hline", header,
                          *body, "\\hline", "\\end{tabular}", caption, "\\end{table*}"])
    return "\n".join(["{\\footnotesize", "\\begin{longtable}{" + spec + "}", caption + " \\\\", "\\hline", header,
                      "\\endfirsthead", "\\hline", header, "\\endhead", *body, "\\hline", "\\end{longtable}}"])


def unverified_records(records):
    return [{"title": identity["title"]} for _, identity in records.values() if identity.get("unverified")]


def manuscript_files(project, paper_meta, venue, figures=(), disclosure="", citation_style="numeric", allow_unverified=False):
    cited = with_claim_citations(project)
    records = reference_records(cited, paper_meta, allow_unverified)
    notice = draft_notice(project, unverified_records(records))
    project = cited
    bib = [bib_entry(number, identity) for number, identity in records.values()]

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
    tex = ["\\documentclass" + docclass, packages, "\\usepackage{graphicx}",
           "" if "{url}" in packages or "hyperref" in packages else "\\usepackage{url}",
           "\\usepackage{longtable,array}" if accepted_tables(project) else "", "\\title{" + title + "}",
           "\\author{}", "\\begin{document}", "\\maketitle"]
    if notice:
        tex.append("\\noindent\\textbf{" + escape(notice) + "}")
    for section in project["sections"]:
        if section["title"].strip().casefold() == "abstract":
            tex.extend(("\\begin{abstract}", text_with_cites(section["body"]), "\\end{abstract}"))
    for section in project["sections"]:
        if section["title"].strip().casefold() == "keywords" and section["body"].strip():
            # Keywords belong under the abstract, not in the numbered section sequence.
            tex.append("\\noindent\\textbf{Keywords:} " + escape(" ".join(section["body"].split())))
    tables, place = accepted_tables(project), table_placement(project)
    for index, section in enumerate(project["sections"]):
        if section["title"].strip().casefold() not in {"abstract", "keywords", "references", "bibliography"}:
            tex.extend(("\\section{" + escape(section["title"]) + "}", text_with_cites(section["body"])))
        if index == place:
            tex.extend(latex_table(table, docclass.startswith("[") and "twocolumn" in docclass) for table in tables)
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
    start = tex.index("\\begin{document}")
    tex[start:start] = cyrillic_preamble(*tex, *bib, main_encoding="T1" if "[T1]{fontenc}" in packages else "OT1")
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


def manuscript_markdown(project, paper_meta, disclosure="", citation_style="numeric", allow_unverified=False):
    """Markdown from the saved project through the same citation, reference and draft rules as the other formats:
    claim-level citations from stored mappings, numbered by first use, unverified publications blocked from a final
    export, and the draft notice when verification or publication details are incomplete."""
    from .manuscript_plan import reference_entry
    cited = with_claim_citations(project)
    records = reference_records(cited, paper_meta, allow_unverified)
    notice = draft_notice(project, unverified_records(records))
    cell = lambda value: str(value).replace("|", "\\|").replace("\n", " ")
    lines = [f"# {project.get('title') or project['topic']}", ""]
    if notice:
        lines += [f"> {notice}", ""]
    tables, place = accepted_tables(cited), table_placement(cited)
    for index, section in enumerate(cited["sections"]):
        if section["title"].strip().casefold() not in {"references", "bibliography"}:
            value = _CITATION.sub(lambda match: "" if citation_style == "none" else f"[{records[match[1]][0]}]", section["body"])
            value = value.replace(" .", ".") if citation_style == "none" else value
            lines += [f"## {section['title']}", "", value.strip(), ""]
        if index == place:
            for number, table in enumerate(tables, 1):
                lines += [f"**Table {number}. {table['title']}**" + (f" {table['caption']}" if table["caption"] else ""), "",
                          "| " + " | ".join(cell(value) for value in table["columns"]) + " |",
                          "| " + " | ".join("---" for _ in table["columns"]) + " |",
                          *("| " + " | ".join(cell(value) for value in row) + " |" for row in table["rows"]), ""]
    if disclosure:
        lines += ["## AI assistance disclosure", "", disclosure.strip(), ""]
    if records:
        lines += ["## References", ""]
        lines += [f"[{number}] " + reference_entry(identity) + (" (publication metadata not yet verified)" if identity.get("unverified") else "")
                  for number, identity in records.values()]
    return ("\n".join(lines).strip() + "\n").encode()
