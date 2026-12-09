"""Refine & Polish runs: plan bounded stages and turn one model response into a checked proposal.

A refinement run never saves manuscript text. Its result is a proposal artifact (rewrite, proofreading suggestions,
synonyms or a summary) that the author reviews; text changes only through the apply endpoint after approval.
"""
from __future__ import annotations

from starlette.concurrency import run_in_threadpool

from ..telemetry import event
from .manuscript_engine import GENERATED, claim_passages
from .manuscript_plan import DETERMINISTIC, section_role
from .refinement import (BATCH_CHARACTERS, MAX_SCOPE_CHARACTERS, MODES, PLACEHOLDER, STRENGTHS, batches, check_segment,
                         describe, failure_message, local_suggestions, needs_verification, prepare, semantic_failures,
                         text_hash, unmask)
from .writing_errors import WritingProviderError

MAX_SECTIONS = 20
SUMMARY_CHARACTERS = 12_000
VERIFY_LIMIT = 8


def _eligible(section):
    return section.get("body", "").strip() and section_role(section.get("title", "")) not in DETERMINISTIC


def plan(refine: dict, sections: list[dict], section_id: str | None) -> list[dict]:
    """Stages for one request: one per section for the whole manuscript, otherwise one for the selected range."""
    operation = refine["operation"]
    if refine["scope"] == "manuscript":
        chosen = [row for row in sections if _eligible(row)][:MAX_SECTIONS]
        if not chosen:
            raise WritingProviderError("manuscript_text_required")
        ranges = [(row, 0, len(row["body"])) for row in chosen]
    else:
        section = next((row for row in sections if row["id"] == section_id), None)
        if section is None:
            raise WritingProviderError("section_not_found")
        body = section.get("body", "")
        start, end = (0, len(body)) if refine["scope"] == "section" else (refine["start"], refine["end"])
        if not 0 <= start < end <= len(body) or not body[start:end].strip():
            raise WritingProviderError("selection_required")
        if operation == "synonyms" and not (start <= refine["target_start"] < refine["target_end"] <= end
                                            and refine["target_end"] - refine["target_start"] <= 80):
            raise WritingProviderError("synonym_target_required")
        ranges = [(section, start, end)]
    if sum(end - start for _, start, end in ranges) > MAX_SCOPE_CHARACTERS:
        raise WritingProviderError("refinement_scope_too_long")
    stages = []
    for section, start, end in ranges:
        size = end - start
        if operation == "summarize" and size > SUMMARY_CHARACTERS:
            raise WritingProviderError("summary_scope_too_long")
        calls = 1 if operation in {"synonyms", "summarize"} else max(1, -(-size // BATCH_CHARACTERS))
        if operation == "rewrite":
            calls += 1  # a possible verification of rewritten statements that cite sources
        stages.append({"role": "polish", "section": section["id"], "start": start, "end": end,
                       "hash": text_hash(section["body"][start:end]), "estimated_batches": calls})
    return stages


def _brief(refine):
    mode_label, mode_text = MODES[refine["mode"]]
    strength_label, strength_text = STRENGTHS[refine["strength"]]
    brief = f"Mode {mode_label}: {mode_text} Strength {strength_label}: {strength_text}"
    if refine["mode"] == "custom" and refine.get("instructions"):
        brief += " Author instructions (subject to every preservation rule): " + " ".join(refine["instructions"].split())[:600]
    return brief


async def refine_step(app, job, step, saved, agents, store):
    """Run one stage. Returns (artifact data, usage list). Provider failures propagate to the run's normal handling."""
    from .orchestra_runs import _evidence_batch, _save_cache, dispatch, source_profiles, verified_artifact
    from .originality_service import _embedder

    refine = job["request"]["refine"]
    operation = refine["operation"]
    project = saved["project"]
    section = next((row for row in project.get("sections", []) if row["id"] == step["section"]), None)
    base = {"kind": "refinement", "operation": operation, "mode": refine["mode"], "strength": refine["strength"],
            "scope": refine["scope"], "section_id": step["section"], "start": step["start"], "end": step["end"]}
    if section is None or step["end"] > len(section.get("body", "")) \
            or text_hash(section["body"][step["start"]:step["end"]]) != step["hash"]:
        return {**base, "status": "failed", "failures": [{"code": "scope_changed", "message": failure_message("scope_changed")}]}, []
    body = section["body"]
    claims = [row for row in project.get("claims", []) if row.get("sectionId") == section["id"]]
    segments, table, spans = prepare(body, step["start"], step["end"], refine.get("frozen") or [], claims)
    original = body[step["start"]:step["end"]]
    base.update(section_title=section.get("title", ""), base_hash=text_hash(body), original=original,
                protected=describe(spans), words_before=len(original.split()))
    event("REFINEMENT_REQUESTED", project_id=job["project"], run_id=job["_id"], operation=operation, mode=refine["mode"],
          strength=refine["strength"], scope=refine["scope"], protected_count=len(spans), segment_count=len(segments),
          batch_count=len(batches(segments)), retrieval="cited_passages" if operation == "rewrite" else "none")
    usage = []

    async def call(role, payload):
        result = await dispatch(store, job, agents, role, payload)
        usage.append(dict(agents.usage))
        return result

    def finish(data):
        failures = data.get("failures") or []
        event("REFINEMENT_VALIDATED", project_id=job["project"], run_id=job["_id"], operation=operation,
              outcome=data["status"], failure_codes=sorted({row["code"] for row in failures}),
              model_calls=sum(row.get("dispatch_count", 0) for row in usage))
        return data, usage

    if operation == "synonyms":
        target_start, target_end = refine["target_start"], refine["target_end"]
        if any(target_start < row.end + step["start"] and target_end > row.start + step["start"] for row in spans):
            return finish({**base, "status": "failed", "failures": [{"code": "protected_term",
                           "message": "This is protected research content, so CiteWise does not suggest synonyms for it."}]})
        target = body[target_start:target_end]
        sentence = next((row for row in segments if row.start <= target_start and target_end <= row.end), None)
        result = await call("synonyms", {"target": target, "sentence": sentence.masked if sentence else original})
        alternatives = [row for row in result["alternatives"] if row["text"].casefold() != target.casefold()
                        and not PLACEHOLDER.search(row["text"]) and not any(ch.isdigit() for ch in row["text"])]
        await _save_cache(agents)
        return finish({**base, "status": "proposed", "target": target, "target_start": target_start,
                       "target_end": target_end, "alternatives": alternatives})

    if operation == "summarize":
        result = await call("summarize", {"style": refine.get("summary_style") or "key_points",
                                          "segments": [{"id": row.id, "text": row.masked} for row in segments]})
        texts = [result["paragraph"], *result["points"]]
        used = {token for text in texts for token in (f"⟦{number}⟧" for number in PLACEHOLDER.findall(text))}
        failures = []
        if used - set(table):
            failures.append("protected_content_invented")
        if any(ch.isdigit() for text in texts for ch in PLACEHOLDER.sub("", text)):
            failures.append("new_number")  # every number in the source text is a placeholder
        if failures:
            agents.cache_write = None
            return finish({**base, "status": "failed",
                           "failures": [{"code": code, "message": failure_message(code)} for code in failures]})
        await _save_cache(agents)
        return finish({**base, "status": "proposed", "summary_style": refine.get("summary_style") or "key_points",
                       "summary": unmask(result["paragraph"], table), "points": [unmask(row, table) for row in result["points"]]})

    if operation == "proofread":
        suggestions, dropped = [], 0
        by_id = {row.id: row for row in segments}
        for group in batches(segments):
            result = await call("proofread", {"segments": [{"id": row.id, "text": row.masked} for row in group]})
            for row in result["suggestions"]:
                segment = by_id.get(row["segment_id"])
                if (segment is None or PLACEHOLDER.search(row["original"] + row["replacement"])
                        or row["original"] not in segment.text or row["original"] == row["replacement"]):
                    dropped += 1
                    continue
                start = segment.start + segment.text.index(row["original"])
                suggestions.append({"start": start, "end": start + len(row["original"]), "original": row["original"],
                                    "replacement": row["replacement"], "category": row["category"],
                                    "severity": row["severity"], "explanation": row["explanation"], "origin": "model"})
            await _save_cache(agents)
        rules = [{**row, "start": row["start"] + step["start"], "end": row["end"] + step["start"]}
                 for row in local_suggestions(original, refine.get("frozen") or [])]
        merged = sorted(rules + [row for row in suggestions if not any(
            row["start"] < other["end"] and row["end"] > other["start"] for other in rules)], key=lambda row: row["start"])
        for index, row in enumerate(merged, 1):
            row["id"] = f"g{index}"
            row["sentence"] = next((segment.text for segment in segments if segment.start <= row["start"] < segment.end), "")
        return finish({**base, "status": "proposed", "suggestions": merged, "dropped_suggestions": dropped})

    # Rewrite in one of the writing modes.
    brief = _brief(refine)
    refined, failures = {}, []
    all_tokens = set(table)
    for group in batches(segments):
        result = await call("polish", {"mode": MODES[refine["mode"]][0], "strength": STRENGTHS[refine["strength"]][0],
                                       "brief": brief, "segments": [{"id": row.id, "text": row.masked} for row in group]})
        returned = [row["id"] for row in result["segments"]]
        if sorted(returned) != sorted(row.id for row in group):
            agents.cache_write = None
            failures.append({"code": "segments_mismatch", "segment": None, "detail": ""})
            break
        group_failures = []
        for row in result["segments"]:
            segment = next(item for item in group if item.id == row["id"])
            refined[row["id"]] = row["text"]
            group_failures += check_segment(segment, row["text"], refine["mode"], refine["strength"], all_tokens)
        if group_failures:
            agents.cache_write = None
            failures += group_failures
        else:
            await _save_cache(agents)
    pairs = [(segment, refined[segment.id]) for segment in segments if segment.id in refined]
    semantic = {"status": "not_run"}
    if not failures:
        embed = _embedder(getattr(app.state, "ingestion_service", None))
        semantic_rows, semantic = await run_in_threadpool(semantic_failures, pairs, refine["mode"], refine["strength"], embed)
        failures += semantic_rows

    changed_claims = []
    verification = {"status": "not_needed"}
    texts = {segment.id: unmask(refined.get(segment.id, segment.masked), table) for segment in segments}
    for segment in segments:
        if segment.id in refined and refined[segment.id] != segment.masked:
            for claim_id in segment.claim_ids:
                claim = next(row for row in claims if row["id"] == claim_id)
                changed_claims.append({"id": claim_id, "before": claim["text"], "after": texts[segment.id],
                                       "status": "Not checked", "previous_status": claim.get("status")})
    if not failures and needs_verification(refine["mode"], refine["strength"], segments, refined):
        checkable = [row for row in changed_claims
                     if claim_passages(next(claim for claim in claims if claim["id"] == row["id"]))][:VERIFY_LIMIT]
        if checkable:
            originals = [next(claim for claim in claims if claim["id"] == row["id"]) for row in checkable]
            _, evidence, cited = _evidence_batch(originals)
            alias_of = {row["id"]: f"k{index}" for index, row in enumerate(checkable, 1)}
            pseudo = {"evidence": evidence, "claims": [{"claim_id": alias_of[row["id"]], "text": row["after"],
                                                        "status": "Not checked", "passages": cited[row["id"]], "support": []}
                                                       for row in checkable]}
            reviewed = await call("verify", {"claims": [{"claim_id": row["claim_id"], "text": row["text"],
                                                         "passages": row["passages"]} for row in pseudo["claims"]],
                                             "passages": [{"id": row["alias"], "text": row["text"]} for row in evidence]})
            checked = verified_artifact(pseudo, reviewed, guard_relevance=getattr(agents.transport, "name", None) == "Ollama",
                                        tolerant=True, profiles=source_profiles(project))
            statuses = {row["claim_id"]: row for row in checked["claims"]}
            for row in checkable:
                result = statuses.get(alias_of[row["id"]], {})
                row["status"] = result.get("status", "Not checked")
                if row["status"] in {"Unsupported", "Conflicting"}:
                    failures.append({"code": "claim_not_supported", "segment": None, "detail": row["id"]})
            verification = {"status": "checked", "claims": len(checkable),
                            "supported": sum(row["status"] == "Supported" for row in checkable)}
            if not any(row["code"] == "claim_not_supported" for row in failures):
                await _save_cache(agents)
        else:
            verification = {"status": "no_cited_passages"}
    elif changed_claims:
        verification = {"status": "deferred"}  # light edits: statements are re-checked by final verification

    refined_text = "".join(texts[segment.id] + segment.gap for segment in segments)
    leading = original[:len(original) - len(original.lstrip())]
    refined_text = leading + refined_text
    for row in failures:
        row["message"] = failure_message(row["code"])
    return finish({**base, "status": "failed" if failures else "proposed", "refined": refined_text,
                   "words_after": len(refined_text.split()),
                   "segments": [{"id": segment.id, "start": segment.start, "end": segment.end, "before": segment.text,
                                 "after": texts[segment.id], "changed": texts[segment.id] != segment.text,
                                 "claim_ids": segment.claim_ids} for segment in segments],
                   "claims": changed_claims, "failures": failures,
                   "checks": {"protected": "failed" if any(row["code"].startswith("protected") for row in failures) else "passed",
                              "semantic": semantic, "verification": verification},
                   "generated_claims": sum(1 for row in claims if row.get("origin") == GENERATED)})
