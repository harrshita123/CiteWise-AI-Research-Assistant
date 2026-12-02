"""Bounded writing context and provider-independent, evidence-first drafts."""
import re
from collections import OrderedDict
from dataclasses import asdict, dataclass
from hashlib import sha256
from threading import Lock
from time import monotonic
from typing import Protocol

from ..providers.answers import ClaimAssessment, Evidence as VerificationEvidence
from ..telemetry import event, stage
from .claim_verification import Claim as VerificationClaim, _proposition_terms, has_proposition_overlap, review_claims

SECTION_RULES = (
    (r"result|observation|measurement", "results", ""),
    (r"method|procedure|design|protocol", "methods", "methods procedures design sample materials analysis"),
    (r"literature|review|background studies|compar", "review", "previous research findings methods limitations disagreement"),
    (r"discussion|interpret|implication|limitation", "discussion", "findings limitations comparison alternative explanations"),
    (r"conclusion|contribut", "conclusion", "conclusions limitations future work supported contributions"),
    (r"reference|bibliograph", "references", ""),
)
_DISAGREEMENT = re.compile(r"\b(?:conflicting|mixed|inconsistent|contradictory) (?:findings|results|evidence)\b", re.I)


def section_kind(title):
    return next(((kind, hints) for pattern, kind, hints in SECTION_RULES if re.search(pattern, title, re.I)),
                ("introduction", "background research problem objectives foundational research"))


@dataclass(frozen=True)
class Evidence:
    id: str
    source_id: str
    paper_id: str
    identity: str
    title: str
    page: int | None
    section: str | None
    text: str
    source_format: str = "pdf"


@dataclass(frozen=True)
class WritingContext:
    section: str
    kind: str
    task: str
    topic: str
    problem: str
    objectives: str
    paper_type: str
    direction: str
    questions: str
    decisions: str
    contribution: str
    findings: str
    draft: str
    instructions: str
    outline: tuple[str, ...]
    gaps: tuple[str, ...]
    unresolved: tuple[str, ...]
    selected: str
    evidence: tuple[Evidence, ...]
    unavailable_sources: int
    recent_questions: tuple[str, ...] = ()


@dataclass(frozen=True)
class WritingUsage:
    model: str | None = None
    role: str | None = None
    simulated_calls: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    finish_reason: str | None = None


class WritingProviderError(Exception):
    def __init__(self, category):
        self.category = category
        super().__init__(category)


@dataclass(frozen=True)
class Draft:
    text: str
    claims: tuple[tuple[str, str | None], ...] = ()
    missing: tuple[str, ...] = ()
    usage: WritingUsage = WritingUsage()


class WritingAdapter(Protocol):
    name: str
    def write(self, context: WritingContext) -> Draft: ...


class SemanticVerifier(Protocol):
    name: str
    def assess(self, claims: list[VerificationClaim], evidence: list[VerificationEvidence]) -> list[ClaimAssessment]: ...


_NUMBER_WORDS = dict(zip("zero one two three four five six seven eight nine ten".split(), range(11)))
_MEASURED_WORD = re.compile(r"\b(zero|one|two|three|four|five|six|seven|eight|nine|ten)\b(?=\s+(?:seconds?|minutes?|hours?|days?|weeks?|months?|years?|participants?|patients?|samples?|percent)\b)", re.I)


def trace_claims(draft, evidence, verifier, operation):
    reference_map = {item.id: f"c{index}" for index, item in enumerate(evidence)}
    rows = []
    checks = []
    for index, (text, passage_id) in enumerate(draft.claims[:24]):
        if not text or text not in draft.text:
            continue
        source = next((item for item in evidence if item.id == passage_id), None)
        row = {"text": text, "passage_id": source.id if source else None, "source_id": source.source_id if source else None,
               "page": source.page if source else None, "status": "Not checked" if source or passage_id is None else "Unsupported",
               "reason": "unknown_passage" if passage_id is not None and not source else None}
        rows.append(row)
        if source:
            numeric_text = _MEASURED_WORD.sub(lambda match: str(_NUMBER_WORDS[match.group().lower()]), text)
            checks.append((row, VerificationClaim(f"claim-{index}", numeric_text, "pdf", [reference_map[source.id]])))
    if not verifier or not checks:
        return rows, "not_run"
    try:
        with stage("studio_claim_verification", operation_id=operation, provider=verifier.name, dispatch_count=0) as timing:
            passages = [VerificationEvidence(reference_map[item.id], item.text) for item in evidence]
            claims = [claim for _, claim in checks]
            assessed = verifier.assess(claims, passages)
            assessed_ids = {item.claim_id for item in assessed}
            reviews = review_claims([item for item in claims if item.id in assessed_ids], assessed, passages)
            statuses = {"supported": "Supported", "partially_supported": "Partially supported",
                        "contradicted": "Conflicting", "unsupported": "Unsupported"}
            by_id = {review.claim.id: review for review in reviews}
            for row, claim in checks:
                if result := by_id.get(claim.id):
                    if verifier.name == "Ollama" and result.status == "supported" and not has_proposition_overlap(
                        claim.text, [item.quote for item in result.supporting]
                    ):
                        row.update(status="Unsupported", reason="irrelevant_supporting_quote")
                        continue
                    row.update(status=statuses[result.status], reason=result.reason_code)
                    if result.supporting:
                        row["supporting_quote"] = result.supporting[0].quote
                else:
                    row["reason"] = "assessment_missing"
            timing.update(claim_count=len(checks), supported_count=sum(row["status"] == "Supported" for row in rows))
    except Exception as exc:
        if getattr(verifier, "strict_errors", False) is True:
            if isinstance(exc, WritingProviderError):
                raise
            raise WritingProviderError("claim_verification_failed") from None
        return rows, "failed"
    return rows, "completed"


class LocalWritingAdapter:
    name = "local reference preview"

    def write(self, context):
        missing = []
        if context.kind == "results":
            if not context.findings:
                return Draft("[Add your measured results, dataset details, and analysis before drafting this section.]",
                             missing=("Author-provided results",))
            return Draft("Results to organize (provided by you; check against your dataset):\n" + context.findings,
                         missing=("Check measurements and analysis against the underlying data",))
        if context.kind == "references":
            return Draft("[Insert bibliographic entries from the approved sources and check your required citation style.]")
        if context.kind in {"discussion", "conclusion"} and not context.findings:
            missing.append("Author-provided findings")
        if context.kind == "methods" and not context.decisions:
            missing.append("Your approved study design and procedures")
        if not context.evidence:
            missing.append("Relevant inspected PDF passages")
        lines = []
        if context.task == "Check claims and citations":
            lines.append("[Review the draft against the retrieved passages. Semantic support has not been established.]")
        elif context.task in {"Improve writing", "Suggest a revision"} and (context.selected or context.draft):
            lines.append("[Revise for clarity while preserving meaning and checking each factual statement against its source.]")
        elif context.task == "Compare research papers":
            lines.append("[Compare each study's scope, methods, and reported outcomes. Record the independent page reference for each comparison.]")
        elif context.task == "Find related sources":
            lines.append("[Inspect the passages below for relevance. Use academic discovery to find additional publications.]")
        elif context.task in {"Explain selected text", "Ask about selected text"}:
            lines.append("[Identify the term or claim in the selected text. Look for its definition or supporting observation in the passages below.]")
        else:
            structure = {
                "introduction": "Introduce the problem, establish the scope from relevant sources, and state your research question.",
                "review": "Group prior work by theme or method. Compare evidence and record open questions.",
                "methods": "Describe your approved design, materials, procedure, and analysis. Cite methodological precedents separately.",
                "discussion": "Interpret your findings alongside prior evidence. Discuss alternative explanations and limitations.",
                "conclusion": "Summarize established contributions, limits, and future work.",
            }
            lines.append("[" + structure[context.kind] + "]")
        if context.kind == "methods" and context.decisions:
            lines.extend(("", "Your design notes: " + context.decisions))
        if context.kind in {"discussion", "conclusion"} and context.findings:
            lines.extend(("", "Findings you recorded: " + context.findings))
        if context.objectives:
            lines.extend(("", "Your objective: " + context.objectives))
        if missing:
            lines.extend(("", "Still needed: " + "; ".join(missing) + "."))
        return Draft("\n".join(lines), missing=tuple(missing))


_cache = OrderedDict()
_cache_lock = Lock()


def retrieve(ingestion, owner, papers, query, *, per_paper=3):
    if not papers:
        return [], 0, False
    # Only versioned indexes are eligible for reuse.
    versions = tuple((paper["_id"], paper.get("file_hash"), str(paper.get("updated_at")), paper.get("chunk_count"),
                      paper.get("embedding_model")) for paper in papers)
    key = (ingestion, owner, versions, per_paper, sha256(query.encode()).hexdigest()) if all(item[1] and item[2] != "None" for item in versions) else None
    now = monotonic()
    if key:
        with _cache_lock:
            hit = _cache.get(key)
            if hit and now - hit[0] < 180:
                _cache.move_to_end(key)
                return hit[1], 0, True
    try:
        embedding = ingestion.embeddings.embed([query])[0]
    except Exception:
        return [], len(papers), False
    by_paper, failures = [], 0
    for paper in papers:
        try:
            candidates = ingestion.vectors.search(owner, paper["_id"], embedding, per_paper * 2, question=query)
            rows = [row for row in candidates if not is_bibliography(row.section, row.text)][:per_paper]
            by_paper.append((paper["_id"], rows))
        except Exception:
            failures += 1
    # Round-robin keeps several sources available for comparison.
    rows = [(paper_id, chunks[index]) for index in range(per_paper) for paper_id, chunks in by_paper
            if index < len(chunks)][:max(12, per_paper * min(4, len(papers)))]
    if key and not failures:
        with _cache_lock:
            _cache[key] = (now, rows)
            _cache.move_to_end(key)
            if len(_cache) > 128:
                _cache.popitem(last=False)
    return rows, failures, False


_REFERENCE_HEADING = re.compile(r"^(?:\d+(?:\.\d+)*[.\s]+)?(?:references|bibliography|works cited|literature cited|"
                                r"références|referencias|reference list|cited literature)(?:\s*[:.]?$|\s*:\s)", re.I)
# Signals typical of bibliography entries rather than running prose.
_ENTRY_SIGNALS = (
    re.compile(r"\b\d{1,4}\s*\(\s*\d{1,4}\s*\)\s*[:,]\s*\d+"),             # 12(3): 45 volume(issue): pages
    re.compile(r"\bpp?\.\s*\d+\s*[-–]\s*\d+"),                               # pp. 45-67
    re.compile(r"\bdoi\s*[:.]|doi\.org/|\b10\.\d{4,9}/\S+", re.I),          # DOIs
    re.compile(r"(?:^|\n)\s*\[\d{1,3}\]\s+[A-Z]"),                           # [12] Author
    re.compile(r"\b(?:Proc\.|Proceedings of|In Proceedings|J\.\s?[A-Z]|Vol\.|vol\.|arXiv preprint|Trans\.)"),
    re.compile(r"\b[A-Z][a-z'\-]+,\s(?:[A-Z]\.\s?){1,3}(?:,|&|and)"),       # Smith, J. A., / Smith, J. &
    re.compile(r"\b[A-Z][a-z'\-]+,\s(?:[A-Z]\.\s?-?){1,3};"),                # Smith, J.; Lee, K.;
    re.compile(r"\[(?:CrossRef|PubMed|Google Scholar|Web of Science)\]", re.I),  # linked-reference markers
    re.compile(r"\b(?:19|20)\d{2},\s*\d{1,4},\s*\d{2,}"),                     # 2022, 10, 1073914 (year, volume, article)
)
_YEAR_ENTRY = re.compile(r"\(\s*(?:19|20)\d{2}[a-z]?\s*\)\s*\.|\b(?:19|20)\d{2}[a-z]?\.\s+[A-Z]")


def looks_like_reference_list(text):
    """True for chunks dominated by bibliography entries, even without a "References" heading."""
    body = text or ""
    tokens = len(body.split())
    if tokens < 12:
        return False
    hits = sum(len(pattern.findall(body)) for pattern in _ENTRY_SIGNALS) + len(_YEAR_ENTRY.findall(body))
    sentences = [part for part in re.split(r"(?<=[.!?])\s+(?=[A-Z])", body) if len(part.split()) >= 8]
    verbs = sum(bool(re.search(r"\b(?:is|are|was|were|has|have|shows?|found|suggests?|indicates?|we|our|this)\b", part, re.I))
                for part in sentences)
    density = hits / max(tokens, 1) * 100
    # Prose with in-text citations has many verbs per sentence; reference lists have few.
    return hits >= 4 and density >= 3 and verbs <= max(1, len(sentences) // 3)


def is_bibliography(section, text):
    heading = (section or "").strip()
    if not heading:
        heading = text.lstrip().splitlines()[0][:100] if text.strip() else ""
    return bool(_REFERENCE_HEADING.match(heading)) or looks_like_reference_list(text)


# Passages that state what a study set out to do, who wrote it, or which keywords it used carry no findings; a
# writer given them produces aims restated as results, which verification then (correctly) removes.
_NON_EVIDENCE_SECTION = re.compile(r"\b(?:objectives?|aims?|scope|purpose of the study|research questions?|hypothes[ie]s|keywords?|"
                                   r"author|affiliation|acknowledg|funding|conflicts? of interest|table of contents)\b", re.I)
_AIM_SENTENCE = re.compile(r"\b(?:this|the present|our) (?:study|research|paper|review|work) (?:aims|seeks|intends|will|attempts)|"
                           r"\b(?:aims?|objectives?) (?:of (?:this|the) (?:study|research|paper))? ?(?:is|are|was|were) to\b|"
                           r"^\W*(?:to (?:assess|analy[sz]e|examine|identify|explore|evaluate|investigate|study|determine))\b", re.I | re.M)
_BYLINE = re.compile(r"(?:[A-Z][a-z]+ [A-Z][a-z]+\s*[¹²³⁴⁵⁶⁷⁸⁹\d*]\s*,\s*){2,}|\b(?:corresponding author|e-?mail|ORCID)\b", re.I)
_FINDINGS_SECTION = re.compile(r"\b(?:results?|findings?|discussion|conclusions?|outcomes?|evaluation|analysis)\b", re.I)
_REPORTED = re.compile(r"\b(?:found|showed|shows|reported|revealed|observed|associated with|was (?:higher|lower)|were (?:higher|lower)|"
                       r"increased|decreased|reduced|improved|significant(?:ly)?)\b|\d+(?:\.\d+)?\s?%|\bp\s?[<=]\s?0?\.\d", re.I)


def snap_to_sentences(window):
    """Trim a fixed-size window to whole sentences, so the writer is never shown (and never copies) half a sentence.
    A window without usable sentence boundaries is returned unchanged."""
    begin = 0
    if not re.match(r"[A-Z0-9\"“(\[]", window):
        start = re.search(r"[.!?][\"”)\]]*\s+(?=[A-Z0-9\"“(\[])", window)
        begin = start.end() if start else 0
    ends = [match.end() for match in re.finditer(r"[.!?][\"”)\]]*(?=\s|$)", window) if match.end() > begin]
    trimmed = window[begin:ends[-1] if ends else len(window)].strip()
    return trimmed if len(trimmed) >= 80 else window


# What counts as useful evidence depends on the section being written: a study's aims and design are what an
# Introduction or Methods section may describe, while findings sections need reported results.
_METHOD_SECTION = re.compile(r"\b(?:methods?|methodology|materials|design|procedure|data collection|participants|sampl\w*|study area)\b", re.I)
_LIMIT_SECTION = re.compile(r"\b(?:limitations?|strengths and limitations|future (?:work|research)|threats to validity)\b", re.I)
DESIGN_PURPOSES = {"introduction", "background", "methods", "search_methods"}


def evidence_value(row, text, purpose=None):
    """How useful a passage is for this section: 0 none (bylines, keyword lists, and, outside sections that describe
    study designs, passages that only state aims), 1 usable, 2 strongest for this section's purpose."""
    section = row.get("section") or ""
    if _BYLINE.search(text[:300]) or re.search(r"\b(?:keywords?|author|affiliation|acknowledg|funding|conflicts? of interest)\b", section, re.I):
        return 0
    aims_only = len(_AIM_SENTENCE.findall(text)) >= 2 or (_NON_EVIDENCE_SECTION.search(section) and not _FINDINGS_SECTION.search(section))
    if purpose in DESIGN_PURPOSES:
        if purpose == "methods" and _METHOD_SECTION.search(section):
            return 2
        return 1 if aims_only else 2 if _FINDINGS_SECTION.search(section) and purpose != "methods" else 1
    if aims_only:
        return 0
    if purpose in {"limitations", "gaps"} and _LIMIT_SECTION.search(section):
        return 2
    return 2 if _FINDINGS_SECTION.search(section) or len(_REPORTED.findall(text)) >= 2 else 1


def rank_indexed_windows(rows, query, *, focus="", avoid=frozenset(), limit=4, purpose=None):
    terms = _proposition_terms(query)
    focus_terms = _proposition_terms(focus)
    by_paper = {}
    seen = set()
    for row in rows:
        source = row["text"]
        exact = (row["paper_id"], " ".join(source.split()).casefold())
        if exact in seen or is_bibliography(row["section"], source):
            continue
        seen.add(exact)
        words = list(re.finditer(r"\S+", source))
        offsets = [word.start() for word in words[::8]] or [0]
        windows = []
        for offset in offsets:
            end = offset + 720
            window = source[offset:end]
            if end < len(source) and not source[end].isspace():
                window = window.rsplit(" ", 1)[0]
            windows.append(window)
        title = _proposition_terms(row["title"])

        def rank(part):
            cleaned = re.sub(r"(?<=\w)-\s+(?=[a-z])", "", part)
            words = _proposition_terms(cleaned)
            sentence_scores = []
            for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", cleaned):
                sentence_words = _proposition_terms(sentence)
                if 35 <= len(sentence) <= 480 and sentence.endswith((".", "?", "!")):
                    sentence_scores.append(2 * len((terms & title) & sentence_words) + len(terms & sentence_words))
            section_terms = _proposition_terms(row["section"] or "")
            # Passages already used by earlier sections rank below unused ones.
            value = evidence_value(row, cleaned, purpose)
            # Unused passages first; passages without findings last; then the section's focus, then passages that
            # report results, then topic overlap.
            return (int(row.get("id") not in avoid), int(value > 0), 2 * len(focus_terms & section_terms) + len(focus_terms & words),
                    value + max(sentence_scores, default=0), len(terms & words) + len(title & words))

        text = snap_to_sentences(max(windows, key=rank) or source[:720])
        by_paper.setdefault(row["paper_id"], []).append((rank(text), {**row, "text": text}))
    sources = [sorted(matches, key=lambda match: match[0], reverse=True) for matches in by_paper.values()]
    # Sources are ordered by their best passage; one passage per source is taken in turn, so diversity is kept.
    sources.sort(key=lambda matches: matches[0][0], reverse=True)
    per_source = 2 if limit <= 4 else 3
    return [matches[index][1] for index in range(per_source) for matches in sources if index < len(matches)][:limit]


def context_and_draft(ingestion, owner, project, section, task, instructions, selected, owned, adapter, operation, verifier=None):
    kind, hints = section_kind(section["title"])
    candidates = {source.get("id"): source for source in project.get("candidates", [])}
    by_paper = {}
    unavailable = 0
    for source_id in project.get("approved", []):
        source = candidates.get(source_id)
        if not source or source.get("paperId") not in owned:
            unavailable += 1
        else:
            by_paper.setdefault(source["paperId"], source)
    keywords = [section["title"][:120], project.get("researchQuestions", "")[:260], project.get("topic", "")[:180],
                project.get("objectives", "")[:180], project.get("paperType", "")[:80],
                project.get("contribution", "")[:120], hints, selected[:140], instructions[:120]]
    query = " ".join(value for value in keywords if value).strip()[:1200] or section["title"]
    with stage("studio_evidence_retrieval", operation_id=operation, section_kind=kind) as timing:
        eligible = [owned[paper_id] for paper_id in list(by_paper)[:8]] if kind not in {"results", "references"} else []
        local_ai = adapter.name == "Ollama"
        raw, failures, cached = retrieve(ingestion, owner, eligible, query, per_paper=7 if local_ai else 3)
        evidence = []
        for paper_id, chunk in raw:
            if chunk.page_number <= 0 and not chunk.section:
                continue
            source = by_paper[paper_id]
            paper = owned[paper_id]
            evidence.append(Evidence(f"{paper_id}:{chunk.chunk_index}:{chunk.content_hash}", source["id"], paper_id,
                                     (paper.get("publication_identity") or {}).get("status", "library_record"),
                                     (paper.get("publication_identity") or {}).get("title")
                                     or paper.get("filename") or source.get("title", ""),
                                     chunk.page_number if chunk.page_number > 0 else None,
                                     chunk.section, chunk.text[:1500], "pdf" if chunk.page_number > 0 else "xml"))
        if local_ai:
            evidence = [Evidence(**row) for row in rank_indexed_windows([asdict(item) for item in evidence], query)]
        timing.update(passage_count=len(evidence), source_count=len(eligible), failed_source_count=failures, cache_hit=cached)
    context = WritingContext(section=section["title"], kind=kind, task=task, topic=project["topic"][:400],
                             problem=project.get("problem", "")[:1000], objectives=project.get("objectives", "")[:1000],
                             paper_type=project.get("paperType", ""), direction=project.get("direction", "")[:1000],
                             questions=project.get("researchQuestions", "")[:1000], decisions=project.get("decisions", "")[:1000],
                             contribution=project.get("contribution", "")[:1000], findings=project.get("findings", "")[:3000],
                             draft=section.get("body", "")[:3000], instructions=instructions, selected=selected,
                             outline=tuple(item["title"] for item in project["sections"][:24]),
                             gaps=tuple(gap.get("description", "")[:350] for gap in project.get("gaps", [])[:8]),
                             unresolved=tuple(claim.get("text", "")[:350] for claim in project.get("claims", [])
                                              if claim.get("status") in {"Not checked", "Unsupported", "Conflicting"})[:8],
                             evidence=tuple(evidence), unavailable_sources=unavailable,
                             recent_questions=tuple(item["question"][:180] for item in project.get("suggestions", [])
                                 if item.get("sectionId") == section["id"] and isinstance(item.get("question"), str))[:3])
    # Results and bibliographies stay local. Do not draft a literature review without retrieved evidence.
    if getattr(adapter, "compact_context", False) is True and not evidence:
        raise WritingProviderError("indexed_evidence_required")
    selected_adapter = LocalWritingAdapter() if kind in {"results", "references"} or not evidence else adapter
    role, model = selected_adapter.select_model(task) if hasattr(selected_adapter, "select_model") else (None, None)
    event("studio_model_router", operation_id=operation, provider=selected_adapter.name, model=model, role=role, dispatch_count=0)
    with stage("studio_section_writing", operation_id=operation, provider=selected_adapter.name,
               model=model, dispatch_count=0) as timing:
        try:
            draft = selected_adapter.write(context)
        except WritingProviderError as failure:
            timing["reason"] = failure.category
            raise
        timing.update(asdict(draft.usage))
    usage = asdict(draft.usage)
    event("studio_writing_validation", operation_id=operation, claim_count=len(draft.claims),
          segment_schema="accepted", dispatch_count=0)
    with stage("studio_citation_trace", operation_id=operation) as timing:
        claims, verification = trace_claims(draft, evidence, verifier, operation)
        timing.update(claim_count=len(claims), semantic_verification=verification,
                      supported_count=sum(row["status"] == "Supported" for row in claims),
                      unsupported_count=sum(row["status"] == "Unsupported" for row in claims),
                      unchecked_count=sum(row["status"] == "Not checked" for row in claims))
    return {"text": draft.text, "missing": draft.missing, "claims": claims, "section_kind": kind,
            "evidence": [vars(item) for item in evidence], "metadata_only_or_unavailable": unavailable,
            "failed_source_count": failures,
            "possible_conflict": any(_DISAGREEMENT.search(item.text) for item in evidence),
            "provider": selected_adapter.name, "dispatch_count": 0, "semantic_verification": verification, "usage": usage}
