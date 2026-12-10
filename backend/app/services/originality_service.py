"""Run, cache and persist originality checks. Used by the API and by the Studio orchestrator (no model calls)."""
from __future__ import annotations

import hashlib
import json
from time import monotonic

from starlette.concurrency import run_in_threadpool

from ..config import get_settings
from ..telemetry import event
from .originality import ALGORITHM_VERSION, STATUS_LABELS, evaluate, manuscript_fingerprint, resolve_policy, section_kind
from .originality import corpus_fingerprint
from .originality_corpus import build_corpus, project_sources
from .originality_external import fetch_texts, search_records
from .section_review import next_action, section_fingerprint, section_review


def comparable_sections(project: dict) -> list[dict]:
    """Sections that are compared: body text only. References are bibliographic and Keywords are a list of terms."""
    return [{"id": row["id"], "title": row.get("title", ""), "body": row.get("body", "")}
            for row in project.get("sections") or [] if row.get("id") and section_kind(row.get("title", "")) == "body"]


def embedding_ready(embeddings) -> bool:
    """The local embedding model can run without a download: its files are installed. A request never starts a
    download (an interrupted one used to leave the meaning check waiting forever); once the files are present again,
    the next request uses them."""
    path = getattr(getattr(embeddings, "model", None), "DOWNLOAD_PATH", None)
    if path is None:
        return True  # an embedder without a download location (tests, other providers)
    from pathlib import Path
    return all((Path(path) / "onnx" / name).is_file() for name in ("model.onnx", "tokenizer.json"))


def _embedder(ingestion):
    embeddings = getattr(ingestion, "embeddings", None)
    if embeddings is None or not embedding_ready(embeddings):
        return None

    def embed(texts):
        vectors = embeddings.embed(texts)
        unit = []
        for vector in vectors:
            norm = sum(value * value for value in vector) ** .5 or 1.0
            unit.append([value / norm for value in vector])
        return unit
    return embed


async def owned_project_papers(paper_repository, owner: str, project: dict) -> dict:
    papers = {}
    for source in project_sources(project):
        paper_id = source.get("paperId")
        if paper_id and paper_id not in papers:
            paper = await paper_repository.find(owner, paper_id)
            if paper:
                papers[paper_id] = paper
    return papers


async def external_corpus(state, project: dict, policy: dict):
    """Author-authorised open-access comparison (topic keywords only leave the server). Cached public texts are reused."""
    from ..config import get_settings
    discovery = getattr(state, "discovery_service", None)
    records, coverage = await run_in_threadpool(search_records, discovery, project, int(policy.get("external_limit", 6)))
    cache = getattr(state, "originality_external_cache", None)
    from .originality_external import cache_id
    cached = await cache.fetch([cache_id(row) for row in records]) if cache and records else {}
    docs, coverage, fresh = await run_in_threadpool(fetch_texts, discovery, state.ingestion_service, get_settings(), records, cached, coverage)
    if cache and fresh:
        await cache.save(fresh)
    event("EXTERNAL_COVERAGE_COMPLETED", discovered=coverage["discovered"], accessible=coverage["accessible"],
          compared=coverage["compared"], unavailable=len(coverage["unavailable"]), cache_hits=len(cached))
    return docs, coverage


def cache_key(manuscript_print: str, corpus_print: str, policy: dict) -> str:
    return hashlib.sha256(json.dumps([ALGORITHM_VERSION, manuscript_print, corpus_print, policy], sort_keys=True).encode()).hexdigest()


async def run_check(state, owner: str, project_id: str, record: dict, *, policy_overrides=None, trigger="manual",
                    attempt=0, run_id=None, force=False, save_report=True) -> dict:
    """Check the saved manuscript. An unchanged manuscript, corpus and policy reuse the stored report."""
    began = monotonic()
    project = record["project"]
    policy = resolve_policy(policy_overrides or project.get("originalityPolicy"))
    sections = comparable_sections(project)
    manuscript_print = manuscript_fingerprint(sections)
    event("ORIGINALITY_CHECK_STARTED", project_id=project_id, run_id=run_id, attempt=attempt, trigger=trigger,
          section_count=len(sections))
    papers = await owned_project_papers(state.paper_repository, owner, project)
    docs, coverage = await run_in_threadpool(build_corpus, state.ingestion_service, owner, project, papers)
    if policy.get("external_discovery"):
        external_docs, external = await external_corpus(state, project, policy)
        docs += external_docs
        coverage["external"] = external
        coverage["text_sources"] += external["accessible"]
        coverage["fingerprint"] = corpus_fingerprint(docs)
    event("COMPARISON_CORPUS_READY", project_id=project_id, run_id=run_id, source_count=coverage["sources_total"],
          full_text_sources=coverage["full_text_sources"], abstract_only_sources=coverage["abstract_only_sources"],
          unavailable_sources=coverage["unavailable_sources"], document_count=len(docs))
    key = cache_key(manuscript_print, coverage["fingerprint"], policy)
    repository = state.originality_reports
    if not force and (cached := await repository.cached(owner, project_id, key)):
        event("ORIGINALITY_REPORT_COMPLETED", project_id=project_id, run_id=run_id, cache_hit=True, report_id=cached["_id"],
              status=cached["status"], duration_ms=round((monotonic() - began) * 1000, 2))
        return cached
    decisions = await repository.decisions(owner, project_id)
    result = await run_in_threadpool(evaluate, sections, docs, project.get("claims") or [], policy, coverage,
                                     _embedder(state.ingestion_service), decisions)
    if not save_report:
        return {**result, "corpus_fingerprint": coverage["fingerprint"]}
    metrics = result.get("metrics") or {}
    stats = result.get("stats") or {}
    event("EXACT_MATCH_CHECK_COMPLETED", project_id=project_id, run_id=run_id, match_count=stats.get("exact_matches", 0),
          near_duplicate_count=stats.get("near_duplicate_matches", 0), raw_similarity=metrics.get("raw_similarity"))
    event("SEMANTIC_MATCH_CHECK_COMPLETED", project_id=project_id, run_id=run_id, indicator_count=stats.get("semantic_indicators", 0))
    report = await repository.create({
        "owner": owner, "project": project_id, "project_version": record["version"], "cache_key": key,
        "manuscript_fingerprint": manuscript_print, "corpus_fingerprint": coverage["fingerprint"],
        "section_fingerprints": {row["id"]: section_fingerprint(row) for row in sections},
        "policy": policy, "algorithm_version": ALGORITHM_VERSION, "trigger": trigger, "attempt": attempt, "run_id": run_id,
        "coverage": {k: v for k, v in coverage.items() if k != "fingerprint"}, "duration_ms": round((monotonic() - began) * 1000, 2),
        "model_calls": 0, **result})
    event("ORIGINALITY_REPORT_COMPLETED", project_id=project_id, run_id=run_id, cache_hit=False, report_id=report["_id"],
          status=report["status"], match_count=len(report.get("matches") or []),
          adjusted_similarity=metrics.get("adjusted_similarity"), duration_ms=report["duration_ms"])
    if report["status"] == "revision_required":
        event("ORIGINALITY_REVISION_REQUIRED", project_id=project_id, run_id=run_id, attempt=attempt,
              affected_sections=len(report.get("affected_sections") or []))
    return report


def public_report(report: dict | None, project: dict | None = None) -> dict:
    settings = get_settings()
    flags = {"automatic_revision_enabled": settings.orchestra_automatic_originality_revision_enabled,
             "ai_correction_enabled": settings.orchestra_ai_claim_correction_enabled,
             "rewrite_proposals_enabled": getattr(settings, "orchestra_originality_rewrite_proposals_enabled", False)}
    if not report:
        empty = {"status": "not_checked", "status_label": STATUS_LABELS["not_checked"], **flags}
        if project is not None:
            empty["section_review"] = section_review(None, project, comparable_sections(project))
            empty["next_action"] = next_action(None, empty["section_review"], False)
        return empty
    body = {key: value for key, value in report.items() if key not in {"owner", "cache_key", "_id", "decisions"}}
    body["id"] = report["_id"]
    body.update(flags)
    if project is not None:
        sections = comparable_sections(project)
        body["outdated"] = manuscript_fingerprint(sections) != report.get("manuscript_fingerprint")
        body["section_review"] = section_review(report, project, sections)
        body["next_action"] = next_action(report, body["section_review"], body["outdated"])
    body.pop("section_fingerprints", None)
    return body
