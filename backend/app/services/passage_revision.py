"""Plan small originality edits from verified generated text and check the candidate's facts."""
import re

from .claim_verification import certainty_overstated, has_proposition_overlap
from .manuscript_engine import GENERATED, claim_passages
from .originality import PERMITTED, SourceDoc, classify, find_matches, resolve_policy
from .revision_gate import numbers, terms

PARAGRAPH = re.compile(r"\S[\s\S]*?(?=\n\s*\n|\Z)")
NEGATION = re.compile(r"\b(?:not|no|never|neither|nor|without|none|cannot)\b|n't", re.I)


def draft_overlap(draft, title, policy):
    """Flag exact overlap in draft claims against offered sources without losing an otherwise supportable fact."""
    sources = {row["alias"]: row for row in draft["evidence"]}
    documents = [SourceDoc(row["alias"], "source", row["text"], source_id=row["source_id"],
                           title=row.get("title") or "").prepare() for row in sources.values()]
    sections, attributions = [], []
    for row in draft["claims"]:
        if row["kind"] != "published_claim":
            continue
        sections.append({"id": row["claim_id"], "title": title, "body": row["text"]})
        attributions.extend({"sectionId": row["claim_id"], "sourceId": sources[alias]["source_id"], "text": row["text"]}
                            for alias in row["passages"])
    options = resolve_policy(policy)
    matches, _ = find_matches(sections, documents, attributions, options, exact_only=True)
    by_id = {row["id"]: row for row in sections}
    flags = []
    for match in matches:
        if match.doc.kind == "source":
            classified = classify(match, by_id[match.section_id], attributions, options)
            if classified.category not in PERMITTED:
                flags.append({"claim_id": match.section_id, "rule_id": classified.category, "matched_words": match.words})
    return flags[:24]


def target_passages(section, claims, matches):
    body = section.get("body", "")
    for paragraph in PARAGRAPH.finditer(body):
        text = paragraph[0].rstrip()
        start, end = paragraph.start(), paragraph.start() + len(text)
        overlaps = [item for item in matches if item["start"] < end and start < item["end"]]
        if not overlaps:
            continue
        records = [row for row in claims if row.get("sectionId") == section["id"] and row.get("text")
                   and row["text"] in text]
        if not records or any(body.count(row["text"]) != 1 for row in records):
            continue
        spans = sorted(((body.index(row["text"]), row) for row in records), key=lambda span: span[0])
        if any(left + len(row["text"]) > right for (left, row), (right, _) in zip(spans, spans[1:])):
            continue
        focused = []
        for index, (left, row) in enumerate(spans):
            if not eligible(row):
                continue
            # Clause or sentence matches may straddle a claim boundary. Include only as many
            # adjacent verified claims as needed to cover the match without touching author text.
            right = left
            group = []
            for offset, claim in spans[index:index + 5]:
                if not eligible(claim) or body[right:offset].strip():
                    break
                group.append(claim)
                right = offset + len(claim["text"])
                if right - left > 1800:
                    break
                intersecting = [match for match in overlaps if match["start"] < right and left < match["end"]]
                if not intersecting:
                    break
                if any(match["start"] < left for match in intersecting):
                    break
                if all(match["end"] <= right for match in intersecting):
                    focused.append({
                        "text": body[left:right], "claim_ids": [item["id"] for item in group], "start": left,
                        "end": right, "match_ids": [match["id"] for match in intersecting],
                        "overlap_categories": sorted({match["category"] for match in intersecting if match.get("category")}),
                        "matched_ranges": [[match["start"] - left, match["end"] - left] for match in intersecting],
                    })
                    break
        yield from sorted(focused, key=lambda target: (len(target["claim_ids"]), target["start"]))


def eligible(claim):
    return (claim.get("origin") == GENERATED and claim.get("status") == "Supported"
            and claim.get("sourceId") and claim_passages(claim))


def preserved(original, revised, embed=None):
    """Each old claim needs an individually verified counterpart from its own source."""
    vectors = []
    if embed:
        try:
            vectors = embed([item["text"] for item in [*original, *revised]])
        except (ValueError, RuntimeError, OSError):
            pass
    for index, old in enumerate(original):
        text = old["text"]
        for offset, candidate in enumerate(revised):
            new = candidate["text"]
            if (candidate["sourceId"] != old["sourceId"]
                    or numbers(text) != numbers(new) or not terms(text) <= terms(new)
                    or bool(NEGATION.search(text)) != bool(NEGATION.search(new))
                    or certainty_overstated(new, [text])):
                continue
            if not (has_proposition_overlap(text, [new]) and has_proposition_overlap(new, [text])):
                continue
            if len(vectors) == len(original) + len(revised):
                similarity = sum(a * b for a, b in zip(vectors[index], vectors[len(original) + offset]))
                if similarity < 0.75:
                    continue
            break
        else:
            return False
    return True
