"""Downloadable plagiarism and originality report, written deterministically from a stored report and the project.

No model is called and nothing is estimated: every figure, match and decision is copied from the stored report, and
section statuses come from the same derivation the interface shows. The same report and project always give the same
document.
"""
import re
import unicodedata

from .claim_correction import open_issues
from .orchestra_export import cyrillic_preamble, escape

SEVERITY = {"high": "High", "medium": "Medium", "low": "Low"}
DECISION = {"open": "Open", "resolved": "Marked resolved by the author", "dismissed": "Dismissed by the author"}
RULE_TEXT = {
    "missing_method_or_named_term": "The method in the manuscript does not match the method described in the cited source.",
    "missing_finding": "None of the cited passages states this finding.",
    "conflicting_condition_value": "This value belongs to a different condition in the source.",
    "conflicting_experiment_evidence": "The source reports this result for a different experiment.",
    "source_attribution_unresolved": "The passage this statement cites could not be found.",
    "missing_number": "A number in the statement does not appear in the cited passage.",
}


def _cell(value) -> str:
    """Text safe inside a Markdown table cell."""
    return " ".join(str(value if value is not None else "").split()).replace("|", "\\|")


def _quote(value: str, limit: int = 600) -> str:
    text = " ".join((value or "").split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"


def _percent(value) -> str:
    return f"{value}%" if isinstance(value, (int, float)) else "Not scored"


def report_filename(project: dict) -> str:
    title = unicodedata.normalize("NFKD", project.get("title") or "manuscript")
    ascii_title = title.encode("ascii", errors="ignore").decode("ascii").lower()
    stem = "".join(ch if ch.isalnum() else "-" for ch in ascii_title).strip("-")
    stem = "-".join(part for part in stem.split("-") if part)[:60] or "manuscript"
    return f"plagiarism-report-{stem}.md"


def originality_document(report: dict, project: dict, history: list[dict] | None = None) -> str:
    """Markdown report for a public report body (with section_review) and its project."""
    metrics = report.get("metrics") or {}
    coverage = report.get("coverage") or {}
    policy = report.get("policy") or {}
    summary = report.get("summary") or {}
    created = report.get("created")
    created_text = created.isoformat(timespec="seconds") if hasattr(created, "isoformat") else str(created or "unknown")
    lines = [
        "# Plagiarism & Originality report", "",
        f"**Manuscript:** {_cell(project.get('title') or project.get('topic') or 'Untitled manuscript')}  ",
        f"**Checked:** {created_text} (project version {report.get('project_version', 'unknown')})  ",
        f"**Report:** {report.get('id', '')} · method version {report.get('algorithm_version', 'unknown')}  ",
        f"**Result:** {report.get('status_label') or report.get('status', '')}"
        + (" (no unresolved issues under the selected policy; not proof that the text is original)"
           if report.get("status") == "no_unresolved_issues" else ""), "",
    ]
    if report.get("outdated"):
        lines += ["> The manuscript changed after this check. Similarity figures and matches belong to the checked "
                  "version. Section eligibility and scientific review below reflect the current manuscript.", ""]
    lines += [
        "Similarity is a screening result based only on the sources listed below. It is not a definitive plagiarism verdict "
        "and not a search of the whole internet. A match is a prompt to rewrite, quote or cite.", "",
        "## Summary", "",
        "| Measure | Value |", "|---|---|",
        f"| Textual similarity (after exclusions) | {_percent(metrics.get('adjusted_similarity'))} "
        f"({metrics.get('matched_words_adjusted', 0)} of {metrics.get('eligible_words', 0)} words) |",
        f"| Textual similarity (before exclusions) | {_percent(metrics.get('raw_similarity'))} "
        f"({metrics.get('matched_words_raw', 0)} words) |",
        f"| Matches found | {summary.get('matches', len(report.get('matches') or []))} |",
        f"| Unresolved matches | {summary.get('open_issues', 0)} |",
        f"| Matches with a citation | {summary.get('attributed_matches', 0)} |",
        f"| Open scientific issues | {len(open_issues(project))} |",
        f"| Sources compared | {coverage.get('full_text_sources', 0) + coverage.get('abstract_only_sources', 0)} of {coverage.get('sources_total', 0)} "
        f"({coverage.get('full_text_sources', 0)} full text, {coverage.get('abstract_only_sources', 0)} abstract only) |",
        f"| AI model calls during the check | {report.get('model_calls', 0)} |", "",
    ]
    if metrics.get("formula"):
        lines += [f"Similarity = {metrics['formula']}. Eligible text: {metrics.get('eligible_definition', '')}.", ""]
    lines += [
        "## Policy", "",
        f"{policy.get('label', '')} A section needs review at {policy.get('section_threshold')}% in that section or "
        f"{policy.get('overall_threshold')}% overall, and whenever a substantial copied passage is not cited. "
        f"Matches shorter than {policy.get('min_span_words')} words are not counted. "
        f"Quotations excluded: {'yes' if policy.get('exclude_quotes') else 'no'}; bibliography excluded: "
        f"{'yes' if policy.get('exclude_bibliography') else 'no'}; standard terminology excluded: "
        f"{'yes' if policy.get('exclude_terminology') else 'no'}.", "",
    ]

    rows = report.get("section_review") or []
    if rows:
        lines += ["## Sections", "", "| Section | Status | Similarity | Open matches | Scientific issues | Reason |",
                  "|---|---|---|---|---|---|"]
        lines += [f"| {_cell(row['title'])} | {row['label']} | {_percent(row['similarity'])} | {row['open_matches']} | "
                  f"{row['scientific_issues']} | {_cell(row['reason'])} |" for row in rows]
        lines.append("")
    if (action := report.get("next_action")) and action.get("message"):
        lines += [f"**Recommended next step:** {action['message']}", ""]

    matches = report.get("matches") or []
    lines += ["## Matching content", ""]
    if not matches:
        lines += ["No matching text was found in the compared sources.", ""]
    titles = {row.get("id"): row.get("title", "") for row in project.get("sections") or []}
    order = {row.get("id"): index for index, row in enumerate(project.get("sections") or [])}
    for index, match in enumerate(sorted(matches, key=lambda row: (order.get(row.get("section_id"), 1 << 30), row.get("start", 0))), 1):
        source = match.get("source") or {}
        where = [f"page {source['page']}"] if source.get("page") else []
        if source.get("section"):
            where.append(f"section {source['section']}")
        if source.get("kind") == "abstract":
            where.append("abstract only")
        reference = source.get("doi") and f"doi:{source['doi']}" or source.get("url") or ""
        status = "Permitted (quoted or standard wording)" if match.get("permitted") else DECISION.get(match.get("review"), match.get("review"))
        lines += [
            f"### {index}. {_cell(match.get('section_title') or titles.get(match.get('section_id')) or 'Section')} · "
            f"{match.get('category_label', '')}", "",
            f"- Severity: {SEVERITY.get(match.get('severity'), match.get('severity'))} · {match.get('words', 0)} words · "
            f"{'cited' if match.get('attributed') else 'not cited'} in the manuscript",
            f"- Source: {_cell('Earlier in this manuscript: ' + source.get('title', '') if source.get('kind') == 'section' else source.get('title') or 'Source')}"
            + (f" ({', '.join(where)})" if where else "") + (f" · {reference}" if reference else ""),
            f"- Status: {status}" + (f" — {_cell(match.get('review_reason'))}" if match.get("review_reason") else ""),
            "", f"> Manuscript: {_quote(match.get('text', ''))}", ">",
            f"> Source: {_quote((source.get('excerpt') or {}).get('matched') or '')}", "",
        ]
        if match.get("action") and not match.get("permitted") and match.get("review") == "open":
            lines += [f"What to do: {match['action']}", ""]

    issues = open_issues(project)
    lines += ["## Scientific review", ""]
    if not issues:
        lines += ["No open statements were flagged against their cited sources.", ""]
    for index, issue in enumerate(issues, 1):
        lines += [f"### {index}. {_cell(titles.get(issue.get('sectionId')) or 'Section')}", "", f"> {_quote(issue.get('text', ''))}", ""]
        lines += [f"- {RULE_TEXT.get(rule, 'Needs checking: ' + str(rule).replace('_', ' ') + '.')}" for rule in issue.get("rules") or []]
        lines.append("")

    corrections = project.get("corrections") or []
    if corrections:
        lines += ["## Recorded scientific review decisions", ""]
        for row in corrections:
            section = titles.get(row.get("sectionId")) or "Section"
            status = str(row.get("status") or "recorded").replace("_", " ")
            lines += [f"- {_cell(section)} · {_cell(status)} · {_cell(row.get('date') or 'Date unavailable')}"]
            if row.get("before"):
                lines.append(f"> Before: {_quote(row['before'])}")
            if row.get("after") and row["after"] != row.get("before"):
                lines.append(f"> After: {_quote(row['after'])}")
            if row.get("note"):
                lines.append(f"> Author note: {_quote(row['note'])}")
            lines.append("")

    lines += ["## Sources compared", ""]
    for row in coverage.get("available") or []:
        lines.append(f"- {_cell(row.get('title'))} — full text ({_cell(row.get('basis'))})" + (f" · doi:{row['doi']}" if row.get("doi") else ""))
    for row in coverage.get("abstract_only") or []:
        lines.append(f"- {_cell(row.get('title'))} — abstract only")
    for row in coverage.get("unavailable") or []:
        lines.append(f"- {_cell(row.get('title'))} — not compared: {_cell(row.get('reason'))}")
    external = coverage.get("external") or {}
    for row in external.get("compared_sources") or []:
        lines.append(f"- {_cell(row.get('title'))} — additional open-access publication, full text")
    if coverage.get("scope"):
        lines += ["", coverage["scope"]]
    if history:
        lines += ["", "## Recorded check history", "", "| Project version | Checked | Status | Adjusted similarity |",
                  "|---|---|---|---|"]
        for row in history:
            lines.append(f"| {_cell(row.get('project_version'))} | {_cell(row.get('created'))} | "
                         f"{_cell(row.get('status_label') or row.get('status', '').replace('_', ' '))} | "
                         f"{_percent((row.get('metrics') or {}).get('adjusted_similarity'))} |")
    lines += ["", "## Before final export", ""]
    if report.get("outdated"):
        lines.append("- Run a new check on the current saved manuscript.")
    if summary.get("open_issues"):
        lines.append("- Review the outstanding similarity matches.")
    if issues:
        lines.append("- Resolve the open scientific issues against approved sources.")
    lines.append("- Complete the final manuscript and publication checks before exporting a submission.")
    lines += ["", "---", "", "Generated by CiteWise from the stored check results. Text that was not compared cannot be cleared by this report.", ""]
    return "\n".join(lines)


def originality_pdf_bundle(document: str) -> dict[str, bytes]:
    """Typeset the same report as Markdown using application-defined TeX commands."""
    content = []
    section = ""
    for line in document.splitlines():
        if line.startswith("### "):
            content.append(r"\subsection*{" + escape(line[4:]) + "}")
        elif line.startswith("## "):
            section = line[3:]
            content.append(r"\section*{" + escape(section) + "}")
        elif line.startswith("# ") or line == "---" or line.startswith("|---"):
            continue
        elif line.startswith("> "):
            label, sep, excerpt = line[2:].partition(": ")
            if sep and label in {"Manuscript", "Source"}:
                content.append(r"\textbf{" + label + r":} \textbf{" + escape(excerpt) + r"}\par")
            else:
                content.append(r"\textit{" + escape(line[2:]) + r"}\par")
        elif line.startswith("| ") and line.endswith(" |"):
            cells = line[2:-2].replace(r"\|", "\x00").split(" | ")
            label, *values = [cell.replace("\x00", "|").strip() for cell in cells]
            content.append(r"\textbf{" + escape(label) + r"}\enspace " + escape(" · ".join(values)) + r"\par")
            if section == "Sections" and len(values) == 5 and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]+)?%", values[1]):
                width = min(float(values[1][:-1]), 100) / 100
                if width:
                    content.append(r"\rule{" + f"{width:.4f}" + r"\linewidth}{2pt}\par")
        elif line.startswith("- "):
            content.append(r"\textbullet\enspace " + escape(line[2:]) + r"\par")
        else:
            content.append(escape(line.replace("**", "")))
    body = "\n".join(content)
    source = "\n".join([
        r"\documentclass[11pt]{article}", r"\usepackage[T1]{fontenc}",
        *cyrillic_preamble(body, main_encoding="T1"),
        r"\usepackage[letterpaper,margin=0.85in]{geometry}",
        r"\setlength{\parindent}{0pt}",
        r"\setlength{\parskip}{0.35em}", r"\setlength{\emergencystretch}{3em}",
        r"\begin{document}", r"{\large\bfseries CiteWise}\par",
        r"{\LARGE\bfseries Plagiarism \& Originality report}\par\medskip",
        r"\textit{Manuscript review report}\par\medskip", body, r"\end{document}", "",
    ])
    return {"manuscript.tex": source.encode("utf-8")}
