"""Small text helpers shared by the index, the search funnel, the checks and the answer table.

Everything here is pure Python with no state: the same input always gives the same output, and nothing
is logged or stored."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta, timezone

# ---------------------------------------------------------------------------------------------------------
# Cleaning and normalising

_SURROGATES = re.compile("[\ud800-\udfff]")
_CONTROLS = re.compile("[\x00-\x08\x0e-\x1f]")
_SOFT_BREAKS = re.compile("[\x0b\x0c]")
_PUNCT_EDGE = "".join(chr(c) for c in range(128) if chr(c) in "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_NON_ALNUM = re.compile(r"[\W_]+")


def clean_text(s: str) -> str:
    """NFC text without lone surrogates, NUL or other control characters (tab and new line are kept)."""
    if not s:
        return ""
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = _SURROGATES.sub("", s)
    # A form feed or vertical tab usually separates words or pages, so it becomes a space, not nothing.
    s = _SOFT_BREAKS.sub(" ", s)
    s = _CONTROLS.sub("", s)
    return unicodedata.normalize("NFC", s)


def _strip_accents(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


_MARKS = re.compile("[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f]+")
# letters with a stroke or two letters in one, which no accent rule takes apart
_ONE_LETTER = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "ð": "d", "ħ": "h", "ŧ": "t", "ı": "i", "æ": "ae", "œ": "oe", "þ": "th"})


def unaccented(s: str) -> str:
    """The text without accents, its capitals kept."""
    return s if s.isascii() else _MARKS.sub("", unicodedata.normalize("NFKD", s))


def fold(s: str) -> str:
    """The text without case and accents, its spaces and signs kept, so that two spellings of a name compare as one ("José Álvarez",
    "JOSE ALVAREZ"). Quick, as it is run over every row of a mailbox that holds an accent."""
    s = s.casefold()
    if s.isascii():
        return s
    s = unaccented(s).translate(_ONE_LETTER)
    if not s.isascii() and max(s) >= "\u0590":            # scripts with marks of their own
        s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return s


def _strip_edge_punct(s: str) -> str:
    if s.isascii():
        return s.strip(_PUNCT_EDGE + " ")
    start, end = 0, len(s)
    while start < end and (unicodedata.category(s[start]).startswith(("P", "S")) or s[start].isspace()):
        start += 1
    while end > start and (unicodedata.category(s[end - 1]).startswith(("P", "S")) or s[end - 1].isspace()):
        end -= 1
    return s[start:end]


def norm(s: str) -> str:
    """Casefolded, accents removed, whitespace collapsed to single spaces, punctuation trimmed at both ends."""
    if not s:
        return ""
    if s.isascii():
        return _strip_edge_punct(" ".join(s.lower().split()))
    s = _strip_accents(s.casefold())
    return _strip_edge_punct(" ".join(s.split()))


def loose(s: str) -> str:
    """norm() with every character that is not a letter or digit removed (used to compare values)."""
    return _NON_ALNUM.sub("", norm(s))


# ---------------------------------------------------------------------------------------------------------
# Names

_NAME_DROP = re.compile(r"[.,]")


def name_tokens(name: str) -> list[str]:
    """The words of a person's name, lowercased and without accents, in order. Single-letter initials are
    dropped when at least two longer words remain ("Ravi K. Kumar" -> ["ravi", "kumar"])."""
    if not name:
        return []
    text = _strip_accents(_NAME_DROP.sub(" ", name).casefold())
    tokens = [_strip_edge_punct(t) for t in text.split()]
    tokens = [t for t in tokens if t]
    if not any(sum(ch.isalpha() for ch in t) >= 2 for t in tokens):
        return []
    longer = [t for t in tokens if len(t) >= 2]
    return longer if len(longer) >= 2 else tokens


def name_key(name: str) -> str:
    """A key that is the same for "Ravi Kumar", "KUMAR, RAVI" and "Ravi K. Kumar" (ePADD's rule)."""
    return " ".join(sorted(name_tokens(name)))


def title_case_caps(line: str) -> str:
    """"RAVI KUMAR" -> "Ravi Kumar". A line that has any lowercase letter is returned unchanged."""
    letters = [ch for ch in line if ch.isalpha()]
    if not letters or any(ch.islower() for ch in letters):
        return line
    out = line.title()
    return re.sub(r"(?<=\w)'S\b", "'s", out)


# ---------------------------------------------------------------------------------------------------------
# Email addresses and phone numbers

EMAIL_RE = re.compile(r"(?<![\w.%+'-])[A-Za-z0-9][A-Za-z0-9._%+'-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*\.[A-Za-z]{2,24}(?![\w-])")
# One run of 10-15 digits, or groups of 2-5 digits joined by one space, dot or dash; optionally a +country
# code and an area code in brackets. The digit count (10-15) is checked afterwards, so dates (8 digits) and zip+4 (9) never pass.
PHONE_RE = re.compile(r"(?<![\w+/.-])(?:\+\s?\d{1,3}[\s.-]?)?(?:\(\d{2,5}\)[\s.-]?)?(?:\d{10,15}|\d{2,5}(?:[ .-]\d{2,5}){0,4})"
                      r"(?![\w/]|[.-]\d)")


def emails_in(s: str) -> list[str]:
    """Email addresses in the text, lowercased, each once, in order of appearance."""
    out: list[str] = []
    seen: set[str] = set()
    for m in EMAIL_RE.finditer(s or ""):
        e = m.group(0).lower().strip(".'")
        if e not in seen:
            seen.add(e)
            out.append(e)
    return out


def norm_phone(s: str) -> str | None:
    """"(214) 555-0142" -> "+12145550142". 10 digits get +1; 11 digits starting with 1 get +; a number
    written with + keeps its own country code. None unless there are 10 to 15 digits."""
    if not s:
        return None
    digits = "".join(ch for ch in s if ch.isdigit())
    if not 10 <= len(digits) <= 15:
        return None
    if s.lstrip().startswith("+"):
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    return "+" + digits


def phone_shown(s: str) -> str:
    """A phone as people write it: a US number "+12145550142" -> "(214) 555-0142"; any other is kept."""
    p = norm_phone(s or "")
    if p and len(p) == 12 and p.startswith("+1"):
        return f"({p[2:5]}) {p[5:8]}-{p[8:]}"
    return (s or "").strip()


def phones_in(s: str) -> list[str]:
    """Phone numbers in the text, normalised by norm_phone(), each once, in order of appearance."""
    out: list[str] = []
    seen: set[str] = set()
    for m in PHONE_RE.finditer(s or ""):
        p = norm_phone(m.group(0))
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


# ---------------------------------------------------------------------------------------------------------
# Quoted replies, disclaimers and signatures

_LINE_START = r"(?:^|\n)[ \t>*]*"
_ORIGINAL = re.compile(_LINE_START + r"-{2,}\s*Original Message\s*-{2,}", re.I)
_FORWARD = re.compile(_LINE_START + r"(?:-{3,}\s*Forwarded message\s*-{3,}|Begin forwarded message:)", re.I)
_ON_WROTE = re.compile(_LINE_START + r"On\s[^\n]{4,200}(?:\n[^\n]{0,200})?\swrote:[ \t]*(?:\n|$)", re.I)
_UNDERSCORE_FROM = re.compile(_LINE_START + r"_{10,}[ \t]*\n(?:[ \t]*\n)?[ \t*]*From:", re.I)
_HEADER_LABEL = re.compile(r"^[ \t>*]*(From|Sent|Date|To|Cc|Subject)[ \t*]*:", re.I)
_QUOTE_LINE = re.compile(r"^[ \t]*>")


def _outlook_header_start(lines: list[str], offsets: list[int]) -> int | None:
    """Offset of the first "From:" line followed within 6 lines by Sent/Date/To/Subject labels."""
    for i, line in enumerate(lines):
        m = _HEADER_LABEL.match(line)
        if not m or m.group(1).lower() != "from":
            continue
        labels = {"from"}
        for nxt in lines[i + 1:i + 6]:
            m2 = _HEADER_LABEL.match(nxt)
            if m2:
                labels.add(m2.group(1).lower())
        if len(labels & {"from", "sent", "date", "to", "subject"}) >= 2:
            return offsets[i]
    return None


# The words mail programs write over a quoted email in other languages than English, case and accents folded: whom it is from, when it was
# sent, to whom, about what; and "wrote".
_HEAD_WORDS = {role: frozenset(words.split("|")) for role, words in {
    "from": "von|de|da|van|fra|fran|od|от|ot|lahettaja|felado|kimden|gonderen|expediteur|remitente|mittente|afzender|absender|发件人|寄件者|差出人|보낸 사람",
    "sent": "gesendet|datum|envoye|envoye le|date|enviado|enviado el|enviada|enviada em|enviado em|fecha|data|inviato|verzonden|sendt|skickat|"
            "wyslano|odeslano|отправлено|дата|lahetetty|paivays|elkuldve|gonderildi|tarih|发送时间|日期|送信日時|보낸 날짜",
    "to": "an|a|para|til|till|aan|do|кому|vastaanottaja|cimzett|kime|komu|destinataire|pour|收件人|宛先|받는 사람",
    "cc": "cc|kopie|copie|copia|kopia|kopi|dw|копия|抄送",
    "subject": "betreff|objet|sujet|asunto|assunto|oggetto|onderwerp|emne|amne|temat|тема|aihe|targy|konu|predmet|主题|主旨|件名|제목"}.items()}
_HEAD_WORDS = {role: frozenset(fold(w) for w in words) for role, words in _HEAD_WORDS.items()}
_HEAD_LINE = re.compile(r"^[ \t>*]*([^\W\d_][^\d:：<>@|]{0,24}?)[ \t\u00a0*]*[:：][ \t\u00a0*]*(.*)$")
_WROTE = re.compile(r"(?<!\w)(?:schrieb|a ecrit|escribio|ha scritto|schreef|escreveu|napisal|napisala|napisal\(a\)|skrev|kirjoitti|irta|yazdi|sa skrev|"
                    r"wrote|написал|написала|пишет|geschreven)(?!\w)")
_TIME_OF_DAY = re.compile(r"(?<!\d)\d{1,2}[:.h]\d{2}(?!\d)")
_A_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
_RULE = re.compile(r"[ \t>*]*(?:_{5,}|-{3,}[^\n]{0,60}-{3,}|-{5,})[ \t*]*")


def _head_role(line: str) -> tuple[str, str]:
    """(what a "Label: value" line of a quoted email's heading says: from, sent, to, cc or subject; its value), ("", "") for another line."""
    m = _HEAD_LINE.match(line)
    said = " ".join(fold(m.group(1)).split()) if m else ""
    return next(((role, m.group(2)) for role, words in _HEAD_WORDS.items() if said in words), ("", "")) if said else ("", "")


def _foreign_heads(lines: list[str]) -> list[tuple[int, int]]:
    """(first line, the line that says when) of each heading a mail program wrote over a quoted email in another language than English:
    "Von:", "Gesendet:", "An:", "Betreff:" under each other, or one line with a date, "schrieb" or an address, and a colon at its end.
    A block of labels must name three of the four and hold a subject or the sender's address: "Von: Berlin", "An: Hamburg" is a journey."""
    out = []
    taken = -1
    for i, line in enumerate(lines):
        if i <= taken:
            continue
        role, value = _head_role(line) if ":" in line or "：" in line else ("", "")
        if role in ("from", "sent", "subject") and value.strip():
            got, when, last = {role: value}, i if role == "sent" else -1, i
            for j in range(i + 1, min(i + 8, len(lines))):
                r, v = _head_role(lines[j])
                if r and r not in got:
                    got[r] = v
                    when, last = j if r == "sent" else when, j
                elif not lines[j].strip() or len(got) < 2 or _HEAD_LINE.match(lines[j]):
                    break                               # a long list of names runs on to the next line; another label ends the heading
            if "from" in got and len({"sent", "to", "subject"} & set(got)) >= 2 and ("subject" in got or EMAIL_RE.search(got["from"])) and (
                    "sent" not in got or re.search(r"\d", got["sent"])):
                out.append((i, when))
                taken = last
                continue
        end = line.rstrip(" \t\u00a0*")
        if not end.endswith((":", "：")) or len(end) < 8:
            continue
        for back in range(3):                           # the line may be broken in two or three
            first = i - back
            if first <= taken or back and not lines[first].strip():
                break
            said = fold(" ".join(x.strip(" \t>*") for x in lines[first:i + 1]))
            if len(said) > 400:
                break
            wrote = _WROTE.search(said)
            if _A_YEAR.search(said) and _TIME_OF_DAY.search(said) and (re.search(r"<[^<>\s]+@[^<>\s]+>\S*\s*[:：]$", said) or wrote and (
                    EMAIL_RE.search(said) or len(said[wrote.end():].split()) <= 5)):
                out.append((first, first))
                taken = i
                break
    return out


def _quote_run_start(lines: list[str], offsets: list[int]) -> int | None:
    run = 0
    for i, line in enumerate(lines):
        if _QUOTE_LINE.match(line):
            run += 1
            if run == 3:
                return offsets[i - 2]
        elif line.strip():
            run = 0
    return None


def split_quoted(text: str) -> tuple[str, str]:
    """(own_text, quoted_text): the text is cut at the first reply or forward marker at the start of a line
    (Outlook "-----Original Message-----" or From/Sent header block, Gmail "On ... wrote:", an underscore rule
    followed by From:, three or more "> " lines, or a forwarded-message marker), in other languages too (_foreign_heads)."""
    if not text:
        return "", ""
    cuts: list[int] = []
    for pat in (_ORIGINAL, _FORWARD, _ON_WROTE, _UNDERSCORE_FROM):
        m = pat.search(text)
        if m:
            # the match may begin with the new line that ends the previous line
            cuts.append(m.start() + (1 if text[m.start():m.start() + 1] == "\n" else 0))
    lines = text.split("\n")
    offsets: list[int] = []
    pos = 0
    for line in lines:
        offsets.append(pos)
        pos += len(line) + 1
    for found in (_outlook_header_start(lines, offsets), _quote_run_start(lines, offsets)):
        if found is not None:
            cuts.append(found)
    heads = _foreign_heads(lines)
    if heads:
        first = heads[0][0]
        above = next((k for k in range(first - 1, max(-1, first - 3), -1) if lines[k].strip()), None)
        cuts.append(offsets[above if above is not None and _RULE.fullmatch(lines[above]) else first])     # the rule over it goes with it
    if not cuts:
        return text.rstrip(), ""
    cut = min(cuts)
    return text[:cut].rstrip(), text[cut:].strip()


_WRITTEN = re.compile(r"^[ \t>*]*(?:(?:Sent|Date)[ \t*]*:|On\b(?=[^\n]{4,200}(?:\n[^\n]{0,200})?\swrote:))[^\n]*", re.I | re.M)
_MONTH_NO = {m: k for k, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
# the months in other languages by how they begin, the longer beginnings first ("juin", "juil", "jui")
_MONTHS_ELSEWHERE = sorted(((m, k) for k, said in enumerate((
    "janu janv jan ene gen sty янв oca", "febr fevr fev feb lut фев sub", "marz mars maart marzo marc mar maa mrt мар", "avr apr abr kwi апр nis",
    "mai mag may maj mei мая май", "juin juni jun giu cze июн haz", "juil juli jul lug lip июл tem", "aout aug ago sie авг", "sept sep set wrz сен eyl",
    "okt oct ott out paz окт eki", "nov lis ноя kas", "dez dec dic des gru дек ara"), 1) for m in said.split()), key=lambda x: -len(x[0]))
_DAY_ELSEWHERE = re.compile(r"(?<!\d)(\d{1,2})(?:\.|er|º|°)?\s+(?:de\s+)?([^\W\d_]{3,12})\.?\s+(?:de\s+)?((?:19|20)\d\d)(?!\d)")
_DAY_IN_WORDS = re.compile(r"\b(?:(\d{1,2})(?:st|nd|rd|th)?[ \-./]+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?[ \-./]*"
                           r"(?:(\d{1,2})(?:st|nd|rd|th)?\b)?,?[ \-./]*(\d{4})\b", re.I)


def _day_elsewhere(line: str) -> str:
    """The day in a heading written in another language: "Montag, 6. Mai 2024", "6 de mayo de 2024", "06.05.2024" (with dots the day
    stands first)."""
    said = fold(line)
    for m in _DAY_ELSEWHERE.finditer(said):
        month = next((k for w, k in _MONTHS_ELSEWHERE if m.group(2).startswith(w)), 0)
        if month and 1 <= int(m.group(1)) <= 31:
            return f"{m.group(3)}-{month:02d}-{int(m.group(1)):02d}"
    m = re.search(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.((?:19|20)\d\d)(?!\d)", said)
    return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}" if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(1)) <= 31 else ""


def quoted_day(quoted: str, pos: int) -> str:
    """The day ("2025-10-28") the older email was sent that holds place `pos` of a thread's quoted text, by the nearest "Sent:",
    "Date:" or "On ... wrote:" line above it; "" when none stands there or its date is written in figures only (03/04/2025 reads two ways)."""
    line, at = "", -1
    for m in _WRITTEN.finditer(quoted[:pos + 1]):
        line, at = m.group(0), m.start()
    lines = quoted[:pos + 1].split("\n")
    for _first, when in reversed(_foreign_heads(lines)):
        if when >= 0:
            if sum(len(x) + 1 for x in lines[:when]) > at and (day := _day_elsewhere(" ".join(lines[when:when + 2]))):
                return day
            break
    if m := re.search(r"\b(\d{4})-(\d\d)-(\d\d)\b", line):
        return m.group(0)
    m = _DAY_IN_WORDS.search(line)
    day = int((m.group(1) or m.group(3) or 0)) if m else 0
    return f"{m.group(4)}-{_MONTH_NO[m.group(2)[:3].lower()]:02d}-{day:02d}" if 1 <= day <= 31 else ""


_BOILERPLATE = [re.compile(p, re.I) for p in (
    r"confidentiality (?:notice|statement|note)",
    r"\bdisclaimer\s*:",
    r"this (?:e-?mail|message|communication|transmission)(?: and any (?:files|attachments)[^.]{0,60})?"
    r"[^.]{0,80}\b(?:is|are|may be|contains?) (?:strictly )?(?:confidential|privileged|intended (?:solely|only))",
    r"the information (?:contained )?in this (?:e-?mail|message|communication)",
    r"if you (?:are not|have received this)[^.]{0,60}\b(?:intended recipient|in error)",
    r"\b(?:is|are) an equal (?:employment )?opportunity employer",
    r"\bequal opportunity employer\b",
    r"\beoe\b",
    r"\bbills? ?s?\.? ?1618\b",
    r"this (?:is )?not (?:an |a )?unsolicited (?:e-?mail|mail|message)",
    r"(?:to |if you (?:wish|want|would like) to )(?:be )?remove(?:d)? (?:yourself |your (?:e-?mail|name) )?from "
    r"(?:our|this|the) (?:mailing |distribution |e-?mail )?list",
    r"\bunsubscribe\b",
    r"please consider the environment before printing",
    r"we respect your (?:online )?privacy",
)]
_SENTENCE_START = re.compile(r"(?:[.!?]\s+|\n)")


def strip_boilerplate(text: str) -> str:
    """The text without confidentiality disclaimers, equal-opportunity footers and mailing-list notices.
    Each paragraph is cut from the start of the sentence that holds such a phrase to its end."""
    if not text:
        return ""
    out: list[str] = []
    for para in re.split(r"\n[ \t]*\n", text):
        first = None
        for pat in _BOILERPLATE:
            m = pat.search(para)
            if m and (first is None or m.start() < first):
                first = m.start()
        if first is None:
            out.append(para)
            continue
        start = 0
        for m in _SENTENCE_START.finditer(para, 0, first):
            start = m.end()
        kept = para[:start].rstrip()
        if kept:
            out.append(kept)
    return "\n\n".join(out).strip()


_SIGN_OFF = re.compile(
    r"^[ \t>*_-]*(?:(?:many |warm(?:est)? |kind(?:est)? |best |with )?(?:thanks|thank you|thanx|thx|regards|rgds|"
    r"cheers|sincerely|best|respectfully|cordially|br)(?:\s*(?:&|and|,)\s*(?:warm |best |kind )?regards)?|"
    r"(?:yours )?(?:truly|faithfully)|--)[ \t!,.]*$", re.I)
_SIG_DELIM = re.compile(r"^-- ?$")
_SIG_HINT = re.compile(r"@|\d{3}[\s.)-]*\d{3}[\s.-]*\d{4}|\b(?:inc|llc|ltd|corp|solutions|technologies|staffing|"
                       r"systems|consulting|phone|mobile|cell|direct|office|fax|tel|www)\b", re.I)
SIGNATURE_MAX_LINES = 12


def signature_lines(own_text: str) -> list[str]:
    """The email's signature: the non-empty lines after the last sign-off ("Thanks", "Regards", "--"),
    at most 12. With no sign-off, a short closing block of contact lines (an email, a phone or a company
    word) counts as the signature."""
    if not own_text:
        return []
    lines = own_text.rstrip().split("\n")
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i].strip()
        if _SIGN_OFF.match(line) or _SIG_DELIM.match(lines[i]):
            after = [ln.strip() for ln in lines[i + 1:] if ln.strip()]
            if len(after) <= 25:
                return after[:SIGNATURE_MAX_LINES]
            break
    block: list[str] = []
    for line in reversed(lines):
        s = line.strip()
        if not s:
            break
        if len(s) > 100:
            return []
        block.append(s)
        if len(block) > SIGNATURE_MAX_LINES:
            return []
    block.reverse()
    if len(block) >= 2 and any(_SIG_HINT.search(s) for s in block) and len(block) < len([ln for ln in lines if ln.strip()]):
        return block
    return []


# ---------------------------------------------------------------------------------------------------------
# Subjects

GENERIC_SUBJECT_WORDS: frozenset[str] = frozenset({
    "hi", "hello", "hey", "dear", "resume", "resumes", "cv", "cvs", "update", "updates", "updated", "follow",
    "up", "followup", "follow-up", "re", "fw", "fwd", "urgent", "requirement", "requirements", "req", "profile",
    "profiles", "candidate", "candidates", "position", "positions", "opening", "openings", "job", "jobs", "role",
    "roles", "immediate", "need", "needed", "hot", "hotlist", "available", "consultant", "consultants", "query",
    "question", "questions", "info", "information", "details", "request", "reminder", "important", "thanks",
    "thank", "you", "please", "check", "document", "documents", "attached", "attachment", "attachments", "fyi",
    "the", "a", "an", "for", "of", "to", "and", "from", "with", "on", "in", "new", "regarding", "reg", "my",
    "your", "our", "this", "that", "re:", "no", "subject", "call", "meeting", "status", "quick", "asap",
    "submission", "submissions", "interview", "today", "tomorrow", "following", "response", "reply",
})
_SUBJECT_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|sv|wg|tr|vs|antw|rif)\s*(?:\[\d+\]|\(\d+\))?\s*:|"
                             r"\[ext(?:ernal)?\]|\(ext(?:ernal)?\)|ext(?:ernal)?\s*:|\*ext(?:ernal)?\*)\s*", re.I)


def strip_subject_prefixes(s: str) -> str:
    """The subject without RE:/FW:/[EXT] prefixes, keeping its case."""
    s = (s or "").strip()
    while True:
        cut = _SUBJECT_PREFIX.sub("", s, count=1)
        if cut == s:
            return s
        s = cut


def norm_subject(s: str) -> str:
    """The subject without RE:/FW:/FWD:/AW:/SV:/[EXT] prefixes, normalised by norm()."""
    return norm(strip_subject_prefixes(s))


# ---------------------------------------------------------------------------------------------------------
# Dates

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4, "may": 5,
    "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MON = r"(?P<{0}>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|" \
       r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_ORD = r"(?:st|nd|rd|th)?"
_DATE_RE = re.compile(
    r"(?<![\w/.-])(?:"
    r"(?P<iy>\d{4})[-/.](?P<im>\d{1,2})[-/.](?P<id>\d{1,2})"                                   # 2024-03-11
    r"|" + _MON.format("m1") + r"[ -](?P<d1>\d{1,2})" + _ORD + r"(?:(?:,\s*|[ -])(?P<y1>\d{4}))?"  # Mar 11 2024
    r"|(?P<d2>\d{1,2})" + _ORD + r"(?:[ -]|\s+of\s+)" + _MON.format("m2") + r"(?:(?:,\s*|[ -])(?P<y2>\d{4}|\d{2}(?!\d)))?"
    r"|(?P<na>\d{1,2})(?P<sep>[/.-])(?P<nb>\d{1,2})(?P=sep)(?P<ny>\d{4}|\d{2})"                 # 03/11/2024
    r"|(?P<sa>\d{1,2})/(?P<sb>\d{1,2})"                                                        # 3/11
    r")(?![\w/]|[.-]\d)", re.I)


MAX_TZ_MIN = 14 * 60


def tz_minutes(value) -> int:
    """A time zone as minutes east of UTC (what a browser gives as -getTimezoneOffset()), clamped to ±14 h."""
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(-MAX_TZ_MIN, min(MAX_TZ_MIN, n))


def email_date(iso: str | None, tz_min: int = 0) -> date:
    """The day of an items.date value ("2024-03-02T09:14:00Z") in the time zone `tz_min` minutes east of UTC (the
    user's, so an email sent at 22:30 on Mar 31 in New York is Mar 31, not the UTC Apr 1). An item with no usable
    date gives 1970-01-01."""
    s = (iso or "").strip()
    try:
        day = date.fromisoformat(s[:10])
    except ValueError:
        return date(1970, 1, 1)
    tz_min = tz_minutes(tz_min)
    if not tz_min or len(s) < 16 or s[10] not in "T ":
        return day
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return day
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone(timedelta(minutes=tz_min))).date()


def email_day(iso: str | None, tz_min: int = 0) -> str:
    """email_date as "YYYY-MM-DD", or "" when the value holds no date."""
    try:
        date.fromisoformat((iso or "").strip()[:10])
    except ValueError:
        return ""
    return email_date(iso, tz_min).isoformat()


def _full_year(y: int) -> int:
    if y >= 100:
        return y
    return 2000 + y if y < 70 else 1900 + y


def _nearest(month: int, day: int, ref: date) -> date | None:
    best: date | None = None
    for year in (ref.year - 1, ref.year, ref.year + 1):
        if not 1 <= year <= 9999:
            continue
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if best is None or abs((d - ref).days) < abs((best - ref).days):
            best = d
    if best is not None and abs((best - ref).days) <= 200:
        return best
    return None


def _make(year: int | None, month: int, day: int, ref: date) -> date | None:
    if year is None:
        return _nearest(month, day, ref)
    try:
        return date(_full_year(year), month, day)
    except ValueError:
        return None


def _date_of(m: re.Match, ref: date) -> date | None:
    g = m.groupdict()
    if g["iy"]:
        return _make(int(g["iy"]), int(g["im"]), int(g["id"]), ref)
    if g["m1"]:
        if g["m1"] == "may" and m.group(0)[0].islower():
            return None   # "may 2 candidates": the verb, not the month
        return _make(int(g["y1"]) if g["y1"] else None, _MONTHS[g["m1"].lower().rstrip(".")], int(g["d1"]), ref)
    if g["m2"]:
        if g["m2"] == "may":
            return None
        return _make(int(g["y2"]) if g["y2"] else None, _MONTHS[g["m2"].lower().rstrip(".")], int(g["d2"]), ref)
    if g["na"]:
        a, b, y = int(g["na"]), int(g["nb"]), int(g["ny"])
        if a > 12 and b <= 12:      # 25/12/2024: day first
            a, b = b, a
        return _make(y, a, b, ref)
    if g["sa"]:
        # no year: US month/day only ("24/7" is not a date)
        return _make(None, int(g["sa"]), int(g["sb"]), ref)
    return None


# A bare "10/15" followed on the same line by a time or a length ("at 10/15 AM", "11/30 PST", "1/2 hour") is a time
# or a fraction, not a date, unless a weekday stands right before it ("Mon 3/11 AM"). "HR" in capitals is a word.
_TIME_MARK = re.compile(r"[ \t]*(?:[ap]\.?m\b\.?|o'?clock\b|(?-i:hrs?)\b|hours?\b|mins?\b|minutes?\b|days?\b|"
                        r"[ecmp][sd]t\b|ist\b)", re.I)
_WEEKDAY_BEFORE = re.compile(r"(?i)\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?[ \t]+$")


def _is_time(s: str, m: re.Match) -> bool:
    return m.group("sa") is not None and _TIME_MARK.match(s, m.end()) is not None and \
        not _WEEKDAY_BEFORE.search(s[max(0, m.start() - 12):m.start()])


def dates_in(s: str, ref: date) -> list[tuple[int, int, date]]:
    """Every date written in the text: (start, end, value). A date without a year is the one nearest to `ref`
    (the date of the email the text belongs to), within 200 days. A time written like a date is skipped."""
    return _dates(s, ref, times=False)


def all_dates_in(s: str, ref: date) -> list[tuple[int, int, date]]:
    """dates_in, plus times written like dates ("2/20 PM"): for checks that a text holds only one date, where
    anything that could be read as another date must count."""
    return _dates(s, ref, times=True)


def _dates(s: str, ref: date, *, times: bool) -> list[tuple[int, int, date]]:
    out: list[tuple[int, int, date]] = []
    s = s or ""
    for m in _DATE_RE.finditer(s):
        if not times and _is_time(s, m):
            continue
        d = _date_of(m, ref)
        if d is not None:
            out.append((m.start(), m.end(), d))
    return out


def parse_date(s: str, ref: date) -> date | None:
    """The first date written in `s` ("2024-03-11", "03/11/2024", "3/11/24", "Mar 11 2024", "11 March 2024",
    "March 11th", "Monday 3/11", "11-Mar"). `ref` MUST be the date of the email the text comes from."""
    found = dates_in(s, ref)
    return found[0][2] if found else None


# ---------------------------------------------------------------------------------------------------------
# Money

_UNIT = r"(?:\s*(?:/|per|an|a)\s*(?:hr|hour|h|day|week|wk|month|mo|annum|year|yr)\b|\s*(?:p\.?h\.?|ph|hourly|annually|" \
        r"per annum|pa)\b)"
_MONEY_RE = re.compile(
    r"(?<![\w$])(?:"
    r"(?:US\$|USD\s?|\$)\s?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:\s?[kK]\b)?" + _UNIT + r"?"
    r"|(?:US\$|USD\s?|\$)\s?\d+(?:\.\d+)?(?:\s?[kK]\b)?" + _UNIT + r"?"
    r"|\d+(?:\.\d+)?\s?[kK]?\s?(?:\$|USD|usd)\s?" + _UNIT + r"?"
    r"|\d+(?:\.\d+)?\s?[kK]?" + _UNIT +
    r")", re.I)
_AMOUNT = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")


def money_in(s: str) -> list[tuple[int, int, str]]:
    """Pay or bill rates written in the text: (start, end, text as written), e.g. "$65/hr", "65 per hour",
    "$120k", "85 $/hr"."""
    out: list[tuple[int, int, str]] = []
    for m in _MONEY_RE.finditer(s or ""):
        text = m.group(0).rstrip()
        if not any(ch.isdigit() for ch in text):
            continue
        out.append((m.start(), m.start() + len(text), text))
    return out


def money_parts(s: str) -> tuple[float, str] | None:
    """(amount, unit) of a written rate: "$65/hr" -> (65.0, "hour"), "$120k" -> (120000.0, ""),
    "120K per annum" -> (120000.0, "year"). None when there is no number."""
    if not s:
        return None
    m = _AMOUNT.search(s)
    if not m:
        return None
    amount = float(m.group(0).replace(",", ""))
    rest = s[m.end():].lower()
    if re.match(r"\s?k\b", rest):
        amount *= 1000
    low = s.lower()
    unit = ""
    if re.search(r"\b(?:hr|hour|hourly|h|ph|p\.h)\b", low):
        unit = "hour"
    elif re.search(r"\b(?:annum|year|yr|annually|pa)\b", low):
        unit = "year"
    elif re.search(r"\bday\b", low):
        unit = "day"
    elif re.search(r"\b(?:week|wk)\b", low):
        unit = "week"
    elif re.search(r"\b(?:month|mo)\b", low):
        unit = "month"
    return amount, unit


# ---------------------------------------------------------------------------------------------------------
# Blocks of text

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _split_long(para: str, max_chars: int) -> list[str]:
    """Split a paragraph longer than max_chars at line breaks, then sentence ends, then spaces."""
    pieces: list[str] = []
    for unit in para.split("\n"):
        if len(unit) <= max_chars:
            pieces.append(unit)
            continue
        for sentence in _SENTENCE_END.split(unit):
            while len(sentence) > max_chars:
                cut = sentence.rfind(" ", 0, max_chars + 1)
                if cut <= max_chars // 3:
                    cut = max_chars
                pieces.append(sentence[:cut].rstrip())
                sentence = sentence[cut:].lstrip()
            if sentence:
                pieces.append(sentence)
    return _pack([p for p in pieces if p.strip()], max_chars, "\n")


def _pack(parts: list[str], max_chars: int, joiner: str) -> list[str]:
    out: list[str] = []
    cur = ""
    for part in parts:
        if not cur:
            cur = part
        elif len(cur) + len(joiner) + len(part) <= max_chars:
            cur = cur + joiner + part
        else:
            out.append(cur)
            cur = part
    if cur:
        out.append(cur)
    return out


def pack_lines(text: str, max_chars: int = 600) -> list[str]:
    """Pieces of at most max_chars: paragraphs split at blank lines; short neighbouring paragraphs (Outlook
    HTML makes one paragraph per line) packed together; a longer paragraph split at line or sentence breaks."""
    if not text or not text.strip():
        return []
    paras = [p.strip("\n") for p in re.split(r"\n[ \t]*\n", text) if p.strip()]
    units: list[str] = []
    for para in paras:
        if len(para) <= max_chars:
            units.append(para)
        else:
            units.extend(_split_long(para, max_chars))
    return _pack(units, max_chars, "\n")


__all__ = [
    "clean_text", "norm", "loose", "fold", "name_key", "name_tokens", "EMAIL_RE", "PHONE_RE", "emails_in", "norm_phone",
    "phones_in", "split_quoted", "strip_boilerplate", "signature_lines", "GENERIC_SUBJECT_WORDS", "norm_subject",
    "strip_subject_prefixes", "parse_date", "dates_in", "money_in", "money_parts", "pack_lines", "title_case_caps",
    "email_date", "email_day", "tz_minutes", "address_fits", "phone_shown",
]


def address_fits(addr: str, name: str) -> bool:
    """Whether an address with no name shown spells this person's name: their first name ("kavyar81" for Kavya
    Raghunathan; a first name of 3 letters only at the start), most of a long first name ("adhavi.d" for
    Madhavi Desai), a second given name the address starts with ("varun.b" for Anil Varun Bhat: many people
    go by it), or two of their names ("harianand" for Nikhil Hari Anand). One surname alone ("desai.m") is never
    enough: many different people share a surname."""
    letters = re.sub(r"[^a-z]", "", (addr or "").split("@", 1)[0].casefold())
    toks = [re.sub(r"[^a-z]", "", t) for t in name_tokens(name)]
    toks = [t for t in toks if t]
    if len(letters) < 4 or len(toks) < 2:
        return False
    first = toks[0]
    if (len(first) >= 4 and first in letters) or (len(first) == 3 and letters.startswith(first)):
        return True
    if len(first) >= 6 and _common_run(first, letters) >= 5:
        return True
    if any(len(t) >= 5 and letters.startswith(t) for t in toks[1:-1]):
        return True
    return sum(1 for t in toks if len(t) >= 4 and t in letters) >= 2


def _common_run(a: str, b: str) -> int:
    """The length of the longest run of letters of a that is also in b."""
    best = 0
    for i in range(len(a)):
        for j in range(i + best + 1, len(a) + 1):
            if a[i:j] not in b:
                break
            best = j - i
    return best
