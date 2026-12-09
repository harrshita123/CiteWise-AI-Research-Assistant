"""Author-approved scientific claim corrections. No model calls in this module.

A correction is proposed from passages of the claim's own approved source and checked by the existing verifier and the
deterministic evidence rules before the author sees it. Nothing reaches the manuscript until the author approves that
exact proposal against the same project version and evidence; stale, rejected and unsupported proposals stay unapplied.

Scientific issues are stored apart from similarity matches, so a similarity decision can never clear one. An issue
closes only when an approved correction replaces the claim, or when the author records that they checked the claim
against the source.
"""
import hashlib
import json
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from .manuscript_engine import apply_verification, claim_hash, complete_sentence, snapshot_section
from .revision_evidence import check_statement, evidence_gaps

SERVER_OWNED = ("scientificReview", "corrections", "refinements")
ISSUE_LIMIT = 24  # claims checked per originality step
AUDIT_LIMIT = 60
# Outcomes that leave the claim unchanged: the same claim with the same evidence is not proposed again automatically.
CLOSED_WITHOUT_CHANGE = {"insufficient_evidence", "no_supported_proposal", "rejected"}


class StaleProposal(Exception):
    """The manuscript, claim or evidence changed after the proposal was made."""


def _now():
    return datetime.now(timezone.utc).isoformat()


def current_hash(claim):
    return claim.get("hash") or claim_hash(claim.get("text", ""), claim.get("passageId"))


def correction_key(claim, source_versions):
    """Identity of one correction attempt: the claim's wording, its source and the indexed evidence versions."""
    payload = [claim.get("text"), claim.get("sourceId"), sorted(source_versions.items())]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:24]


def keep_server_owned(saved, incoming):
    """A browser save cannot change scientific issues or the correction audit; only the server writes them."""
    for key in SERVER_OWNED:
        if key in (saved or {}):
            incoming[key] = deepcopy(saved[key])
        else:
            incoming.pop(key, None)
    return incoming


def record_issues(project, checks, run_id):
    """Store evidence-preflight findings as open scientific issues.

    The preflight qualifies a claim for author review; it is not a final semantic verdict. An issue already recorded for
    the same claim wording keeps its status and decisions.
    """
    claims = {row["id"]: row for row in project.get("claims", [])}
    review = project.setdefault("scientificReview", {"issues": []})
    known = {(row["claimId"], row["claimHash"]) for row in review["issues"]}
    added = 0
    for check in checks:
        claim = claims.get(check["claim_id"])
        if not check.get("rules") or not claim:
            continue
        key = (claim["id"], current_hash(claim))
        if key in known:
            continue
        known.add(key)
        added += 1
        review["issues"].append({
            "id": uuid4().hex, "claimId": claim["id"], "claimHash": key[1], "sectionId": claim.get("sectionId"),
            "sourceId": claim.get("sourceId"), "text": claim["text"], "rules": list(check["rules"]),
            "reviewPassages": [{key: row[key] for key in ("passage_id", "source_id", "locator", "quote") if key in row}
                               for row in check.get("review_passages") or []],
            "status": "open", "runId": run_id, "created": _now()})
    review["issues"] = review["issues"][-AUDIT_LIMIT:]
    return added


def open_issues(project):
    """Open issues whose claim is still in the manuscript with the same wording and evidence."""
    issues = (project.get("scientificReview") or {}).get("issues", [])
    if not issues:
        return []
    claims = {row.get("id"): row for row in project.get("claims", [])}
    sections = {row.get("id"): row for row in project.get("sections", [])}
    result = []
    for issue in issues:
        claim, section = claims.get(issue["claimId"]), sections.get(issue.get("sectionId"))
        if (issue.get("status") == "open" and claim and section and current_hash(claim) == issue["claimHash"]
                and claim.get("text") and claim["text"] in section.get("body", "")):
            result.append(issue)
    return result


def scientific_gate(project):
    issues = open_issues(project)
    if not issues:
        return {"code": "", "message": "", "open": 0}
    return {"code": "scientific_review_unresolved", "open": len(issues),
            "message": f"{len(issues)} scientific claim{'s' if len(issues) != 1 else ''} need author review against the "
                       "approved sources."}


def previous_attempt(project, key):
    return next((row for row in reversed(project.get("corrections") or [])
                 if row.get("key") == key and row.get("status") in CLOSED_WITHOUT_CHANGE), None)


def audit(project, entry):
    rows = project.setdefault("corrections", [])
    rows.append({"id": uuid4().hex, "date": _now(), **entry})
    del rows[:-AUDIT_LIMIT]
    return rows[-1]


def _close_issues(project, claim_id, claim_hash_value, status, **fields):
    for issue in (project.get("scientificReview") or {}).get("issues", []):
        if issue["claimId"] == claim_id and issue["claimHash"] == claim_hash_value and issue["status"] == "open":
            issue.update(status=status, closed=_now(), **fields)


def apply_correction(project, proposal, run_id, profile=("", ""), method="model_proposal"):
    """Apply an approved proposal to ``project`` in place, or raise StaleProposal without changing it.

    The claim, its section text and its evidence must be exactly what the proposal was made from. The previous section
    is kept in the section history, and the audit records the before and after text, citations and checks.
    """
    claims = {row["id"]: row for row in project.get("claims", [])}
    claim = claims.get(proposal["claim_id"])
    section = next((row for row in project.get("sections", []) if row["id"] == proposal["section"]), None)
    if (not claim or not section or current_hash(claim) != proposal["claim_hash"] or claim["text"] != proposal["before"]
            or section.get("body") != proposal["section_before"]):
        raise StaleProposal("manuscript_changed")
    candidate = deepcopy(project)
    snapshot_section(candidate, section["id"], run_id)
    removed = apply_verification(candidate, {claim["id"]: proposal["outcome"]}, run_id)
    revised = next((row for row in candidate["claims"] if row["id"] == claim["id"]), None)
    body = next(row for row in candidate["sections"] if row["id"] == section["id"])["body"]
    if removed or revised is None or revised["text"] != proposal["after"] or body != proposal["section_after"]:
        raise StaleProposal("proposal_no_longer_applies")
    if revised.get("sourceId") != passage_source(proposal):
        raise StaleProposal("citation_not_applied")
    # Deterministic evidence recheck of the applied wording against the passage it now cites.
    passage = proposal["outcome"]["replacementPassage"]
    gaps = evidence_gaps(revised["text"], passage["text"], profile)
    revised["correctedBy"] = run_id
    _close_issues(candidate, claim["id"], proposal["claim_hash"], "corrected", resolvedBy=run_id, method=method)
    entry = audit(candidate, {
        "key": proposal["key"], "runId": run_id, "status": "applied", "method": method, "sectionId": section["id"],
        "claimId": claim["id"],
        "before": proposal["before"], "after": revised["text"], "sectionBefore": proposal["section_before"],
        "sectionAfter": body, "citations": proposal["citations"], "verification": proposal["verification"],
        "attribution": proposal["attribution"], "overlap": proposal.get("overlap"),
        "evidenceRecheck": {"status": "passed" if not gaps else "failed", "rules": gaps}})
    if gaps:
        raise StaleProposal("evidence_recheck_failed")
    project.clear()
    project.update(candidate)
    return entry


def passage_source(proposal):
    return proposal["outcome"]["replacementPassage"].get("sourceId")


class InvalidStatement(Exception):
    """The author's statement cannot replace a claim (empty, incomplete or too long)."""


def manual_correction(project, issue_id, claim_hash_value, text, passage, profile=("", ""), apply=True):
    """Correct the claim behind an open scientific issue; see ``correct_claim``."""
    issue = next((row for row in open_issues(project) if row["id"] == issue_id), None)
    if issue is None or issue["claimHash"] != claim_hash_value:
        raise StaleProposal("issue_not_open")
    return correct_claim(project, issue["claimId"], claim_hash_value, text, passage, profile, apply)


def correct_claim(project, claim_id, claim_hash_value, text, passage, profile=("", ""), apply=True):
    """Check and apply an author's own corrected statement and citation for one generated claim.

    Used for scientific issues and for statements behind similarity matches. The statement must pass the deterministic
    evidence rules against the exact passage the author cites. ``apply=False`` returns the resulting section without
    changing anything. On success the same apply path as an approved proposal runs (section history, audit, evidence
    recheck) and any open scientific issue for the claim closes. On failure nothing in the manuscript changes and the
    failed check is returned. Passing is an evidence check, not independent verification.
    """
    claim = next((row for row in project.get("claims", []) if row.get("id") == claim_id), None)
    section = next((row for row in project.get("sections", []) if claim and row.get("id") == claim.get("sectionId")), None)
    if (not claim or not section or current_hash(claim) != claim_hash_value or not claim.get("text")
            or section.get("body", "").count(claim["text"]) != 1):
        raise StaleProposal("claim_changed")
    if claim.get("origin") != "generated":
        raise InvalidStatement("author_text")  # author-written text is edited directly in the editor
    text = " ".join(str(text).split())
    if not text or len(text) > 600 or not complete_sentence(text):
        raise InvalidStatement("statement_incomplete")
    excerpt, gaps = check_statement(text, passage, profile)
    citation = {"source_id": passage["sourceId"], "passage_id": passage["id"], "title": passage.get("title") or "",
                "locator": passage["locator"], "quote": excerpt}
    if gaps:
        return {"status": "evidence_check_failed", "rules": gaps, "citation": citation}
    if text == claim["text"] and passage["sourceId"] == claim.get("sourceId") and passage["id"] == claim.get("passageId"):
        raise InvalidStatement("nothing_changed")
    run_id = "manual-" + uuid4().hex[:12]
    outcome = {"status": "Supported", "reason": "author_manual_correction", "quote": excerpt, "passageId": passage["id"],
               "replacementPassage": passage, **({"revisedText": text} if text != claim["text"] else {})}
    candidate = deepcopy(project)
    apply_verification(candidate, {claim["id"]: outcome}, run_id)
    after = next((row for row in candidate["claims"] if row["id"] == claim["id"]), None)
    if after is None or after["text"] != text:
        # The wording repeats another statement in the manuscript, so it would replace nothing new.
        return {"status": "evidence_check_failed", "rules": ["revision_duplicates_text"], "citation": citation}
    proposal = {"claim_id": claim["id"], "section": section["id"], "claim_hash": claim_hash_value, "before": claim["text"],
                "section_before": section["body"], "after": text,
                "section_after": next(row for row in candidate["sections"] if row["id"] == section["id"])["body"],
                "outcome": outcome, "key": None, "citations": [citation],
                # Recorded as what it is: the deterministic evidence rules passed for the author's own statement.
                "verification": {"method": "deterministic_evidence_rules", "status": "passed", "independent_review": False},
                "attribution": {"before": {"text": claim["text"], "sourceId": claim.get("sourceId"), "locator": claim.get("locator")},
                                "after": {"text": text, "sourceId": passage["sourceId"], "locator": passage["locator"]}}}
    if not apply:
        # Preview: the same checks on a copy, so the author can review the resulting section before it changes.
        entry = apply_correction(deepcopy(project), proposal, run_id, profile, method="author_edit")
        return {"status": "ready", "preview": {key: entry[key] for key in
                ("before", "after", "sectionBefore", "sectionAfter", "citations", "verification", "attribution", "evidenceRecheck")}}
    entry = apply_correction(project, proposal, run_id, profile, method="author_edit")
    revised = next(row for row in project["claims"] if row["id"] == claim["id"])
    revised["checkMethod"] = "deterministic_evidence_rules"  # the claim was not re-read by the semantic verifier
    return {"status": "applied", "audit": entry, "run_id": run_id}


def record_check_failure(project, claim, text, result):
    """Keep a failed author check in the audit; any issue stays open and the manuscript is unchanged."""
    return audit(project, {"key": None, "status": "evidence_check_failed", "method": "author_edit", "sectionId": claim["sectionId"],
                           "claimId": claim["id"], "before": claim["text"], "after": " ".join(str(text).split()),
                           "citations": [result["citation"]], "rules": result["rules"]})


def record_rejection(project, proposal, run_id):
    return audit(project, {"key": proposal["key"], "runId": run_id, "status": "rejected", "sectionId": proposal["section"],
                           "claimId": proposal["claim_id"], "before": proposal["before"], "after": proposal.get("after"),
                           "citations": proposal.get("citations", [])})


def confirm_issue(project, issue_id, note):
    """The author checked the claim against its source and keeps it; recorded, never inferred."""
    issue = next((row for row in open_issues(project) if row["id"] == issue_id), None)
    if issue is None:
        raise StaleProposal("issue_not_open")
    _close_issues(project, issue["claimId"], issue["claimHash"], "author_confirmed", note=note)
    return audit(project, {"key": None, "status": "author_confirmed", "sectionId": issue["sectionId"],
                           "claimId": issue["claimId"], "before": issue["text"], "after": issue["text"], "note": note})
