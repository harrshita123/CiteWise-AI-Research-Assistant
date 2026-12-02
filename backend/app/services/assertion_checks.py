"""Deterministic checks of what a manuscript statement asserts against the evidence that is meant to support it.

The model verifier decides whether a quoted passage supports a statement. These checks run after it and can only
lower its decision: they never turn an unsupported statement into a supported one, and embedding similarity is not
used here at all. Each check is phrased in general terms (no topic vocabulary), so it applies to any field.

``assertion_issues`` returns ``(severity, reason)`` pairs. Severity ``"unsupported"`` means the evidence contradicts
or misattributes the statement; ``"partial"`` means the evidence supports only part of it (added content, a changed
population or scope, an aim or simulation reported as an observed finding, an unverified study description).
Manuscript writing only: Research Q&A verification does not use this module.
"""
import re
import unicodedata

from .claim_verification import _proposition_terms
from .literature_matrix import _HYPOTHESIS, _PLANNED, _REPORTED_RESULT

# Clause boundaries inside one statement. Each clause is a separate factual assertion that needs its own support.
_CLAUSE_BREAK = re.compile(
    r";\s+|,?\s+\b(?:which|thereby|thus|leading to|resulting in|while|whereas|suggesting(?: that)?|indicating(?: that)?|"
    r"highlighting|emphasi[sz]ing|underscoring|demonstrating|contributing to|in turn)\b|,\s+and\s+(?=[a-z]+\s+(?:is|are|was|were|has|have|can|may)\b)",
    re.I)
# Source-clause boundaries: a quote often joins two findings ("A rose, while B did not change").
_QUOTE_CLAUSE = re.compile(r"[.;]\s+|,?\s+\b(?:whereas|while|but|although|however)\b\s+", re.I)
_NEGATION = re.compile(r"\b(?:not(?! only)|no|never|neither|nor|none|cannot|(?<!or )without|absence of|lack(?:ed|s)? (?:of|any)|failed to|"
                       r"null|non-?significant|insignificant|"
                       r"did not|does not|do not|was not|were not|is not|are not)\b|n['’]t\b", re.I)
# The source states an aim, plan or hypothesis rather than a result.
_AIM = re.compile(r"\b(?:aims?|aimed|aiming) to\b|\b(?:aim|objective|purpose|goal) (?:of [^.]{0,60})?(?:is|was|were) to\b|"
                  r"\b(?:is|was) the (?:first|only) (?:study|investigation|trial|work) to (?:examine|investigate|assess|explore|"
                  r"test|evaluate|address|compare)\b|"
                  r"\bin order to (?:assess|examine|investigate|quantify|evaluate)\b|\bthis (?:study|paper|article|review) "
                  r"(?:seeks|sought|intends|intended|attempts|attempted) to\b", re.I)
_CLAIM_AIM = re.compile(r"\b(?:aim\w*|objective|purpose|goal|sought|seek\w*|intend\w*|plan\w*|propos\w*|hypothes\w*|expect\w*|"
                        r"predict\w*|examin\w*|investigat\w*|assess\w*|explor\w*|evaluat\w*|need\w*|whether|future|should|"
                        r"call(?:s|ed)? for|gaps?|unknown|unclear)\b", re.I)
_SIMULATED = re.compile(r"\b(?:simulat\w*|model(?:l)?ed|modell?ing|scenarios?|projected|projections?|hypothetical|would (?:reduce|increase|"
                        r"decrease|lower|raise|lead|result|prevent|avoid|save)|counterfactual|synthetic data|in silico)\b", re.I)
_CLAIM_SIMULATED = re.compile(r"\b(?:simulat\w*|model\w*|scenario\w*|project\w*|hypothetical|would|estimat\w*|predict\w*|"
                              r"counterfactual|synthetic|in silico)\b", re.I)
# Study descriptions a statement may attribute to its source.
_DESIGNS = {
    "systematic review": r"systematic(?:ally)? review\w*|scoping review|PRISMA",
    "meta-analysis": r"meta-analy\w*|pooled analys\w*",
    "randomised controlled trial": r"randomi[sz]ed (?:controlled )?(?:clinical )?trials?|\bRCTs?\b",
    "cohort study": r"cohort (?:study|studies)|longitudinal (?:study|studies)|prospective (?:study|studies)",
    "cross-sectional study": r"cross-sectional",
    "case study": r"case stud(?:y|ies)",
    "survey": r"\bsurvey(?:s|ed)?\b|questionnaire",
    "simulation study": r"simulation (?:study|studies)|modell?ing study",
    "qualitative study": r"qualitative (?:study|studies|interviews?)|focus groups?|semi-structured interviews?",
}
_ATTRIBUTED_AUTHOR = re.compile(r"\b([A-Z][a-zà-ÿ'’-]{2,})(?:\s+(?:and|&)\s+[A-Z][a-zà-ÿ'’-]{2,})?\s+et\s+al\b|"
                                r"\b([A-Z][a-zà-ÿ'’-]{2,})\s+\((?:19|20)\d{2}\)")
# Groups of people or settings whose change alters the scope of a finding. Generic across disciplines.
_POPULATIONS = re.compile(r"\b(?:children|child|infants?|toddlers?|adolescents?|teenagers?|youths?|students?|adults?|older adults|"
                          r"elderly|seniors?|women|men|girls|boys|mothers|pregnan\w*|patients?|veterans?|workers?|employees?|"
                          r"farmers?|residents?|households?|smallholders?|rural|urban|low-income|high-income|minorit\w+|"
                          r"inpatients?|outpatients?|mice|rats|animals?|humans?|participants? aged)\b", re.I)
_NUMBER_UNIT = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(%|percent|per cent|°\s?[CF]|degrees?|km|kilomet(?:er|re)s?|m|met(?:er|re)s?|"
                          r"cm|mm|ha|hectares?|kg|g|mg|µg|ug|tonnes?|t|l|litres?|liters?|ml|mmol|mol|s|sec|seconds?|min|minutes?|"
                          r"h|hours?|days?|weeks?|months?|years?|yrs?)(?![\w])", re.I)
_UNIT_ALIASES = {"percent": "%", "per cent": "%", "degree": "°", "degrees": "°", "°c": "°c", "°f": "°f", "kilometer": "km",
                 "kilometers": "km", "kilometre": "km", "kilometres": "km", "meter": "m", "meters": "m", "metre": "m", "metres": "m",
                 "hectare": "ha", "hectares": "ha", "tonne": "t", "tonnes": "t", "litre": "l", "litres": "l", "liter": "l",
                 "liters": "l", "sec": "s", "second": "s", "seconds": "s", "minute": "min", "minutes": "min", "hour": "h",
                 "hours": "h", "day": "day", "days": "day", "week": "week", "weeks": "week", "month": "month", "months": "month",
                 "year": "year", "years": "year", "yr": "year", "yrs": "year", "ug": "µg"}

_DANGLING = re.compile(r"\b(?:such|as|including|ranging|from|to|of|the|a|an|and|or|with|by|for|than|between|like)\s*[.!?]$", re.I)
# A reference-list entry ("14. Harris T, Kerry SM, ... PLoS Med. 2017; 14") or a citation header ("Citation: ...").
_REFERENCE_ENTRY = re.compile(r"^\s*(?:\[?\d{1,3}[.\]]\s+)?[A-Z][a-zà-ÿ'’-]+,? [A-Z]{1,3}[,.]\s+[A-Z][a-zà-ÿ'’-]+,? [A-Z]{1,3}\b|"
                              r"\b(?:19|20)\d{2}\s*;\s*\d+\s*(?:\(\d+\))?\s*:|\bCitation:|\bdoi:\s*10\.|"
                              r"(?:clus-?\s?ter|randomi[sz]ed|controlled) (?:randomi[sz]ed )?(?:controlled )?(?:clinical )?trial\.\s*$", re.I)
# Study, programme or instrument names: acronyms (HEPA, PACE-UP) and hyphenated proper names (PACE-Lift).
_NAMED_ENTITY = re.compile(r"\b(?:[A-Z]{2,}[a-z]?(?:-[A-Z][A-Za-z]*)?|[A-Z][a-z]+-[A-Z][A-Za-z]+)\b")
# Acronyms that name countries, units or general terms rather than a particular study.
_COMMON_ACRONYMS = {"UK", "US", "USA", "EU", "UN", "WHO", "AI", "ML", "NLP", "DNA", "RNA", "CO", "PM", "GDP", "BMI", "HIV", "AIDS",
                    "COVID", "SARS", "ICU", "IQ", "LLM", "LLMs", "GPU", "CPU", "API", "IT", "OECD", "NASA", "STEM", "PhD", "MD", "II", "III", "IV"}

# Added-content threshold: a statement whose own subject and outcome words are mostly absent from the cited passages
# says more than the source. Both conditions must hold so that one synonym in a paraphrase does not trigger it.
MOSTLY_ABSENT_MIN_TERMS = 8
# Reporting, discourse and hedging words assert nothing about the subject; they are not "added content".
_DISCOURSE = {"studi", "suggest", "review", "literatur", "highlight", "emphasiz", "emphasis", "underscor", "furthermor", "moreover",
              "indicat", "includ", "such", "lik", "help", "document", "finding", "show", "demonstrat", "evidenc", "overall",
              "particularly", "potentially", "variou", "been", "them", "both", "other", "exist", "also", "however", "notabl",
              "consider", "addition", "additionally", "general", "generally", "important", "importanc", "role", "play", "key",
              "identifi", "recogniz", "recognis", "note", "noted", "regard", "regarding", "within", "across", "often", "several",
              "many", "various", "certain", "specific", "overal", "thus", "therefore", "hence", "while", "whereas", "being",
              "known", "well", "further", "examin", "explor", "investigat", "analys", "analyz", "assess", "discuss", "describ"}


def _norm(text):
    """Unicode-normalised text with PDF line-break hyphens closed up ("heat- related" -> "heat-related")."""
    text = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"(?<=\w)-\s+(?=[a-z])", "-", text)


def _terms(text):
    """Subject and outcome words of a text; a hyphenated compound counts both whole and split."""
    text = _norm(text)
    return (_proposition_terms(text) | _proposition_terms(text.replace("-", ""))) - _DISCOURSE


def _acronym_terms(claim, evidence_text):
    """Claim words that an acronym in the evidence abbreviates ("urban heat island" for "UHI")."""
    words = re.findall(r"[A-Za-z][A-Za-z-]*", claim)
    covered = set()
    for acronym in set(re.findall(r"\b[A-Z]{2,6}s?\b", evidence_text)):
        letters = acronym.rstrip("s").casefold()
        for start in range(len(words) - len(letters) + 1):
            window = words[start:start + len(letters)]
            if "".join(word[0].casefold() for word in window) == letters:
                covered |= _terms(" ".join(window))
    return covered


def claim_clauses(claim):
    """Split a statement into its separate assertions; very short fragments stay with their neighbour."""
    parts = [part.strip(" ,") for part in _CLAUSE_BREAK.split(_norm(claim)) if part and part.strip(" ,")]
    clauses = []
    for part in parts:
        if clauses and len(_proposition_terms(part)) < 2:
            clauses[-1] += " " + part
        else:
            clauses.append(part)
    return clauses or [claim]


def assertion_parts(claim):
    """The separate assertions of a statement for clause-level verification: [(text, context)]. A statement with one
    assertion returns itself. Later clauses keep the first clause as context so they can be judged in it."""
    clauses = [part for part in claim_clauses(claim) if len(_terms(part)) >= 3]
    if len(clauses) < 2:
        return [(claim, "")]
    first = clauses[0].rstrip(".") + "."
    return [(first, "")] + [(part.rstrip(".") + ".", first) for part in clauses[1:]]


def merged_status(statuses):
    """Combine clause verdicts: every clause supported -> Supported; some support -> Partially supported."""
    if statuses and all(status == "Supported" for status in statuses):
        return "Supported"
    if any(status in {"Supported", "Partially supported"} for status in statuses):
        return "Partially supported"
    return statuses[0] if statuses else "Unsupported"


def _matching_clauses(claim, texts, minimum=2):
    """Source clauses that share at least ``minimum`` subject or outcome words with the claim, best first."""
    joined = " ".join(texts)
    wanted = _terms(claim)
    scored = []
    for text in texts:
        for clause in _QUOTE_CLAUSE.split(_norm(text)):
            shared = len(wanted & (_terms(clause) | _acronym_terms(claim, clause)))
            if shared >= minimum:
                scored.append((shared, clause))
    return [clause for _, clause in sorted(scored, key=lambda row: -row[0])]


def _best_clause(claim, texts):
    """The source clause that shares the most subject and outcome words with the claim."""
    clauses = _matching_clauses(claim, texts, minimum=1)
    return (clauses[0], 1) if clauses else ("", 0)


def _units(text):
    pairs = set()
    for value, unit in _NUMBER_UNIT.findall(_norm(text)):
        key = unit.casefold().replace(" ", "")
        pairs.add((value.replace(",", ""), _UNIT_ALIASES.get(unit.casefold(), _UNIT_ALIASES.get(key, key))))
    return pairs


# Sentence boundary inside a passage (a capital, bracket or parenthesis starts the next sentence).
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[(])")
# Just before a quote: the reference list began ("References 1. Lo JC") or an author list ends ("..., et al.").
_REFERENCE_LIST_BEFORE = re.compile(r"\bReferences?\b\s*\[?\d{1,3}\b|\bet al\.?,?\s*$|\b[A-Z][a-z]+ [A-Z]{1,3},\s*$")
# A statement about a body of research ("many studies", "the current literature", "recent research has").
_BODY_OF_RESEARCH = re.compile(
    r"\b(?:many|most|multiple|several|numerous|various|a (?:number|range) of)\s+(?:\w+\s+)?"
    r"(?:studies|investigations|trials|experiments|papers|reports|researchers)\b|"
    r"\b(?:the|current|existing|prior|previous|recent)\s+(?:body of\s+)?(?:literature|research)\s+(?:has|have|is|shows?|"
    r"suggests?|indicates?|demonstrates?|focus\w*)\b|\bstudies\s+(?:have\s+)?(?:consistently\s+)?(?:show|shown|found|"
    r"demonstrat\w*|report\w*|establish\w*)\b", re.I)
# Source wording that itself speaks about several studies or the literature.
_PLURAL_EVIDENCE = re.compile(r"\b(?:studies|literature|trials|investigations|reviews|meta-analy\w*|experiments|researchers|"
                              r"majority of|large number of|body of research|previous research|prior research)\b|"
                              r"\[\d+(?:\s*[,–-]\s*\d+)+\]", re.I)
# A finding the source reports from other work: an author-year or numbered citation, or "previous studies found".
_SECONDARY = re.compile(r"\((?:[^()]{0,80}?(?:19|20)\d{2}[a-z]?|[^()]{0,40}et al\.?[^()]{0,20})\)|\[\d+(?:\s*[,–-]\s*\d+)*\]|"
                        r"\b[A-Z][a-zà-ÿ'’-]+ et al\.?|\b(?:previous|prior|earlier|other) (?:studies|research|work)\b", re.I)
_SELF_REPORT = re.compile(r"\b(?:we|our|the present (?:study|work|paper)|this (?:study|paper|work|review)|the current study)\b", re.I)
_PRIMARY_CLAIM = re.compile(r"\b(?:the present study|this study|the current study|the authors (?:found|observed|showed|reported)|"
                            r"(?:its|their) (?:own )?(?:results|findings|data) (?:show|showed|indicate|indicated|demonstrate|demonstrated))\b", re.I)
# Coverage of one clause by the quote and its neighbouring sentences: more than half of the clause's own subject and
# outcome words missing (and at least four) means the clause says something the quote does not. Calibrated on the
# 30 labelled sleep decisions of 2026-12-02 and checked against the labelled urban sample (see benchmarks README).
CLAUSE_MIN_MISSING = 4


def quote_context(quote, passages):
    """The supporting quote with the sentence before and after it in the passage it came from, and the passage text
    that precedes the quote (used to recognise a reference list)."""
    wanted = _norm(quote).strip()
    for passage in passages:
        text = _norm(passage)
        start = text.find(wanted[:80])
        if start < 0:
            continue
        sentences, spans, cursor = _SENTENCE.split(text), [], 0
        for sentence in sentences:
            begin = text.find(sentence, cursor)
            cursor = begin + len(sentence)
            spans.append((begin, cursor))
        inside = [index for index, (begin, end) in enumerate(spans) if end > start and begin < start + len(wanted)]
        if not inside:
            return wanted, text[:start]
        return " ".join(sentences[max(0, inside[0] - 1):inside[-1] + 2]), text[:start]
    return wanted, ""


def quote_coverage_issues(claim, quotes, passages):
    """What a Supported statement asserts beyond its supporting quote (checked in the quote's own context).

    - a quote that is a title inside a reference list reports no finding;
    - a statement about many studies or the literature that rests on one study's own sentence widens its scope;
    - a statement reporting the source's own result where the source reports another work's result (a secondary
      citation presented as primary);
    - a clause or sentence of the statement that the quote and its neighbouring sentences do not contain."""
    issues, windows = [], []
    for quote in quotes:
        window, before = quote_context(quote, passages)
        windows.append(window)
        if _REFERENCE_LIST_BEFORE.search(before[-160:]) and not _SELF_REPORT.search(quote):
            issues.append(("unsupported", "reference_entry_as_evidence"))
    if not windows:
        return issues
    context = " ".join(windows)
    if _BODY_OF_RESEARCH.search(claim) and not _PLURAL_EVIDENCE.search(context):
        issues.append(("partial", "single_study_generalized"))
    if _PRIMARY_CLAIM.search(claim) and all(_SECONDARY.search(q) and not _SELF_REPORT.search(q) for q in quotes):
        issues.append(("partial", "secondary_citation_as_primary"))
    covered = _terms(context) | _acronym_terms(claim, context)
    for clause in claim_clauses(claim):
        for sentence in _SENTENCE.split(clause):
            terms = _terms(sentence)
            missing = terms - covered
            if len(terms) >= 3 and len(missing) >= CLAUSE_MIN_MISSING and len(missing) * 2 > len(terms):
                issues.append(("partial", "statement_exceeds_quote"))
                return issues
    return issues


def assertion_issues(claim, quotes, passages, source_profile="", source_authors="", paraphrase=False, clause_part=False):
    """Problems with what ``claim`` asserts, judged against its supporting ``quotes`` and the full cited ``passages``.

    ``source_profile`` is the cited source's own description (title, venue, year) used to check a named study design;
    ``source_authors`` its author list, used to check a named author. A named author is checked only when the author
    list is known. ``paraphrase`` marks support the model found in a semantically close sentence that shares few
    words with the claim: word-coverage checks cannot judge it, so they are skipped (the caller already caps it at
    partial support); every other check still applies. ``clause_part`` marks one clause of a longer statement (checked
    in its context): a clause is short by design, so it is not judged as an incomplete statement."""
    quotes = [q for q in quotes if q]
    passages = [p for p in passages if p]
    evidence = quotes + passages
    if not evidence:
        return [("unsupported", "no_evidence")]
    issues = []
    text = _norm(claim)
    clause, shared = _best_clause(text, evidence)

    # A fragment ("Urban green spaces act.", "... devices such.") asserts nothing that evidence could support.
    if not clause_part and (len(re.findall(r"[A-Za-z]+", text)) < 5 or _DANGLING.search(text)):
        issues.append(("unsupported", "incomplete_statement"))

    # Evidence that is a reference-list entry or a citation header names a paper; it does not report a finding.
    if quotes and all(_REFERENCE_ENTRY.search(quote) for quote in quotes):
        issues.append(("unsupported", "reference_entry_as_evidence"))

    # A named study, programme or instrument (an acronym or hyphenated proper name) must be named in the cited
    # evidence or the source's own description; otherwise the finding is attributed to the wrong study.
    named_source = _norm(source_profile) + " " + " ".join(evidence)
    for name in set(_NAMED_ENTITY.findall(text)) - _COMMON_ACRONYMS:
        if not re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", named_source, re.I):
            issues.append(("unsupported", "named_study_not_in_source"))
            break

    # Contradiction: every source clause about the same subject has the opposite negation from the statement.
    matching = _matching_clauses(text, evidence)
    negated = bool(_NEGATION.search(text))
    if matching and all(bool(_NEGATION.search(part)) != negated for part in matching):
        issues.append(("unsupported", "negation_mismatch"))

    # Numbers with units: the same value with a different unit is a different finding.
    source_units = _units(" ".join(evidence))
    for value, unit in _units(text):
        units_for_value = {u for v, u in source_units if v == value}
        if units_for_value and unit not in units_for_value:
            issues.append(("unsupported", "unit_mismatch"))
            break

    # Attribution: a named author must be one of the cited source's authors; a named study design must be the
    # source's own design (stated in its title or in the cited passage).
    profile = _norm(source_profile)
    authors = _norm(source_authors).casefold()
    for match in _ATTRIBUTED_AUTHOR.finditer(text):
        name = match.group(1) or match.group(2)
        # A source that itself cites the named work ("... (Haque & Sharifi, 2024)") supports the attribution.
        if name and authors and name.casefold() not in authors and name.casefold() not in " ".join(evidence).casefold():
            issues.append(("unsupported", "misattributed_author"))
            break
    years = re.findall(r"\b(?:19|20)\d{2}\b", profile)
    # A year the cited passage itself gives (a secondary citation such as "Waters and Bucks (2011)") is attributed correctly.
    if years and any(year not in years and year not in " ".join(evidence) for year in cited_years(text)):
        issues.append(("unsupported", "misattributed_year"))
    source_text = profile + " " + " ".join(evidence)
    for design, pattern in _DESIGNS.items():
        if re.search(pattern, text, re.I) and not re.search(pattern, source_text, re.I):
            issues.append(("partial", "study_design_not_in_source"))
            break

    # An aim, plan or hypothesis reported as an observed result.
    if clause and (_AIM.search(clause) or _PLANNED.search(clause) or (_HYPOTHESIS.search(clause) and not _REPORTED_RESULT.search(clause))) \
            and not _CLAIM_AIM.search(text):
        issues.append(("partial", "aim_or_hypothesis_as_finding"))

    # A simulated, modelled or projected result reported as observed.
    if clause and _SIMULATED.search(clause) and not _CLAIM_SIMULATED.search(text):
        issues.append(("partial", "simulated_as_observed"))

    # Population or setting the source does not mention.
    source_lower = source_text.casefold()
    for match in _POPULATIONS.finditer(text):
        word = match.group(0).casefold()
        stem = re.sub(r"(?:ren|s)$", "", word)
        if stem not in source_lower:
            issues.append(("partial", "population_or_scope_changed"))
            break

    if paraphrase:
        return issues
    issues += quote_coverage_issues(text, quotes, passages)
    # Content the cited passages do not contain at all. Separate assertions inside one statement are checked
    # semantically by the model (final verification splits them into clauses); word coverage is used here only
    # for the extreme case where more than two thirds of what the statement is about appears nowhere in them.
    joined = " ".join(evidence)
    passage_terms = _terms(joined) | _acronym_terms(text, joined)
    terms = _terms(text)
    missing = terms - passage_terms
    if len(terms) >= MOSTLY_ABSENT_MIN_TERMS and len(missing) * 3 > len(terms) * 2:
        issues.append(("unsupported", "mostly_not_in_source"))
    return issues


_NAME = r"[A-Z][a-zà-ÿ'’-]{2,}"
# "Harris et al. (2018)" / "Smith and Jones (2021)": the name stays, the year is a citation.
_NAMED_YEAR = re.compile(rf"(\b{_NAME}(?:\s+(?:and|&)\s+{_NAME})?(?:\s+et\s+al\.?)?)\s*\(((?:19|20)\d{{2}})[a-z]?\)")
# "(Harris et al., 2018)": the whole parenthetical is a citation.
_PAREN_YEAR = re.compile(rf"\s*\(\s*{_NAME}(?:\s+et\s+al\.?|\s+(?:and|&)\s+{_NAME})?,?\s+((?:19|20)\d{{2}})[a-z]?\s*\)")


def cited_years(claim):
    """Publication years written as author-year citations in a statement ("Harris et al. (2018)")."""
    return {year for _, year in _NAMED_YEAR.findall(claim or "")} | set(_PAREN_YEAR.findall(claim or ""))


def strip_author_year(claim):
    """The statement without author-year citation years, so a citation year is not checked as a reported number.
    The year itself is checked against the cited source by ``assertion_issues``."""
    text = _PAREN_YEAR.sub("", _NAMED_YEAR.sub(lambda match: match.group(1), claim or ""))
    return re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s{2,}", " ", text)).strip()


def capped_status(status, issues):
    """Lower a verifier status by the issues found. A status is never raised."""
    if status not in {"Supported", "Partially supported"} or not issues:
        return status, None
    severe = next((reason for severity, reason in issues if severity == "unsupported"), None)
    if severe:
        return "Unsupported", severe
    if status == "Supported":
        return "Partially supported", issues[0][1]
    return status, None
