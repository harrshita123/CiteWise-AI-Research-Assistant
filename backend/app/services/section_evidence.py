"""Evidence-first section preparation for the local writer (no model call).

Before a section is drafted, its ranked passages are reduced to the complete source statements that serve the
section, statements other sections already rely on are set aside, and a small writing plan groups the remaining
findings into paragraphs. The writer still cites passage IDs, and verification still checks every statement against
the full stored passage, so this changes what the writer reads, never what verification checks.

Everything here is driven by the section's role, the research questions and the passages themselves; nothing is
specific to a topic or discipline.
"""
import re

from .claim_verification import _proposition_terms
from .literature_matrix import rejected
from .manuscript_engine import LIMITATION_CUE

FINDINGS_PER_PASSAGE = 3
FINDING_CHARS = 320
LEDGER_ITEMS = 12
LEDGER_CHARS = 110
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\[“\"])")
_NOT_A_FINDING = {"bibliography", "affiliation", "author_list", "administrative_text", "title_case_heading_or_citation", "glued_heading"}
_HEADER = re.compile(r"^\s*(?:abstract|keywords?|introduction|background|methods?|results|discussion|conclusions?|references|"
                     r"article history|received|accepted|citation|copyright|funding|figure \d|table \d)\b", re.I)
_FUTURE = re.compile(r"\b(?:future (?:research|work|studies)|further (?:research|studies|work)|remain\w* (?:unclear|unknown|"
                     r"uncertain)|not (?:yet )?(?:known|clear|established)|gaps?|needs? (?:to|for)|should be (?:explored|investigated|"
                     r"examined)|little (?:is known|evidence|information))\b", re.I)


def _terms(text):
    return _proposition_terms(text or "")


def source_statements(text):
    """Complete statements of a passage that can be reported as findings (no headers, reference entries or cut-off
    fragments)."""
    rows = []
    for sentence in _SENTENCE.split(" ".join((text or "").split())):
        sentence = sentence.strip()
        if (len(sentence) < 40 or len(sentence) > 600 or not re.search(r'[.!?][)"”\]]*$', sentence)
                or _HEADER.match(sentence) or rejected(sentence) in _NOT_A_FINDING):
            continue
        rows.append(sentence)
    return rows


def ledger(project, exclude_section=None):
    """What other sections already state: their kept, evidence-backed statements (short), newest last."""
    bodies = {row["id"]: row.get("body", "") for row in project.get("sections", [])}
    kept = [claim for claim in project.get("claims", []) if claim.get("sectionId") != exclude_section and claim.get("text")
            and claim.get("status") in {"Supported", "Partially supported", "Not checked"}
            and claim["text"] in bodies.get(claim.get("sectionId"), "")]
    return [claim["text"][:LEDGER_CHARS] for claim in kept][-LEDGER_ITEMS:]


def _used_statements(project, exclude_section=None):
    """Source statements that statements in other sections already rest on (their supporting quotes)."""
    return {" ".join(claim["supportingQuote"].split()) for claim in project.get("claims", [])
            if claim.get("sectionId") != exclude_section and claim.get("supportingQuote")}


def section_findings(evidence, focus, purpose, project, section_id, *, minimum=4):
    """Select, per passage, the statements that serve this section, best first.

    Returns ``(passages, findings)``: ``passages`` keep the writer's passage shape (id, text, work …) but their text
    holds only the selected statements; ``findings`` lists (alias, statement) in relevance order."""
    wanted = _terms(focus)
    used = _used_statements(project, section_id)
    scored = []
    for order, row in enumerate(evidence):
        statements = source_statements(row.get("text", ""))
        for index, sentence in enumerate(statements):
            shared = len(wanted & _terms(sentence))
            cue = (purpose in {"limitations"} and bool(LIMITATION_CUE.search(sentence))) or \
                  (purpose in {"gaps"} and bool(_FUTURE.search(sentence) or LIMITATION_CUE.search(sentence)))
            reused = " ".join(sentence.split()) in used
            # Higher is better: purpose cue, relevance to the section, earlier ranked passage, earlier sentence.
            scored.append(((cue, not reused, shared, -order, -index), row, sentence, reused))
    scored.sort(key=lambda item: item[0], reverse=True)
    fresh = [item for item in scored if not item[3]]
    # Statements other sections already rely on are offered only when too few fresh ones remain.
    chosen = fresh if len(fresh) >= minimum else scored
    per_passage, findings = {}, []
    for _, row, sentence, _ in chosen:
        bucket = per_passage.setdefault(row["alias"], [])
        if len(bucket) < FINDINGS_PER_PASSAGE:
            bucket.append(sentence[:FINDING_CHARS])
            findings.append((row["alias"], sentence[:FINDING_CHARS]))
    passages = []
    for row in evidence:
        if row["alias"] in per_passage:
            # Keep the source order of the selected statements inside the passage.
            text = " ".join(sorted(per_passage[row["alias"]], key=lambda s: row["text"].find(s[:60])))
            passages.append({**row, "text": text})
    return passages, findings


def writing_plan(findings, evidence, purpose, paragraphs=3):
    """Group findings into a few paragraph points by passage ID. A comparison point always pairs two sources."""
    source_of = {row["alias"]: row.get("paper_id") or row.get("source_id") for row in evidence}
    order = list(dict.fromkeys(alias for alias, _ in findings))
    if not order:
        return []
    if purpose == "comparative":
        by_source = {}
        for alias in order:
            by_source.setdefault(source_of.get(alias), []).append(alias)
        sources = [ids for ids in by_source.values() if ids]
        plan = []
        for index in range(min(paragraphs, max(0, len(sources) - 1))):
            left, right = sources[index], sources[index + 1]
            plan.append({"point": "compare", "passages": [left[0], right[0]]})
        return plan
    size = max(1, -(-len(order) // paragraphs))
    point = {"limitations": "limitation", "gaps": "open question", "discussion": "interpret", "introduction": "context",
             "background": "context"}.get(purpose, "develop")
    return [{"point": point, "passages": order[index:index + size]} for index in range(0, len(order), size)][:paragraphs]


def sentence_target_for(findings, default):
    """Never ask for more sentences than there are usable findings: unsupported filler is rejected anyway."""
    usable = len(findings)
    low = re.match(r"(\w+) to (\w+)", default or "")
    words = {"four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    if not low or usable >= words.get(low.group(1), 0):
        return default
    return f"{max(2, usable - 1)} to {max(2, usable)}"
