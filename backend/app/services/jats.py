"""Extract evidence from JATS XML full text (e.g. PMC via NCBI efetch).

Produces the same TextChunk shape as the PDF path so downstream indexing,
retrieval, and citation are unchanged — but the locator is a section path
(carried in `section`) with page_number=0, since XML has no fixed pages.
"""
from hashlib import sha256
import xml.etree.ElementTree as ET

from .pdf_processing import TextChunk
from .publication_metadata import normalized_title

# Structural elements that are not running prose; excluded from extracted text.
_SKIP = {"table-wrap", "fig", "disp-formula", "inline-formula", "tex-math",
         "xref", "ref-list", "fn-group", "funding-group", "ack"}


class JatsError(ValueError):
    """The document was not parseable JATS full text."""


def _article(xml: bytes | str) -> ET.Element:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as error:
        raise JatsError("Unreadable JATS XML.") from error
    article = root if root.tag == "article" else root.find(".//article")
    if article is None:
        raise JatsError("No <article> element in the document.")
    return article


def _text(element: ET.Element) -> str:
    parts = []

    def walk(node: ET.Element) -> None:
        if node.tag in _SKIP:
            return
        if node.text:
            parts.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                parts.append(child.tail)

    walk(element)
    return " ".join("".join(parts).split())


def jats_identity(xml: bytes | str) -> dict:
    """Title, DOI, and PMCID from the article's own front matter, for validation."""
    article = _article(xml)
    title_el = article.find(".//front//article-title") or article.find(".//article-title")
    ids = {el.get("pub-id-type"): (el.text or "").strip()
           for el in article.findall(".//front//article-id") if el.get("pub-id-type")}
    pmcid = ids.get("pmcid") or ids.get("pmc")
    return {
        "title": _text(title_el) if title_el is not None else "",
        "doi": (ids.get("doi") or "").strip().lower() or None,
        "pmcid": ("PMC" + pmcid.lstrip("PMC")) if pmcid else None,
    }


def matches_jats(xml: bytes | str, grant: dict) -> bool:
    """Require the document's own identity to agree with the grant (no wrong-paper substitution)."""
    try:
        extracted = jats_identity(xml)
    except JatsError:
        return False
    expected_doi = (grant.get("doi") or "").strip().lower() or None
    actual_doi = extracted.get("doi")
    # When both carry a DOI it is the authoritative identifier: the PMCID was derived
    # from this DOI, so an exact DOI match confirms the right article (and tolerates
    # legitimate title variants, e.g. preprint vs published); a mismatch rejects it.
    if expected_doi and actual_doi:
        return expected_doi == actual_doi
    # No DOI to compare — require the document's own title to agree.
    actual_title = normalized_title(extracted.get("title") or "")
    expected_title = normalized_title(grant.get("title") or "")
    return bool(actual_title and expected_title and actual_title == expected_title)


def jats_units(xml: bytes | str, max_characters: int) -> list[tuple[str, str]]:
    """Ordered (section-locator, paragraph-text) pairs: abstract then body sections."""
    article = _article(xml)
    units: list[tuple[str, str]] = []
    total = 0

    def add(locator: str, text: str) -> bool:
        nonlocal total
        cleaned = text.strip()
        if len(cleaned) < 2:
            return True
        units.append((locator[:120] or "Body", cleaned))
        total += len(cleaned)
        return total < max_characters

    for abstract in article.findall(".//front//abstract"):
        for paragraph in abstract.findall(".//p"):
            if not add("Abstract", _text(paragraph)):
                return units

    body = article.find("body")
    if body is not None:
        def walk(section: ET.Element, trail: list[str]) -> bool:
            title_el = section.find("title")
            name = _text(title_el) if title_el is not None else ""
            path = [*trail, name] if name else trail
            label = " › ".join(path) if path else "Body"
            for child in section:
                if child.tag == "p":
                    if not add(label, _text(child)):
                        return False
                elif child.tag == "sec":
                    if not walk(child, path):
                        return False
            return True

        for paragraph in body.findall("p"):
            if not add("Body", _text(paragraph)):
                return units
        for section in body.findall("sec"):
            if not walk(section, []):
                break
    if not units:
        raise JatsError("No readable paragraphs were found in the JATS body.")
    return units


def create_jats_chunks(units: list[tuple[str, str]], tokenizer, chunk_tokens: int = 220,
                       overlap_tokens: int = 30) -> list[TextChunk]:
    """Token-windowed chunks per section locator (same sizing as the PDF chunker)."""
    if not 0 <= overlap_tokens < chunk_tokens <= 254:
        raise ValueError("Chunk size must fit MiniLM, with overlap smaller than the chunk.")
    # Merge consecutive paragraphs that share a locator into one segment.
    segments: list[list[str]] = []
    for locator, text in units:
        if segments and segments[-1][0] == locator:
            segments[-1][1] = segments[-1][1] + " " + text
        else:
            segments.append([locator, text])

    chunks: list[TextChunk] = []
    for locator, segment in segments:
        offsets = tokenizer.encode(segment, add_special_tokens=False).offsets
        start = 0
        while start < len(offsets):
            end = min(start + chunk_tokens, len(offsets))
            text = segment[offsets[start][0]:offsets[end - 1][1]].strip()
            if text:
                chunks.append(TextChunk(chunk_index=len(chunks), page_number=0, text=text,
                                        content_hash=sha256(text.encode("utf-8")).hexdigest(), section=locator))
            if end == len(offsets):
                break
            start = end - overlap_tokens
    if not chunks:
        raise JatsError("No usable text chunks were produced from the JATS full text.")
    return chunks
