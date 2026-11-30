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


def near_duplicate(text, existing, threshold=.7, contained=.8):
    """True when a sentence repeats another: high overall overlap, or most of the shorter one is contained."""
    own = _tokens(text)
    if not own:
        return False
    for other in existing:
        if not other:
            continue
        shared = len(own & other)
        if shared / len(own | other) >= threshold or (min(len(own), len(other)) >= 6 and shared / min(len(own), len(other)) >= contained):
            return True
    return False


# Citation markers copied from a source passage point into that paper's bibliography, not this manuscript's.
_COPIED_CITATION = re.compile(r"\s*(?:\[\d+(?:\s*[,–-]\s*\d+)*\](?:\s*,\s*\[\d+(?:\s*[,–-]\s*\d+)*\])*"
                              r"|\((?:[A-Z][\w'’-]+(?: et al\.)?(?:,| and| &)? )+(?:19|20)\d{2}[a-z]?(?:;\s*[^()]{0,60}?(?:19|20)\d{2}[a-z]?)*\))")
# A source's own authorial voice ("we", "our survey", "this study") must not become this manuscript's voice.
_SOURCE_VOICE = re.compile(r"(?<![\w-])(?:[Ww]e|[Oo]urs?|us)(?![\w-])|^(?:[Tt]his|[Tt]he present|[Tt]he current) (?:[\w-]+ ){0,2}?(?:study|paper|survey|review|work|article|research|meta-analysis|analysis)\b|"
                           r"\b[Ii]n (?:this|the present|the current) (?:study|paper|survey|review|work|article)\b|"
                           r"\b[Tt]he current (?:study|paper|survey|review|work|article|research)(?:'s|’s)?\b|"
                           r"\b(?:for|of|in) this (?:study|paper|survey|review|work|article|research)\b|"
                           # "The paper shows..." reads as this manuscript; a source must be named or described.
                           r"^The (?:paper|article|introduction|authors?|abstract)\b")
# Writing-process phrases ("as noted in the passage") describe the prompt, not the literature.
_PROCESS_PHRASE = re.compile(r",?\s*(?:as (?:noted|stated|mentioned|indicated|described|reported|shown|outlined|discussed) "
                             r"(?:in|by) the (?:passage|extract|excerpt|source text|introduction|paper|article|study|review|text)s?|"
                             r"according to the (?:passage|extract|excerpt)s?|as indicated by the [^,.;]{3,80})"
                             r"(?=[\s.,;:!?]|$)", re.I)
# Text copied from a PDF with its layout: a sentence break followed by a lower-case word, a glued heading in capitals,
# a running head, or a figure caption. Such a "sentence" may match its source exactly and still be unreadable.
_LAYOUT_DEBRIS = re.compile(r"[a-z]{2}\. [a-z]{3,}|\b[A-Z]{3,}(?:\s+(?:AND\s+|OF\s+)?[A-Z]{3,})+\b|\b(?:Figure|Fig\.|Table)\s*\d+\s*[:.]|"
                            r"(?<=[a-z,]\s)\d+(?:\.\d+)+\s+[A-Z][a-z]+|\b(?:[A-Z][a-z]+ ){3,}[A-Z][a-z]+ [A-Z][a-z]+ (?:are|is|was|were|have|has)\b")
_META_REFERENCE = re.compile(r"(?i:\bthe (?:passage|extract|excerpt)s?\b)|(?i:\b(?:passage|extract|excerpt)s? [a-z]?\d+\b)|"
                             r"\b(?:according to|in|from|see) [pekc]\d{1,3}\b|"
                             r"\b(?:in|see) (?:Section|Sec\.|Table|Figure|Fig\.|Appendix|Eq\.|Equation) ?[A-Z]?\d|\b(?:[Ss]tudies|[Rr]esearch|[Ww]ork) (?:of|on) X\b|\bX found\b")


# A sentence whose subject is a bare pronoun cannot be attributed once it stands alone or follows a removed one.
_PRONOUN_SUBJECT = re.compile(r"^(?:It|They|He|She|Its|Their|His|Her)\b")
# Additive connectives make no sense as the first words of a section.
_OPENING_CONNECTIVE = re.compile(r"^(?:Additionally|Furthermore|Moreover|In addition|Also|Similarly|Likewise),\s+")


def tidy_section_opening(project, section):
    """Drop an additive connective from a section's first sentence and keep its claim mapping in step.

    Only the connective is removed, so the statement and its verification are unchanged: the claim's text
    and hash move together, and a claim already checked keeps its checked state.
    """
    body = section.get("body", "")
    match = _OPENING_CONNECTIVE.match(body)
    if not match:
        return
    for claim in project.get("claims", []):
        if claim.get("sectionId") == section["id"] and claim.get("text") and body.startswith(claim["text"]):
            rest = claim["text"][match.end():]
            if not rest:
                return
            revised = rest[0].upper() + rest[1:]
            section["body"] = revised + body[len(claim["text"]):]
            checked = claim.get("checkedHash") and claim.get("checkedHash") == claim.get("hash")
            claim["text"] = revised
            claim["hash"] = claim_hash(revised, claim.get("passageId"))
            if checked:
                claim["checkedHash"] = claim["hash"]
            return


_HEADING_JOINERS = {"for", "and", "of", "in", "the", "to", "with", "on", "a", "an", "&", "-", "–"}


def glued_heading(text):
    """True when a PDF heading runs into the sentence ("... Detection and Prevention Crop diseases are ...")."""
    capitals = 0
    for word in text.split():
        bare = word.strip("()[],:;.")
        if not bare:
            continue
        if bare[0].isupper():
            capitals += 1
        elif bare.casefold() not in _HEADING_JOINERS:
            break
    return capitals >= 5


def clean_generated_sentence(text):
    """Remove copied citation markers and writing-process phrases. Returns (text, problem) where problem names a
    rejected sentence: one in a source's own voice, or one that still talks about the prompt (a placeholder such
    as "Studies of X" copied from an instruction, or "the passage")."""
    text = " ".join(_COPIED_CITATION.sub("", text).split())
    text = _PROCESS_PHRASE.sub("", text)
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    if _SOURCE_VOICE.search(text):
        return text, "source_voice"
    if _META_REFERENCE.search(text) or _PRONOUN_SUBJECT.match(text) or _LAYOUT_DEBRIS.search(text) or glued_heading(text):
        return text, "meta_reference"
    return text, None


def existing_sentence_tokens(project, exclude_section=None):
    rows = []
    for section in project.get("sections", []):
        if section["id"] == exclude_section:
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", section.get("body", "")):
            if sentence.strip():
                rows.append(_tokens(sentence))
    return rows


def paragraphs(sentences, sources=None, size=4, longest=6):
    """Group sentences into paragraphs. With sources, a paragraph closes where the discussion moves to a
    different source after at least three sentences, so related statements stay together."""
    if not sources:
        groups = [sentences[index:index + size] for index in range(0, len(sentences), size)]
        return "\n\n".join(" ".join(group) for group in groups)
    groups, current, previous = [], [], None
    for sentence, source in zip(sentences, sources):
        if current and (len(current) >= longest or (len(current) >= 3 and source != previous)):
            groups.append(current)
            current = []
        current.append(sentence)
        previous = source
    if current:
        if groups and len(current) == 1:
            groups[-1].append(current[0])
        else:
            groups.append(current)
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
    # Confirm the run is still active immediately before writing. A cancelled run must not save a
    # section it finished after the cancel, or the project would move past the version the run can resume from.
    if not await app.state.orchestra_runs.advance_version(job, record["version"]):
        raise WritingProviderError("run_cancelled")
    try:
        version = await repository.save(job["owner"], job["project"], record["version"], project)
    except (ProjectConflict, ProjectDeleted):
        raise WritingProviderError("research_context_changed") from None
    if not await app.state.orchestra_runs.advance_version(job, version):
        raise WritingProviderError("run_cancelled")
    job["project_version"] = version
    return outcome


# A Limitations sentence must state a limitation; advantages and summaries belong elsewhere.
LIMITATION_CUE = re.compile(r"\b(?:limit\w*|constrain\w*|challeng\w*|drawback\w*|shortcoming\w*|lack\w*|insufficient|"
                             r"bias\w*|uncertain\w*|cannot|could not|did not|does not|do not|not (?:yet|able|always|clear)|"
                             r"barrier\w*|difficult\w*|restrict\w*|only|small sample|generali[sz]\w*|confound\w*|"
                             r"incomplete|inconsistent|unclear|risk\w*|concern\w*|cost\w*|requires?)\b", re.I)


def mark_section_insufficient(project, section_id, run_id, missing):
    """Leave an empty section marked as lacking evidence, naming what is missing (never overwrites text)."""
    section = next((row for row in project.get("sections", []) if row["id"] == section_id), None)
    if section is None:
        return {"status": "section_removed"}
    if section.get("body", "").strip():
        return {"status": "author_content_preserved"}
    section["generated"] = {"runId": run_id, "state": "insufficient_evidence", "missing": [missing]}
    return {"status": "insufficient_evidence", "sentences": 0}


def write_generated_section(project, section_id, draft, run_id, *, kind="draft", summary=False, purpose=None):
    """Insert a generated draft into an empty section and record its claim mappings.

    Returns a summary. Never overwrites author-written text.
    """
    section = next((row for row in project.get("sections", []) if row["id"] == section_id), None)
    if section is None:
        return {"status": "section_removed", "sentences": 0}
    if section.get("body", "").strip():
        return {"status": "author_content_preserved", "sentences": 0}
    evidence = {row["alias"]: row for row in draft.get("evidence", [])}
    # An abstract or conclusion restates the body by design: only near-verbatim copies of it are rejected.
    existing = existing_sentence_tokens(project, section_id)
    elsewhere = existing if summary else []
    existing = [] if summary else existing
    kept, duplicates, claims, fragments, voice, meta, off_purpose = [], 0, [], 0, 0, 0, 0
    for claim in draft.get("claims", []):
        text, problem = clean_generated_sentence(claim["text"])
        if claim.get("deterministic") and claim.get("kind") == "framing":
            text, problem = " ".join(claim["text"].split()), None  # CiteWise's own framing of this manuscript
        if not text:
            continue
        if problem == "source_voice":
            voice += 1  # The writer adopted the source's first-person voice; the sentence would misattribute it.
            continue
        if problem:
            meta += 1  # The sentence talks about the prompt ("the passage", a copied placeholder), not the literature.
            continue
        if not complete_sentence(text):
            fragments += 1  # Incomplete sentences copied from a passage window are never saved.
            continue
        if purpose == "limitations" and claim.get("kind") != "framing" and not LIMITATION_CUE.search(text):
            off_purpose += 1  # A Limitations section lists limitations, not advantages.
            continue
        if near_duplicate(text, existing) or (elsewhere and near_duplicate(text, elsewhere, .85, .95)):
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
            # Verification reads the original source passages only, never generated text used as writing context.
            "passage": source_text(source)[:1200] if source else "",
            "evidencePassages": [{"id": row["id"], "sourceId": row["source_id"], "locator": locator_of(row),
                                  "sourceFormat": row.get("source_format"),
                                  "text": source_text(row)[:850]} for row in sources],
            "identity": source.get("identity") if source else None,
            "sourceFormat": source.get("source_format") if source else None, "evidenceVersion": source.get("version") if source else None,
            "hash": claim_hash(text, source["id"] if source else None),
        })
    if kind == "draft":
        claims = [row for row in claims if row["status"] != "Insufficient evidence"]
        kept = [row["text"] for row in claims]
    if purpose == "comparative" and len({row["sourceId"] for row in claims if row["passageId"]}) < 2:
        # Statements drawn from one source are not a comparison; say what is missing instead.
        off_purpose += len(claims)
        claims, kept = [], []
        section["body"] = ""
        project["claims"] = [row for row in project.get("claims", []) if row.get("sectionId") != section_id]
        section["generated"] = {"runId": run_id, "state": "insufficient_evidence",
                                "missing": ["Comparable evidence from at least two indexed sources"]}
        return {"status": "insufficient_evidence", "sentences": 0, "duplicates_removed": duplicates,
                "fragments_removed": fragments, "source_voice_removed": voice, "meta_removed": meta,
                "off_purpose_removed": off_purpose, "rejected_segments": draft.get("rejected_segments", 0)}
    section["body"] = paragraphs(kept, [row["sourceId"] for row in claims] if len(claims) == len(kept) else None)
    section["generated"] = {"runId": run_id, "state": "pending_verification" if any(
        row["status"] == "Not checked" for row in claims) else "draft"}
    # What the writer reported it could not support: shown to the author instead of being guessed.
    # Short descriptions only: long sentences in "missing" are misplaced section text, not a gap description.
    missing = [text for item in draft.get("missing", []) if (text := " ".join(str(item).split())) and len(text) <= 160
               and len(text.split()) <= 15 and not re.search(r"\bet al\b|\b(?:passage|extract|excerpt)s?\b", text, re.I)
               and not (text.endswith(".") and len(text.split()) >= 9)][:4]  # a full sentence is section text, not a gap
    if summary and kept and not any(row["passageId"] for row in claims):
        # Only framing survived: say so instead of presenting the summary as finished.
        section["generated"]["state"] = "insufficient_evidence"
        missing = ["An evidence-backed synthesis of the main findings", *missing][:4]
    if missing:
        section["generated"]["missing"] = missing
    project["claims"] = [row for row in project.get("claims", []) if row.get("sectionId") != section_id] + claims
    tidy_section_opening(project, section)
    return {"status": "written" if kept else "insufficient_evidence", "sentences": len(kept),
            "duplicates_removed": duplicates, "fragments_removed": fragments, "source_voice_removed": voice,
            "meta_removed": meta, "off_purpose_removed": off_purpose,
            "rejected_segments": draft.get("rejected_segments", 0)}


def source_text(row):
    return row.get("passage") or row["text"]


def locator_of(row):
    return str(row.get("page") or row.get("section") or "")


def claim_passages(claim):
    """Every source passage a claim cites. Older claims carry only their primary passage."""
    rows = [row for row in claim.get("evidencePassages") or [] if isinstance(row, dict) and row.get("id") and row.get("text")]
    if not rows and claim.get("passageId") and claim.get("passage"):
        rows = [{"id": claim["passageId"], "sourceId": claim.get("sourceId"), "locator": claim.get("locator") or "",
                 "text": claim["passage"]}]
    return rows


def complete_sentence(text):
    return bool(re.match(r"^[A-Z0-9\"“(]", text) and re.search(r"[.!?][\"”)]?$", text))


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
        section = next((row for row in project["sections"] if row["id"] == claim.get("sectionId")), None)
        revised = outcome.get("revisedText")
        if revised and section and claim["text"] in section["body"] and claim.get("origin") == GENERATED:
            others = existing_sentence_tokens({"sections": [{**section, "body": section["body"].replace(claim["text"], "", 1)},
                                                            *[row for row in project["sections"] if row is not section]]})
            if not near_duplicate(revised, others):
                section["body"] = section["body"].replace(claim["text"], revised, 1)
                claim.update(revisedFrom=claim["text"], text=revised)
            else:
                outcome = {**outcome, "status": outcome.get("originalStatus") or "Unsupported", "reason": "revision_duplicates_text"}
        replacement = outcome.get("replacementPassage")
        if replacement and outcome["status"] == "Supported":
            claim["evidencePassages"] = [replacement]
            claim["passageIds"] = [replacement["id"]]
            claim.update(identity=replacement["identity"], sourceFormat=replacement["sourceFormat"],
                         evidenceVersion=replacement["version"])
        supporting = next((row for row in claim_passages(claim) if row["id"] == outcome.get("passageId")), None)
        if supporting and supporting["id"] != claim.get("passageId"):
            claim.update(passageId=supporting["id"], sourceId=supporting.get("sourceId") or claim.get("sourceId"),
                         locator=supporting.get("locator") or claim.get("locator"))
        claim["hash"] = claim_hash(claim["text"], claim.get("passageId"))
        claim.update(status=outcome["status"], reason=outcome.get("reason"), checkedHash=claim["hash"],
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
        if any(row["sectionId"] == section["id"] for row in removed):
            tidy_section_opening(project, section)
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


def _subject(topic):
    """The topic as a sentence object: plain sentence case is lowered, Title Case titles and acronyms are kept."""
    topic = " ".join((topic or "").split()).rstrip(".")
    words = [word for word in topic.split() if word[:1].isalpha()]
    title_case = len(words) > 1 and sum(word[0].isupper() for word in words) / len(words) > .5
    if title_case and len(words) > 6:
        return f"the topic “{topic}”"  # A full Title Case title reads as a title, not as running text.
    first = topic.split(" ", 1)[0]
    if not title_case and first[:1].isupper() and first[1:] == first[1:].lower():
        topic = topic[0].lower() + topic[1:]
    return topic


def cited_source_count(project):
    """Distinct approved sources behind statements that remain in the body and passed verification."""
    bodies = {row["id"]: row.get("body", "") for row in project.get("sections", [])}
    return len({claim["sourceId"] for claim in project.get("claims", []) if claim.get("status") in KEEP_STATUSES
                and claim.get("sourceId") and claim.get("text") and claim["text"] in bodies.get(claim.get("sectionId"), "")})


def frame_summary(project, draft, purpose, review=True):
    """Add the deterministic framing an abstract or conclusion needs around the model's evidence synthesis.

    The added sentences state only recorded facts about this manuscript (its topic, how many cited sources
    remain after verification, that a narrative review was not systematically screened) or label a recorded
    open question as a potential direction. They carry no source, are stored as ``Framing``, and are never
    counted as verified findings.
    """
    framing = lambda text: {"claim_id": f"frame-{uuid4().hex[:8]}", "kind": "framing", "text": text, "passages": [],
                            "deterministic": True}
    topic = " ".join((project.get("topic") or project.get("title") or "").split())
    sources = cited_source_count(project)
    lead, closing = [], []
    if purpose == "abstract" and topic:
        kind = "review" if review else "paper"
        if topic.endswith("?"):
            lead.append(framing(f"This {kind} examines the published evidence on the question: {topic}"))
        else:
            lead.append(framing(f"This {kind} examines published evidence on {_subject(topic)}."))
        if review and sources:
            lead.append(framing(f"It synthesizes statements from {sources} publication{'s' if sources != 1 else ''} whose "
                                "full text was accessible and indexed, identified through academic metadata searches."))
            closing.append(framing("Because the literature was not systematically screened and only accessible full texts "
                                   "were used, these findings are indicative rather than exhaustive."))
    if purpose == "conclusion":
        question = next((text for gap in project.get("gaps", []) if isinstance(gap, dict)
                         and (text := " ".join(str(gap.get("description") or "").split())).endswith("?")
                         and 20 <= len(text) <= 220), None)
        if question:
            closing.append(framing(f"A potential direction for further research is the open question: {question}"))
    return {**draft, "claims": lead + list(draft.get("claims", [])) + closing}
