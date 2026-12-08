"""Bounded, source-scoped evidence preparation for automatic originality revisions."""

import re
import unicodedata

from .assertion_checks import _units, assertion_issues, assertion_parts, strip_author_year
from .claim_verification import _proposition_terms, certainty_overstated, has_proposition_overlap, overgeneralized
from .manuscript_engine import claim_passages
from .orchestra_agents import _numbered_extracts
from .orchestra_materials import build_context, version
from .originality import sentences
from .pdf_processing import EXPERIMENT_HEADING
from .revision_gate import numbers, terms


PASSAGE_CHARS = 850  # The Studio writer and verifier must see the exact window checked here.
_EXPERIMENT = re.compile(rf"\b(?:{EXPERIMENT_HEADING.pattern})\b")
_CONDITION = re.compile(
    r"\b(?:under|during|using|trained on|evaluated on|tested on|measured in)\s+([^,.();]{3,90})", re.I
)

_REPORTED_PERCENT = re.compile(r"(?<![\w-])([A-Za-z][A-Za-z-]*)\s*=\s*(\d+(?:\.\d+)?)\s*%")
_PERCENT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%")


def _mispaired_percentage(statement, excerpt):
    """Reject an explicit competing condition/value pair in a single-percentage claim."""
    stated = _PERCENT.findall(statement)
    if len(stated) != 1:
        return False
    conditions = {}
    for label, value in _REPORTED_PERCENT.findall(excerpt):
        conditions.setdefault(label.casefold(), set()).add(value)
    mentioned = [values for label, values in conditions.items()
                 if re.search(rf"(?<![\w-]){re.escape(label)}(?![\w-])", statement, re.I)]
    return len(mentioned) == 1 and mentioned[0] != {stated[0]}


def _normal(text):
    return unicodedata.normalize("NFKC", text).translate(str.maketrans("‐‑‒–", "----"))


def evidence_gaps(claim, excerpt, profile=("", "")):
    """Conservative preflight. Passing it never confers Supported status on a new claim."""
    claim, excerpt = _normal(claim), _normal(excerpt)
    statement = strip_author_year(claim)
    gaps = set()
    if not numbers(statement) <= numbers(excerpt):
        gaps.add("missing_numerical_value_or_unit")
    if _mispaired_percentage(statement, excerpt):
        gaps.add("conflicting_condition_value")
    if not _units(statement) <= _units(excerpt):
        gaps.add("missing_measurement_unit")
    excerpt_words = re.sub(r"[^\w]+", " ", excerpt.casefold())
    if any(not re.search(rf"(?<!\w){re.escape(term.replace('-', ' '))}(?!\w)", excerpt_words)
           for term in terms(statement)):
        gaps.add("missing_method_or_named_term")
    if any(not _proposition_terms(condition) <= _proposition_terms(excerpt)
           for condition in _CONDITION.findall(statement)):
        gaps.add("missing_experimental_condition")
    extracts = [quote for _, quote in _numbered_extracts([{"id": "source", "text": excerpt}], 480).values()]
    if any(not any(has_proposition_overlap(part, [quote]) for quote in extracts)
           for part, _ in assertion_parts(statement)):
        gaps.add("missing_finding")
    gaps.update(reason for _, reason in assertion_issues(claim, [], [excerpt], *profile))
    if certainty_overstated(statement, extracts) or overgeneralized(statement, extracts):
        gaps.add("missing_qualification")
    return sorted(gaps)


def _windows(text):
    """Use contiguous extractive windows with the original chunk ID and page."""
    yield text[:PASSAGE_CHARS].strip()
    spans = sentences(text)
    for index, (start, _) in enumerate(spans):
        for _, end in spans[index:index + 3]:
            if end - start > PASSAGE_CHARS:
                break
            yield text[start:end].strip()


def _anchors(text):
    return {" ".join(match.group().casefold().split()) for match in _EXPERIMENT.finditer(text)}


def _experiment_matches(row, excerpt, anchor):
    tagged = _anchors(row.get("experiment") or "")
    explicit = _anchors(excerpt)
    return explicit == {anchor} and (not tagged or tagged == {anchor}) or not explicit and tagged == {anchor}


def _scoped_gaps(claim, row, excerpt, profile):
    anchors = _anchors(claim)
    if len(anchors) == 1 and _experiment_matches(row, excerpt, next(iter(anchors))) and not _anchors(excerpt):
        # The heading defines scope for retrieval. The excerpt sent to the
        # verifier and displayed to the reader remains original source text.
        claim = re.sub(r"^In\s+", "", claim, flags=re.I)
        claim = _EXPERIMENT.sub("", claim).lstrip(", ")
    return evidence_gaps(claim, excerpt, profile)


def linked_bundle(claim, passages, profile=("", "")):
    """Map separate assertions to passages sharing one explicit experiment identifier."""
    parts = [part for part, _ in assertion_parts(claim)]
    anchor_set = _anchors(claim)
    if len(parts) < 2 or len(anchor_set) != 1:
        return [], [], []
    anchor = next(iter(anchor_set))
    eligible = [(row, excerpt) for row, excerpt in passages if _experiment_matches(row, excerpt, anchor)]
    if not eligible or len({row["sourceId"] for row, _ in eligible}) != 1:
        return [], [], []
    # Conflicting evidence on the same numeric assertion in the same experiment.
    conflicts = []
    for index, part in enumerate(parts, 1):
        measures = _EXPERIMENT.sub("", part)
        expected = numbers(measures)
        for row, excerpt in eligible:
            for _, quote in _numbered_extracts([{"id": "source", "text": excerpt}], 480).values():
                observed = _EXPERIMENT.sub("", quote)
                actual = numbers(observed)
                if (expected and actual and not expected & actual and _experiment_matches(row, quote, anchor)
                        and has_proposition_overlap(measures, [observed]) and has_proposition_overlap(observed, [measures])
                        and {unit for _, unit in _units(measures)} & {unit for _, unit in _units(observed)}):
                    conflicts.append({"component": f"finding_{index}", "passage_id": row["id"], "locator": row["locator"]})
    chosen, coverage = {}, []
    for index, part in enumerate(parts, 1):
        # Carry the explicit experiment into a dependent clause.
        scoped_part = part if _anchors(part) else f"In {_EXPERIMENT.search(claim).group()}, {part}"
        row, excerpt, rules = _best_window(scoped_part, profile, eligible)
        component = {"component": f"finding_{index}", "status": "partial" if row and rules else "missing" if rules else "supported",
                     "rules": rules, "passages": []}
        if row:
            component["passages"].append({"passage_id": row["id"], "source_id": row["sourceId"], "locator": row["locator"]})
        coverage.append(component)
        if not rules:
            if row["id"] in chosen and chosen[row["id"]]["text"] != excerpt:
                return [], coverage, conflicts
            chosen[row["id"]] = {**row, "text": excerpt}
    if conflicts or any(row["rules"] for row in coverage) or not 2 <= len(chosen) <= 3:
        return [], coverage, conflicts
    combined = " ".join(row["text"] for row in chosen.values())
    if _scoped_gaps(claim, {"experiment": _EXPERIMENT.search(claim).group()}, combined, profile):
        return [], coverage, conflicts
    return list(chosen.values()), coverage, conflicts


def _chunk_passage(chunk, paper_id, source_id):
    return {"id": f"{paper_id}:{chunk.chunk_index}:{chunk.content_hash}", "text": chunk.text,
            "sourceId": source_id, "locator": str(chunk.page_number if chunk.page_number > 0 else chunk.section),
            "sourceFormat": "pdf" if chunk.page_number > 0 else "xml", "experiment": getattr(chunk, "experiment", None)}


def _indexed_passages(ingestion, owner, snapshot, paper_id, paper, claim, stored):
    vectors = ingestion.vectors
    seen = set()
    for row in stored:
        parts = row["id"].rsplit(":", 2)
        if len(parts) != 3 or parts[0] != paper_id or not parts[1].isdecimal():
            continue
        offset = max(0, int(parts[1]) - 1)
        for chunk in vectors.preview(owner, paper_id, offset=offset, limit=3):
            if chunk.chunk_index in seen or (chunk.page_number <= 0 and not chunk.section):
                continue
            seen.add(chunk.chunk_index)
            yield _chunk_passage(chunk, paper_id, claim["sourceId"])
    context = build_context(ingestion, owner, snapshot, {paper_id: paper}, claim["text"], "", per_paper=4)
    for row in context["evidence"]:
        if row["paper_id"] == paper_id and row["source_id"] == claim["sourceId"]:
            yield {"id": row["id"], "text": row["text"], "sourceId": row["source_id"],
                   "locator": str(row["page"] or row["section"]), "sourceFormat": row["source_format"]}


def _bounded_index(ingestion, owner, paper_id, paper, source_id):
    for offset in range(0, min(int(paper.get("chunk_count") or 0), 64), 16):
        for chunk in ingestion.vectors.preview(owner, paper_id, offset=offset, limit=16):
            if chunk.page_number > 0 or chunk.section:
                yield _chunk_passage(chunk, paper_id, source_id)


def prepare_revision_evidence(ingestion, owner, snapshot, papers, claims, profiles):
    """Find one independently citable window per saved claim, or report why none qualified."""
    approved = {row["id"]: row["paperId"] for row in snapshot["references"]}
    prepared, checks = [], []
    for claim in claims:
        source_id = claim["sourceId"]
        paper_id = approved.get(source_id)
        stored = [row for row in claim_passages(claim) if row["sourceId"] == source_id]
        result = {"claim_id": claim["id"], "retrieval": "stored", "rules": []}
        checks.append(result)
        if not stored or paper_id not in papers:
            result["rules"] = ["source_attribution_unresolved"]
            result["claim_text"] = claim["text"]
            continue
        profile = profiles.get(source_id, ("", ""))
        candidates = ((row, row["text"][:PASSAGE_CHARS]) for row in stored)
        row, excerpt, gaps = _best_window(claim["text"], profile, candidates)
        bundle, indexed, scoped_index = [], [], None
        if gaps:
            result["stored_rules"] = gaps
            def alternatives():
                for candidate in _indexed_passages(ingestion, owner, snapshot, paper_id, papers[paper_id], claim, stored):
                    indexed.append(candidate)
                    for window in dict.fromkeys(_windows(candidate["text"])):
                        yield candidate, window

            alternative, alternative_text, alternative_gaps = _best_window(claim["text"], profile, alternatives())
            if alternative and len(alternative_gaps) <= len(gaps):
                row, excerpt, gaps = alternative, alternative_text, alternative_gaps
                result["retrieval"] = "indexed"
        if gaps and len(_anchors(claim["text"])) == 1 and len(assertion_parts(claim["text"])) > 1:
            linked = {row["id"]: row for row in stored}
            # Cover non-adjacent locations without requesting new embeddings.
            scoped_index = list(_bounded_index(ingestion, owner, paper_id, papers[paper_id], source_id))
            linked.update((passage["id"], passage) for passage in scoped_index)
            anchor = next(iter(_anchors(claim["text"])))
            windows = [(candidate, window) for candidate in linked.values()
                       for window in dict.fromkeys(_windows(candidate["text"]))
                       if _experiment_matches(candidate, window, anchor)]
            context_locations = {(item["sourceId"], item["locator"]) for item in linked.values()
                                 if _anchors(item.get("experiment") or "") == {anchor}}
            if context_locations:
                result["experiment_locations"] = sorted(location for _, location in context_locations)
            bundle, components, conflicts = linked_bundle(claim["text"], windows, profile)
            result.update(components=components, conflicts=conflicts)
            if bundle:
                result["retrieval"] = "indexed_bundle"
                gaps = []
            elif conflicts:
                gaps = ["conflicting_experiment_evidence"]
        result["rules"] = gaps
        if gaps:
            result["claim_text"] = claim["text"]
            if scoped_index is None and "missing_method_or_named_term" in gaps and numbers(claim["text"]):
                # The nearest result may have dropped methodology. Look for
                # the same measurements elsewhere in this approved source.
                scoped_index = list(_bounded_index(ingestion, owner, paper_id, papers[paper_id], source_id))
            result["review_passages"] = review_passages(claim["text"], [*stored, *indexed, *(scoped_index or [])])
        else:
            paper = papers[paper_id]
            metadata = paper.get("publication_identity") or {}
            scoped = [{**item, "version": version(paper), "identity": metadata.get("status"),
                       "title": metadata.get("title") or ""} for item in (bundle or [{**row, "text": excerpt}])]
            result["passages"] = [{"passage_id": item["id"], "source_id": item["sourceId"], "locator": item["locator"]}
                                  for item in scoped]
            prepared.append({**claim, "evidencePassages": scoped})
    return prepared, checks


def _best_window(claim, profile, candidates):
    best = (None, "", ["missing_finding"])
    for row, excerpt in candidates:
        anchors = _anchors(claim)
        tagged = _anchors(row.get("experiment") or "")
        if anchors and tagged and anchors != tagged:
            continue
        gaps = _scoped_gaps(claim, row, excerpt, profile)
        if not gaps:
            return row, excerpt, gaps
        if not best[0] or len(gaps) < len(best[2]):
            best = row, excerpt, gaps
    return best


def review_passages(claim, passages, limit=2):
    """Offer bounded, exact evidence for author review without endorsing a new assertion."""
    expected = numbers(strip_author_year(claim))
    expected_terms = terms(claim)
    claim_terms = _proposition_terms(claim)
    candidates = {}
    for row in passages:
        for _, quote in _numbered_extracts([{"id": "source", "text": row["text"]}], PASSAGE_CHARS).values():
            if not has_proposition_overlap(claim, [quote]):
                continue
            shared = len(expected & numbers(quote))
            alternative_methods = terms(quote) - expected_terms
            rank = (shared, bool(shared and any("-" not in term for term in alternative_methods)),
                    len(claim_terms & _proposition_terms(quote)))
            candidates.setdefault(quote, (rank, row))
    selected = sorted(candidates, key=lambda quote: candidates[quote][0], reverse=True)[:limit]
    return [{"passage_id": candidates[quote][1]["id"], "source_id": candidates[quote][1]["sourceId"],
             "locator": candidates[quote][1]["locator"], "quote": quote} for quote in selected]


def source_passages(ingestion, owner, paper_id, paper, source_id, text, include=()):
    """Indexed passages of one approved source near the author's statement (local retrieval, no model call).

    ``include`` names passages (``paper:chunk:hash``) that must be read exactly, such as the claim's current evidence;
    one whose stored text changed is left out."""
    from .studio_writing import retrieve
    rows = {row["id"]: row for row in _bounded_index(ingestion, owner, paper_id, paper, source_id)}
    for passage_id in include:
        parts = str(passage_id).rsplit(":", 2)
        if passage_id in rows or len(parts) != 3 or parts[0] != paper_id or not parts[1].isdecimal():
            continue
        for chunk in ingestion.vectors.preview(owner, paper_id, offset=int(parts[1]), limit=1):
            passage = _chunk_passage(chunk, paper_id, source_id)
            if passage["id"] == passage_id and (chunk.page_number > 0 or chunk.section):
                rows[passage_id] = passage
    found, _, _ = retrieve(ingestion, owner, [paper], text, per_paper=6)
    for found_id, chunk in found:
        if found_id == paper_id and (chunk.page_number > 0 or chunk.section):
            passage = _chunk_passage(chunk, paper_id, source_id)
            rows.setdefault(passage["id"], passage)
    return rows


def check_statement(text, passage, profile=("", "")):
    """The same deterministic evidence rules used for generated claims, applied to an author's corrected statement.

    Returns the best matching window of the passage and the rules it fails. Passing these rules is an evidence check,
    not an independent scientific review.
    """
    _, excerpt, gaps = _best_window(text, profile, ((passage, window) for window in dict.fromkeys(_windows(passage["text"]))))
    return excerpt, gaps
