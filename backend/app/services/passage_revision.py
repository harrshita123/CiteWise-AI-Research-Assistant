"""Plan small originality edits from verified generated text and check the candidate's facts."""
import re

from .claim_verification import certainty_overstated, has_proposition_overlap
from .manuscript_engine import GENERATED, claim_passages
from .revision_gate import numbers, terms

PARAGRAPH = re.compile(r"\S[\s\S]*?(?=\n\s*\n|\Z)")
NEGATION = re.compile(r"\b(?:not|no|never|neither|nor|without|none|cannot)\b|n't", re.I)


def target_passages(section, claims, matches):
    body = section.get("body", "")
    for paragraph in PARAGRAPH.finditer(body):
        text = paragraph[0].rstrip()
        start, end = paragraph.start(), paragraph.start() + len(text)
        overlaps = [item for item in matches if item["start"] < end and start < item["end"]]
        if not overlaps or len(text) > 1800 or any(row["start"] < start or row["end"] > end for row in overlaps):
            continue
        records = [row for row in claims if row.get("sectionId") == section["id"] and row.get("text")
                   and row["text"] in text]
        if not records or len(records) > 5:
            continue
        remaining = text
        for row in records:
            if (row.get("origin") != GENERATED or row.get("status") != "Supported"
                    or not row.get("sourceId") or not claim_passages(row) or body.count(row["text"]) != 1):
                break
            remaining = remaining.replace(row["text"], "", 1)
        else:
            # Any wording outside the recorded generated claims belongs to the author.
            if not remaining.strip():
                yield {"text": text, "claim_ids": [row["id"] for row in records], "start": start,
                       "end": end, "match_ids": [row["id"] for row in overlaps]}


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
