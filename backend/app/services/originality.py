"""Deterministic originality review: text matching between a manuscript and the sources CiteWise can lawfully read.

No model is called here. Exact copying is found with word k-gram fingerprints (winnowing selects document
fingerprints; a full k-gram index aligns the exact spans), near-duplicates with word-shingle Jaccard and TF-IDF
cosine, and close paraphrase is only *indicated*, never proven, by combining lexical overlap with an optional
embedding similarity. Every match keeps the character offsets of the original manuscript text so the interface can
highlight exactly what matched.

Similarity percentage = unique matched eligible manuscript words / total eligible manuscript words x 100, after
merging overlapping spans so a passage matched by several sources counts once. Semantic indicators never enter it.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
import hashlib
import math
import re
import unicodedata

ALGORITHM_VERSION = "originality-v1.1"  # v1.1: a source named by its own title is bibliographic

# An explicitly labelled example. Publishers and universities set their own rules; this is a screening trigger only.
EXAMPLE_POLICY = {
    "id": "citewise-example-2026-12", "version": 1,
    "label": "Example CiteWise review policy. Not an IEEE, Springer or university rule.",
    "overall_threshold": 15.0,       # % adjusted similarity that triggers review
    "section_threshold": 25.0,       # % adjusted similarity in one section that triggers review
    "min_span_words": 8,             # shorter exact overlaps are not treated as meaningful copying
    "exact_copy_severity": "high",
    "missing_attribution_severity": "high",
    "exclude_quotes": True,          # properly quoted and attributed text leaves the adjusted score
    "exclude_bibliography": True,
    "exclude_terminology": True,
    "max_revision_attempts": 3,
    "required_coverage": 0.5,        # share of approved sources whose text must be available for a full check
    "external_discovery": False,     # also compare with open-access literature found by a topic search (author opt-in)
    "external_limit": 6,             # at most this many external publications per check
}
POLICY_LIMITS = {"overall_threshold": (1.0, 60.0), "section_threshold": (1.0, 80.0), "min_span_words": (5, 30),
                 "max_revision_attempts": (0, 5), "required_coverage": (0.0, 1.0), "external_limit": (1, 10)}
SEVERITIES = {"high", "medium", "low"}

K = 5          # word k-gram length for fingerprints
WINDOW = 4     # winnowing window
SHINGLE = 3    # word shingle length for near-duplicate Jaccard

STATUS_LABELS = {
    "not_checked": "Not checked", "preparing_corpus": "Preparing comparison corpus", "checking": "Checking",
    "reviewing": "Reviewing matched passages", "revision_required": "Revision required",
    "regenerating": "Regenerating manuscript", "rechecking": "Rechecking",
    "no_unresolved_issues": "Passed checks",
    "human_review_required": "Human review required", "insufficient_source_coverage": "Insufficient source coverage",
    "failed": "Unable to verify",
}

CATEGORY_LABELS = {
    "exact_overlap": "Exact textual overlap",
    "cited_excessive_copy": "Cited but excessively copied",
    "near_duplicate": "Near-duplicate passage",
    "close_paraphrase": "Potentially overly close paraphrase",
    "missing_attribution": "Missing attribution",
    "attributed_quotation": "Properly attributed quotation",
    "standard_terminology": "Standard scientific terminology",
    "bibliographic": "Bibliographic or template-related overlap",
    "mathematical": "Mathematical expression",
    "repeated_content": "Repeated manuscript content",
    "human_review": "Requires human review",
}
# Categories that leave the adjusted similarity (permitted exclusions); they stay visible in the report.
PERMITTED = {"attributed_quotation", "standard_terminology", "bibliographic", "mathematical"}
ACTIONS = {
    "exact_overlap": "Rewrite as your own synthesis and cite the source, or quote it exactly with attribution.",
    "cited_excessive_copy": "The source is cited but its wording is reused. Synthesise in your own words or mark a short direct quotation.",
    "near_duplicate": "The sentence follows the source's wording closely. Rewrite from the findings and cite the source.",
    "close_paraphrase": "Check whether the sentence follows the source's structure too closely; cite it if it does not already.",
    "missing_attribution": "Add the citation to the source this text comes from.",
    "attributed_quotation": "No action: quoted and attributed.",
    "standard_terminology": "No action: common scientific phrasing.",
    "bibliographic": "No action: bibliographic or template text.",
    "mathematical": "No action: mathematical expression.",
    "repeated_content": "This text repeats another section of the manuscript. Keep it in one place or summarise it.",
    "human_review": "Review the match and record a decision.",
}

STOPWORDS = frozenset("""a an the and or but nor of in on at to for from by with without within into onto over under
between among about as is are was were be been being this that these those it its their there here which who whom
whose what when where why how not no than then so such can could may might must shall should will would do does did
has have had also both each either neither more most less least very only same other another any all some per via
we our us they them he she his her i you your""".split())
# Phrases that recur across scientific writing; overlaps made only of these are not meaningful copying.
BOILERPLATE = [re.compile(pattern) for pattern in (
    r"^(the )?results? (of this study )?(suggest|indicate|show)s? that$", r"^in (the )?context of$",
    r"^(on|in) the other hand$", r"^as (shown|described|reported) in (table|figure|fig) \w+$",
    r"^(this|the present) (study|paper|work) (aims|aimed) to$", r"^further research is needed$",
    r"^the remainder of (this|the) paper is organi[sz]ed as follows$", r"^to the best of our knowledge$",
    r"^(were|was) (randomly )?assigned to$", r"^statistically significant (difference|association)s?$",
)]
_ABBREVIATIONS = re.compile(r"(?:\b(?:et al|e\.g|i\.e|cf|vs|fig|figs|eq|eqs|no|vol|pp|approx|resp|ca|al|dr|mr|ms|prof|st)\.)$", re.I)
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?", re.UNICODE)
_QUOTE = re.compile(r"[\"“”]([^\"“”]{3,1200})[\"“”]|(?<!\w)‘([^‘’]{3,600})’(?!\w)")
_INLINE_CITATION = re.compile(r"\[@source-([^\]\n]{1,256})\]|\[(\d+(?:\s*[,–-]\s*\d+)*)\]|\(([A-Z][^()]{0,80}?(?:19|20)\d{2}[a-z]?)\)")
_MATH_TOKEN = re.compile(r"^(?:\d+(?:[.,]\d+)?|[a-z]|[α-ωΑ-Ω])$")
_TYPOGRAPHY = str.maketrans({"­": "", "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
                             "‘": "'", "’": "'", "“": '"', "”": '"', " ": " ", "ﬀ": "ff",
                             "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"})
_HYPHEN_BREAK = re.compile(r"(\w)-\s*\n\s*(\w)")


# ---------------------------------------------------------------- preprocessing

def clean_source_text(text: str) -> str:
    """PDF-extracted text: Unicode normalisation, ligatures, soft hyphens, line-break hyphenation, whitespace."""
    text = unicodedata.normalize("NFKC", str(text or "")).translate(_TYPOGRAPHY)
    text = _HYPHEN_BREAK.sub(r"\1\2", text)
    return re.sub(r"[ \t]*\n[ \t]*", "\n", re.sub(r"[ \t\r\f\v]+", " ", text)).strip()


def normal_token(raw: str) -> str:
    return unicodedata.normalize("NFKC", raw).translate(_TYPOGRAPHY).casefold().replace("'", "")


@dataclass
class Token:
    text: str      # normalised
    start: int     # offset in the original string
    end: int


def tokenize(text: str) -> list[Token]:
    """Word tokens with offsets into the *original* string, so highlights map back exactly."""
    return [Token(normal_token(match.group()), match.start(), match.end()) for match in _WORD.finditer(text or "")]


def sentences(text: str) -> list[tuple[int, int]]:
    """Sentence character spans. Splits after . ! ? followed by space and an opening character; keeps abbreviations."""
    spans, start = [], 0
    for match in re.finditer(r"[.!?][\"”')\]]*\s+(?=[\"“(\[]?[A-Z0-9])", text or ""):
        if _ABBREVIATIONS.search(text[max(start, match.start() - 8):match.start() + 1]):
            continue
        end = match.end()
        if text[start:end].strip():
            spans.append((start, end))
        start = end
    if text and text[start:].strip():
        spans.append((start, len(text)))
    return spans


def paragraphs(text: str) -> list[tuple[int, int]]:
    spans, start = [], 0
    for match in re.finditer(r"\n\s*\n", text or ""):
        if text[start:match.start()].strip():
            spans.append((start, match.start()))
        start = match.end()
    if text and text[start:].strip():
        spans.append((start, len(text)))
    return spans


def quoted_spans(text: str) -> list[tuple[int, int]]:
    return [(match.start(), match.end()) for match in _QUOTE.finditer(text or "")]


def citation_markers(text: str) -> list[dict]:
    rows = []
    for match in _INLINE_CITATION.finditer(text or ""):
        kind = "source" if match.group(1) else "numeric" if match.group(2) else "author_year"
        rows.append({"start": match.start(), "end": match.end(), "kind": kind, "value": next(value for value in match.groups() if value)})
    return rows


def content_words(tokens) -> list[str]:
    return [token for token in tokens if token not in STOPWORDS and len(token) > 1 and not token.isdigit()]


def section_kind(title: str) -> str:
    """Role of a section for eligibility: references and keywords are excluded from the denominator."""
    value = re.sub(r"[^a-z ]", "", (title or "").casefold()).strip()
    if value in {"references", "bibliography", "reference list", "works cited"}:
        return "bibliography"
    if value in {"keywords", "index terms", "key words"}:
        return "keywords"
    return "body"


# ---------------------------------------------------------------- fingerprints

def _hash(words) -> int:
    return int.from_bytes(hashlib.blake2b(" ".join(words).encode(), digest_size=8).digest(), "big")


def kgram_hashes(tokens: list[str], k: int = K) -> list[int]:
    return [_hash(tokens[index:index + k]) for index in range(len(tokens) - k + 1)]


def winnow(hashes: list[int], window: int = WINDOW) -> set[tuple[int, int]]:
    """Winnowing (Schleimer, Wilkerson and Aiken 2003): the rightmost minimum hash of every window."""
    selected = set()
    if len(hashes) < window:
        return {(value, index) for index, value in enumerate(hashes)}
    for start in range(len(hashes) - window + 1):
        chunk = hashes[start:start + window]
        smallest = min(chunk)
        offset = max(index for index, value in enumerate(chunk) if value == smallest)
        selected.add((smallest, start + offset))
    return selected


def fingerprint(tokens: list[str]) -> set[int]:
    return {value for value, _ in winnow(kgram_hashes(tokens))}


def shingles(tokens: list[str], size: int = SHINGLE) -> set[tuple[str, ...]]:
    return {tuple(tokens[index:index + size]) for index in range(len(tokens) - size + 1)} if len(tokens) >= size else {tuple(tokens)} if tokens else set()


def jaccard(left: set, right: set) -> float:
    return len(left & right) / len(left | right) if left and right else 0.0


# ---------------------------------------------------------------- corpus

@dataclass
class SourceDoc:
    """One comparable unit of lawfully available text (a PDF chunk, an abstract, or another manuscript section)."""
    id: str
    kind: str                  # "source" | "reference" | "abstract" | "section"
    text: str
    source_id: str = ""
    paper_id: str = ""
    title: str = ""
    doi: str = ""
    url: str = ""
    page: int | None = None
    source_section: str = ""   # the source paper's own section heading, from its indexed structure
    section_id: str = ""       # for kind == "section"
    tokens: list[Token] = field(default_factory=list)
    words: list[str] = field(default_factory=list)

    def prepare(self):
        if self.kind != "section":
            self.text = clean_source_text(self.text)
        self.tokens = tokenize(self.text)
        self.words = [token.text for token in self.tokens]
        return self


def corpus_fingerprint(docs: list[SourceDoc]) -> str:
    digest = hashlib.sha256()
    for doc in sorted(docs, key=lambda row: row.id):
        if doc.kind == "section":
            continue
        digest.update(doc.id.encode())
        digest.update(hashlib.sha256(doc.text.encode()).digest())
    return digest.hexdigest()


def manuscript_fingerprint(sections: list[dict]) -> str:
    digest = hashlib.sha256()
    for row in sections:
        digest.update(f"{row.get('id')}\x00{row.get('title')}\x00{row.get('body')}\x01".encode())
    return digest.hexdigest()


# ---------------------------------------------------------------- policy

def resolve_policy(overrides: dict | None = None) -> dict:
    policy = dict(EXAMPLE_POLICY)
    for key, value in (overrides or {}).items():
        if key not in EXAMPLE_POLICY or key in {"id", "label", "version"}:
            continue
        if key in POLICY_LIMITS:
            low, high = POLICY_LIMITS[key]
            try:
                value = type(EXAMPLE_POLICY[key])(value)
            except (TypeError, ValueError):
                continue
            value = min(high, max(low, value))
        elif key.endswith("_severity"):
            if value not in SEVERITIES:
                continue
        elif isinstance(EXAMPLE_POLICY[key], bool):
            value = bool(value)
        policy[key] = value
    if overrides:
        policy["id"] = EXAMPLE_POLICY["id"] + "+custom"
        policy["label"] = "Custom CiteWise review policy based on the example policy."
    return policy


# ---------------------------------------------------------------- matching

@dataclass
class Match:
    section_id: str
    start: int            # character offsets in the section body
    end: int
    words: int
    doc: SourceDoc
    method: str           # "exact" | "near_duplicate" | "semantic"
    score: float
    source_start: int = 0  # character offsets in doc.text
    source_end: int = 0
    category: str = ""
    severity: str = "low"
    attributed: bool = False
    quoted: bool = False
    details: dict = field(default_factory=dict)


def _exact_spans(words: list[str], doc: SourceDoc, index: dict, min_words: int):
    """Maximal common word runs of at least ``min_words`` between the manuscript words and one document."""
    spans, position = [], 0
    hashes = kgram_hashes(words)
    while position < len(hashes):
        best = None
        for doc_position in index.get(hashes[position], ()):
            length = 0
            while (position + length < len(words) and doc_position + length < len(doc.words)
                   and words[position + length] == doc.words[doc_position + length]):
                length += 1
            if length >= K and (best is None or length > best[2]):
                best = (position, doc_position, length)
        if best and best[2] >= min_words:
            spans.append(best)
            position += best[2]
        else:
            position += 1
    return spans


def _tfidf(vectors: list[Counter], document_frequency: Counter, total: int) -> list[dict]:
    weighted = []
    for counts in vectors:
        # Smoothed IDF so terms shared by a small corpus keep weight.
        row = {term: (1 + math.log(count)) * (1 + math.log((1 + total) / (1 + document_frequency[term]))) for term, count in counts.items()}
        norm = math.sqrt(sum(value * value for value in row.values())) or 1.0
        weighted.append({term: value / norm for term, value in row.items()})
    return weighted


def _cosine(left: dict, right: dict) -> float:
    if len(left) > len(right):
        left, right = right, left
    return sum(value * right.get(term, 0.0) for term, value in left.items())


@dataclass
class Sentence:
    section_id: str
    start: int
    end: int
    tokens: list[Token]

    @property
    def words(self):
        return [token.text for token in self.tokens]


def _section_sentences(section) -> list[Sentence]:
    tokens = tokenize(section["body"])
    rows, cursor = [], 0
    for start, end in sentences(section["body"]):
        inside = []
        while cursor < len(tokens) and tokens[cursor].start < end:
            if tokens[cursor].start >= start:
                inside.append(tokens[cursor])
            cursor += 1
        if inside:
            rows.append(Sentence(section["id"], start, end, inside))
    return rows


def _doc_sentences(doc: SourceDoc) -> list[tuple[int, int, list[str]]]:
    rows = []
    for start, end in sentences(doc.text):
        words = [token.text for token in doc.tokens if start <= token.start < end]
        if len(words) >= 6:
            rows.append((start, end, words))
    return rows


def _attributed_sources(section, claims, start, end) -> set[str]:
    """Sources this stretch of text is attributed to: stored claim mappings that overlap it, or inline markers."""
    body = section["body"]
    found = set()
    for claim in claims:
        if claim.get("sectionId") != section["id"] or not claim.get("text") or not claim.get("sourceId"):
            continue
        position = body.find(claim["text"])
        if position >= 0 and position < end and position + len(claim["text"]) > start:
            found.add(claim["sourceId"])
    sentence_end = body.find(". ", end)
    window = body[start:sentence_end + 1 if sentence_end >= 0 else len(body)]
    quotes = quoted_spans(body)
    markers = [marker for marker in citation_markers(window)
               if not _within(quotes, start + marker["start"], start + marker["end"])]
    found |= {marker["value"] for marker in markers if marker["kind"] == "source"}
    # A numbered reference reproduced inside a quotation belongs to the source.
    if any(marker["kind"] != "source" for marker in markers):
        found.add("*inline*")  # a numeric or author-year citation the text carries itself
    return found


def _within(spans, start, end) -> bool:
    return any(low <= start and end <= high for low, high in spans)


def _is_title(words: list[str], doc) -> bool:
    title = [token.text for token in tokenize(getattr(doc, "title", "") or "")]
    return bool(words) and len(words) <= len(title) and " ".join(words) in " ".join(title)


def _terminology(words: list[str]) -> bool:
    phrase = " ".join(words)
    if any(pattern.match(phrase) for pattern in BOILERPLATE):
        return True
    return len(content_words(words)) <= 2


def _mathematical(text: str, words: list[str]) -> bool:
    symbols = sum(char in "=+-*/^<>≤≥±×÷∑∫√()[]" for char in text)
    return symbols >= 3 and sum(bool(_MATH_TOKEN.match(word)) for word in words) >= len(words) * 0.6


def classify(match: Match, section, claims, policy) -> Match:
    """Deterministic classification. Ambiguous cases are labelled for human review, never silently cleared."""
    body = section["body"]
    text = body[match.start:match.end]
    words = [token.text for token in tokenize(text)]
    quotes = quoted_spans(body)
    # Quoted when nearly all of the matched text lies inside quotation marks (a shared word just outside, such as
    # "that", does not make a quotation unquoted).
    inside = sum(max(0, min(end, match.end) - max(start, match.start)) for start, end in quotes)
    match.quoted = inside >= 0.8 * (match.end - match.start)
    attributed = _attributed_sources(section, claims, match.start, match.end)
    match.attributed = bool(match.doc.source_id and match.doc.source_id in attributed) or (
        "*inline*" in attributed and match.doc.kind != "section")
    if match.doc.kind == "section":
        match.category, match.severity = "repeated_content", "medium" if match.words >= 2 * policy["min_span_words"] else "low"
    elif section_kind(section.get("title", "")) == "bibliography" or _is_title(words, match.doc):
        # Naming a publication by its own title is bibliographic, not copied prose.
        match.category, match.severity = "bibliographic", "low"
    elif _mathematical(text, words):
        match.category, match.severity = "mathematical", "low"
    elif match.method == "exact" and _terminology(words):
        match.category, match.severity = "standard_terminology", "low"
    elif match.quoted:
        if match.attributed:
            match.category, match.severity = "attributed_quotation", "low"
        else:
            match.category, match.severity = "missing_attribution", policy["missing_attribution_severity"]
    elif match.method == "exact":
        if match.attributed:
            match.category, match.severity = "cited_excessive_copy", "medium"
        else:
            match.category, match.severity = "exact_overlap", policy["exact_copy_severity"]
    elif match.method == "near_duplicate":
        match.category = "near_duplicate" if match.attributed else "missing_attribution"
        match.severity = "medium" if match.attributed else policy["missing_attribution_severity"]
    else:  # semantic indicator: never proof of copying
        match.category = "close_paraphrase" if match.attributed else "human_review"
        match.severity = "low"
    return match


def find_matches(manuscript: list[dict], docs: list[SourceDoc], claims: list[dict], policy: dict,
                 embed=None, semantic_threshold: float = 0.86, *, exact_only=False) -> tuple[list[Match], dict]:
    """All matches between manuscript sections and the corpus. ``embed`` (optional) maps texts to unit vectors."""
    min_words = int(policy["min_span_words"])
    sections = [row for row in manuscript if row.get("body", "").strip()]
    section_docs = [SourceDoc(id=f"section:{row['id']}", kind="section", text=row["body"], title=row.get("title", ""),
                              section_id=row["id"]).prepare() for row in sections]
    external = [doc for doc in docs if doc.words]
    # Winnowed fingerprints pick the candidate documents; a full k-gram index then aligns exact spans.
    doc_prints = {doc.id: fingerprint(doc.words) for doc in external + section_docs}
    indexes = {}

    def index_for(doc):
        if doc.id not in indexes:
            table = defaultdict(list)
            for position, value in enumerate(kgram_hashes(doc.words)):
                table[value].append(position)
            indexes[doc.id] = table
        return indexes[doc.id]

    matches: list[Match] = []
    stats = Counter()
    for section, own in zip(sections, section_docs):
        tokens = own.tokens
        words = own.words
        prints = fingerprint(words)
        candidates = [doc for doc in external if prints & doc_prints[doc.id]]
        candidates += [doc for doc in section_docs if doc.id != own.id and prints & doc_prints[doc.id]
                       and sections.index(next(row for row in sections if row["id"] == doc.section_id)) < sections.index(section)]
        stats["candidate_documents"] += len(candidates)
        for doc in candidates:
            for position, doc_position, length in _exact_spans(words, doc, index_for(doc), min_words):
                matches.append(Match(section["id"], tokens[position].start, tokens[position + length - 1].end, length, doc, "exact",
                                     1.0, doc.tokens[doc_position].start, doc.tokens[doc_position + length - 1].end))
    stats["exact_matches"] = len(matches)
    if exact_only:
        return matches, dict(stats)

    # Near-duplicate sentences: candidate source sentences share word shingles (inverted index), then Jaccard + TF-IDF.
    source_sentences = []
    for doc in external:
        for start, end, words in _doc_sentences(doc):
            source_sentences.append((doc, start, end, words, shingles(words)))
    by_shingle = defaultdict(list)
    for position, row in enumerate(source_sentences):
        for value in row[4]:
            by_shingle[value].append(position)
    manuscript_sentences = [sentence for section in sections for sentence in _section_sentences(section)]
    frequency = Counter()
    for row in source_sentences:
        frequency.update(set(content_words(row[3])))
    for sentence in manuscript_sentences:
        frequency.update(set(content_words(sentence.words)))
    total = len(source_sentences) + len(manuscript_sentences)
    covered = defaultdict(list)
    for row in matches:
        covered[row.section_id].append((row.start, row.end))
    semantic_queue = []
    for sentence in manuscript_sentences:
        words = sentence.words
        if len(content_words(words)) < 5:
            continue
        overlap = sum(min(end, sentence.end) - max(start, sentence.start) for start, end in covered[sentence.section_id]
                      if start < sentence.end and end > sentence.start)
        if overlap >= 0.6 * (sentence.end - sentence.start):
            continue  # already reported as an exact span
        own = shingles(words)
        hits = Counter(position for value in own for position in by_shingle.get(value, ()))
        best = None
        query = _tfidf([Counter(content_words(words))], frequency, total)[0]
        for position, shared in hits.most_common(12):
            doc, start, end, source_words, source_shingles = source_sentences[position]
            similarity = jaccard(own, source_shingles)
            cosine = _cosine(query, _tfidf([Counter(content_words(source_words))], frequency, total)[0])
            if best is None or (similarity, cosine) > (best[0], best[1]):
                best = (similarity, cosine, doc, start, end, source_words)
        if best and (best[0] >= 0.5 or (best[0] >= 0.3 and best[1] >= 0.7)):
            similarity, cosine, doc, start, end, _ = best
            matches.append(Match(sentence.section_id, sentence.tokens[0].start, sentence.tokens[-1].end, len(words), doc,
                                 "near_duplicate", round(similarity, 3), start, end,
                                 details={"jaccard": round(similarity, 3), "tfidf_cosine": round(cosine, 3)}))
            stats["near_duplicate_matches"] += 1
        elif best and best[1] >= 0.45 and embed is not None:
            semantic_queue.append((sentence, best))
    if embed is not None and semantic_queue:
        semantic_queue = semantic_queue[:120]  # bounded local embedding work
        texts = []
        for sentence, best in semantic_queue:
            section = next(row for row in sections if row["id"] == sentence.section_id)
            texts += [section["body"][sentence.start:sentence.end], best[2].text[best[3]:best[4]]]
        vectors = embed(texts)
        for index, (sentence, best) in enumerate(semantic_queue):
            left, right = vectors[2 * index], vectors[2 * index + 1]
            value = sum(a * b for a, b in zip(left, right))
            if value >= semantic_threshold:
                matches.append(Match(sentence.section_id, sentence.tokens[0].start, sentence.tokens[-1].end, len(sentence.tokens),
                                     best[2], "semantic", round(value, 3), best[3], best[4],
                                     details={"embedding_cosine": round(value, 3), "tfidf_cosine": round(best[1], 3),
                                              "jaccard": round(best[0], 3)}))
                stats["semantic_indicators"] += 1
    by_id = {row["id"]: row for row in sections}
    return [classify(row, by_id[row.section_id], claims, policy) for row in matches], dict(stats)


# ---------------------------------------------------------------- metrics

def merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _words_in(tokens: list[Token], spans: list[tuple[int, int]]) -> int:
    count, index = 0, 0
    for token in tokens:
        while index < len(spans) and spans[index][1] <= token.start:
            index += 1
        if index < len(spans) and spans[index][0] <= token.start < spans[index][1]:
            count += 1
    return count


def _pct(part: int, whole: int):
    return round(100 * part / whole, 1) if whole else None


def similarity_metrics(manuscript: list[dict], matches: list[Match], decisions: dict | None = None) -> dict:
    """Unique matched eligible words over total eligible words, overall and per section.

    Raw counts every lexical match (exact and near-duplicate). Adjusted removes permitted exclusions and matches a
    reviewer dismissed with a reason. Semantic indicators and repeated manuscript content are reported separately.
    """
    decisions = decisions or {}
    rows, totals = [], Counter()
    for section in manuscript:
        if not section.get("body", "").strip():
            continue
        tokens = tokenize(section["body"])
        eligible = section_kind(section.get("title", "")) == "body"
        own = [row for row in matches if row.section_id == section["id"] and row.doc.kind != "section"]
        lexical = [row for row in own if row.method in {"exact", "near_duplicate"}]
        raw = merge([(row.start, row.end) for row in lexical])
        adjusted = merge([(row.start, row.end) for row in lexical if row.category not in PERMITTED
                          and decisions.get(match_id(row), {}).get("decision") != "dismissed"])
        exact = merge([(row.start, row.end) for row in lexical if row.method == "exact"])
        counts = {"words": len(tokens), "raw": _words_in(tokens, raw), "adjusted": _words_in(tokens, adjusted),
                  "exact": _words_in(tokens, exact)}
        rows.append({"section_id": section["id"], "title": section.get("title", ""), "eligible": eligible, **{
            f"{key}_words": value for key, value in counts.items()},
            "raw_similarity": _pct(counts["raw"], counts["words"]) if eligible else None,
            "adjusted_similarity": _pct(counts["adjusted"], counts["words"]) if eligible else None,
            "exact_similarity": _pct(counts["exact"], counts["words"]) if eligible else None,
            "semantic_indicators": sum(row.method == "semantic" for row in own),
            "repeated_content": sum(row.doc.kind == "section" and row.section_id == section["id"] for row in matches)})
        if eligible:
            totals.update(counts)
    return {"eligible_words": totals["words"], "matched_words_raw": totals["raw"], "matched_words_adjusted": totals["adjusted"],
            "matched_words_exact": totals["exact"],
            "raw_similarity": _pct(totals["raw"], totals["words"]), "adjusted_similarity": _pct(totals["adjusted"], totals["words"]),
            "exact_similarity": _pct(totals["exact"], totals["words"]),
            "formula": "unique matched eligible manuscript words / total eligible manuscript words x 100",
            "eligible_definition": "words in body sections; References and Keywords are excluded",
            "sections": rows}


def match_id(row: Match) -> str:
    return hashlib.sha256(f"{row.section_id}|{row.start}|{row.end}|{row.doc.id}|{row.method}".encode()).hexdigest()[:20]


def _excerpt(doc: SourceDoc, start: int, end: int, margin: int = 120) -> dict:
    low, high = max(0, start - margin), min(len(doc.text), end + margin)
    return {"before": ("…" if low else "") + doc.text[low:start], "matched": doc.text[start:end],
            "after": doc.text[end:high] + ("…" if high < len(doc.text) else "")}


def evaluate(manuscript: list[dict], docs: list[SourceDoc], claims: list[dict], policy: dict, coverage: dict,
             embed=None, decisions: dict | None = None) -> dict:
    """Run the check and apply the policy. Returns a JSON-ready report body (no persistence)."""
    decisions = decisions or {}
    if not any(row.get("body", "").strip() for row in manuscript):
        return {"status": "failed", "reason": "empty_manuscript", "matches": [], "metrics": None}
    matches, stats = find_matches(manuscript, docs, claims, policy, embed)
    metrics = similarity_metrics(manuscript, matches, decisions)
    by_section = {row["id"]: row for row in manuscript}
    records = []
    reported = set()
    for row in sorted(matches, key=lambda item: (item.section_id, item.start, item.method, -item.words, item.doc.id)):
        # Overlapping chunks of one paper can yield the same span twice; report it once (metrics merge spans anyway).
        span = (row.section_id, row.start, row.end, row.method, row.doc.paper_id or row.doc.id)
        if span in reported:
            continue
        reported.add(span)
        identifier = match_id(row)
        decision = decisions.get(identifier) or {}
        records.append({
            "id": identifier, "section_id": row.section_id, "section_title": by_section[row.section_id].get("title", ""),
            "start": row.start, "end": row.end, "text": by_section[row.section_id]["body"][row.start:row.end], "words": row.words,
            "method": row.method, "score": row.score, "details": row.details, "category": row.category,
            "category_label": CATEGORY_LABELS[row.category], "severity": row.severity, "attributed": row.attributed,
            "quoted": row.quoted, "permitted": row.category in PERMITTED, "action": ACTIONS[row.category],
            "source": {"kind": row.doc.kind, "source_id": row.doc.source_id, "paper_id": row.doc.paper_id, "title": row.doc.title,
                       "doi": row.doc.doi, "url": row.doc.url, "page": row.doc.page, "section_id": row.doc.section_id,
                       **({"section": row.doc.source_section} if row.doc.source_section else {}),
                       "excerpt": _excerpt(row.doc, row.source_start, row.source_end)},
            "review": decision.get("decision") or "open", "review_reason": decision.get("reason", ""),
        })
    open_rows = [row for row in records if row["review"] == "open" and not row["permitted"]]
    high = [row for row in open_rows if row["severity"] == "high"]
    over_section = [row for row in metrics["sections"] if row["eligible"] and (row["adjusted_similarity"] or 0) >= policy["section_threshold"]]
    over_overall = (metrics["adjusted_similarity"] or 0) >= policy["overall_threshold"]
    review_only = [row for row in open_rows if row["category"] in {"close_paraphrase", "human_review", "repeated_content"}
                   or row["severity"] == "low"]
    if coverage.get("text_sources", 0) == 0:
        status = "insufficient_source_coverage"
    elif high or over_section or over_overall or any(row["severity"] == "medium" and row["category"] != "repeated_content" for row in open_rows):
        status = "revision_required"
    elif review_only:
        status = "human_review_required"
    else:
        status = "no_unresolved_issues"
    affected = sorted({row["section_id"] for row in open_rows if row["category"] != "repeated_content" and (
        row["severity"] in {"high", "medium"})} | {row["section_id"] for row in over_section})
    return {
        "status": status, "status_label": STATUS_LABELS[status],
        "coverage_complete": coverage.get("coverage_ratio", 0) >= policy["required_coverage"],
        "metrics": metrics, "matches": records, "stats": stats,
        "summary": {"matches": len(records), "open_issues": len(open_rows), "high_severity": len(high),
                    "attributed_matches": sum(row["attributed"] for row in records),
                    "permitted_matches": sum(row["permitted"] for row in records),
                    "semantic_indicators": sum(row["method"] == "semantic" for row in records),
                    "sections_over_threshold": [row["section_id"] for row in over_section],
                    "overall_over_threshold": over_overall},
        "affected_sections": affected,
    }
