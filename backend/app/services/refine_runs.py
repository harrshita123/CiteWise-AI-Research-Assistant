"""Refine & Polish runs: plan bounded stages and turn one model response into a checked proposal.

A refinement run never saves manuscript text. Its result is a proposal artifact (rewrite, proofreading suggestions,
synonyms or a summary) that the author reviews; text changes only through the apply endpoint after approval.
"""
from __future__ import annotations

import asyncio
import re

from starlette.concurrency import run_in_threadpool

from ..telemetry import event
from .manuscript_engine import GENERATED, claim_passages
from .manuscript_plan import DETERMINISTIC, section_role
from .refinement import (change_level, WRITING_LIMITATIONS, compare_writing, mode_compliance,
                         BATCH_CHARACTERS, PROOFREAD_CHARACTERS, MAX_SCOPE_CHARACTERS, MODES, PLACEHOLDER, PLACEHOLDER_ARTIFACT, STRENGTHS, batches, check_segment,
                         describe, failure_message, local_suggestions, needs_verification, new_numbers, prepare, protected_changes, semantic_failures,
                         text_hash, unmask)
from .writing_errors import WritingProviderError

MAX_SECTIONS = 20
SUMMARY_CHARACTERS = 12_000
VERIFY_LIMIT = 8


# The local meaning check normally takes well under a second; it never holds a run longer than this.
SEMANTIC_TIMEOUT_SECONDS = 20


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
        limit = PROOFREAD_CHARACTERS if operation == "proofread" else BATCH_CHARACTERS
        calls = 1 if operation in {"synonyms", "summarize"} else max(1, -(-size // limit))
        if operation == "rewrite" and refine["mode"] == "grammar":
            calls = 0
        elif operation == "rewrite":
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


async def refine_step(app, job, step, saved, agents, store, progress=None):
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
        from anyio import from_thread
        from ..providers.ollama_studio import studio_inference_started
        phase = "verifying" if role == "verify" else "checking_availability"
        if progress:
            await progress(phase)
        marker = studio_inference_started.set(
            (lambda stage: from_thread.run(progress, "verifying" if role == "verify" else stage))
            if progress else None)
        try:
            result = await dispatch(store, job, agents, role, payload)
        finally:
            studio_inference_started.reset(marker)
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
        alternatives = []
        context = body[sentence.start:sentence.end] if sentence else original
        offset = target_start - (sentence.start if sentence else step["start"])
        for row in result["alternatives"]:
            text = row["text"].strip()
            if (not text or text.casefold() in {"none", "n/a", target.casefold()} or PLACEHOLDER_ARTIFACT.search(text) or any(ch.isdigit() for ch in text)
                    or not _same_form(target, text)):
                continue
            if any(text.casefold() == row["text"].casefold() for row in alternatives):
                continue  # seen live: the same alternative twice
            preview = context[:offset] + _match_case(target, text) + context[offset + len(target):]
            if compare_writing(context, preview)["introduced"]:
                continue  # the sentence would no longer be grammatical with this word
            alternatives.append({"text": _match_case(target, text), "note": row.get("note", ""), "preview": preview})
        await _save_cache(agents)
        return finish({**base, "status": "proposed", "target": target, "target_start": target_start,
                       "target_end": target_end, "alternatives": alternatives})

    if operation == "summarize":
        # One passage and a word budget, not numbered sentences: given sentences, a small model returned one "point"
        # per sentence (the whole passage). About a third of the length, two to five points.
        words_in = len(original.split())
        max_words = max(25, round(words_in * .35))
        max_points = min(5, max(2, -(-len(segments) // 3)))
        result = await call("summarize", {"style": refine.get("summary_style") or "key_points", "max_words": max_words,
                                          "max_points": max_points,
                                          "passage": " ".join(row.masked for row in segments)})
        result["points"] = result["points"][:max_points]
        # A list marker ("1.", "2)") is layout, not a value from the text.
        result["points"] = [_ENUMERATOR.sub("", row) for row in result["points"]]
        texts = [result["paragraph"], *result["points"]]
        failures = []
        for text in texts:
            tokens = PLACEHOLDER.findall(text)
            if set(tokens) - set(table) or PLACEHOLDER_ARTIFACT.search(PLACEHOLDER.sub("", text)):
                failures.append({"code": "protected_content_invented"})
            if len(tokens) != len(set(tokens)):
                failures.append({"code": "protected_content_changed"})
        # A number may be written out instead of copied as a marker (seen live: "1.0" from "less than 1.0"); only a value
        # that is not in the original passage is new.
        known_numbers = set(re.findall(r"\d[\d.,]*\d|\d", original))
        added = sorted({match.rstrip(".,") for text in texts for match in re.findall(r"\d[\d.,]*", PLACEHOLDER.sub("", text))}
                       - known_numbers)
        if added:
            failures.append({"code": "new_number", "detail": ", ".join(added[:6])})
        # Repeating the passage is not summarizing it (seen live: every sentence returned as a "key point").
        words_out = sum(len(PLACEHOLDER.sub(" x ", text).split()) for text in texts)
        if not words_out or (words_in >= 40 and words_out > .75 * words_in):
            failures.append({"code": "summary_not_shorter", "detail": f"{words_out} of {words_in} words"})
        if failures:
            agents.cache_write = None
            return finish({**base, "status": "failed",
                           "failures": [{**row, "message": failure_message(row["code"])} for row in failures]})
        await _save_cache(agents)
        return finish({**base, "status": "proposed", "summary_style": refine.get("summary_style") or "key_points",
                       "summary": unmask(result["paragraph"], table), "points": [unmask(row, table) for row in result["points"]]})

    if operation == "rewrite" and refine["mode"] == "grammar":
        if progress:
            await progress("checking_grammar")
        frozen = refine.get("frozen") or []
        # Notes without an automatic correction (sentence length, passive voice) are shown in Grammar Check,
        # never spliced into the text.
        suggestions = [row for row in local_suggestions(original, frozen) if row["replacement"] is not None]
        rows = []
        for segment in segments:
            start, end = segment.start, segment.end
            cleaned = segment.text
            adjustment = 0
            last_end = start
            for item in suggestions:
                left, right = item["start"] + step["start"], item["end"] + step["start"]
                if left < last_end or right > end:
                    continue
                replacement = item["replacement"]
                offset = start - adjustment
                cleaned = cleaned[:left-offset] + replacement + cleaned[right-offset:]
                adjustment += len(replacement) - (right - left)
                last_end = right
            if protected_changes(segment.text, cleaned, frozen) or new_numbers(segment.text, cleaned) \
                    or compare_writing(segment.text, cleaned, frozen)["introduced"]:
                cleaned = segment.text
            rows.append({"id": segment.id, "start": start, "end": end, "before": segment.text, "after": cleaned,
                         "changed": cleaned != segment.text, "claim_ids": segment.claim_ids})
        polished = original
        for row in reversed(rows):
            left, right = row["start"] - step["start"], row["end"] - step["start"]
            polished = polished[:left] + row["after"] + polished[right:]
        writing = compare_writing(original, polished, frozen)
        writing.update(status="issues_remain" if writing["remaining"] else "passed", limitations=WRITING_LIMITATIONS)
        if progress:
            await progress("preparing_proposal")
        return finish({**base, "status": "proposed", "refined": polished, "segments": rows,
                       "words_after": len(polished.split()), "claims": [],
                       "checks": {"protected": "passed", "writing": writing,
                                  "semantic": {"status": "not_run"}, "verification": {"status": "not_needed"}}})

    if operation == "proofread":
        if progress:
            await progress("checking_grammar")
        suggestions, dropped = [], 0
        by_id = {row.id: row for row in segments}
        for group in batches(segments, PROOFREAD_CHARACTERS):
            result = await call("proofread", {"segments": [{"id": row.id, "text": row.masked} for row in group]})
            for row in result["suggestions"]:
                segment = by_id.get(row["segment_id"])
                explanation = row.get("explanation") or ""
                # A reply that ignores the requested format (seen live: "Original: ... Severity: High") is not trusted.
                if (len(explanation.split()) > 16 or re.search(r"\b(?:original|replacement|severity)\s*:", explanation, re.I)
                        or segment is None or PLACEHOLDER_ARTIFACT.search(row["original"] + row["replacement"])
                        or row["original"] not in segment.text or row["original"] not in segment.masked
                        or row["original"] == row["replacement"]):
                    dropped += 1
                    continue
                # A correction must leave the sentence better: no new writing error, and no change to a qualifier,
                # negation, limitation or protected content (checked as a minimal grammar edit).
                fixed = segment.masked.replace(row["original"], row["replacement"], 1)
                if (compare_writing(segment.masked, fixed, refine.get("frozen") or [])["introduced"]
                        or check_segment(segment, fixed, "grammar", "minimal", table)):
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
        if progress:
            await progress("preparing_proposal")
        return finish({**base, "operation": "proofread", "status": "proposed",
                       "suggestions": merged, "dropped_suggestions": dropped})

    # Rewrite in one of the writing modes.
    brief = _brief(refine)
    refined, attempted, failures = {}, {}, []
    all_tokens = table
    for group in batches(segments):
        payload = {"mode": MODES[refine["mode"]][0], "strength": STRENGTHS[refine["strength"]][0],
                   "brief": brief, "segments": [{"id": row.id, "text": row.masked} for row in group]}
        if refine.get("attempt"):
            # Another version or a retry: a separate cached result and a varied sample, not the same reply again.
            payload["variant"] = refine["attempt"]
        result = await call("polish", payload)
        returned = [row["id"] for row in result["segments"]]
        if sorted(returned) != sorted(row.id for row in group):
            agents.cache_write = None
            failures.append({"code": "segments_mismatch", "segment": None, "detail": ""})
            break
        group_failures = []
        for row in result["segments"]:
            segment = next(item for item in group if item.id == row["id"])
            attempted[row["id"]] = row["text"]
            rejected = check_segment(segment, row["text"], refine["mode"], refine["strength"], all_tokens)
            group_failures.extend(rejected)
            if not any(failure["code"].startswith("protected_content_") for failure in rejected):
                refined[row["id"]] = row["text"]
        if group_failures:
            agents.cache_write = None
            failures += group_failures
        else:
            await _save_cache(agents)
    if progress:
        await progress("checking_grammar")
    texts = {segment.id: unmask(refined.get(segment.id, segment.masked), table) for segment in segments}
    frozen = refine.get("frozen") or []
    introduced, remaining = [], []
    for segment in segments:
        if texts[segment.id] == segment.text:
            remaining += [{**row, "segment": segment.id} for row in compare_writing(segment.text, segment.text, frozen)["remaining"]]
            continue
        review = compare_writing(segment.text, texts[segment.id], frozen)
        remaining += [{**row, "segment": segment.id} for row in review["remaining"]]
        for row in review["introduced"]:
            introduced.append({**row, "segment": segment.id})
            if row["severity"] == "error":
                failures.append({"code": "writing_error_introduced", "segment": segment.id,
                                 "detail": f"{row['excerpt']}: {row['explanation']}"})

    # A failure tied to one sentence holds back only that sentence; a failure of the whole reply (wrong segments,
    # mode not followed) refuses the proposal. Held-back sentences keep the author's wording.
    whole = lambda: any(not row.get("segment") for row in failures)
    held = lambda: {row["segment"] for row in failures if row.get("segment")}
    semantic = {"status": "not_run"}
    if not whole():
        if progress:
            await progress("verifying")
        embed = _embedder(getattr(app.state, "ingestion_service", None))
        pairs = [(segment, refined[segment.id]) for segment in segments if segment.id in refined and segment.id not in held()]
        try:
            semantic_rows, semantic = await asyncio.wait_for(
                run_in_threadpool(semantic_failures, pairs, refine["mode"], refine["strength"], embed), SEMANTIC_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            # Never wait indefinitely: the proposal is offered with the meaning check marked as not run, and the author
            # is told to review each change. Protected content, writing and source checks still apply.
            semantic_rows, semantic = [], {"status": "timeout"}
            event("refine_semantic_check", project_id=job["project"], run_id=job["_id"], outcome="timeout",
                  timeout_seconds=SEMANTIC_TIMEOUT_SECONDS)
        failures += semantic_rows

    def changed_claims_of(usable):
        rows = []
        for segment in segments:
            if segment.id in usable and usable[segment.id] != segment.masked:
                for claim_id in segment.claim_ids:
                    claim = next(row for row in claims if row["id"] == claim_id)
                    rows.append({"id": claim_id, "before": claim["text"], "after": texts[segment.id],
                                 "status": "Not checked", "previous_status": claim.get("status")})
        return rows

    usable = {sid: text for sid, text in refined.items() if sid not in held()}
    changed_claims = changed_claims_of(usable)
    verification = {"status": "not_needed"}
    if not whole() and needs_verification(refine["mode"], refine["strength"], segments, usable):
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
                    claim = next(item for item in claims if item["id"] == row["id"])
                    segment_id = next((segment.id for segment in segments if row["id"] in segment.claim_ids), None)
                    failures.append({"code": "claim_not_supported", "segment": segment_id, "detail": row["status"].lower(),
                                     "evidence": {"quote": (claim.get("passage") or "")[:400], "locator": claim.get("locator"),
                                                  "source_id": claim.get("sourceId")}})
            verification = {"status": "checked", "claims": len(checkable),
                            "supported": sum(row["status"] == "Supported" for row in checkable)}
            if not any(row["code"] == "claim_not_supported" for row in failures):
                await _save_cache(agents)
        else:
            verification = {"status": "no_cited_passages"}
    elif changed_claims:
        verification = {"status": "deferred"}  # light edits: statements are re-checked by final verification

    held_back, proposed_texts = [], dict(texts)
    for segment in segments:
        if segment.id in held():
            reasons = [row for row in failures if row.get("segment") == segment.id]
            reply = attempted.get(segment.id, "")
            # A refused reply is shown only when its markers restore exactly; a broken or unknown marker shows nothing.
            readable = not PLACEHOLDER_ARTIFACT.search(PLACEHOLDER.sub("", reply)) and all(token in table for token in PLACEHOLDER.findall(reply))
            held_back.append({"segment": segment.id, "before": segment.text, "after": unmask(reply, table) if readable else "",
                              "codes": sorted({row["code"] for row in reasons})})
            texts[segment.id] = segment.text
    kept_claims = {row["id"] for row in changed_claims_of({sid: text for sid, text in refined.items() if sid not in held()})}
    changed_claims = [row for row in changed_claims if row["id"] in kept_claims]
    joined_before = "".join(segment.text + segment.gap for segment in segments)
    joined_after = "".join(texts[segment.id] + segment.gap for segment in segments)
    compliance = mode_compliance(joined_before, joined_after, refine["mode"])
    if compliance["status"] == "failed":
        failures.append({"code": "mode_not_followed", "segment": None, "detail": compliance["detail"]})
    writing = {"status": "failed" if any(row["severity"] == "error" and row["segment"] not in held() for row in introduced) else
               "issues_remain" if remaining or introduced else "passed",
               "introduced": [row for row in introduced if row["segment"] not in held()][:20], "remaining": remaining[:20],
               "mode": compliance, "limitations": WRITING_LIMITATIONS}
    partial = bool(failures) and not whole() and any(texts[segment.id] != segment.text for segment in segments)
    if failures and not partial:
        texts = proposed_texts  # a refused proposal shows what was refused, next to the original

    if progress:
        await progress("preparing_proposal")
    refined_text = "".join(texts[segment.id] + segment.gap for segment in segments)
    leading = original[:len(original) - len(original.lstrip())]
    refined_text = leading + refined_text
    for row in failures:
        row["message"] = failure_message(row["code"])
        # Protected-content details name the item itself, never an internal placeholder.
        if row.get("detail") and PLACEHOLDER.fullmatch(row["detail"]):
            row["detail"] = table.get(row["detail"], "")
    return finish({**base, "status": "proposed" if not failures or partial else "failed", "refined": refined_text,
                   "words_after": len(refined_text.split()), "change": change_level(original, refined_text),
                   "attempt": refine.get("attempt", 0), "partial": partial, "held_back": held_back,
                   "segments": [{"id": segment.id, "start": segment.start, "end": segment.end, "before": segment.text,
                                 "after": texts[segment.id], "changed": texts[segment.id] != segment.text,
                                 "claim_ids": segment.claim_ids} for segment in segments],
                   "claims": changed_claims, "failures": failures,
                   "checks": {"protected": "failed" if any(row["code"].startswith("protected") for row in failures) else "passed",
                              "semantic": semantic, "verification": verification, "writing": writing},
                   "generated_claims": sum(1 for row in claims if row.get("origin") == GENERATED)})


_FORMS = (("ing", "ing"), ("ed", "ed"), ("ly", "ly"))


_ENUMERATOR = re.compile(r"^\s*(?:\d{1,2}[.)]|[-•*])\s+")


def _same_form(target: str, alternative: str) -> bool:
    """A one-word alternative keeps the target's inflection (-ing, -ed, -ly, plural -s) so the sentence stays grammatical."""
    if " " in target.strip() or " " in alternative.strip():
        return True
    low, alt = target.casefold(), alternative.casefold()
    for suffix, _ in _FORMS:
        if low.endswith(suffix) != alt.endswith(suffix) and len(low) > len(suffix) + 2:
            return False
    plural = low.endswith("s") and not low.endswith(("ss", "us", "is"))
    return plural == (alt.endswith("s") and not alt.endswith(("ss", "us", "is"))) or len(low) <= 3


def _match_case(target: str, text: str) -> str:
    return text[:1].upper() + text[1:] if target[:1].isupper() and not text[:1].isupper() else text
