"""Reference context and conservative semantic screening for Studio discovery."""
from collections import Counter, OrderedDict
from hashlib import sha256
import json
from math import sqrt
import re
from threading import Lock
from time import monotonic
from typing import Protocol
from unicodedata import normalize

from .paper_discovery import normalize_doi
from .studio_discovery import StudioSearch, library_record, log, recommend, same_publication, terms

_ROLES = {
    "limitations": re.compile(r"limit|caveat|generaliz", re.I),
    "methods": re.compile(r"method|protocol|design|material|procedure", re.I),
    "findings": re.compile(r"result|finding|discussion|conclu", re.I),
    "abstract": re.compile(r"abstract|summary", re.I),
    "background": re.compile(r"introduction|background|objective", re.I),
}
_OBJECTIVE = re.compile(r"\b(?:aim(?:ed|s)?|objective[s]?|investigat\w*|research question|we (?:assess|evaluat|compar)\w*)\b", re.I)
_LIMITATION = re.compile(r"\b(?:limit(?:ation)?s?|generaliz\w*|future (?:work|studies)|could not|did not (?:measure|include|assess))\b", re.I)
_WORDS = re.compile(r"[^\W_]+")
_GENERIC = set("study studies research evidence analysis using effects effect performance method methods model models data paper "
               "comparison approach approaches impact assessment results findings results review issues framework different new "
               "application development based important system systems background purpose objective objectives".split())


class TopicsProvider(Protocol):
    model: str
    def analyze(self, context: dict, operation: str) -> dict: ...
    def suggest(self, context: dict, literature: list[dict], operation: str) -> list[dict]: ...


class ReferenceCache:
    def __init__(self):
        self._items = OrderedDict()
        self._lock = Lock()

    def get(self, key):
        with self._lock:
            item = self._items.get(key)
            if item and item[0] > monotonic():
                self._items.move_to_end(key)
                return item[1]
            self._items.pop(key, None)
            return None

    def put(self, key, value):
        with self._lock:
            self._items[key] = (monotonic() + 300, value)
            self._items.move_to_end(key)
            if len(self._items) > 128:
                self._items.popitem(last=False)


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _sentences(text):
    return [line.strip() for line in re.split(r"(?<=[.!?])\s+", text) if len(line.strip()) >= 35]


def gather_context(title, abstract, chunks):
    passages, counts, seen = [], Counter(), set()

    def add(role, section, page, content):
        cleaned = " ".join(content.split())[:850]
        key = (role, cleaned.casefold())
        if len(cleaned) >= 35 and counts[role] < 3 and key not in seen:
            seen.add(key)
            counts[role] += 1
            passages.append({"id": f"p{len(passages) + 1}", "role": role, "section": section,
                             "page": page, "text": cleaned})

    if abstract:
        add("abstract", "Abstract (metadata)", None, abstract)
    for chunk in chunks:
        section = chunk.section or ""
        if re.search(r"references|bibliograph", section, re.I):
            continue
        role = next((key for key, pattern in _ROLES.items() if pattern.search(section)), "subject")
        add(role, section or None, chunk.page_number, chunk.text)
        for sentence in _sentences(chunk.text):
            if role in {"background", "abstract", "subject"} and _OBJECTIVE.search(sentence):
                add("objective", section or None, chunk.page_number, sentence)
            if role in {"findings", "limitations"} and _LIMITATION.search(sentence):
                add("limitations", section or None, chunk.page_number, sentence)
    if abstract:
        for sentence in _sentences(abstract):
            if _OBJECTIVE.search(sentence):
                add("objective", "Abstract (metadata)", None, sentence)
    return {"title": title, "passages": passages}


def _specific(text):
    return {word for word in terms(text) if len(word) > 2 and word not in _GENERIC}


def _query(title, public_abstract, has_bibliographic_title):
    # Only public bibliographic metadata is used to expand third-party queries.
    objective = next((sentence for sentence in _sentences(public_abstract) if _OBJECTIVE.search(sentence)), "")
    specific = _specific(title)
    title_terms = [word for word in terms(title) if word in specific]
    focused = [word for word in terms(objective) if word in _specific(objective) and word not in title_terms]
    topic = " ".join(title_terms[:8]) if has_bibliographic_title else ""
    return StudioSearch(topic=topic[:300], objectives=" ".join(focused[:5])[:180]) if len(topic) >= 2 else None


def _normalize(vector):
    length = sqrt(sum(value * value for value in vector))
    return [value / length for value in vector] if length else vector


def _similar(left, right):
    return sum(a * b for a, b in zip(left, right))


def screen_literature(context, records, embeddings, operation, limit=10):
    """Rank by meaning, with a higher bar for records supported by title only."""
    if not records:
        return [], "no_candidates"
    if embeddings is None:
        return [], "embeddings_unavailable"
    title = context["title"]
    rows = context["passages"]
    objectives = [row["text"] for role in ("objective", "abstract", "background")
                  for row in rows if row["role"] == role][:5]
    methods = [row["text"] for row in rows if row["role"] == "methods"][:3]
    try:
        vectors = [_normalize(vector) for vector in embeddings.embed([
            title, *objectives, *methods,
            *[f'{record["title"]}. {(record.get("abstract") or "")[:1000]}' for record in records],
        ])]
    except Exception:
        return [], "embeddings_unavailable"
    if len(vectors) != 1 + len(objectives) + len(methods) + len(records):
        return [], "embeddings_unavailable"
    domain = vectors[0]
    objective_vectors = vectors[1:1 + len(objectives)]
    method_vectors = vectors[1 + len(objectives):1 + len(objectives) + len(methods)]
    candidates = vectors[1 + len(objectives) + len(methods):]
    named_method, separator, _ = title.partition(":")
    anchor = " ".join(_WORDS.findall(normalize("NFKC", named_method).casefold())) if separator else ""
    if not 2 <= len(_specific(anchor)) <= 5:
        anchor = ""
    accepted = []
    rejection = Counter()
    for record, vector in zip(records, candidates):
        domain_score = _similar(domain, vector)
        objective_score = max((_similar(item, vector) for item in objective_vectors), default=domain_score)
        method_score = max((_similar(item, vector) for item in method_vectors), default=0)
        title_only = not bool(record.get("abstract"))
        abstract_terms = " ".join(_WORDS.findall(normalize("NFKC", record.get("abstract") or "").casefold()))
        explicit_method_link = bool(anchor and domain_score >= .65 and f" {anchor} " in f" {abstract_terms} ")
        # Methodology never overrides a domain mismatch. With abstracts, require
        # agreement with the objective or a strong domain match with an explicit
        # relationship to the reference's named method.
        if ((title_only and domain_score < .56) or
                (not title_only and not (explicit_method_link or
                                         domain_score >= .39 and objective_score >= .63 or
                                         domain_score >= .27 and objective_score >= .72)) or
                (not title_only and not objective_vectors and domain_score < .70 and not explicit_method_link)):
            rejection["subject_or_objective_mismatch"] += 1
            continue
        credibility = .03 if record.get("status") in {"verified_published", "corroborated_metadata"} else 0
        # Records whose full text can be lawfully retrieved provide evidence; metadata-only records cannot.
        availability = {"library": .08, "open_pdf": .07, "arxiv": .07, "open_access": .04}.get(
            record.get("access"), .08 if record.get("paper_id") else .07 if record.get("pdf_url") else 0)
        score = .62 * domain_score + .32 * objective_score + .06 * method_score + credibility + availability
        terms_in_topic = _specific(title)
        matched = [word for word in terms(record["title"]) if word in terms_in_topic]
        excerpt = max(_sentences(record.get("abstract") or ""),
                      key=lambda sentence: len(_specific(sentence) & terms_in_topic), default="")
        accepted.append({**record, "score": round(score, 4), "review_basis": "abstract" if not title_only else "title",
                         "relevance_terms": matched[:5], "relevance_excerpt": excerpt[:250] or record["title"]})
    for reason, count in rejection.items():
        log("IRRELEVANT SOURCE REJECTED", operation, monotonic(), "rejected", reason=reason, source_count=count)
    return sorted(accepted, key=lambda record: (-record["score"], record["id"]))[:limit], "complete"


def unique_records(records, paper, title):
    identity = paper.get("publication_identity") or {}
    doi = normalize_doi(str(identity.get("doi") or ""))
    original_terms = _specific(title)
    output = []
    for record in records:
        record_terms = _specific(record["title"])
        if (record.get("status") in {"withdrawn", "retracted", "conflicting"}
                or record.get("paper_id") == str(paper["_id"]) or doi and record.get("doi") == doi
                or original_terms and original_terms == record_terms
                or any(same_publication(record, prior) for prior in output)):
            continue
        output.append(record)
    return output


DIRECTION_REFERENCE_MIN, DIRECTION_SOURCE_MIN, DIRECTION_COMBINED_MIN = .25, .30, .80


def screen_directions(directions, embeddings, operation):
    """Check each proposal against both kinds of evidence it actually cites."""
    started, accepted = monotonic(), []
    for direction in directions:
        passages = [row["text"] for row in direction["evidence"]]
        sources = [f'{row["title"]}. {(row.get("abstract") or "")[:850]}' for row in direction["sources"]]
        if not passages or not sources:
            continue
        title, *evidence = map(_normalize, embeddings.embed([direction["topic"], *passages, *sources]))
        if len(evidence) != len(passages) + len(sources):
            continue
        to_reference = max(_similar(title, item) for item in evidence[:len(passages)])
        to_source = max(_similar(title, item) for item in evidence[len(passages):])
        # A direction must relate to both the reference paper and its cited source, with a strong combined link.
        # Measured on a reference paper: a 0.45 floor on the source alone rejected all three meaningful directions
        # (extensions to a new task, a combination with the cited method).
        keep = to_reference >= DIRECTION_REFERENCE_MIN and to_source >= DIRECTION_SOURCE_MIN and to_reference + to_source >= DIRECTION_COMBINED_MIN
        log("DIRECTION SCREEN", operation, started, "accepted" if keep else "rejected",
            reference_similarity=round(to_reference, 3), source_similarity=round(to_source, 3), title_words=len(direction["topic"].split()),
            topic=direction["topic"][:140], source=(direction["sources"][0].get("title") or "")[:100])
        if keep:
            accepted.append(direction)
    log("RECOMMENDATION VALIDATION", operation, started, "semantic_screened",
        candidate_count=len(directions), rejected_count=len(directions) - len(accepted))
    return accepted


def recommend_reference(service, context, library, paper, operation, *, embeddings=None,
                        library_unavailable=False, provider: TopicsProvider | None = None,
                        cache=None, scope=None, requirements="", has_bibliographic_title=True):
    started = monotonic()
    rows = context["passages"]
    log("DOMAIN IDENTIFICATION", operation, started, "local_context",
        objective_count=sum(row["role"] == "objective" for row in rows), source_count=len(rows))
    analysis, dispatches, model_error = None, 0, None
    indexed = any(row.get("page") or (row.get("section") and row["section"] != "Abstract (metadata)") for row in rows)
    single_pass = bool(provider and getattr(provider, "name", None) == "Ollama" and indexed)
    if provider and rows and embeddings:
        log("MODEL ROUTING", operation, monotonic(), provider=getattr(provider, "name", "Gemini"), model=provider.model)
        config = (provider.model, getattr(provider, "cache_version", "v1"))
        analysis_key = ("paper_analysis", scope, config, fingerprint(context))
        analysis = cache.get(analysis_key) if cache and scope else None
        log("REFERENCE ANALYSIS CACHE", operation, monotonic(), "hit" if analysis is not None else "miss")
        if single_pass:
            log("PAPER ANALYSIS", operation, monotonic(), "local_context", passage_count=len(rows))
        elif analysis is None:
            try:
                dispatches += 1
                analysis = provider.analyze(context, operation)
                if cache and scope and analysis.get("signals"):
                    cache.put(analysis_key, analysis)
            except Exception as exc:
                model_error = getattr(exc, "category", "reference_analysis_failed")
                log("PAPER ANALYSIS", operation, monotonic(), "failed", reason="model_analysis_unavailable")
    else:
        log("MODEL ROUTING", operation, monotonic(), "skipped",
            reason="no_provider" if not provider else "insufficient_context")
    query = _query(context["title"], (paper.get("publication_identity") or {}).get("abstract") or "", has_bibliographic_title)
    log("SEARCH QUERY", operation, started, "ready" if query else "insufficient_metadata",
        query_count=int(bool(query)))
    errors, count, raw = {}, 0, []
    if query:
        phase = monotonic()
        discovered = recommend(service, query, library, operation, library_unavailable=library_unavailable, semantic_candidates=True)
        errors, count, raw = discovered["provider_errors"], discovered["dispatch_count"], discovered["results"]
        log("ACADEMIC DISCOVERY", operation, phase, "partial" if errors else "complete",
            providers=["Crossref", "OpenAlex", "CiteWise Library"], source_count=len(raw), dispatch_count=count)
    else:
        raw = [record for item in library if (record := library_record(item))]
        if library_unavailable:
            errors["library"] = "temporarily unavailable"
        log("ACADEMIC DISCOVERY", operation, started, "library_only", providers=["CiteWise Library"], source_count=len(raw))
    phase = monotonic()
    unique = unique_records(raw, paper, context["title"])
    log("DUPLICATE REMOVAL", operation, phase, source_count=len(unique), rejected_count=len(raw) - len(unique))
    phase = monotonic()
    ranking_context = context
    if analysis:
        roles = {"question": "objective", "objective": "objective", "methodology": "methods", "technique": "methods"}
        signals = [{"role": roles[signal["kind"]], "text": signal["quote"]}
                   for signal in analysis["signals"] if signal["kind"] in roles]
        ranking_context = {**context, "passages": [*signals, *rows]}
    literature, ranking = screen_literature(ranking_context, unique, embeddings, operation)
    log("SEMANTIC RANKING", operation, phase, ranking, model=getattr(embeddings, "model_name", None),
        source_count=len(literature), rejected_count=len(unique) - len(literature), model_dispatch_count=0)
    log("CONTEXT BUILDING", operation, started, reference_passages=len(rows), source_count=len(literature))
    directions = []
    origin = "literature_only"
    if literature and (single_pass or (analysis and analysis.get("signals"))):
        try:
            enriched = {**context, "analysis": analysis, "requirements": requirements}
            direction_key = ("recommendations", scope, config, fingerprint([enriched, literature]))
            cached = cache.get(direction_key) if cache and scope else None
            log("TOPIC CACHE", operation, monotonic(), "hit" if cached is not None else "miss")
            if cached is None:
                dispatches += 1
                directions = screen_directions(provider.suggest(enriched, literature, operation), embeddings, operation)
                if cache and scope and directions:
                    cache.put(direction_key, directions)
            else:
                directions = cached
            origin = "ai"
        except Exception as exc:
            model_error = getattr(exc, "category", "reference_topic_generation_failed")
            log("TOPIC GENERATION", operation, monotonic(), "unavailable", reason="model_generation_unavailable")
    else:
        log("TOPIC GENERATION", operation, monotonic(), "skipped", reason="no_provider" if not provider else "insufficient_context")
    log("FINAL RECOMMENDATIONS", operation, started, origin,
        source_count=len(literature), recommendation_count=len(directions), dispatch_count=count, model_dispatch_count=dispatches)
    return {"directions": directions, "literature": literature, "literature_count": len(literature),
            "ranking": ranking, "provider_errors": errors, "dispatch_count": count,
            "model_dispatch_count": dispatches, "origin": origin, "model_error": model_error}
