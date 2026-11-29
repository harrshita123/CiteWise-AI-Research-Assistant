"""Field-specific, deterministic literature matrix extraction from indexed full text.

No model call is made. For each field CiteWise retrieves passages with a
field-specific query, prefers passages from matching paper sections, splits them
into sentences, and accepts a sentence only when it passes that field's
validator. Bibliography entries, author lists, affiliations, and titles of cited
works are rejected. A field with no acceptable sentence is "Not reported".
Every accepted value is an exact quotation with its page or section locator.
"""
import re

from .studio_writing import is_bibliography

NOT_REPORTED = "Not reported"

FIELDS = {
    "objective": {
        "label": "Research objective",
        "query": "aim objective purpose of this study we investigate this paper examines research question",
        "sections": r"abstract|introduction|objective|aim|purpose|background",
        "require": r"\b(?:(?:aim|purpose|objective|goal)s? of (?:this|the present|our) (?:study|paper|review|survey|work|article|research)|"
                   r"(?:this|the present|our) (?:study|paper|review|survey|work|article|research) (?:aims|aimed|seeks|sought|investigates|examines|explores|assesses|evaluates|presents|proposes|analy[sz]es|reviews)|"
                   r"we (?:aim|aimed|investigate|examine|explore|assess|evaluate|propose|present|analy[sz]e)|"
                   r"in this (?:study|paper|review|work|article),? we)\b",
    },
    "methods": {
        "label": "Methods",
        "query": "methods study design procedure data collection analysis approach model experiment we used",
        "sections": r"method|material|design|procedure|approach|experiment|data|protocol|model|framework|setup",
        "require": r"\b(?:we (?:used|use|conducted|collected|trained|applied|employed|designed|developed|performed|sampled|recruited|surveyed|measured|implemented|propose)|"
                   r"(?:was|were) (?:used|conducted|collected|trained|applied|employed|performed|measured|sampled|recruited|analy[sz]ed|assessed|estimated)|"
                   r"survey|questionnaire|randomi[sz]ed|regression|cross-sectional|longitudinal|cohort|sampling|fine-tun|retriev\w+ module|"
                   r"meta-analysis|systematic review|interviews?|simulation|benchmark)\b",
    },
    "population": {
        "label": "Dataset or population",
        "query": "participants sample dataset corpus population cohort subjects samples collected n =",
        "sections": r"method|material|participant|data|sample|population|experiment|setup|study area|corpus",
        "require": r"\b(?:participants?|patients?|respondents?|students?|adolescents?|adults?|children|subjects?|individuals|"
                   r"cohort|sample of|samples|dataset|data ?set|corpus|benchmarks?|questions|documents|images|records|"
                   r"specimens|species|stations|sites|households|users)\b|\bn\s*=\s*\d",
    },
    "metrics": {
        "label": "Evaluation metrics",
        "query": "evaluation metrics measured accuracy precision recall F1 score outcome measure statistical analysis",
        "sections": r"method|evaluation|metric|measure|analysis|result|experiment",
        "require": r"\b(?:(?:measured|assessed|evaluated|quantified) (?:by|using|with|in terms of)|(?:was|were) (?:measured|assessed|quantified|evaluated)|"
                   r"metrics?|outcome measures?|primary outcome|secondary outcome|(?<!-)\bscales?|inventory|questionnaire|"
                   r"(?:accuracy|precision|recall|F1|F-score|AUC|RMSE|MAE|BLEU|ROUGE|BERTScore|exact match|perplexity|"
                   r"odds ratio|hazard ratio|effect size|prevalence|concentration|abundance)\b.{0,60}\b(?:of|was|were|=|reached|achieved)\b)",
    },
    "findings": {
        "label": "Findings",
        "query": "results show found significant improvement increase decrease associated our findings indicate",
        "sections": r"result|finding|discussion|conclusion|abstract|evaluation",
        "require": r"\b(?:found|find|show(?:s|ed|n)?|demonstrat\w+|reveal\w*|indicat\w+|suggest\w*|observ\w+|"
                   r"associated with|significant(?:ly)?|improv\w+|reduc\w+|increas\w+|decreas\w+|outperform\w*|"
                   r"higher|lower|correlated)\b",
    },
    "limitations": {
        "label": "Limitations",
        "query": "limitations of this study however cannot future work small sample bias constrained",
        "sections": r"limitation|discussion|conclusion|future|threat",
        "require": r"\b(?:limitations?|limited (?:by|to|in)|small sample|caution|shortcomings?|"
                   r"(?:could|did|was|were) not (?:be )?(?:include|includ\w+|assess\w*|measur\w+|generali[sz]\w*|control\w*|account\w*)|"
                   r"future (?:work|research|studies) (?:should|could|is needed|are needed))\b",
    },
    "contribution": {
        "label": "Contribution",
        "query": "our main contribution we propose we introduce this paper presents novel",
        "sections": r"abstract|introduction|contribution|conclusion",
        "require": r"\b(?:contribut\w+|we (?:propose|introduce|present|develop|provide|demonstrate|show)|"
                   r"this (?:paper|study|work|review) (?:proposes|introduces|presents|provides|offers|contributes|demonstrates)|"
                   r"novel|first to)\b",
    },
    "conflict": {
        "label": "Conflicting evidence",
        "query": "in contrast to previous studies inconsistent conflicting mixed results contrary to prior findings",
        "sections": r"discussion|result|related|background|introduction",
        "require": r"\b(?:in contrast(?: to)?|contrary to|inconsisten\w+|conflicting|contradict\w+|mixed (?:results|findings|evidence)|"
                   r"did not replicate|unlike (?:previous|prior|earlier))\b",
    },
}

_AFFILIATION = re.compile(r"\b(?:University|Universit[ée]|Institute|Department|Dept\.|Faculty|School of|College|Laboratory|"
                          r"Hospital|Corresponding author|e-?mail|@|ORCID)\b", re.I)
_NAME_LIST = re.compile(r"(?:\b[A-Z][a-z'\-]+(?:\s[A-Z]\.?){0,2}\s?[A-Z][a-z'\-]+,\s*){2,}")
_INITIALS = re.compile(r"\b[A-Z]\.\s?(?:[A-Z]\.\s?)?[A-Z][a-z'\-]+")
_CITATION_TAIL = re.compile(r"\(\s*[A-Z][^()]{0,80}(?:19|20)\d{2}[a-z]?\s*\)|\[\d+(?:[,–-]\s*\d+)*\]")
_VERB = re.compile(r"\b(?:is|are|was|were|has|have|had|be|been|show\w*|found|find\w*|use\w*|propos\w*|present\w*|"
                   r"provid\w*|demonstrat\w*|suggest\w*|indicat\w*|report\w*|conduct\w*|examin\w*|investigat\w*|"
                   r"measur\w*|analy[sz]\w*|improv\w*|reduc\w*|increas\w*|decreas\w*|can|may|could|did|do|does|"
                   r"will|would|should|remains?|\w{3,}ed)\b", re.I)
_STRONG_POPULATION = (r"\b(?:participants?|patients?|respondents?|students?|adolescents?|adults?|children|cohort|"
                      r"dataset|data ?set|corpus|benchmarks?|sample of)\b|\bn\s*=\s*\d")
_COUNTED_UNITS = (r"\b\d[\d,]*\s+(?:[\w-]+\s){0,2}(?:questions|documents|images|records|samples|users|sites|stations|"
                  r"species|households|specimens|individuals|subjects|articles|studies|posts|accounts|schools)\b")
# Fields that describe outcomes claim their sentences before metrics, so a reported result
# is not misfiled as an evaluation metric.
EXTRACTION_ORDER = ("objective", "methods", "population", "findings", "limitations", "contribution", "metrics", "conflict")


def sentences(text):
    cleaned = re.sub(r"(?<=\w)-\s+(?=[a-z])", "", " ".join((text or "").split()))
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z(\[])", cleaned):
        sentence = sentence.strip()
        if 40 <= len(sentence) <= 420 and sentence[-1:] in ".!?":
            yield sentence


_PROCESS = re.compile(r"\b(?:search (?:strategy|terms|string)|keywords? such as|databases? (?:searched|including)|PRISMA|"
                      r"inclusion criteria|exclusion criteria|screen(?:ed|ing) (?:of )?(?:titles|abstracts|records)|"
                      r"quality assessment|CASP|risk of bias tool|eligible studies)\b", re.I)
# Fields that must describe the paper's own work, not the works it cites or how it searched.
OWN_WORK_FIELDS = {"objective", "findings", "contribution", "limitations", "metrics"}


def rejected(sentence):
    """Reasons a sentence can never be a matrix value."""
    if is_bibliography(None, sentence) or re.search(r"\bdoi\b|doi\.org|https?://|\bet al\.\s*\(?(?:19|20)\d{2}", sentence, re.I):
        return "bibliography"
    if _AFFILIATION.search(sentence):
        return "affiliation"
    if _NAME_LIST.search(sentence) or len(_INITIALS.findall(sentence)) >= 2:
        return "author_list"
    if not _VERB.search(sentence):
        return "no_verb_title_or_fragment"
    letters = [word for word in re.findall(r"[A-Za-z]{4,}", sentence)]
    if letters and sum(word[0].isupper() for word in letters) / len(letters) > .6:
        return "title_case_heading_or_citation"
    stripped = _CITATION_TAIL.sub("", sentence)
    if len(stripped.split()) < 7:
        return "citation_only"
    return None


def accept(field, sentence, section):
    rule = FIELDS[field]
    if rejected(sentence):
        return 0
    if not re.search(rule["require"], sentence, re.I):
        return 0
    if field in OWN_WORK_FIELDS and field != "methods" and _PROCESS.search(sentence):
        return 0
    if field == "methods" and re.match(r"^\s*(?:\[\d|\(?[A-Z][a-z]+ et al\.)", sentence):
        return 0  # Describes a cited work's method.
    if field in {"objective", "contribution", "findings"} and _CITATION_TAIL.search(sentence):
        return 0  # Attributed to another publication.
    score = 1 + len(re.findall(rule["require"], sentence, re.I))
    if section and re.search(rule["sections"], section, re.I):
        score += 3
    if field == "population" and not re.search(_STRONG_POPULATION, sentence, re.I) and not re.search(_COUNTED_UNITS, sentence, re.I):
        return 0  # Generic nouns such as "questions" or "records" only count with a stated size.
    if field == "contribution" and re.search(r"\b(?:we|our|this (?:paper|study|work))\b", sentence, re.I):
        score += 2
    if field == "metrics" and re.search(r"\d", sentence):
        score += 1
    if field != "conflict" and section and re.search(r"related work|background|literature review", section, re.I):
        score -= 2  # Statements about other people's work are not this paper's own fields.
    return max(score, 0)


def extract_paper(ingestion, owner, paper, *, per_field=4):
    """Return ({field: cell}, retrieval_failures). Cells carry quote and locator."""
    queries = [FIELDS[field]["query"] for field in EXTRACTION_ORDER]
    try:
        vectors = ingestion.embeddings.embed(queries)
    except Exception:
        return {}, 1
    cells, used = {}, set()
    failures = 0
    for field, embedding in zip(EXTRACTION_ORDER, vectors):
        try:
            passages = ingestion.vectors.search(owner, paper["_id"], embedding, per_field * 2, question=FIELDS[field]["query"])
        except Exception:
            failures += 1
            continue
        best = None
        for rank, passage in enumerate(passages[:per_field * 2]):
            if is_bibliography(passage.section, passage.text):
                continue
            for sentence in sentences(passage.text):
                if sentence in used:
                    continue
                score = accept(field, sentence, passage.section)
                if score and (best is None or (score, -rank) > best[0]):
                    best = ((score, -rank), sentence, passage)
        if best:
            _, sentence, passage = best
            used.add(sentence)
            cells[field] = {"quote": sentence, "page": passage.page_number if passage.page_number > 0 else None,
                            "section": passage.section, "chunk_index": passage.chunk_index,
                            "evidence_id": f"{paper['_id']}:{passage.chunk_index}:{passage.content_hash}"}
    return cells, failures


def locator(cell):
    return f"p. {cell['page']}" if cell.get("page") else (cell.get("section") or "")


def matrix_rows(ingestion, owner, papers, source_ids):
    """Build matrix notes {source_id: {column: text}} for indexed papers; missing fields are "Not reported"."""
    notes, details, failures = {}, {}, 0
    for paper_id, paper in papers.items():
        source_id = source_ids.get(paper_id)
        if not source_id:
            continue
        cells, failed = extract_paper(ingestion, owner, paper)
        failures += failed
        row = {}
        for field in FIELDS:
            cell = cells.get(field)
            row[field] = f"“{cell['quote']}” · {locator(cell)}".rstrip(" ·") if cell else NOT_REPORTED
        row["locator"] = "; ".join(dict.fromkeys(locator(cell) for cell in cells.values() if locator(cell))) or NOT_REPORTED
        notes[source_id] = row
        details[source_id] = cells
    return {"columns": [{"id": field, "label": rule["label"]} for field, rule in FIELDS.items()]
            + [{"id": "locator", "label": "Evidence locator"}], "notes": notes}, details, failures
