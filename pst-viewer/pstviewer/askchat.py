"""Reading a message typed after an answer, before any AI: a file of the answer ("give me this in Excel", "pdf
please"), the format a question wants its answer in, and a short follow-up written out as a whole question
("and in 2023?" after "emails we sent to Rhea")."""

from __future__ import annotations

import re

FORMATS = ("xlsx", "csv", "pdf", "docx", "json", "txt", "html", "md", "emails", "attachments")
FORMAT_NAMES = {"xlsx": "Excel", "csv": "CSV", "pdf": "PDF", "docx": "Word", "json": "JSON", "txt": "Text",
                "html": "Web page", "md": "Markdown", "emails": "Emails (.zip)", "attachments": "Attachments (.zip)"}
# "pdf files", "word documents", "excel attachments": files of that kind (a list of attachments), never the format
_KIND_AFTER = r"(?!\s+(?:files|attachments?|documents|docs)\b)"
_WANTS = (
    ("emails", re.compile(r"(?i)\b(?:\.?eml|outlook\s+(?:email\s+)?files?)\b|"
                          r"\b(?:zip|archive)\s+(?:file\s+)?(?:of|with)\s+(?:all\s+)?(?:the\s+|those\s+|these\s+)?"
                          r"(?:original\s+|source\s+)?e-?mails\b|"
                          r"\b(?:the\s+)?(?:original|source|actual)\s+e-?mails\b|\be-?mails\s+as\s+(?:a\s+)?(?:zip|files)\b")),
    ("attachments", re.compile(r"(?i)\b(?:zip|archive)\s+(?:file\s+)?(?:of|with)\s+(?:all\s+)?(?:the\s+|those\s+|these\s+)?"
                               r"(?:attachments?|files|documents|resumes|cvs)\b|"
                               r"\b(?:attachments|files|documents|resumes|cvs)\s+(?:as|in)\s+(?:a\s+|one\s+)?zip\b|"
                               r"\b(?:download|save|get|send|give)\s+(?:me\s+|us\s+)?(?:all\s+)?(?:of\s+)?(?:the\s+|those\s+|"
                               r"these\s+|its\s+|their\s+)?(?:actual\s+)?attachments\b(?!\s+(?:list|as|in|column))")),
    ("json", re.compile(r"(?i)\bjson\b")),
    ("md", re.compile(r"(?i)\bmarkdown\b|\bmd\s+file\b|\.md\b")),
    ("html", re.compile(r"(?i)\bhtml?\b|\bweb\s*page\b")),
    ("txt", re.compile(r"(?i)\btxt\b|\bplain[\s-]+text\b|\btext\s+file\b|\bnotepad\b|\b(?:as|in|into)\s+(?:plain\s+)?text\b")),
    ("csv", re.compile(r"(?i)\bcsv\b" + _KIND_AFTER)),
    ("pdf", re.compile(r"(?i)\bpdf\b" + _KIND_AFTER)),
    ("docx", re.compile(r"(?i)\b(?:docx?|word\s+(?:doc(?:ument)?|file|format)|ms\s*word)\b" + _KIND_AFTER + "|"
                        r"\b(?:as|in|into|to)\s+(?:a\s+|an\s+)?word\b" + _KIND_AFTER + r"|\bword\s*$")),
    ("xlsx", re.compile(r"(?i)\b(?:excel|xlsx|xls|spreadsheet|work\s?book|sheet)\b" + _KIND_AFTER)),
    ("zip", re.compile(r"(?i)\bzip(?:ped)?\b")),
)
_FILE_WORD = re.compile(r"(?i)^(?:excel|xlsx|xls|spreadsheet|workbook|sheet|csv|pdf|docx?|word|document|ms|json|txt|"
                        r"text|plain|html?|web|webpage|page|markdown|md|zip|zipped|archive|eml|outlook|original|"
                        r"source|actual|emails?|attachments?|files)$")
_FILLER = frozenset("""
give me send download export save get make put turn convert it this that these those the answer table list results
result rows row data as an a in to into file format please pls plz can could you i want need would like now also of
all them with version copy same one for us here just same thing want wanted again too and same please thanks thank
same version format formatted type print printable open let have
""".split())
# A follow-up that leans on the question before it: short, or opening with a joining word.
_LEANS = re.compile(r"(?i)^\s*(?:and|also|plus|but|what about|how about|same|now|only|just|for|in|from|since|before|"
                    r"after|except|without|instead|then|or|with|excluding|including|between|during|this time)\b")
# "that" before a verb, or before we, I or you, opens a part of the question itself ("emails that mention the
# invoice", "the ones that we sent"); before anything else it points at the answer above ("how many was that?").
_CLAUSE = (r"(?:we|i|you|mention\w*|contain\w*|ha(?:ve|s|d)|w(?:ere|as)|is|are|be(?:en)?|c[ao]me\w*|did|do(?:es)?|"
           r"can|could|will|would|should|might|must|\w+ed|\w*[^\Wsui]s)\b")
# What is not in the answer above, only where it stands for its rows or people: "and everyone else?", "who
# else", "the others", "the rest", "the rest of them", "the remaining ones", "and the remaining?". Never "about
# remaining work", "the remaining hours" or "for the rest of 2024" (words of a question of its own).
_PERIOD = (r"(?:(?:the|this|that|next|last)\s+)?(?:year|month|week|day|quarter|season|term|contract|project|"
           r"period|summer|winter|spring|fall|autumn|q[1-4]|(?:19|20)\d\d|january|february|march|april|may|june|"
           r"july|august|september|sept|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)\b")
_ROWS = r"(?:ones|people|persons|rows|contacts|emails|mails|messages|names|companies|entries|results)"
_PEOPLE = (r"(?:clients|customers|vendors|candidates|recruiters|colleagues|employees|staff|team\s+members|teams?|"
           r"members|senders|recipients|folks|" + _ROWS + r")")
# "others", "the other clients", "the remaining clients" and "the rest of the team" stand for people where a
# person would ("emails from others", "emails to all the other clients", "how many emails did others send"): only
# the answer above says who that is. Never "about remaining invoices" or "for the rest of 2024".
_OTHERS = (r"(?:from|to|with|by|cc|than|and|or)\s+(?:all\s+(?:of\s+)?(?:the\s+)?)?(?:others|"
           r"(?:the\s+)?(?:other|remaining)\s+" + _PEOPLE + r"|(?:the\s+)?rest\s+of\s+(?:the\s+)?" + _PEOPLE + r")|"
           r"all\s+others|others\s+(?:ha(?:ve|d)\s+)?(?:sen[dt]s?|repl(?:y|ied|ies)|wr[io]tes?|emails?|emailed|"
           r"sa(?:y|id|ys)|asked|mentioned)")
_NOT_IN_IT = (r"(?:(?:every|any|some|no)\s*(?:one|body)|anything|everything|who|what)\s+else|" + _OTHERS + r"|"
              r"(?:the|any)\s+others|the\s+other\s+" + _ROWS + r"|the\s+rest(?!\s+of\s+" + _PERIOD + r")|"
              r"rest\s+of\s+(?:them|these|those|this\s+list|the\s+(?:list|table|answer|" + _ROWS + r"))|"
              r"(?:the\s+)?remaining\s+" + _ROWS + r"|the\s+remaining(?=[\s?.!]*$)")
# Words that point at the answer above: "how many did she send", "and those?", "what about this person", and
# what is not in it (only the answer above says who that is).
BACK_REFERENCE = re.compile(r"(?i)\b(?:she|he|her|him|hers|his|they|them|their|it|its|those|these|same|"
                            r"this\s+(?:person|one|ones|list|answer|table)|that(?!\s+" + _CLAUSE + r")|"
                            + _NOT_IN_IT + r")\b")
# What is not in the answer above, alone: no rule reads it ("the other ones" is not emails that mention "other",
# "emails with other people" is not emails with Rhea): only the AI, with the answer, says who that is.
NOT_IN_IT = re.compile(r"(?i)\b(?:" + _NOT_IN_IT + r")\b")
# How with_context marks a follow-up it adds to the question before: "Emails we sent to Rhea (follow-up: and
# in 2023?)". Only the AI reads such a question (PLAN): the words of the question before must not decide it.
FOLLOW_UP = " (follow-up: "


def wants(text: str) -> str | None:
    """The file format a message asks for (FORMATS), "zip" for a zip of no stated kind (the emails, or the files
    of a list of attachments), or None."""
    for fmt, pattern in _WANTS:
        if pattern.search(text or ""):
            return fmt
    return None


_AS_FORMAT = re.compile(r"(?i)\b(?:as|in|into|to)\s+(?:an?\s+|one\s+)?(?:pdf|excel|csv|word|docx?|xlsx?|spreadsheet|"
                        r"sheet|json|txt|plain\s+text|text|html?|web\s*page|markdown|md|zip)\b|\bzipped\b")


def wants_for(text: str, route: str | None) -> str | None:
    """The file a question's answer is downloaded as, once it is ready (the page's askWantFor): wants(), except
    that in a question for attachments a format word is a kind of file ("excel files we sent to ben") unless it
    is said as a format ("as excel", "in a zip"). "zip": the files of a list of attachments, else the emails."""
    fmt = wants(text)
    if route == "files" and fmt and fmt not in ("emails", "attachments") and not _AS_FORMAT.search(text or ""):
        return None
    if fmt == "zip":
        return "attachments" if route == "files" else "emails"
    return fmt


def file_only(text: str) -> str | None:
    """The format when a message asks only for a file of the last answer ("give me this in csv", "as a PDF
    please"), else None."""
    fmt = wants(text)
    if not fmt:
        return None
    words = re.findall(r"[a-z0-9@.]+", (text or "").lower())
    return fmt if all(w in _FILLER or _FILE_WORD.match(w) for w in words) else None


_ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# what may be left of "and to x@y.com?" or "what about x@y.com" once its address is taken out: nothing to add.
# A set of words, not a pattern: a repeated group inside a repeat took minutes on "x@y.com ?????????? x".
_JOINING = frozenset("and also plus but what how about same for to with now then the one ones email emails mail "
                     "mails person instead please pls".split())


def leans(text: str) -> bool:
    """A message that only makes sense with the question before it ("and in 2023?", "what about them", "how many
    emails was that?")."""
    return bool(_LEANS.match(text or "") or BACK_REFERENCE.search(text or ""))


def glued(question: str) -> bool:
    """A question with_context wrote from a follow-up and the question before it ("Everyone in this mailbox
    (follow-up: and emails to selma?)"): the AI reads it, never the no-AI rules."""
    return FOLLOW_UP in (question or "")


_MARK_WORD = re.compile(r"(?i)\bfollow[\s-]*ups?\b")


def unglued(question: str) -> str:
    """The words of a question with_context wrote, without its markers: "what did Ben say about the invoice?
    (follow-up: and the rate?)" -> "what did Ben say about the invoice? and the rate?"."""
    q = question or ""
    return " ".join(q.replace(FOLLOW_UP, " ").rstrip(")").split()) if glued(q) else q


def search_terms(question: str, terms: list[str]) -> list[str]:
    """The words a question searches for, less the word of with_context's own marker ("... (follow-up: and the
    rate?)"): never asked about, and a common subject word that would match emails at random. Kept when it was
    typed too ("and the follow-up email?")."""
    if not glued(question) or _MARK_WORD.search(unglued(question)):
        return list(terms)
    return [t for t in terms if not (isinstance(t, str) and _MARK_WORD.fullmatch(t.strip()))]


def with_context(text: str, before: str, *, limit: int = 1000) -> str:
    """The question to ask for a follow-up: as typed when it stands on its own; the question before with its
    address swapped when the follow-up only names another one ("and to selma@x.test?"); else the question
    before with the follow-up added ("Emails we sent to Rhea in 2024 (follow-up: and in 2023?)")."""
    text = " ".join((text or "").split())
    before = " ".join((before or "").split())
    if not before:
        return text[:limit]
    words = re.findall(r"[A-Za-z0-9@.']+", text)
    if len(words) > 6 and not leans(text):
        return text[:limit]
    new_addr, old_addr = _ADDRESS.findall(text), _ADDRESS.findall(before)
    if len(new_addr) == 1 and len(set(a.lower() for a in old_addr)) == 1 \
            and new_addr[0].lower() != old_addr[0].lower():
        swapped = re.sub(re.escape(old_addr[0]), new_addr[0], before, flags=re.I)
        rest = re.findall(r"[a-z0-9]+", _ADDRESS.sub(" ", text).lower())
        if all(w in _JOINING for w in rest):
            return swapped[:limit]
        before = swapped
    room = max(100, limit - len(text) - 20)
    return f"{before[:room]}{FOLLOW_UP}{text})"[:limit]
