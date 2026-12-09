"""Publication template registry, canonical manuscript and deterministic LaTeX rendering for IEEE and Springer LNCS.

Formatting never calls a model and never rewrites manuscript text: every template renders the same canonical
manuscript (title, authors, abstract, keywords, sections, tables, figures, citations, references, disclosures) built
from the saved project, so switching templates changes only layout. The official class files are vendored unmodified
(see app/vendor/publication_templates/NOTICE.md).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .manuscript_plan import section_role
from .orchestra_export import (_CITATION, accepted_tables, bib_entry, cyrillic_preamble, draft_notice, escape, escape_author, reference_records,
                               table_placement, unverified_records, with_claim_citations)

VENDOR = Path(__file__).resolve().parents[1] / "vendor" / "publication_templates"
RENDERER_VERSION = "publication-render-v4"

PROFILES = {
    "article": {
        "id": "article", "name": "General Article", "publisher": "CiteWise", "publication_type": "General article",
        "version": "LaTeX article class", "source_url": "", "document_class": "article", "columns": 1,
        "page_size": "US Letter (LaTeX default)", "citation_style": "Numeric", "bibliography_style": "plain",
        "formats": ["pdf", "latex", "archive", "bibtex", "markdown", "docx"], "required": ["title", "abstract"],
        "recommended": [], "author_fields": ["name"], "renderer": "orchestra",
        "figure_rules": "Figures at text width; captions below.", "table_rules": "Long tables may break across pages.",
    },
    "ieee_conference": {
        "id": "ieee_conference", "name": "IEEE Conference", "publisher": "IEEE", "publication_type": "Conference proceedings paper",
        "version": "IEEEtran V1.8b (2015/08/26) with IEEEtran.bst 1.14", "source_url": "https://template-selector.ieee.org/",
        "secondary_url": "https://www.overleaf.com/org/ieee", "document_class": "\\documentclass[conference]{IEEEtran}",
        "columns": 2, "page_size": "US Letter, two-column body set by IEEEtran", "page_points": (612.0, 792.0),
        "citation_style": "Numbered, in order of first citation", "bibliography_style": "IEEEtran",
        "formats": ["pdf", "latex", "archive", "bibtex", "markdown"], "required": ["title", "authors", "abstract"],
        "recommended": ["keywords"], "author_fields": ["name", "department", "organization", "city", "country", "email", "orcid"],
        "files": ["IEEEtran.cls", "IEEEtran.bst"], "renderer": "ieee", "bib_links": "url",
        "figure_rules": "Column-width figures, or full width across both columns; captions below figures.",
        "table_rules": "Captions above tables; wide tables span both columns.",
        "keyword_label": "Index Terms",
    },
    "springer_lncs": {
        "id": "springer_lncs", "name": "Springer LNCS", "publisher": "Springer", "publication_type": "Lecture Notes in Computer Science proceedings paper",
        "version": "llncs v2.26 (2025/02/25) with splncs04.bst", "source_url": "https://www.springer.com/gp/computer-science/lncs/conference-proceedings-guidelines",
        "document_class": "\\documentclass[runningheads]{llncs}", "columns": 1,
        "page_size": "Single column; LNCS text block set by llncs.cls", "citation_style": "Numbered (splncs04)",
        "bibliography_style": "splncs04", "formats": ["pdf", "latex", "archive", "bibtex", "markdown"],
        "required": ["title", "authors", "abstract", "keywords", "disclosure_of_interests"], "recommended": [],
        "author_fields": ["name", "department", "organization", "city", "country", "email", "orcid"],
        # llncs.cls loads aliascnt, which the pinned TeX image does not contain; it is vendored (LPPL 1.3c).
        "files": ["llncs.cls", "splncs04.bst", "aliascnt.sty"], "renderer": "lncs", "bib_links": "doi",
        "figure_rules": "Figures at text width; captions below figures.", "table_rules": "Captions above tables.",
        "keyword_label": "Keywords",
    },
    "cvpr2025": {
        "id": "cvpr2025", "name": "CVPR 2025", "publisher": "CVF", "publication_type": "Conference paper (PaperOrchestra template)",
        "version": "CVPR 2025 author kit (vendored with PaperOrchestra)", "source_url": "", "document_class": "article + cvpr.sty",
        "columns": 2, "page_size": "US Letter", "citation_style": "Numeric", "bibliography_style": "ieeenat_fullname",
        "formats": ["pdf", "latex", "archive", "bibtex", "markdown"], "required": ["title", "abstract"], "recommended": [],
        "author_fields": ["name"], "renderer": "orchestra", "figure_rules": "", "table_rules": "",
    },
    "iclr2025": {
        "id": "iclr2025", "name": "ICLR 2025", "publisher": "ICLR", "publication_type": "Conference paper (PaperOrchestra template)",
        "version": "ICLR 2025 style (vendored with PaperOrchestra)", "source_url": "", "document_class": "article + iclr2025_conference.sty",
        "columns": 1, "page_size": "US Letter", "citation_style": "Author-year", "bibliography_style": "iclr2025_conference",
        "formats": ["pdf", "latex", "archive", "bibtex", "markdown"], "required": ["title", "abstract"], "recommended": [],
        "author_fields": ["name"], "renderer": "orchestra", "figure_rules": "", "table_rules": "",
    },
}
TEMPLATE_IDS = tuple(PROFILES)
_ORCID = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def public_profiles():
    return [{key: value for key, value in row.items() if key not in {"renderer", "files", "bib_links", "page_points"}}
            for row in PROFILES.values()]


# ---------------------------------------------------------------- canonical manuscript

def clean_authors(rows) -> list[dict]:
    """Only what the author entered, trimmed and bounded; nothing is guessed or filled in."""
    authors = []
    for row in rows or []:
        if not isinstance(row, dict) or not str(row.get("name") or "").strip():
            continue
        author = {key: " ".join(str(row.get(key) or "").split())[:200] for key in
                  ("name", "department", "organization", "city", "country", "email", "orcid")}
        author["corresponding"] = bool(row.get("corresponding"))
        authors.append(author)
    return authors[:20]


def _keywords(text: str) -> list[str]:
    parts = re.split(r"[;\n]|,(?![^()]*\))", text or "")
    return [" ".join(part.split()).strip(" .") for part in parts if part.strip(" .")][:12]


def canonical(project: dict, paper_meta: dict, citation_style="numeric", allow_unverified=False) -> dict:
    """The single manuscript representation every template renders. Citation markers come from stored claim mappings."""
    cited = with_claim_citations(project)
    records = reference_records(cited, paper_meta, allow_unverified)
    publication = project.get("publication") or {}
    abstract, keywords, sections, acknowledgements = "", [], [], ""
    for row in cited.get("sections", []):
        role = section_role(row.get("title", ""))
        title = row.get("title", "").strip()
        if role == "abstract":
            abstract = row.get("body", "")
        elif role == "keywords":
            keywords = _keywords(row.get("body", ""))
        elif role == "references" or title.casefold() in {"references", "bibliography"}:
            continue
        elif re.fullmatch(r"acknowledg(e)?ments?", title.casefold()):
            acknowledgements = row.get("body", "")
        elif row.get("body", "").strip():
            sections.append({"id": row["id"], "title": title, "body": row["body"]})
    return {
        "title": project.get("title") or project.get("topic") or "", "authors": clean_authors(publication.get("authors")),
        "abstract": abstract, "keywords": keywords, "sections": sections, "tables": accepted_tables(cited),
        "acknowledgements": str(publication.get("acknowledgements") or acknowledgements or "").strip()[:3000],
        "disclosure_of_interests": str(publication.get("disclosure_of_interests") or "").strip()[:1500],
        "running_title": " ".join(str(publication.get("running_title") or "").split())[:80],
        "records": records, "notice": draft_notice(project, unverified_records(records)), "citation_style": citation_style,
        "table_after": _table_anchor(cited, sections),
    }


def _table_anchor(project, body):
    index = table_placement(project)
    anchor = project["sections"][index]["id"] if 0 <= index < len(project["sections"]) else None
    return anchor if any(row["id"] == anchor for row in body) else (body[-1]["id"] if body else None)


def manuscript_revision(project: dict, version: int | None) -> dict:
    """Identifies exactly which saved manuscript an artifact was rendered from."""
    relevant = {key: project.get(key) for key in ("title", "topic", "sections", "claims", "approved", "tables")}
    relevant["publication"] = {key: value for key, value in (project.get("publication") or {}).items() if key != "template"}
    digest = hashlib.sha256(json.dumps(relevant, sort_keys=True, default=str).encode()).hexdigest()
    return {"version": version, "fingerprint": digest}


# ---------------------------------------------------------------- LaTeX

def _cites(body: str, records: dict, style: str) -> str:
    parts, cursor = [], 0
    for match in _CITATION.finditer(body):
        number, _ = records[match[1]]
        before = body[cursor:match.start()]
        parts.extend((escape(before.rstrip(" ") if style == "none" else before), "" if style == "none" else f"~\\cite{{ref{number}}}"))
        cursor = match.end()
    text = "".join(parts) + escape(body[cursor:])
    return re.sub(r" +~\\cite", "~\\\\cite", text)


_MATH_COMMANDS = {"frac", "dfrac", "sqrt", "sum", "prod", "int", "lim", "log", "ln", "exp", "sin", "cos", "tan", "min", "max",
                  "leq", "geq", "neq", "approx", "sim", "propto", "times", "cdot", "pm", "mp", "infty", "partial", "nabla",
                  "mathrm", "mathbf", "mathit", "mathcal", "hat", "bar", "tilde", "vec", "left", "right", "quad", "qquad",
                  "in", "notin", "subset", "cup", "cap", "forall", "exists", "to", "rightarrow", "leftarrow", "ldots", "cdots",
                  "alpha", "beta", "gamma", "delta", "epsilon", "varepsilon", "zeta", "eta", "theta", "lambda", "mu", "nu", "xi",
                  "pi", "rho", "sigma", "tau", "phi", "varphi", "chi", "psi", "omega", "Gamma", "Delta", "Theta", "Lambda",
                  "Sigma", "Phi", "Psi", "Omega", "lvert", "rvert", "langle", "rangle", "operatorname"}
_MATH_CHARS = re.compile(r"[A-Za-z0-9\s+\-*/=<>^_(){}\[\],.|!'&;:\\]+")
_EQUATION = re.compile(r"^\$\$(.+?)\$\$$", re.S)


def safe_math(expression: str) -> str | None:
    """A display equation the author wrote, if it uses only whitelisted math commands and characters; else None.

    Nothing outside the whitelist reaches LaTeX (no file access, definitions or catcode changes)."""
    expression = expression.strip()
    if not expression or len(expression) > 600 or not _MATH_CHARS.fullmatch(expression):
        return None
    for command in re.findall(r"\\([A-Za-z]+|.)", expression):
        if command not in _MATH_COMMANDS and command not in {"\\", ",", ";", " ", "{", "}", "|"}:
            return None
    depth = 0
    for char in expression.replace("\\{", "").replace("\\}", ""):
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth < 0:
            return None
    return expression if depth == 0 else None


def _paragraph(part: str, records: dict, style: str) -> str:
    match = _EQUATION.match(part)
    if match and (expression := safe_math(match[1])) is not None:
        if "\\\\" in expression:  # multi-line: aligned rows
            return "\\begin{align}\n" + expression + "\n\\end{align}"
        expression = expression.replace("&", "")
        if len(expression) > 60:
            # Shrunk only when wider than the column; nothing is cut or rewritten.
            return ("\\begin{equation}\n\\resizebox{\\ifdim\\width>\\linewidth\\linewidth\\else\\width\\fi}{!}{$\\displaystyle "
                    + expression + "$}\n\\end{equation}")
        return "\\begin{equation}\n" + expression + "\n\\end{equation}"
    return _cites(part, records, style)


def _paragraphs(body: str, records: dict, style: str) -> str:
    return "\n\n".join(_paragraph(part.strip(), records, style) for part in re.split(r"\n\s*\n", body) if part.strip())


def _long_table(table: dict, width: str) -> str:
    """A table that may break across pages (single-column layouts only); the caption stays above it."""
    columns = len(table["columns"])
    each = f"{max(0.08, 0.96 / columns - 0.02):.3f}"
    spec = "".join(f"p{{{each}{width}}}" for _ in table["columns"])
    header = " & ".join("\\textbf{" + escape(value) + "}" for value in table["columns"]) + " \\\\ \\hline"
    rows = [" & ".join(escape(value) for value in row) + " \\\\" for row in table["rows"]]
    caption = "\\caption{" + escape(table["title"] + (". " + table["caption"] if table["caption"] else "")) + "}"
    return "\n".join(["{\\footnotesize", "\\begin{longtable}{" + spec + "}", caption + " \\\\", "\\hline", header, "\\endfirsthead",
                      "\\hline", header, "\\endhead", *rows, "\\hline", "\\end{longtable}}"])


# Rough footnotesize capacity: characters per line across the full measure and lines that fit in one float.
_TABLE_CAPACITY = {"lncs": (85, 40), "ieee_column": (60, 58), "ieee_wide": (125, 58)}


def _row_lines(row: list[str], columns: int, characters: int) -> int:
    per_column = max(4, int(characters * max(0.08, 0.96 / columns - 0.02)))
    return max([1, *(-(-len(cell) // per_column) for cell in row)])


def _table_lines(table: dict, layout: str) -> int:
    characters, _ = _TABLE_CAPACITY[layout]
    columns = len(table["columns"])
    return sum(_row_lines(row, columns, characters) for row in [table["columns"], *table["rows"]]) + 2


def _long(table: dict) -> bool:
    return (len(table["rows"]) > 12 or sum(len(cell) for row in table["rows"] for cell in row) > 2400
            or _table_lines(table, "lncs") > _TABLE_CAPACITY["lncs"][1])


def _table_parts(table: dict, layout: str) -> list[dict]:
    """Consecutive row groups that each fit in one float; every row is kept, in order."""
    characters, limit = _TABLE_CAPACITY[layout]
    columns = len(table["columns"])
    header = _row_lines(table["columns"], columns, characters) + 2
    parts, current, used = [], [], header
    for row in table["rows"]:
        lines = _row_lines(row, columns, characters)
        if current and used + lines > limit:
            parts.append(current)
            current, used = [], header
        current.append(row)
        used += lines
    parts.append(current)
    return [{**table, "rows": rows} for rows in parts]


def _split_table(table: dict, wide: bool, width: str) -> list[str]:
    """IEEE has no page-breaking tables in two columns: a tall table continues in further numbered-alike floats."""
    parts = _table_parts(table, "ieee_wide" if wide else "ieee_column")
    blocks = [_table(parts[0], wide, width)]
    for part in parts[1:]:
        blocks += ["\\addtocounter{table}{-1}", _table({**part, "title": table["title"] + " (continued)", "caption": ""}, wide, width)]
    return blocks


def _table(table: dict, wide: bool, width: str) -> str:
    columns = len(table["columns"])
    each = f"{max(0.08, 0.96 / columns - 0.02):.3f}"
    spec = "".join(f"p{{{each}{width}}}" for _ in table["columns"])
    header = " & ".join("\\textbf{" + escape(value) + "}" for value in table["columns"]) + " \\\\ \\hline"
    rows = [" & ".join(escape(value) for value in row) + " \\\\" for row in table["rows"]]
    caption = "\\caption{" + escape(table["title"] + (". " + table["caption"] if table["caption"] else "")) + "}"
    environment = "table*" if wide else "table"
    # Captions above tables (IEEE and Springer guidance).
    return "\n".join([f"\\begin{{{environment}}}[!t]", "\\centering", caption, "\\footnotesize",
                      "\\begin{tabular}{" + spec + "}", "\\hline", header, *rows, "\\hline", "\\end{tabular}",
                      f"\\end{{{environment}}}"])


def _figure(index: int, figure: dict, wide: bool, width: str) -> tuple[str, str]:
    name = f"figures/figure-{index}.png"
    caption = escape(figure.get("caption") or figure.get("title") or f"Figure {index}")
    environment = "figure*" if wide else "figure"
    return name, "\n".join([f"\\begin{{{environment}}}[!t]", "\\centering", f"\\includegraphics[width={width},height=0.75\\textheight,keepaspectratio]{{{name}}}",
                            "\\caption{" + caption + "}", f"\\label{{fig:{index}}}", f"\\end{{{environment}}}"])


def running_title(doc: dict) -> str:
    """The author's running title, else the title cut at a word boundary (a shortening, never new wording)."""
    if doc.get("running_title"):
        return doc["running_title"]
    title = " ".join(doc["title"].split())
    if len(title) <= 60:
        return title
    return title[:60].rsplit(" ", 1)[0].rstrip(",:;") + "..."


def _ieee_authors(authors: list[dict]) -> str:
    blocks = []
    for author in authors:
        lines = [f"\\textit{{{escape(author[key])}}}" for key in ("department", "organization") if author[key]]
        place = ", ".join(escape(author[key]) for key in ("city", "country") if author[key])
        if place:
            lines.append(place)
        if author["email"] and _EMAIL.fullmatch(author["email"]):
            lines.append(escape(author["email"]))
        if author["orcid"] and _ORCID.fullmatch(author["orcid"]):
            lines.append("ORCID: " + author["orcid"])
        block = "\\IEEEauthorblockN{" + escape(author["name"]) + ("$^{*}$" if author["corresponding"] else "") + "}"
        if lines:
            block += "\n\\IEEEauthorblockA{" + " \\\\\n".join(lines) + "}"
        blocks.append(block)
    return "\\author{" + "\n\\and\n".join(blocks) + "}" if blocks else "\\author{}"


def _lncs_authors(authors: list[dict]) -> list[str]:
    if not authors:
        return ["\\author{}", "\\institute{}"]
    institutes, names = [], []
    for author in authors:
        key = tuple(author[field] for field in ("department", "organization", "city", "country"))
        if any(key) and key not in institutes:
            institutes.append(key)
        mark = f"\\inst{{{institutes.index(key) + 1}}}" if any(key) else ""
        orcid = f"\\orcidID{{{author['orcid']}}}" if author["orcid"] and _ORCID.fullmatch(author["orcid"]) else ""
        names.append(escape(author["name"]) + mark + orcid)
    lines = []
    for key in institutes:
        emails = [author["email"] for author in authors if tuple(author[f] for f in ("department", "organization", "city", "country")) == key
                  and author["email"] and _EMAIL.fullmatch(author["email"])]
        text = ", ".join(escape(value) for value in key if value)
        if emails:
            text += "\\\\\n\\email{" + ", ".join(escape(value) for value in emails) + "}"
        lines.append(text)
    first = authors[0]["name"].split()
    running = (f"{first[0][0]}. {' '.join(first[1:])}" if len(first) > 1 else authors[0]["name"]) + (" et al." if len(authors) > 2 else
              f" and {authors[1]['name']}" if len(authors) == 2 else "")
    return ["\\author{" + " \\and ".join(names) + "}", "\\authorrunning{" + escape(running) + "}",
            "\\institute{" + " \\and\n".join(lines) + "}"]


def render_latex(project: dict, paper_meta: dict, template_id: str, figures=(), disclosure="", citation_style="numeric",
                 allow_unverified=False, revision: dict | None = None) -> tuple[dict, dict]:
    """LaTeX source files for an IEEE or LNCS profile, and the canonical manuscript they were rendered from."""
    profile = PROFILES[template_id]
    if profile["renderer"] not in {"ieee", "lncs"}:
        raise ValueError("render_latex handles the IEEE and LNCS profiles only")
    doc = canonical(project, paper_meta, citation_style, allow_unverified)
    records, style, ieee = doc["records"], citation_style, profile["renderer"] == "ieee"
    width = "\\columnwidth" if ieee else "\\linewidth"
    tex = [f"% Generated by CiteWise ({RENDERER_VERSION}) from manuscript revision "
           f"{(revision or {}).get('version')} {((revision or {}).get('fingerprint') or '')[:16]}",
           f"% Template: {profile['name']}, {profile['version']}. Not a publisher certification.",
           profile["document_class"]]
    if ieee:
        tex += ["\\usepackage{cite}", "\\usepackage{amsmath,amssymb,amsfonts}", "\\usepackage{graphicx}", "\\usepackage{textcomp}",
                "\\usepackage{array}", "\\usepackage{url}", "\\begin{document}", "\\title{" + escape(doc["title"]) + "}",
                _ieee_authors(doc["authors"]), "\\maketitle"]
    else:
        tex += ["\\usepackage[T1]{fontenc}", "\\usepackage{graphicx}", "\\usepackage{amsmath,amssymb}", "\\usepackage{array}",
                "\\usepackage{longtable}" if any(_long(table) for table in doc["tables"]) else "",
                "\\usepackage{url}", "\\begin{document}", "\\title{" + escape(doc["title"]) + "}",
                "\\titlerunning{" + escape(running_title(doc)) + "}", *_lncs_authors(doc["authors"]), "\\maketitle"]
    if doc["notice"]:
        tex.append("\\noindent\\textbf{" + escape(doc["notice"]) + "}")
    keywords = (" \\and " if not ieee else ", ").join(escape(value) for value in doc["keywords"])
    if ieee:
        if doc["abstract"]:
            tex += ["\\begin{abstract}", _paragraphs(doc["abstract"], records, style), "\\end{abstract}"]
        if keywords:
            tex += ["\\begin{IEEEkeywords}", keywords, "\\end{IEEEkeywords}"]
    else:
        if doc["abstract"] or keywords:
            tex += ["\\begin{abstract}", _paragraphs(doc["abstract"], records, style) if doc["abstract"] else "",
                    "\\keywords{" + keywords + "}" if keywords else "", "\\end{abstract}"]
    files = {}
    for section in doc["sections"]:
        tex.append("\\section{" + escape(section["title"]) + "}")
        tables = doc["tables"] if section["id"] == doc["table_after"] else []
        wide = [table for table in tables if ieee and len(table["columns"]) > 3]
        tex += [block for table in wide for block in _split_table(table, True, "\\textwidth")]  # next page top
        tex.append(_paragraphs(section["body"], records, style))
        for table in tables:
            if table in wide:
                continue
            if ieee:
                tex += _split_table(table, False, width)
            else:
                tex.append(_long_table(table, "\\linewidth") if _long(table) else _table(table, False, width))
    for index, (figure, content) in enumerate(figures, 1):
        wide = ieee and figure.get("span") == "full"
        name, block = _figure(index, figure, wide, "\\textwidth" if wide else width)
        files[name] = content
        tex.append(block)
    if ieee:
        if doc["acknowledgements"]:
            tex += ["\\section*{Acknowledgment}", escape(doc["acknowledgements"])]
        if disclosure:
            tex += ["\\section*{AI Assistance Disclosure}", escape(disclosure)]
        if doc["disclosure_of_interests"]:
            tex += ["\\section*{Disclosure of Interests}", escape(doc["disclosure_of_interests"])]
    else:
        credits = []
        if doc["acknowledgements"]:
            credits += ["\\subsubsection{\\ackname}", escape(doc["acknowledgements"])]
        if disclosure:
            credits += ["\\subsubsection{AI assistance disclosure}", escape(disclosure)]
        if doc["disclosure_of_interests"]:
            credits += ["\\subsubsection{\\discintname}", escape(doc["disclosure_of_interests"])]
        if credits:
            tex += ["\\begin{credits}", *credits, "\\end{credits}"]
    bib = [bib_entry(number, identity, profile["bib_links"]) for number, identity in records.values()]
    if bib:
        if style == "none":
            tex.append("\\nocite{*}")
        tex += ["\\bibliographystyle{" + profile["bibliography_style"] + "}", "\\bibliography{references}"]
    tex.append("\\end{document}")
    start = tex.index("\\begin{document}")
    tex[start:start] = cyrillic_preamble(*tex, *bib, main_encoding="OT1" if ieee else "T1")
    files["manuscript.tex"] = "\n\n".join(tex).encode()
    files["references.bib"] = "\n\n".join(bib).encode()
    folder = VENDOR / template_id
    for name in profile["files"]:
        files[name] = (folder / name).read_bytes()
    files["TEMPLATE-NOTICE.md"] = (VENDOR / "NOTICE.md").read_bytes()
    files["BUILD.md"] = ("# Building this manuscript\n\nRun, in this folder:\n\n    pdflatex manuscript.tex\n    bibtex manuscript\n"
                         "    pdflatex manuscript.tex\n    pdflatex manuscript.tex\n\n"
                         f"Template: {profile['name']} ({profile['version']}). Official source: {profile['source_url']}\n"
                         f"Manuscript revision: {(revision or {}).get('version')} ({((revision or {}).get('fingerprint') or '')[:16]}).\n"
                         "CiteWise does not certify compliance with publisher requirements; check the venue's current call for papers.\n").encode()
    return files, doc


# ---------------------------------------------------------------- validation

_UNDEFINED_CITE = re.compile(r"Citation `([^']+)' on page \d+ undefined")
_UNDEFINED_REF = re.compile(r"Reference `([^']+)' on page \d+ undefined")
_OVERFULL = re.compile(r"Overfull \\hbox \(([\d.]+)pt too wide\)")


def structural_checks(doc: dict, profile: dict, final: bool) -> list[dict]:
    """Checks that do not need the compiled PDF. Required fields block a final document; recommended ones advise."""
    issues = []
    present = {"title": bool(doc["title"].strip()), "authors": bool(doc["authors"]), "abstract": bool(doc["abstract"].strip()),
               "keywords": bool(doc["keywords"]), "disclosure_of_interests": bool(doc["disclosure_of_interests"])}
    labels = {"title": "Title", "authors": "Author information", "abstract": "Abstract",
              "keywords": profile.get("keyword_label", "Keywords"), "disclosure_of_interests": "Disclosure of interests statement"}
    for field in profile["required"]:
        if not present.get(field, True):
            issues.append({"code": f"missing_{field}", "severity": "blocking" if final else "advisory",
                           "message": f"{labels[field]} is required by the {profile['name']} profile."})
    for field in profile.get("recommended", []):
        if not present.get(field, True):
            issues.append({"code": f"missing_{field}", "severity": "advisory", "message": f"{labels[field]} is recommended."})
    if profile["renderer"] == "lncs" and not doc.get("running_title") and len(doc["title"]) > 60:
        issues.append({"code": "running_title", "severity": "advisory",
                       "message": "The title is long, so the running head uses a shortened title. Enter a running title to choose it."})
    if not doc["sections"]:
        issues.append({"code": "no_sections", "severity": "blocking", "message": "The manuscript has no body sections."})
    for author in doc["authors"]:
        if author["email"] and not _EMAIL.fullmatch(author["email"]):
            issues.append({"code": "invalid_email", "severity": "blocking", "message": f"Email for {author['name']} is not valid."})
        if author["orcid"] and not _ORCID.fullmatch(author["orcid"]):
            issues.append({"code": "invalid_orcid", "severity": "blocking", "message": f"ORCID for {author['name']} must look like 0000-0000-0000-0000."})
    if doc["notice"]:
        issues.append({"code": "draft_notice", "severity": "blocking" if final else "advisory", "message": doc["notice"]})
    return issues


def log_checks(log: str) -> list[dict]:
    issues = []
    for name in sorted(set(_UNDEFINED_CITE.findall(log))):
        issues.append({"code": "undefined_citation", "severity": "blocking", "message": f"Citation {name} is undefined."})
    for name in sorted(set(_UNDEFINED_REF.findall(log))):
        issues.append({"code": "broken_cross_reference", "severity": "blocking", "message": f"Cross-reference {name} is undefined."})
    if "Float too large for page" in log:
        issues.append({"code": "float_too_large", "severity": "blocking", "message": "A figure or table is too large for the page."})
    if re.search(r"File `[^']+' not found|Unable to load picture", log):
        issues.append({"code": "missing_image", "severity": "blocking", "message": "An image file is missing."})
    widths = [float(value) for value in _OVERFULL.findall(log)]
    serious = [value for value in widths if value > 10]
    if serious:
        issues.append({"code": "text_overflow", "severity": "advisory",
                       "message": f"{len(serious)} line(s) extend beyond the margin (largest {max(serious):.1f} pt)."})
    if "I found no \\bibdata command" in log or "There were undefined references" in log and not _UNDEFINED_CITE.search(log):
        issues.append({"code": "bibliography", "severity": "advisory", "message": "LaTeX reported unresolved references."})
    return issues


_CAPTION = re.compile(r"(?:TABLE|Table|Fig\.|Figure)\s+[0-9IVXLC]+[.:]?\s")


def pdf_checks(pdf: bytes, profile: dict, page_limit: int | None = None) -> tuple[dict, list[dict]]:
    """Measure the compiled PDF: page count, page size and the detected column layout of body pages."""
    import pymupdf
    issues = []
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        pages = document.page_count
        width, height = document[0].rect.width, document[0].rect.height
        page_blocks, all_blocks = [], []
        for number in range(pages):
            page = document[number]
            every = [block for block in page.get_text("blocks") if str(block[4]).strip()]
            all_blocks += every
            # Float captions and table bodies (between the table rules) say nothing about the body columns.
            rules = [item["rect"] for item in page.get_drawings()
                     if item["rect"].height < 2 and item["rect"].width > 0.2 * page.rect.width]
            top, bottom = (min(rule.y0 for rule in rules), max(rule.y1 for rule in rules)) if len(rules) >= 2 else (0, -1)
            blocks = [block for block in every if len(str(block[4]).split()) >= 8 and not _CAPTION.match(str(block[4]).strip())
                      and not top <= (block[1] + block[3]) / 2 <= bottom]
            if number == 0:
                blocks = [block for block in blocks if block[1] > page.rect.height * 0.35]  # below the title block
            page_blocks.append(blocks)
        # The text area is the union of every text block (title, headers and references included); a column-width block
        # is clearly narrower than it.
        area = (max(block[2] for block in all_blocks) - min(block[0] for block in all_blocks)) if all_blocks else 0
        detected = []
        for blocks in page_blocks:
            # Table cells are far narrower than any text column and do not count toward the body layout.
            blocks = [block for block in blocks if block[2] - block[0] >= 0.3 * area]
            if len(blocks) < 2 or not area:
                continue
            narrow = sum(1 for block in blocks if block[2] - block[0] < 0.6 * area)
            columns_found = 2 if narrow >= 2 * (len(blocks) - narrow) else 1
            # A short IEEE paper may occupy only the left column. Its text union
            # then underestimates the available width. Treat left-only blocks
            # ending near the gutter as inconclusive, not a full-width body.
            if (columns_found == 1 and profile["columns"] == 2
                    and all(block[2] <= width / 2 + 2 for block in blocks)
                    and any(block[0] <= width * 0.2 and block[2] - block[0] >= width / 3 for block in blocks)):
                continue
            detected.append(columns_found)
    columns = max(sorted(set(detected)), key=detected.count) if detected else None
    measurements = {"page_count": pages, "page_size_points": [round(width, 1), round(height, 1)], "columns_detected": columns}
    if columns is not None and columns != profile["columns"]:
        issues.append({"code": "column_layout", "severity": "blocking",
                       "message": f"Expected a {profile['columns']}-column body but measured {columns}."})
    expected = profile.get("page_points")
    if expected and (abs(width - expected[0]) > 2 or abs(height - expected[1]) > 2):
        issues.append({"code": "page_size", "severity": "blocking", "message": "The page size does not match the template."})
    if page_limit and pages > page_limit:
        issues.append({"code": "page_limit", "severity": "blocking", "message": f"{pages} pages exceed the configured limit of {page_limit}."})
    return measurements, issues
