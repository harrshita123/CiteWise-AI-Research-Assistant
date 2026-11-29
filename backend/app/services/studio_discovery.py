"""Study recommendations from academic listings and the authenticated user's library."""
import re
from collections import Counter
from datetime import date
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import quote, urlsplit

from pydantic import BaseModel, Field

from ..telemetry import event, request_id
from .paper_discovery import ProviderError, academic_dispatches, normalize_arxiv, normalize_doi, provider_message
from .publication_metadata import metadata_conflict, names_agree, normalized_title

CONFLICT_TERMS = re.compile(r"\b(?:mixed|conflicting|inconsistent|contradictory) (?:findings|results|evidence)\b", re.I)
STOP = set("the and for with from into that this were their have been what which will about how are use using research study paper aims aim determine investigate identify compare analyze find understand effect question first unknown assumption wants whether our would should some can could more".split())
METHODS = {"randomized", "simulation", "longitudinal", "ethnography", "regression", "experiment", "survey",
           "trial", "benchmark", "qualitative", "quantitative", "cohort", "interview", "meta-analysis",
           "comparative", "review", "modeling", "modelling", "calibration"}


class StudioSearch(BaseModel):
    topic: str = Field(min_length=2, max_length=300)
    problem: str = Field(default="", max_length=4000)
    objectives: str = Field(default="", max_length=4000)
    assumptions: str = Field(default="", max_length=4000)
    unknowns: str = Field(default="", max_length=4000)
    domain: str = Field(default="", max_length=150)
    keywords: list[str] = Field(default_factory=list, max_length=8)
    page: int = Field(default=1, ge=1, le=5)
    semantic: bool = False


def terms(value):
    cleaned = re.sub(r"https?://\S+|\b\S+@\S+\b", " ", value)
    return list(dict.fromkeys(word for word in re.findall(r"[^\W_]+(?:-[^\W_]+)*", cleaned.casefold())
                              if len(word) > 1 and word not in STOP and any(char.isalpha() for char in word)))


ACCESS_ORDER = {"library": 0, "open_pdf": 1, "arxiv": 1, "open_access": 2, "metadata_only": 3}


def access_level(record):
    """How likely it is that CiteWise can lawfully retrieve and index the full text."""
    if record.get("paper_id"):
        return "library"
    if record.get("pdf_url"):
        return "open_pdf"
    if record.get("arxiv_id"):
        return "arxiv"
    if record.get("is_oa") or record.get("pmcid"):
        return "open_access"
    return "metadata_only"


def plan(body):
    keywords = [word for value in getattr(body, "keywords", []) or [] for word in terms(str(value)[:60])]
    topic = list(dict.fromkeys(terms(body.topic) + keywords))[:9] if keywords and len(terms(body.topic)) < 4 else terms(body.topic)[:9]
    context = terms(f"{body.domain} {body.objectives} {body.problem} {body.unknowns} {body.assumptions}")
    extra = [word for word in context if word not in topic][:4]
    broad = " ".join(topic or context[:5])
    if not broad:
        raise ValueError("Enter a topic with searchable words.")
    return broad, " ".join([broad, *extra[:2]]).strip()


class AbstractText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain(value, limit=6000):
    if not isinstance(value, str):
        return ""
    parser = AbstractText()
    parser.feed(value[:limit * 2])
    return " ".join(" ".join(parser.parts).split())[:limit]


def abstract_from_index(index):
    if not isinstance(index, dict):
        return ""
    words = {}
    for token, positions in list(index.items())[:1500]:
        if isinstance(positions, list):
            for position in positions[:100]:
                if isinstance(position, int) and 0 <= position < 1500:
                    words[position] = token
    return plain(" ".join(words[position] for position in sorted(words)))


def secure_link(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and not url.username and not url.password and not re.search(r"\s", value):
            return value
    except ValueError:
        pass
    return None


def openalex(item):
    identifier = item.get("id", "")
    title = plain(item.get("title"), 500)
    if (not isinstance(identifier, str) or not re.fullmatch(r"https://openalex\.org/W\d+", identifier)
            or not title or item.get("type") not in {"article", "review", "book-chapter", "conference-paper", "preprint", "report", "dissertation"}
            or item.get("is_paratext") is True):
        return None
    location = item.get("primary_location") or {}
    venue = location.get("source") or {}
    access = item.get("best_oa_location") or {}
    doi = normalize_doi(str(item.get("doi", "")))
    landing = secure_link(location.get("landing_page_url"))
    authors = [plain(entry["author"].get("display_name"), 150) for entry in item.get("authorships") or []
               if isinstance(entry, dict) and isinstance(entry.get("author"), dict)]
    return {"id": "doi:" + doi if doi else "openalex:" + identifier.rsplit("/", 1)[1], "doi": doi, "title": title,
            "authors": list(filter(None, authors))[:70], "year": item.get("publication_year"),
            "venue": plain(venue.get("display_name"), 240) or None, "abstract": abstract_from_index(item.get("abstract_inverted_index")),
            "landing_url": landing or ("https://doi.org/" + quote(doi, safe="/") if doi else identifier),
            "pdf_url": secure_link(access.get("pdf_url")) if access.get("is_oa") is True else None,
            "arxiv_id": arxiv_id(doi, landing),
            "is_oa": bool((item.get("open_access") or {}).get("is_oa")),
            "pmcid": str((item.get("ids") or {}).get("pmcid") or "").rsplit("/", 1)[-1] or None,
            "publication_type": item["type"], "sources": ["OpenAlex"], "status": "indexed_record",
            "citations": item.get("cited_by_count", 0)}


def arxiv_id(doi, landing):
    """Derive an arXiv identifier from the DOI or an arxiv.org landing page, when present."""
    match = re.fullmatch(r"10\.48550/arxiv\.(.+)", doi or "", re.I)
    if match:
        return normalize_arxiv(match.group(1))
    if landing and re.match(r"https://arxiv\.org/abs/", landing, re.I):
        return normalize_arxiv(landing)
    return None


def library_record(item):
    identity = item.get("publication_identity") or {}
    authors = identity.get("authors")
    authors = [name for name in authors if isinstance(name, str)] if isinstance(authors, list) else []
    title = plain(identity.get("title") or item.get("filename"), 500)
    if not title:
        return None
    doi = normalize_doi(str(identity.get("doi", "")))
    return {"id": "library:" + str(item.get("_id", item.get("id"))), "paper_id": str(item.get("_id", item.get("id"))),
            "doi": doi, "title": title, "authors": authors, "year": identity.get("year"),
            "venue": identity.get("venue"), "abstract": plain(identity.get("abstract")),
            "landing_url": secure_link(identity.get("source_url")), "pdf_url": None, "sources": ["CiteWise Library"],
            "publication_type": identity.get("publication_type"), "status": identity.get("status") or "library_record", "citations": 0}


def same_publication(first, second):
    if first.get("doi") and second.get("doi"):
        return first["doi"] == second["doi"]
    return (normalized_title(first["title"]) == normalized_title(second["title"])
            and bool(first.get("year") and first["year"] == second.get("year"))
            and any(names_agree(a, b) for a in first["authors"][:3] for b in second["authors"][:3]))


def merge(records):
    unique = []
    for record in records:
        match = next((entry for entry in unique if same_publication(entry, record)), None)
        if match is None:
            unique.append(record)
            continue
        if metadata_conflict(match, record):
            match["status"] = "conflicting"
        elif ({*match["sources"], *record["sources"]} >= {"Crossref", "OpenAlex"}
              and match.get("doi") == record.get("doi") and match.get("authors") and record.get("authors")
              and match.get("year") and record.get("year") and match.get("venue") and match["status"] != "conflicting"):
            match["status"] = "corroborated_metadata"
        match["sources"] = list(dict.fromkeys([*match["sources"], *record["sources"]]))
        for field in ("abstract", "pdf_url", "arxiv_id", "paper_id", "venue", "citations", "is_oa", "pmcid"):
            if not match.get(field) and record.get(field) and match["status"] != "conflicting":
                match[field] = record[field]
    return unique


def rank(records, body):
    groups = [("topic", terms(body.topic), 6), ("problem", terms(body.problem), 3),
              ("objectives", terms(body.objectives), 3), ("domain", terms(body.domain), 1),
              ("assumptions", terms(body.assumptions), 0.5), ("unknowns", terms(body.unknowns), 1)]
    ranked = []
    for item in records:
        title = set(terms(item["title"]))
        abstract = set(terms(item.get("abstract") or ""))
        if item["status"] in {"conflicting", "retracted", "withdrawn"}:
            continue
        signals = []
        score = 0
        for name, keywords, weight in groups:
            title_hits = title.intersection(keywords)
            abstract_hits = (abstract - title).intersection(keywords)
            if title_hits or abstract_hits:
                signals.append(name)
                score += weight * (len(title_hits) + 0.55 * len(abstract_hits)) / max(1, len(keywords))
        if not signals or not set(signals).intersection({"topic", "problem", "objectives"}):
            continue
        methods = sorted((title | abstract) & METHODS)
        desired_methods = set(terms(body.objectives + " " + body.problem)) & METHODS
        score += min(0.75, 0.25 * len(desired_methods.intersection(methods)))
        score += 0.35 if item["status"] in {"corroborated_metadata", "verified_published"} else 0
        score += 0.18 if item.get("pdf_url") or item.get("paper_id") else 0
        year = item.get("year")
        citations = item.get("citations")
        foundational = isinstance(citations, int) and citations >= 100 and isinstance(year, int) and year <= date.today().year - 5
        recent = isinstance(year, int) and date.today().year - 3 <= year <= date.today().year
        if foundational:
            score += 0.45
        if recent and set(terms(body.objectives + " " + body.topic)).intersection({"latest", "recent", "current", "emerging"}):
            score += 0.3
        categories = (["Potential foundational work"] if foundational else []) + (["Recent development"] if recent else [])
        if methods:
            categories.append("Related methods")
        if {"comparative", "benchmark"} & set(methods):
            categories.append("Comparative research")
        if CONFLICT_TERMS.search(item.get("abstract") or ""):
            categories.append("Mentions conflicting evidence")
        ranked.append({**item, "score": round(score, 4), "categories": categories, "matches": signals, "methods": methods})
    return sorted(ranked, key=lambda item: (-item["score"], item["id"]))


def log(stage, operation, started, status="success", **fields):
    event("studio_" + stage.lower().replace(" ", "_"), component="STUDIO DISCOVERY",
          message=stage, operation_id=operation, outcome=status,
          duration_ms=round((monotonic() - started) * 1000, 1), **fields)


def recommend(service, body, library, operation, *, library_unavailable=False, semantic_candidates=False):
    began = monotonic()
    log("RESEARCH DISCOVERY STARTED", operation, began, "started")
    broad, focused = plan(body)
    log("TOPIC ANALYSIS", operation, began, fields_used=sum(bool(value) for value in
        (body.topic, body.problem, body.objectives, body.assumptions, body.unknowns, body.domain)))
    log("QUERY GENERATION", operation, began, result_count=len({broad, focused}))
    errors = {"library": "temporarily unavailable"} if library_unavailable else {}
    records, blocked, dispatches = [], set(), {}
    has_more = False
    rejected = 0
    token = academic_dispatches.set(dispatches)
    try:
        select = ("id,doi,title,type,is_retracted,is_paratext,publication_year,authorships,primary_location,"
                  "best_oa_location,open_access,ids,abstract_inverted_index,cited_by_count")
        for provider, params in (
            ("crossref", {"query.bibliographic": broad, "rows": 15, "offset": (body.page - 1) * 15}),
            ("openalex", {"search": focused, "per-page": 15, "page": body.page, "select": select}),
            # A second, open-access-only query so accessible full text is not crowded out.
            ("openalex", {"search": broad, "per-page": 15, "page": body.page, "select": select,
                          "filter": "open_access.is_oa:true,type:article|review|preprint"}),
        ):
            started = monotonic()
            found = dropped = 0
            try:
                payload = service.client.json(provider, "/works", params)
                items = payload.get("message", {}).get("items") if provider == "crossref" else payload.get("results")
                if not isinstance(items, list):
                    raise ProviderError("invalid provider response")
                has_more |= len(items) >= 15
                for item in items[:15]:
                    if not isinstance(item, dict):
                        dropped += 1
                        continue
                    doi = normalize_doi(str(item.get("DOI" if provider == "crossref" else "doi", "")))
                    if item.get("is_retracted") is True or item.get("updated-by"):
                        if doi:
                            blocked.add(doi)
                        dropped += 1
                        continue
                    try:
                        if provider == "crossref":
                            record = service._crossref(doi, listing_item=item) if doi else None
                            if record:
                                record.pop("verified_at", None)
                                if record["publication_type"] == "posted-content":
                                    record["publication_type"] = "preprint"
                                record.update(abstract=plain(item.get("abstract")), citations=item.get("is-referenced-by-count", 0))
                            else:
                                record = None
                        else:
                            record = openalex(item)
                    except (ValueError, TypeError, AttributeError, IndexError):
                        record = None
                    if record:
                        records.append(record)
                        found += 1
                    else:
                        dropped += 1
            except (ProviderError, ValueError, AttributeError, TypeError) as exc:
                errors[provider] = provider_message(exc)
            rejected += dropped
            count = dispatches.get(provider, 0)
            log(provider.upper() + " SEARCH", operation, started, "failed" if provider in errors else "success",
                provider=provider, result_count=found, rejected_count=dropped, dispatch_count=count, reason=errors.get(provider))
            if not count and provider not in errors:
                log("CACHE", operation, started, provider=provider, dispatch_count=0)
    finally:
        academic_dispatches.reset(token)
    phase = monotonic()
    library_records = [record for item in library if (record := library_record(item))]
    log("LIBRARY SEARCH", operation, phase, "failed" if library_unavailable else "success",
        provider="library", result_count=len(library_records), dispatch_count=0, reason=errors.get("library"))
    phase = monotonic()
    eligible = [record for record in [*records, *library_records] if record.get("doi") not in blocked]
    for record in eligible:
        record["access"] = access_level(record)
    log("METADATA VALIDATION", operation, phase, result_count=len(eligible), rejected_count=rejected + len(records) + len(library_records) - len(eligible))
    phase = monotonic()
    unique = merge(eligible)
    for record in unique:
        record["access"] = access_level(record)
    log("PUBLICATION DEDUPLICATION", operation, phase, result_count=len(unique), deduplicated_count=len(eligible) - len(unique))
    phase = monotonic()
    if semantic_candidates:
        results = [{**item, "categories": [], "matches": [], "methods": sorted(
            set(terms(item["title"] + " " + (item.get("abstract") or ""))) & METHODS)}
            for item in unique]
    else:
        results = rank(unique, body)
    log("RELEVANCE RANKING", operation, phase, result_count=len(results), rejected_count=len(unique) - len(results))
    count = sum(dispatches.values())
    log("RECOMMENDATION GENERATION", operation, phase, result_count=len(results), model_dispatch_count=0)
    log("DISCOVERY SUMMARY", operation, began, "partial" if errors and results else "failed" if errors and not results else "success",
        result_count=len(results), dispatch_count=count, model_dispatch_count=0, provider_errors=errors)
    return {"results": results, "provider_errors": errors, "has_more": has_more and body.page < 5,
            "dispatch_count": count, "request_id": request_id.get(), "operation_id": operation}
