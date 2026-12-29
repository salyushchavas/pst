"""A small Word (.docx) writer for an Ask answer, laid out like the PDF: the question as the title, the answer's
words (real headings, paragraphs with bold, bulleted and numbered lists, quotes), every table where it stands (a
shaded header row that repeats on every page, light borders, padded cells that wrap), then the Sources, with page
numbers in the footer. Letter paper with 0.75 in margins: portrait, or landscape as the PDF chooses (a very wide
table gets smaller text, never larger paper). No dependency: a .docx is a zip of a few XML files.

Text is written as plain runs (never fields or links), so nothing from a mailbox can run in Word; the only fields
are the footer's own page numbers.

Every row of every table is written (the document is streamed into the file, so a long table is never held whole
as text), and a chart (a pdfdoc Figure that carries its chart) is a native Word chart with its data in an embedded
workbook, so Word can show and edit it."""

from __future__ import annotations

import re
import zipfile
from io import BytesIO
from xml.sax.saxutils import escape

from . import pdfdoc
from .pdfdoc import Figure, Grid, Para

MAX_ROWS = 0                  # when above 0: rows written, a longer table ending with a line saying how many were not
SPLIT_CHARS = 1_500           # a row holding a value longer than this may go on over a page break
CHART_W, CHART_H = 468.0, 280.0   # a chart's size, points
KEEP_ROWS = 25                # a table with no more rows than this is kept on one page
_BAD_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_SURROGATES = re.compile(r"[\ud800-\udfff]")
MARGIN = int(pdfdoc.MARGIN * 20)                    # twentieths of a point: 0.75 in
PAGE_W, PAGE_H = int(pdfdoc.PAGE_W * 20), int(pdfdoc.PAGE_H * 20)    # landscape Letter
NOT_STATED = pdfdoc.NOT_STATED

INK, GREY, RULE, HEAD_FILL, ZEBRA = "1C232E", "6B7582", "C5CDD6", "E7EDF4", "F7F9FB"

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/word/settings.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
    '<Override PartName="/word/footer1.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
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
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" '
    'Target="settings.xml"/>'
    '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" '
    'Target="footer1.xml"/>'
    '</Relationships>')
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
# 10.5 pt Calibri, lines 1.35 apart, 8 pt after each paragraph; headings 16 pt below what is above them
_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<w:styles {_W}>'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" '
    f'w:cs="Calibri"/><w:color w:val="{INK}"/><w:sz w:val="21"/><w:szCs w:val="21"/><w:lang w:val="en-US"/>'
    '</w:rPr></w:rPrDefault>'
    '<w:pPrDefault><w:pPr><w:spacing w:before="0" w:after="160" w:line="324" w:lineRule="auto"/></w:pPr>'
    '</w:pPrDefault></w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/>'
    '<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="6" '
    f'w:color="{RULE}"/></w:pBdr><w:spacing w:after="280" w:line="276" w:lineRule="auto"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="34"/><w:szCs w:val="34"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/>'
    '<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:keepLines/>'
    '<w:spacing w:before="320" w:after="120" w:line="276" w:lineRule="auto"/><w:outlineLvl w:val="1"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="27"/><w:szCs w:val="27"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/>'
    '<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:keepLines/>'
    '<w:spacing w:before="320" w:after="100" w:line="276" w:lineRule="auto"/><w:outlineLvl w:val="2"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="23"/><w:szCs w:val="23"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/><w:basedOn w:val="Normal"/>'
    f'<w:pPr><w:pBdr><w:left w:val="single" w:sz="18" w:space="8" w:color="{RULE}"/></w:pBdr>'
    '<w:ind w:left="300"/></w:pPr>'
    f'<w:rPr><w:i/><w:color w:val="{GREY}"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="TableText"><w:name w:val="Table Text"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:spacing w:before="0" w:after="0" w:line="264" w:lineRule="auto"/></w:pPr>'
    '<w:rPr><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="footer"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:jc w:val="right"/><w:spacing w:after="0"/></w:pPr>'
    f'<w:rPr><w:color w:val="{GREY}"/><w:sz w:val="16"/><w:szCs w:val="16"/></w:rPr></w:style>'
    '</w:styles>')
_SETTINGS = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:settings {_W}>'
             '<w:defaultTabStop w:val="360"/><w:compat><w:compatSetting w:name="compatibilityMode" '
             'w:uri="http://schemas.microsoft.com/office/word" w:val="15"/></w:compat></w:settings>')


def _field(code: str) -> str:
    return (f'<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> {code} '
            '</w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>')


_FOOTER = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr {_W}><w:p><w:pPr>'
           '<w:pStyle w:val="Footer"/></w:pPr><w:r><w:t xml:space="preserve">Page </w:t></w:r>' + _field("PAGE") +
           '<w:r><w:t xml:space="preserve"> of </w:t></w:r>' + _field("NUMPAGES") + '</w:p></w:ftr>')


def _clean(text) -> str:
    """Text as Word can hold it: every line break one "\n" ("\r\n" and "\r" too), no control characters or lone
    surrogates. Word has no cell limit, so a long value is kept whole."""
    text = "" if text is None else str(text)
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _BAD_XML.sub("", _SURROGATES.sub("", text))


def _hex(color) -> str:
    """A fill as Word writes it ("E7EDF4"), from "#E7EDF4" or (r, g, b) in 0-1."""
    if isinstance(color, tuple):
        return "".join(f"{round(c * 255):02X}" for c in color)
    return str(color).lstrip("#").upper()[-6:]


def _runs(text: str, rpr: str = "") -> str:
    """Runs for text, line breaks kept. A dash between words stays at the end of its line (a no-break space before
    it), so no line starts with "- Java", which reads as a bullet point."""
    out = []
    for i, line in enumerate(pdfdoc._glue(_clean(text)).split("\n")):
        if i:
            out.append(f"<w:r>{rpr and f'<w:rPr>{rpr}</w:rPr>'}<w:br/></w:r>")
        if line:
            out.append(f'<w:r>{rpr and f"<w:rPr>{rpr}</w:rPr>"}<w:t xml:space="preserve">{escape(line)}</w:t></w:r>')
    return "".join(out)


def _para(text: str, rpr: str = "", ppr: str = "") -> str:
    return f"<w:p>{ppr and f'<w:pPr>{ppr}</w:pPr>'}{_runs(text, rpr)}</w:p>"


def _rich(runs: list[tuple[str, bool]], rpr: str = "") -> str:
    return "".join(_runs(t, ("<w:b/>" if b else "") + rpr) for t, b in runs)


def _spacer(pts: float) -> str:
    """An empty paragraph exactly `pts` high: the room above or below a table."""
    return (f'<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="{int(pts * 20)}" w:lineRule="exact"/>'
            '<w:rPr><w:sz w:val="2"/><w:szCs w:val="2"/></w:rPr></w:pPr></w:p>')


def _words(p: Para, nxt: str | None) -> str:
    """A paragraph as Word shows it: a real heading, a list item (its marker, then its words, hanging), a quote."""
    if p.kind == "h":
        style = "Heading2" if p.level <= 2 else "Heading3"
        return f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{_rich([(t, False) for t, _ in p.runs])}</w:p>'
    if p.kind == "li":
        left = 360 + 360 * p.depth
        mark = "•" if p.marker in ("", "-") and not p.depth else "–" if p.marker in ("", "-") else p.marker
        after = 80 if nxt == "li" else 160
        ppr = (f'<w:tabs><w:tab w:val="left" w:pos="{left}"/></w:tabs><w:spacing w:after="{after}"/>'
               f'<w:ind w:left="{left}" w:hanging="300"/>')
        return (f'<w:p><w:pPr>{ppr}</w:pPr><w:r><w:t xml:space="preserve">{escape(mark)}</w:t></w:r><w:r><w:tab/></w:r>'
                f'{_rich(p.runs)}</w:p>')
    if p.kind == "quote":
        return f'<w:p><w:pPr><w:pStyle w:val="Quote"/></w:pPr>{_rich(p.runs)}</w:p>'
    if p.kind == "code":
        # a code block: its lines exactly as written (indents kept, no dash glued), fixed-width, on a grey band
        rpr = ('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/><w:noProof/>'
               '<w:sz w:val="18"/><w:szCs w:val="18"/>')
        runs = []
        for i, line in enumerate(_clean(p.text).replace("\t", "    ").split("\n")):
            if i:
                runs.append(f"<w:r><w:rPr>{rpr}</w:rPr><w:br/></w:r>")
            if line:
                runs.append(f'<w:r><w:rPr>{rpr}</w:rPr><w:t xml:space="preserve">{escape(line)}</w:t></w:r>')
        ppr = ('<w:shd w:val="clear" w:color="auto" w:fill="F4F6F8"/><w:spacing w:before="60" w:after="160" '
               'w:line="260" w:lineRule="auto"/><w:ind w:left="120" w:right="120"/>')
        return f"<w:p><w:pPr>{ppr}</w:pPr>{''.join(runs)}</w:p>"
    if p.kind == "note":
        rpr = f'<w:i/><w:color w:val="{GREY}"/><w:sz w:val="17"/><w:szCs w:val="17"/>'
        return f'<w:p><w:pPr><w:spacing w:before="60"/></w:pPr>{_rich(p.runs, rpr)}</w:p>'
    return f"<w:p>{_rich(p.runs)}</w:p>"


def _table(g: Grid, total_twips: int, page_h: float = 792.0) -> str:
    """A Word table; page_h is the page height in points."""
    return "".join(_table_parts(g, total_twips, page_h))


def _table_parts(g: Grid, total_twips: int, page_h: float = 792.0):
    """A Word table as pieces of XML, its rows made as they are written."""
    size, widths = pdfdoc.grid_layout(g, total_twips / 20)
    twips = [max(200, int(w * 20)) for w in widths]
    half_pts = max(13, round(size * 2))
    border = '<w:{0} w:val="single" w:sz="4" w:space="0" w:color="' + RULE + '"/>'
    borders = "".join(border.format(k) for k in ("top", "left", "bottom", "right", "insideH", "insideV"))
    yield (f'<w:tbl><w:tblPr><w:tblW w:w="{sum(twips)}" w:type="dxa"/><w:tblInd w:w="0" w:type="dxa"/>'
           f'<w:tblBorders>{borders}</w:tblBorders><w:tblLayout w:type="fixed"/>'
           '<w:tblCellMar><w:top w:w="80" w:type="dxa"/><w:left w:w="120" w:type="dxa"/>'
           '<w:bottom w:w="80" w:type="dxa"/><w:right w:w="120" w:type="dxa"/></w:tblCellMar>'
           '<w:tblLook w:val="0000" w:firstRow="0" w:lastRow="0" w:firstColumn="0" w:lastColumn="0" w:noHBand="1" '
           'w:noVBand="1"/></w:tblPr>'
           + "<w:tblGrid>" + "".join(f'<w:gridCol w:w="{w}"/>' for w in twips) + "</w:tblGrid>")
    small = f'<w:sz w:val="{half_pts}"/><w:szCs w:val="{half_pts}"/>'
    jc = {"right": "right", "center": "center"}

    # a table that fits easily on a page stays on one page (each row kept with the next), as the PDF keeps it; a
    # longer one is left to flow, so it never leaves a page empty above it
    room = page_h - 2 * MARGIN / 20 - 24
    together = (len(g.rows) <= KEEP_ROWS
                and pdfdoc.grid_height(g, total_twips / 20, room) <= room * 0.6)

    def cell(text: str, w: int, i: int, head: bool, fill: str, muted: bool, last: bool = False,
             r: int = -1, bold: bool = False) -> str:
        shade = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ""
        rpr = ("<w:b/>" if head or bold else "") + (f'<w:i/><w:color w:val="{GREY}"/>' if muted else "") + small
        align = jc.get(g.alignment(i))
        # a record's rows (a table too wide for the page) stay together, with no line between them
        inner = bool(g.groups) and r >= 0 and not g.is_end(r)
        edges = ""
        if g.groups and r >= 0:
            edges = (("" if g.is_start(r) else '<w:top w:val="nil"/>') + ('<w:bottom w:val="nil"/>' if inner else ""))
            edges = f"<w:tcBorders>{edges}</w:tcBorders>" if edges else ""
        ppr = ('<w:pStyle w:val="TableText"/>' + ("<w:keepNext/>" if (together and not last) or head or inner else "")
               + (f'<w:jc w:val="{align}"/>' if align else ""))
        return (f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/>{edges}{shade}<w:vAlign w:val="center"/></w:tcPr>'
                f'{_para(text, rpr, ppr)}</w:tc>')

    yield ('<w:tr><w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>'
           + "".join(cell(c, w, i, True, HEAD_FILL, False) for i, (c, w) in enumerate(zip(g.columns, twips)))
           + "</w:tr>")
    shown = len(g.rows) if not MAX_ROWS else min(MAX_ROWS, len(g.rows))
    batch: list[str] = []
    for r in range(shown):
        row = g.rows[r]
        cells = [str(row[i]) if i < len(row) and row[i] is not None else "" for i in range(len(g.columns))]
        bold = r in g.strong
        base = TOTAL_FILL if bold else ZEBRA if g.group_of(r) % 2 else ""
        # a row with a very long value may go on over a page break (Word would otherwise cut it at the page)
        split = any(len(c) > SPLIT_CHARS for c in cells)
        batch.append(("<w:tr>" if split else "<w:tr><w:trPr><w:cantSplit/></w:trPr>")
                     + "".join(cell(c, w, i, False, (_hex(g.shade(r, i)) if g.shade is not None and g.shade(r, i)
                                                     else base),
                                     (r, i) in g.muted, r == shown - 1, r, bold)
                               for i, (c, w) in enumerate(zip(cells, twips))) + "</w:tr>")
        if not g.groups or g.is_end(r):
            g.tally[0] += 1
        if len(batch) >= 200:
            yield "".join(batch)
            batch = []
    if batch:
        yield "".join(batch)
    yield "</w:tbl>"


TOTAL_FILL = "F1F4F8"
_WP = 'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'


def _chart_run(k: int, f: Figure, usable_pt: float) -> str:
    """A chart as an inline drawing (its part is word/charts/chart{k}.xml)."""
    w = min(usable_pt, CHART_W)
    h = w * (CHART_H / CHART_W)
    title = escape(_clean(f.title or "Chart"), {'"': "&quot;"})
    return ('<w:p><w:pPr><w:keepNext/><w:spacing w:before="120" w:after="120"/></w:pPr><w:r><w:drawing>'
            f'<wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{int(w * 12700)}" '
            f'cy="{int(h * 12700)}"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
            f'<wp:docPr id="{k}" name="Chart {k}" descr="{title}"/><wp:cNvGraphicFramePr/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
            '<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
            f'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rIdC{k}"/>'
            "</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>")


def render(title: str | None, blocks: list) -> bytes:
    """The .docx as bytes: the title, then each block (a pdfdoc Para, Grid or Figure) in order."""
    blocks = pdfdoc.prepare(blocks)
    grids = [b for b in blocks if isinstance(b, Grid)]
    pw, ph = pdfdoc.page_for(grids)
    page_w, page_h = int(pw * 20), int(ph * 20)
    usable = page_w - 2 * MARGIN
    kinds = [b.kind if isinstance(b, Para) else "table" for b in blocks]
    charts = [b for b in blocks if isinstance(b, Figure) and b.chart is not None]

    def body():
        if title is not None:
            yield f'<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr>{_runs(title or "Answer")}</w:p>'
        k_chart = 0
        for k, b in enumerate(blocks):
            nxt = kinds[k + 1] if k + 1 < len(kinds) else None
            if isinstance(b, Grid):
                if k and kinds[k - 1] != "h":
                    yield _spacer(4)
                yield from _table_parts(b, usable, ph)
                if MAX_ROWS and len(b.rows) > MAX_ROWS:
                    yield _words(Para([(f"{len(b.rows) - MAX_ROWS:,} more rows are not shown here. The Excel and "
                                        "CSV files have every row.", False)], "note"), nxt)
                yield _spacer(12)
            elif isinstance(b, Figure):
                if b.chart is not None:
                    k_chart += 1
                    yield _chart_run(k_chart, b, usable / 20)
            else:
                yield _words(b, nxt)
        if not blocks or isinstance(blocks[-1], Grid):
            yield "<w:p/>"              # Word needs a paragraph after a table that ends the document

    orient = ' w:orient="landscape"' if page_w > page_h else ""
    sect = (f'<w:sectPr><w:footerReference w:type="default" r:id="rId3"/>'
            f'<w:pgSz w:w="{page_w}" w:h="{page_h}"{orient}/>'
            f'<w:pgMar w:top="{MARGIN}" w:right="{MARGIN}" w:bottom="{MARGIN}" w:left="{MARGIN}" w:header="432" '
            'w:footer="432" w:gutter="0"/></w:sectPr>')
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:title>{escape(_clean(title or '')[:200])}</dc:title></cp:coreProperties>")
    types, rels = _CONTENT_TYPES, _DOC_RELS
    if charts:
        types = types.replace("<Override ", '<Default Extension="xlsx" ContentType="application/vnd.openxmlformats-'
                              'officedocument.spreadsheetml.sheet"/><Override ', 1).replace(
            "</Types>", "".join(f'<Override PartName="/word/charts/chart{k}.xml" ContentType="application/vnd.'
                                'openxmlformats-officedocument.drawingml.chart+xml"/>'
                                for k in range(1, len(charts) + 1)) + "</Types>")
        rels = rels.replace("</Relationships>", "".join(
            f'<Relationship Id="rIdC{k}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            f'chart" Target="charts/chart{k}.xml"/>' for k in range(1, len(charts) + 1)) + "</Relationships>")
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("word/_rels/document.xml.rels", rels)
        z.writestr("word/styles.xml", _STYLES)
        z.writestr("word/settings.xml", _SETTINGS)
        z.writestr("word/footer1.xml", _FOOTER)
        with z.open("word/document.xml", "w") as out:
            pending: list[str] = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                                  f"<w:document {_W} {_R} {_WP}><w:body>"]
            size = 0
            for piece in body():
                pending.append(piece)
                size += len(piece)
                if size >= 1 << 20:
                    out.write("".join(pending).encode("utf-8"))
                    pending, size = [], 0
            pending.append(f"{sect}</w:body></w:document>")
            out.write("".join(pending).encode("utf-8"))
        z.writestr("docProps/core.xml", core)
        if charts:
            from . import charts as chartmod
            from . import xlsx
            for k, f in enumerate(charts, 1):
                cols, rows, _ = f.chart.table()
                z.writestr(f"word/charts/chart{k}.xml", chartmod.chart_xml(f.chart, "Sheet1", 2, external="rId1"))
                z.writestr(f"word/charts/_rels/chart{k}.xml.rels",
                           '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                           '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                           '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                           f'relationships/package" Target="../embeddings/Microsoft_Excel_Worksheet{k}.xlsx"/>'
                           "</Relationships>")
                z.writestr(f"word/embeddings/Microsoft_Excel_Worksheet{k}.xlsx",
                           xlsx.workbook([("Sheet1", [list(cols)] + [list(r) for r in rows])]))
    return buf.getvalue()


def build(title: str, meta: list[str] | None = None, columns: list[str] | None = None,
          rows: list[list[str]] | None = None, paragraphs: list[str] | None = None,
          appendix: list[str] | None = None, appendix_title: str = "Sources",
          after: list[str] | None = None) -> bytes:
    """A .docx of one table: the title, grey lines under it (meta), paragraphs, the table, paragraphs after it and
    an appendix of lines under its own heading."""
    blocks: list = [Para([(m, False)], "note") for m in meta or []]
    blocks += [pdfdoc._para_of(p) for p in paragraphs or []]
    if columns:
        blocks.append(Grid(list(columns), [[str(x) if x is not None else "" for x in r] for r in rows or []]))
    blocks += [pdfdoc._para_of(p) for p in after or []]
    if appendix:
        blocks.append(Para([(appendix_title, True)], "h", level=2))
        blocks += [Para([(x, False)]) for x in appendix]
    return render(title, blocks)
