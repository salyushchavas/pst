"""A small Word (.docx) writer for an Ask answer: a title, grey lines under it, paragraphs, and one table whose
header row repeats on every page. Landscape Letter (Legal or Tabloid for a
wide table). No dependency: a .docx is a zip of a few XML files.

Text is written as plain runs (never fields or links), so nothing from a mailbox can run in Word."""

from __future__ import annotations

import re
import zipfile
from io import BytesIO
from xml.sax.saxutils import escape

from . import pdfdoc

MAX_ROWS = 5_000              # rows written; a longer table ends with a line saying how many were left out
MAX_CELL_CHARS = 2_000
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_SURROGATES = re.compile(r"[\ud800-\udfff]")
PAGE_W, PAGE_H, MARGIN = 15840, 12240, 720          # twentieths of a point: 11 x 8.5 in, 0.5 in margins

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
    '</Types>')
_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" '
    'Target="docProps/core.xml"/>'
    '</Relationships>')
_DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
    'Target="styles.xml"/>'
    '</Relationships>')
_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" '
    'w:cs="Calibri"/><w:sz w:val="20"/><w:szCs w:val="20"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault>'
    '<w:pPrDefault><w:pPr><w:spacing w:after="80" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
    '</w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:qFormat/>'
    '<w:pPr><w:spacing w:after="120"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/><w:szCs w:val="32"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
    '<w:qFormat/><w:pPr><w:keepNext/><w:spacing w:after="80"/><w:outlineLvl w:val="0"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="26"/><w:szCs w:val="26"/></w:rPr></w:style>'
    '</w:styles>')
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _clean(text) -> str:
    text = _BAD_XML.sub("", _SURROGATES.sub("", "" if text is None else str(text)))
    return text if len(text) <= MAX_CELL_CHARS else text[:MAX_CELL_CHARS - 1] + "…"


def _runs(text: str, rpr: str = "") -> str:
    """Runs for text, line breaks kept."""
    out = []
    for i, line in enumerate(_clean(text).split("\n")):
        if i:
            out.append(f"<w:r>{rpr and f'<w:rPr>{rpr}</w:rPr>'}<w:br/></w:r>")
        out.append(f'<w:r>{rpr and f"<w:rPr>{rpr}</w:rPr>"}<w:t xml:space="preserve">{escape(line)}</w:t></w:r>')
    return "".join(out)


def _para(text: str, rpr: str = "", ppr: str = "") -> str:
    return f"<w:p>{ppr and f'<w:pPr>{ppr}</w:pPr>'}{_runs(text, rpr)}</w:p>"


def _layout(columns: list[str], rows: list[list[str]]) -> tuple[int, int, int, list[int]]:
    """(page width, page height, text size in half-points, column widths), page sizes and widths in twips. The
    PDF's layout, measured the same way (its margins and cell padding are these): no column narrower than its
    heading's longest word or its short values, and wider paper (Legal, then Tabloid) for a wide table before
    smaller text."""
    pw, ph, size, widths = pdfdoc._fit(columns, [[_clean(x) for x in r] for r in rows])
    twips = [int(w * 20) for w in widths]
    return int(pw * 20), int(ph * 20), max(12, round(size * 2)), twips


def _block(p) -> str:
    """A paragraph as Word shows it; one with a kind (askexport.Block): "h" a heading in bold, "li" a list item
    indented as deep as it is, "quote" indented in grey italics."""
    kind, depth = getattr(p, "kind", "p"), int(getattr(p, "depth", 0) or 0)
    if kind == "h":
        return _para(p, '<w:b/><w:sz w:val="26"/>', '<w:keepNext/><w:spacing w:before="240"/>')
    if kind == "li":
        return _para(p, "", f'<w:spacing w:before="60" w:after="0"/><w:ind w:left="{360 + 360 * depth}" '
                            'w:hanging="240"/>')
    if kind == "quote":
        return _para(p, '<w:i/><w:color w:val="595959"/>', '<w:spacing w:before="120"/><w:ind w:left="567"/>')
    return _para(p, ppr='<w:spacing w:before="120"/>')


def build(title: str, meta: list[str] | None = None, columns: list[str] | None = None,
          rows: list[list[str]] | None = None, paragraphs: list[str] | None = None,
          appendix: list[str] | None = None, appendix_title: str = "Sources",
          after: list[str] | None = None) -> bytes:
    """The .docx as bytes. `rows` are lists of cell texts in the order of `columns`; `appendix`: lines listed
    after the table under the heading `appendix_title` (the source emails); `after`: paragraphs after the table
    (the words an answer wrote under its table)."""
    meta, columns, rows, paragraphs = meta or [], columns or [], rows or [], paragraphs or []
    body = [_para(title or "Answer", ppr='<w:pStyle w:val="Title"/>')]
    body += [_para(m, '<w:color w:val="595959"/><w:sz w:val="18"/>') for m in meta]
    body += [_block(p) for p in paragraphs]
    page_w, page_h = PAGE_W, PAGE_H
    if columns:
        shown = rows[:MAX_ROWS]
        page_w, page_h, half_pts, widths = _layout(columns, [[str(x) if x is not None else "" for x in r]
                                                             for r in shown])
        border = '<w:{0} w:val="single" w:sz="4" w:space="0" w:color="BFBFBF"/>'
        borders = "".join(border.format(k) for k in ("top", "left", "bottom", "right", "insideH", "insideV"))
        tbl = ['<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
               f'<w:tblBorders>{borders}</w:tblBorders><w:tblLayout w:type="fixed"/>'
               '<w:tblCellMar><w:top w:w="40" w:type="dxa"/><w:left w:w="80" w:type="dxa"/>'
               '<w:bottom w:w="40" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tblCellMar></w:tblPr>',
               "<w:tblGrid>" + "".join(f'<w:gridCol w:w="{w}"/>' for w in widths) + "</w:tblGrid>"]
        small = f'<w:sz w:val="{half_pts}"/><w:szCs w:val="{half_pts}"/>'
        cell_p = '<w:spacing w:after="0" w:line="240" w:lineRule="auto"/>'

        def cell(text: str, w: int, head: bool) -> str:
            shade = '<w:shd w:val="clear" w:color="auto" w:fill="F2F2F2"/>' if head else ""
            gap = not head and _clean(text).strip() == pdfdoc.NOT_STATED     # gaps in grey, the values stand out
            rpr = ("<w:b/>" if head else "") + ('<w:color w:val="8C8C8C"/>' if gap else "") + small
            return f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/>{shade}</w:tcPr>{_para(text, rpr, cell_p)}</w:tc>'

        tbl.append('<w:tr><w:trPr><w:tblHeader/><w:cantSplit/></w:trPr>'
                   + "".join(cell(c, w, True) for c, w in zip(columns, widths)) + "</w:tr>")
        for r in shown:
            cells = [str(r[i]) if i < len(r) and r[i] is not None else "" for i in range(len(columns))]
            tbl.append("<w:tr><w:trPr><w:cantSplit/></w:trPr>"
                       + "".join(cell(c, w, False) for c, w in zip(cells, widths)) + "</w:tr>")
        tbl.append("</w:tbl>")
        body.append("".join(tbl))
        if len(rows) > len(shown):
            body.append(_para(f"{len(rows) - len(shown):,} more rows are not shown here. Download Excel or CSV for "
                              "every row.", '<w:i/><w:color w:val="595959"/>', '<w:spacing w:before="120"/>'))
        else:
            body.append(_para(""))          # Word needs a paragraph after a table that ends the document
    body += [_block(p) for p in after or []]
    if appendix:
        body.append(_para(appendix_title, "<w:b/>", '<w:pStyle w:val="Heading1"/><w:spacing w:before="240"/>'))
        body += [_para(x, '<w:sz w:val="17"/><w:szCs w:val="17"/>', '<w:spacing w:after="0"/>') for x in appendix]
    sect = (f'<w:sectPr><w:pgSz w:w="{page_w}" w:h="{page_h}" w:orient="landscape"/>'
            f'<w:pgMar w:top="{MARGIN}" w:right="{MARGIN}" w:bottom="{MARGIN}" w:left="{MARGIN}" w:header="360" '
            'w:footer="360" w:gutter="0"/></w:sectPr>')
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f"<w:document {_W}><w:body>{''.join(body)}{sect}</w:body></w:document>")
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:title>{escape(_clean(title)[:200])}</dc:title></cp:coreProperties>")
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CONTENT_TYPES)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        z.writestr("word/styles.xml", _STYLES)
        z.writestr("word/document.xml", document)
        z.writestr("docProps/core.xml", core)
    return buf.getvalue()
