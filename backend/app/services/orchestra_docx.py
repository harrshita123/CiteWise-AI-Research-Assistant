"""Package an editable Word manuscript using the approved citation records."""
from xml.sax.saxutils import escape

from .manuscript_plan import reference_entry
from .orchestra_export import (_CITATION, accepted_tables, archive, draft_notice, reference_records, table_placement,
                               unverified_records, with_claim_citations)


WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
OPC = "http://schemas.openxmlformats.org/package/2006/relationships"
TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
DRAW = "http://schemas.openxmlformats.org/drawingml/2006"


def paragraph(text, heading=None):
    text = escape("".join(char for char in text if char in "\t\n\r" or 32 <= ord(char) <= 0x10FFFF and
                          ord(char) not in (0xFFFE, 0xFFFF)))
    properties = f'<w:pPr><w:outlineLvl w:val="{heading}"/></w:pPr>' if heading is not None else ""
    formatting = '<w:rPr><w:b/><w:sz w:val="32"/></w:rPr>' if heading is not None else ""
    return f'<w:p>{properties}<w:r>{formatting}<w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def table_xml(table):
    """A bordered Word table with a bold header row; every cell is escaped text."""
    def cell(text, bold=False):
        run = paragraph(text).replace("<w:r>", "<w:r><w:rPr><w:b/></w:rPr>", 1) if bold else paragraph(text)
        return f"<w:tc>{run}</w:tc>"
    borders = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="999999"/>'
                      for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    rows = [f'<w:tr>{"".join(cell(value, True) for value in table["columns"])}</w:tr>']
    rows += [f'<w:tr>{"".join(cell(value) for value in row)}</w:tr>' for row in table["rows"]]
    return (f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders>{borders}</w:tblBorders></w:tblPr>'
            + "".join(rows) + "</w:tbl>")


def image_paragraph(index):
    return (
        '<w:p><w:r><w:drawing><wp:inline><wp:extent cx="4800000" cy="2866667"/>'
        f'<wp:docPr id="{index}" name="Figure {index}"/>'
        f'<a:graphic><a:graphicData uri="{DRAW}/picture"><pic:pic><pic:nvPicPr>'
        f'<pic:cNvPr id="{index}" name="Figure {index}"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="fig{index}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        '<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="4800000" cy="2866667"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>'
        '</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
    )


def manuscript_docx(project, paper_meta, figures=(), disclosure="", citation_style="numeric", allow_unverified=False):
    cited = with_claim_citations(project)
    records = reference_records(cited, paper_meta, allow_unverified)
    notice = draft_notice(project, unverified_records(records))
    project = cited
    body = [paragraph(project.get("title") or project["topic"], 0)]
    if notice:
        body.append(paragraph(notice))
    assets, images = {}, []
    tables, place = accepted_tables(project), table_placement(project)
    for index, section in enumerate(project["sections"]):
        if section["title"].strip().casefold() not in {"references", "bibliography"}:
            body.append(paragraph(section["title"], 1))
            value = _CITATION.sub(lambda match: "" if citation_style == "none" else f"[{records[match[1]][0]}]", section["body"])
            value = value.replace(" .", ".") if citation_style == "none" else value
            body.extend(paragraph(line) for line in value.splitlines() if line.strip())
        if index == place:
            for number, table in enumerate(tables, 1):
                body.extend([paragraph(f"Table {number}. {table['title']}" + (f". {table['caption']}" if table["caption"] else "")),
                             table_xml(table)])
    for index, (figure, content) in enumerate(figures, 1):
        name = f"media/figure-{index}.png"
        assets[f"word/{name}"] = content
        images.append(f'<Relationship Id="fig{index}" Type="{REL}/image" Target="{name}"/>')
        body.extend([image_paragraph(index), paragraph(f"Figure {index}. " + (figure["caption"] or figure["title"]))])
    if disclosure:
        body.extend([paragraph("AI assistance disclosure", 1), paragraph(disclosure)])
    if records:
        body.append(paragraph("References", 1))
        for number, identity in records.values():
            body.append(paragraph(f"[{number}] " + reference_entry(identity)
                                  + (" (publication metadata not yet verified)" if identity.get("unverified") else "")))
    return archive({
        "[Content_Types].xml": (f'<Types xmlns="{TYPES}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>').encode(),
        "_rels/.rels": (f'<Relationships xmlns="{OPC}"><Relationship Id="document" '
                       f'Type="{REL}/officeDocument" Target="word/document.xml"/></Relationships>').encode(),
        "word/_rels/document.xml.rels": (f'<Relationships xmlns="{OPC}">' + "".join(images) + "</Relationships>").encode(),
        "word/document.xml": (f'<w:document xmlns:w="{WORD}" xmlns:r="{REL}" xmlns:a="{DRAW}/main" '
            f'xmlns:wp="{DRAW}/wordprocessingDrawing" xmlns:pic="{DRAW}/picture"><w:body>'
            + "".join(body) + "</w:body></w:document>").encode(),
        **assets,
    })
