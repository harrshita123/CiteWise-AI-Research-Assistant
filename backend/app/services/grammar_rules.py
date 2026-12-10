"""Offline grammar and spelling rules for Grammar Check. Deterministic: no model call.

Each rule is deliberately narrow so that correct research writing is left alone:

* Spelling flags a lowercase word only when it is not a dictionary word, not a British or American variant of one,
  not a known word with a common scientific prefix or suffix, appears fewer than three times, and has exactly one
  dictionary correction one edit away. Technical terms such as "heteroaggregation" or "hyperparameters" have no such
  correction and are never flagged.
* Agreement needs a determiner or pronoun subject directly before the verb, and is skipped after a preposition
  ("the performance of the models shows" is left alone) and after a causative or auxiliary verb ("let the model use").
* Verb forms after modals, "do not" and "has/have/be" are corrected only for verbs in a curated research list.

Rows are ``(start, end, replacement, category, explanation)``; the caller skips protected content.
"""
import logging
import re
from functools import lru_cache

log = logging.getLogger(__name__)

# base: (third person singular, past tense, past participle)
_IRREGULAR = {"show": ("shows", "showed", "shown"), "find": ("finds", "found", "found"), "give": ("gives", "gave", "given"),
              "make": ("makes", "made", "made"), "take": ("takes", "took", "taken"), "lead": ("leads", "led", "led"),
              "write": ("writes", "wrote", "written"), "choose": ("chooses", "chose", "chosen"), "draw": ("draws", "drew", "drawn"),
              "outperform": ("outperforms", "outperformed", "outperformed"), "rely": ("relies", "relied", "relied"),
              "apply": ("applies", "applied", "applied"), "identify": ("identifies", "identified", "identified"),
              "yield": ("yields", "yielded", "yielded"), "occur": ("occurs", "occurred", "occurred"),
              "prefer": ("prefers", "preferred", "preferred"), "begin": ("begins", "began", "begun"),
              "become": ("becomes", "became", "become"), "seem": ("seems", "seemed", "seemed"), "know": ("knows", "knew", "known")}
# Verbs common in research writing that are rarely nouns ("use", "result", "report", "design" and "study" are left out).
_REGULAR = """examine demonstrate indicate suggest compare evaluate propose investigate analyze analyse explore provide describe
highlight assess achieve improve require include remain consist contain depend produce reveal introduce predict
employ address extend combine reduce discuss confirm perform observe consider determine enable exhibit generate obtain
offer illustrate emphasize establish explain involve train evaluate collect estimate measure report record recruit
enrol enroll receive appear exist differ affect reflect focus""".split()


def _forms(verb):
    if verb in _IRREGULAR:
        return _IRREGULAR[verb]
    third = verb + "es" if verb.endswith(("s", "sh", "ch", "x", "z", "o")) else verb + "s"
    past = verb + "d" if verb.endswith("e") else verb + "ed"
    return third, past, past


_VERBS = {verb: _forms(verb) for verb in [*_IRREGULAR, *_REGULAR] if verb not in {"report", "measure", "record", "focus"}}
_THIRD = {forms[0]: base for base, forms in _VERBS.items()}
_PAST = {forms[1]: base for base, forms in _VERBS.items()} | {forms[2]: base for base, forms in _VERBS.items()}

_PREPOSITIONS = set("""of in for with by from to on at than between among across into over under about through like via per
against without within onto upon toward towards during after before""".split())
_CAUSATIVE = set("""did does do can could will would should may might must shall let lets help helps helped make makes made have
has had see saw watch hear""".split())
_SINGULAR_DET = {"this", "that", "each", "every", "a", "an", "one", "the", "our", "their", "its", "his", "her", "my", "your", "another"}
_PLURAL_DET = {"the", "these", "those", "our", "their", "many", "several", "both", "all", "most", "some", "such", "few", "two", "three",
               "four", "five", "various", "numerous", "multiple"}
_IRREGULAR_PLURAL = {"data", "criteria", "phenomena", "people", "children", "women", "men", "mice", "feet", "teeth", "media",
                     "bacteria", "strata", "fungi", "nuclei", "stimuli", "loci", "indices", "matrices", "vertices", "analyses",
                     "hypotheses", "theses", "bases", "crises", "diagnoses"}
_SINGULAR_S = {"analysis", "basis", "series", "species", "news", "status", "bias", "corpus", "census", "lens", "gas", "means",
               "crisis", "thesis", "hypothesis", "diagnosis", "axis", "virus", "campus", "consensus", "focus", "apparatus",
               "process", "access", "success", "class", "loss", "mass", "stress", "address", "progress", "glass", "this",
               "physics", "economics", "ethics", "mathematics", "genetics", "linguistics", "statistics", "logistics",
               "diabetes", "measles", "lens", "atlas", "canvas", "chaos", "ethos", "pathos", "plus", "radius", "stimulus",
               "nucleus", "fungus", "syllabus", "prognosis", "synthesis", "emphasis", "paralysis", "dialysis", "osmosis"}
_TO_PLURAL = {"is": "are", "was": "were", "has": "have", "does": "do"}
_TO_SINGULAR = {"are": "is", "were": "was", "have": "has", "do": "does"}
_MODALS = {"can", "could", "may", "might", "must", "shall", "should", "will", "would"}
_BE = {"is", "are", "was", "were", "been", "being", "be"}
_COMMON = {"alot": "a lot", "eachother": "each other", "infact": "in fact", "incase": "in case", "aswell": "as well",
           "atleast": "at least", "inorder": "in order", "alright": "all right", "thier": "their", "teh": "the",
           "wich": "which", "untill": "until", "recieve": "receive", "acheive": "achieve", "occured": "occurred",
           "seperate": "separate", "definately": "definitely", "accomodate": "accommodate", "begining": "beginning",
           "succesful": "successful", "neccessary": "necessary", "occurence": "occurrence", "existance": "existence",
           "independant": "independent", "relevent": "relevant", "consistant": "consistent", "persistant": "persistent",
           "arguement": "argument", "publically": "publicly", "reasearch": "research", "reserach": "research"}

_WORD = re.compile(r"[A-Za-z]+")
_PREFIXES = ("pre", "post", "re", "un", "non", "multi", "hyper", "hypo", "sub", "super", "inter", "intra", "over", "under", "co",
             "de", "meta", "micro", "macro", "cross", "self", "semi", "anti", "auto", "bio", "geo", "neuro", "nano", "poly",
             "mono", "bi", "tri", "out", "trans", "counter", "photo", "electro", "eco", "mis", "dis", "pseudo", "quasi")
_SUFFIXES = ("izations", "isations", "ization", "isation", "ations", "ation", "ability", "ities", "ity", "ically", "ical",
             "ments", "ment", "ness", "ings", "ing", "ers", "er", "ed", "es", "s", "ly", "al", "ize", "ise", "ized", "ised",
             "izing", "ising", "ic", "wise", "like")
_BRITISH = [("isation", "ization"), ("isations", "izations"), ("ise", "ize"), ("ised", "ized"), ("ises", "izes"),
            ("ising", "izing"), ("yse", "yze"), ("ysed", "yzed"), ("ysing", "yzing"), ("our", "or"), ("ours", "ors"),
            ("lled", "led"), ("lling", "ling"), ("tre", "ter"), ("tres", "ters"), ("ence", "ense"), ("ogue", "og"),
            ("mme", "m"), ("mmes", "ms")]


@lru_cache(maxsize=1)
def _dictionary():
    """The offline English word list (pyspellchecker, MIT). Loaded once, about 0.2 s and 22 MB."""
    try:
        from spellchecker import SpellChecker
    except ImportError:
        log.warning("Spelling check unavailable: pyspellchecker is not installed")
        return None
    return SpellChecker(distance=1)


def spelling_available() -> bool:
    return _dictionary() is not None


def _known(word, checker, depth=0):
    if word in checker:
        return True
    for old, new in _BRITISH:
        if word.endswith(old) and word[:-len(old)] + new in checker:
            return True
    if "ae" in word and word.replace("ae", "e") in checker or "oe" in word and word.replace("oe", "e") in checker:
        return True  # anaemia, oestrogen
    if depth >= 2:
        return False
    for suffix in _SUFFIXES:
        stem = word[:-len(suffix)]
        if word.endswith(suffix) and len(stem) >= 3 and any(_known(candidate, checker, depth + 1)
                                                          for candidate in {stem, stem + "e", stem[:-1] if stem[-1:] == stem[-2:-1] else stem,
                                                                            stem[:-1] + "y" if stem.endswith("i") else stem}):
            return True
    for prefix in _PREFIXES:
        rest = word[len(prefix):]
        if word.startswith(prefix) and len(rest) >= 3 and _known(rest.lstrip("-"), checker, depth + 1):
            return True
    return False


def _match_case(original, replacement):
    return replacement[:1].upper() + replacement[1:] if original[:1].isupper() else replacement


def spelling(text):
    checker = _dictionary()
    counts = {}
    for match in _WORD.finditer(text):
        counts[match.group().casefold()] = counts.get(match.group().casefold(), 0) + 1
    for match in _WORD.finditer(text):
        word, start, end = match.group(), match.start(), match.end()
        lower = word.casefold()
        before, after = text[start - 1:start], text[end:end + 1]
        if len(word) < 4 or before in "-_/@.\\'’" and before or after in "-_/@\\'’" and after or (after == "." and text[end + 1:end + 2].isalnum()):
            continue
        sentence_start = not text[:start].strip() or re.search(r"[.!?]\s+$", text[:start]) is not None
        if not (word.islower() or (sentence_start and word[0].isupper() and word[1:].islower())):
            continue  # acronyms, model names and proper nouns
        if lower in _COMMON:
            yield start, end, _match_case(word, _COMMON[lower]), "spelling", f"Spelling: “{word}” should be “{_match_case(word, _COMMON[lower])}”."
            continue
        if checker is None or counts[lower] >= 3 or _known(lower, checker):
            continue
        candidates = [row for row in (checker.candidates(lower) or ()) if row != lower and row in checker]
        if len(candidates) > 1:
            ranked = sorted(candidates, key=checker.word_usage_frequency, reverse=True)
            # Only a clear favourite is offered; otherwise the word may be a term the dictionary lacks.
            if checker.word_usage_frequency(ranked[0]) < 20 * checker.word_usage_frequency(ranked[1]):
                continue
            candidates = ranked[:1]
        if len(candidates) == 1 and not _known_variant(candidates[0], lower):
            fixed = _match_case(word, candidates[0])
            yield start, end, fixed, "spelling", f"Spelling: “{word}” should be “{fixed}”."


def _known_variant(candidate, word):
    """A candidate that only adds or drops a plural or tense ending is a different word form, not a misspelling."""
    return any(candidate + ending == word or word + ending == candidate for ending in ("s", "es", "d", "ed"))


def _words(text):
    return [(match.group(), match.start(), match.end()) for match in re.finditer(r"[A-Za-z]+(?:'[a-z]+)?", text)]


def _between(text, left, right):
    """True when only spaces separate two word positions (no punctuation, so no clause boundary)."""
    return text[left:right].strip() == ""


def _singular_noun(word):
    lower = word.casefold()
    return (word.isalpha() and word.islower() and lower not in _IRREGULAR_PLURAL and lower not in _VERBS and lower not in _THIRD
            and (not lower.endswith("s") or lower in _SINGULAR_S or lower.endswith(("ss", "us", "is")))
            and not lower.endswith(("ed", "ly", "ous", "ful", "able", "ible")))


def _plural_noun(word):
    lower = word.casefold()
    return (word.isalpha() and word.islower() and lower not in _SINGULAR_S and lower not in _THIRD
            and (lower in _IRREGULAR_PLURAL - {"data", "media"} or (lower.endswith("s") and not lower.endswith(("ss", "us", "is", "ics")))))


def agreement(text):
    words = _words(text)
    for index in range(len(words) - 1):
        det, noun, verb = (words[index - 1] if index else None), words[index], words[index + 1]
        if not _between(text, noun[2], verb[1]):
            continue
        lower_verb = verb[0].casefold()
        # Pronoun subjects: "we has", "they is", "it have".
        pronoun = noun[0].casefold()
        before = words[index - 1][0].casefold() if index else ""
        if before in _CAUSATIVE or before in _PREPOSITIONS:
            continue
        if pronoun in {"we", "they", "you"} and lower_verb in _TO_PLURAL:
            yield verb[1], verb[2], _TO_PLURAL[lower_verb], "agreement", f"Use “{_TO_PLURAL[lower_verb]}” with “{noun[0]}”."
            continue
        if pronoun in {"he", "she", "it"} and lower_verb in _TO_SINGULAR:
            yield verb[1], verb[2], _TO_SINGULAR[lower_verb], "agreement", f"Use “{_TO_SINGULAR[lower_verb]}” with “{noun[0]}”."
            continue
        if det is None or not _between(text, det[2], noun[1]):
            continue
        determiner = det[0].casefold()
        ahead = words[index - 2][0].casefold() if index >= 2 else ""
        if ahead in _PREPOSITIONS or ahead in _CAUSATIVE:
            continue  # "the outputs of the model are": the subject is earlier
        after = words[index + 2][0].casefold() if index + 2 < len(words) else ""
        if determiner in _SINGULAR_DET and _singular_noun(noun[0]):
            if lower_verb in _VERBS and after not in {"of"}:
                fixed = _VERBS[lower_verb][0]
                yield verb[1], verb[2], fixed, "agreement", f"“{noun[0]}” is singular, so the verb is “{fixed}”."
            elif lower_verb in _TO_SINGULAR:
                fixed = _TO_SINGULAR[lower_verb]
                yield verb[1], verb[2], fixed, "agreement", f"“{noun[0]}” is singular, so the verb is “{fixed}”."
        elif determiner in _PLURAL_DET and _plural_noun(noun[0]):
            if lower_verb in _THIRD:
                fixed = _THIRD[lower_verb]
                yield verb[1], verb[2], fixed, "agreement", f"“{noun[0]}” is plural, so the verb is “{fixed}”."
            elif lower_verb in _TO_PLURAL:
                fixed = _TO_PLURAL[lower_verb]
                yield verb[1], verb[2], fixed, "agreement", f"“{noun[0]}” is plural, so the verb is “{fixed}”."


def verb_forms(text):
    words = _words(text)
    for index in range(len(words) - 1):
        head, verb = words[index][0].casefold(), words[index + 1]
        lower = verb[0].casefold()
        if not _between(text, words[index][2], verb[1]):
            continue
        if head in _MODALS and (lower in _THIRD or lower in _PAST and lower not in _VERBS):
            base = _THIRD.get(lower) or _PAST[lower]
            yield verb[1], verb[2], base, "verb_form", f"After “{words[index][0]}”, use the base form “{base}”."
        elif head == "not" and index and words[index - 1][0].casefold() in {"do", "does", "did"} and (lower in _THIRD or lower in _PAST) \
                and lower not in _VERBS:
            base = _THIRD.get(lower) or _PAST[lower]
            yield verb[1], verb[2], base, "verb_form", f"After “{words[index - 1][0]} not”, use the base form “{base}”."
        elif head in {"has", "have", "had", "been"} | (_BE - {"be", "being"}) and lower in _VERBS and lower not in _PAST \
                and lower not in {"remain", "appear", "exist", "differ", "seem", "become"}:
            participle = _VERBS[lower][2]
            subject = words[index - 1][0].casefold() if index else ""
            if head in _BE and subject in {"aim", "goal", "objective", "purpose", "task", "idea", "plan", "step", "challenge", "priority"}:
                continue  # "the aim is examine" needs "to", not a participle
            yield verb[1], verb[2], participle, "verb_form", f"After “{words[index][0]}”, use “{participle}”."


def common_mistakes(text):
    for match in re.finditer(r"\b(could|should|would|must|might)\s+of\b", text, re.I):
        fixed = f"{match.group(1)} have"
        yield match.start(), match.end(), fixed, "grammar", f"Write “{fixed}”, not “{match.group()}”."
    for match in re.finditer(r"(?<![\w.(])i(?![\w.'’)-])", text):
        yield match.start(), match.end(), "I", "capitalization", "The pronoun “I” is always capitalized."
    for match in re.finditer(r"([,;:])\1+", text):
        yield match.start(), match.end(), match.group(1), "punctuation", "Repeated punctuation."
    for match in re.finditer(r"(?<![.\d])\.\.(?![.\d])", text):
        yield match.start(), match.end(), ".", "punctuation", "Repeated full stop."
    for match in re.finditer(r"\(\s+|\s+\)", text):
        yield match.start(), match.end(), match.group().strip(), "punctuation", "No space belongs inside parentheses."


_PLURAL_CUE = r"different|various|several|many|multiple|numerous|two|three|four|five|both|these|those|other|all|some|few"
# Acronyms that are units, fields or mass nouns are never pluralised ("several GB of", "different AI and").
_NO_PLURAL = {"KB", "MB", "GB", "TB", "PB", "MHZ", "GHZ", "AI", "ML", "NLP", "IR", "CV", "IT", "DNA", "RNA", "HIV", "COVID", "GDP", "CO",
              "PM", "UK", "US", "EU", "USA", "UN", "WHO", "NHS", "PCR"}
# A plural cue, an acronym, and then the end of the noun phrase (so "different LLM providers" is left alone).
_ACRONYM_PLURAL = re.compile(rf"\b({_PLURAL_CUE})\s+([A-Z]{{2,6}})(?=\s+(?:and|or|but|for|in|on|with|to|that|which|are|were|have|from|across|of|by|than)\b|\s*[,.;:)])", re.I)
_COMPOUNDS = {"cost effectiveness": "cost-effectiveness", "cost efficiency": "cost-efficiency", "cost benefit analysis": "cost-benefit analysis",
              "cost effective": "cost-effective"}


def acronym_plurals(text):
    for match in _ACRONYM_PLURAL.finditer(text):
        acronym = match.group(2)
        if acronym.isupper() and acronym not in _NO_PLURAL:
            yield match.start(2), match.end(2), acronym + "s", "agreement", f"After “{match.group(1)}”, use the plural “{acronym}s”."


def compounds(text):
    for phrase, fixed in _COMPOUNDS.items():
        for match in re.finditer(rf"\b{re.escape(phrase)}\b", text, re.I):
            original = match.group()
            replacement = original[0] + fixed[1:] if original[0].isupper() else fixed
            yield match.start(), match.end(), replacement, "punctuation", f"“{fixed}” is written with a hyphen."


# "less studies" -> "fewer studies": countable plurals take "fewer". Adjectives ending in -s ("less serious") are excluded.
_LESS_PLURAL = re.compile(r"\bless\s+([a-z]+s)\b", re.I)


def fewer(text):
    for match in _LESS_PLURAL.finditer(text):
        noun = match.group(1).casefold()
        if _plural_noun(match.group(1)) and not noun.endswith(("ous", "ious", "less", "ness", "ics")):
            word = "Fewer" if match.group()[0].isupper() else "fewer"
            yield match.start(), match.start() + 4, word, "grammar", f"Use “fewer” with countable plurals such as “{match.group(1)}”."


def grammar_rows(text):
    """All rule findings with replacements, in text order. Overlapping rows keep the first."""
    rows = sorted([*common_mistakes(text), *spelling(text), *agreement(text), *verb_forms(text), *acronym_plurals(text), *compounds(text), *fewer(text)],
                  key=lambda row: (row[0], -row[1]))
    kept, end = [], -1
    for row in rows:
        if row[0] >= end and text[row[0]:row[1]] != row[2]:
            kept.append(row)
            end = row[1]
    return kept
