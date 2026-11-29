"""Conservative layout analysis for the Studio's reference-paper outline."""
from collections import Counter
from dataclasses import dataclass
import re
from statistics import median

import pymupdf

from .pdf_processing import PdfValidationError


_CANONICAL = re.compile(
    r"^(?:abstract|summary|introduction|background|related work|literature review|materials and methods|"
    r"methods?|methodology|study design|experimental design|results?|findings|results and discussion|"
    r"discussion|limitations|strengths and limitations|conclusions?|future work|references|bibliography|"
    r"acknowledg(?:e)?ments|appendix(?: [a-z])?|supplementary material)$", re.I)
_NUMBERED = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)[.)]?\s+(.+)$")
_ABSTRACT_LABEL = re.compile(
    r"^(importance|background|objective[s]?|design, setting, and participants|design|setting|participants|"
    r"exposures?|interventions?|main outcomes and measures|methods?|results?|conclusions?(?: and relevance)?|"
    r"trial registration)\s*[:.]?\s*(.*)$", re.I)
_METADATA = re.compile(
    r"^(?:doi\b|https?://|issn\b|copyright\b|©|published\b|received\b|accepted\b|"
    r"open access\b|volume\s+\d|vol\.\s*\d|original investigation\b|research article\b|"
    r"author affiliations?\b|correspondence\b|www\.)|\bdoi:|\b10\.\d{4,9}/", re.I)
_CAPTION = re.compile(r"^(?:fig(?:ure)?\.?|table|box|chart|scheme)\s+[A-Z]?\d+(?:[. :]|$)", re.I)
_SENTENCE = re.compile(
    r"\b(?:was|were|has|have|had|showed|found|reported|observed|suggests?|demonstrated|indicated|"
    r"could|should|would|therefore|however|and we|we |this study|in the present)\b", re.I)


@dataclass(frozen=True)
class Line:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    bold: bool


def _margin(line, height):
    if line.y1 < height * .13:
        return "header", re.sub(r"\d+", "#", line.text.casefold())
    if line.y0 > height * .87:
        return "footer", re.sub(r"\d+", "#", line.text.casefold())
    return None


def _ordered(lines, width):
    """Reorder split columns when both sides have substantial overlapping text."""
    middle = width / 2
    left = [line for line in lines if line.x1 <= middle + 2 and len(line.text) >= 30]
    right = [line for line in lines if line.x0 >= middle - 2 and len(line.text) >= 30]
    if len(left) < 3 or len(right) < 3 or min(max(line.y1 for line in left), max(line.y1 for line in right)) <= max(
            min(line.y0 for line in left), min(line.y0 for line in right)):
        return sorted(lines, key=lambda line: (round(line.y0 / 3), line.x0)), False

    ordered, pending = [], []
    for line in sorted(lines, key=lambda item: (item.y0, item.x0)):
        if line.x0 < middle - 12 and line.x1 > middle + 12:
            ordered.extend(sorted(pending, key=lambda item: (item.x0 >= middle - 2, item.y0, item.x0)))
            pending.clear()
            ordered.append(line)
        else:
            pending.append(line)
    ordered.extend(sorted(pending, key=lambda item: (item.x0 >= middle - 2, item.y0, item.x0)))
    return ordered, True


def _name_like(text):
    names = re.sub(r"\b(?:MD|PhD|MSc|MPH)\b|[0-9*†‡]", "", text).strip(" ,;")
    if not re.search(r"[,;]|\band\b|\b(?:MD|PhD|MSc|MPH)\b", text):
        return False
    groups = [group.strip().split() for group in re.split(r"[,;]|\band\b", names) if group.strip()]
    return len(groups) > 1 and all(1 <= len(group) <= 5 and
        all(word[0].isupper() or word.casefold() in {"de", "van", "von"} for word in group if word) for group in groups)


def _heading(line, body_size):
    label = line.text.strip(" :")
    numbered = _NUMBERED.fullmatch(label)
    candidate = numbered[2] if numbered else label
    if _CANONICAL.fullmatch(candidate):
        return candidate, "subheading" if numbered and "." in numbered[1] else "heading", "clear"
    if re.search(r"\b(?:and|or|is|was|the|a|an|of|in|for|by|to|with|as|that|from|at)$", candidate, re.I):
        return None
    if (not 4 <= len(candidate) <= 78 or not 1 <= len(candidate.split()) <= 9
            or candidate.endswith((".", "?", "!", ",", "-")) or _SENTENCE.search(candidate)
            or not any(char.isalpha() for char in candidate) or not candidate[0].isupper()):
        return None
    looks_titled = candidate.isupper() or sum(word[0].isupper() for word in candidate.split()) * 2 > len(candidate.split())
    strong_style = line.bold or line.size >= body_size * 1.14
    if numbered and strong_style:
        return candidate, "subheading" if "." in numbered[1] else "heading", "likely"
    if strong_style and looks_titled:
        return candidate, "heading", "likely"
    return None


def analyze_pdf_structure(content: bytes, page_limit: int, character_limit: int, metadata: dict | None = None):
    metadata = metadata or {}
    pages, margins = [], Counter()
    skipped, characters, clipped = [], 0, False
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise PdfValidationError("The original PDF could not be read.") from exc

    with document:
        if document.needs_pass or document.is_repaired or not document.page_count:
            raise PdfValidationError("This PDF is damaged or password protected.")
        total_pages = document.page_count
        for page in document:
            if page.number >= page_limit:
                clipped = True
                break
            lines = []
            for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
                if block["type"] != 0:
                    continue
                for row in block["lines"]:
                    spans = [span for span in row["spans"] if span.get("text", "").strip()]
                    text = " ".join("".join(span["text"] for span in row["spans"]).split())
                    if not text or not spans:
                        continue
                    characters += len(text)
                    if characters > character_limit:
                        clipped = True
                        break
                    size = max(span["size"] for span in spans)
                    bold = sum(len(span["text"]) for span in spans if span.get("flags", 0) & 16) >= len(text) * .6
                    lines.append(Line(text, *row["bbox"], size, bold))
                if clipped:
                    break
            if clipped:
                break
            if not any(char.isalpha() for line in lines for char in line.text) or (
                sum(char.isalpha() for line in lines for char in line.text) < 35 and page.get_images(full=True)
            ):
                skipped.append(page.number + 1)
                continue
            margins.update({key for line in lines if (key := _margin(line, page.rect.height))})
            pages.append((page.number + 1, page.rect.width, page.rect.height, lines))

    recurring = {key for key, count in margins.items() if count >= max(2, (len(pages) + 1) // 2)}
    sizes = [line.size for _, _, _, lines in pages for line in lines if len(line.text) > 55]
    body_size = median(sizes) if sizes else 10
    counts = Counter()
    sections = []
    active = None
    columns = 0
    title = metadata.get("title") or ""
    normalized_title = " ".join(str(title).casefold().split())
    author_names = " ".join(metadata.get("authors") or []).casefold()
    in_references = False
    for page_number, width, height, lines in pages:
        ordered, split = _ordered(lines, width)
        columns += split
        for line in ordered:
            text = line.text
            position = _margin(line, height)
            first_front = page_number == 1 and active is None and line.y0 < height * .36
            heading = _heading(line, body_size)
            if position in recurring or (position and (text.isdecimal() or _METADATA.search(text))):
                kind = position[0]
            elif _CAPTION.match(text):
                kind = "figure_caption" if re.match(r"fig", text, re.I) else "table"
            elif _METADATA.search(text):
                kind = "journal_metadata"
            elif first_front and (_name_like(text) or (len(text.split()) >= 2 and text.casefold() in author_names)):
                kind = "authors"
            elif first_front and ((normalized_title and (text.casefold() in normalized_title or normalized_title in text.casefold())) or
                    (not heading or heading[2] != "clear") and line.size >= body_size * 1.32):
                kind = "title"
                if not title:
                    title = text
            else:
                opening_abstract = _ABSTRACT_LABEL.match(text) if first_front else None
                inline_abstract = first_front and re.match(r"^(?:abstract|summary)[.:]\s+\S", text, re.I)
                if inline_abstract or (opening_abstract and opening_abstract[1].casefold() in {"importance", "background", "objective", "objectives"}
                        and opening_abstract[2] and (line.bold or ":" in text[:20])):
                    active = {"id": f"{page_number}-{len(sections)}", "name": "Abstract", "page": page_number,
                              "kind": "heading", "confidence": "likely", "excerpt": "", "words": 0}
                    sections.append(active)
                    counts["heading"] += 1
                abstract_heading = bool(active and active["name"].casefold() in {"abstract", "summary"})
                label = _ABSTRACT_LABEL.match(text) if abstract_heading else None
                # A standalone main heading outside the abstract begins a new section.
                if label and (label[2] or label[1].casefold() in {"importance", "objective", "objectives", "trial registration"}
                              or not heading or (line.bold and line.size <= body_size * 1.08)):
                    kind = "abstract_part"
                elif heading and (not in_references or _CANONICAL.fullmatch(heading[0])):
                    name, kind, confidence = heading
                    if name.casefold() in {"references", "bibliography"}:
                        in_references = True
                        kind = "references"
                    elif name.casefold().startswith(("appendix", "supplementary")):
                        in_references = False
                    active = {"id": f"{page_number}-{len(sections)}", "name": name, "page": page_number,
                              "kind": kind, "confidence": confidence, "excerpt": "", "words": 0}
                    if len(sections) < 60:
                        sections.append(active)
                    else:
                        clipped = True
                elif in_references:
                    kind = "reference_entry"
                elif len(re.findall(r"\b\d+(?:\.\d+)?\b", text)) >= 4 and len(text.split()) <= 12:
                    kind = "table"
                else:
                    kind = "abstract_text" if abstract_heading else "body"
                if active and kind in {"body", "abstract_part", "abstract_text", "reference_entry"}:
                    active["words"] += len(text.split())
                    if len(active["excerpt"]) < 650:
                        active["excerpt"] = (active["excerpt"] + " " + text).strip()[:650]
            counts[kind] += 1

    return {"title": title or None, "authors": metadata.get("authors") or [], "venue": metadata.get("venue"),
            "page_count": total_pages, "readable_pages": len(pages), "unreadable_pages": skipped,
            "partial": bool(skipped or clipped or not sections), "sections": sections,
            "diagnostics": {"multi_column_pages": columns, "classifications": dict(counts), "truncated": clipped}}
