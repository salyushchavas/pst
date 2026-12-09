"""Make email HTML safe to show, and convert between HTML and plain text."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

import nh3

_ALLOWED_TAGS = {
    "a", "abbr", "address", "b", "bdi", "bdo", "blockquote", "br", "caption", "center", "cite",
    "code", "col", "colgroup", "dd", "del", "dfn", "div", "dl", "dt", "em", "font", "h1", "h2",
    "h3", "h4", "h5", "h6", "hr", "i", "img", "ins", "kbd", "li", "mark", "ol", "p", "pre", "q",
    "s", "samp", "small", "span", "strike", "strong", "sub", "sup", "table", "tbody", "td",
    "tfoot", "th", "thead", "tr", "tt", "u", "ul", "var", "wbr",
}

_COMMON_ATTRS = {"style", "title", "align", "valign", "dir", "lang", "width", "height", "bgcolor"}
_ALLOWED_ATTRS = {
    "*": _COMMON_ATTRS,
    "a": {"href", "name"},
    "img": {"src", "alt", "border", "hspace", "vspace"},
    "font": {"color", "face", "size"},
    "table": {"border", "cellpadding", "cellspacing", "summary"},
    "td": {"colspan", "rowspan", "nowrap"},
    "th": {"colspan", "rowspan", "nowrap", "scope"},
    "col": {"span"},
    "colgroup": {"span"},
    "ol": {"start", "type"},
    "li": {"value"},
    "blockquote": {"cite"},
    "q": {"cite"},
}

# CSS properties kept in style="" attributes. Anything that can load a URL
# (background-image, list-style-image, content, behavior ...) is dropped.
_ALLOWED_CSS = {
    "color", "background-color", "font", "font-family", "font-size", "font-style", "font-weight",
    "font-variant", "text-align", "text-decoration", "text-indent", "text-transform",
    "line-height", "letter-spacing", "word-spacing", "white-space", "vertical-align",
    "margin", "margin-top", "margin-right", "margin-bottom", "margin-left",
    "padding", "padding-top", "padding-right", "padding-bottom", "padding-left",
    "border", "border-top", "border-right", "border-bottom", "border-left", "border-color",
    "border-style", "border-width", "border-collapse", "border-spacing", "border-radius",
    "width", "height", "max-width", "min-width", "max-height", "min-height",
    "display", "direction", "list-style-type", "table-layout", "float", "clear",
}

_REMOTE = re.compile(r"^\s*(https?:)?//", re.I)


class _Counter:
    def __init__(self):
        self.remote_images = 0


def sanitize(raw_html: str) -> tuple[str, int]:
    """Return (safe HTML, number of remote images removed).

    Scripts, forms, iframes, event handlers and style blocks are removed.
    Remote images are removed so opening an old email cannot contact anyone.
    cid: image references are kept so they can be replaced with the real
    attachment when the email is shown.
    """
    counter = _Counter()

    def attribute_filter(tag: str, attr: str, value: str):
        if tag == "img" and attr == "src":
            v = value.strip()
            if v.lower().startswith("cid:"):
                return v
            if _REMOTE.match(v):
                counter.remote_images += 1
                return None
            return None  # data:, file:, relative paths: drop
        if attr == "href":
            v = value.strip()
            low = v.lower()
            if low.startswith(("http://", "https://", "mailto:", "#")):
                return v
            return None
        return value

    cleaned = nh3.clean(
        raw_html,
        tags=_ALLOWED_TAGS,
        clean_content_tags={"script", "style", "title", "head", "noscript", "template", "xml", "object", "embed", "iframe", "svg", "math"},
        attributes=_ALLOWED_ATTRS,
        attribute_filter=attribute_filter,
        url_schemes={"http", "https", "mailto", "cid"},
        filter_style_properties=_ALLOWED_CSS,
        link_rel="noopener noreferrer nofollow",
        strip_comments=True,
    )
    return cleaned, counter.remote_images


_URL = re.compile(r"(https?://[^\s<>\"']+)", re.I)


def text_to_html(text: str) -> str:
    """Plain text email body -> simple safe HTML with clickable links."""
    out = []
    pos = 0
    for m in _URL.finditer(text):
        out.append(html.escape(text[pos:m.start()]))
        url = m.group(1).rstrip(".,;:!?)]")
        trail = m.group(1)[len(url):]
        out.append(f'<a href="{html.escape(url, quote=True)}" rel="noopener noreferrer nofollow">{html.escape(url)}</a>')
        out.append(html.escape(trail))
        pos = m.end()
    out.append(html.escape(text[pos:]))
    return '<div class="pstv-plain">' + "".join(out) + "</div>"


class _TextExtractor(HTMLParser):
    _BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "pre", "hr"}
    _SKIP = {"script", "style", "head", "title", "noscript", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self.skip:
            self.skip -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


_WS = re.compile(r"[ \t\r\f\v ]+")
_NL = re.compile(r"\n\s*\n+")


def html_to_text(raw_html: str) -> str:
    p = _TextExtractor()
    try:
        p.feed(raw_html)
        p.close()
    except Exception:
        return re.sub(r"<[^>]+>", " ", raw_html)
    text = "".join(p.parts)
    text = _WS.sub(" ", text)
    text = _NL.sub("\n\n", text)
    return "\n".join(line.strip() for line in text.splitlines()).strip()


def preview(text: str, limit: int = 180) -> str:
    one = " ".join(text.split())
    return one[:limit]
