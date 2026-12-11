"""Per-section review status for the Plagiarism & Originality view (deterministic, no model calls).

Each section's status is derived from the stored originality report and the current project with the same policy
the check applied: section similarity against the section threshold, open high or medium matches, open scientific
issues, sections the automatic revision handed to the author, and sections whose literature review found too few
sources. A section that changed after the check is reported as needing a recheck instead of reusing stale results.
Section results never replace the manuscript-level gate: final formatting still requires a current report.
"""
from __future__ import annotations

from .claim_correction import open_issues
from .originality import manuscript_fingerprint

REVIEW_ONLY = {"close_paraphrase", "human_review", "repeated_content"}

LABELS = {
    "not_checked": "Not checked",
    "recheck_required": "Recheck required",
    "needs_originality_review": "Needs originality review",
    "needs_scientific_review": "Needs scientific review",
    "author_review_required": "Author review required",
    "insufficient_evidence": "Insufficient evidence",
    "eligible": "Passed checks",
}


def section_fingerprint(section: dict) -> str:
    return manuscript_fingerprint([{"id": section.get("id"), "title": section.get("title", ""), "body": section.get("body", "")}])


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def section_review(report: dict | None, project: dict, comparable: list[dict]) -> list[dict]:
    """One row per compared section: status, plain-language reason and the measured figures behind it."""
    metrics = {row["section_id"]: row for row in ((report or {}).get("metrics") or {}).get("sections") or []}
    policy = (report or {}).get("policy") or {}
    threshold = float(policy.get("section_threshold") or 0)
    stored = (report or {}).get("section_fingerprints") or {}
    whole_changed = bool(report) and report.get("manuscript_fingerprint") != manuscript_fingerprint(comparable)
    scientific: dict[str, int] = {}
    for issue in open_issues(project):
        scientific[issue.get("sectionId")] = scientific.get(issue.get("sectionId"), 0) + 1
    state = project.get("originality") or {}
    handed_over = set(state.get("needsAuthor") or [])
    thin = {key for key, row in (state.get("literature") or {}).items() if (row or {}).get("needs_more_sources")}
    rows = []
    for section in comparable:
        section_id = section["id"]
        metric = metrics.get(section_id)
        matches = [row for row in (report or {}).get("matches") or [] if row.get("section_id") == section_id]
        unresolved = [row for row in matches if row.get("review") == "open" and not row.get("permitted")]
        blocking = [row for row in unresolved if row.get("category") not in REVIEW_ONLY
                    and row.get("severity") in {"high", "medium"}]
        similarity = metric.get("adjusted_similarity") if metric and metric.get("eligible") else None
        over = similarity is not None and threshold and similarity >= threshold
        changed = (section_fingerprint(section) != stored[section_id] if section_id in stored
                   else whole_changed)
        science = scientific.get(section_id, 0)
        if not report or report.get("status") in {"not_checked", "failed"}:
            status, reason = "not_checked", "Run the check to review this section."
        elif metric is None and section_id not in stored:
            status, reason = "not_checked", "This section was added after the last check."
        elif not section.get("body", "").strip():
            # An empty section has nothing to compare or verify: it has not passed anything.
            status, reason = ("insufficient_evidence",
                              "This section has no text: no statement for it could be supported by the indexed sources.")
        elif changed:
            status, reason = "recheck_required", "This section changed after the last check, so its results are out of date."
        elif blocking or over:
            parts = []
            if blocking:
                cited = sum(bool(row.get("attributed")) for row in blocking)
                parts.append(f"{_plural(len(blocking), 'passage')} closely match{'es' if len(blocking) == 1 else ''} "
                             f"a source" + (f" ({cited} cited)" if cited else " without a citation"))
            if over:
                parts.append(f"{similarity}% of this section matches sources, above the {threshold:g}% limit")
            status, reason = "needs_originality_review", "; ".join(parts) + "."
        elif science:
            status, reason = ("needs_scientific_review",
                              f"{_plural(science, 'statement')} may not match {'its' if science == 1 else 'their'} cited source.")
        elif section_id in handed_over or unresolved:
            status, reason = ("author_review_required",
                              "Some passages need your judgement: CiteWise could not decide them automatically."
                              if section_id in handed_over else
                              f"{_plural(len(unresolved), 'passage')} with minor overlap or repeated wording need a quick review.")
        elif section_id in thin:
            status, reason = ("insufficient_evidence",
                              "Fewer than two indexed sources support this section, so it cannot compare studies yet.")
        else:
            status, reason = "eligible", "No unresolved originality or scientific issues under the current policy."
        rows.append({
            "section_id": section_id, "title": section.get("title", ""), "status": status, "label": LABELS[status],
            "reason": reason, "similarity": similarity, "open_matches": len(unresolved), "blocking_matches": len(blocking),
            "high_severity": sum(row.get("severity") == "high" for row in unresolved), "scientific_issues": science,
            "attributed_matches": sum(bool(row.get("attributed")) for row in matches),
        })
    return rows


_STATUS_RANK = {"needs_originality_review": 0, "needs_scientific_review": 1, "author_review_required": 2, "insufficient_evidence": 3,
                "recheck_required": 4, "eligible": 5, "not_checked": 6}


def review_rank(row: dict) -> tuple:
    """Review order shared with the interface: most severe status first, then the most serious findings."""
    return (_STATUS_RANK.get(row["status"], 6), -row["high_severity"], -row["blocking_matches"], -row["scientific_issues"])


def next_action(report: dict | None, rows: list[dict], outdated: bool) -> dict:
    """The single recommended next step, from the same facts the gate uses."""
    if not report or report.get("status") == "not_checked":
        return {"code": "check", "message": "Check your manuscript for plagiarism."}
    if report.get("status") == "failed":
        return {"code": "check", "message": "The last check did not complete. Run it again."}
    if report.get("status") == "insufficient_source_coverage":
        return {"code": "sources", "message": "None of your sources had readable text to compare. Add or approve full-text sources, then check again."}
    review = [row for row in rows if row["status"] not in {"eligible", "recheck_required", "not_checked"}]
    if review:
        first = min(review, key=review_rank)
        return {"code": "review_section", "section_id": first["section_id"],
                "message": f"Review {first['title'] or 'this section'} first: {first['reason']}"}
    if outdated or any(row["status"] in {"recheck_required", "not_checked"} for row in rows):
        return {"code": "recheck", "message": "Your manuscript changed. Check it again to update the results."}
    if report.get("status") != "no_unresolved_issues":
        return {"code": "recheck", "message": "Every section is resolved. Check the manuscript again to confirm before formatting."}
    return {"code": "format", "message": "No unresolved issues were found. Continue to formatting."}
