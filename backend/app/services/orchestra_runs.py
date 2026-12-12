"""Server-owned, restartable PaperOrchestra project workflow."""
import asyncio
from collections import Counter
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
import json
import re
from time import monotonic
from uuid import uuid4

from anyio import from_thread
from starlette.concurrency import run_in_threadpool

from ..config import get_settings
from ..providers.answers import ClaimAssessment, ClaimQuote, Evidence as VerificationEvidence
from ..providers.hosted_routes import studio_profile, studio_route_role, studio_transport_for_role
from ..repositories.gemini_budget import GeminiAdmissionError, OUTPUT_RESERVATION
from ..repositories.orchestra_runs import now
from ..telemetry import event, request_id
from ..providers.ollama_admission import OllamaAdmission, ollama_owner, ollama_pilot_admin
from .claim_verification import Claim, certainty_overstated, has_proposition_overlap, overgeneralized, quote_matches_pdf_page, quoted_terms_supported, review_claims
from .section_evidence import ledger, section_findings, sentence_target_for, writing_plan
from .assertion_checks import assertion_issues, assertion_parts, capped_status, merged_status, strip_author_year
from .orchestra_agents import OrchestraAgents, _numbered_extracts, candidate_extracts, is_incomplete_quote
from .orchestra_materials import TEMPLATES, UPSTREAM, build_context, render_figure, snapshot, source_versions_match, version
from .literature_matrix import (ASSISTED_VERSION, DESIGN_COLUMN, EMPTY_VALUES, FIELDS as MATRIX_FIELDS, NOT_FOUND,
                                assisted_cells, candidate_sentences, cell_summary, design_candidates, design_label, design_summary,
                                extract_paper, guard as matrix_guard, locator as matrix_locator)
from .manuscript_engine import (GENERATED, REMOVE_STATUSES, apply_verification, claim_passages, clean_generated_sentence,
                                plain_artifact_data,
                                clear_generated_section, map_author_claims, preserve_verified, snapshot_section, unmapped_sentences,
                                complete_sentence, frame_summary, mark_section_insufficient, LIMITATION_CUE,
                                deterministic_text, pending_claims, persist, verification_summary,
                                write_generated_section, write_plain_section, write_references)
from .manuscript_plan import DETERMINISTIC, PURPOSE, is_review, section_role
from .pdf_processing import original_page_texts
from .studio_writing import WritingProviderError, rank_indexed_windows, section_kind
from .verification_gates import ready_for_research
from .originality import quoted_spans
from .originality_service import _embedder as originality_embedder, run_check as originality_check
from .passage_revision import draft_overlap, eligible as revision_eligible, preserved as passage_preserved, target_passages
from .revision_evidence import evidence_gaps, prepare_revision_evidence
from .claim_correction import (audit, correction_key, current_hash, ISSUE_LIMIT, open_issues, previous_attempt,
                               record_issues)
from .revision_gate import assess as assess_revision, numbers as revision_numbers, terms as revision_terms

# UTF-8 bytes conservatively bound input tokens for the fixed prompt and bounded payload.
CALL_TOKEN_RESERVATION = 70_000 + OUTPUT_RESERVATION
ORCHESTRA_VERSION = "orchestra-v12"  # v12: assertion checks, clause-level verification, grouped purpose review, evidence-first drafting; v11: bracketed trailing alias pointers stripped, Improve keeps numbers/hedges/attribution; v10: known passage aliases never reach text; v9 support-quote rules
NO_MODEL = {"results", "references", "figure", "keywords", "search_methods", "author_methods", "matrix", "preserve_verified", "author_claims",
            "originality_check", "originality_literature", "originality_outline", "publication_format"}
# Claims are verified in bounded batches after all sections are written.
VERIFY_BATCH_CLAIMS = 10
VERIFY_BATCH_CHARS = 7000
ESTIMATED_CLAIMS_PER_SECTION = 6
# Unsupported generated claims get one bounded, evidence-only revision attempt before removal.
REVISE_BATCH_CLAIMS = 4
REVISE_MAX_CLAIMS = 8
# Revision uses a rewrite and a re-verification call per batch of REVISE_BATCH_CLAIMS claims.
ESTIMATED_REVISION_CALLS = 2 * -(-REVISE_MAX_CLAIMS // REVISE_BATCH_CLAIMS)
SUMMARY_ROLES = {"abstract", "conclusion"}
MAX_SECTIONS = 16  # Matches the outline limit accepted by the project validator.
# Read-only requests whose saved result is reused when the same request is made on unchanged content.
REUSABLE_TASKS = {"assist", "refine", "refine_text"}
# Per-section writing targets: (evidence passages offered, sentences requested).
LENGTHS = {"concise": (6, "four to seven"), "standard": (8, "seven to ten"),
           "detailed": (10, "ten to fourteen, in two or three paragraphs")}
# A body section left empty by verification gets one redraft from different passages (at most this many per run).
MAX_SECTION_RETRIES = 3
COMPARISON_SOURCES = 2


SEMANTIC_CANDIDATE = 0.65  # MiniLM cosine; measured: paraphrases wrongly removed by the shared-term screen scored 0.65-0.88


def semantic_quotes(embeddings, claim, quotes, threshold=SEMANTIC_CANDIDATE, limit=3):
    """Extracts semantically close to the claim (local embedding model), best first; empty without embeddings."""
    if embeddings is None or not quotes:
        return []
    try:
        vectors = embeddings.embed([claim, *quotes])
    except Exception:
        return []
    def cosine(left, right):
        norm = (sum(a * a for a in left) ** .5) * (sum(b * b for b in right) ** .5)
        return sum(a * b for a, b in zip(left, right)) / norm if norm else 0.0
    scored = sorted(((cosine(vectors[0], vector), quote) for vector, quote in zip(vectors[1:], quotes)), reverse=True)
    return [quote for score, quote in scored if score >= threshold][:limit]


def stable_hash(value):
    return sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def manuscript_stages(sections, paper_type="Review"):
    """Draft every empty section once, then verify all claims together, then build references."""
    order = {"conclusion": 1, "abstract": 2}
    targets = sorted((row for row in sections if not row["body"].strip()),
                     key=lambda row: order.get(section_role(row["title"]), 0))
    review = is_review(paper_type)
    stages, drafted = [], 0
    for row in targets:
        purpose = section_role(row["title"])
        if purpose == "references":
            continue
        if purpose in {"keywords", "search_methods", "results"}:
            role = purpose
        elif purpose == "methods":
            role = "search_methods" if review else "author_methods"
        elif purpose == "literature":
            role = "literature"
        else:
            role = "section"
        stages.append({"role": role, "section": row["id"], "purpose": purpose})
        drafted += role not in NO_MODEL
    if not stages:
        raise WritingProviderError("manuscript_has_no_empty_sections")
    # Conclusion and abstract summarize the verified body, so they are written after the main check
    # and verified in their own small batch.
    summaries = [row for row in stages if row["purpose"] in {"conclusion", "abstract"}]
    main = [row for row in stages if row not in summaries]
    main_drafts = sum(row["role"] not in NO_MODEL for row in main)
    stages = main
    if main_drafts:
        stages.append({"role": "final_verify", "estimated_batches": ESTIMATED_REVISION_CALLS + max(
            1, -(-main_drafts * ESTIMATED_CLAIMS_PER_SECTION // VERIFY_BATCH_CLAIMS))})
        # Sections that verification emptied are redrafted once from passages not used before; a section that
        # still has text skips its retry without a model call. Their claims join the summary check below.
        stages += [{**row, "retry": True, "estimated_batches": 0} for row in main
                   if row["role"] in {"section", "literature"}]
    if summaries:
        stages += summaries + [{"role": "final_verify", "estimated_batches": 1, "summary": True}]
    elif main_drafts:
        stages.append({"role": "final_verify", "estimated_batches": 1, "summary": True})
    if main_drafts:
        # One bounded, whole-manuscript purpose check after writing; it labels problems and never rewrites text.
        stages.append({"role": "purpose_review"})
    if any(section_role(row["title"]) == "references" for row in sections):
        stages.append({"role": "references"})
    return stages


SECTION_ACTIONS = {"regenerate", "expand", "improve", "review", "correct"}
# Text about the verification itself is never manuscript prose.
META_STATEMENT = re.compile(r"\b(?:the|this|provided|supplied|listed) (?:claim|claims|extracts?|passages?)\b|"
                            r"\b(?:is|are) (?:not )?(?:supported|unsupported) by\b", re.I)


AUTHOR_CLAIM_LIMIT = 12
ACTION_INSTRUCTIONS = {
    "regenerate": "Rewrite this section from the evidence so it fulfils its purpose.",
    "improve": "Improve the coherence, flow and clarity of this section while keeping every fact, number and qualification.",
    "expand": "Add new statements from evidence not yet used in this section; do not repeat what it already says.",

}


def section_action_stages(sections, selected, action):
    """One section, then the shared batched check of only its unchecked claims, then references."""
    row = next((row for row in sections if row["id"] == selected), None)
    if row is None:
        raise WritingProviderError("section_required")
    purpose = section_role(row["title"])
    if purpose in DETERMINISTIC or purpose in {"results", "methods"} and action != "review":
        raise WritingProviderError("section_not_generated")
    if action == "correct":
        # Revise only the flagged generated sentences from their own evidence; the revision is verified inside the step.
        return [{"role": "correct_issue", "section": selected, "estimated_batches": 2}, {"role": "references"}]
    if action == "review":
        first = {"role": "author_claims", "section": selected}
    else:
        if action in {"expand", "improve"} and not row["body"].strip():
            raise WritingProviderError("section_text_required")
        first = {"role": "literature" if purpose == "literature" else "section", "section": selected, "purpose": purpose,
                 "action": action}
    preserve = [{"role": "preserve_verified", "section": selected}] if action == "improve" else []
    return [first, {"role": "final_verify", "estimated_batches": 2}, *preserve, {"role": "references"}]


def plan_job(kind, sections, selected, assisted_figure=False, paper_type="Review", action=None, claim=None):
    if kind == "section_action":
        if action not in SECTION_ACTIONS:
            raise WritingProviderError("section_action_required")
        return section_action_stages(sections, selected, action)
    if kind == "verify_manuscript":
        return [{"role": "final_verify", "estimated_batches": 3}, {"role": "references"}]
    if kind == "originality_revision":
        if not any(row["body"].strip() for row in sections):
            raise WritingProviderError("manuscript_text_required")
        # The check decides whether revision is needed and appends the bounded revision stages itself.
        return [{"role": "originality_check", "attempt": 0}]
    if kind == "assist":
        return [{"role": "assist", "section": selected}]
    if kind == "originality_rewrite":
        if not selected:
            raise WritingProviderError("section_required")
        return [{"role": "originality_rewrite", "section": selected, "estimated_batches": 2}]
    if kind == "claim_correction":
        if not selected or not claim:
            raise WritingProviderError("claim_required")
        return [{"role": "claim_correction", "section": selected, "claim": claim, "estimated_batches": 2}]
    if kind == "manuscript":
        if not sections:
            raise WritingProviderError("approved_outline_required")
        return manuscript_stages(sections, paper_type)
    if kind == "outline":
        return [{"role": "outline"}]
    if kind == "review_manuscript":
        if not any(row["body"].strip() for row in sections):
            raise WritingProviderError("manuscript_text_required")
        return [{"role": "manuscript_review"}]
    if kind in {"section", "refine", "verify"} and not selected:
        raise WritingProviderError("section_required")
    if kind == "figure":
        return ([{"role": "figure_plan"}] if assisted_figure else []) + [{"role": "figure"}]
    if kind == "verify":
        return [{"role": "verify", "section": selected, "author_draft": True}]
    if kind == "literature":
        return [{"role": "literature"}, {"role": "verify", "draft_cursor": 0}]
    row = next(row for row in sections if row["id"] == selected)
    flavor = section_kind(row["title"])[0]
    if flavor in {"results", "references"}:
        return [{"role": flavor, "section": selected}]
    return [{"role": kind, "section": selected},
            {"role": "verify", "section": selected, "draft_cursor": 0}]


async def owned_papers(repository, owner, references):
    result = {}
    for reference in references:
        paper_id = reference["paperId"]
        if paper_id and paper_id not in result:
            paper = await repository.find(owner, paper_id)
            if paper and ready_for_research(paper):
                result[paper_id] = paper
    return result


def new_job(owner, project, record, requested, papers, provider=None):
    inputs = requested.model_dump()
    project_data = record["project"]
    if inputs["task"] == "manuscript" and sum(bool(row["title"].strip()) for row in project_data.get("sections", [])) > MAX_SECTIONS:
        raise WritingProviderError("manuscript_section_limit")
    materials = snapshot(project_data, inputs["materials"], inputs["section_id"])
    if inputs["section_id"] and not any(row["id"] == inputs["section_id"] for row in materials["sections"]):
        raise WritingProviderError("section_not_found")
    if inputs["task"] == "refine_text":
        from .refine_runs import plan as refine_plan
        if not inputs.get("refine"):
            raise WritingProviderError("refinement_settings_required")
        stages = refine_plan(inputs["refine"], materials["sections"], inputs["section_id"])
    elif inputs["task"] == "matrix":
        stages = [{"role": "matrix", "paper": paper_id, "assisted": provider is not None} for paper_id in list(papers)[:8]]
        if not stages:
            raise WritingProviderError("indexed_evidence_required")
    else:
        stages = plan_job(inputs["task"], materials["sections"], inputs["section_id"], (inputs["figure"] or {}).get("assisted", False),
                          project_data.get("paperType") or "Review", inputs.get("action"), inputs.get("claim_id"))
        if inputs["task"] == "manuscript" and inputs.get("prepare_matrix"):
            review = project_data.get("literatureReview") or {}
            existing, assisted = review.get("notes", {}), review.get("assisted", {})
            # Re-extract a row until it has had the model-assisted pass; author-edited cells are never replaced.
            matrix = [{"role": "matrix", "paper": ref["paperId"], "assisted": provider is not None}
                      for ref in materials["references"] if ref["paperId"] in papers and (
                          assisted.get(ref["id"]) != ASSISTED_VERSION if provider is not None
                          else not any(value and value not in EMPTY_VALUES for value in existing.get(ref["id"], {}).values()))]
            stages = list({row["paper"]: row for row in matrix}.values())[:8] + stages
    if inputs["task"] == "manuscript" and inputs.get("originality_check", True):
        stages.append({"role": "originality_check", "attempt": 0})
    calls = sum(task.get("estimated_batches", 1) for task in stages if task["role"] not in NO_MODEL or task.get("assisted"))
    versions = {key: version(value) for key, value in papers.items()}
    if inputs["task"] in REUSABLE_TASKS:
        # Assistant and refinement requests only read the project: identify them by what they read (section text,
        # sources, plan, instructions, selection, model, pipeline version), not by the save counter, which every
        # autosave advances. The same request on unchanged content then returns its saved result without a model call.
        request_key = {key: value for key, value in inputs.items() if key != "version"}
        scope = [UPSTREAM, owner, project, "content", stable_hash(materials), request_key, versions, ORCHESTRA_VERSION,
                 provider]
    else:
        scope = [UPSTREAM, owner, project, record["version"], inputs, versions, ORCHESTRA_VERSION, provider]
    if inputs["task"] in {"section", "refine", "literature", "refine_text"}:
        scope.append(stages)
    stamp = now()
    return {"_id": stable_hash(scope), "owner": owner, "project": project, "project_version": record["version"],
            "status": "pending", "created": stamp, "updated": stamp, "stages": stages,
            "request": inputs, "snapshot": materials, "source_versions": versions, "requires_model": calls > 0,
            "expected_dispatches": calls, "request_limit": inputs["request_limit"], "token_limit": inputs["token_limit"],
            "provider": provider,
            "dispatches": 0, "reserved_tokens": 0, "retry_count": 0, "cursor": 0, "artifacts": []}


def _passages(context):
    # The experiment or study part keeps multi-study findings attached to the right study.
    return [{"id": row["alias"], "text": row["text"][:850], "section": row["section"],
             "page": row["page"], "format": row["source_format"], "work": row["title"][:90],
             **({"study_part": row["experiment"]} if row.get("experiment") else {})}
            for row in context["evidence"][:10]]


# A passage that reports other publications' work (bracketed or author-year citations, "X et al.") is secondary
# evidence: its findings belong to the cited studies, not to the source's own authors.
_SECONDARY_MARKER = re.compile(r"\[\d+(?:\s*[,–-]\s*\d+)*\]|\b[A-Z][a-z]+ et al\.?|\(\s*[A-Z][^()]{0,60}(?:19|20)\d{2}[a-z]?\s*\)")


def annotate_passages(passages, evidence, project):
    """Tell the writer each passage's evidence type: the source's study design from the literature matrix and
    whether the passage reports other studies' work. Labels come from recorded matrix values and the passage
    text only; a source without a recorded design gets no label rather than a guessed one."""
    notes = ((project or {}).get("literatureReview") or {}).get("notes") or {}
    by_alias = {row["alias"]: row for row in evidence}
    for row in passages:
        source = by_alias.get(row["id"]) or {}
        label = design_label((notes.get(source.get("source_id")) or {}).get("design"))
        if label:
            row["design"] = label
        if _SECONDARY_MARKER.search(source.get("text") or ""):
            row["secondary"] = True
    return passages


def _validate_draft(data, evidence, section):
    """Deterministically keep only segments whose evidence IDs exist in the approved evidence.

    A segment citing an unknown ID is dropped (and counted) instead of failing the whole section.
    """
    known = {row["alias"]: row for row in evidence}
    claims = []
    rejected = 0
    for index, segment in enumerate(data["segments"]):
        aliases = list(dict.fromkeys(segment["evidence_ids"]))
        if any(alias not in known for alias in aliases):
            rejected += 1
            continue
        if "[@source-" in segment["text"] or re.search(r"\\(?:cite|input|include|write|begin)\b", segment["text"]):
            raise WritingProviderError("embedded_markup")
        if segment["kind"] == "author_material":
            raise WritingProviderError("unverified_author_material")
        claims.append({"claim_id": f"claim-{index + 1}", "kind": segment["kind"], "text": segment["text"],
                       "passages": aliases,
                       "status": "Insufficient evidence" if not aliases and segment["kind"] == "published_claim" else "Not checked",
                       "support": []})
    if not claims and rejected:
        raise WritingProviderError("unknown_citation")
    return {"kind": "draft", "section": section, "text": "\n\n".join(row["text"] for row in claims),
            "claims": claims, "missing": [value[:350] for value in data["missing"]],
            "evidence": list(known.values()), "verification": "not_run", "rejected_segments": rejected}


UNREVIEWED_REASONS = {"missing_claim_assessment", "duplicate_claim_assessment"}


def source_profiles(project=None, job=None):
    """Each approved source's own description and author list, used to check attribution in statements.
    From the saved project when available; the job snapshot has titles only (authors then stay unchecked)."""
    rows = (project or {}).get("candidates") or ((job or {}).get("snapshot") or {}).get("references") or []
    return {row["id"]: (" ".join(str(row.get(key) or "") for key in ("title", "date", "venue")), str(row.get("authors") or ""))
            for row in rows if row.get("id")}


def verified_artifact(draft, data, *, guard_relevance=False, tolerant=False, profiles=None):
    """Apply a verifier response deterministically.

    ``tolerant`` (final verification) discards a review that names a claim outside the batch and treats
    duplicated reviews as missing, instead of failing the whole batch: such claims come back with a
    reason in ``UNREVIEWED_REASONS`` so the caller can check them again rather than trusting either answer.
    """
    aliases = {row["alias"]: f"c{index}" for index, row in enumerate(draft["evidence"], 1)}
    reverse = {value: key for key, value in aliases.items()}
    evidence = [VerificationEvidence(aliases[row["alias"]], row["text"]) for row in draft["evidence"]]
    allowed = {row["claim_id"]: set(row["passages"]) for row in draft["claims"]}
    assessments, deterministic, discarded = [], {}, 0
    for row in data["reviews"]:
        claim_id = row["claim_id"]
        if claim_id not in allowed:
            if tolerant:
                discarded += 1
                continue
            raise WritingProviderError("unknown_claim")
        if row.get("deterministic"):
            deterministic[claim_id] = row["deterministic"]
        support = [ClaimQuote(aliases[row["source_id"]], row["quote"])] if row["source_id"] in allowed[claim_id] and row["quote"] else []
        opposing = [ClaimQuote(aliases[row["opposing_source_id"]], row["opposing_quote"])] if row["opposing_source_id"] in allowed[claim_id] and row["opposing_quote"] else []
        assessments.append(ClaimAssessment(claim_id, row["status"], support, opposing))
    if len({row.claim_id for row in assessments}) != len(assessments) and not tolerant:
        raise WritingProviderError("duplicate_claim_review")
    if discarded:
        event("orchestra_claim_validation", component="CLAIM VERIFICATION", outcome="rejected",
              reason="unknown_claim_review", rejected_count=discarded)
    # A citation year ("Harris et al. (2018)") is not a reported number; the year is checked against the source instead.
    checks = [Claim(row["claim_id"], strip_author_year(row["text"]), "pdf", [aliases[alias] for alias in row["passages"]])
              for row in draft["claims"] if row["passages"]]
    reviews = {row.claim.id: row for row in review_claims(checks, assessments, evidence)}
    mapped = {"supported": "Supported", "partially_supported": "Partially supported",
              "unsupported": "Unsupported", "contradicted": "Conflicting"}
    final = []
    for row in draft["claims"]:
        if row["claim_id"] in reviews:
            match = reviews[row["claim_id"]]
            reason = deterministic.get(row["claim_id"]) if match.reason_code == "accepted" else None
            row = {**row, "status": mapped[match.status], "reason": reason or match.reason_code,
                   "support": [{"alias": reverse[quote.source_id], "quote": quote.quote} for quote in match.supporting
                               if quote.source_id in reverse]}
            if match.opposing:
                row["opposition"] = [{"alias": reverse[quote.source_id], "quote": quote.quote}
                                     for quote in match.opposing if quote.source_id in reverse]
            if guard_relevance and row["status"] in {"Supported", "Partially supported"}:
                excerpt = [item["quote"] for item in row["support"]]
                paraphrase = bool(excerpt) and all(quote in (row.get("semantic_quotes") or []) for quote in excerpt)
                if not has_proposition_overlap(row["text"], excerpt):
                    if paraphrase:
                        # Support found only through embedding similarity is not support. Measured on reviewed claims:
                        # 10 of 16 statements kept this way were unsupported and only 6 partly or fully supported, and
                        # word overlap did not separate them. The statement goes to bounded revision from its evidence.
                        row.update(status="Unsupported", reason="paraphrase_not_confirmed", support=[])
                    elif row["status"] == "Supported":
                        row.update(status="Unsupported", reason="irrelevant_supporting_quote", support=[])
                if row["status"] == "Supported" and not quoted_terms_supported(row["text"], excerpt):
                    row.update(status="Unsupported", reason="quoted_term_missing", support=[])
                elif row["status"] == "Supported" and certainty_overstated(row["text"], excerpt):
                    # The source reports the effect tentatively or as an association; keep it visible as partial.
                    row.update(status="Partially supported", reason="certainty_overstated")
                elif row["status"] == "Supported" and overgeneralized(row["text"], excerpt):
                    # "all", "every", "eliminates", "proves" … that the source does not say: the claim widens its scope.
                    row.update(status="Partially supported", reason="scope_overgeneralized")
                if row["status"] == "Supported" and any(is_incomplete_quote(quote) for quote in excerpt):
                    # The supporting sentence was cut at an index chunk boundary: its remainder is unknown.
                    row.update(status="Partially supported", reason="incomplete_source_sentence")
            if row["status"] in {"Supported", "Partially supported"}:
                # Deterministic assertion checks (any provider): contradiction, attribution, units, aims, simulations,
                # population, compound and added content. They only lower a status.
                by_alias = {item["alias"]: item for item in draft["evidence"]}
                cited = [by_alias[alias] for alias in row.get("passages", []) if alias in by_alias]
                support_alias = next((item["alias"] for item in row.get("support") or []), None)
                source = (by_alias.get(support_alias) or (cited[0] if cited else {})).get("source_id")
                profile, authors = (profiles or {}).get(source, ("", ""))
                quotes = [item["quote"] for item in row.get("support") or []]
                issues = assertion_issues(row["text"], quotes, [item["text"] for item in cited], profile, authors,
                                          clause_part=bool(row.get("context")))
                status, reason = capped_status(row["status"], issues)
                if status != row["status"]:
                    row.update(status=status, reason=reason, **({"support": []} if status == "Unsupported" else {}))
        final.append(row)
    return {**draft, "claims": final, "verification": "completed"}


def reviewable_draft(draft):
    supported = [claim for claim in draft["claims"] if claim["status"] == "Supported" and claim["support"]]
    withheld = [claim for claim in draft["claims"] if claim not in supported]
    if not supported or not withheld:
        return draft
    return {**draft, "claims": supported, "withheld": withheld,
            "text": "\n\n".join(claim["text"] for claim in supported)}


async def execute_step(app, job):
    store = app.state.orchestra_runs
    began = monotonic()
    step = job["stages"][job["cursor"]]
    role = step["role"]
    operation = job["_id"]
    source = job["snapshot"]
    agents = OrchestraAgents(getattr(app.state, "orchestra_transport", None))
    agents.hosted = hosted_studio(app.state)
    agents.budget = getattr(app.state, "orchestra_budget", None)
    agents.cache = getattr(app.state, "orchestra_cache", None)
    agents.cache_write = None
    artifact_usage = {}
    progressive = job["request"]["task"] in {"manuscript", "verify_manuscript", "section_action", "originality_revision"}
    extension = []
    action = step.get("action")
    correlation = request_id.set(job.get("request_id"))
    pilot = None
    owner_token = None
    try:
        admission = getattr(agents.transport, "admission", None)
        if isinstance(admission, OllamaAdmission) and (admission.admin_only or admission.owner_requests) and job.get("requires_model"):
            owner = await app.state.user_repository.find_by_id(job["owner"])
            if not owner:
                await store.fail(job, "research_context_changed")
                return
            if admission.admin_only and owner.get("role") != "admin":
                await store.defer(job, "ollama_pilot_admin_only", now() + timedelta(minutes=5))
                return
            pilot = ollama_pilot_admin.set(owner.get("role") == "admin")
            owner_token = ollama_owner.set(job["owner"])
        event("orchestra_stage", component="RESEARCH ORCHESTRATOR", operation_id=operation, project_id=job["project"],
              run_id=operation, agent=role, outcome="started", retry_count=job["retry_count"])
        saved = await app.state.studio_repository.find(job["owner"], job["project"])
        if not saved or saved["version"] != job["project_version"]:
            raise WritingProviderError("research_context_changed")
        if job.get("provider") and job["provider"] != studio_provider(app.state):
            raise WritingProviderError("research_provider_changed")
        retried = [row for row in job["artifacts"] if (row.get("data") or {}).get("retry")]
        target = next((row for row in saved["project"].get("sections", []) if row["id"] == step.get("section")), None)
        if step.get("retry") and (not target or target.get("body", "").strip() or len(retried) >= MAX_SECTION_RETRIES):
            # Only an empty section is redrafted; a filled one (or an exhausted retry allowance) costs no call.
            data = {"kind": "retry_skipped", "section": step.get("section"),
                    "reason": "section_has_text" if target and target.get("body", "").strip() else "retry_limit"}
        elif step.get("action") == "originality":
            if get_settings().orchestra_automatic_originality_revision_enabled:
                data = await revise_originality_passage(app, job, step, saved["project"], agents, store)
            else:
                data = {"kind": "originality_passage", "accepted": False, "reason": "automatic_revision_disabled",
                        "attempt": step.get("attempt"), "target": (step.get("passage") or {}).get("digest")}
            artifact_usage = agents.usage
        elif role == "figure":
            data = await run_in_threadpool(render_figure, job["request"]["figure"])
        elif role == "figure_plan":
            if not model_access(agents):
                raise WritingProviderError("transport_disabled")
            options = job["request"]["figure"]
            plan = await dispatch(store, job, agents, role, {
                "diagram": options["chart"] == "conceptual", "chart": options["chart"],
                "title": options["title"], "caption": options["caption"], "units": options["units"],
                "x": options["x"], "y": options["y"], "steps": options["concepts"],
                "constraints": "Keep the selected chart. Suggest a caption without claiming any data, results or trends.",
            })
            if plan["chart"] != options["chart"]:
                raise WritingProviderError("figure_chart_mismatch")
            data = {"kind": "figure_plan", "title": "Suggested figure caption", "text": plan["caption"]}
            artifact_usage = agents.usage
        elif role in {"results", "keywords", "search_methods", "author_methods"}:
            saved_project = (await app.state.studio_repository.find(job["owner"], job["project"]))["project"]
            papers = await owned_papers(app.state.paper_repository, job["owner"], source["references"])
            text, origin = deterministic_text(role, saved_project, papers, source["materials"])
            missing = [] if text else [{"results": "Author-provided measured results and analysis",
                                        "author_methods": "Your study design, data and procedures"}.get(role, "Not enough recorded detail")]
            written = await persist(app, job, lambda project: write_plain_section(
                project, step["section"], text, job["_id"], origin)) if progressive and text else {"status": "skipped"}
            data = {"kind": "author_results" if role == "results" else role, "section": step["section"], "text": text,
                    "missing": missing, "written": written, "origin": origin}
        elif role == "originality_check":
            data, extension = await originality_step(app, job, step)
        elif role == "originality_outline":
            data = await originality_outline(app, job, step)
        elif role == "publication_format":
            data = await publication_format_step(app, job, step)
        elif role == "originality_literature":
            papers = await check_source_versions(app, job)
            data = await originality_literature(app, job, step, papers)
        elif role == "preserve_verified":
            written = await persist(app, job, lambda project: preserve_verified(project, step["section"], job["_id"]))
            data = {"kind": "preserve_verified", "section": step["section"], **written}
        elif role == "claim_correction":
            data, artifact_usage = await claim_correction_step(app, job, step, agents, store)
        elif role == "originality_rewrite":
            data = await originality_rewrite_step(app, job, step, saved, agents, store)
            artifact_usage = agents.usage
        elif role == "polish":
            from .refine_runs import refine_step
            agents.transport = getattr(app.state, "refine_transport", None) or agents.transport
            async def progress(phase):
                await store.progress(job, phase)

            data, calls = await refine_step(app, job, step, saved, agents, store, progress)
            artifact_usage = combined_usage(calls)
        elif role == "correct_issue":
            await check_source_versions(app, job)
            saved_project = (await app.state.studio_repository.find(job["owner"], job["project"]))["project"]
            data, artifact_usage = await correct_issue(app, job, agents, store, saved_project, step["section"],
                                                       job["request"].get("excerpt") or "")
        elif role == "author_claims":
            papers = await check_source_versions(app, job)
            section = next((row for row in source["sections"] if row["id"] == step["section"]), None)
            saved_project = (await app.state.studio_repository.find(job["owner"], job["project"]))["project"]
            current = next((row for row in saved_project.get("sections", []) if row["id"] == step["section"]), None)
            sentences = unmapped_sentences(saved_project, current) if current else []
            mapped = 0
            if sentences:
                context = await run_in_threadpool(build_context, app.state.ingestion_service, job["owner"], source,
                                                  papers, section["title"], job["request"]["instructions"], per_paper=5)
                candidates = {sentence: rank_indexed_windows(context["evidence"], sentence, focus=section["title"], limit=3)
                              for sentence in sentences[:AUTHOR_CLAIM_LIMIT]}
                written = await persist(app, job, lambda project: map_author_claims(project, step["section"], candidates, job["_id"]))
                mapped = written["mapped"]
            data = {"kind": "author_claims", "section": step["section"], "sentences": len(sentences), "mapped": mapped}
        elif role == "references":
            if progressive:
                papers = await owned_papers(app.state.paper_repository, job["owner"], source["references"])
                written = await persist(app, job, lambda project: write_references(project, papers, job["_id"]))
                data = {"kind": "references", "section": step.get("section"), "written": written}
            else:
                data = {"kind": "references", "section": step.get("section"), "note": "Export builds references from cited, approved sources."}
        elif role == "final_verify":
            data, artifact_usage = await final_verification(app, job, agents, store)
        elif role == "purpose_review":
            saved_project = (await app.state.studio_repository.find(job["owner"], job["project"]))["project"]
            data, artifact_usage = await purpose_review(app, job, agents, store, saved_project)
        elif role == "manuscript_review":
            review = {row["id"]: {"title": row["title"], "excerpt": row["body"][:1500]} for row in source["sections"] if row["body"].strip()}
            response = await dispatch(store, job, agents, role, {"sections": review})
            if any(item["section_id"] not in review or item["excerpt"] not in review[item["section_id"]]["excerpt"]
                   for item in response["issues"]):
                raise WritingProviderError("invalid_manuscript_review_quote")
            data = {"kind": "manuscript_review", "issues": [{**item, "section_title": review[item["section_id"]]["title"]}
                                                            for item in response["issues"]]}
            artifact_usage = agents.usage
        elif role == "matrix":
            selected = step["paper"]
            papers = await check_source_versions(app, job)
            source_id = next(ref["id"] for ref in source["references"] if ref["paperId"] == selected)
            assisted = False
            found, failures = {}, 0
            if step.get("assisted") and getattr(agents.transport, "name", None) == "Ollama":
                candidates, failures = await run_in_threadpool(candidate_sentences, app.state.ingestion_service, job["owner"],
                                                               papers[selected])
                if candidates:
                    try:
                        response = await dispatch(store, job, agents, "matrix", {"passages": [
                            {"id": key, "text": row["quote"]} for key, row in candidates.items()]})
                        found = assisted_cells(candidates, [{"column": row["column"], "extract_id": row["passage_id"]}
                                                            for row in response["cells"]])
                        assisted = True
                        await _save_cache(agents)
                        artifact_usage = agents.usage
                    except WritingProviderError as exc:
                        agents.cache_write = None
                        artifact_usage = {**agents.usage, "error": exc.category}
                        if exc.category in {"research_context_changed", "run_cancelled"}:
                            raise
                else:
                    assisted = True  # Nothing extractable: no call is needed to say so.
            if not assisted:
                found, failures = await run_in_threadpool(extract_paper, app.state.ingestion_service, job["owner"], papers[selected])
                found = {field: cell for field, cell in found.items() if matrix_guard(field, cell["quote"], cell["section"])}
            design_extra = await run_in_threadpool(design_candidates, app.state.ingestion_service, job["owner"], papers[selected])
            cells = [{"column": field, "quote": cell["quote"], "source_id": source_id,
                      "title": (papers[selected].get("publication_identity") or {}).get("title") or papers[selected].get("filename"),
                      "page": cell["page"], "section": cell["section"], "evidence_id": cell["evidence_id"]}
                     for field, cell in found.items()]
            event("orchestra_context", component="LITERATURE MATRIX", operation_id=operation, agent=role,
                  field_count=len(cells), failed_source_count=failures, assisted=assisted,
                  dispatch_count=(artifact_usage or {}).get("dispatch_count") or 0)
            if progressive:
                def fill(project):
                    review = project.get("literatureReview") or {"columns": [], "notes": {}}
                    columns = {column["id"] for column in review.get("columns", [])}
                    review["columns"] = ([{"id": "design", "label": DESIGN_COLUMN}] if "design" not in columns else []) + \
                        review.get("columns", []) + [
                        {"id": field, "label": rule["label"]} for field, rule in MATRIX_FIELDS.items() if field not in columns]
                    if "locator" not in columns:
                        review["columns"].append({"id": "locator", "label": "Evidence locator"})
                    row = review.setdefault("notes", {}).setdefault(source_id, {})
                    generated = review.setdefault("generated", {}).setdefault(source_id, {})
                    for field in ["design", *MATRIX_FIELDS, "locator"]:
                        current = row.get(field) or ""
                        # Only empty cells and cells still holding CiteWise's own earlier value are replaced.
                        if current in EMPTY_VALUES or current == generated.get(field):
                            if field == "design":
                                value = design_summary({**found, **design_extra})
                            elif field == "locator":
                                value = "; ".join(dict.fromkeys(matrix_locator(c) for c in found.values() if matrix_locator(c))) or NOT_FOUND
                            else:
                                cell = found.get(field)
                                value = cell_summary(field, cell)
                            row[field] = generated[field] = value
                    if assisted:
                        review.setdefault("assisted", {})[source_id] = ASSISTED_VERSION
                    project["literatureReview"] = review
                await persist(app, job, fill)
            data = {"kind": "matrix", "title": "Literature matrix notes", "cells": cells}
        elif "draft_cursor" in step:
            draft = job["artifacts"][step["draft_cursor"]]["data"]
            cited = {alias for row in draft["claims"] for alias in row["passages"]}
            if cited:
                await check_source_versions(app, job)
                reviewed = await dispatch(store, job, agents, role, {"claims": draft["claims"],
                    "passages": [row for row in _passages({"evidence": draft["evidence"]}) if row["id"] in cited]})
                data = verified_artifact(draft, reviewed, guard_relevance=getattr(agents.transport, "name", None) in GUARDED_PROVIDERS or bool(agents.hosted))
                if job["request"]["task"] != "refine":
                    data = reviewable_draft(data)
            else:
                data = draft
                event("orchestra_verification_skipped", operation_id=operation, reason="no_cited_claims")
            artifact_usage = agents.usage
        else:
            if not model_access(agents):
                raise WritingProviderError("transport_disabled")
            papers = await check_source_versions(app, job)
            section = next((row for row in source["sections"] if row["id"] == step.get("section")), None)
            heading = section["title"] if section else role
            saved_project = (await app.state.studio_repository.find(job["owner"], job["project"]))["project"] if progressive else None
            purpose = step.get("purpose") or (section_role(heading) if section else None)
            own = {passage for claim in (saved_project or {}).get("claims", []) if claim.get("sectionId") == step.get("section")
                   for passage in (claim.get("passageIds") or [])}
            used = {passage for claim in (saved_project or {}).get("claims", []) for passage in (claim.get("passageIds") or [])}
            # Passages earlier sections of this job already drafted from (kept or not) rank below unused ones, so
            # unrelated sections are not written from the same evidence again. They stay available when nothing else is.
            for artifact in job["artifacts"]:
                data = artifact.get("data") or {}
                if artifact.get("role") in {"section", "literature"} and artifact.get("section") != step.get("section"):
                    aliases = {alias for claim in data.get("claims", []) for alias in claim.get("passages", [])}
                    used |= {row["id"] for row in data.get("evidence", []) if isinstance(row, dict) and row.get("alias") in aliases}
            if action in {"regenerate", "improve"}:
                used -= own  # The section's own evidence may be reused when it is rewritten.
            if step.get("retry"):
                # Avoid the passages the first draft of this section used: verification rejected what it wrote from them.
                used |= {row.get("id") for artifact in job["artifacts"] if artifact.get("section") == step.get("section")
                         for row in (artifact.get("data") or {}).get("evidence", []) if isinstance(row, dict)}
            passage_limit, sentence_target = LENGTHS.get(job["request"].get("length") or "concise", LENGTHS["concise"])
            context = await run_in_threadpool(build_context, app.state.ingestion_service, job["owner"], source,
                                                papers, heading, job["request"]["instructions"],
                                                per_paper=7 if getattr(agents.transport, "name", None) == "Ollama" else 3)
            if getattr(agents.transport, "name", None) == "Ollama":
                idea = source["idea"]
                context["evidence"] = rank_indexed_windows(context["evidence"], " ".join((
                    heading, PURPOSE.get(purpose, ""), idea["topic"], idea["researchQuestions"], idea["objectives"],
                    job["request"]["instructions"])), focus=heading, avoid=used, purpose=purpose,
                    limit=passage_limit * 2 if purpose in {"limitations", "gaps"} else passage_limit)
            elif getattr(agents.transport, "compact_context", False) is True:
                context["evidence"] = [{**item, "text": item["text"][:420]} for item in context["evidence"][:4]]
            event("orchestra_context", component="EVIDENCE RETRIEVAL", operation_id=operation, project_id=job["project"],
                  agent=role, passage_count=len(context["evidence"]), source_count=len(papers), cache_hit=context["cache_hit"],
                  retrieved_source_count=len({item["paper_id"] for item in context["evidence"]}),
                  failed_source_count=context["failed_sources"])
            if action == "improve" and own:
                # Improving the writing keeps the facts: the rewrite draws on the evidence the section already cites.
                kept = [row for row in context["evidence"] if row["id"] in own]
                context["evidence"] = kept or context["evidence"]
            if purpose in {"limitations", "gaps"}:
                # Offer passages that report limitations first, so the section is written from stated limitations.
                context["evidence"] = sorted(context["evidence"], key=lambda row: not LIMITATION_CUE.search(row.get("text", "")))[:passage_limit]
            if progressive and purpose == "comparative" and len({row.get("paper_id") for row in context["evidence"]}) < COMPARISON_SOURCES:
                # A comparison needs comparable evidence from at least two sources; one source is never "compared".
                written = await persist(app, job, lambda project: mark_section_insufficient(
                    project, step["section"], job["_id"], "Comparable evidence from at least two indexed sources"))
                data = {"kind": "draft", "section": step.get("section"), "text": "", "claims": [], "written": written,
                        "skipped": "single_source_comparison", "retry": bool(step.get("retry"))}
                artifact = {"role": role, "section": step.get("section"), "data": plain_artifact_data(data), "usage": {}}
                await store.finish_step(job, artifact, final_status="completed")
                return
            needs_evidence = role in {"literature", "section", "refine", "verify", "assist"} or (
                role == "outline" and getattr(agents.transport, "name", None) == "Ollama")
            if needs_evidence and not context["evidence"]:
                raise WritingProviderError("indexed_evidence_required")
            payload = {"idea": source["idea"], "materials": source["materials"], "passages": _passages(context),
                       "citation_bank": context["citation_bank"], "section": heading, "instructions": job["request"]["instructions"],
                       "outline": [row["title"] for row in source["sections"]], "draft": section["body"] if section else ""}
            prior_outline = next((row["data"] for row in job["artifacts"] if row["role"] == "outline"), None)
            if prior_outline:
                payload["agent_outline"] = [{"title": row["title"], "purpose": row["purpose"][:200]}
                                            for row in prior_outline["section_plan"]]
            if purpose in PURPOSE and role in {"section", "literature", "refine"}:
                payload.update(section_purpose=PURPOSE[purpose], paper_type=source["idea"].get("paperType") or "Review")
            if role in {"section", "literature"} and purpose not in SUMMARY_ROLES:
                payload["sentence_target"] = sentence_target
            if progressive and role in {"section", "literature"}:
                written = [row for row in saved_project["sections"] if row["id"] != step.get("section") and row["body"].strip()
                           and section_role(row["title"]) not in {"keywords", "references", "search_methods"}]
                payload["written_sections"] = [{"heading": row["title"], "summary": row["body"][:240]} for row in written][-5:]
                if purpose in {"abstract", "conclusion"}:
                    # The summary is written from the source passages behind verified statements. The body text
                    # itself is not sent: the local model copied it verbatim, and copies are rejected as duplicates.
                    payload["written_sections"] = [{"heading": row["title"]} for row in written][-8:]
                    payload["prior_sections"] = [row["title"] for row in written][:12]
                    verified = summary_evidence(saved_project)
                    if verified:
                        context["evidence"] = verified
                        payload["passages"] = _passages(context)
            elif role == "section":
                if getattr(agents.transport, "compact_context", False) is True:
                    section_titles = {row["id"]: row["title"] for row in source["sections"]}
                    payload["written_sections"] = [{"heading": section_titles.get(artifact["section"], ""),
                        "summary": artifact["data"]["text"][:180]}
                        for artifact in job["artifacts"] if artifact["role"] == "verify" and artifact.get("section")
                        and artifact["data"].get("text") and artifact["data"].get("claims")
                        and all(claim["status"] == "Supported" for claim in artifact["data"]["claims"])][-3:]
                if literature := next((job["artifacts"][index]["data"] for index, stage in enumerate(job["stages"][:job["cursor"]])
                    if "draft_cursor" in stage and job["stages"][stage["draft_cursor"]]["role"] == "literature"), None):
                    payload["verified_literature"] = "\n".join(claim["text"] for claim in literature["claims"]
                                                                  if claim["status"] == "Supported")[:1600]
                if heading.strip().casefold() in {"abstract", "conclusion", "conclusions"}:
                    payload["prior_sections"] = [r["body"][:350] for r in source["sections"] if r["body"]][:8]
                    payload["prior_sections"].extend([r["data"]["text"][:350] for r in job["artifacts"]
                        if r["role"] == "verify" and r.get("section") and all(c["status"] == "Supported" for c in r["data"]["claims"])][:8])
            if (progressive and role in {"section", "literature"} and purpose not in SUMMARY_ROLES and not action
                    and getattr(agents.transport, "name", None) == "Ollama"):
                # Evidence first: only the source statements that serve this section, a small paragraph plan, and a
                # ledger of what other sections already state. Verification still uses the full stored passages.
                idea = source["idea"]
                focus = " ".join((heading, PURPOSE.get(purpose, ""), idea.get("researchQuestions", ""), idea.get("objectives", "")))
                selected, findings = section_findings(context["evidence"], focus, purpose, saved_project, step["section"])
                if findings:
                    payload["passages"] = _passages({"evidence": selected})
                    payload["writing_plan"] = writing_plan(findings, selected, purpose)
                    payload["sentence_target"] = sentence_target_for(findings, payload.get("sentence_target"))
                    payload["already_discussed"] = ledger(saved_project, step["section"])
                    payload["written_sections"] = [{"heading": row["heading"]} for row in payload.get("written_sections", [])]
                    event("orchestra_section_evidence", operation_id=operation, project_id=job["project"], agent=role,
                          finding_count=len(findings), passage_count=len(selected), plan_points=len(payload["writing_plan"]),
                          ledger_items=len(payload["already_discussed"]))
            if progressive and role in {"section", "literature"}:
                annotate_passages(payload["passages"], context["evidence"], saved_project)
            if action:
                current = next((row for row in saved_project["sections"] if row["id"] == step["section"]), None)
                payload["instructions"] = (payload["instructions"] + " " + ACTION_INSTRUCTIONS[action]).strip()
                if action == "expand" and current:
                    # The section's existing text is context to extend, never to repeat.
                    payload["written_sections"] = [{"heading": current["title"], "summary": current["body"][:900]},
                                                   *payload.get("written_sections", [])][:6]
                    payload["sentence_target"] = "four to seven"
            if role == "outline":
                venue = job["request"]["venue"]
                payload["template"] = (TEMPLATES / venue / "template.tex").read_text()[:5000] if venue != "article" else ""
                venue_rules = (TEMPLATES / venue / "guidelines.md").read_text()[:2200] if venue != "article" else ""
                payload["guidelines"] = venue_rules + "\n" + source["materials"].get("guidelines", "")
                data = await dispatch(store, job, agents, role, payload)
                known = {item["id"] for item in payload["passages"]}
                if any(not set(row["evidence_ids"]) <= known for row in data["section_plan"]):
                    raise WritingProviderError("unknown_citation")
                data.update(kind="outline", evidence=context["evidence"])
            elif role == "verify":
                sentences = [text.strip()[:1100] for text in re.split(r"(?<=[.!?])\s+", section["body"]) if text.strip()][:12]
                draft = _validate_draft({"segments": [{"text": text, "evidence_ids": [row["id"] for row in payload["passages"][:3]],
                    "kind": "published_claim"} for text in sentences], "missing": []}, context["evidence"][:10], step.get("section"))
                cited = {alias for row in draft["claims"] for alias in row["passages"]}
                if cited:
                    reviewed = await dispatch(store, job, agents, role, {"claims": draft["claims"],
                        "passages": [row for row in _passages({"evidence": draft["evidence"]}) if row["id"] in cited]})
                    data = verified_artifact(draft, reviewed, guard_relevance=getattr(agents.transport, "name", None) in GUARDED_PROVIDERS or bool(agents.hosted))
                else:
                    data = draft
            else:
                output = await dispatch(store, job, agents, role, payload)
                data = _validate_draft(output, context["evidence"][:10], step.get("section"))
                if role == "assist":
                    data["kind"] = "assist"
                if progressive and role in {"section", "literature"}:
                    summary = purpose in SUMMARY_ROLES
                    review = is_review(source["idea"].get("paperType") or "Review")
                    if job["request"]["task"] == "manuscript" and job["request"].get("originality_check", True):
                        data["originality_flags"] = await run_in_threadpool(
                            draft_overlap, data, section["title"], saved["project"].get("originalityPolicy"))
                    def save(project):
                        if action in {"regenerate", "improve", "expand"}:
                            snapshot_section(project, step["section"], job["_id"])  # restorable previous version
                        if action in {"regenerate", "improve"}:
                            cleared = clear_generated_section(project, step["section"], allow_author=job["request"].get("replace", False))
                            if cleared != "cleared":
                                raise WritingProviderError(cleared)
                        return write_generated_section(
                            project, step["section"], frame_summary(project, data, purpose, review) if summary else data,
                            job["_id"], summary=summary, purpose=purpose, append=action == "expand")
                    data["written"] = await persist(app, job, save)
                    data["retry"] = bool(step.get("retry"))
            artifact_usage = agents.usage
        if role == "verify":
            claims = data.get("claims", [])
            event("orchestra_claim_validation", component="CLAIM VERIFICATION", operation_id=operation, agent=role,
                  claim_count=len(claims), supported_count=sum(row["status"] == "Supported" for row in claims),
                  withheld_count=len(data.get("withheld", [])), outcome=data.get("verification"),
                  duration_ms=round((monotonic() - began) * 1000, 2))
        if role == "final_verify" and step.get("originality_attempt"):
            event("EVIDENCE_RECHECK_COMPLETED", project_id=job["project"], run_id=operation, attempt=step["originality_attempt"])
        artifact = {"role": role, "section": step.get("section"), "data": plain_artifact_data(data), "usage": artifact_usage}
        if await store.finish_step(job, artifact, final_status="completed" if progressive else "awaiting_review", extend=extension):
            event("orchestra_artifact_save", component="ARTIFACT SAVE", operation_id=operation, project_id=job["project"],
                  agent=role, outcome="complete", duration_ms=round((monotonic() - began) * 1000, 2))
            if agents.cache_write:
                try:
                    await agents.cache.save(*agents.cache_write)
                except Exception:
                    event("orchestra_cache", operation_id=operation, agent=role, outcome="failed", reason="cache_unavailable")
    except GeminiAdmissionError as exc:
        if exc.category == "provider_budget_exhausted":
            await store.fail(job, exc.category, exc.retry_at)
        elif exc.retry_at:
            await store.defer(job, exc.category, exc.retry_at)
        else:
            await store.fail(job, exc.category)
        event("orchestra_admission", operation_id=operation, agent=role, outcome="blocked", reason=exc.category)
    except WritingProviderError as exc:
        if (agents.budget or agents.hosted) and exc.category in RETRY_LATER:
            # A worker restart repeats the same hosted operation id (the ledger refuses a second charge); a deferred
            # or author-approved retry increments retry_count and so is a new, separately admitted operation.
            await store.defer(job, exc.category, provider_retry_at(agents, job), provider_retry=True)
        elif (job["request"]["task"] == "refine_text" and exc.category in {"ollama_unreachable", "ollama_capacity", "ollama_preflight_required"}
              and agents.usage.get("dispatch_count", 0) == 0):
            settings = get_settings()
            await store.defer(job, exc.category, now() + timedelta(seconds=settings.studio_refine_connection_retry_seconds),
                              provider_retry=True, retry_limit=settings.studio_refine_connection_retries)
        elif getattr(agents.transport, "name", None) == "Ollama" and exc.category in {
            "ollama_queue_timeout", "ollama_empty_output",
        }:
            await store.defer(job, exc.category, now() + timedelta(seconds=2), provider_retry=True)
        elif (getattr(agents.transport, "admission", None) is not None
              and exc.category in {"ollama_capacity", "ollama_unreachable"}
              and agents.usage.get("dispatch_count") == 0):
            await store.defer(job, exc.category, now() + timedelta(seconds=60))
        elif exc.category != "run_cancelled":
            await store.fail(job, exc.category)
        event("orchestra_stage", component="RESEARCH ORCHESTRATOR", operation_id=operation,
              project_id=job["project"], agent=role, outcome="failed", reason=exc.category,
              duration_ms=round((monotonic() - began) * 1000, 2))
    except Exception as exc:
        await store.fail(job, "stage_unavailable")
        # Where it failed, for developers: the exception type and the innermost CiteWise frame. Never text or prompts.
        import traceback
        frames = [frame for frame in traceback.extract_tb(exc.__traceback__) if "/app/" in frame.filename]
        where = f"{frames[-1].filename.rsplit('/app/', 1)[-1]}:{frames[-1].lineno}" if frames else None
        event("orchestra_stage", component="RESEARCH ORCHESTRATOR", operation_id=operation,
              project_id=job["project"], agent=role, outcome="failed", reason="stage_unavailable",
              error_type=type(exc).__name__, error_location=where, duration_ms=round((monotonic() - began) * 1000, 2))
    finally:
        if owner_token is not None:
            ollama_owner.reset(owner_token)
        if pilot is not None:
            ollama_pilot_admin.reset(pilot)
        request_id.reset(correlation)


PURPOSE_REVIEW_CHARS = 700
PURPOSE_GROUP_SECTIONS = 4
PURPOSE_GROUP_CHARS = 2600
SKIP_PURPOSE = {"keywords", "references", "search_methods", "results"}
# Suggestions are worded here from the finding's action, so the model returns no free text.
PURPOSE_ACTIONS = {
    "rewrite_for_purpose": "Rewrite this so it serves the section's purpose, or move it to the section it belongs to.",
    "remove_repetition": "This repeats a point made in another section; keep it in one place.",
    "state_as_association": "The evidence describes an association; state it without claiming a cause.",
    "state_as_hypothesis": "The source states this as an aim or hypothesis, not a finding; say so.",
    "label_as_simulated": "This comes from a simulation or projection; label it as such.",
    "check_attribution": "Check that this is attributed to the study that reported it.",
    "align_with_body": "The body of the manuscript does not state this; align it with the body or remove it.",
}


PURPOSE_KIND_ACTIONS = {"off_purpose": "rewrite_for_purpose", "repetition": "remove_repetition",
                        "unsupported_causality": "state_as_association", "hypothesis_as_finding": "state_as_hypothesis",
                        "simulated_as_observed": "label_as_simulated", "misattribution": "check_attribution",
                        "summary_mismatch": "align_with_body"}


def purpose_review_payload(project):
    """Compact per-section input: heading, purpose and the opening of the text (never the whole manuscript)."""
    rows = [row for row in project.get("sections", []) if row.get("body", "").strip()
            and section_role(row["title"]) not in SKIP_PURPOSE]
    aliases = {f"s{index}": row for index, row in enumerate(rows, 1)}
    return aliases, {"sections": {alias: {"heading": row["title"],
                                          "purpose": PURPOSE.get(section_role(row["title"]), PURPOSE["theme"])[:220],
                                          "text": row["body"][:PURPOSE_REVIEW_CHARS]} for alias, row in aliases.items()}}


def purpose_review_groups(aliases, payload):
    """Bounded groups of neighbouring sections. The abstract and conclusion are reviewed together with the first
    sentence of every body section, which is what they must agree with."""
    summary = [alias for alias, row in aliases.items() if section_role(row["title"]) in SUMMARY_ROLES]
    body = [alias for alias in aliases if alias not in summary]
    groups, current, size = [], [], 0
    for alias in body:
        length = len(payload["sections"][alias]["text"])
        if current and (len(current) >= PURPOSE_GROUP_SECTIONS or size + length > PURPOSE_GROUP_CHARS):
            groups.append(current)
            current, size = [], 0
        current.append(alias)
        size += length
    if current:
        groups.append(current)
    if summary:
        groups.append(summary)
    points = [re.split(r"(?<=[.!?])\s", payload["sections"][alias]["text"], maxsplit=1)[0][:160] for alias in body]
    return [{"group": index, "sections": {alias: payload["sections"][alias] for alias in group},
             **({"body_points": points} if group is summary or set(group) <= set(summary) else {})}
            for index, group in enumerate(groups, 1)]


def accepted_purpose_issues(aliases, payload, response):
    """Keep issues whose excerpt is really in that section's supplied text; drop anything else silently."""
    issues, seen = [], set()
    for item in response.get("issues", []):
        row = aliases.get(item["section_id"])
        excerpt = " ".join(item["excerpt"].split())
        if len(excerpt) > 300:
            excerpt = re.split(r"(?<=[.!?])\s+", excerpt, maxsplit=1)[0]  # a quoted paragraph: point at its first sentence
        text = " ".join(payload["sections"].get(item["section_id"], {}).get("text", "").split())
        if not row or len(excerpt) < 12 or excerpt not in text or (row["id"], excerpt) in seen:
            continue
        seen.add((row["id"], excerpt))
        # The suggestion follows the issue's kind; the model's action is used only when it agrees with the kind
        # (measured: "simulated as observed" was paired with the repetition advice).
        expected = PURPOSE_KIND_ACTIONS.get(item["kind"])
        action = item.get("action") if item.get("action") in {expected, None} else expected
        suggestion = item.get("suggestion") or PURPOSE_ACTIONS.get(action or expected, "")
        issues.append({"sectionId": row["id"], "kind": item["kind"], "excerpt": excerpt, "suggestion": " ".join(suggestion.split())})
    return issues


async def purpose_review(app, job, agents, store, project):
    """Advisory review of each section against its purpose, in bounded groups. A group that fails (timeout,
    truncated or invalid output, no budget left) is recorded as not reviewed; it is never shown as reviewed."""
    aliases, payload = purpose_review_payload(project)
    if len(aliases) < 2:
        return {"kind": "purpose_review", "skipped": "too_few_sections", "issues": []}, {}
    issues, reviewed, failed, usage, proposed = [], [], [], [], 0
    for group in purpose_review_groups(aliases, payload):
        members = list(group["sections"])
        try:
            response = await dispatch(store, job, agents, "purpose_review", group)
        except WritingProviderError as exc:
            if exc.category in {"research_context_changed", "run_cancelled"}:
                raise
            usage.append({**agents.usage, "stage": "purpose_review", "error": exc.category})
            failed.append({"sections": [aliases[alias]["id"] for alias in members], "reason": exc.category})
            if exc.category in {"budget_exhausted", "provider_accounting_unavailable", "ollama_unreachable"}:
                rest = [aliases[alias]["id"] for later in purpose_review_groups(aliases, payload)[group["group"]:]
                        for alias in later["sections"]]
                if rest:
                    failed.append({"sections": rest, "reason": exc.category})
                break
            continue
        usage.append({**agents.usage, "stage": "purpose_review"})
        proposed += len(response.get("issues", []))
        # CiteWise's own framing sentences (deterministic, no factual claim) are not reviewed as manuscript text.
        framing = {" ".join(claim["text"].split()) for claim in project.get("claims", []) if claim.get("status") == "Framing" and claim.get("text")}
        issues += [issue for issue in accepted_purpose_issues({alias: aliases[alias] for alias in members}, group, response)
                   if not any(issue["excerpt"] in text or text in issue["excerpt"] for text in framing)]
        reviewed += [aliases[alias]["id"] for alias in members]
    status = "failed" if not reviewed else "partial" if failed else "complete"

    def save(project):
        project["review"] = {"runId": job["_id"], "status": status, "issues": issues, "sections": reviewed,
                             "failedSections": [section for row in failed for section in row["sections"]]}
        return len(issues)
    await persist(app, job, save)
    event("orchestra_purpose_review", operation_id=job["_id"], section_count=len(aliases), status=status,
          group_count=len(usage), failed_group_count=len(failed), proposed_count=proposed, accepted_count=len(issues))
    totals = {"total_dispatch_count": sum(row.get("dispatch_count") or 0 for row in usage),
              "total_input_tokens": sum(row.get("input_tokens") or 0 for row in usage),
              "total_output_tokens": sum(row.get("output_tokens") or 0 for row in usage)}
    return ({"kind": "purpose_review", "status": status, "issues": issues, "proposed": proposed, "failed": failed},
            {"batches": usage, **totals})


def flagged_claims(project, section_id, excerpt):
    """Generated claims still in the section whose sentence overlaps the flagged excerpt."""
    excerpt = " ".join(excerpt.split())
    section = next((row for row in project.get("sections", []) if row["id"] == section_id), None)
    if not section or len(excerpt) < 12:
        return [], []
    body = " ".join(section.get("body", "").split())
    matches = [claim for claim in project.get("claims", []) if claim.get("sectionId") == section_id and claim.get("text")
               and claim["text"] in body and claim.get("passageId") and (excerpt in claim["text"] or claim["text"] in excerpt)]
    return [claim for claim in matches if claim.get("origin") == GENERATED], [claim for claim in matches if claim.get("origin") != GENERATED]


async def correct_issue(app, job, agents, store, project, section_id, excerpt):
    generated, authored = flagged_claims(project, section_id, excerpt)
    if not generated:
        # Author-written or unmapped text is never rewritten automatically.
        return {"kind": "correct_issue", "status": "author_text_not_rewritten" if authored else "no_generated_statement",
                "revised": 0}, {}
    ollama = getattr(agents.transport, "name", None) == "Ollama"
    revised, usage = await revise_claims(job, agents, store, generated[:REVISE_BATCH_CLAIMS], ollama)

    def save(project):
        snapshot_section(project, section_id, job["_id"])  # a correction rewrites manuscript text: keep it undoable
        apply_verification(project, revised, job["_id"])
        if revised and project.get("review"):
            project["review"]["issues"] = [issue for issue in project["review"].get("issues", [])
                                           if not (issue.get("sectionId") == section_id and issue.get("excerpt") == " ".join(excerpt.split()))]
        return len(revised)
    count = await persist(app, job, save) if revised else 0
    totals = {"total_dispatch_count": sum(row.get("dispatch_count") or 0 for row in usage),
              "total_input_tokens": sum(row.get("input_tokens") or 0 for row in usage),
              "total_output_tokens": sum(row.get("output_tokens") or 0 for row in usage)}
    # An unaccepted revision leaves the sentence and its issue in place for the author to decide.
    return {"kind": "correct_issue", "status": "revised" if count else "no_supported_revision", "revised": count,
            "attempted": len(generated[:REVISE_BATCH_CLAIMS])}, {"batches": usage, **totals}


def _attribution(text, source, locator):
    return {"source": source, "locator": locator, "methods": sorted(revision_terms(text)),
            "numbers": sorted(revision_numbers(text))}


async def claim_correction_step(app, job, step, agents, store):
    """Propose a factual correction for one claim from passages of its own approved source; never applies it.

    The proposal passes the existing revise/verify pair and the deterministic evidence rules first. Missing evidence ends
    in abstention without a model call, and an attempt that ended without a change is not repeated for the same claim
    wording and evidence.
    """
    record = await app.state.studio_repository.find(job["owner"], job["project"])
    project = record["project"]
    claim = next((row for row in project.get("claims", []) if row["id"] == step["claim"]
                  and row.get("sectionId") == step["section"]), None)
    section = next((row for row in project.get("sections", []) if row["id"] == step["section"]), None)
    base = {"kind": "claim_correction", "section": step["section"], "claim_id": step["claim"]}
    if not claim or not section or section.get("body", "").count(claim["text"]) != 1:
        return {**base, "status": "claim_changed"}, {}
    if not revision_eligible(claim):
        # Author-written or unverified statements are edited by the author, not rewritten here.
        return {**base, "status": "not_eligible"}, {}
    references = {row["id"]: row["paperId"] for row in job["snapshot"]["references"]}
    if claim["sourceId"] not in references:
        return {**base, "status": "source_not_approved"}, {}
    key = correction_key(claim, job["source_versions"])
    base.update(key=key, before=claim["text"], claim_hash=current_hash(claim))
    if previous := previous_attempt(project, key):
        return {**base, "status": "already_attempted", "previous": previous["status"]}, {}
    papers = await check_source_versions(app, job)
    profiles = source_profiles(project)
    prepared, checks = await run_in_threadpool(prepare_revision_evidence, app.state.ingestion_service, job["owner"],
                                                job["snapshot"], papers, [claim], profiles)
    check = checks[0]
    base["evidence_check"] = {"rules": check.get("rules", []), "retrieval": check.get("retrieval"),
                              "review_passages": check.get("review_passages", [])}

    def close(status, **details):
        def save(saved):
            audit(saved, {"key": key, "runId": job["_id"], "status": status, "sectionId": step["section"],
                          "claimId": claim["id"], "before": claim["text"], "after": None, **details})
        return save

    if prepared:
        return {**base, "status": "evidence_supports_claim"}, {}
    paper_id = references[claim["sourceId"]]
    paper = papers.get(paper_id) or {}
    metadata = paper.get("publication_identity") or {}
    passages = [{"id": row["passage_id"], "text": row["quote"], "sourceId": row["source_id"], "locator": row["locator"],
                 "sourceFormat": "pdf" if str(row["locator"]).isdecimal() else "xml", "version": version(paper),
                 "identity": metadata.get("status"), "title": metadata.get("title") or ""}
                for row in check.get("review_passages") or [] if row["source_id"] == claim["sourceId"]]
    if not passages:
        await persist(app, job, close("insufficient_evidence"))
        return {**base, "status": "insufficient_evidence"}, {}
    ollama = getattr(agents.transport, "name", None) == "Ollama"
    rejected = []
    revised, usage = await revise_claims(job, agents, store, [{**claim, "evidencePassages": passages}], ollama, max_calls=2,
                                         rejected=rejected, purpose="correction")
    totals = {"batches": usage, "total_dispatch_count": sum(row.get("dispatch_count") or 0 for row in usage),
              "total_input_tokens": sum(row.get("input_tokens") or 0 for row in usage),
              "total_output_tokens": sum(row.get("output_tokens") or 0 for row in usage)}
    outcome = revised.get(claim["id"])
    passage = next((row for row in passages if outcome and row["id"] == outcome.get("passageId")), None)
    gaps = evidence_gaps(outcome["revisedText"], passage["text"], profiles.get(claim["sourceId"], ("", ""))) if passage else []
    if not outcome or not passage or gaps:
        if gaps:
            rejected.append({"text": outcome["revisedText"], "status": "Supported", "reason": "deterministic_evidence_rules"})
        await persist(app, job, close("no_supported_proposal", rules=gaps, rejectedProposals=rejected))
        return {**base, "status": "no_supported_proposal", "rules": gaps, "rejected_proposals": rejected}, totals
    outcome = {**outcome, "reason": "author_correction_proposal", "replacementPassage": passage}
    candidate = deepcopy(project)
    apply_verification(candidate, {claim["id"]: outcome}, job["_id"])
    after = next((row for row in candidate["claims"] if row["id"] == claim["id"]), None)
    if not after or after["text"] != outcome["revisedText"] or after["status"] != "Supported":
        await persist(app, job, close("no_supported_proposal", rules=["revision_duplicates_text"]))
        return {**base, "status": "no_supported_proposal", "rules": ["revision_duplicates_text"]}, totals
    section_after = next(row for row in candidate["sections"] if row["id"] == section["id"])["body"]
    title = metadata.get("title") or ""
    overlap = None
    if getattr(app.state, "originality_reports", None):
        baseline = await originality_check(app.state, job["owner"], job["project"], record, save_report=False)
        updated = await originality_check(app.state, job["owner"], job["project"], {"project": candidate, "version": record["version"]},
                                          save_report=False, force=True, trigger="correction_proposal", run_id=job["_id"])
        overlap = {"similarity_before": baseline["metrics"].get("adjusted_similarity"),
                   "similarity_after": updated["metrics"].get("adjusted_similarity"),
                   "open_issues_before": baseline["summary"]["open_issues"], "open_issues_after": updated["summary"]["open_issues"]}
    return {**base, "status": "proposed", "after": after["text"], "section_before": section["body"],
            "section_after": section_after, "outcome": outcome,
            "citations": [{"source_id": claim["sourceId"], "passage_id": passage["id"], "title": title,
                           "locator": passage["locator"], "quote": outcome.get("quote") or passage["text"]}],
            "verification": {"status": outcome["status"], "quote": outcome.get("quote"), "deterministic_rules": gaps},
            # Scientific attribution and textual overlap are reported separately; one never stands in for the other.
            "attribution": {"before": _attribution(claim["text"], title, claim.get("locator")),
                            "after": _attribution(after["text"], title, passage["locator"])},
            "overlap": overlap}, totals


def summary_evidence(project, limit=8):
    """Evidence for the abstract and conclusion: passages behind statements that already passed verification."""
    sections = {row["id"]: row for row in project.get("sections", [])
                if section_role(row["title"]) not in SUMMARY_ROLES}
    by_section = {}
    for claim in project.get("claims", []):
        section = sections.get(claim.get("sectionId"))
        if (not section or claim.get("status") != "Supported" or not claim.get("passageId")
                or not claim.get("passage") or not claim.get("text")
                or claim["text"] not in section.get("body", "")):
            continue
        by_section.setdefault(section["id"], []).append(claim)
    groups = sorted(by_section.values(), key=lambda claims:
                    section_role(sections[claims[0]["sectionId"]]["title"]) not in {"discussion", "comparative", "limitations"})
    ordered = (claims[index] for index in range(max(map(len, groups), default=0))
               for claims in groups if index < len(claims))
    rows, seen = [], set()
    for claim in ordered:
        if claim["passageId"] in seen:
            continue
        seen.add(claim["passageId"])
        locator = claim.get("locator") or ""
        rows.append({"alias": f"p{len(rows) + 1}", "id": claim["passageId"], "source_id": claim.get("sourceId"),
                     "paper_id": claim["passageId"].split(":", 1)[0], "identity": claim.get("identity") or "",
                     "title": "", "page": int(locator) if locator.isdigit() else None,
                     "section": None if locator.isdigit() else locator or None,
                     "source_format": claim.get("sourceFormat") or "pdf", "version": claim.get("evidenceVersion"),
                     # Only source text: the writer summarizes the evidence instead of copying body sentences,
                     # and verification later reads ``passage``, never a generated sentence.
                     "text": (claim.get("passage") or "")[:850],
                     "passage": claim.get("passage") or ""})
        if len(rows) == limit:
            break
    return rows


def pack_batches(claims, max_claims=VERIFY_BATCH_CLAIMS, max_chars=VERIFY_BATCH_CHARS):
    """Group claims into bounded verification batches.

    A batch's size is what its prompt actually carries: each claim's text plus every distinct cited passage
    once (``_evidence_batch`` aliases a shared passage a single time). Claims keep manuscript order.
    """
    groups, batch, seen, size = [], [], set(), 0
    for claim in claims:
        rows = claim_passages(claim)
        weight = len(claim["text"]) + sum(len(row["text"][:850]) for row in rows if row["id"] not in seen)
        if batch and (len(batch) >= max_claims or size + weight > max_chars):
            groups.append(batch)
            batch, seen, size = [], set(), 0
            weight = len(claim["text"]) + sum(len(row["text"][:850]) for row in rows)
        batch.append(claim)
        seen.update(row["id"] for row in rows)
        size += weight
    if batch:
        groups.append(batch)
    return groups


def _evidence_batch(claims):
    """Alias every cited source passage of a batch once. Returns (aliases, evidence rows, claim alias lists)."""
    aliases, evidence, cited = {}, [], {}
    for claim in claims:
        ids = []
        for row in claim_passages(claim):
            if row["id"] not in aliases:
                aliases[row["id"]] = f"e{len(aliases) + 1}"
                evidence.append({"alias": aliases[row["id"]], "id": row["id"], "text": row["text"][:850],
                                 "source_id": row.get("sourceId")})
            ids.append(aliases[row["id"]])
        cited[claim["id"]] = list(dict.fromkeys(ids))
    return aliases, evidence, cited


def _outcome(row, evidence):
    by_alias = {item["alias"]: item["id"] for item in evidence}
    support = (row.get("support") or [{}])[0]
    return {"status": row["status"], "reason": row.get("reason"), "quote": support.get("quote"),
            "passageId": by_alias.get(support.get("alias"))}


async def recover_claim_evidence(app, job, agents, store, claims, outcomes, allowance):
    """Try one independently checked batch of alternative evidence before editing claims."""
    candidates = [claim for claim in claims
                  if claim.get("origin") == GENERATED and outcomes.get(claim["id"], {}).get("status") == "Unsupported"][:4]
    if not candidates or allowance < 1 or not hasattr(app.state, "ingestion_service"):
        return {}, []
    papers = await check_source_versions(app, job)
    group, alternatives = [], {}
    for claim in candidates:
        original = claim_passages(claim)
        # Preserve study attribution. Look for a better passage in the same approved papers.
        source_ids = {row.get("sourceId") for row in original}
        if len(source_ids) != 1:
            continue
        cited_papers = {ref["paperId"] for ref in job["snapshot"]["references"] if ref["id"] in source_ids}
        pool = {key: paper for key, paper in papers.items() if key in cited_papers}
        if not pool:
            continue
        context = await run_in_threadpool(build_context, app.state.ingestion_service, job["owner"],
                                          job["snapshot"], pool, claim["text"], "", per_paper=4)
        old_ids = {row["id"] for row in original}
        rows = rank_indexed_windows([row for row in context["evidence"] if row["id"] not in old_ids],
                                    claim["text"], limit=2)
        found = [{"id": row["id"], "text": row["text"], "sourceId": row["source_id"],
                  "locator": str(row["page"] or row["section"]), "version": row["version"],
                  "sourceFormat": row["source_format"], "identity": row["identity"]}
                 for row in rows if has_proposition_overlap(claim["text"], [row["text"]])]
        if found:
            alternatives[claim["id"]] = found
            group.append({**claim, "evidencePassages": found})
    if not group:
        return {}, []
    _, evidence, cited = _evidence_batch(group)
    checks = [{"claim_id": f"k{index}", "text": claim["text"], "passages": cited[claim["id"]],
               "status": "Not checked", "support": []} for index, claim in enumerate(group, 1)]
    real_ids = {row["claim_id"]: claim["id"] for row, claim in zip(checks, group)}
    try:
        reviewed = await dispatch(store, job, agents, "verify", {
            "claims": [{key: row[key] for key in ("claim_id", "text", "passages")} for row in checks],
            "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence]})
        checked = verified_artifact({"claims": checks, "evidence": evidence}, reviewed,
                                    guard_relevance=True, tolerant=True, profiles=source_profiles(job=job))
        await _save_cache(agents)
    except WritingProviderError as exc:
        agents.cache_write = None
        if exc.category in {"research_context_changed", "run_cancelled", "provider_accounting_unavailable",
                            "ollama_unreachable"}:
            raise
        return {}, [{**agents.usage, "stage": "evidence_remap", "error": exc.category}]
    recovered = {}
    for row in checked["claims"]:
        if row["status"] == "Supported" and row["support"]:
            claim_id = real_ids[row["claim_id"]]
            outcome = _outcome(row, evidence)
            match = next(item for item in alternatives[claim_id] if item["id"] == outcome["passageId"])
            recovered[claim_id] = {**outcome, "reason": "evidence_mapping_corrected", "replacementPassage": match}
    return recovered, [{**agents.usage, "stage": "evidence_remap"}]


async def _save_cache(agents):
    if agents.cache and agents.cache_write:
        try:
            await agents.cache.save(*agents.cache_write)
        except Exception:
            pass
    agents.cache_write = None


async def revision_allowance(store, job):
    """Model calls revision may use without starving later stages (summary sections and their check)."""
    later = job.get("stages", [])[job.get("cursor", 0) + 1:]
    reserve = sum(2 if stage["role"] == "final_verify" else 1 for stage in later if stage["role"] not in NO_MODEL)
    current = job.get("dispatches", 0)
    finder = getattr(store, "find", None)
    if finder:
        try:
            current = ((await finder(job["owner"], job["project"], job["_id"])) or {}).get("dispatches", current)
        except Exception:
            pass
    return max(0, job["request_limit"] - current - reserve)


async def revise_claims(job, agents, store, claims, ollama, max_calls=None, rejected=None, purpose=None):
    """One bounded revision attempt for unsupported generated claims, re-verified against the same passages.

    A revision is accepted only when the verifier and the deterministic checks find it Supported by a
    quotation from the claim's own source passages. Nothing outside those passages can enter the text.
    """
    revised, usage, spent = {}, [], 0
    for start in range(0, len(claims), REVISE_BATCH_CLAIMS):
        if max_calls is not None and spent + 2 > max_calls:
            usage.append({"stage": "revise", "skipped": "revision_budget_reserved", "claims": len(claims) - start})
            break
        spent += 2
        group = claims[start:start + REVISE_BATCH_CLAIMS]
        _, evidence, cited = _evidence_batch(group)
        alias_of = {claim["id"]: f"k{index}" for index, claim in enumerate(group, 1)}
        real_id = {alias: claim_id for claim_id, alias in alias_of.items()}
        try:
            proposal = await dispatch(store, job, agents, "revise", {
                "claims": [{"claim_id": alias_of[claim["id"]], "text": claim["text"], "passages": cited[claim["id"]]} for claim in group],
                "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence], **({"purpose": purpose} if purpose else {})})
            await _save_cache(agents)
            usage.append({**agents.usage, "stage": "revise"})
            by_id = {claim["id"]: claim for claim in group}
            candidates = []
            for row in proposal["revisions"]:
                claim = by_id.get(real_id.get(row["claim_id"]))
                text, problem = clean_generated_sentence(row.get("text") or "")
                if problem or (purpose == "correction" and META_STATEMENT.search(text)):
                    # A revision may not adopt a source's first-person voice, or describe the claim or its evidence.
                    if rejected is not None and text:
                        rejected.append({"text": text, "status": "Not checked", "reason": problem or "meta_statement"})
                    continue
                ids = [alias for alias in row.get("evidence_ids") or [] if claim and alias in cited[claim["id"]]]
                reason = ("unknown_claim" if not claim else "no_text" if not text.strip() else "no_evidence_ids" if not ids
                          else "incomplete_sentence" if not complete_sentence(text) else "too_long" if len(text) > 600
                          else "unchanged" if text.casefold() == claim["text"].casefold()
                          else "duplicate" if any(item["claim_id"] == alias_of[claim["id"]] for item in candidates) else None)
                if reason:
                    if rejected is not None:
                        rejected.append({"text": text, "status": "Not checked", "reason": reason})
                    continue
                candidates.append({"claim_id": alias_of[claim["id"]], "text": text, "passages": ids, "status": "Not checked", "support": []})
            if not candidates:
                continue
            reviewed = await dispatch(store, job, agents, "verify", {
                "claims": [{"claim_id": row["claim_id"], "text": row["text"], "passages": row["passages"]} for row in candidates],
                "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence]})
            usage.append({**agents.usage, "stage": "revise_verify"})
            checked = verified_artifact({"evidence": evidence, "claims": candidates}, reviewed, guard_relevance=ollama,
                                        tolerant=True, profiles=source_profiles(job=job))
            await _save_cache(agents)
        except WritingProviderError as exc:
            agents.cache_write = None
            usage.append({**agents.usage, "error": exc.category})
            if exc.category in {"research_context_changed", "run_cancelled", "ollama_unreachable"}:
                raise
            break  # Budget, timeout or invalid output: fall back to removing the claims.
        for row in checked["claims"]:
            if row["status"] == "Supported" and row.get("support"):
                revised[real_id[row["claim_id"]]] = {**_outcome(row, evidence), "revisedText": row["text"],
                                            "reason": "revised_from_evidence"}
            elif rejected is not None:
                # Diagnostics only: the unaccepted wording never reaches the manuscript.
                rejected.append({"text": row["text"], "status": row["status"], "reason": row.get("reason")})
    return revised, usage


async def final_verification(app, job, agents, store):
    """Verify all pending generated claims in bounded batches, revise unsupported ones once, then apply."""
    saved = await app.state.studio_repository.find(job["owner"], job["project"])
    if not saved or saved["version"] != job["project_version"]:
        raise WritingProviderError("research_context_changed")
    whole_claims = pending_claims(saved["project"])
    # Clause-level entailment: a statement that makes several assertions is checked one assertion at a time and the
    # verdicts are merged afterwards, so a supported first clause cannot carry an unsupported second one.
    claims, parts_of = [], {}
    for claim in whole_claims:
        parts = assertion_parts(claim["text"])
        if len(parts) == 1:
            claims.append(claim)
            continue
        parts_of[claim["id"]] = [f"{claim['id']}::{index}" for index in range(len(parts))]
        claims += [{**claim, "id": f"{claim['id']}::{index}", "text": text, **({"clauseContext": context} if context else {})}
                   for index, (text, context) in enumerate(parts)]
    profiles = source_profiles(saved["project"])
    ollama = getattr(agents.transport, "name", None) == "Ollama"
    outcomes, usage, failed = {}, [], 0
    checkable, semantic = claims, 0
    if ollama:
        # The local verifier may only quote a candidate extract that shares proposition terms with the claim.
        # A claim without one cannot be supported, so it is decided deterministically, without a model call.
        # Embedding similarity is not used to admit claims: it may only rank evidence, never establish support.
        checkable = []
        for claim in claims:
            _, evidence, cited = _evidence_batch([claim])
            extracts = _numbered_extracts([{"id": row["alias"], "text": row["text"]} for row in evidence], 480, incomplete=True)
            if candidate_extracts({"text": claim["text"], "passages": cited[claim["id"]]}, extracts):
                checkable.append(claim)
                continue
            # No extract shares the statement's subject or outcome words. A semantically close extract alone is not
            # sent for confirmation any more: measured, the model then accepted mostly unsupported paraphrases.
            outcomes[claim["id"]] = {"status": "Unsupported", "reason": "no_overlapping_extract",
                                     "quote": None, "passageId": None}
        semantic = sum(1 for claim in checkable if claim.get("semanticQuotes"))
    groups = pack_batches(checkable)
    batch_count = len(groups)
    deterministic = len(outcomes)
    retried, requeued = set(), set()
    while groups:
        group = groups.pop(0)
        _, evidence, cited = _evidence_batch(group)
        # Short claim aliases keep prompts and structured output small; they map back after the check.
        alias_of = {claim["id"]: f"k{index}" for index, claim in enumerate(group, 1)}
        pseudo = {"evidence": evidence, "claims": [{"claim_id": alias_of[claim["id"]], "text": claim["text"], "status": "Not checked",
                                                    "passages": cited[claim["id"]], "support": [],
                                                    **({"context": claim["clauseContext"]} if claim.get("clauseContext") else {}),
                                                    **({"semantic_quotes": claim["semanticQuotes"]} if claim.get("semanticQuotes") else {})}
                                                   for claim in group]}
        try:
            reviewed = await dispatch(store, job, agents, "verify", {
                "claims": [{"claim_id": row["claim_id"], "text": row["text"], "passages": row["passages"],
                            **({"context": row["context"]} if row.get("context") else {}),
                            **({"semantic_quotes": row["semantic_quotes"]} if row.get("semantic_quotes") else {})}
                           for row in pseudo["claims"]],
                "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence]})
            checked = verified_artifact(pseudo, reviewed, guard_relevance=ollama, tolerant=True, profiles=profiles)
            # Cache only a response that passed validation, so a retry never replays a rejected answer.
            await _save_cache(agents)
        except WritingProviderError as exc:
            agents.cache_write = None
            if exc.category == "model_context_too_large" and len(group) > 1:
                # Split an oversized batch instead of sending the whole manuscript at once.
                middle = len(group) // 2
                groups[:0] = [group[:middle], group[middle:]]
                batch_count += 1
                continue
            usage.append({**agents.usage, "error": exc.category})
            key = tuple(claim["id"] for claim in group)
            if exc.category in {"unknown_claim", "duplicate_claim_review", "invalid_agent_output", "truncated"} and key not in retried:
                # One bounded retry for malformed structured output; the checks themselves are unchanged.
                retried.add(key)
                groups.insert(0, group)
                batch_count += 1
                continue
            if exc.category in {"provider_rate_limited", "provider_busy", "ollama_timeout", "ollama_queue_timeout", "ollama_unreachable",
                                "research_context_changed", "run_cancelled", "budget_exhausted", "provider_accounting_unavailable"}:
                raise
            failed += 1
            continue
        usage.append(agents.usage)
        real_id = {alias: claim_id for claim_id, alias in alias_of.items()}
        unreviewed = []
        for row in checked["claims"]:
            if row.get("reason") in UNREVIEWED_REASONS:
                unreviewed.append(real_id[row["claim_id"]])
            elif row["status"] != "Not checked":
                outcomes[real_id[row["claim_id"]]] = _outcome(row, evidence)
        # Claims the verifier skipped or answered twice are checked once more on their own batch;
        # if they are still unanswered they stay "Not checked" and the manuscript reports verification incomplete.
        again = [claim for claim in group if claim["id"] in unreviewed and claim["id"] not in requeued]
        if again:
            requeued.update(claim["id"] for claim in again)
            groups.append(again)
            batch_count += 1

    for claim_id, part_ids in parts_of.items():
        verdicts = [outcomes.pop(part_id) for part_id in part_ids if part_id in outcomes]
        if len(verdicts) < len(part_ids):
            continue  # a clause stayed unreviewed: the whole statement stays "Not checked"
        status = merged_status([row["status"] for row in verdicts])
        support = next((row for row in verdicts if row["status"] in {"Supported", "Partially supported"} and row.get("quote")), verdicts[0])
        reason = support.get("reason") if status == "Supported" else next(
            (row.get("reason") for row in verdicts if row["status"] not in {"Supported"}), support.get("reason"))
        outcomes[claim_id] = {**support, "status": status,
                              "reason": "compound_assertion_partly_supported" if status == "Partially supported" and
                              any(row["status"] not in {"Supported", "Partially supported"} for row in verdicts) else reason}
    claims = whole_claims
    check_pdf_quotes = ollama and hasattr(app.state, "ingestion_service")
    original_rejections = await check_original_pdf_quotes(app, job, claims, outcomes) if check_pdf_quotes else {}
    for claim_id, reason in original_rejections.items():
        outcomes[claim_id] = {"status": "Unsupported", "reason": reason, "quote": None, "passageId": None}

    recoverable = any(claim.get("origin") == GENERATED and outcomes.get(claim["id"], {}).get("status") == "Unsupported"
                      for claim in claims)
    recovered, recovery_usage = await recover_claim_evidence(app, job, agents, store, claims, outcomes,
                                                            await revision_allowance(store, job) if ollama and recoverable else 0)
    outcomes.update(recovered)
    usage += recovery_usage

    # The Abstract and Conclusion restate already-verified body text, so an unsupported summary sentence is
    # removed rather than rewritten (measured: no summary rewrite was ever accepted, at two calls per batch).
    roles = {row["id"]: section_role(row["title"]) for row in saved["project"].get("sections", [])}
    removable = [claim for claim in claims if claim.get("origin") == GENERATED
                 and roles.get(claim.get("sectionId")) not in SUMMARY_ROLES
                 and outcomes.get(claim["id"], {}).get("status") in REMOVE_STATUSES][:REVISE_MAX_CLAIMS]
    allowance = await revision_allowance(store, job) if removable else 0
    revised, revision_usage = (await revise_claims(job, agents, store, removable, ollama, allowance)
                               if removable else ({}, []))
    usage += revision_usage
    for claim_id, outcome in revised.items():
        outcomes[claim_id] = {**outcome, "originalStatus": outcomes[claim_id]["status"]}

    if check_pdf_quotes:
        changed = [claim for claim in claims if claim["id"] in revised or claim["id"] in recovered]
        changed_rejections = await check_original_pdf_quotes(app, job, changed, outcomes)
        for claim_id, reason in changed_rejections.items():
            revised.pop(claim_id, None)
            recovered.pop(claim_id, None)
            outcomes[claim_id] = {"status": "Unsupported", "reason": reason, "quote": None, "passageId": None}
        event("orchestra_pdf_quote_validation", operation_id=job["_id"], rejected_count=len(original_rejections),
              recovery_rejected_count=len(changed_rejections))

    def apply(project):
        removed = apply_verification(project, outcomes, job["_id"])
        summary = verification_summary(project, removed, job["_id"], failed)
        summary["revised"] = (summary.get("revised") or [])[-40:] + [
            {"claimId": claim_id, "text": outcome["revisedText"]} for claim_id, outcome in revised.items()]
        return removed, summary

    removed, summary = await persist(app, job, apply)
    event("orchestra_claim_validation", component="FINAL VERIFICATION", operation_id=job["_id"], agent="final_verify",
          claim_count=len(claims), batch_count=batch_count, failed_batch_count=failed, removed_count=len(removed),
          deterministic_count=deterministic, semantic_candidate_count=semantic, remapped_count=len(recovered),
          revision_attempts=len(removable), revised_count=len(revised),
          supported_count=summary["counts"].get("Supported", 0), dispatch_count=sum(row.get("dispatch_count") or 0 for row in usage))
    totals = {"total_dispatch_count": sum(row.get("dispatch_count") or 0 for row in usage),
              "total_input_tokens": sum(row.get("input_tokens") or 0 for row in usage),
              "total_output_tokens": sum(row.get("output_tokens") or 0 for row in usage)}
    return ({"kind": "final_verification", "claim_count": len(claims), "batch_count": batch_count, "failed_batches": failed,
             "deterministic": deterministic, "semantic_candidates": semantic,
             "outcomes": len(outcomes), "removed": removed, "revision_attempts": len(removable), "revised": len(revised),
             "summary": summary},
            {"batches": usage, **totals})


async def check_original_pdf_quotes(app, job, claims, outcomes):
    checks = {}
    rejected = {}
    if not claims:
        return rejected
    references = {ref["id"]: ref["paperId"] for ref in job["snapshot"]["references"]}
    for claim in claims:
        outcome = outcomes.get(claim["id"], {})
        quote = outcome.get("quote")
        if outcome.get("status") not in {"Supported", "Partially supported"} or not quote:
            continue
        passage = outcome.get("replacementPassage") or next(
            (row for row in claim_passages(claim) if row["id"] == outcome.get("passageId")), {})
        source_format = passage.get("sourceFormat") or (
            claim.get("sourceFormat") if passage.get("id") == claim.get("passageId") else None)
        if source_format in {"jats", "xml"}:
            continue
        if source_format != "pdf" and not any(char.isdigit() for char in outcome.get("revisedText", claim["text"])):
            continue
        paper = references.get(passage.get("sourceId"))
        locator = str(passage.get("locator") or "")
        if not paper or not re.fullmatch(r"[1-9][0-9]{0,4}", locator):
            rejected[claim["id"]] = "original_pdf_page_unavailable"
            continue
        checks.setdefault(paper, []).append((claim["id"], int(locator), quote))
    if not checks:
        return rejected
    papers = await check_source_versions(app, job)
    for paper, rows in checks.items():
        if papers.get(paper, {}).get("source_format") in {"jats", "xml"}:
            continue
        try:
            content = await run_in_threadpool(app.state.ingestion_service.read_original, papers[paper])
            pages = await run_in_threadpool(original_page_texts, content, {number for _, number, _ in rows})
        except (OSError, RuntimeError, ValueError, KeyError):
            pages = {}
        for claim_id, number, quote in rows:
            if not pages.get(number):
                rejected[claim_id] = "original_pdf_page_unavailable"
            elif not quote_matches_pdf_page(quote, pages[number]):
                rejected[claim_id] = "original_pdf_quote_mismatch"
    return rejected


async def check_source_versions(app, job):
    papers = await owned_papers(app.state.paper_repository, job["owner"], job["snapshot"]["references"])
    if not source_versions_match(job["source_versions"], papers):
        raise WritingProviderError("research_context_changed")
    return papers


def provider_retry_at(agents, job):
    default = min(60 * (2 ** min(job.get("step_retries", 0), 2)), 240)
    return now() + timedelta(seconds=max(agents.retry_after or 0, default))


GUARDED_PROVIDERS = {"Ollama"}
# Waits decided before any request is sent: the step is retried later instead of failing.
RETRY_LATER = {"provider_rate_limited", "provider_busy", "provider_rate_wait", "provider_cooldown",
               "provider_request_in_progress"}


def hosted_studio(state):
    """(chat, Studio routes) when hosted Studio routes are configured, else None."""
    chat, routes = getattr(state, "hosted_chat", None), getattr(state, "hosted_studio_routes", None)
    return (chat, routes) if chat is not None and routes else None


def studio_provider(state):
    """Provider identity a Studio run is pinned to (hosted route profile and/or the legacy transport)."""
    legacy = getattr(getattr(state, "orchestra_transport", None), "budget_version", None)
    return studio_profile(getattr(state, "hosted_studio_routes", None) if hosted_studio(state) else None,
                          legacy if isinstance(legacy, str) else None)


def studio_model_available(state):
    return getattr(state, "orchestra_transport", None) is not None or hosted_studio(state) is not None


# Hosted Studio routes each planned stage can dispatch (final verification and corrections may revise statements).
STAGE_ROUTES = {
    "outline": {"manuscript_planning"}, "purpose_review": {"manuscript_planning"}, "assist": {"manuscript_planning"},
    "figure_plan": {"manuscript_planning"}, "matrix": {"manuscript_planning"},
    "verify": {"manuscript_verification"}, "manuscript_review": {"manuscript_verification"},
    "final_verify": {"manuscript_verification", "manuscript_refinement"},
    "correct_issue": {"manuscript_refinement", "manuscript_verification"},
    "claim_correction": {"manuscript_refinement", "manuscript_verification"},
    "originality_rewrite": {"manuscript_refinement", "manuscript_verification"},
    "polish": {"manuscript_refinement", "manuscript_verification"},
}


def combined_usage(calls):
    """One artifact's usage over several model calls: the model, summed calls, tokens and durations."""
    total = {"model": next((row.get("model") for row in calls if row.get("model")), None),
             "provider": next((row.get("provider") for row in calls if row.get("provider")), None),
             "dispatch_count": sum(row.get("dispatch_count", 0) for row in calls),
             "cache_hits": sum(1 for row in calls if row.get("cache_hit"))}
    for key in ("input_tokens", "output_tokens", "duration_ms"):
        values = [row[key] for row in calls if isinstance(row.get(key), (int, float))]
        if values:
            total[key] = round(sum(values), 2)
    return total


def required_hosted_routes(job):
    """Hosted Studio routes a planned job needs, so an unconfigured route is refused before any dispatch."""
    needed = set()
    action = (job.get("request") or {}).get("action")
    for stage in job.get("stages", []):
        role = stage["role"]
        if role in NO_MODEL and not stage.get("assisted"):
            continue
        if role in STAGE_ROUTES:
            needed |= STAGE_ROUTES[role]
        elif (route := studio_route_role(role, stage.get("action") or action)) is not None:
            needed |= {route, "manuscript_verification"}
    return needed


def model_access(agents):
    return agents.transport is not None or bool(getattr(agents, "hosted", None))


async def dispatch(store, job, agents, role, payload):
    """One model dispatch. With hosted Studio routes, the transport is resolved for this dispatch only: the route
    for the agent role (refinement actions use the refinement route), bound to the owner, project and a stable
    operation id (run, cursor, role, subcall), and the hosted ledger alone accounts for its spend."""
    base, budget = agents.transport, agents.budget
    if getattr(agents, "hosted", None):
        chat, routes = agents.hosted
        agents.subcall = getattr(agents, "subcall", 0) + 1
        step = job["stages"][job["cursor"]] if job.get("stages") and job["cursor"] < len(job["stages"]) else {}
        action = step.get("action") or (job.get("request") or {}).get("action")
        scoped = studio_transport_for_role(chat, routes, role, base, user=job["owner"], project=job["project"],
                                           operation=(f"{job['_id']}:{job['cursor']}:{job.get('retry_count', 0)}:"
                                                      f"{role}:{agents.subcall}"), action=action)
        if scoped is None:
            raise WritingProviderError("hosted_role_not_configured")
        if scoped is not base:
            agents.transport, agents.budget = scoped, None
    try:
        return await _dispatch(store, job, agents, role, payload)
    finally:
        agents.transport, agents.budget = base, budget


async def _dispatch(store, job, agents, role, payload):
    if not agents.transport:
        raise WritingProviderError("transport_disabled")
    model = agents.model(role)
    provider = getattr(agents.transport, "budget_version", None)
    parts = [ORCHESTRA_VERSION, UPSTREAM, job["owner"], job["project"], job["source_versions"], model,
             provider if isinstance(provider, str) else None, role, payload]
    if (job.get("request") or {}).get("task") == "refine_text":
        # Refine replies depend on their instructions: a changed prompt never reuses a reply to the old one.
        from .orchestra_agents import REFINE_POLICY, REFINE_PROMPTS
        parts.append(stable_hash([REFINE_POLICY, REFINE_PROMPTS.get(role, "")]))
    key = stable_hash(parts)
    if agents.cache:
        try:
            found = await agents.cache.fetch(key)
        except Exception:
            event("orchestra_cache", operation_id=job["_id"], agent=role, outcome="failed", reason="cache_unavailable")
            found = None
        event("orchestra_cache", operation_id=job["_id"], agent=role, cache_hit=found is not None)
        if found is not None:
            agents.usage = {"model": model, "dispatch_count": 0, "cache_hit": True}
            return found

    attempt = None
    reserved = 0

    async def admit(model, wire_payload):
        nonlocal attempt, reserved
        output_tokens = OUTPUT_RESERVATION
        input_tokens = len(json.dumps(wire_payload, ensure_ascii=False).encode()) + 64
        if isinstance(getattr(agents.transport, "budget_version", None), str):
            _, input_tokens, output_tokens = agents.transport.prepare(wire_payload)
        if input_tokens > CALL_TOKEN_RESERVATION - OUTPUT_RESERVATION:
            raise WritingProviderError("model_context_too_large")
        if agents.budget:
            attempt = await agents.budget.admit(model, input_tokens, output_tokens)
        if not await store.reserve(job, input_tokens + output_tokens):
            active = await store.find(job["owner"], job["project"], job["_id"])
            raise WritingProviderError("budget_exhausted" if active and active["status"] == "running" else "run_cancelled")
        reserved = input_tokens + output_tokens
        event("orchestra_admission", operation_id=job["_id"], agent=role, model=model, outcome="reserved",
              reserved_tokens=input_tokens + output_tokens)

    agents.before_dispatch = lambda model, wire: from_thread.run(admit, model, wire)
    retry = None
    try:
        result = await run_in_threadpool(agents.run, role, payload, job["_id"])
        if agents.cache:
            agents.cache_write = (key, result)
        return result
    except WritingProviderError as exc:
        admission = getattr(agents.transport, "admission", None)
        if (reserved and isinstance(admission, OllamaAdmission) and admission.owner_requests
                and agents.usage.get("dispatch_count") == 0):
            await store.release_undispatched(job, reserved)
        if exc.category in RETRY_LATER:
            retry = provider_retry_at(agents, job)
        elif exc.category in {"provider_credentials", "provider_model_unavailable"}:
            retry = now() + timedelta(minutes=10)
        raise
    finally:
        if attempt:
            try:
                await agents.budget.settle(attempt, model, agents.usage, retry, dispatched=bool(agents.usage.get("dispatch_count")))
            except Exception:
                raise WritingProviderError("provider_accounting_unavailable") from None


ORIGINALITY_FIXED = DETERMINISTIC | {"results", "methods", "keywords", "references"}
ORIGINALITY_KEEP_SHARE = 0.4  # a rewrite keeping less than this share of the words is restored for the author


def originality_open_matches(report, section_id=None):
    return [row for row in report.get("matches") or [] if row.get("review") == "open" and not row.get("permitted")
            and row.get("category") != "repeated_content" and (section_id is None or row.get("section_id") == section_id)]


async def revise_originality_passage(app, job, step, project, agents, store, propose=False):
    """Assess the proposal on a copy. Only a verified improvement may reach the saved project.

    With ``propose`` nothing is saved: a replacement that passes every check is returned for the author to approve.
    """
    section_id = step["section"]
    target = step.get("passage")
    attempt = step["attempt"]
    event_fields = {"project_id": job["project"], "run_id": job["_id"], "attempt": attempt}
    coverage = []

    def decision(reason, accepted=False, *, stage="preflight", rules=(), **details):
        diagnostics = {
            "stage": stage, "category": reason, "rule_id": reason, "affected_claim_ids": (target or {}).get("claim_ids", []),
            "rules": list(rules), "incomplete": reason in {"truncated", "missing_revision_findings", "verification_incomplete"}
            or any(row.get("rule_id") in {"empty_sentence", "fragment"} for row in rules),
            "citation_mapping_failed": reason in {"source_not_approved", "unknown_citation", "claim_requires_distinct_citations",
                                                  "ambiguous_citation_window",
                                                  "invalid_revision_citations"}
            or any(row.get("rule_id") in {"missing_citation", "source_attribution_unresolved"} for row in rules),
            "invalid_structure": reason in {"invalid_agent_output", "embedded_markup", "unverified_author_material",
                                             "invalid_revision_segments"},
            "unsupported_information": (True if reason == "evidence_not_fully_supported" else
                                        False if accepted or stage in {"preservation", "originality"} else None),
        }
        event("ORIGINALITY_PASSAGE_REVIEWED", **event_fields, accepted=accepted, reason=reason, diagnostics=diagnostics)
        return {"kind": "originality_passage", "accepted": accepted, "reason": reason, "attempt": attempt,
                "target": (target or {}).get("digest"), "diagnostics": diagnostics,
                "evidence_checks": coverage, **details}

    if target is None:
        return decision("legacy_section_revision_skipped")
    section = next(row for row in project["sections"] if row["id"] == section_id)
    body = section["body"]
    text = target["text"]
    if body.count(text) != 1:
        return decision("passage_changed")
    start = body.index(text)
    original = [row for row in project["claims"] if row["id"] in target["claim_ids"]]
    if len(original) != len(target["claim_ids"]) or any(not revision_eligible(row) for row in original):
        return decision("claims_changed")
    approved = {row["id"] for row in job["snapshot"]["references"]}
    if any(row["sourceId"] not in approved for row in original):
        return decision("source_not_approved")
    papers = await check_source_versions(app, job)
    profiles = source_profiles(project)
    prepared, coverage = await run_in_threadpool(prepare_revision_evidence, app.state.ingestion_service, job["owner"],
                                                  job["snapshot"], papers, original, profiles)
    event("ORIGINALITY_EVIDENCE_PREFLIGHT", **event_fields, evidence_checks=[
        {key: value for key, value in row.items() if key not in {"claim_text", "review_passages"}} for row in coverage
    ])
    if len(prepared) != len(original):
        rules = [{"claim_id": row["claim_id"], "rule_id": rule} for row in coverage for rule in row["rules"]]
        return decision("claim_evidence_incomplete", stage="evidence_preflight", rules=rules,
                        author_action="scientific_claim_review")
    windows = [passage for row in prepared for passage in claim_passages(row)]
    if len({row["id"] for row in windows}) > 10:
        return decision("insufficient_bounded_evidence", stage="evidence_preflight", evidence_checks=coverage)
    support = {row["id"]: row for row in windows}
    if any(support[row["id"]] != row for row in windows):
        return decision("ambiguous_citation_window", stage="evidence_preflight", evidence_checks=coverage)
    _, evidence, cited = _evidence_batch(prepared)
    approved_bundles = [set(cited[row["id"]]) for row in prepared if len(cited[row["id"]]) > 1]

    event("ORIGINALITY_CLAIMS_PREPARED", **event_fields, claim_count=len(original), passage_count=len(evidence))
    for row in evidence:
        passage = support[row["id"]]
        source_format = passage.get("sourceFormat")
        locator = passage.get("locator")
        row.update(page=locator if source_format != "xml" else None,
                   section=locator if source_format == "xml" else passage.get("section"), experiment=passage.get("experiment"),
                   title=passage["title"], version=passage["version"], identity=passage["identity"], source_format=source_format)
    sources = {row["alias"]: row for row in evidence}
    matched_ranges = target.get("matched_ranges", [])
    payload = {"revision_type": "originality_passage", "section": section["title"],
               "draft": text, "matched_wording": [text[left:right] for left, right in matched_ranges],
               "overlap_categories": target.get("overlap_categories", []),
               "preceding_context": body[max(0, start - 100):start],
               "following_context": body[start + len(text):start + len(text) + 100],
               "findings": [{"finding": row["text"], "numbers": sorted(revision_numbers(row["text"])),
                             "methods": sorted(revision_terms(row["text"])), "evidence_ids": cited[row["id"]],
                             "support_scope": "linked_assertions" if len(cited[row["id"]]) > 1 else "one_passage"}
                            for row in original],
               "passages": _passages({"evidence": evidence})}
    event("ORIGINALITY_PASSAGE_REVISION_STARTED", **event_fields)
    try:
        raw = await dispatch(store, job, agents, "refine", payload)
        invalid_citations = [{"claim_id": f"claim-{index}", "rule_id": "unknown_citation" if row["evidence_ids"] else "missing_citation"}
                             for index, row in enumerate(raw["segments"], 1)
                             if not row["evidence_ids"] or any(alias not in sources for alias in row["evidence_ids"])]
        if invalid_citations:
            agents.cache_write = None
            return decision("invalid_revision_citations", stage="proposal_citations", rules=invalid_citations)
        draft = _validate_draft(raw, evidence, section_id)
    except WritingProviderError as exc:
        if exc.category not in {"invalid_agent_output", "unknown_citation", "truncated", "embedded_markup", "unverified_author_material"}:
            raise
        agents.cache_write = None
        return decision(exc.category, stage="proposal_structure")
    if not draft["claims"] or draft["missing"]:
        agents.cache_write = None
        return decision("missing_revision_findings", stage="proposal_structure", segment_count=len(draft["claims"]))
    if draft["rejected_segments"] or len(draft["claims"]) > 6 or any(
            row["kind"] != "published_claim" or not row["passages"] for row in draft["claims"]):
        agents.cache_write = None
        return decision("invalid_revision_segments", stage="proposal_structure", segment_count=len(draft["claims"]),
                        rejected_segments=draft["rejected_segments"])

    candidate = deepcopy(project)
    revised = next(row for row in candidate["sections"] if row["id"] == section_id)
    revised["body"] = ""
    original_ids = set(target["claim_ids"])
    preserved_sources = {row["sourceId"] for row in project["claims"]
                         if row["sectionId"] == section_id and row["id"] not in original_ids
                         and row.get("status") == "Supported" and row.get("sourceId") in approved
                         and row.get("text") and row["text"] in body}
    written = write_generated_section(candidate, section_id, draft, job["_id"], purpose=section_role(section["title"]),
                                      existing_comparison_sources=preserved_sources)
    new_claims = [row for row in candidate["claims"] if row["sectionId"] == section_id]
    if written["sentences"] != len(draft["claims"]) or len(new_claims) != len(draft["claims"]):
        agents.cache_write = None
        return decision("revision_lost_during_manuscript_validation", stage="manuscript_validation",
                        rules=written.get("rejection_rules", ()), segment_count=len(draft["claims"]),
                        written_sentences=written["sentences"])
    if revised["body"] == text:
        agents.cache_write = None
        return decision("unchanged_proposal", stage="manuscript_validation")
    existing_quotes = {text[left:right][1:-1] for left, right in quoted_spans(text)}
    if any(revised["body"][left:right][1:-1] not in existing_quotes for left, right in quoted_spans(revised["body"])):
        agents.cache_write = None
        return decision("new_quotation_in_revision", stage="manuscript_validation")

    # Verify individual assertions with the existing Studio verifier before saving any manuscript text.
    candidate_claims = []
    by_id = {}
    for row in new_claims:
        parts = assertion_parts(row["text"])
        for part, context in parts:
            alias = f"k{len(candidate_claims) + 1}"
            by_id.setdefault(row["id"], []).append(alias)
            candidate_claims.append({"claim_id": alias, "text": part, "status": "Not checked", "support": [],
                                     "passages": [key for key, item in sources.items() if item["id"] in row["passageIds"]],
                                     **({"context": context} if context else {})})
    if len(candidate_claims) > 8:
        agents.cache_write = None
        return decision("verification_batch_limit", stage="evidence_verification")
    await _save_cache(agents)
    reviewed = await dispatch(store, job, agents, "verify", {
        "claims": candidate_claims, "passages": _passages({"evidence": evidence})})
    checked = verified_artifact({"evidence": evidence, "claims": candidate_claims}, reviewed, guard_relevance=True,
                                tolerant=True, profiles=profiles)
    checked_by_id = {row["claim_id"]: row for row in checked["claims"]}
    outcomes = {}
    for claim_id, aliases in by_id.items():
        rows = [checked_by_id[alias] for alias in aliases]
        if any(row["status"] != "Supported" or not row["support"] for row in rows):
            agents.cache_write = None
            rules = [{"claim_id": written["proposal_ids"].get(claim_id), "rule_id": row.get("reason") or "missing_supporting_quote"}
                     for row in rows if row["status"] != "Supported" or not row["support"]]
            if any(row.get("reason") in UNREVIEWED_REASONS for row in rows):
                return decision("verification_incomplete", stage="evidence_verification", rules=rules)
            return decision("evidence_not_fully_supported", stage="evidence_verification", rules=rules)
        verified_aliases = {row["support"][0]["alias"] for row in rows}
        if len(verified_aliases) != 1 and not any(verified_aliases <= bundle for bundle in approved_bundles):
            agents.cache_write = None
            return decision("claim_requires_distinct_citations", stage="evidence_verification",
                            rules=[{"claim_id": written["proposal_ids"].get(claim_id), "rule_id": "distinct_supporting_passages"}])
        outcomes[claim_id] = _outcome(rows[0], evidence)
    apply_verification(candidate, outcomes, job["_id"])
    if not await run_in_threadpool(passage_preserved, original, new_claims, originality_embedder(app.state.ingestion_service)):
        return decision("claim_preservation", stage="preservation")
    replacement = revised["body"]
    revised["body"] = body[:start] + replacement + body[start + len(text):]
    candidate["claims"] = [row for row in project["claims"] if row["id"] not in original_ids] + new_claims
    gate = await run_in_threadpool(assess_revision, section_id, body, project["claims"],
                                   revised["body"], candidate["claims"], originality_embedder(app.state.ingestion_service))
    if not gate["accepted"]:
        return decision("quality_gate", stage="preservation", checks=gate["failed"])

    baseline = await originality_check(app.state, job["owner"], job["project"], {"project": project, "version": job["project_version"]})
    updated = await originality_check(app.state, job["owner"], job["project"],
                                      {"project": candidate, "version": job["project_version"]},
                                      save_report=False, force=True, trigger="revision_candidate", attempt=attempt, run_id=job["_id"])
    before, after = baseline["metrics"]["matched_words_adjusted"], updated["metrics"]["matched_words_adjusted"]
    metrics = {"claims_preserved": len(original), "matched_words_before": before, "matched_words_after": after,
               "open_issues_before": baseline["summary"]["open_issues"], "open_issues_after": updated["summary"]["open_issues"]}
    if baseline["corpus_fingerprint"] != updated["corpus_fingerprint"]:
        return decision("originality_corpus_changed", stage="originality", **metrics)
    new_high, resolved_attribution = originality_issue_delta(baseline, updated, section_id)
    metrics.update(new_high_severity_issues=new_high, attribution_issues_resolved=resolved_attribution,
                   similarity_before=baseline["metrics"].get("adjusted_similarity"),
                   similarity_after=updated["metrics"].get("adjusted_similarity"))
    if metrics["open_issues_after"] > metrics["open_issues_before"] or new_high:
        return decision("originality_issues_increased", stage="originality", **metrics)
    if after > before or (after == before and not resolved_attribution):
        return decision("originality_matched_words_not_reduced", stage="originality", **metrics)

    if propose:
        proposal = {"section_id": section_id, "section_title": section["title"], "section_before": body,
                    "section_after": revised["body"], "passage_before": text, "passage_after": replacement,
                    "replaced_claims": {row["id"]: current_hash(row) for row in original}, "claims": new_claims,
                    "citations": [{"alias": alias, "title": row["title"], "section": row.get("section") or None,
                                   "page": int(row["page"]) if str(row.get("page") or "").isdigit() else None,
                                   "quote": next((part["quote"] for claim in checked["claims"] for part in claim["support"]
                                                  if part.get("alias") == alias), "")}
                                  for alias, row in sources.items()
                                  if any(part.get("alias") == alias for claim in checked["claims"] for part in claim["support"])]}
        return decision("checks_passed_awaiting_approval", accepted=True, stage="originality", proposal=proposal, **metrics)

    def apply(saved):
        snapshot_section(saved, section_id, job["_id"])
        target_section = next(row for row in saved["sections"] if row["id"] == section_id)
        target_section["body"] = revised["body"]
        saved["claims"] = [row for row in saved["claims"] if row["id"] not in original_ids] + new_claims

    await persist(app, job, apply)
    return decision("verified_improvement", accepted=True, stage="originality", **metrics)


async def originality_rewrite_step(app, job, step, saved, agents, store):
    """One author-requested rewrite of the first flagged, rewritable passage in a section, returned as a proposal."""
    section_id = step["section"]
    base = {"kind": "originality_passage", "accepted": False, "attempt": 1, "section": section_id}
    if getattr(app.state, "originality_reports", None) is None:
        return {**base, "reason": "originality_unavailable"}
    report = await originality_check(app.state, job["owner"], job["project"], saved, trigger="rewrite_request", run_id=job["_id"])
    targets = originality_targets(saved["project"], report).get(section_id) or []
    if not targets:
        return {**base, "reason": "no_rewritable_passage"}
    target = targets[0]
    target["digest"] = stable_hash([section_id, target["text"], target["claim_ids"]])
    result = await revise_originality_passage(app, job, {**step, "passage": target, "attempt": 1}, saved["project"],
                                              agents, store, propose=True)
    return {**result, "section": section_id, "report_id": report["_id"]}


def originality_issue_delta(baseline, updated, section_id):
    """Compare issue identities without offsets, which may shift after a focused replacement."""
    def fingerprint(row):
        source = row.get("source") or {}
        return (row.get("section_id"), source.get("source_id"), source.get("paper_id"), source.get("page"),
                row.get("category"), row.get("text"))

    old, new = originality_open_matches(baseline), originality_open_matches(updated)
    high_before = Counter(fingerprint(row) for row in old if row["severity"] == "high")
    high_after = Counter(fingerprint(row) for row in new if row["severity"] == "high")
    # Count only the same matched source and wording now explicitly attributed in the new report.
    attributed = {fingerprint({**row, "category": "missing_attribution"}) for row in updated.get("matches", [])
                  if row.get("attributed") and (row.get("source") or {}).get("source_id")}
    repaired = {fingerprint(row) for row in old if row["category"] == "missing_attribution"
                and row["section_id"] == section_id} & attributed
    return sum((high_after - high_before).values()), len(repaired)


def originality_targets(project, report):
    """Passages behind open similarity matches, per affected section, with the claims they contain."""
    sections = {row["id"]: row for row in project.get("sections", [])}
    targets = {}
    for section_id in report.get("affected_sections", []):
        row = sections.get(section_id)
        if row and section_role(row["title"]) not in ORIGINALITY_FIXED:
            targets[section_id] = list(target_passages(row, project.get("claims", []), originality_open_matches(report, section_id)))
    return targets


def preflight_claims(project, targets):
    """Generated claims behind flagged passages that the deterministic evidence preflight checks (bounded)."""
    flagged = {claim_id for rows in targets.values() for target in rows for claim_id in target["claim_ids"]}
    return [row for row in project.get("claims", []) if row["id"] in flagged and revision_eligible(row)][:ISSUE_LIMIT]


async def originality_step(app, job, step):
    """Check the saved manuscript; when the policy requires revision and the budget allows, append the bounded
    revision stages (literature review, affected sections, verification, references, recheck)."""
    repository = getattr(app.state, "originality_reports", None)
    attempt = int(step.get("attempt") or 0)
    if repository is None:
        return {"kind": "originality", "status": "failed", "reason": "originality_unavailable", "attempt": attempt}, []
    restored, gate_results = [], []
    if step.get("before") and not step.get("passage_review"):
        # Quality gate before the recheck: a rewrite that lost supported statements, numbers, method terms, attribution,
        # completeness or meaning is rolled back to the previous version. A lower similarity never compensates.
        regenerated = next((row["data"].get("regenerating") or [] for row in reversed(job["artifacts"])
                            if row.get("role") == "originality_check"), [])
        embed = originality_embedder(app.state.ingestion_service)
        saved_now = (await app.state.studio_repository.find(job["owner"], job["project"]))["project"]
        decisions = {}
        for section_id in regenerated:
            section = next((row for row in saved_now.get("sections", []) if row["id"] == section_id), None)
            previous = next((entry for entry in reversed((saved_now.get("sectionHistory") or {}).get(section_id, []))
                             if entry.get("runId") == job["_id"]), None)
            if not section or not previous:
                continue
            result = await run_in_threadpool(assess_revision, section_id, previous.get("body", ""), previous.get("claims") or [],
                                             section.get("body", ""), saved_now.get("claims", []), embed)
            decisions[section_id] = (result, previous)
            gate_results.append(result)

        def apply_gate(project):
            for section_id, (result, previous) in decisions.items():
                if result["accepted"]:
                    continue
                section = next((row for row in project.get("sections", []) if row["id"] == section_id), None)
                if not section:
                    continue
                section["body"] = previous.get("body", "")
                if previous.get("generated") is not None:
                    section["generated"] = previous["generated"]
                project["claims"] = [row for row in project.get("claims", []) if row.get("sectionId") != section_id] + list(previous.get("claims") or [])
                restored.append({"section": section_id, "failed": result["failed"], "lost": result["lost"],
                                 "words_before": result["checks"]["completeness"]["words_before"],
                                 "words_after": result["checks"]["completeness"]["words_after"]})
            return {"restored": len(restored)}
        if decisions:
            await persist(app, job, apply_gate)
        event("REVISION_QUALITY_GATE", project_id=job["project"], run_id=job["_id"], attempt=attempt,
              accepted=sum(row["accepted"] for row in gate_results), rejected=len(restored))
        if restored:
            event("ORIGINALITY_REVISION_RESTORED", project_id=job["project"], run_id=job["_id"], attempt=attempt, section_count=len(restored))
    record = await app.state.studio_repository.find(job["owner"], job["project"])
    report = await originality_check(app.state, job["owner"], job["project"], record, trigger="orchestrator",
                                     attempt=attempt, run_id=job["_id"])
    policy, metrics = report.get("policy") or {}, report.get("metrics") or {}
    project = record["project"]
    data = {"kind": "originality", "report_id": report["_id"], "status": report["status"], "attempt": attempt, "restored": restored,
            "quality_gate": [{"section": row["section"], "accepted": row["accepted"], "failed": row["failed"], "checks": row["checks"]}
                             for row in gate_results],
            "eligible_words": metrics.get("eligible_words"),
            "raw_similarity": metrics.get("raw_similarity"), "adjusted_similarity": metrics.get("adjusted_similarity"),
            "open_issues": (report.get("summary") or {}).get("open_issues", 0), "affected_sections": report.get("affected_sections", []),
            "coverage": {key: (report.get("coverage") or {}).get(key) for key in
                         ("sources_total", "full_text_sources", "abstract_only_sources", "unavailable_sources")}}
    if step.get("passage_review"):
        data["passage_results"] = [{"section": row.get("section"), **row["data"]} for row in job["artifacts"]
                                   if row.get("data", {}).get("kind") == "originality_passage"
                                   and row["data"].get("attempt") == attempt]
    if step.get("before"):
        previous = await repository.find(job["owner"], job["project"], step["before"])
        data["before"] = {"report_id": step["before"], "adjusted_similarity": ((previous or {}).get("metrics") or {}).get("adjusted_similarity"),
                          "open_issues": ((previous or {}).get("summary") or {}).get("open_issues"),
                          "eligible_words": ((previous or {}).get("metrics") or {}).get("eligible_words")}
        event("ORIGINALITY_RECHECK_COMPLETED", project_id=job["project"], run_id=job["_id"], attempt=attempt, status=report["status"],
              adjusted_similarity=metrics.get("adjusted_similarity"), previous_similarity=data["before"]["adjusted_similarity"])
    extension, state = [], report["status"]
    scientific_checks = []
    if report["status"] == "revision_required":
        sections = {row["id"]: row for row in project.get("sections", [])}
        regenerable, needs_author = {}, []
        attempted = {row["data"].get("target") for row in job["artifacts"]
                     if row.get("data", {}).get("kind") == "originality_passage"}
        targets = originality_targets(project, report)
        # Deterministic evidence preflight of the claims behind flagged passages (no model call). Its findings become
        # scientific issues for the author, kept apart from similarity matches.
        checked = preflight_claims(project, targets)
        if checked:
            papers = await check_source_versions(app, job)
            _, scientific_checks = await run_in_threadpool(prepare_revision_evidence, app.state.ingestion_service, job["owner"],
                                                           job["snapshot"], papers, checked, source_profiles(project))
        preview = deepcopy(project)
        record_issues(preview, scientific_checks, job["_id"])
        blocked = {row["claimId"] for row in open_issues(preview)}
        data["scientific_issues"] = len(blocked)
        for section_id in report.get("affected_sections", []):
            row = sections.get(section_id)
            if not row:
                continue
            for target in targets.get(section_id, []):
                target["digest"] = stable_hash([section_id, target["text"], target["claim_ids"]])
                # A claim waiting for scientific review is not rewritten for similarity, so it is never retried blindly.
                if target["digest"] not in attempted and not blocked & set(target["claim_ids"]):
                    regenerable[section_id] = target
                    break
            if section_id not in regenerable:
                needs_author.append(section_id)
        maximum = int(policy.get("max_revision_attempts", 3))
        estimated = 2 * len(regenerable)
        budget_left = job["request_limit"] - job.get("dispatches", 0)
        if not get_settings().orchestra_automatic_originality_revision_enabled:
            data["stopped"], state = "automatic_revision_disabled", "human_review_required"
            needs_author += [section_id for section_id in regenerable if section_id not in needs_author]
        elif attempt >= maximum:
            event("REVISION_LIMIT_REACHED", project_id=job["project"], run_id=job["_id"], attempt=attempt, maximum=maximum)
            data["stopped"], state = "revision_limit", "human_review_required"
            needs_author += [section_id for section_id in regenerable if section_id not in needs_author]
        elif not regenerable:
            data["stopped"] = "no_safe_passages" if attempted else "author_text"
            state = "human_review_required"
        elif budget_left < estimated:
            data["stopped"], state = "revision_budget", "human_review_required"
        else:
            nxt = attempt + 1
            section_ids = list(regenerable)
            extension = [{"role": "originality_literature", "attempt": nxt, "report": report["_id"], "sections": section_ids},
                         {"role": "originality_outline", "attempt": nxt, "sections": section_ids}]
            extension.extend({"role": "section", "section": section_id, "action": "originality", "attempt": nxt,
                              "passage": target} for section_id, target in regenerable.items())
            extension += [{"role": "references"}, {"role": "originality_check", "attempt": nxt,
                                                   "before": report["_id"], "passage_review": True}]
            state = "regenerating"
        data.update(regenerating=list(regenerable) if extension else [], needs_author=needs_author)
    if report["status"] == "no_unresolved_issues" and (project.get("publication") or {}).get("template") in {"ieee_conference", "springer_lncs"}:
        extension = [{"role": "publication_format"}]
    summary = {"status": state, "reportId": report["_id"], "attempt": attempt, "runId": job["_id"], "updated": now().isoformat(),
               "adjustedSimilarity": metrics.get("adjusted_similarity"), "rawSimilarity": metrics.get("raw_similarity"),
               "needsAuthor": data.get("needs_author", []), "stopped": data.get("stopped"),
               "restored": [item["section"] for item in restored]}
    def record_state(project):
        project["originality"] = {**(project.get("originality") or {}), **summary}
        record_issues(project, scientific_checks, job["_id"])
        return {"status": state}
    data["written"] = await persist(app, job, record_state)
    return data, extension


async def originality_literature(app, job, step, papers):
    """Return to the literature for the affected sections: which sources the copied wording came from, what other
    indexed evidence covers the same ground, and whether more approved sources are needed. No model call; the
    manuscript is snapshotted first so every earlier version stays recoverable."""
    report = await app.state.originality_reports.find(job["owner"], job["project"], step["report"])
    source = job["snapshot"]
    titles = {row["id"]: row["title"] for row in source["sections"]}
    reassessment = {}
    for section_id in step["sections"]:
        rows = originality_open_matches(report or {}, section_id)
        matched_papers = {row["source"].get("paper_id") for row in rows if row["source"].get("paper_id")}
        context = await run_in_threadpool(build_context, app.state.ingestion_service, job["owner"], source, papers,
                                          titles.get(section_id, ""), "", per_paper=4)
        evidence = context["evidence"]
        alternatives = [row for row in evidence if row.get("paper_id") not in matched_papers]
        distinct = {row.get("paper_id") for row in evidence if row.get("paper_id")}
        reassessment[section_id] = {
            "matches": len(rows), "matched_sources": sorted({row["source"].get("title") or "" for row in rows})[:6],
            "pages": sorted({row["source"].get("page") for row in rows if row["source"].get("page")})[:12],
            "missing_attribution": sum(row["category"] == "missing_attribution" for row in rows),
            "alternative_passages": len(alternatives), "distinct_sources": len(distinct),
            "needs_more_sources": len(distinct) < 2}
    event("LITERATURE_REVIEW_RESTARTED", project_id=job["project"], run_id=job["_id"], attempt=step["attempt"],
          section_count=len(step["sections"]), needs_more_sources=sum(row["needs_more_sources"] for row in reassessment.values()))

    def save(project):
        version_entry = {"id": uuid4().hex, "date": now().isoformat(), "title": f"Before originality revision {step['attempt']}",
                         "sections": json.loads(json.dumps(project.get("sections", []))),
                         "claims": json.loads(json.dumps(project.get("claims", [])))}
        project["versions"] = [version_entry, *project.get("versions", [])][:30]
        state = project.setdefault("originality", {})
        state.update(status="regenerating", attempt=step["attempt"], literature=reassessment, updated=now().isoformat())
        return {"version_saved": version_entry["id"]}
    written = await persist(app, job, save)
    return {"kind": "originality_literature", "attempt": step["attempt"], "sections": reassessment, "written": written}


async def originality_outline(app, job, step):
    """Reassess the outline around the revised sections without changing the topic or headings automatically: each
    affected section must still exist, keep a short heading and a purpose distinct from the other sections."""
    saved = (await app.state.studio_repository.find(job["owner"], job["project"]))["project"]
    sections = saved.get("sections", [])
    roles = {}
    for row in sections:
        roles.setdefault(section_role(row["title"]), []).append(row["id"])
    notes = []
    for section_id in step["sections"]:
        row = next((item for item in sections if item["id"] == section_id), None)
        if not row:
            notes.append({"section": section_id, "finding": "removed_from_outline"})
            continue
        role = section_role(row["title"])
        if len(row["title"].split()) > 12:
            notes.append({"section": section_id, "finding": "long_heading"})
        if role not in {"section", "literature", "other"} and len(roles.get(role, [])) > 1:
            notes.append({"section": section_id, "finding": "shared_purpose", "with": [item for item in roles[role] if item != section_id]})
    event("OUTLINE_REASSESSED", project_id=job["project"], run_id=job["_id"], attempt=step.get("attempt"),
          section_count=len(step["sections"]), finding_count=len(notes))
    return {"kind": "originality_outline", "attempt": step.get("attempt"), "outline_changed": False, "notes": notes,
            "decision": "Outline kept; findings are shown to the author." if notes else "Outline kept; affected sections still fit their purposes."}


async def publication_format_step(app, job, step):
    """Format and validate with the author's chosen template once originality and evidence checks allow it (no model)."""
    from .formatting_service import format_manuscript
    from .orchestra_export import UnverifiedReferences
    record = await app.state.studio_repository.find(job["owner"], job["project"])
    project = record["project"]
    template = (project.get("publication") or {}).get("template")
    if template not in {"ieee_conference", "springer_lncs"} or not getattr(app.state, "formatting_artifacts", None):
        return {"kind": "publication_format", "status": "skipped", "reason": "no_template_selected" if template not in
                {"ieee_conference", "springer_lncs"} else "formatting_unavailable"}
    references = [{"id": row["id"], "paperId": row.get("paperId")} for row in project.get("candidates", [])
                  if row["id"] in project.get("approved", [])][:100]
    metadata = await owned_papers(app.state.paper_repository, job["owner"], references)
    try:
        artifact = await format_manuscript(app.state, get_settings(), job["owner"], job["project"], record, metadata, template,
                                           final=True, allow_unverified=False)
    except UnverifiedReferences as exc:
        return {"kind": "publication_format", "status": "blocked", "template": template, "reason": "unverified_references",
                "references": len(exc.references)}
    return {"kind": "publication_format", "status": artifact["validation"]["status"], "template": template,
            "artifact": artifact["_id"], "blocking": artifact["validation"]["blocking"], "advisory": artifact["validation"]["advisory"]}


async def run_worker(app):
    next_expiration = 0.0
    while True:
        try:
            admission = getattr(app.state, "ollama_admission", None)
            if monotonic() >= next_expiration:
                await app.state.orchestra_runs.expire_pending_refinements(get_settings().studio_refine_queue_timeout_seconds)
                next_expiration = monotonic() + 15
            job = await app.state.orchestra_runs.claim(uuid4().hex, studio_model_available(app.state),
                fair=bool(admission and admission.owner_requests),
                refinement_available=bool(getattr(getattr(app.state, "refine_transport", None), "ready", False)))
            if job:
                await execute_step(app, job)
                await asyncio.sleep(0)
            else:
                await asyncio.sleep(0.8)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            event("orchestra_worker_error", component="RESEARCH ORCHESTRATOR", outcome="failed",
                  reason=type(exc).__name__)
            await asyncio.sleep(2)
