"""Recognize explicit integer counts with the unit requested by the question."""

import re


_QUESTION = re.compile(
    r"how many ([a-z ]{2,60}) (?:did|does) each ([a-z]{3,30}) "
    r"(?:collect|include|contain|enroll|produce|record|use)\??", re.I)
_ENTITY_NOUNS = {"result": r"(?:results?|findings?)", "results": r"(?:results?|findings?)",
                 "finding": r"(?:results?|findings?)", "findings": r"(?:results?|findings?)"}


def numerical_question(question: str) -> bool:
    return bool(count_pattern(question) or re.search(
        r"\b(?:how (?:many|much|long|large|often)|what (?:percentage|proportion|share|number|rate|value|amount)|"
        r"percent\w*|mean|median|average|standard deviation|p[ -]?value|confidence interval|odds ratio|hazard ratio|"
        r"effect size|sample size|correlation)\b", question, re.I))


def count_pattern(question: str) -> re.Pattern | None:
    match = _QUESTION.fullmatch(question.strip())
    if not match:
        return None
    entity, unit = match.groups()
    if re.search(r"\b(?:and|or|more|fewer|total|additional|average|estimated)\b", entity, re.I):
        return None
    words = entity.casefold().split()
    noun = words[-1]
    words[-1] = _ENTITY_NOUNS.get(noun, re.escape(noun))
    number = r"(?<![\w.,%+−-])(?:\d{1,3}(?:,\d{3}){1,4}|\d{1,15})"
    def count(group: str) -> str:
        return rf"(?P<{group}>{number})\s+{' '.join(words)}\b"

    unit = re.escape(unit)
    action = r"(?:collected|collects|included|includes|contained|contains|enrolled|enrolls|produced|produces|recorded|records|used|uses)"
    return re.compile(
        rf"\beach\s+{unit}\s+{action}\s+{count('each_count')}"
        rf"|{count('per_count')}\s+per\s+{unit}\b"
        rf"|\beach\b[^.!?;]*?\bcorresponds\s+to\s+a\s+{unit}\s+of\s+{count('unit_count')}",
        re.I,
    )


def direct_counts(pattern: re.Pattern | None, text: str) -> dict[int, str]:
    if pattern is None:
        return {}
    matches = {}
    for sentence in re.split(r"(?<=[.!?])\s+", " ".join(text.split())):
        if re.search(r"\b(?:not|no|never|fewer|more|between|approximately|about|roughly|up to|"
                     r"at least|on average|or|if|unless|could|would|might|estimated|hypothetical|excluded|removed)\b"
                     r"|\d\s*[–—-]\s*\d",
                     sentence, re.I):
            continue
        for match in pattern.finditer(sentence):
            count = next(value for value in match.groups() if value is not None)
            matches.setdefault(int(count.replace(",", "")), sentence)
    return matches
