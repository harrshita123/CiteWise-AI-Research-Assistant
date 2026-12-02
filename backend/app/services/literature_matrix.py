"""Field-specific, deterministic literature matrix extraction from indexed full text.

No model call is made. For each field CiteWise retrieves passages with a
field-specific query, prefers passages from matching paper sections, splits them
into sentences, and accepts a sentence only when it passes that field's
validator. Bibliography entries, author lists, affiliations, and titles of cited
works are rejected. A field with no acceptable sentence is marked as absent
from the retrieved passages.
Every accepted value is an exact quotation with its page or section locator.
"""
import re

from .studio_writing import is_bibliography

NOT_REPORTED = "Not reported"
# What CiteWise can honestly say when the retrieved passages lack a field: the full paper may still report it.
NOT_FOUND = "Not found in retrieved passages"
EMPTY_VALUES = {"", NOT_REPORTED, NOT_FOUND}
NOT_APPLICABLE = "Not applicable"
DESIGN_COLUMN = "Study design"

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
    "sample_size": {
        "label": "Sample size",
        "query": "sample size number of participants observations records included enrolled dataset consists of n =",
        "sections": r"method|material|participant|data|sample|population|experiment|study area|corpus",
        "require": r"\b(?:n\s*=\s*\d[\d,]*|(?:sample size|enrollment|cohort size)\s*(?:was|of|=|:)\s*\d[\d,]*"
                   r"|\d[\d,]*\s+(?:participants|patients|respondents|observations|samples|records|studies|documents|sites))\b",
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
        # A reported result: a results/own-work subject with a reporting verb, a statistic, or an explicit
        # effectiveness judgement. Comparative words alone ("higher", "lower") do not make a finding.
        "require": r"\b(?:(?:we|this (?:study|review|survey|analysis|paper|work)|our (?:results|findings|analysis|experiments)|"
                   r"(?:the )?(?:results|findings|analys[ie]s|evidence|experiments)) (?:\w+ ){0,3}?(?:show|shows|showed|shown|found|find|finds|"
                   r"indicat\w+|reveal\w*|demonstrat\w+|suggest\w*|confirm\w*)|(?:was|were|is|are) (?:significantly |positively |negatively )?"
                   r"associated with|significantly|outperform\w*|(?:improv|reduc|increas|decreas)\w* (?:\w+ ){0,4}by \d|"
                   r"\d+(?:\.\d+)?\s?%|\bp\s?[<=]\s?0?\.\d|(?:is|are|was|were|represents?|remains?) (?:a |an |the )?(?:\w+ ){0,2}?"
                   r"(?:effective|ineffective|promising|superior|inferior)\b)",
    },
    "limitations": {
        "label": "Limitations",
        "query": "limitations of this study however cannot future work small sample bias constrained",
        "sections": r"limitation|discussion|conclusion|future|threat",
        # Limitations of the paper's own work, not the word "limitation" about a technique it describes.
        "require": r"\b(?:limitations? of (?:this|our|the present|the current) (?:study|review|survey|work|analysis|paper|research)|"
                   r"(?:this|our|the present) (?:study|review|survey|work|analysis|paper|research) (?:\w+ ){0,2}(?:has|had|have|is|was|were|are) "
                   r"(?:\w+ ){0,2}(?:limit\w*|constrain\w*|restricted)|(?:a|one|another|the main|a key|an important|a major) limitation|"
                   r"small sample|(?:we|this study|this review) (?:did|could) not|future (?:work|research|studies) (?:should|could|is needed|are needed|will))\b",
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
        # Disagreement between bodies of evidence, not inconsistency inside a model's output.
        "require": r"\b(?:in contrast(?: to)? (?:\w+ ){0,3}?(?:previous|prior|earlier|other|existing|these) (?:studies|findings|results|work|reports)|"
                   r"in contrast, (?:\w+ ){0,4}?(?:studies|findings|results|trials|reports)|contrary to (?:\w+ ){0,3}?(?:previous|prior|earlier|other|existing|these)|"
                   r"(?:inconsistent|conflicting|contradictory|mixed) (?:results|findings|evidence)|"
                   r"(?:results|findings|evidence) (?:\w+ ){0,2}(?:are|were|remain) (?:inconsistent|conflicting|contradictory|mixed)|"
                   r"did not replicate|unlike (?:previous|prior|earlier) (?:studies|findings|work))\b",
    },
}

_AFFILIATION = re.compile(r"\b(?:University|Universit[ée]|Institute|Department|Dept\.|Faculty|School of|College|Laboratory|"
                          r"Hospital|Corresponding author|e-?mail|@|ORCID)\b", re.I)
_ADMINISTRATIVE = re.compile(r"^\s*(?:author(?:ship)? contributions?|acknowledg\w+|funding|competing interests|"
                             r"conflicts? of interest|declaration of interests|data availability)\b", re.I)
_NAME_LIST = re.compile(r"(?:\b[A-Z][a-z'\-]+(?:\s[A-Z]\.?){0,2}\s?[A-Z][a-z'\-]+,\s*){2,}")
_INITIALS = re.compile(r"\b[A-Z]\.\s?(?:[A-Z]\.\s?)?[A-Z][a-z'\-]+")
_CITATION_TAIL = re.compile(r"\(\s*[A-Z][^()]{0,80}(?:19|20)\d{2}[a-z]?\s*\)|\[\d+(?:[,–-]\s*\d+)*\]")
_VERB = re.compile(r"\b(?:is|are|was|were|has|have|had|be|been|show\w*|found|find\w*|use\w*|propos\w*|present\w*|"
                   r"provid\w*|demonstrat\w*|suggest\w*|indicat\w*|report\w*|conduct\w*|examin\w*|investigat\w*|"
                   r"measur\w*|analy[sz]\w*|improv\w*|reduc\w*|increas\w*|decreas\w*|can|may|could|did|do|does|"
                   r"will|would|should|remains?|\w{3,}ed)\b", re.I)
_STRONG_POPULATION = (r"\b(?:participants?|patients?|respondents?|students?|adolescents?|adults?|children|cohort|"
                      r"sample of)\b|\bn\s*=\s*\d|\b(?:our|this|the present|a new|the collected) (?:dataset|data ?set|corpus|benchmark)\b")
_COUNTED_UNITS = (r"\b\d[\d,]*\s+(?:[\w-]+\s){0,2}(?:questions|documents|images|records|samples|users|sites|stations|"
                  r"species|households|specimens|individuals|subjects|articles|studies|posts|accounts|schools)\b")
# Fields that describe outcomes claim their sentences before metrics, so a reported result
# is not misfiled as an evaluation metric.
EXTRACTION_ORDER = ("objective", "methods", "population", "sample_size", "findings", "limitations", "contribution", "metrics", "conflict")
_ABSENCE_FIELDS = {"population": r"study population|cohort|dataset",
                   "sample_size": r"sample size|enrollment",
                   "metrics": r"evaluation metrics?|outcome measures?",
                   "limitations": r"study limitations"}


def reported_absence(field, sentence):
    subject = _ABSENCE_FIELDS.get(field)
    if not subject or _CITED_STUDY.search(sentence):
        return None
    match = re.fullmatch(rf"(?:the |our )?(?:{subject}) (?:is|are|was|were) not (reported|applicable)"
                         r"(?: (?:in|to) (?:this|the present|our) (?:study|review|analysis|paper|article))?[.!]",
                         sentence, re.I)
    if match:
        return NOT_REPORTED if match[1].casefold() == "reported" else NOT_APPLICABLE
    return None


def sentences(text):
    cleaned = re.sub(r"(?<=\w)-\s+(?=[a-z])", "", " ".join((text or "").split()))
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z(\[])", cleaned):
        sentence = sentence.strip()
        if 20 <= len(sentence) <= 420 and sentence[-1:] in ".!?" and (
                len(sentence) >= 40 or any(reported_absence(field, sentence) for field in _ABSENCE_FIELDS)):
            yield sentence


_PROCESS = re.compile(r"\b(?:search (?:strategy|terms|string)|keywords? such as|databases? (?:searched|including)|PRISMA|"
                      r"inclusion criteria|exclusion criteria|screen(?:ed|ing) (?:of )?(?:titles|abstracts|records)|"
                      r"quality assessment|CASP|risk of bias tool|eligible studies)\b", re.I)
# Fields that must describe the paper's own work, not the works it cites or how it searched.
OWN_WORK_FIELDS = {"objective", "findings", "contribution", "limitations", "metrics"}


# Layout debris the sentence splitter can glue into a sentence: running heads, figure captions, numbered subheads.
_LAYOUT = re.compile(r"\b[A-Z]{3,}(?:\s+(?:AND\s+|OF\s+)?[A-Z]{3,})+\b|\b(?:Figure|Fig\.|Table)\s*\d+\s*[:.]|"
                     r"(?<=[a-z.,]\s)\d+(?:\.\d+)+\s+[A-Z][a-z]+|\s\d{1,2}\)\s+[A-Z][a-z]+|\bbut also The\b")
# A sentence that reports someone else's study ("A study by Mohanty used ...") is not this paper's own field.
_CITED_STUDY = re.compile(r"^(?:A|One|Another|The) (?:study|paper|work|review|survey|experiment) (?:by|from|of) [A-Z]|"
                          r"^According to\b|\b[A-Z][a-z]+ et al\.?|\(\s*[A-Z][^()]{0,60}(?:19|20)\d{2}[a-z]?\s*\)|\[\d+(?:[,–-]\s*\d+)*\]")


def rejected(sentence):
    """Reasons a sentence can never be a matrix value."""
    if _ADMINISTRATIVE.search(sentence):
        return "administrative_text"
    if not re.match(r"^[A-Z0-9\"“(]", sentence):
        return "fragment"  # Starts mid-sentence at a chunk boundary.
    if _LAYOUT.search(sentence) or re.search(r"[a-z]{2}\. [a-z]{3,}|\b(?:Table|Figure|Fig\.)\s*\d+\s+(?:indicates|shows|presents)\b",
                                             sentence):
        return "layout_debris"
    # "Belenky et al. (2003) [5] showed that ..." reports a finding; only a citation that is not followed by a
    # reporting verb looks like a reference-list entry (measured: such findings were discarded as bibliography).
    reported = re.search(r"\bet al\.?\s*\(?(?:19|20)\d{2}[a-z]?\)?(?:\s*\[\d+(?:[,–-]\s*\d+)*\])?\s+(?:also\s+)?"
                         r"(?:show|found|find|report|demonstrat|observ|conclud|suggest|not|argu|propos|examin|investigat|"
                         r"describ|indicat|measur|assess|compar|evaluat|estimat)\w*", sentence, re.I)
    if is_bibliography(None, sentence) or re.search(r"\bdoi\b|doi\.org|https?://", sentence, re.I) or (
            not reported and re.search(r"\bet al\.\s*\(?(?:19|20)\d{2}", sentence, re.I)):
        return "bibliography"
    if _AFFILIATION.search(sentence):
        return "affiliation"
    if _NAME_LIST.search(sentence) or len(_INITIALS.findall(sentence)) >= 2:
        return "author_list"
    from .manuscript_engine import glued_heading
    if glued_heading(sentence) or re.search(r"\b(?:[A-Z][a-z]+\s+){2,}(?:in|and|of)\s+(?:[A-Z][A-Za-z]+\s+){1,}(?:While|The|This|In)\s", sentence):
        return "glued_heading"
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
    if reported_absence(field, sentence):
        return 1
    if rejected(sentence):
        return 0
    if not re.search(rule["require"], sentence, re.I) or semantic_mismatch(field, sentence, section):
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
        if field in {"objective", "contribution"}:
            # Aims and contributions are stated in the abstract and introduction: always consider the opening chunks.
            preview = getattr(ingestion.vectors, "preview", None)
            try:
                opening = preview(owner, paper["_id"], 0, 4) if preview else []
            except Exception:
                opening = []
            seen = {passage.chunk_index for passage in passages}
            passages = list(passages[:per_field * 2]) + [row for row in opening if row.chunk_index not in seen]
        best = None
        for rank, passage in enumerate(passages[:per_field * 2 + 4]):
            if is_bibliography(passage.section, passage.text):
                continue
            for sentence in sentences(passage.text):
                if sentence in used and field != "sample_size":
                    continue
                if (field == "sample_size" or reported_absence(field, sentence)) and not guard(field, sentence, passage.section):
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


def cell_summary(field, cell):
    if not cell:
        return NOT_FOUND
    state = reported_absence(field, cell["quote"])
    summary = f"“{cell['quote']}” · {locator(cell)}".rstrip(" ·")
    return f"{state} · {summary}" if state else summary


def matrix_rows(ingestion, owner, papers, source_ids):
    """Build matrix notes with evidence quotes and explicit missing-value states."""
    notes, details, failures = {}, {}, 0
    for paper_id, paper in papers.items():
        source_id = source_ids.get(paper_id)
        if not source_id:
            continue
        cells, failed = extract_paper(ingestion, owner, paper)
        failures += failed
        # The quick rule-based pass is a preliminary view: a value must also pass the field guard used for
        # model-assisted extraction, so a sentence that only shares a keyword with the field is dropped.
        cells = {field: cell for field, cell in cells.items() if guard(field, cell["quote"], cell["section"])}
        row = {}
        for field in FIELDS:
            cell = cells.get(field)
            row[field] = cell_summary(field, cell)
        row["design"] = design_summary({**cells, **design_candidates(ingestion, owner, paper)})
        row["locator"] = "; ".join(dict.fromkeys(locator(cell) for cell in cells.values() if locator(cell))) or NOT_FOUND
        notes[source_id] = row
        details[source_id] = cells
    return {"columns": [{"id": "design", "label": DESIGN_COLUMN}]
            + [{"id": field, "label": rule["label"]} for field, rule in FIELDS.items()]
            + [{"id": "locator", "label": "Evidence locator"}], "notes": notes,
            "generated": {source_id: dict(row) for source_id, row in notes.items()}}, details, failures


# --- Model-assisted selection -------------------------------------------------------------------------------
# Rules gather clean candidate sentences per field; a bounded local-model call only chooses which candidate (if
# any) answers each field, by ID. Values therefore stay exact quotations with locators. Each choice must still
# pass a field guard, so a misclassified sentence (an introduction line as a "metric") is dropped.
ASSISTED_VERSION = "matrix-assisted-v3"
MAX_CANDIDATE_CHARS = 360
_GUARDS = {
    "objective": r"\b(?:aims?|aimed|objectives?|purpose|goal|this (?:paper|study|review|article|work|survey)|"
                 r"we (?:present|review|propose|examine|investigate|explore|assess|evaluate|analy[sz]e))\b",
    "methods": FIELDS["methods"]["require"] + r"|\b(?:method\w*|approach|model|algorithm|architecture|trained|dataset|framework|"
                                               r"collected|analy[sz]ed|reviewed|selected|searched)\b",
    "population": _STRONG_POPULATION + "|" + _COUNTED_UNITS + r"|\b(?:datasets?|data ?sets?|corpus|benchmark)\b",
    # Concrete measures only; "precision" in "precision agriculture" and generic "metrics" do not count.
    "metrics": r"\b(?:accuracy|precision(?! (?:agriculture|farming|livestock|irrigation|spraying|application))|recall|F1|"
               r"F-score|AUC|ROC|RMSE|MAE|MSE|R2|R²|sensitivity|specificity|error rate|mean (?:absolute|squared) error|"
               r"BLEU|ROUGE|odds ratio|hazard ratio|effect size|correlation coefficient|confidence interval|p\s?[<=]\s?0?\.\d|"
               r"Likert|questionnaire|(?:was|were) measured (?:by|using|with|as))\b",
    "findings": r"\b(?:show\w*|found|find\w*|reveal\w*|indicat\w*|demonstrat\w*|suggest\w*|achiev\w*|improv\w*|reduc\w*|"
                r"increas\w*|decreas\w*|outperform\w*|associated|significant\w*|\d+(?:\.\d+)?\s?%)\b",
    "limitations": r"\b(?:limit\w*|constrain\w*|challeng\w*|drawback\w*|shortcoming\w*|lack\w*|insufficient|bias\w*|"
                   r"cannot|could not|did not|not (?:yet|able)|barrier\w*|future (?:work|research|studies))\b",
    "contribution": r"\b(?:contribut\w*|novel\w*|we (?:propose|present|introduce|provide)|"
                    r"this (?:paper|study|review|work) (?:provides|offers|presents|proposes|introduces|contributes))\b",
    "conflict": FIELDS["conflict"]["require"],
    "sample_size": FIELDS["sample_size"]["require"],
}


# --- Semantic field checks ----------------------------------------------------------------------------------
# A sentence can contain a field's keywords and still mean something else: an expectation is not a finding, an
# overcome limitation is an advantage, a planned procedure is not a completed method, and a prevalence figure in
# an introduction describes the world, not the study's sample. These checks are discipline-independent wording.
_HYPOTHESIS = re.compile(r"\b(?:we |it (?:is|was) )?(?:hypothesi[sz]\w*|expect(?:ed|s)? (?:that|to)|predict(?:ed|s)? that|"
                         r"we (?:anticipate|conjecture|speculate)|(?:is|are) (?:likely|unlikely) to|will (?:likely |probably )?"
                         r"(?:increase|decrease|improve|reduce|lead|result|show|be associated))\b", re.I)
_REPORTED_RESULT = re.compile(r"\b(?:found|showed|shows|revealed|demonstrated|observed|confirmed|resulted|"
                              r"(?:was|were) (?:supported|confirmed|rejected)|results? (?:show|indicate|suggest))\b", re.I)
_ADVANTAGE = re.compile(r"\b(?:overcom\w*|address(?:es|ed|ing)?|mitigat\w*|alleviat\w*|resolv\w*|remov(?:es|ed|ing)|"
                        r"eliminat\w*|avoid\w*|without) (?:\w+ ){0,3}?(?:limitations?|constraints?|drawbacks?|shortcomings?|"
                        r"challenges?|barriers?|bias\w*)\b|\bnot limited to\b|\b(?:limitations?|drawbacks?) (?:of|in) "
                        r"(?:previous|prior|existing|earlier|traditional|conventional|current) (?:\w+ ){0,2}?"
                        r"(?:methods?|approaches|studies|work|models?|systems?|techniques?)\b", re.I)
_OWN_LIMITATION = re.compile(r"\b(?:our|this|the present|the current) (?:study|review|survey|work|analysis|paper|research|"
                             r"approach|method|model)\b|\bwe (?:did|could) not\b|\b(?:a|one|another|the main|a key|a major) "
                             r"limitation\b|\bsmall sample\b", re.I)
_PLANNED = re.compile(r"\b(?:we|the (?:authors|researchers|team)) (?:will|shall|plan to|intend to|propose to|aim to)\b|"
                      r"\bwill be (?:collected|recruited|conducted|measured|used|analy[sz]ed|performed|trained|surveyed|sampled)\b|"
                      r"\bfuture (?:work|studies|research) (?:should|could|will|may)\b", re.I)
_BACKGROUND_STATISTIC = re.compile(r"\b(?:worldwide|globally|global(?:ly)?|nationwide|(?:affects?|affected|afflicts?)|"
                                   r"prevalence|(?:is|are) estimated|million|billion|(?:each|every|per) year|annually)\b", re.I)
_STUDY_SAMPLE = re.compile(r"\b(?:recruited|enrolled|included|participated|took part|were (?:sampled|surveyed|interviewed|"
                           r"randomi[sz]ed|selected)|we (?:collected|sampled|surveyed|used|analy[sz]ed)|our (?:sample|dataset|"
                           r"cohort|data)|(?:this|the present) (?:study|analysis|work)|n\s*=\s*\d|dataset (?:consists|contains|comprises|"
                           r"includes))\b", re.I)


def semantic_mismatch(field, sentence, section=""):
    """Name why a keyword-matching sentence does not mean what the field asks for, or return None."""
    section = section or ""
    if field == "findings" and _HYPOTHESIS.search(sentence) and not _REPORTED_RESULT.search(sentence):
        return "hypothesis_not_finding"
    if field == "findings" and re.search(r"^\s*(?:introduction|background)\b", section, re.I) and not re.search(
            r"\b(?:we|our|this (?:study|paper|review|analysis|work))\b", sentence, re.I):
        return "background_statement_not_finding"
    if field == "limitations" and _ADVANTAGE.search(sentence) and not _OWN_LIMITATION.search(sentence):
        return "advantage_not_limitation"
    if field == "methods" and _PLANNED.search(sentence):
        return "planned_not_completed_method"
    if field in {"population", "sample_size"} and _BACKGROUND_STATISTIC.search(sentence) and not _STUDY_SAMPLE.search(sentence):
        return "background_statistic_not_sample"
    return None


# Study design (evidence type) read from the paper's own matrix sentences. Ordered from most to least specific,
# so a meta-analysis is not reported as a review and a review that mentions trials is not called a trial.
# Own-work wording: the design must describe what this paper did, not designs it discusses or studies it cites.
_OWN = r"(?:\b(?:we|our|this|the present|the current)\b[^.]{0,60}?)"
DESIGNS = (
    ("Meta-analysis", r"\bmeta-analy\w*|\bpooled (?:estimate|effect|analysis|odds|risk)\b"),
    ("Systematic review", r"\b(?:systematic (?:literature )?review|scoping review|PRISMA)\b"),
    ("Literature review (secondary evidence)", r"\b(?:this|the present|our) (?:narrative |literature |critical )?(?:review|survey)\b|"
                                               r"\bwe (?:review|survey|summari[sz]e|synthesi[sz]e) (?:the )?(?:literature|studies|research|recent|evidence|existing|current)\b|"
                                               r"\breview (?:of|on) (?:the )?(?:literature|existing|recent|current)\b"),
    ("Simulation or modelling study", r"\b(?:we (?:simulat\w+|ran|run|performed?) (?:\w+ ){0,3}?simulations?|simulations? (?:was|were) "
                                      r"(?:run|performed|conducted|used)|our (?:\w+ ){0,2}?(?:simulations?|monte carlo|agent-based model\w*)|"
                                      r"synthetic data (?:was|were) generated|numerical (?:model|simulation)s? (?:was|were))\b"),
    ("Proposed methodology (not yet performed)", _PLANNED.pattern),
    ("Randomized or controlled experiment", r"\b(?:randomi[sz]ed (?:controlled )?trial|(?:were|was) randomi[sz]ed (?:to|into)|"
                                            r"randomi[sz]ed (?:to|into) (?:the |an? )?(?:intervention|treatment|control)|controlled trial|RCT)\b"),
    ("Experimental study", r"\b(?:experiments? (?:was|were) (?:conducted|performed|carried out)|we (?:trained|fine-tuned|"
                           r"evaluated|benchmarked|conducted (?:an |a series of )?experiments?)|field trials? (?:was|were) (?:conducted|established))\b"),
    ("Survey study", r"\b(?:questionnaires? (?:was|were) (?:administered|completed|distributed|sent)|online survey|survey (?:was|were) "
                     r"(?:administered|conducted|distributed)|respondents (?:completed|answered|were asked))\b"),
    ("Observational study", _OWN + r"(?:cohort|cross-sectional|case-control|longitudinal|observational|retrospective|prospective)\b|"
                            r"\b(?:data|samples|measurements) (?:were|was) collected (?:at|across|over|from) [^.]{0,40}?"
                            r"(?:time points|waves|years|sites|stations|participants)\b"),
    ("Theoretical or conceptual analysis", r"\b(?:we (?:derive|propose|develop) (?:a |an )?(?:\w+ ){0,2}?(?:theoretical|conceptual|formal) "
                                           r"(?:framework|model)|theorem|we prove)\b"),
)
DESIGN_FIELDS = ("methods", "objective", "population", "sample_size", "contribution")


DESIGN_QUERY = ("study design methods we conducted a randomized trial cohort cross-sectional survey questionnaire simulation "
                "systematic review meta-analysis experiments were performed data were collected participants")
_DESIGN_SECTIONS = r"abstract|method|material|design|procedure|approach|experiment|data|participant|introduction"


def design_candidates(ingestion, owner, paper, *, limit=8):
    """Own-work sentences from the passages most about study design, preferring abstract and methods sections.
    Returns {"design_<n>": cell}. No model call: one embedding and one vector search per paper."""
    try:
        vector = ingestion.embeddings.embed([DESIGN_QUERY])[0]
        passages = ingestion.vectors.search(owner, paper["_id"], vector, limit, question=DESIGN_QUERY)
    except Exception:
        return {}
    ranked = sorted(enumerate(passages), key=lambda item: (not re.search(_DESIGN_SECTIONS, item[1].section or "", re.I), item[0]))
    cells = {}
    for _, passage in ranked:
        if is_bibliography(passage.section, passage.text) or (passage.section and re.search(
                r"related work|literature review|background|references", passage.section, re.I)):
            continue
        for sentence in sentences(passage.text):
            if rejected(sentence) or _CITED_STUDY.search(sentence) or _CITATION_TAIL.search(sentence):
                continue
            cells[f"design_{len(cells) + 1}"] = {"quote": sentence, "page": passage.page_number if passage.page_number > 0 else None,
                                                  "section": passage.section, "chunk_index": passage.chunk_index,
                                                  "evidence_id": f"{paper['_id']}:{passage.chunk_index}:{passage.content_hash}"}
    return cells


def study_design(cells):
    """Return (label, cell) for the paper's own study design, or (None, None) when its sentences do not say.
    Matrix cells are read first, then sentences from design-focused passages (keys starting with "design_")."""
    extra = sorted(key for key in cells if key.startswith("design_"))
    for label, pattern in DESIGNS:
        for field in (*DESIGN_FIELDS, *extra):
            cell = cells.get(field)
            if cell and not reported_absence(field, cell["quote"]) and re.search(pattern, cell["quote"], re.I):
                return label, cell
    return None, None


def design_summary(cells):
    label, cell = study_design(cells)
    if not label:
        return NOT_FOUND
    return f"{label} · “{cell['quote']}” · {locator(cell)}".rstrip(" ·")


def design_label(value):
    """The study-design label stored at the start of a matrix design cell, or ""."""
    value = str(value or "")
    return next((label for label, _ in DESIGNS if value.startswith(label)), "")


def guard(field, sentence, section):
    """Deterministic acceptance check for a model-selected (or rule-selected) matrix value."""
    if section and _ADMINISTRATIVE.search(section):
        return False
    if reported_absence(field, sentence):
        return not section or re.search(FIELDS[field]["sections"], section, re.I) is not None
    if rejected(sentence) or not re.search(_GUARDS[field], sentence, re.I) or semantic_mismatch(field, sentence, section):
        return False
    if field in {"objective", "contribution", "methods", "population"} and _CITED_STUDY.search(sentence):
        return False  # Describes a cited publication, not this paper.
    if field == "metrics" and not re.search(r"\d|\b(?:measured|evaluated|assessed|quantified) (?:by|using|with|as|in terms of)\b",
                                            sentence, re.I):
        return False  # A metric value or an explicit measurement; a title that names a measure is not one.
    if field in {"objective", "contribution", "findings", "limitations"} and section and \
            re.search(r"related work|literature review", section, re.I):
        return False
    if field == "sample_size" and (_CITED_STUDY.search(sentence) or _CITATION_TAIL.search(sentence)
                                   or section and re.search(r"related work|background", section, re.I)):
        return False
    return True


def candidate_sentences(ingestion, owner, paper, *, per_field=3):
    """Clean candidate sentences per field. Returns ({extract_id: candidate}, retrieval_failures)."""
    queries = [FIELDS[field]["query"] for field in EXTRACTION_ORDER]
    try:
        vectors = ingestion.embeddings.embed(queries)
    except Exception:
        return {}, 1
    found, seen, failures = {}, set(), 0
    for field, embedding in zip(EXTRACTION_ORDER, vectors):
        try:
            passages = ingestion.vectors.search(owner, paper["_id"], embedding, 6, question=FIELDS[field]["query"])
        except Exception:
            failures += 1
            continue
        if field in {"objective", "contribution"}:
            preview = getattr(ingestion.vectors, "preview", None)
            try:
                opening = preview(owner, paper["_id"], 0, 3) if preview else []
            except Exception:
                opening = []
            known = {passage.chunk_index for passage in passages}
            passages = list(passages) + [row for row in opening if row.chunk_index not in known]
        ranked = []
        for rank, passage in enumerate(passages):
            if is_bibliography(passage.section, passage.text):
                continue
            for sentence in sentences(passage.text):
                if (sentence in seen and field != "sample_size") or len(sentence) > MAX_CANDIDATE_CHARS or not guard(field, sentence, passage.section):
                    continue
                section_bonus = 2 if passage.section and re.search(FIELDS[field]["sections"], passage.section, re.I) else 0
                ranked.append((-(section_bonus + len(re.findall(_GUARDS[field], sentence, re.I))), rank, sentence, passage))
        unique = {}
        for _, _, sentence, passage in sorted(ranked, key=lambda row: row[:2]):
            unique.setdefault(sentence, passage)
        for sentence, passage in list(unique.items())[:per_field]:
            seen.add(sentence)
            found[f"e{len(found) + 1}"] = {
                "field_hint": field, "quote": sentence, "page": passage.page_number if passage.page_number > 0 else None,
                "section": passage.section, "chunk_index": passage.chunk_index,
                "evidence_id": f"{paper['_id']}:{passage.chunk_index}:{passage.content_hash}"}
    return found, failures


def assisted_cells(candidates, choices):
    """Accept guarded model choices and retain strong local matches for fields it omitted."""
    local = []
    for key, extract in candidates.items():
        field = extract.get("field_hint")
        section = extract.get("section") or ""
        if field in FIELDS and re.search(FIELDS[field]["sections"], section, re.I) and (
                reported_absence(field, extract["quote"]) or accept(field, extract["quote"], section) >= 4):
            local.append({"column": field, "extract_id": key})
    cells, used = {}, {}
    for row in [*choices, *local]:
        field, extract = row.get("column"), candidates.get(str(row.get("extract_id", "")).split(".", 1)[0])
        if field not in FIELDS or field in cells or not extract:
            continue
        previous = used.get(extract["quote"])
        if previous and {previous, field} != {"population", "sample_size"}:
            continue
        if guard(field, extract["quote"], extract["section"]):
            used[extract["quote"]] = field
            cells[field] = {key: extract[key] for key in ("quote", "page", "section", "chunk_index", "evidence_id")}
    return cells
