"""Refine & Polish: deterministic parts of author-requested writing refinement. No model calls in this module.

Protected research content (citations, numbers, equations, quotations, names...) is replaced by stable placeholders
before a model sees the text, and every placeholder must come back unchanged in the same sentence. A proposal that
changes protected content, scientific detail or certainty is rejected with a plain reason. Nothing here saves text.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from .claim_verification import _DEFINITIVE, _HEDGE
from .grammar_rules import grammar_rows
from .manuscript_engine import _DETAIL_ATTRIBUTION, _DETAIL_NEGATION

OPERATIONS = ("rewrite", "proofread", "synonyms", "summarize")
SCOPES = ("manuscript", "section", "paragraph", "sentence")

MODES = {
    "standard": ("Standard", "Improve wording and sentence structure so each sentence is clearer and more direct, with the "
                             "same meaning and level of formality."),
    "academic": ("Academic", "Raise the scholarly quality: precise academic vocabulary, well-constructed and varied sentences, "
                             "and explicit logical links between sentences (for example 'however', 'consequently', 'in "
                             "contrast'). Restructure sentences where that improves them; do not merely swap single words, "
                             "inflate simple words or add jargon."),
    "fluency": ("Fluency", "Improve readability and flow: smooth awkward constructions, vary sentence openings, and add or "
                           "improve transitions between sentences."),
    "formal": ("Formal", "Professional, impersonal register: full forms instead of contractions and no colloquial phrases, "
                         "without making the language unnecessarily complex."),
    "simplify": ("Simplify", "Make difficult explanations easier to understand: split long sentences and replace dense "
                             "or abstract phrasing with plainer wording, without removing essential information, "
                             "qualifiers or technical terms that carry meaning. Return a sentence unchanged only if it is "
                             "already short and plain."),
    "shorten": ("Shorten", "Remove redundant words and phrases so the passage becomes shorter. Never remove a method, "
                           "finding, value, name, citation, qualifier, limitation or attribution."),
    "expand": ("Expand", "Explain the existing concepts more clearly: spell out what terse phrases mean and how the "
                         "stated steps connect, so the passage becomes longer. Returning it unchanged does not meet this "
                         "mode. Do not add findings, values, sources, examples or claims that the text does not already state."),
    "grammar": ("Grammar only", "Correct grammar, spelling and punctuation only. Keep every other word unchanged."),
    "natural": ("Natural writing", "Reduce awkward, repetitive or mechanical phrasing so the passage reads naturally, "
                                   "keeping the academic register."),
    "custom": ("Custom", "Follow the author's instructions below, within the preservation rules."),
}

STRENGTHS = {
    "minimal": ("Minimal", "Change as few words as possible. Keep every sentence's structure and word order."),
    "light": ("Light", "Make word-level improvements only. Keep each sentence's structure."),
    "balanced": ("Balanced", "Improve wording and you may reorder clauses inside a sentence. Keep the order of sentences."),
    "substantial": ("Substantial", "You may restructure each sentence, combine or split its clauses, and improve expression."),
    "extensive": ("Extensive", "You may rewrite each sentence freely for clarity while keeping every fact, qualifier and "
                               "attribution."),
}
# Minimum meaning similarity (local sentence embeddings) by strength; supporting evidence only, never conclusive.
SEMANTIC_FLOOR = {"minimal": .9, "light": .86, "balanced": .82, "substantial": .78, "extensive": .74}
LOOSE_MODES = {"simplify", "shorten", "expand"}
# Statements that cite sources are re-verified against their passages when the rewrite can change their meaning.
VERIFY_STRENGTHS = {"balanced", "substantial", "extensive"}
ALWAYS_VERIFY_MODES = {"expand", "custom"}

PLACEHOLDER = re.compile(r"⟦CWKEEP[A-P]+⟧")
PLACEHOLDER_ARTIFACT = re.compile(r"⟦|⟧|CWKEEP", re.I)
_HEX_LETTERS = str.maketrans("0123456789abcdef", "ABCDEFGHIJKLMNOP")
BATCH_CHARACTERS = 2200
# Proofreading answers per sentence, so its batches are small enough that a compact reply never reaches the output limit.
PROOFREAD_CHARACTERS = 700
MAX_SEGMENTS = 14
MAX_SCOPE_CHARACTERS = 40_000

REASONS = {
    "literal": "Existing text that resembles a protected marker is kept exactly.",
    "equation": "Mathematical expressions are kept exactly.",
    "link": "Links and identifiers are kept exactly.",
    "doi": "DOIs identify the source and are kept exactly.",
    "quotation": "Direct quotations must stay word for word.",
    "citation": "Citation markers must stay attached to the statement they support.",
    "frozen": "You asked CiteWise to keep this wording.",
    "figure_table": "Figure, table and equation references must keep their numbers.",
    "study": "Study and experiment identifiers keep findings attributed to the right study.",
    "statistic": "Statistical results are reported exactly.",
    "number": "Numbers, units and percentages are research values and are never reworded.",
    "source": "Databases and registries name where evidence came from and are kept exactly.",
    "name": "Algorithm, model and dataset names are not replaced with synonyms.",
    "method": "Named methods and study designs are kept exactly.",
    "term": "Technical terms keep their established meaning.",
}

_CITATION = (r"\[\d+(?:\s*[,–-]\s*\d+)*\]"
             r"|\((?:[A-Z][A-Za-z'’-]+(?: et al\.?)?(?:,? (?:and|&) [A-Z][A-Za-z'’-]+)?,? (?:19|20)\d{2}[a-z]?(?:;\s*)?)+\)"
             r"|\b[A-Z][A-Za-z'’-]+ et al\.? \((?:19|20)\d{2}[a-z]?\)")
_UNITS = (r"%|percent|per cent|°C|°F|°|K|mg|µg|μg|ng|g|kg|ml|mL|µL|L|nm|µm|μm|mm|cm|km|m|ms|µs|ns|s|min|h|hours?|days?|"
          r"minutes?|seconds?|weeks?|months?|years?|Hz|kHz|MHz|GHz|mW|kW|MW|GW|W|mV|kV|V|mA|A|Pa|kPa|MPa|hPa|J|kJ|eV|keV|MeV|GeV|TeV|mol|mmol|"
          r"µmol|mM|µM|μM|nM|ppm|ppb|dB|mmHg|kcal|bps|Mbps|Gbps|KB|MB|GB|TB|FLOPs|participants|patients|people|"
          r"respondents|samples|images|tokens|parameters|epochs|steps|cities|countries|neighbourhoods|neighborhoods|sites|"
          r"studies|trials|subjects|adults|children|households|cells|genes|documents|papers|articles|sentences|words")
PATTERNS = (
    ("literal", re.compile(r"⟦[^⟦⟧\n]*⟧|⟦|⟧|CWKEEP", re.I)),
    ("equation", re.compile(r"\$\$.+?\$\$|\$[^$\n]{1,200}\$|\\\(.+?\\\)|\\\[.+?\\\]|\\begin\{(\w+\*?)\}.*?\\end\{\1\}", re.S)),
    ("link", re.compile(r"https?://[^\s<>\"]+[^\s<>\".,;:)]")),
    ("doi", re.compile(r"\b(?:doi:\s*)?10\.\d{4,9}/[^\s,;)\]]+[^\s,;.)\]]", re.I)),
    ("quotation", re.compile(r"“[^”\n]{1,400}”|\"[^\"\n]{1,400}\"")),
    ("citation", re.compile(_CITATION)),
    ("figure_table", re.compile(r"\b(?:Fig(?:ure)?s?\.?|Tables?|Eq(?:uation)?s?\.?|Appendix|Supplementary (?:Table|Figure)s?)"
                                r"\s*(?:\(\d+[a-z]?\)|[A-Z]?\d+[a-z]?)(?:\s*(?:–|-|and)\s*[A-Z]?\d+[a-z]?)?")),
    ("study", re.compile(r"\b(?:Study|Experiment|Trial|Cohort|Phase|Wave)\s+(?:[A-Z]\d*|\d+[A-Z]?)\b"
                         r"|\bNCT\d{8}\b|\b[A-Z]{2,}[-–][A-Z][A-Za-z0-9]*(?:[-–][A-Za-z0-9]+(?:\.[0-9]+[A-Za-z0-9]*)?)*\b")),
    ("statistic", re.compile(r"(?<!\w)(?:[pPnNrRtFdβχ]²?|CI|OR|RR|HR|SD|SE|IQR|AUC|R²|R2)\s*(?:[=<>≤≥]|:)\s*[-−]?\d[\d.,]*"
                             r"(?:\s*[–-]\s*[-−]?\d[\d.,]*)?|\b\d{2}\s?% (?:CI|confidence interval)\b")),
    ("number", re.compile(rf"(?<![\w.⟦-])[-−±]?\d[\d,]*(?:\.\d+)?(?:\s?(?:{_UNITS})(?![A-Za-z]))?")),
    ("method", re.compile(r"\b[A-Za-z]+(?:[-–][A-Za-z]+)*[-–](?:based|assisted|controlled|blind|matched)\b")),
    # Scholarly databases and registries are protected consistently, whatever their capitalisation.
    ("source", re.compile(r"\b(?:OpenAlex|Cross[Rr]ef|Semantic Scholar|PubMed Central|PubMed|MEDLINE|Embase|Scopus|Web of Science|"
                          r"Google Scholar|arXiv|bioRxiv|medRxiv|Unpaywall|Europe PMC|IEEE Xplore|ACM Digital Library|DBLP|"
                          r"PsycINFO|CINAHL|JSTOR|Cochrane Library|ClinicalTrials\.gov|SSRN)\b")),
    ("name", re.compile(r"\b(?:[A-Z]{2,}[A-Za-z]*(?:-?\d+[A-Za-z]*)*(?:-[a-z]+\b)?|[A-Z][a-z]+[A-Z][A-Za-z0-9]*(?:-\d+)?"
                        r"|[A-Za-z]+-\d+[A-Za-z]*|[a-z]+[A-Z][A-Za-z0-9]*|[a-z]+\d+[a-z]+)\b")),
)
_ORDER = ("equation", "link", "doi", "quotation", "citation", "literal", "frozen", "figure_table", "study", "statistic", "number",
          "method", "source", "name", "term")
_NOT_NAMES = {"I", "II", "III", "IV", "AI"}

_ABBREVIATION = re.compile(r"(?:\b(?:et al|e\.g|i\.e|cf|vs|approx|Fig|Figs|Eq|Eqs|No|Dr|Prof|Ref|Refs|Vol|pp|ca)|\b[A-Z])\.$")
_SENTENCE_END = re.compile(r"[.!?][\"”)\]]*\s+")
_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_FINDING = re.compile(r"\b(?:found|find|finds|show(?:s|ed|n)?|demonstrat\w*|report(?:s|ed)?|reveal\w*|increas\w*|decreas\w*|"
                      r"reduc\w*|improv\w*|lower\w*|higher|predict\w*|caus\w*|led to|result(?:s|ed)? in|outperform\w*)\b", re.I)
# Negative wording a rewrite may use in place of "not": "not likely" -> "unlikely", "cannot" -> "is insufficient to".
# A sentence that had negative wording must keep some, and one that had none must not gain any.
_NEGATION = re.compile(_DETAIL_NEGATION.pattern + r"|\b(?:unlikely|unable|insufficient(?:ly)?|fail(?:s|ed)? to|lack(?:s|ed)? of|"
                       r"absence of|no longer)\b", re.I)
# Words that state the shape or strength of a relationship. A rewrite that adds one asserts a finding the text does not
# make ("factors may interact" -> "interact in non-linear ways", "cost grows" -> "proportional increase").
_RELATIONSHIP = re.compile(r"\b(?:non-?linear(?:ly|ity)?|linear(?:ly|ity)?|exponential(?:ly)?|logarithmic(?:ally)?|proportional(?:ly)?|"
                           r"inverse(?:ly)?|monotonic(?:ally)?|quadratic(?:ally)?|polynomial|synergistic(?:ally)?|additive(?:ly)?|"
                           r"multiplicative(?:ly)?|causal(?:ly|ity)?|[a-z]+-dependent|statistically significant(?:ly)?|"
                           r"(?:positive|negative)ly correlated|correlat(?:es?|ed|ion|ions)|predictive of)\b", re.I)
# A scope or condition: where, when, under what conditions or in whom a finding holds ("in aqueous environments",
# "under acidic conditions", "in older adults"). Its content words must stay in the sentence.
_SCOPE = re.compile(r"\b(in|under|among|within|during|for|at|with|without|across|after|before)\s+((?:[A-Za-z][\w-]*)(?:\s+[A-Za-z][\w-]*){0,4})")
_FUNCTION = set("""the a an this that these those its their our his her some any all each both other such more most less very further which
who whom whose what where when while whether and or but nor as than to of by from on into onto over between about through via per not no in
under among within during for at with without across after before is are was were be been being has have had do does did may might can could
would should will shall it they we he she you""".split())
_DETERMINERS = {"the", "a", "an", "their", "its", "our", "these", "those", "this", "that", "some", "each", "both", "all"}
_IDIOMS = re.compile(r"^(?:addition|fact|order|particular|general|turn|contrast|practice|terms|respect|example|instance|short|summary|total|"
                     r"part|place|line|light|view|spite|case|sum|brief|detail|depth|time|times|least|most|first|last|common|other words|end)\b")


def _stem(word):
    return re.sub(r"(?:ations?|ities|ity|ically|ical|ing|ies|ied|ed|es|s|ly|al)$", "", word.lower())


def dropped_conditions(before: str, after: str) -> list[str]:
    """Scope or condition phrases of ``before`` whose content words are all missing from ``after``."""
    stems = {_stem(word) for word in re.findall(r"[A-Za-z][\w-]*", after)}
    present = lambda word: _stem(word) in stems or any(len(stem) >= 5 and (stem.startswith(_stem(word)[:5])) for stem in stems
                                                          if len(_stem(word)) >= 5)
    found = []
    for match in _SCOPE.finditer(before):
        phrase = []
        for token in match.group(2).split():
            if token.lower() in {"and", "or"} and phrase:
                continue  # "a large and definitive trial": coordinated modifiers belong to one phrase
            if token.lower() in _FUNCTION:
                if phrase or token.lower() not in _DETERMINERS:
                    break
                continue
            phrase.append(token.lower())
        content = [word for word in phrase if len(word) > 2]
        if content and not _IDIOMS.match(" ".join(phrase)) and not any(present(word) for word in content):
            found.append(f"{match.group(1)} {' '.join(phrase)}")
    return found


_LIMITATION = re.compile(r"\b(?:limitations?|limited|however|although|though|whereas|caution\w*|uncertain\w*|"
                         r"not generali[sz]\w*|small sample|bias(?:ed)?|only|despite|in spite of|nevertheless|nonetheless|notwithstanding)\b", re.I)
_STOP = set("the a an and or of to in on for with by from as at is are was were be been being this that these those it its "
            "their there which who whom whose than then into over under between among about also more most less such "
            "can may might could would should will has have had not no".split())


@dataclass
class Span:
    start: int
    end: int
    kind: str
    text: str


@dataclass
class Segment:
    id: str
    start: int
    end: int
    text: str
    gap: str
    masked: str = ""
    tokens: list[str] = field(default_factory=list)
    claim_ids: list[str] = field(default_factory=list)


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def _technical_terms(text: str) -> list[str]:
    try:
        from .revision_gate import terms
        return sorted(terms(text), key=len, reverse=True)
    except Exception:  # the technical-term detector is optional supporting evidence
        return []


def protected_spans(text: str, frozen=()) -> list[Span]:
    """Non-overlapping protected spans, in text order. Earlier categories take precedence."""
    found: list[Span] = []

    def add(start, end, kind):
        if end > start and not any(start < row.end and end > row.start for row in found):
            found.append(Span(start, end, kind, text[start:end]))

    for kind in _ORDER:
        if kind == "frozen":
            for phrase in sorted({" ".join(str(row).split()) for row in frozen if str(row).strip()}, key=len, reverse=True)[:40]:
                for match in re.finditer(rf"(?<!\w){re.escape(phrase)}(?!\w)", text, re.I):
                    add(match.start(), match.end(), "frozen")
            continue
        if kind == "term":
            for term in _technical_terms(text)[:40]:
                for match in re.finditer(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.I):
                    add(match.start(), match.end(), "term")
            continue
        pattern = dict(PATTERNS)[kind]
        for match in pattern.finditer(text):
            if kind == "name" and match.group() in _NOT_NAMES:
                continue
            start, end = match.span()
            if kind == "number" and not re.search(r"\d", match.group()):
                continue
            add(start, end, kind)
    return sorted(found, key=lambda row: row.start)


def describe(spans: list[Span]) -> list[dict]:
    """Protected items for display: unique text per kind, with the reason it is protected."""
    seen, rows = set(), []
    for row in spans:
        key = (row.kind, row.text.casefold())
        if key not in seen:
            seen.add(key)
            rows.append({"text": row.text, "kind": row.kind, "reason": REASONS[row.kind]})
    return rows


def split_segments(text: str, spans: list[Span], offset: int = 0) -> list[Segment]:
    """Sentences with their offsets and the whitespace after them. A protected span is never split."""
    bounds, start = [], 0
    for match in _SENTENCE_END.finditer(text):
        end = match.start() + len(match.group().rstrip())
        if any(row.start < end < row.end for row in spans) or _ABBREVIATION.search(text[start:end]):
            continue
        following = text[match.end():match.end() + 1]
        if following and not (following.isupper() or following.isdigit() or following in "“\"([⟦"):
            continue
        bounds.append((start, end, match.end()))
        start = match.end()
    if start < len(text):
        stripped = len(text.rstrip())
        bounds.append((start, max(start, stripped), len(text)))
    segments = []
    for index, (begin, end, after) in enumerate(bounds, 1):
        if not text[begin:end].strip():
            if segments:
                segments[-1].gap += text[begin:after]
            continue
        segments.append(Segment(f"s{index}", begin + offset, end + offset, text[begin:end], text[end:after]))
    return segments


def mask(segments: list[Segment], spans: list[Span], offset: int = 0) -> dict[str, str]:
    """Assign a stable non-numeric marker to each occurrence, including repeated values."""
    source = "".join(segment.text + segment.gap for segment in segments)
    namespace = text_hash(source)[:6].translate(_HEX_LETTERS)
    while f"cwkeep{namespace.lower()}" in source.casefold():
        namespace += "A"
    table, number = {}, 0
    for segment in segments:
        parts, cursor = [], segment.start - offset
        for row in spans:
            if row.start >= segment.start - offset and row.end <= segment.end - offset:
                number += 1
                token = f"⟦CWKEEP{namespace}{format(number, 'x').translate(_HEX_LETTERS)}⟧"
                table[token] = row.text
                parts += [segment.text[cursor - (segment.start - offset):row.start - (segment.start - offset)], token]
                segment.tokens.append(token)
                cursor = row.end
        parts.append(segment.text[cursor - (segment.start - offset):])
        segment.masked = "".join(parts)
    return table


def unmask(text: str, table: dict[str, str]) -> str:
    # Validate on the masked input so literal marker-like source text can be
    # restored exactly. A single substitution never interprets restored text.
    if PLACEHOLDER_ARTIFACT.search(PLACEHOLDER.sub("", text)):
        raise ValueError("Malformed protected-content marker")
    return PLACEHOLDER.sub(lambda match: table[match.group()], text)


def prepare(body: str, start: int, end: int, frozen=(), claims=()) -> tuple[list[Segment], dict[str, str], list[Span]]:
    """Segments of ``body[start:end]`` with protected content masked and the claims each sentence carries."""
    scope = body[start:end]
    spans = protected_spans(scope, frozen)
    segments = split_segments(scope, spans, start)
    table = mask(segments, spans, start)
    for segment in segments:
        segment.claim_ids = [claim["id"] for claim in claims if claim.get("text") and claim["text"].strip()
                             and (claim["text"].strip() in segment.text or segment.text.strip() in claim["text"])]
    return segments, table, spans


def batches(segments: list[Segment], limit: int = BATCH_CHARACTERS) -> list[list[Segment]]:
    """Bounded groups of whole sentences for separate model calls."""
    groups, current, size = [], [], 0
    for segment in segments:
        if current and (size + len(segment.masked) > limit or len(current) >= MAX_SEGMENTS):
            groups.append(current)
            current, size = [], 0
        current.append(segment)
        size += len(segment.masked)
    return groups + ([current] if current else [])


def _content(text: str) -> set[str]:
    return {word.casefold() for word in _WORD.findall(PLACEHOLDER.sub(" ", text)) if len(word) > 3 and word.casefold() not in _STOP}


def change_ratio(before: str, after: str) -> float:
    """Share of words changed (token-level edit distance over the longer side); deterministic, no model."""
    first, second = before.split(), after.split()
    if not first and not second:
        return 0.0
    previous = list(range(len(second) + 1))
    for index, word in enumerate(first, 1):
        current = [index]
        for other, candidate in enumerate(second, 1):
            current.append(min(previous[other] + 1, current[other - 1] + 1, previous[other - 1] + (word != candidate)))
        previous = current
    return round(previous[-1] / max(len(first), len(second)), 3)


def _sentences(text: str) -> list[str]:
    return [row.text for row in split_segments(text, [])] or ([text] if text.strip() else [])


_LIST_JOIN = re.compile(r"^\s*(?:,|,?\s*(?:and|or|as well as)|/|;)\s*$", re.I)


def protected_order_failures(segment: Segment, refined: str, table) -> list[tuple[str, str]]:
    """Protected items compared by their values, not their marker ids (two markers for "OpenAlex" are interchangeable).

    Every value must come back as often as it appeared. Items may change order only inside a coordinated list
    ("OpenAlex and Crossref" -> "Crossref and OpenAlex"), and never when the sentence pairs items "respectively",
    so a rewrite cannot reassign a finding, number or role to a different item. ``table`` maps marker -> text; a set
    of markers is accepted for callers without values (then markers are compared directly)."""
    from collections import Counter
    value = (lambda token: table.get(token, token)) if isinstance(table, dict) else (lambda token: token)
    returned = PLACEHOLDER.findall(refined)
    own = Counter(value(token) for token in segment.tokens)
    back = Counter(value(token) for token in returned if token in segment.tokens or value(token) in own)
    failures = []
    for token in {value(token): token for token in reversed(segment.tokens)}.values():
        if back[value(token)] < own[value(token)]:
            failures.append(("protected_content_changed", token))
        elif back[value(token)] > own[value(token)]:
            failures.append(("protected_content_invented", token))
    for token in dict.fromkeys(returned):
        if token not in segment.tokens and value(token) not in own:
            failures.append(("protected_content_moved" if token in table else "protected_content_invented", token))
    if failures:
        return failures
    before = [value(token) for token in segment.tokens]
    after = [value(token) for token in returned if value(token) in own]
    if before == after:
        return []
    # Group items joined only by a list separator in the original; reordering is allowed inside a group.
    group, current = [], 0
    for index, token in enumerate(segment.tokens):
        if index:
            between = segment.masked[segment.masked.index(segment.tokens[index - 1]) + len(segment.tokens[index - 1]):
                                     segment.masked.index(token)]
            current += 0 if _LIST_JOIN.match(between) else 1
        group.append(current)
    unused = list(range(len(segment.tokens)))
    order = []
    for item in after:
        index = next(index for index in unused if before[index] == item)
        unused.remove(index)
        order.append(group[index])
    compress = lambda rows: [row for index, row in enumerate(rows) if not index or rows[index - 1] != row]
    if re.search(r"\brespectively\b", segment.masked, re.I) or compress(order) != compress(group):
        moved = next(item for item, was in zip(after, before) if item != was)
        return [("protected_content_moved", next(token for token in segment.tokens if value(token) == moved))]
    return []


def check_segment(segment: Segment, refined: str, mode: str, strength: str, all_tokens: set[str]) -> list[dict]:
    """Deterministic preservation rules for one refined sentence (masked text). Returns failures."""
    failures = []

    def fail(code, detail=""):
        failures.append({"code": code, "segment": segment.id, "detail": detail})

    returned = PLACEHOLDER.findall(refined)
    for code, detail in protected_order_failures(segment, refined, all_tokens):
        fail(code, detail)
    plain = PLACEHOLDER.sub(" ", refined)
    if PLACEHOLDER_ARTIFACT.search(plain):
        fail("protected_content_invented")
    original_plain = PLACEHOLDER.sub(" ", segment.masked)
    if re.search(r"\d", plain) and not re.search(r"\d", original_plain):
        fail("new_number")
    elif set(re.findall(r"\d+", plain)) - set(re.findall(r"\d+", original_plain)):
        fail("new_number")
    if re.search(_CITATION, plain) or re.search(r"https?://|\b10\.\d{4,9}/", plain):
        fail("new_citation")
    if not refined.strip():
        if segment.claim_ids or segment.tokens:
            fail("finding_removed")
        return failures
    words_of = lambda pattern, text: {match.group(0).casefold() for match in pattern.finditer(text)}
    if _HEDGE.search(original_plain) and not _HEDGE.search(plain):
        fail("uncertainty_removed", ", ".join(sorted(words_of(_HEDGE, original_plain))))
    if _DEFINITIVE.search(plain) and not _DEFINITIVE.search(original_plain) and _HEDGE.search(original_plain):
        fail("certainty_increased", ", ".join(sorted(words_of(_DEFINITIVE, plain))))
    before_negations = len(_NEGATION.findall(original_plain))
    after_negations = len(_NEGATION.findall(plain))
    if (before_negations > 0) != (after_negations > 0):
        fail("possible_reversed_conclusion", ", ".join(sorted(words_of(_NEGATION, original_plain)
                                                              ^ words_of(_NEGATION, plain))))
    missing_names = set(_DETAIL_ATTRIBUTION.findall(original_plain)) - set(_DETAIL_ATTRIBUTION.findall(plain))
    if missing_names:
        fail("attribution_changed", ", ".join(sorted(missing_names)))
    added_relations = words_of(_RELATIONSHIP, plain) - words_of(_RELATIONSHIP, original_plain)
    if added_relations:
        fail("relationship_added", ", ".join(sorted(added_relations)))
    if dropped := dropped_conditions(original_plain, plain):
        fail("condition_removed", "; ".join(dropped))
    if _LIMITATION.search(original_plain) and not _LIMITATION.search(plain):
        fail("limitation_removed", ", ".join(sorted(words_of(_LIMITATION, original_plain))))
    known = _content(segment.masked)
    refined_sentences = _sentences(refined)
    if len(refined_sentences) > len(_sentences(segment.masked)):
        # Splitting a long sentence is what Simplify and Fluency ask for. Its protected items stay in this segment and
        # are checked by value and order above, so a split alone is not a moved item.
        # An added sentence that reports a result in mostly new words is a new claim, not a clearer explanation.
        for sentence in refined_sentences:
            words = _content(sentence)
            if _FINDING.search(sentence) and words and len(words - known) / len(words) > .5:
                fail("new_unsupported_claim")
                break
    ratio = change_ratio(segment.masked, refined)
    if mode == "grammar" and ratio > .35:
        fail("grammar_rewrote_text", str(ratio))
    elif strength == "minimal" and ratio > .5:
        fail("change_exceeds_strength", str(ratio))
    return failures


def semantic_failures(pairs: list[tuple[Segment, str]], mode: str, strength: str, embed) -> tuple[list[dict], dict]:
    """Meaning similarity between each changed sentence and its original. Supporting evidence only: passing it never
    proves that scientific meaning is preserved, and it is skipped when the local embedding model is unavailable."""
    changed = [(segment, text) for segment, text in pairs if text.strip() and text != segment.masked]
    if not changed:
        return [], {"status": "no_changes"}
    if embed is None:
        return [], {"status": "unavailable"}
    floor = SEMANTIC_FLOOR[strength] - (.04 if mode in LOOSE_MODES else 0)
    vectors = embed([PLACEHOLDER.sub("", segment.masked) for segment, _ in changed]
                    + [PLACEHOLDER.sub("", text) for _, text in changed])
    half = len(changed)
    failures, lowest = [], 1.0
    for index, (segment, _) in enumerate(changed):
        score = sum(a * b for a, b in zip(vectors[index], vectors[half + index]))
        lowest = min(lowest, score)
        if score < floor:
            failures.append({"code": "meaning_changed", "segment": segment.id, "detail": f"{score:.2f}"})
    return failures, {"status": "checked", "lowest": round(lowest, 3), "floor": round(floor, 2)}


FAILURE_MESSAGES = {
    "protected_content_changed": "A protected item (citation, number, name, quotation or equation) was changed or dropped.",
    "protected_content_moved": "Protected items changed order or were moved away from their original sentence.",
    "protected_content_invented": "The suggestion contained a protected-content marker that was never in the text.",
    "new_number": "The suggestion introduced a number that is not in the original.",
    "relationship_added": "The suggestion described a relationship (for example linear or proportional) that the text does not state.",
    "condition_removed": "The suggestion dropped a condition or scope: where, when, under what conditions or in whom a finding holds.",
    "summary_not_shorter": "The AI returned nearly the whole passage instead of a summary.",
    "new_citation": "The suggestion added a citation, link or identifier that is not in the original.",
    "finding_removed": "A sentence that carries a finding or a protected item was removed.",
    "uncertainty_removed": "A qualifier (for example 'may' or 'associated with') was removed, which overstates the finding.",
    "certainty_increased": "The suggestion states a tentative finding as certain.",
    "possible_reversed_conclusion": "A negation was added or removed, which can reverse a conclusion.",
    "attribution_changed": "The suggestion changed who a finding is attributed to.",
    "limitation_removed": "A limitation or contrast was removed.",
    "new_unsupported_claim": "The suggestion added a new finding that the original text does not state.",
    "grammar_rewrote_text": "Grammar-only mode rewrote more than grammar.",
    "change_exceeds_strength": "The suggestion changed far more than the selected strength allows.",
    "meaning_changed": "The meaning of a sentence changed too much (local similarity check).",
    "claim_not_supported": "A rewritten statement is no longer supported by its cited source passage.",
    "segments_mismatch": "The suggestion did not return every sentence exactly once.",
    "invalid_output": "The suggestion was incomplete or malformed.",
    "scope_changed": "The text changed after the request; request a new suggestion.",
    "writing_error_introduced": "The suggestion introduced a grammar or wording error that the original did not have.",
    "mode_not_followed": "The suggestion does not do what the selected mode asks for.",
}


def failure_message(code: str) -> str:
    return FAILURE_MESSAGES.get(code, code.replace("_", " ").capitalize() + ".")


def needs_verification(mode: str, strength: str, segments: list[Segment], refined: dict[str, str]) -> bool:
    changed_claims = any(segment.claim_ids and refined.get(segment.id, segment.masked) != segment.masked for segment in segments)
    return changed_claims and (mode in ALWAYS_VERIFY_MODES or (mode != "grammar" and strength in VERIFY_STRENGTHS))


# Local proofreading: deterministic checks that never need a model.
_ARTICLE = re.compile(r"\b(a|an)\s+([A-Za-z][\w-]*)", re.I)
_AN_EXCEPTIONS = re.compile(r"^(?:hour|honest|honou?r|heir|[aeiou]|x-|mri|mle|rna|ml|nlp|fmri|llm|lstm|svm|f1|hmm|ms)", re.I)
_A_EXCEPTIONS = re.compile(r"^(?:uni|use|usu|euro|one|once|eu)", re.I)
_PASSIVE = re.compile(r"\b(?:is|are|was|were|be|been|being)\s+(?:\w+ly\s+)?(\w+(?:ed|en))\b", re.I)


def local_suggestions(text: str, frozen=()) -> list[dict]:
    """Grammar and style findings from rules alone. Each states whether it is an error or an optional suggestion."""
    spans = protected_spans(text, frozen)
    inside = lambda start, end: any(start < row.end and end > row.start for row in spans)
    rows = []

    def add(start, end, replacement, category, severity, explanation):
        if not inside(start, end):
            rows.append({"start": start, "end": end, "original": text[start:end], "replacement": replacement,
                         "category": category, "severity": severity, "explanation": explanation, "origin": "rule"})

    for start, end, replacement, category, explanation in grammar_rows(text):
        original = text[start:end]
        if inside(start, end) and replacement.startswith(original) and replacement[len(original):].isalpha() \
                and any(row.start == start and row.end == end for row in spans):
            # A protected acronym may take a plural ending ("LLM" -> "LLMs"); the acronym itself never changes.
            rows.append({"start": start, "end": end, "original": original, "replacement": replacement, "category": category,
                         "severity": "error", "explanation": explanation, "origin": "rule"})
            continue
        add(start, end, replacement, category, "error", explanation)
    for match in re.finditer(r"\b(\w+)\s+\1\b", text, re.I):
        if match.group(1).casefold() not in {"that", "had"}:
            add(match.start(), match.end(), match.group(1), "repetition", "error", "The word is repeated.")
    for match in re.finditer(r"[ \t]{2,}", text):
        add(match.start(), match.end(), " ", "punctuation", "error", "Extra space between words.")
    for match in re.finditer(r"\s+([,.;:!?])(?!\d)", text):
        add(match.start(), match.end(), match.group(1), "punctuation", "error", "No space belongs before punctuation.")
    for match in re.finditer(r"(?<=[a-z]{2})([.!?])(?=[A-Z][a-z])", text):
        add(match.start(), match.end(), match.group(1) + " ", "punctuation", "error", "Add a space after the full stop.")
    for match in re.finditer(r"([,;:])(?=[A-Za-z])", text):
        add(match.start(), match.end(), match.group(1) + " ", "punctuation", "error", "Add a space after punctuation.")
    for match in _ARTICLE.finditer(text):
        article, word = match.group(1), match.group(2)
        vowel = word[0].lower() in "aeiou"
        if article.lower() == "a" and vowel and not _A_EXCEPTIONS.match(word):
            add(match.start(1), match.end(1), "an" if article == "a" else "An", "grammar", "error",
                f"Use 'an' before a vowel sound ('{word}').")
        elif article.lower() == "an" and not vowel and not _AN_EXCEPTIONS.match(word) and not word[:2].isupper():
            add(match.start(1), match.end(1), "a" if article == "an" else "A", "grammar", "error",
                f"Use 'a' before a consonant sound ('{word}').")
    for segment in split_segments(text, spans):
        words = segment.text.split()
        if segment.text[:1].islower() and not segment.text.startswith(("e.g", "i.e", "et al")):
            add(segment.start, segment.start + 1, segment.text[0].upper(), "grammar", "error",
                "A sentence starts with a capital letter.")
        if len(words) > 40:
            add(segment.start, segment.end, None, "length", "suggestion",
                f"This sentence has {len(words)} words. Consider splitting it for readability.")
        passive = _PASSIVE.findall(segment.text)
        if len(passive) >= 2:
            add(segment.start, segment.end, None, "passive", "suggestion",
                "Several passive constructions. Passive voice is normal in methods; consider active voice elsewhere.")
    for word in sorted({word.casefold() for word in re.findall(r"\b[a-z]{6,}\b", text, re.I)}):
        for cut in range(2, len(word) - 1):
            split = re.search(rf"\b{word[:cut]}[ -]{word[cut:]}\b", text, re.I)
            if split:
                add(split.start(), split.end(), None, "terminology", "suggestion",
                    f"Written both as '{split.group()}' and '{word}'. Use one form consistently.")
                break
    # One correction per place: a later correction overlapping an earlier one is dropped (notes without a
    # replacement, such as sentence length, may overlap anything).
    kept, end = [], -1
    for row in sorted(rows, key=lambda row: (row["start"], row["replacement"] is None)):
        if row["replacement"] is None:
            kept.append(row)
        elif row["start"] >= end:
            kept.append(row)
            end = row["end"]
    return kept[:80]


def refinement_record(run_id, section_id, scope, request, before, after, source, checks, claims_rechecked, created):
    """Audit entry for an applied refinement; stores hashes and counts, never the manuscript text itself."""
    return {"id": text_hash(f"{run_id}:{section_id}:{created}"), "runId": run_id, "sectionId": section_id, "scope": scope,
            "operation": request.get("operation", "rewrite"), "mode": request.get("mode"), "strength": request.get("strength"),
            "frozen": list(request.get("frozen") or [])[:40], "source": source, "beforeHash": text_hash(before),
            "afterHash": text_hash(after), "wordsBefore": len(before.split()), "wordsAfter": len(after.split()),
            "checks": checks, "claimsRechecked": claims_rechecked, "created": created, "status": "applied"}


def protected_changes(before: str, after: str, frozen=()) -> list[str]:
    """Protected items in ``before`` that ``after`` no longer contains as often (exact text)."""
    from collections import Counter
    counts = Counter(row.text for row in protected_spans(before, frozen))
    return [text for text, count in counts.items() if after.count(text) < count]


def new_numbers(before: str, after: str) -> list[str]:
    return sorted(set(re.findall(r"\d[\d,.]*\d|\d", after)) - set(re.findall(r"\d[\d,.]*\d|\d", before)))


def _overlap(first: str, second: str) -> float:
    left, right = _content(first), _content(second)
    return len(left & right) / len(left | right) if left and right else 0.0


KEEP_VERIFIED = {"Supported", "Partially supported"}


def remap_claims(claims: list[dict], section_id: str, old_body: str, start: int, end: int, new_body: str,
                 new_start: int, new_end: int, proposal: dict | None, run_id: str) -> tuple[int, list[str]]:
    """Keep each statement linked to its source after a refinement of ``old_body[start:end]``.

    An unchanged statement keeps everything. A reworded statement keeps its source and passages; it stays verified only
    when this proposal's verification checked the exact new wording, otherwise it waits for verification again.
    Returns (statements needing verification, ids of statements whose sentence was removed).
    """
    replaced = new_body[new_start:new_end]
    after_by_claim = {row["id"]: row for row in (proposal or {}).get("claims") or []}
    rechecked, removed = 0, []
    for claim in claims:
        text = claim.get("text") or ""
        if claim.get("sectionId") != section_id or not text:
            continue
        index = old_body.find(text)
        if index < 0 or not (start <= index < end) or text in new_body:
            continue
        mapped = after_by_claim.get(claim["id"])
        if mapped and mapped["after"] in replaced:
            claim["text"] = mapped["after"]
            claim["status"] = mapped["status"] if mapped.get("status") in KEEP_VERIFIED else "Not checked"
        else:
            sentences = _sentences(replaced)
            best = max(sentences, key=lambda sentence: _overlap(sentence, text), default="")
            if best and _overlap(best, text) >= .3:
                claim["text"], claim["status"] = best, "Not checked"
            else:
                claim["status"] = "Not checked"
                removed.append(claim["id"])
                continue
        claim["refinedBy"] = run_id
        rechecked += claim["status"] == "Not checked"
    return rechecked, removed


# --- Writing quality (independent of scientific preservation) -------------------------------------------------------
# Deterministic rules only. They catch mechanical errors; they cannot judge word choice in context, fluency or tone
# reliably, so every proposal still needs the author's review.
WRITING_LIMITATIONS = ("Automatic checks find repeated words, article, agreement, punctuation, capitalisation, sentence "
                       "completeness and register problems. They cannot reliably judge whether a word fits its context "
                       "or whether a sentence reads naturally: read the suggestion before approving it.")
_AGREEMENT = [
    (re.compile(r"\b(?:the |these |those |our |their |such )?data (?:shows|suggests|indicates|was|has|is)\b", re.I),
     "'Data' is plural in academic writing: use a plural verb."),
    (re.compile(r"\b(?:these|those|many|several|both|few)\s+[a-z]+s\s+(?:is|was|has|does|shows|suggests)\b", re.I),
     "A plural subject needs a plural verb."),
    (re.compile(r"\b(?:this|that|each|every|one)\s+(?:study|trial|result|finding|model|method|participant|sample)\s+"
                r"(?:are|were|have|show|suggest)\b", re.I), "A singular subject needs a singular verb."),
    (re.compile(r"\b(?:it|he|she|this) were\b", re.I), "A singular subject takes 'was'."),
    # "these model frequently generates": a plural determiner with a singular noun and verb.
    (re.compile(r"\b(?:these|those|many|several|both)\s+(?!data\b|criteria\b|phenomena\b|people\b|children\b|women\b|men\b)"
                r"[a-z]*[^s\W]\s+(?:[a-z]+ly\s+[a-z]+s|is|was|has|does)\b", re.I),
     "A plural determiner needs a plural noun and verb."),
]
_CONTRACTION = re.compile(r"\b(?:[A-Za-z]+n't|it's|that's|there's|we're|they're|we've|they've|I'm|let's|can't|won't)\b", re.I)
_COLLOQUIAL = re.compile(r"\b(?:a lot of|lots of|kind of|sort of|stuff|things like|pretty (?:much|good)|really|huge|"
                         r"get(?:s|ting)? (?:more|better|worse)|big deal|okay|ok)\b", re.I)


def writing_issues(text: str, frozen=()) -> list[dict]:
    """Mechanical writing problems in text: rule-based grammar findings plus agreement, completeness and register."""
    def excerpt(row):
        # A short finding (an article, one letter) is shown with the word after it so it can be found and read.
        if len(row["original"].strip()) > 3:
            return row["original"]
        following = re.match(r"\s*\S+", text[row["end"]:])
        return row["original"] + (following.group(0) if following else "")
    rows = [{"category": row["category"], "excerpt": excerpt(row), "severity": row["severity"],
             "explanation": row["explanation"], "replacement": row["replacement"]}
            for row in local_suggestions(text, frozen) if row["severity"] == "error"]
    for pattern, explanation in _AGREEMENT:
        rows += [{"category": "agreement", "excerpt": match.group(0), "severity": "error", "explanation": explanation,
                  "replacement": None} for match in pattern.finditer(text)]
    for pair in ("()", "[]"):
        if text.count(pair[0]) != text.count(pair[1]):
            rows.append({"category": "punctuation", "excerpt": pair, "severity": "error",
                         "explanation": "A bracket is opened or closed without its pair.", "replacement": None})
    for match in re.finditer(r"([,;:])\s*[,;:.]|\.\.(?!\.)", text):
        rows.append({"category": "punctuation", "excerpt": match.group(0), "severity": "error",
                     "explanation": "Doubled punctuation.", "replacement": None})
    stripped = text.strip()
    if stripped and len(stripped.split()) > 3 and not re.search(r"[.!?:)\]\"”’]$", stripped):
        rows.append({"category": "completeness", "excerpt": stripped[-30:], "severity": "error",
                     "explanation": "The text does not end as a complete sentence.", "replacement": None})
    rows += [{"category": "register", "excerpt": match.group(0), "severity": "suggestion",
              "explanation": "Contraction; academic writing normally uses the full form.", "replacement": None}
             for match in _CONTRACTION.finditer(text)]
    rows += [{"category": "register", "excerpt": match.group(0), "severity": "suggestion",
              "explanation": "Informal phrase; prefer a precise academic expression.", "replacement": None}
             for match in _COLLOQUIAL.finditer(text)]
    return rows


def _issue_keys(rows):
    from collections import Counter
    return Counter((row["category"], row["excerpt"].casefold()) for row in rows)


def compare_writing(before: str, after: str, frozen=()) -> dict:
    """Issues the new text introduced, and errors of the original that it still contains."""
    old, new = writing_issues(before, frozen), writing_issues(after, frozen)
    old_keys, seen = _issue_keys(old), {}
    introduced = []
    for row in new:
        key = (row["category"], row["excerpt"].casefold())
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > old_keys.get(key, 0):
            introduced.append(row)
    new_keys = _issue_keys(new)
    remaining = [row for row in old if row["severity"] == "error" and new_keys.get((row["category"], row["excerpt"].casefold()))]
    return {"introduced": introduced, "remaining": remaining}


def _profile(text: str):
    words = _WORD.findall(PLACEHOLDER.sub(" ", text))
    sentences = max(1, len(_sentences(text)))
    long_words = sum(1 for word in words if len(word) >= 9)
    return {"words": len(words), "per_sentence": len(words) / sentences, "long_share": long_words / max(1, len(words))}


def change_level(before: str, after: str) -> dict:
    """How much a proposal changed, by words: "none", "minor" (a few words, such as spelling fixes) or "rewrite".
    A description of the change, not a judgement of quality; well-written text may rightly stay unchanged."""
    from difflib import SequenceMatcher
    old, new = _WORD.findall(before.casefold()), _WORD.findall(after.casefold())
    edited = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
                 if tag != "equal")
    level = "none" if not edited and before.strip() == after.strip() else \
        "minor" if edited <= max(2, round(.06 * len(old))) else "rewrite"
    return {"level": level, "words_edited": edited, "words_before": len(old)}


def mode_compliance(before: str, after: str, mode: str) -> dict:
    """Whether the changed text moves in the direction the mode asks for. Counts only; tone is checked by register rules."""
    if before.strip() == after.strip():
        return {"status": "unchanged"}
    old, new = _profile(before), _profile(after)
    problem = None
    if mode == "shorten" and new["words"] >= old["words"]:
        problem = f"Shorten made the text longer or kept its length ({old['words']} → {new['words']} words)."
    elif mode == "expand" and new["words"] <= old["words"]:
        problem = f"Expand did not add any explanation ({old['words']} → {new['words']} words)."
    elif mode == "simplify" and (new["per_sentence"] > old["per_sentence"] * 1.1 or new["long_share"] > old["long_share"] + .04):
        problem = "Simplify made sentences longer or the vocabulary harder."
    elif mode in {"academic", "formal"}:
        added = len(_CONTRACTION.findall(after)) + len(_COLLOQUIAL.findall(after)) - \
            len(_CONTRACTION.findall(before)) - len(_COLLOQUIAL.findall(before))
        if added > 0:
            problem = "The suggestion added informal wording, which the selected mode should remove."
    return {"status": "failed", "detail": problem} if problem else {"status": "passed",
            "words_before": old["words"], "words_after": new["words"]}
