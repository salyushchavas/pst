"""Make email HTML safe to show, and convert between HTML and plain text."""

from __future__ import annotations

import html
import re
import urllib.parse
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

# "background: #0a66c2" (the shorthand most email buttons use) is not an allowed property, so it was dropped
# while "color: #ffffff" stayed: white words on a white page. Its colour is kept as background-color; nothing
# else of it (url(), pictures, positions) ever is.
_BACKGROUND = re.compile(r"(?<![\w-])background\s*:\s*([^;]*)", re.I)
_CSS_COLOR = re.compile(r"#[0-9a-f]{3,8}(?![\w-])|\b(?:rgba?|hsla?)\([\w\s.,%/+-]*\)|"
                        r"(?<![\w#-])(?!(?:none|transparent|inherit|initial|"
                        r"unset|revert|important|repeat|no-repeat|repeat-x|repeat-y|space|round|scroll|fixed|"
                        r"local|center|top|bottom|left|right|auto|cover|contain|border-box|padding-box|content-box|"
                        r"url|var|calc|image|linear-gradient|radial-gradient)(?![\w-]))[a-z]{3,20}(?![\w(-])", re.I)
# A link holding only pictures whose source was removed (remote pictures are never loaded) shows an empty box:
# it gets the site it opens as its words. nh3 writes every attribute in double quotes.
_PICTURE_ONLY_LINK = re.compile(r'(<a\s[^>]*?\bhref="([^"]+)"[^>]*>)((?:\s|<img\b[^>]*>)*)(</a>)', re.I)
_IMG_TAG = re.compile(r"<img\b[^>]*>", re.I)


def _background_color(style: str) -> str:
    def one(m: re.Match) -> str:
        value = re.sub(r"url\s*\([^)]*\)?", " ", m.group(1), flags=re.I)
        color = _CSS_COLOR.search(value)
        return f"background-color:{color.group(0)}" if color else ""
    return _BACKGROUND.sub(one, style) if "background" in style.lower() else style


def _picture_link_words(cleaned: str) -> str:
    def one(m: re.Match) -> str:
        imgs = _IMG_TAG.findall(m.group(3))
        if not imgs or any(re.search(r'\ssrc="', t) or re.search(r'\salt="[^"]*\S', t) for t in imgs):
            return m.group(0)            # a picture shown, or its alt words shown in its place
        if all(re.search(r'\s(?:width|height)="\s*[0-2](?:px)?\s*"', t) for t in imgs):
            return m.group(0)            # a tracking pixel: nothing to show
        host = urllib.parse.urlsplit(html.unescape(m.group(2))).hostname or ""
        words = f"Link: {host}" if host else "Link"
        return m.group(1) + html.escape(words) + m.group(4)
    return _PICTURE_ONLY_LINK.sub(one, cleaned) if "<img" in cleaned else cleaned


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
            if low.startswith("//") and len(v) > 2:
                return "https:" + v      # a link with no scheme ("//host/file.pdf") opens over https
            return None
        if attr == "style":
            return _background_color(value)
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
    return _picture_link_words(cleaned), counter.remote_images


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


# ---------------------------------------------------------------------------------------------------------
# Links as text: where a link points, written after its words for the AI to read ("Download the file
# (https://…)"). Only http, https and mailto links: never javascript:, data:, file: or a tracking pixel.

LINK_CHARS = 300         # a longer address (a tracking link) is named by its site only: never cut part-way
MAX_LINKS = 40           # addresses written for one email; links after that keep their words only
_SAFELINKS = re.compile(r"^https?://[a-z0-9.-]*\.safelinks\.protection\.outlook\.com/", re.I)
_SAFELINKS_IN_TEXT = re.compile(r"https?://[a-z0-9.-]*\.safelinks\.protection\.outlook\.com/\?[^\s<>\"'()\[\]]+", re.I)
_HREF = re.compile(r"<a\b[^>]*?\shref\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'>]+))", re.I)
# a web address in text as the AI reads it: in brackets ("(https://…)", "<https://…>") or bare
_URL_SPAN = re.compile(r"[(<]?(?:https?://|mailto:)[^\s<>\"]+[)>]?", re.I)


def link_target(href: str | None) -> str | None:
    """The address a link opens, as it is read: http, https or mailto only ("//host/x" is https), an Outlook
    Safe Links wrapper unwrapped to the address it guards; None for any other link."""
    v = "".join(str(href or "").split())
    if v.startswith("//") and len(v) > 2:
        v = "https:" + v
    low = v.lower()
    if low.startswith("mailto:"):
        address = urllib.parse.unquote(v[7:].split("?", 1)[0]).strip()
        return f"mailto:{address}" if "@" in address else None
    if not low.startswith(("http://", "https://")) or len(v) <= len("https://"):
        return None
    for _ in range(2):                  # a wrapped link can be wrapped once more
        if not _SAFELINKS.match(v):
            break
        inner = urllib.parse.parse_qs(urllib.parse.urlsplit(v).query).get("url") or [""]
        if not inner[0].lower().startswith(("http://", "https://")):
            break
        v = "".join(inner[0].split())
    return v


def link_targets(raw_html: str) -> list[str]:
    """Every http, https and mailto link of an HTML body, as link_target reads it, once each in order (what an
    answer that quotes a link can be checked against)."""
    out: list[str] = []
    for m in _HREF.finditer(raw_html or ""):
        url = link_target(html.unescape(m.group(1) or m.group(2) or m.group(3) or ""))
        if url and url not in out:
            out.append(url)
    return out


def links_missing(raw_html: str, text: str) -> bool:
    """Whether a plain text body leaves out an address its HTML links to. Outlook writes "words<https://…>"
    in the plain text it keeps; a plain text made from the HTML (or written apart from it) has none."""
    if "href" not in (raw_html or "").lower():
        return False
    low = (text or "").casefold()
    for m in _HREF.finditer(raw_html):
        raw = "".join(html.unescape(m.group(1) or m.group(2) or m.group(3) or "").split())
        url = link_target(raw)
        if not url:
            continue
        if url.startswith("mailto:"):
            if url[7:].casefold() not in low:
                return True
        elif raw.casefold() not in low and url.casefold() not in low:
            return True
    return False


def unwrap_safelinks(text: str) -> str:
    """Outlook Safe Links addresses in a plain text as the addresses they guard (for reading only)."""
    if "safelinks" not in text.lower():
        return text
    return _SAFELINKS_IN_TEXT.sub(lambda m: link_target(m.group(0)) or m.group(0), text)


def link_shown(url: str) -> str:
    """How a link's address is written for reading: an email address without "mailto:", a long address by its
    site alone (a cut address is worse than none)."""
    if url.lower().startswith("mailto:"):
        return url[7:]
    if len(url) > LINK_CHARS:
        host = urllib.parse.urlsplit(url).hostname or ""
        return f"a link to {host}, too long to show" if host else ""
    return url


def _bare(s: str) -> str:
    s = re.sub(r"^(?:https?://|mailto:)", "", s.strip().casefold())
    return re.sub(r"^www\.", "", s).rstrip("/")


def _pixel(attrs: dict) -> bool:
    """A tracking pixel or a hidden picture: 0 to 2 pixels wide or high, or display:none."""
    def tiny(v) -> bool:
        m = re.match(r"\s*(\d+)", str(v or ""))
        return bool(m) and int(m.group(1)) <= 2
    style = re.sub(r"\s+", "", str(attrs.get("style") or "")).casefold()
    return tiny(attrs.get("width")) or tiny(attrs.get("height")) or "display:none" in style or \
        bool(re.search(r"(?:^|;)(?:width|height):[0-2](?:px)?(?:;|$)", style))


def cut_clear(text: str, n: int) -> int:
    """Where to cut text to keep at most n characters without cutting a web address part-way: at n, or before
    the address that n falls inside."""
    if len(text) <= n:
        return len(text)
    for m in _URL_SPAN.finditer(text, max(0, n - 4000)):
        if m.start() >= n:
            break
        if m.end() > n:
            return m.start()
    return n


class LinkNotes:
    """The links of one HTML text being read. A link's address is written after its words, the first time it
    is linked ("Download the file (https://…)"); a link whose words already give it ("www.contoso.com"), an
    empty link and one around a tracking pixel get nothing. A link that is only a picture is written as
    "[picture: its alt words] (address)". Used by html_to_text(links=True) and units' table reader."""

    def __init__(self) -> None:
        self.open: list | None = None      # [the text list it started in, where, address, picture words]
        self.seen: set[str] = set()
        self.targets: list[str] = []       # the addresses written, in order

    def start(self, attrs, sink: list[str]) -> None:
        self.end(sink)                     # a link left open ends where the next one starts
        url = link_target(dict(attrs).get("href"))
        self.open = [sink, len(sink), url, ""] if url else None

    def picture(self, attrs) -> None:
        if self.open is not None and not self.open[3]:
            a = dict(attrs)
            if not _pixel(a):
                alt = " ".join(str(a.get("alt") or a.get("title") or "").split())[:80]
                self.open[3] = f"[picture: {alt}]" if alt else "[picture]"

    def end(self, sink: list[str]) -> None:
        if self.open is None:
            return
        began, at, url, picture = self.open
        self.open = None
        words = " ".join("".join(began[at:]).split()) if began is sink else "?"
        if (not words and not picture) or url in self.seen or len(self.seen) >= MAX_LINKS:
            return
        if words and _bare(url) in _bare(words):
            return
        shown = link_shown(url)
        if not shown:
            return
        self.seen.add(url)
        self.targets.append(url)
        sink.append((f" {picture}" if not words else "") + f" ({shown})")


# The tags, comments and Outlook marks nearly every email is made of, written regularly
_START = re.compile(r"""<([a-zA-Z][a-zA-Z0-9:_-]*)((?:\s+[^\s"'=<>/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?)*)\s*(/?)>""")
_END = re.compile(r"</([a-zA-Z][a-zA-Z0-9:_-]*)\s*>")
_COMMENT = re.compile(r"<!--(?!-?>)(?:(?!--!?>).)*--!?>", re.S)
_MARK = re.compile(r"<!\[(?:end)?if[^\]<>]*\]>|<!doctype[^<>\[\]]*>", re.I)
_ATTR = re.compile(r"""([^\s"'=<>/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?""")
_OWN_RULES = frozenset({"textarea", "xmp", "iframe", "noembed", "noframes", "plaintext"})  # whose text is not HTML


class QuickParser(HTMLParser):
    """HTMLParser, three times as fast on the HTML emails are made of: a long thread took a fifth of a second to read, and
    one search shows 25 emails. What is written regularly is read here; at the first thing that is not, the standard
    parser takes over from that point, so the text is the same either way. Reads a whole document in one feed(), and
    gives a tag's attributes only for the tags in ATTRS."""

    ATTRS: tuple[str, ...] = ("a", "img")

    def feed(self, data: str) -> None:
        if self.rawdata or self.cdata_elem:
            super().feed(data)
            return
        i, n, find = 0, len(data), data.find
        start, end_tag, text = self.handle_starttag, self.handle_endtag, self.handle_data
        while i < n:
            j = find("<", i)
            if j < 0:
                break                       # the text after the last tag: the standard parser's own rules
            if j > i:
                piece = data[i:j]
                text(html.unescape(piece) if "&" in piece else piece)
                i = j
            nxt = data[i + 1:i + 2]
            if nxt == "/":
                m = _END.match(data, i)
                if m is None:
                    break
                end_tag(m.group(1).lower())
                i = m.end()
            elif nxt == "!":
                m = _MARK.match(data, i) or _COMMENT.match(data, i)
                if m is None:
                    break
                i = m.end()
            else:
                m = _START.match(data, i)
                if m is None:
                    break
                tag = m.group(1).lower()
                if tag in _OWN_RULES:
                    break
                attrs = []
                if tag in self.ATTRS:
                    for a in _ATTR.finditer(m.group(2)):
                        v = next((x for x in a.groups()[1:] if x is not None), None)
                        attrs.append((a.group(1).lower(), html.unescape(v) if v else v))
                if tag in ("script", "style", "title"):
                    # its text runs to its own end tag, whatever stands in it
                    close = re.compile(rf"</{tag}\s*>", re.I).search(data, m.end())
                    if close is None or m.group(3):
                        break
                    start(tag, attrs)
                    piece = data[m.end():close.start()]
                    if piece:
                        text(html.unescape(piece) if tag == "title" else piece)
                    end_tag(tag)
                    i = close.end()
                    continue
                start(tag, attrs)
                if m.group(3):
                    end_tag(tag)
                i = m.end()
        if i < n:
            super().feed(data[i:])


class _TextExtractor(QuickParser):
    _BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "pre", "hr"}
    _SKIP = {"script", "style", "head", "title", "noscript", "template"}

    def __init__(self, links: bool = False):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.links = LinkNotes() if links else None

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skip += 1
        elif tag == "a" and self.links is not None:
            if not self.skip:
                self.links.start(attrs, self.parts)
        elif tag == "img" and self.links is not None:
            if not self.skip:
                self.links.picture(attrs)
        elif tag in self._BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self.skip:
            self.skip -= 1
        elif tag == "a" and self.links is not None:
            self.links.end(self.parts)
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


_WS = re.compile(r"[ \t\r\f\v ]+")
_NL = re.compile(r"\n\s*\n+")


def html_to_text(raw_html: str, links: bool = False) -> str:
    """The words of an HTML body. links=True (reading for the AI): each link's address after its words."""
    p = _TextExtractor(links)
    try:
        p.feed(raw_html)
        p.close()
        if p.links is not None:
            p.links.end(p.parts)
    except Exception:
        return re.sub(r"<[^>]+>", " ", raw_html)
    text = "".join(p.parts)
    text = _WS.sub(" ", text)
    text = _NL.sub("\n\n", text)
    return "\n".join(line.strip() for line in text.splitlines()).strip()


def preview(text: str, limit: int = 180) -> str:
    one = " ".join(text.split())
    return one[:limit]
