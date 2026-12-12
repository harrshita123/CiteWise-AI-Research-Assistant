from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

import pymupdf
from tokenizers import Tokenizer


class PdfValidationError(ValueError):
    pass


class PdfTextUnavailable(PdfValidationError):
    pass


@dataclass(frozen=True)
class PageText:
    page_number: int
    text: str
    headings: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True)
class TextChunk:
    chunk_index: int
    page_number: int
    text: str
    content_hash: str
    section: str | None = None
    experiment: str | None = None


EXPERIMENT_HEADING = re.compile(r"(?i:experiment|study|trial|cohort)\s+(?:[A-Z]\d*|\d+[A-Z]?)")
_EXPERIMENT_SUBSECTION = re.compile(
    r"(?:materials and methods|methods|results|participants|"
    r"(?:experiment|study|trial|cohort) \w+ discussion)", re.I
)


# Standard scholarly section names. A bold line naming one is a heading even when it is set at body size.
SECTION_NAME = re.compile(
    r"(?:\d{1,2}(?:\.\d{1,2})*\.?\s+)?(?:abstract|summary|introduction|background|related work|literature review|"
    r"materials and methods|methods?|methodology|study design|experimental design|participants|procedure|"
    r"results?|findings|results and discussion|(?:general )?discussion|limitations|strengths and limitations|"
    r"conclusions?|future work|references|bibliography|acknowledg(?:e)?ments|appendix(?: [a-z])?|"
    r"supplementary material|supporting information|data availability|funding)", re.I)


# Top-level sections; other standard names (Participants, Procedure, Limitations) are nested under the current one.
_MAJOR_SECTION = re.compile(
    r"(?:\d{1,2}\.?\s+)?(?:abstract|summary|introduction|background|related work|literature review|"
    r"materials and methods|methods?|methodology|results?|findings|results and discussion|(?:general )?discussion|"
    r"conclusions?|future work|references|bibliography|acknowledg(?:e)?ments|appendix(?: [a-z])?|"
    r"supplementary material|supporting information)", re.I)
_BOLD_FONT = re.compile(r"bold|black|heavy|semibold|demibold|[-.,_]B$|[-.,_]Bd$|[-.,_]BI$", re.I)
# A line that is only "References" starts the reference list whatever its typeface (some journals set it small).
_REFERENCE_LIST = re.compile(r"(?:\d{1,2}\.?\s+)?(?:references|bibliography|literature cited|works cited)", re.I)
# The opening of a reference entry: "1. Akdogan, Z.;", "[3] A. Smith,", "Acemoglu, Daron," or "Morgan A." with a year.
_REFERENCE_ENTRY = re.compile(
    r"(?:\[\d{1,3}\]|\d{1,3}\.)\s+\S|[A-Z][A-Za-z'’\-]+(?:,\s+[A-Z]|\s+[A-Z]{1,3}[.,\s])")
_YEAR = re.compile(r"\b(?:1[89]|20)\d\d\b")


def _starts_reference_list(following, repeated_margins) -> bool:
    """A "References" line starts the reference list when what follows reads like a reference entry, or nothing follows
    on the page (the list continues overleaf). A table column of that name is followed by cells such as "[22–25]"."""
    text = " ".join(" ".join(line.split()) for line, key, *_ in following[:4] if key not in repeated_margins).strip()
    return not text or bool(_REFERENCE_ENTRY.match(text) and _YEAR.search(text[:400]))


_SCRIPT_DIGITS = "0123456789+-"
_SUPER = str.maketrans(_SCRIPT_DIGITS, "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
_SUB = str.maketrans(_SCRIPT_DIGITS, "₀₁₂₃₄₅₆₇₈₉₊₋")


def scientific_line(line):
    """Keep positioned numeric scripts distinct from ordinary decimal digits."""
    spans = line["spans"]
    if len(spans) < 2 or tuple(line.get("dir", (1, 0))) != (1, 0):
        return "".join(span["text"] for span in spans)
    result = []
    previous = None
    for span in spans:
        value = span["text"]
        if (previous and result[-1] and result[-1][-1].isalnum()
                and re.fullmatch(r"[+−-]?[0-9]+", value)
                and abs(span["bbox"][0] - previous["bbox"][2]) <= previous["size"] * .22
                and span["size"] <= previous["size"] * .88):
            offset = previous["origin"][1] - span["origin"][1]
            if offset >= previous["size"] * .14:
                value = value.replace("−", "-").translate(_SUPER)
            elif offset <= -previous["size"] * .1:
                value = value.replace("−", "-").translate(_SUB)
        result.append(value)
        previous = span
    return "".join(result)


def original_page_texts(content: bytes, page_numbers: set[int]) -> dict[int, str]:
    """Reconstruct the specified physical pages directly from the original PDF."""
    with pymupdf.open(stream=content, filetype="pdf") as document:
        return {
            number: "\n".join(scientific_line(line) for block in document[number - 1].get_text(
                "dict", sort=True, flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]
                if block["type"] == 0 for line in block["lines"])
            for number in page_numbers if 0 < number <= document.page_count
        }


def _margin_key(text: str, top: float, bottom: float, height: float) -> tuple[str, str] | None:
    if bottom <= height * 0.12:
        margin = "header"
    elif top >= height * 0.82:
        margin = "footer"
    else:
        return None
    # Running page numbers change, while the surrounding header/footer stays the same.
    normalized = re.sub(r"\d+", "#", text.lower())
    return margin, " ".join(normalized.split())


def extract_pages(source: Path | bytes, max_pages: int, max_characters: int) -> tuple[int, list[PageText]]:
    try:
        document = pymupdf.open(source) if isinstance(source, Path) else pymupdf.open(stream=source, filetype="pdf")
    except (pymupdf.FileDataError, RuntimeError) as error:
        raise PdfValidationError("This file could not be read as a PDF.") from error

    with document:
        if not document.is_pdf or document.needs_pass:
            raise PdfValidationError("Upload a PDF that is not password protected.")
        if document.is_repaired or not document.page_count:
            raise PdfValidationError("This PDF is damaged or contains no pages.")
        if document.page_count > max_pages:
            raise PdfValidationError(f"Use a PDF with at most {max_pages} pages for this milestone.")

        extracted = []
        margin_counts: Counter[tuple[str, str]] = Counter()
        character_count = 0
        for page in document:
            lines = []
            margin_keys = set()
            for block in page.get_text("dict", sort=True,
                    flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
                if block["type"] != 0:
                    continue
                for line in block["lines"]:
                    text = scientific_line(line).strip()
                    if not text:
                        continue
                    key = _margin_key(text, line["bbox"][1], line["bbox"][3], page.rect.height)
                    spans = [span for span in line["spans"] if span.get("text", "").strip()]
                    # Rounded like the body size below: PDF font sizes carry float noise (11.9999 for a 12 pt heading).
                    size = round(max((span.get("size", 0) for span in spans), default=0), 1)
                    # Some publishers mark bold only in the font name (e.g. "...TT.B", "Helvetica-Bold").
                    bold = bool(spans) and all(span.get("flags", 0) & pymupdf.TEXT_FONT_BOLD
                                               or _BOLD_FONT.search(span.get("font", "")) for span in spans)
                    lines.append((text, key, size, bold))
                    if key:
                        margin_keys.add(key)
                    character_count += len(text)
            if character_count > max_characters:
                raise PdfValidationError("This PDF contains too much text. Please upload a smaller paper.")
            extracted.append((page.number + 1, lines))
            margin_counts.update(margin_keys)

        repeat_threshold = max(2, (document.page_count * 3 + 4) // 5)
        repeated_margins = {key for key, count in margin_counts.items() if count >= repeat_threshold}
        sizes = Counter()
        for _, lines in extracted:
            for text, key, size, _ in lines:
                if key not in repeated_margins and size:
                    sizes[round(size, 1)] += len(text)
        body_size = sizes.most_common(1)[0][0] if sizes else 0
        pages = []
        for page_number, lines in extracted:
            parts = []
            headings = []
            position = 0
            for line_index, (line, key, size, bold) in enumerate(lines):
                if key in repeated_margins:
                    continue
                normalized = " ".join(line.split())
                if parts:
                    position += 1
                if _REFERENCE_LIST.fullmatch(normalized) and not _starts_reference_list(lines[line_index + 1:], repeated_margins):
                    # A table column titled "References" (cells of citation numbers) is not the reference list.
                    parts.append(normalized)
                    position += len(normalized)
                    continue
                # Font-size is a layout hint, not proof of a semantic section.
                if (_REFERENCE_LIST.fullmatch(normalized)
                        or bold and (EXPERIMENT_HEADING.fullmatch(normalized) or _EXPERIMENT_SUBSECTION.fullmatch(normalized)
                                     or SECTION_NAME.fullmatch(normalized))
                        or body_size and size >= round(body_size * 1.2, 1) and 3 <= len(normalized) <= 120
                        and len(normalized.split()) <= 12 and re.search(r"[A-Za-z]", normalized)
                        and not normalized.endswith((".", "?", "!"))):
                    headings.append((position, normalized))
                parts.append(normalized)
                position += len(normalized)
            text = " ".join(parts)
            if text:
                pages.append(PageText(page_number, text, tuple(headings)))

        if not pages:
            raise PdfTextUnavailable("No readable text was found. Scanned PDFs need OCR, which is not available yet.")
        return document.page_count, pages


def create_chunks(
    pages: list[PageText], tokenizer: Tokenizer, chunk_tokens: int = 220, overlap_tokens: int = 30,
) -> list[TextChunk]:
    if not 0 <= overlap_tokens < chunk_tokens <= 254:
        raise ValueError("Chunk size must fit MiniLM, with overlap smaller than the chunk.")

    chunks = []
    section = None
    parent = None  # the enclosing standard section, so a subheading keeps its context ("Discussion > Limitations of AV")
    experiment = None
    for page in pages:
        boundaries = [(0, section, False)]
        for position, heading in page.headings:
            if position == 0:
                boundaries[0] = (0, heading, True)
            elif 0 < position < len(page.text):
                boundaries.append((position, heading, True))
        for segment_index, (segment_start, heading, starts_section) in enumerate(boundaries):
            section = heading
            if starts_section:
                if EXPERIMENT_HEADING.fullmatch(heading):
                    experiment = section
                elif not _EXPERIMENT_SUBSECTION.fullmatch(heading):
                    experiment = None
                if _MAJOR_SECTION.fullmatch(heading) or EXPERIMENT_HEADING.fullmatch(heading):
                    parent = heading
                elif parent and experiment is None:
                    section = f"{parent} > {heading}"
            segment_end = boundaries[segment_index + 1][0] if segment_index + 1 < len(boundaries) else len(page.text)
            segment = page.text[segment_start:segment_end]
            if starts_section and segment.strip() == heading:
                # A heading followed directly by another heading ("Experiment 1" then "Methods") is not a passage;
                # its context is kept in the next chunk's section and experiment labels.
                continue
            offsets = tokenizer.encode(segment, add_special_tokens=False).offsets
            start = 0
            while start < len(offsets):
                end = min(start + chunk_tokens, len(offsets))
                # Slice source text so punctuation and citation excerpts survive tokenization.
                text = segment[offsets[start][0]:offsets[end - 1][1]].strip()
                if text:
                    chunks.append(TextChunk(
                        chunk_index=len(chunks), page_number=page.page_number, text=text,
                        content_hash=sha256(text.encode("utf-8")).hexdigest(), section=section, experiment=experiment,
                    ))
                if end == len(offsets):
                    break
                start = end - overlap_tokens
    if not chunks:
        raise PdfValidationError("No usable text chunks were found in this PDF.")
    return chunks
