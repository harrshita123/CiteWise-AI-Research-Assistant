"""Bounded evidence recovery and research-question coverage for Research Studio.

When too few approved sources have indexed full text, CiteWise widens the search (further result pages
and one query per research question), keeps only relevant records with a potential open-access location,
and acquires them one at a time through the same lawful, identity-checked pipeline until the evidence
target, the attempt cap or the time budget is reached. Nothing here generates text with a model.

Coverage is measured per research question with the local embedding model: for every indexed source the
best-matching passages are scored by cosine similarity. A question is ``covered`` when two or more sources
have a relevant passage, ``limited`` with one, and ``missing`` with none. This describes the evidence
CiteWise holds, not the published literature as a whole.
"""
from math import sqrt
import re

from .publication_metadata import normalized_title
from .studio_writing import is_bibliography

OPEN_TIERS = {"open_pdf", "arxiv", "open_access"}
# MiniLM cosine similarity of a passage that addresses the question (measured on indexed review papers).
RELEVANT = 0.60
EXCLUDED_STATUSES = {"conflicting", "retracted", "withdrawn"}


def research_questions(project, limit=6):
    """The project's research questions, one per line; the objectives or topic when none are recorded."""
    questions = [" ".join(line.strip(" -•*0123456789.)").split()) for line in
                 str(project.get("researchQuestions") or "").splitlines()]
    questions = [question for question in questions if len(question.split()) >= 4]
    if not questions:
        questions = [value for value in (project.get("objectives"), project.get("topic")) if value and value.strip()]
    return list(dict.fromkeys(questions))[:limit]


def _cosine(left, right):
    dot = sum(a * b for a, b in zip(left, right))
    norm = sqrt(sum(a * a for a in left)) * sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0


def measure_coverage(ingestion, owner, paper_ids, questions, per_paper=3):
    """Score each question against the indexed passages of every source (no model calls)."""
    embeddings = ingestion.embeddings
    rows = []
    if not questions:
        return []
    for question, query in zip(questions, embeddings.embed(questions)):
        supporting = []
        for paper_id in paper_ids:
            try:
                passages = ingestion.vectors.search(owner, paper_id, query, limit=per_paper)
            except Exception:
                continue
            passages = [passage for passage in passages if not is_bibliography(passage.section, passage.text)]
            texts = [passage.text for passage in passages]
            if not texts:
                continue
            scores = [_cosine(query, vector) for vector in embeddings.embed(texts)]
            best = max(range(len(scores)), key=scores.__getitem__)
            if scores[best] >= RELEVANT:
                supporting.append({"paperId": paper_id, "score": round(scores[best], 3),
                                   "page": passages[best].page_number, "section": passages[best].section})
        supporting.sort(key=lambda row: -row["score"])
        rows.append({"question": question, "sources": supporting,
                     "status": "covered" if len(supporting) >= 2 else "limited" if supporting else "missing"})
    return rows


def recovery_queries(project, body_type, pages=(2, 3), focus=()):
    """Widen discovery by topic and prioritize questions with known missing evidence."""
    base = {"topic": project["topic"][:300], "domain": (project.get("domain") or "")[:150],
            "problem": (project.get("problem") or "")[:4000], "objectives": (project.get("objectives") or "")[:4000],
            "keywords": [str(word)[:80] for word in (project.get("keywords") or [])][:8]}
    queries = [body_type(**base, page=page) for page in pages]
    question_queries = []
    for question in (focus[:4] or research_questions(project, limit=4)):
        if question != project["topic"]:
            question_queries.append(body_type(**{**base, "topic": question[:300]}, page=1))
    return question_queries + queries if focus else queries + question_queries


def section_focus(project, section_id, limit=4):
    """Search phrases for one manuscript section: what its unsupported or removed statements and its noted
    missing evidence asked for, anchored to the topic. Empty when the section does not exist."""
    section = next((row for row in project.get("sections", []) if row.get("id") == section_id), None)
    if section is None:
        return ()
    topic = " ".join(str(project.get("topic") or "").split())[:160]
    texts = [str(item) for item in ((section.get("generated") or {}).get("missing") or [])]
    texts += [claim["text"] for claim in project.get("claims", []) if claim.get("sectionId") == section_id
              and claim.get("status") in {"Unsupported", "Conflicting", "Partially supported", "Insufficient evidence"} and claim.get("text")]
    texts += [row["text"] for row in (project.get("verification") or {}).get("removed", []) if row.get("sectionId") == section_id
              and row.get("text")]
    if not texts:
        # Nothing recorded as missing: search for the section's subject within each research question.
        texts = [f"{section['title']} {question}" for question in research_questions(project, limit=2)] or [section["title"]]
    phrases = []
    for text in texts:
        words = [word for word in re.findall(r"[^\W_][\w'-]*", text) if len(word) > 3][:12]
        if words:
            phrases.append(" ".join(words))
    queries = [f"{topic} {phrase}"[:300] for phrase in dict.fromkeys(phrases)]
    return tuple(queries[:limit])


def coverage_recovery_target(indexed, target, coverage):
    if indexed >= target and any(row["status"] == "missing" for row in coverage):
        return max(target, min(indexed + 2, 20))
    return target


def known_keys(candidates):
    keys = set()
    for row in candidates:
        for value in (row.get("registryId"), row.get("id")):
            if value:
                keys.add(("id", str(value)))
        if row.get("doi"):
            keys.add(("doi", str(row["doi"]).casefold()))
        if row.get("title"):
            keys.add(("title", normalized_title(row["title"])))
    return keys


def record_keys(record):
    keys = {("id", str(record["id"]))}
    if record.get("doi"):
        keys.add(("doi", str(record["doi"]).casefold()))
    if record.get("title"):
        keys.add(("title", normalized_title(record["title"])))
    return keys


def eligible(record, known):
    return (record.get("status") not in EXCLUDED_STATUSES and record.get("access") in OPEN_TIERS
            and not record.get("paper_id") and not (record_keys(record) & known))


def source_from_record(record):
    """The project source shape the Studio UI stores for an academic discovery record."""
    return {"id": record["id"], "title": record["title"], "authors": ", ".join(record.get("authors") or []),
            "date": str(record.get("year") or ""), "url": record.get("landing_url") or "", "doi": record.get("doi"),
            "venue": record.get("venue"), "abstract": record.get("abstract"), "pdfUrl": record.get("pdf_url"),
            "providers": record.get("sources") or [], "identity": str(record.get("status") or "").replace("_", " "),
            "provenance": "Academic discovery", "registryId": record["id"], "fullTextGrant": record.get("full_text_grant"),
            "access": record.get("access"), "publicationType": record.get("publication_type"),
            "recovered": True}
