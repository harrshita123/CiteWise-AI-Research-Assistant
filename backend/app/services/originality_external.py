"""Optional, author-authorised comparison against openly accessible literature found by a topic search.

Only the project's topic and keywords are sent to the academic search providers CiteWise already uses for discovery;
no manuscript text, passage or fingerprint ever leaves the server. Full text is obtained only through the existing
open-access resolver (arXiv, OpenAlex, Unpaywall, PMC, publisher-declared PDFs), which re-checks the document's own
identity. Fetched public texts are cached for reuse; nothing is added to the author's Library or approved sources.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import re
from time import monotonic

from .evidence_acquisition import acquire_evidence, extract_evidence
from .originality import SourceDoc
from .studio_full_text import FullTextError

DEFAULT_LIMIT = 6
MAX_LIMIT = 10
DEADLINE_SECONDS = 120
CACHE_DAYS = 30


def topic_query(project: dict) -> str:
    """Topic metadata only: the title or topic and the keyword list. Never manuscript prose."""
    topic = " ".join(str(project.get("title") or project.get("topic") or "").split())[:200]
    keywords = []
    for section in project.get("sections") or []:
        if re.sub(r"[^a-z ]", "", section.get("title", "").casefold()).strip() in {"keywords", "index terms"}:
            keywords = [part.strip() for part in re.split(r"[;,\n]", section.get("body", "")) if part.strip()][:4]
    return " ".join([topic, *keywords])[:300].strip()


def _known(project: dict) -> tuple[set[str], set[str]]:
    dois, titles = set(), set()
    for row in project.get("candidates") or []:
        if row.get("doi"):
            dois.add(str(row["doi"]).casefold())
        if row.get("title"):
            titles.add(re.sub(r"\W+", " ", str(row["title"]).casefold()).strip())
    return dois, titles


def cache_id(record: dict) -> str:
    key = str(record.get("doi") or record.get("arxiv_id") or record.get("pdf_url") or record.get("title") or "").casefold()
    return "external:" + hashlib.sha256(key.encode()).hexdigest()[:32]


def search_records(discovery, project: dict, limit: int = DEFAULT_LIMIT) -> tuple[list[dict], dict]:
    """Topic search; records already among the project's sources are skipped. Returns (records to fetch, coverage)."""
    query = topic_query(project)
    coverage = {"enabled": True, "query_basis": "project title and keywords only", "discovered": 0, "accessible": 0,
                "compared": 0, "unavailable": [], "compared_sources": [], "limit": limit}
    if not query or discovery is None:
        coverage["error"] = "discovery_unavailable" if discovery is None else "no_topic"
        return [], coverage
    try:
        found = discovery.search(query, 0, 20)
    except Exception:
        coverage["error"] = "search_failed"
        return [], coverage
    records = found.get("results", found) if isinstance(found, dict) else found
    dois, titles = _known(project)
    fresh = [row for row in records or [] if str(row.get("doi") or "").casefold() not in dois
             and re.sub(r"\W+", " ", str(row.get("title") or "").casefold()).strip() not in titles]
    coverage["discovered"] = len(fresh)
    return fresh[:limit], coverage


def fetch_texts(discovery, ingestion, settings, records: list[dict], cached: dict, coverage: dict):
    """Accessible full text for each record (cache first). Returns (docs, coverage, new cache entries)."""
    started = monotonic()
    docs, new_cache = [], {}
    tokenizer = None
    for record in records:
        key = cache_id(record)
        title = str(record.get("title") or "Untitled publication")[:300]
        entry = cached.get(key)
        if entry is None:
            if monotonic() - started > DEADLINE_SECONDS:
                coverage["unavailable"].append({"title": title, "reason": "time_limit"})
                continue
            grant = {"url": record.get("pdf_url"), "doi": record.get("doi"), "arxiv_id": record.get("arxiv_id"), "title": title}
            try:
                tokenizer = tokenizer or ingestion.embeddings.tokenizer()
                evidence = acquire_evidence(grant, settings.max_pdf_size_mb * 1024 * 1024, getattr(discovery, "client", None))
                _, chunks = extract_evidence(evidence, tokenizer, settings.max_pdf_pages, settings.max_pdf_characters)
                entry = {"_id": key, "title": title, "doi": record.get("doi"), "url": record.get("landing_url") or record.get("pdf_url"),
                         "status": "compared", "provider": evidence.provider,
                         "chunks": [{"page": getattr(chunk, "page_number", None), "text": chunk.text} for chunk in chunks][:400]}
            except FullTextError as error:
                entry = {"_id": key, "title": title, "doi": record.get("doi"), "status": "unavailable", "reason": str(error)}
            except Exception:
                entry = {"_id": key, "title": title, "doi": record.get("doi"), "status": "unavailable", "reason": "extraction_failed"}
            entry["expires"] = datetime.now(timezone.utc) + timedelta(days=CACHE_DAYS)
            new_cache[key] = entry
        if entry["status"] != "compared":
            coverage["unavailable"].append({"title": title, "reason": entry.get("reason", "unavailable")})
            continue
        coverage["accessible"] += 1
        for index, chunk in enumerate(entry["chunks"]):
            docs.append(SourceDoc(id=f"{key}:{index}", kind="external", text=chunk["text"], title=entry["title"],
                                  doi=entry.get("doi") or "", url=entry.get("url") or "", page=chunk.get("page")).prepare())
        coverage["compared_sources"].append({"title": entry["title"], "doi": entry.get("doi"), "basis": "open-access full text"})
    coverage["compared"] = len(coverage["compared_sources"])
    coverage["seconds"] = round(monotonic() - started, 1)
    return docs, coverage, new_cache


class ExternalTextCache:
    """Public open-access texts fetched for comparison, reused for 30 days (TTL index)."""

    def __init__(self, collection):
        self.collection = collection

    async def ensure_indexes(self):
        await self.collection.create_index("expires", expireAfterSeconds=0)

    async def fetch(self, keys):
        rows = {}
        async for row in self.collection.find({"_id": {"$in": list(keys)}}):
            rows[row["_id"]] = row
        return rows

    async def save(self, entries: dict):
        for key, entry in entries.items():
            await self.collection.replace_one({"_id": key}, entry, upsert=True)
