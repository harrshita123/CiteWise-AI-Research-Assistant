"""Quality-preserving acceptance gate for originality revisions (deterministic; optional local embeddings).

A rewrite is accepted only when it keeps what the earlier version established: its supported statements, their
numbers and units, method and named terms, the sources they were attributed to, the section's completeness and, when
the local embedding model is available, the meaning of each supported finding. A lower similarity percentage never
compensates for lost evidence; a rejected rewrite is rolled back and the preserved facts go into the next attempt.
"""
from __future__ import annotations

import math
import re

SUPPORTED = {"Supported"}
SUPPORTING = {"Supported", "Partially supported"}
# Thresholds of the example gate; they are deliberately strict because they protect verified content.
GATE = {"min_word_share": 0.6, "min_supported_share": 0.8, "min_term_share": 0.75, "min_source_share": 0.75,
        "min_meaning_share": 0.75, "meaning_cosine": 0.6, "min_words_for_length_check": 30, "preserve_limit": 8}

_NUMBER = re.compile(r"(?<![\w.])([+\-−]?\d+(?:[.,]\d+)*(?:\s?[-–]\s?\d+(?:[.,]\d+)*)?)\s?(%|percent|x\b|×|times\b|[a-zA-Zµ]{1,12}\b)?")
_UNITS = {"%", "percent", "x", "×", "times", "ms", "s", "min", "h", "d", "kg", "g", "mg", "ml", "l", "cm", "mm", "m", "km",
          "k", "m", "b", "gb", "mb", "hz", "khz", "mhz", "kcal", "bpm", "y", "yr", "yrs", "wk", "wks", "days", "weeks", "years"}
_TERM = re.compile(r"\b(?:[A-Z][a-z]*[A-Z][A-Za-z0-9]*|[A-Z]{2,}[a-z0-9]*|[A-Za-z]+(?:-[A-Za-z0-9]+)+|[A-Z][a-z]+\d+)\b")
_COMMON_HYPHENATED = {"long-term", "short-term", "well-known", "so-called", "high-quality", "low-quality", "large-scale",
                      "small-scale", "real-world", "state-of-the-art", "follow-up", "up-to-date"}
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(])")


_UNIT_ALIASES = {"percent": "%", "×": "x", "times": "x", "week": "weeks", "wk": "weeks", "wks": "weeks",
                 "year": "years", "yr": "years", "yrs": "years", "day": "days", "step": "steps", "steps": "steps",
                 "minute": "min", "minutes": "min", "hour": "h", "hours": "h", "second": "s", "seconds": "s",
                 "participant": "participants", "participants": "participants"}


def words(text: str) -> int:
    return len(str(text or "").split())


def numbers(text: str) -> set[str]:
    """Numeric values with their unit when one follows ("98-99%", "30x", "12 weeks"), normalised."""
    found = set()
    for value, unit in _NUMBER.findall(str(text or "")):
        number = re.sub(r"\s", "", value).replace("–", "-").replace("−", "-").replace(",", "")
        unit = (unit or "").casefold()
        found.add(number + _UNIT_ALIASES.get(unit, unit if unit in _UNITS else ""))
    return found


def number_present(value: str, text: str) -> bool:
    return value in numbers(text)


def terms(text: str) -> set[str]:
    return {term.casefold() for term in _TERM.findall(str(text or "")) if term.casefold() not in _COMMON_HYPHENATED
            and len(term) > 2}


def sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE.split(str(text or "")) if part.strip()]


def present_claims(body: str, claims: list[dict], section_id: str, statuses=SUPPORTING) -> list[dict]:
    return [claim for claim in claims if claim.get("sectionId") == section_id and claim.get("status") in statuses
            and claim.get("text") and claim["text"] in (body or "")]


def preserve_list(body: str, claims: list[dict], section_id: str, limit: int | None = None) -> list[dict]:
    """The supported findings a rewrite must keep, with their numbers, terms, source and evidence passages (bounded)."""
    rows = sorted(present_claims(body, claims, section_id), key=lambda claim: claim.get("status") != "Supported")
    return [{"text": claim["text"][:300], "numbers": sorted(numbers(claim["text"])), "source_id": claim.get("sourceId"),
             "passages": list(claim.get("passageIds") or ([claim["passageId"]] if claim.get("passageId") else []))[:3]}
            for claim in rows[: limit or GATE["preserve_limit"]]]


def _share(kept: int, total: int) -> float:
    return 1.0 if not total else kept / total


def assess(section_id: str, before_body: str, before_claims: list[dict], after_body: str, after_claims: list[dict],
           embed=None, gate: dict | None = None) -> dict:
    """Compare the earlier and the revised section. Returns the decision, every check and what was lost."""
    gate = {**GATE, **(gate or {})}
    before_support = present_claims(before_body, before_claims, section_id)
    after_support = present_claims(after_body, after_claims, section_id)
    before_full = [claim for claim in before_support if claim.get("status") in SUPPORTED]
    after_full = [claim for claim in after_support if claim.get("status") in SUPPORTED]
    checks, lost = {}, {}

    before_words, after_words = words(before_body), words(after_body)
    length_ok = (after_words > 0 or before_words == 0) and (
        before_words < gate["min_words_for_length_check"] or after_words >= gate["min_word_share"] * before_words)
    checks["completeness"] = {"passed": length_ok, "words_before": before_words, "words_after": after_words}

    needed_full = math.ceil(gate["min_supported_share"] * len(before_full))
    needed_any = math.ceil(gate["min_supported_share"] * len(before_support))
    checks["supported_claims"] = {"passed": len(after_full) >= needed_full and len(after_support) >= needed_any,
                                  "supported_before": len(before_full), "supported_after": len(after_full),
                                  "supporting_before": len(before_support), "supporting_after": len(after_support)}

    required_numbers = sorted({value for claim in before_support for value in numbers(claim["text"])})
    missing_numbers = [value for value in required_numbers if not number_present(value, after_body)]
    checks["numbers"] = {"passed": not missing_numbers, "required": len(required_numbers), "missing": len(missing_numbers)}
    if missing_numbers:
        lost["numbers"] = missing_numbers

    required_terms = sorted({term for claim in before_support for term in terms(claim["text"])})
    after_terms = terms(after_body)
    missing_terms = [term for term in required_terms if term not in after_terms]
    checks["method_terms"] = {"passed": _share(len(required_terms) - len(missing_terms), len(required_terms)) >= gate["min_term_share"],
                              "required": len(required_terms), "missing": len(missing_terms)}
    if missing_terms:
        lost["terms"] = missing_terms

    sources_before = {claim.get("sourceId") for claim in before_support if claim.get("sourceId")}
    sources_after = {claim.get("sourceId") for claim in after_claims if claim.get("sectionId") == section_id
                     and claim.get("status") in SUPPORTING and claim.get("text") in (after_body or "")}
    kept_sources = len(sources_before & sources_after)
    checks["attribution"] = {"passed": _share(kept_sources, len(sources_before)) >= gate["min_source_share"],
                             "sources_before": len(sources_before), "sources_kept": kept_sources}
    if sources_before - sources_after:
        lost["sources"] = sorted(sources_before - sources_after)

    if embed is not None and before_support and sentences(after_body):
        revised = sentences(after_body)
        try:
            vectors = embed([claim["text"] for claim in before_support] + revised)
        except Exception:
            vectors = None
        if vectors:
            originals, candidates = vectors[:len(before_support)], vectors[len(before_support):]
            covered, uncovered = 0, []
            for claim, vector in zip(before_support, originals):
                best = max(sum(a * b for a, b in zip(vector, other)) for other in candidates)
                if best >= gate["meaning_cosine"]:
                    covered += 1
                else:
                    uncovered.append(claim["text"][:200])
            checks["meaning"] = {"passed": _share(covered, len(before_support)) >= gate["min_meaning_share"],
                                 "findings": len(before_support), "covered": covered}
            if uncovered:
                lost["findings"] = uncovered
    accepted = all(row["passed"] for row in checks.values())
    return {"section": section_id, "accepted": accepted, "checks": checks, "lost": lost,
            "failed": [name for name, row in checks.items() if not row["passed"]]}
