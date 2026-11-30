"""Deterministic figure and table suggestions built from a project's own records (no model, no invented values).

* Literature comparison table: one row per indexed source from the literature matrix, quoting the extracted
  objective, methods, data, findings and limitations with their locators. Offered only for two or more
  sources, because a single study is not a comparison.
* Source selection flow: a conceptual diagram whose counts (identified, approved, indexed, cited) are read
  from the project. It describes this manuscript's evidence base, not any study's results.

Suggestions are returned for the author to accept, edit or discard; nothing is inserted automatically.
"""
import re

from .literature_matrix import EMPTY_VALUES, NOT_FOUND
from .manuscript_engine import KEEP_STATUSES

TABLE_COLUMNS = (("objective", "Objective"), ("methods", "Methods"), ("population", "Data or population"),
                 ("findings", "Key findings"), ("limitations", "Limitations"))
CELL_CHARS = 170


def _shorten_quote(value):
    """Keep a matrix value readable in a table: shorten the quotation on a word boundary, keep its locator."""
    match = re.fullmatch(r"“(.*)”(?:\s·\s(.+))?", value.strip(), re.S)
    if not match:
        return value.strip()[:CELL_CHARS]
    quote, where = match.group(1).strip(), match.group(2)
    if len(quote) > CELL_CHARS:
        quote = quote[:CELL_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + " …"
    return f"“{quote}”" + (f" ({where})" if where else "")


def source_label(source):
    authors = [name.strip() for name in str(source.get("authors") or "").split(",") if name.strip()]
    year = str(source.get("date") or "")[:4]
    if authors:
        surname = authors[0].split()[-1]
        label = surname + (" et al." if len(authors) > 1 else "")
    else:
        label = " ".join(str(source.get("title") or "Untitled").split()[:5]) + "…"
    return f"{label} ({year})" if year.isdigit() else label


def comparison_table(project):
    notes = (project.get("literatureReview") or {}).get("notes") or {}
    approved = set(project.get("approved") or [])
    rows, source_ids = [], []
    for source in project.get("candidates") or []:
        row = notes.get(source.get("id"))
        if source.get("id") not in approved or not row:
            continue
        cells = [_shorten_quote(row[field]) if (row.get(field) or "").strip() not in EMPTY_VALUES else NOT_FOUND
                 for field, _ in TABLE_COLUMNS]
        if sum(cell != NOT_FOUND for cell in cells) < 2:
            continue  # A row with almost nothing extracted adds no comparison.
        rows.append([source_label(source), *cells])
        source_ids.append(source["id"])
    if len(rows) < 2:
        return None
    return {"id": "table-literature-comparison", "kind": "literature_comparison", "title": "Comparison of the reviewed studies",
            "caption": ("Objective, methods, data, findings and limitations of the indexed studies, quoted from their full text "
                        "with page or section locators. “Not found in retrieved passages” means CiteWise's extracted passages "
                        "did not report the field; the full paper may."),
            "columns": ["Study", *[label for _, label in TABLE_COLUMNS]], "rows": rows, "sourceIds": source_ids}


def selection_flow(project):
    candidates = project.get("candidates") or []
    approved = [row for row in candidates if row.get("id") in set(project.get("approved") or [])]
    indexed = [row for row in approved if row.get("fullTextStatus") == "evidence_indexed" or row.get("paperId")]
    bodies = {row["id"]: row.get("body", "") for row in project.get("sections") or []}
    cited = {claim.get("sourceId") for claim in project.get("claims") or [] if claim.get("status") in KEEP_STATUSES
             and claim.get("sourceId") and claim.get("text") and claim["text"] in bodies.get(claim.get("sectionId"), "")}
    if not indexed:
        return None
    steps = [f"Records identified through academic search (n = {len(candidates)})",
             f"Approved for this review (n = {len(approved)})",
             f"Full text retrieved and indexed (n = {len(indexed)})",
             f"Cited in the manuscript after verification (n = {len(cited)})"]
    return {"id": "figure-source-selection", "chart": "conceptual", "title": "Source selection",
            "caption": ("How sources moved from search to citation in this manuscript. Counts are taken from the project's "
                        "records; this is not a systematic-review PRISMA flow."),
            "concepts": "\n".join(steps), "x": "", "y": "", "units": "", "data_csv": "", "assisted": False}


def suggestions(project):
    table = comparison_table(project)
    figure = selection_flow(project)
    return {"tables": [table] if table else [], "figures": [figure] if figure else []}
