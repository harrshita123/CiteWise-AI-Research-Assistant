"""Build a reviewable research proposal from approved, indexed passages."""
import re
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .literature_matrix import matrix_rows
from .manuscript_plan import PAPER_TYPES, build_outline, valid_domain
from .reference_topics import ReferenceCache, fingerprint
from .studio_discovery import log
from .studio_writing import WritingProviderError, retrieve

_LIMITATION = re.compile(r"\b(?:a limitation|limitations? of (?:this|our)|(?:this|our) study (?:was limited|did not)|"
                         r"we (?:did not|could not) (?:include|measure|assess|test|evaluate|examine))\b", re.I)
_FUTURE = re.compile(r"\b(?:future (?:work|studies|research) should|further studies should)\b", re.I)
_cache = ReferenceCache()

PLAN_FIELDS = ("domain", "problem", "objectives", "researchQuestions", "direction", "assumptions", "unknowns", "contribution")
# Text about the prompt or the model itself is never a research plan value.
_META_PLAN = re.compile(r"(?i)\b(?:the user'?s?|user requirements?|indexed passages?|supplied passages?|provided passages?|"
                        r"I (?:must|will|need|should)|as an AI|propose a plan|the domain is|the problem is|this plan)\b")


def clean_plan(plan, inputs):
    """Repair and screen model plan fields. Returns (plan, cleared_field_names).

    A field the model copied from the author's (shortened) requirement keeps the author's full text; meta-talk
    and a direction that only repeats the domain are cleared so they stay editable instead of looking final.
    """
    cleared = []
    for field in PLAN_FIELDS:
        value = " ".join(str(plan.get(field) or "").split()) if field != "researchQuestions" else str(plan.get(field) or "").strip()
        original = str(inputs.get(field) or "").strip()
        compact_value = " ".join(value.split())
        if original and compact_value and len(compact_value) < len(" ".join(original.split())) and \
                " ".join(original.split()).startswith(compact_value.rstrip(".…")):
            value = original
        if field != "domain" and value and _META_PLAN.search(value):
            value = ""
        if field == "direction" and value and value.casefold() == str(plan.get("domain") or "").strip().casefold():
            value = ""
        if not value and plan.get(field):
            cleared.append(field)
        plan[field] = value
    return plan, cleared


class Opportunity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(min_length=20, max_length=350)
    evidence_ids: list[str] = Field(min_length=1, max_length=4)


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    domain: str = Field(max_length=150)
    problem: str = Field(max_length=600)
    objectives: str = Field(max_length=600)
    researchQuestions: str = Field(max_length=600)
    direction: str = Field(max_length=600)
    assumptions: str = Field(max_length=600)
    unknowns: str = Field(max_length=600)
    contribution: str = Field(max_length=600)
    paperType: Literal[PAPER_TYPES]
    outline: list[str] = Field(max_length=16)
    evidence_ids: list[str] = Field(min_length=1, max_length=10)
    opportunities: list[Opportunity] = Field(max_length=5)


class LocalProposal(Proposal):
    outline: list[str] = Field(max_length=5)
    evidence_ids: list[str] = Field(min_length=1, max_length=4)
    opportunities: list[Opportunity] = Field(max_length=2)


class PreparedOutline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outline: list[str] = Field(max_length=4)
    evidence_ids: list[str] = Field(min_length=1, max_length=3)
    opportunities: list[Opportunity] = Field(max_length=1)


def clean_outline(values):
    unique = {}
    for value in values:
        value = " ".join(value.split()).strip(" -#.")[:110].strip()
        if value:
            unique.setdefault(value.casefold(), value)
    return list(unique.values())[:16]


def _observations(evidence):
    observations = {}
    for row in evidence:
        for sentence in re.split(r"(?<=[.!?])\s+", row["text"]):
            sentence = " ".join(sentence.split())
            if not 30 <= len(sentence) <= 350:
                continue
            if _LIMITATION.search(sentence):
                kind = "Documented limitation"
            elif _FUTURE.search(sentence):
                kind = "Potential gap"
            else:
                continue
            observations.setdefault(sentence.casefold(), {
                "kind": kind, "description": sentence, "sourceId": row["sourceId"], "page": row["page"],
                "section": row["section"],
                "evidenceIds": [row["id"]],
            })
    return list(observations.values())[:6]


def _evidence_outline(topic, project, evidence, observations):
    """Paper-type template. Source PDF headings and the topic itself are never used as sections."""
    if not evidence:
        return []
    materials = project.get("orchestraMaterials") or {}
    return build_outline(project.get("paperType") or "Review", topic,
                         has_author_results=bool(materials.get("results")),
                         source_count=len({row["paperId"] for row in evidence}))


def prepare(ingestion, owner, project, owned, provider, operation, saved_plans=None):
    """saved_plans: an optional durable store (get(key) / put(key, plan)) behind the short in-memory cache, so a
    reopened project or a restarted backend reuses a completed plan for the same inputs instead of asking the model."""
    started = monotonic()
    topic = project["topic"].strip()
    inputs = {key: project.get(key, "") for key in PLAN_FIELDS}
    query = " ".join([topic, inputs["researchQuestions"], inputs["objectives"], inputs["direction"],
                      "methods findings limitations future research"])[:1200]
    rows, failures, hit = retrieve(ingestion, owner, list(owned.values()), query)
    approved = set(project["approved"])
    sources = {item.get("paperId"): item for item in project["candidates"] if item["id"] in approved}
    evidence = [{"id": f"p{index}", "sourceId": sources[paper_id]["id"], "paperId": paper_id,
                 "page": chunk.page_number if chunk.page_number > 0 else None,
                 "section": chunk.section, "text": chunk.text[:1000]}
                for index, (paper_id, chunk) in enumerate(rows, 1) if chunk.page_number > 0 or chunk.section]
    log("RESEARCH CONTEXT GENERATION", operation, started, "partial" if failures else "complete",
        source_count=len(owned), passage_count=len(evidence), failed_source_count=failures, cache_hit=hit)
    observations = _observations(evidence)
    source_ids = {paper_id: source["id"] for paper_id, source in sources.items() if paper_id in owned}
    matrix, _, matrix_failures = matrix_rows(ingestion, owner, owned, source_ids)
    log("LITERATURE MATRIX", operation, started, "partial" if matrix_failures else "complete",
        source_count=len(matrix["notes"]), model_dispatch_count=0)
    result = {"plan": None, "evidence": evidence, "opportunities": observations, "matrix": matrix,
              "outline": _evidence_outline(topic, project, evidence, observations),
              "origin": "indexed_evidence_only" if evidence else "no_indexed_evidence",
              "model_dispatch_count": 0, "failed_source_count": failures}
    if provider and evidence:
        model = provider.model
        versions = [(key, record.get("file_hash"), str(record.get("updated_at")), record.get("embedding_model"))
                    for key, record in owned.items()]
        key = ("studio_plan_v1", owner, project["id"], model, getattr(provider, "cache_version", None),
               fingerprint([topic, project.get("paperType"), inputs, versions, evidence]))
        cached = _cache.get(key)
        saved_hit = False
        if cached is None and saved_plans is not None:
            cached = saved_plans.get(key)
            saved_hit = cached is not None
            if saved_hit:
                _cache.put(key, cached)
        log("MODEL ROUTING", operation, started, provider=getattr(provider, "name", "Gemini"), model=model,
            cache_hit=cached is not None, saved_result_restored=saved_hit)
        try:
            if cached is None:
                result["model_dispatch_count"] = 1
                sent = evidence[:8] if getattr(provider, "compact_context", False) is True else evidence
                proposal = provider.prepare_plan({"topic": topic, "paper_type": project.get("paperType"), "requirements": inputs,
                    "passages": [{name: row[name] for name in ("id", "section", "text")} for row in sent]}, operation)
                cached = Proposal.model_validate(proposal).model_dump()
                known = {row["id"] for row in sent}
                valid_opportunities = [item for item in cached["opportunities"]
                    if set(item["evidence_ids"]) <= known and item["description"].strip().endswith("?")
                    and not re.search(r"(?i)\b(?:verified gap|never been studied|no prior research|first study)\b",
                                      item["description"])]
                rejected = len(cached["opportunities"]) - len(valid_opportunities)
                if not set(cached["evidence_ids"]) <= known or (rejected and getattr(provider, "name", None) != "Ollama"):
                    raise WritingProviderError("invalid_plan_evidence")
                if rejected:
                    log("RESEARCH GAP VALIDATION", operation, started, "some_rejected", rejected_count=rejected)
                    cached["opportunities"] = valid_opportunities
                cached["domain"] = valid_domain(cached["domain"], topic)
                cached, cleared = clean_plan(cached, inputs)
                if cleared:
                    log("RESEARCH PLAN VALIDATION", operation, started, "some_cleared", cleared_fields=cleared)
                cached["outline"] = build_outline(cached["paperType"], topic, clean_outline(cached["outline"]),
                    has_author_results=bool((project.get("orchestraMaterials") or {}).get("results")),
                    source_count=len(owned))
                if not cached["outline"] or not any(cached[field].strip() for field in PLAN_FIELDS):
                    raise WritingProviderError("empty_plan")
                _cache.put(key, cached)
                if saved_plans is not None:
                    saved_plans.put(key, cached)
            by_id = {row["id"]: row for row in evidence}
            result.update(plan={field: cached[field] for field in (*PLAN_FIELDS, "paperType")},
                          outline=cached["outline"], origin="ai_review_required",
                          opportunities=[*observations, *[
                {"kind": "Potential gap", "description": item["description"], "evidenceIds": item["evidence_ids"],
                 "sourceId": by_id[item["evidence_ids"][0]]["sourceId"], "page": by_id[item["evidence_ids"][0]]["page"],
                 "section": by_id[item["evidence_ids"][0]]["section"]}
                for item in cached["opportunities"]]])
        except (ValueError, WritingProviderError) as exc:
            result["model_error"] = getattr(exc, "category", "invalid_plan")
            log("RESEARCH TOPIC ANALYSIS", operation, started, "failed", reason=result["model_error"])
    else:
        log("MODEL ROUTING", operation, started, "skipped", reason="no_provider" if not provider else "no_indexed_evidence")
    log("DOMAIN IDENTIFICATION", operation, started, "proposed" if result["plan"] and result["plan"]["domain"] else "unavailable")
    log("RESEARCH GAP ANALYSIS", operation, started, result["origin"], opportunity_count=len(result["opportunities"]))
    log("OUTLINE GENERATION", operation, started, result["origin"], section_count=len(result["outline"]))
    return result
