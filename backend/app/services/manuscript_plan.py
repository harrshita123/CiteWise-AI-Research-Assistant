"""Deterministic manuscript structure, section roles and bibliography text.

Everything here is rule-based so it costs no model call: outline templates per
paper type, heading validation, the role each section plays during generation,
research-domain validation, keyword cleanup, the literature search description
built from recorded discovery facts, and reference formatting from validated
publication metadata.
"""
import re
from datetime import date

REVIEW_TYPES = {"Review", "Narrative review", "Literature review", "Systematic review"}
PAPER_TYPES = ("Review", "Narrative review", "Literature review", "Systematic review", "Comparative", "Experimental",
               "Methodology", "Theoretical", "Observational", "Case study", "Research proposal", "Other")

# Placeholders: "*themes" expands to up to three topic-specific headings.
TEMPLATES = {
    "review": ["Abstract", "Keywords", "Introduction", "Literature Search and Selection", "Background", "*themes",
               "Comparative Analysis", "Discussion", "Limitations", "Research Gaps and Future Directions", "Conclusion",
               "References"],
    "Comparative": ["Abstract", "Keywords", "Introduction", "Background", "Comparison Criteria", "*themes",
                    "Comparative Analysis", "Discussion", "Limitations", "Conclusion", "References"],
    "Experimental": ["Abstract", "Keywords", "Introduction", "Related Work", "Methodology", "Results", "Discussion",
                     "Limitations", "Conclusion", "References"],
    "Observational": ["Abstract", "Keywords", "Introduction", "Related Work", "Study Design and Population", "Results",
                      "Discussion", "Limitations", "Conclusion", "References"],
    "Methodology": ["Abstract", "Keywords", "Introduction", "Existing Methods", "Proposed Method", "Evaluation Design",
                    "Discussion", "Limitations", "Conclusion", "References"],
    "Theoretical": ["Abstract", "Keywords", "Introduction", "Background", "*themes", "Theoretical Framework",
                    "Implications", "Limitations", "Conclusion", "References"],
    "Case study": ["Abstract", "Keywords", "Introduction", "Background", "Case Context", "Case Analysis", "Discussion",
                   "Limitations", "Conclusion", "References"],
    "Research proposal": ["Abstract", "Keywords", "Introduction", "Background", "*themes", "Research Questions",
                          "Proposed Methodology", "Expected Contributions", "Limitations", "References"],
    "Other": ["Abstract", "Keywords", "Introduction", "Background", "*themes", "Discussion", "Conclusion", "References"],
}

ROLE_PATTERNS = (
    (r"^abstract$", "abstract"),
    (r"^key ?words?$", "keywords"),
    (r"^(references|bibliography|works cited)$", "references"),
    (r"literature search|search and selection|search strategy|selection (?:criteria|methods)", "search_methods"),
    (r"^introduction$", "introduction"),
    (r"^(background|related work|existing methods|prior work)$", "background"),
    (r"comparative analysis|comparison criteria|^comparison", "comparative"),
    (r"gaps?|future (?:research|directions|work)|open (?:questions|problems)", "gaps"),
    (r"^limitations?$|threats to validity", "limitations"),
    (r"^conclusions?$|concluding remarks", "conclusion"),
    (r"^discussion$|^implications$", "discussion"),
    (r"^(results|findings)$|^comparative results$", "results"),
    (r"methodology|^methods?$|study design|proposed method|evaluation design|proposed methodology|case analysis|case context", "methods"),
    (r"literature review|evidence synthesis", "literature"),
)
# Sections built without a model call.
DETERMINISTIC = {"keywords", "search_methods", "references"}
# Sections that may only contain author-supplied content.
AUTHOR_ONLY = {"results"}

PURPOSE = {
    "introduction": "Establish the research problem, why it matters and the objectives of this paper, using the evidence.",
    "background": "Explain the foundational concepts and prior approaches that the reader needs, using the evidence.",
    "theme": "Synthesize what the evidence reports about this specific theme. Compare studies where they differ.",
    "comparative": "Compare the approaches, datasets, populations and findings of different studies. State differences explicitly and only where the evidence supports them.",
    "discussion": "Interpret what the combined evidence means, including agreements, disagreements and their possible explanations.",
    "limitations": "State the limitations, challenges and barriers that the passages themselves report. Each sentence must restate a specific limitation one passage states; do not list limitations no passage mentions and do not describe advantages.",
    "gaps": "Describe potential research gaps and future directions that follow from the evidence. Present them as opportunities, not established facts.",
    "conclusion": "Write the conclusion of the manuscript whose sections are listed in prior_sections: three to five sentences that draw together what the passages (the evidence behind its verified statements) report across those sections. Each sentence states what one or more of the passages report, condensed in your own words, citing every passage it uses and adding nothing they do not state.",
    "abstract": "Write the findings part of an abstract for the manuscript whose sections are listed in prior_sections: three or four sentences stating the main findings that the passages (the evidence behind its verified statements) report. Each sentence states what one or more of the passages report, condensed in your own words, citing every passage it uses and adding nothing they do not state. CiteWise adds the purpose, scope and limitation sentences itself, so do not write them.",
    "methods": "Describe only the methodology the author supplied. Do not invent procedures, data or results.",
    "literature": "Synthesize the prior literature by theme, comparing findings and limitations.",
}

_LEADING_NUMBER = re.compile(r"^\s*(?:(?:outline\s+)?(?:section|chapter|part|theme|heading)\s+(?:\d+|[ivxlc]+)\s*[:.)\u2013-]\s*"
                             r"|(?:[ivxlc]+[.)]|\d+(?:\.\d+)*[.)]?|[A-Z][.)])\s+)", re.I)
_EXPERIMENT_HEADINGS = re.compile(r"\b(results?|experiments?|experimental (?:setup|design)|our method|proposed method|"
                                  r"implementation details|ablation|evaluation setup|data collection)\b", re.I)
_STOP = set("a an and are as at be by for from how in into is of on or the their this to with within what which why "
            "does do using use between among toward towards its it via vs versus".split())


def words(text):
    return [word for word in re.findall(r"[^\W_]+", (text or "").casefold()) if word not in _STOP]


def is_review(paper_type):
    return paper_type in REVIEW_TYPES or "review" in (paper_type or "").casefold()


def section_role(title):
    value = " ".join((title or "").split()).casefold()
    return next((role for pattern, role in ROLE_PATTERNS if re.search(pattern, value)), "theme")


def clean_heading(value, topic=""):
    """Return a short heading, or "" when the value is a question, a sentence, or the topic itself."""
    value = _LEADING_NUMBER.sub("", " ".join(str(value or "").split())).strip(" -#:.;,")
    if not value or "?" in value or len(value) > 70 or len(value.split()) > 9 or value.endswith((".", "!")):
        return ""
    if re.fullmatch(r"(?:[ep]\d+\s*[,/&-]?\s*)+", value, re.I):
        return ""
    if re.search(r"\b(?:this (?:paper|study|review)|we |our )\b", value, re.I):
        return ""
    own, theirs = set(words(value)), set(words(topic))
    if theirs and own and (own == theirs or len(own & theirs) / len(own | theirs) >= .75):
        return ""
    return value[0].upper() + value[1:]


def theme_headings(candidates, topic, paper_type, limit=3):
    template = {title.casefold() for values in TEMPLATES.values() for title in values}
    review = is_review(paper_type)
    seen, themes = set(), []
    for candidate in candidates:
        heading = clean_heading(candidate, topic)
        key = heading.casefold()
        if (not heading or key in template or key in seen or section_role(heading) != "theme"
                or (review and _EXPERIMENT_HEADINGS.search(heading))):
            continue
        seen.add(key)
        themes.append(heading)
        if len(themes) == limit:
            break
    return themes


def build_outline(paper_type, topic, candidates=(), *, has_author_results=False, source_count=None):
    """Paper-type template with validated topic-specific themes. Never repeats a heading.

    With few indexed sources, fewer theme sections are planned: each theme needs its own evidence, and
    more themes than sources produced repeated statements across sections.
    """
    key = "review" if is_review(paper_type) else paper_type if paper_type in TEMPLATES else "Other"
    limit = 3 if source_count is None else max(1, min(3, source_count))
    outline = []
    for title in TEMPLATES[key]:
        if title == "*themes":
            outline.extend(theme_headings(candidates, topic, paper_type, limit))
        elif title == "Results" and not has_author_results:
            outline.append(title)  # Kept so the author can add measured results; never model-written.
        else:
            outline.append(title)
    unique = {}
    for title in outline:
        unique.setdefault(title.casefold(), title)
    return list(unique.values())


def valid_domain(domain, topic):
    """A research domain is a short discipline name, not a restatement of the topic."""
    value = " ".join(str(domain or "").split()).strip(" .;:")
    if not value or len(value) > 60 or len(value.split()) > 6 or "?" in value:
        return ""
    own, theirs = set(words(value)), set(words(topic))
    if theirs and len(own) >= 3 and len(own & theirs) / len(own) >= .6:
        return ""
    return value


def clean_keywords(values, limit=8):
    result, seen = [], set()
    for value in values or []:
        value = " ".join(str(value).split()).strip(" .;,")
        if not value or len(value) > 50 or len(value.split()) > 5 or value.casefold() in seen:
            continue
        seen.add(value.casefold())
        result.append(value)
        if len(result) == limit:
            break
    return result


# Words that join the parts of a topic title; the runs of words between them are its keyword phrases.
_TOPIC_JOINS = set("""and or of in on for between among across with within by via including versus vs the a an to from its
their how does do did is are was were what which why when where whether compare compared comparing like other than
effects effect impact impacts role roles association associations relationship differences difference using based
toward towards into over under review""".split())


def topic_phrases(topic, limit=6):
    """Keyword phrases taken from the author's own topic wording (no model), e.g. 'adolescent depressive symptoms'."""
    phrases, current = [], []
    for token in re.findall(r"[^\W_][\w'’-]*|[,;:()?!.]", topic or ""):
        if token.casefold() in _TOPIC_JOINS or not re.match(r"[^\W_]", token):
            if current:
                phrases.append(current)
            current = []
        else:
            current.append(token)
    if current:
        phrases.append(current)
    result, seen = [], set()
    for run in phrases:
        if len(run) > 4 or (len(run) == 1 and len(run[0]) < 6):
            continue
        text = " ".join(run)
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            result.append(text[0].upper() + text[1:])
    multi = [row for row in result if " " in row]
    return (multi if len(multi) >= 3 else result)[:limit]


def keywords_text(project):
    keywords = clean_keywords(project.get("keywords") or []) or topic_phrases(project.get("topic", ""))
    return "; ".join(keywords)


def search_methods_text(project, papers):
    """Describe the literature search from recorded facts only. Never claims a systematic protocol."""
    approved = set(project.get("approved", []))
    sources = [row for row in project.get("candidates", []) if row.get("id") in approved]
    indexed = [row for row in sources if row.get("paperId") in papers]
    providers = sorted({name for row in sources for name in (row.get("providers") or [])} - {"CiteWise Library"})
    years = sorted(int(row["date"][:4]) for row in indexed if re.match(r"\d{4}", str(row.get("date") or "")))
    terms = keywords_text(project)
    parts = [
        "This narrative review draws on publications identified through academic metadata searches"
        + (f" of {', '.join(providers)}" if providers else "") + (f" using the terms: {terms}." if terms else "."),
        f"Of {len(sources)} publications selected for review, {len(indexed)} had full text that was legally accessible "
        "and could be indexed for evidence extraction; statements in this manuscript are based on those "
        f"{len(indexed)} full-text sources.",
    ]
    if years:
        parts.append(f"The indexed sources were published between {years[0]} and {years[-1]}." if years[0] != years[-1]
                     else f"The indexed sources were published in {years[0]}.")
    if len(sources) > len(indexed):
        parts.append(f"{len(sources) - len(indexed)} selected publications were not used for detailed evidence because "
                     "their full text was unavailable.")
    parts.append("The search was not a systematic review: no formal screening protocol, risk-of-bias assessment or "
                 "meta-analysis was performed, so the evidence base should be interpreted as illustrative rather than "
                 "exhaustive.")
    return " ".join(parts)


VERIFIED_IDENTITIES = {"verified_published", "verified_preprint", "corroborated_metadata", "verified_fulltext"}


_AFFILIATION_NAME = re.compile(r"\b(?:department|faculty|universit[a-z]*|institut[a-z]*|school|college|cent(?:er|re)|"
                               r"laborator[a-z]*|hospital|academy|ministry|corporation|inc\.|ltd)\b|\d{3,}", re.I)


def person_names(values, limit=20):
    """Author names from registry metadata, without affiliations that some records list as authors."""
    return [" ".join(str(name).split()) for name in values or [] if str(name).strip()
            and not _AFFILIATION_NAME.search(str(name)) and len(str(name)) <= 80][:limit]


def reference_entry(identity, source=None):
    """Author (Year). Title. Venue. Link — from validated metadata only, describing the version actually read.

    Registry fields from the approved source fill gaps only when they describe the same version: never for a
    verified preprint (the discovery record may be the later journal version) and never across differing DOIs.
    """
    source = source or {}
    if not identity.get("title"):
        identity = {**identity, **agreed_edition_record(identity)}
    authors = identity.get("authors") if isinstance(identity.get("authors"), list) else None
    if not authors and source.get("authors"):
        authors = [name.strip() for name in str(source["authors"]).split(",") if name.strip()]
    authors = person_names(authors)
    author_text = (", ".join(authors[:6]) + (", et al." if len(authors) > 6 else "")) if authors else ""
    own_doi = str(identity.get("doi") or "")
    same_version = not preprint(identity) and (not own_doi or own_doi.casefold() == str(source.get("doi") or "").casefold())
    borrowed = source if same_version else {}
    year = identity.get("year") or (str(borrowed.get("date") or "")[:4] or None)
    title = identity.get("title") or clean_file_title(source.get("title") or "")
    arxiv = str(identity.get("arxiv_id") or "") if preprint(identity) else ""
    venue = identity.get("venue") or borrowed.get("venue") or ""
    if arxiv and (not venue or venue.casefold() == "arxiv"):
        venue = f"arXiv preprint arXiv:{arxiv}"
    doi = own_doi or borrowed.get("doi") or ""
    link = (f"https://doi.org/{doi}" if doi else f"https://arxiv.org/abs/{arxiv}" if arxiv
            else borrowed.get("url") or "")
    head = f"{author_text} ({year})." if author_text and year else f"{author_text}." if author_text else f"({year})." if year else ""
    parts = [head, f"{title.rstrip('.')}.", f"{venue}." if venue else "", link]
    return " ".join(part for part in parts if part).strip()


def agreed_edition_record(identity):
    """Title, authors and year that every candidate edition of an unresolved paper agrees on.

    When a PDF matches several editions (say a working paper and its journal version) and none is chosen, the edition
    stays unconfirmed, but fields all of them share describe the work whatever its edition. Venue, DOI and links differ
    between editions and are never taken. Returns {} unless the editions agree."""
    editions = [row for row in identity.get("editions") or [] if row.get("title")]
    if identity.get("reason_code") != "ambiguous_editions" or not editions:
        return {}
    def title_key(value):
        return " ".join(re.sub(r"[^\w\s]", " ", str(value)).casefold().split())
    def author_key(row):
        return sorted(" ".join(str(name).split()).casefold() for name in row.get("authors") or [])
    first = editions[0]
    if any(title_key(row["title"]) != title_key(first["title"]) for row in editions):
        return {}
    # Of equal titles, prefer the capitalised form a registry gives the work itself.
    record = {"title": max((row["title"] for row in editions), key=lambda value: sum(map(str.isupper, value)))}
    if author_key(first) and all(author_key(row) == author_key(first) for row in editions):
        record["authors"] = list(first["authors"])
    years = {row.get("year") for row in editions}
    if len(years) == 1 and None not in years:
        record["year"] = years.pop()
    return record


def clean_file_title(title):
    """A title that is really an uploaded file name: drop the extension and rejoin words split at a line-break
    hyphen ("Ur- ban" -> "Urban"). Registry titles are never changed."""
    title = " ".join(str(title).split())
    if not re.search(r"\.pdf$", title, re.I):
        return title
    title = re.sub(r"\.pdf$", "", title, flags=re.I)
    return re.sub(r"(?<=[a-z])- (?=[a-z])", "", title).replace("_", " ").strip()


def preprint(identity):
    return identity.get("status") == "verified_preprint" or "arxiv" in str(identity.get("venue") or "").casefold()


def today():
    return date.today().isoformat()
