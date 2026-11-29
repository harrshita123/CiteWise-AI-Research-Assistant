"""Server-side manuscript state for the unified writing engine.

The Orchestra worker writes each completed section straight into the saved
project (progressive saving), keeps claim-to-passage mappings out of the visible
text, verifies all generated claims in bounded batches after drafting, applies
the outcome, and rebuilds the References section from validated metadata.
"""
from copy import deepcopy
from hashlib import sha256
import re
from uuid import uuid4

from ..repositories.studio_projects import ProjectConflict, ProjectDeleted
from .manuscript_plan import VERIFIED_IDENTITIES, keywords_text, reference_entry, search_methods_text, section_role
from .studio_writing import WritingProviderError

GENERATED = "generated"
REMOVE_STATUSES = {"Unsupported", "Conflicting"}
KEEP_STATUSES = {"Supported", "Partially supported"}


def claim_hash(text, passage_id):
    return sha256(f"{' '.join(text.split())}\x00{passage_id or ''}".encode()).hexdigest()[:24]


def _tokens(text):
    return {word for word in re.findall(r"[^\W_]{3,}", text.casefold())}


def near_duplicate(text, existing, threshold=.7):
    own = _tokens(text)
    if not own:
        return False
    return any(len(own & other) / len(own | other) >= threshold for other in existing if other)


def existing_sentence_tokens(project, exclude_section=None):
    rows = []
    for section in project.get("sections", []):
        if section["id"] == exclude_section:
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", section.get("body", "")):
            if sentence.strip():
                rows.append(_tokens(sentence))
    return rows


def paragraphs(sentences, size=4):
    groups = [sentences[index:index + size] for index in range(0, len(sentences), size)]
    return "\n\n".join(" ".join(group) for group in groups)


async def persist(app, job, mutate):
    """Apply ``mutate(project)`` to the saved project and advance the job's version fence.

    Returns whatever ``mutate`` returns. Author edits made while a job runs win: the
    job stops with ``research_context_changed`` instead of overwriting them.
    """
    repository = app.state.studio_repository
    record = await repository.find(job["owner"], job["project"])
    if not record or record["version"] != job["project_version"]:
        raise WritingProviderError("research_context_changed")
    project = deepcopy(record["project"])
    outcome = mutate(project)
    try:
        version = await repository.save(job["owner"], job["project"], record["version"], project)
    except (ProjectConflict, ProjectDeleted):
        raise WritingProviderError("research_context_changed") from None
    if not await app.state.orchestra_runs.advance_version(job, version):
        raise WritingProviderError("run_cancelled")
    job["project_version"] = version
    return outcome


def write_generated_section(project, section_id, draft, run_id, *, kind="draft"):
    """Insert a generated draft into an empty section and record its claim mappings.

    Returns a summary. Never overwrites author-written text.
    """
    section = next((row for row in project.get("sections", []) if row["id"] == section_id), None)
    if section is None:
        return {"status": "section_removed", "sentences": 0}
    if section.get("body", "").strip():
        return {"status": "author_content_preserved", "sentences": 0}
    evidence = {row["alias"]: row for row in draft.get("evidence", [])}
    existing = existing_sentence_tokens(project, section_id)
    kept, duplicates, claims, fragments = [], 0, [], 0
    for claim in draft.get("claims", []):
        text = " ".join(claim["text"].split())
        if not text:
            continue
        if not re.match(r"^[A-Z0-9\"“(]", text) or not re.search(r"[.!?][\"”)]?$", text):
            fragments += 1  # Incomplete sentences copied from a passage window are never saved.
            continue
        if near_duplicate(text, existing):
            duplicates += 1
            continue
        existing.append(_tokens(text))
        kept.append(text)
        sources = [evidence[alias] for alias in claim.get("passages", []) if alias in evidence]
        source = sources[0] if sources else None
        claims.append({
            "id": uuid4().hex, "text": text, "sectionId": section_id, "origin": GENERATED, "runId": run_id,
            "status": "Not checked" if source else ("Insufficient evidence" if claim.get("kind") == "published_claim" else "Framing"),
            "sourceId": source["source_id"] if source else "", "passageId": source["id"] if source else None,
            "passageIds": [row["id"] for row in sources], "locator": str(source.get("page") or source.get("section") or "") if source else "",
            "passage": source["text"][:1200] if source else "", "identity": source.get("identity") if source else None,
            "sourceFormat": source.get("source_format") if source else None, "evidenceVersion": source.get("version") if source else None,
            "hash": claim_hash(text, source["id"] if source else None),
        })
    if kind == "draft":
        claims = [row for row in claims if row["status"] != "Insufficient evidence"]
        kept = [row["text"] for row in claims]
    section["body"] = paragraphs(kept)
    section["generated"] = {"runId": run_id, "state": "pending_verification" if any(
        row["status"] == "Not checked" for row in claims) else "draft"}
    project["claims"] = [row for row in project.get("claims", []) if row.get("sectionId") != section_id] + claims
    return {"status": "written" if kept else "insufficient_evidence", "sentences": len(kept),
            "duplicates_removed": duplicates, "fragments_removed": fragments,
            "rejected_segments": draft.get("rejected_segments", 0)}


def write_plain_section(project, section_id, text, run_id, state):
    section = next((row for row in project.get("sections", []) if row["id"] == section_id), None)
    if section is None or not text:
        return {"status": "section_removed" if section is None else "empty"}
    if section.get("body", "").strip():
        return {"status": "author_content_preserved"}
    section["body"] = text
    section["generated"] = {"runId": run_id, "state": state}
    return {"status": "written"}


def deterministic_text(role, project, papers, materials):
    if role == "keywords":
        return keywords_text(project), "deterministic"
    if role == "search_methods":
        return search_methods_text(project, papers), "deterministic"
    if role == "results":
        text = (materials.get("results") or project.get("findings") or "") if materials.get("study_state") == "completed" else ""
        return text.strip(), "author_supplied"
    if role == "author_methods":
        return (materials.get("methodology") or "").strip(), "author_supplied"
    return "", "deterministic"


def pending_claims(project):
    """Claims that still need final verification and whose text is still in its section."""
    bodies = {row["id"]: row.get("body", "") for row in project.get("sections", [])}
    return [row for row in project.get("claims", [])
            if row.get("status") == "Not checked" and row.get("passageId") and row.get("text")
            and row["text"] in bodies.get(row.get("sectionId"), "")
            and (row.get("checkedHash") != row.get("hash") or not row.get("hash"))]


def apply_verification(project, outcomes, run_id):
    """Write statuses back, remove unsupported or contradicted generated sentences, and report them."""
    removed = []
    by_id = {row["id"]: row for row in project.get("claims", [])}
    for claim_id, outcome in outcomes.items():
        claim = by_id.get(claim_id)
        if not claim:
            continue
        claim.update(status=outcome["status"], reason=outcome.get("reason"), checkedHash=claim.get("hash"),
                     supportingQuote=outcome.get("quote"), verifiedBy=run_id)
        if outcome.get("quote"):
            claim["passage"] = outcome["quote"]
        if outcome["status"] in REMOVE_STATUSES and claim.get("origin") == GENERATED:
            section = next((row for row in project["sections"] if row["id"] == claim["sectionId"]), None)
            if section and claim["text"] in section["body"]:
                body = section["body"].replace(claim["text"], "", 1)
                section["body"] = "\n\n".join(" ".join(part.split()) for part in body.split("\n\n") if part.strip())
                removed.append({"sectionId": claim["sectionId"], "text": claim["text"], "status": outcome["status"],
                                "reason": outcome.get("reason")})
                claim["removed"] = True
    project["claims"] = [row for row in project.get("claims", []) if not row.get("removed")]
    for section in project.get("sections", []):
        generated = section.get("generated")
        if generated and generated.get("state") == "pending_verification":
            remaining = [row for row in project["claims"] if row.get("sectionId") == section["id"] and row.get("passageId")]
            unchecked = any(row["status"] == "Not checked" for row in remaining)
            generated["state"] = ("pending_verification" if unchecked else
                                  "verified" if remaining and all(row["status"] == "Supported" for row in remaining) else
                                  "needs_review" if remaining else "insufficient_evidence")
    return removed


def verification_summary(project, removed, run_id, failed_batches=0):
    bodies = {row["id"]: row.get("body", "") for row in project.get("sections", [])}
    live = [row for row in project.get("claims", []) if row.get("text") and row["text"] in bodies.get(row.get("sectionId"), "")]
    counts = {}
    for row in live:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    unchecked = counts.get("Not checked", 0)
    previous = project.get("verification") or {}
    history = (previous.get("removed") or [])[-40:]
    empty = [row["title"] for row in project.get("sections", [])
             if not row.get("body", "").strip() and section_role(row["title"]) not in {"references"}]
    project["verification"] = {
        "status": "incomplete" if unchecked or failed_batches else "complete", "runId": run_id, "counts": counts,
        "removed": history + removed, "emptySections": empty, "failedBatches": failed_batches,
    }
    return project["verification"]


def build_references(project, papers):
    """Bibliography entries for sources whose claims remain in the manuscript and passed verification."""
    approved = {row["id"]: row for row in project.get("candidates", []) if row.get("id") in project.get("approved", [])}
    bodies = {row["id"]: row.get("body", "") for row in project.get("sections", [])}
    order = []
    for claim in project.get("claims", []):
        if (claim.get("status") in KEEP_STATUSES and claim.get("sourceId") in approved
                and claim.get("text") and claim["text"] in bodies.get(claim.get("sectionId"), "")
                and claim["sourceId"] not in order):
            order.append(claim["sourceId"])
    entries, unverified = [], 0
    for source_id in order:
        source = approved[source_id]
        identity = (papers.get(source.get("paperId")) or {}).get("publication_identity") or {}
        if identity.get("status") not in VERIFIED_IDENTITIES:
            unverified += 1
        entries.append({"sourceId": source_id, "text": reference_entry(identity, source),
                        "verified": identity.get("status") in VERIFIED_IDENTITIES})
    return entries, unverified


def write_references(project, papers, run_id):
    entries, unverified = build_references(project, papers)
    text = "\n".join(f"[{index}] {row['text']}" + ("" if row["verified"] else " (publication metadata not yet verified)")
                     for index, row in enumerate(entries, 1))
    project["references"] = entries
    for section in project.get("sections", []):
        if section_role(section["title"]) != "references":
            continue
        previous = section.get("generated") or {}
        if section.get("body", "").strip() and previous.get("state") != "references":
            return {"status": "author_content_preserved", "count": len(entries)}
        section["body"] = text
        section["generated"] = {"runId": run_id, "state": "references"}
        return {"status": "written", "count": len(entries), "unverified": unverified}
    return {"status": "no_references_section", "count": len(entries), "unverified": unverified}
