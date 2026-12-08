"""Bounded, source-scoped evidence preparation for automatic originality revisions."""

import re
import unicodedata

from .assertion_checks import _units, assertion_issues, assertion_parts, strip_author_year
from .claim_verification import _proposition_terms, certainty_overstated, has_proposition_overlap, overgeneralized
from .manuscript_engine import claim_passages
from .orchestra_agents import _numbered_extracts
from .orchestra_materials import build_context, version
from .originality import sentences
from .revision_gate import numbers, terms


PASSAGE_CHARS = 850  # The Studio writer and verifier must see the exact window checked here.
_EXPERIMENT = re.compile(r"\b(?i:experiment|study|trial|cohort)\s+(?:[A-Z]\d*|\d+[A-Z]?)\b")
_CONDITION = re.compile(
    r"\b(?:under|during|using|trained on|evaluated on|tested on|measured in)\s+([^,.();]{3,90})", re.I
)


def _normal(text):
    return unicodedata.normalize("NFKC", text).translate(str.maketrans("‐‑‒–", "----"))


def evidence_gaps(claim, excerpt, profile=("", "")):
    """Conservative preflight. Passing it never confers Supported status on a new claim."""
    claim, excerpt = _normal(claim), _normal(excerpt)
    statement = strip_author_year(claim)
    gaps = set()
    if not numbers(statement) <= numbers(excerpt):
        gaps.add("missing_numerical_value_or_unit")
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


def linked_bundle(claim, passages, profile=("", "")):
    """Map separate assertions to passages sharing one explicit experiment identifier."""
    parts = [part for part, _ in assertion_parts(claim)]
    anchor_set = _anchors(claim)
    if len(parts) < 2 or len(anchor_set) != 1:
        return [], [], []
    anchor = next(iter(anchor_set))
    eligible = [(row, excerpt) for row, excerpt in passages if _anchors(excerpt) == {anchor}]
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
                if (expected and actual and not expected & actual and _anchors(quote) == {anchor}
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
    if evidence_gaps(claim, " ".join(row["text"] for row in chosen.values()), profile):
        return [], coverage, conflicts
    return list(chosen.values()), coverage, conflicts


def _chunk_passage(chunk, paper_id, source_id):
    return {"id": f"{paper_id}:{chunk.chunk_index}:{chunk.content_hash}", "text": chunk.text,
            "sourceId": source_id, "locator": str(chunk.page_number if chunk.page_number > 0 else chunk.section),
            "sourceFormat": "pdf" if chunk.page_number > 0 else "xml"}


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
            continue
        profile = profiles.get(source_id, ("", ""))
        candidates = ((row, row["text"][:PASSAGE_CHARS]) for row in stored)
        row, excerpt, gaps = _best_window(claim["text"], profile, candidates)
        bundle = []
        if gaps:
            result["stored_rules"] = gaps
            indexed = _indexed_passages(ingestion, owner, snapshot, paper_id, papers[paper_id], claim, stored)
            alternatives = ((candidate, window) for candidate in indexed for window in dict.fromkeys(_windows(candidate["text"])))
            alternative, alternative_text, alternative_gaps = _best_window(claim["text"], profile, alternatives)
            if alternative and len(alternative_gaps) <= len(gaps):
                row, excerpt, gaps = alternative, alternative_text, alternative_gaps
                result["retrieval"] = "indexed"
        if gaps and len(_anchors(claim["text"])) == 1 and len(assertion_parts(claim["text"])) > 1:
            linked = {row["id"]: row for row in stored}
            # Cover non-adjacent locations without requesting new embeddings.
            for offset in range(0, min(int(papers[paper_id].get("chunk_count") or 0), 64), 16):
                for chunk in ingestion.vectors.preview(owner, paper_id, offset=offset, limit=16):
                    if chunk.page_number > 0 or chunk.section:
                        passage = _chunk_passage(chunk, paper_id, source_id)
                        linked[passage["id"]] = passage
            windows = [(candidate, window) for candidate in linked.values() for window in dict.fromkeys(_windows(candidate["text"]))
                       if _anchors(window) == _anchors(claim["text"])]
            bundle, components, conflicts = linked_bundle(claim["text"], windows, profile)
            result.update(components=components, conflicts=conflicts)
            if bundle:
                result["retrieval"] = "indexed_bundle"
                gaps = []
            elif conflicts:
                gaps = ["conflicting_experiment_evidence"]
        result["rules"] = gaps
        if not gaps:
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
        gaps = evidence_gaps(claim, excerpt, profile)
        if not gaps:
            return row, excerpt, gaps
        if not best[0] or len(gaps) < len(best[2]):
            best = row, excerpt, gaps
    return best
