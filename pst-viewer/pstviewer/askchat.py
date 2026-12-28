"""Reading a message typed after an answer, before any AI: a file of the answer ("give me this in Excel", "pdf
please"), the format a question wants its answer in, and a short follow-up written out as a whole question
("and in 2023?" after "emails we sent to Rhea")."""

from __future__ import annotations

import json
import re

from .textutil import fold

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
same version format formatted type print printable open let have share forward email mail may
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
    if re.search(r"(?i)\bexport (?:the |this )?answer as excel[. ]*$", text or ""):
        return "xlsx"
    for fmt, pattern in _WANTS:
        if pattern.search(text or ""):
            return fmt
    return None


_AS_FORMAT = re.compile(r"(?i)\b(?:as|in|into|to)\s+(?:an?\s+|one\s+)?(?:pdf|excel|csv|word|docx?|xlsx?|spreadsheet|"
                        r"sheet|json|txt|plain\s+text|text|html?|web\s*page|markdown|md|zip)\b|\bzipped\b")


_FMT = r"(?:pdf|excel|csv|word|docx?|xlsx?|spreadsheet|sheet|json|txt|text|html?|web\s*page|markdown|md)"
# A format said as the answer's format in a question answered in words: "as a pdf", "in excel", "pdf please", "a
# pdf of …", "give me an excel", "excel format". Not a kind of document the question is about ("what does the pdf
# resume say", "the excel timesheet Selma sent", "did they sign the SOW pdf?", "which sheet has the rates?").
# A request that opens with the format ("excel of all placements in 2024", "pdf of emails from Rhea in May", "need
# excel of submissions"): the answer's format, unless a document a person sends comes right after it ("pdf of the
# offer letter", "pdf of Rhea's resume": that attachment, never a PDF of the answer). Not "word"/"text"/"sheet"
# ("text of the email from Rhea" asks what it says).
_LEAD_FORMAT = (r"^\s*(?:(?:i\s+)?need\s+(?:an?\s+)?|an?\s+)?(?:pdf|excel|csv|docx?|xlsx?|spreadsheet|json|txt|html?|"
                r"markdown|word\s+(?:doc|document|file))(?:\s+(?:file|sheet|list|report|export|version|copy|document|"
                r"doc))?(?:\s+(?:of|with|for|listing)\b|\s*:)(?!(?:\s+(?:the|this|that|her|his|their|its|my|our|your|"
                r"[\w.-]+['\u2019]s|signed|latest|last|final|new|original|updated|scanned))*\s+(?:offer|letter|"
                r"r[e\u00e9]sum[e\u00e9]|cv|sow|contract|agreement|i-?9|w-?2|w-?9|paystub|payslip|passport|licen[cs]e|"
                r"i-?797|ead|transcript|certificate|attachment|nda|msa|invoice|timesheet|jd|job\s+description|rtr|"
                r"document|doc|file)(?![\w\u00c0-\u024f]))")
_SAID_FORMAT = re.compile(
    r"(?i)" + _AS_FORMAT.pattern + r"|" + _LEAD_FORMAT + r"|"
    r"\b" + _FMT + r"\s+(?:please|pls|plz)\b|"
    r"\b(?:a|an)\s+" + _FMT + r"(?:\s+(?:file|sheet|document|doc|copy|version|report))?\s+(?:of|with|for|listing)\b|"
    r"\bi (?:need|want) (?:an? )?(?:excel|xlsx?|csv) (?:sheet|report|export)(?: like (?:this|that))?[.!? ]*$|"
    r"\b(?:give|send|make|create|export|download|generate|prepare|email)\s+(?:me\s+|us\s+)?(?:an?\s+)?" + _FMT +
    r"(?:\s+(?:file|sheet|document|doc|copy|version|report))?(?:\s*[.?!]*\s*$|\s+(?:of|with|for)\b)|"
    r"\b" + _FMT + r"\s+(?:format|version|copy|export)\b")


# A format right after a sending verb ("was the resume attached in word?") or, in a question, right after a document
# ("did Ravi send the SOW as a pdf?") is how that document was sent, not how to give the answer; unless the clause
# asks for something ("summarize the offer letter as a pdf", "send me the SOW as a pdf") or the format stands alone
# ("what did Rhea say about the timesheet? as a pdf").
_DOC_NOUN = re.compile(
    r"(?i)^(?:sows?|resumes?|r[eé]sum[eé]s?|cvs?|offers?|letters?|timesheets?|invoices?|contracts?|agreements?|"
    r"documents?|docs?|files?|attachments?|forms?|statements?|reports?|proposals?|quotes?|pos?|msas?|ndas?|w-?2s?|"
    r"w-?9s?|i-?9s?|paystubs?|payslips?|it|them|one|copy|version|sheets?|trackers?|matrix|matrices|packets?|"
    r"packages?|notices?|descriptions?|jds?|confirmations?|approvals?|rtrs?|receipts?|checklists?|rosters?|slips?|"
    r"certificates?|transcripts?|paperwork|i-?797s?|eads?|passports?|licen[cs]es?)$")
_SENT_VERB = re.compile(
    r"(?i)^(?:sent|send|sends|sending|attached|attach|attaches|attaching|signed|sign|signs|signing|uploaded|upload|"
    r"uploads|uploading|forwarded|forward|forwards|forwarding|shared|share|shares|sharing|saved|scanned|scan|scans|"
    r"submitted|submit|submits|submitting|emailed|email|emailing|mailed|mail|mailing|received|came|come|arrived)$")
_ASKS_FOR = re.compile(
    r"(?i)^\s*(?:please\s+|pls\s+|can\s+you\s+|could\s+you\s+|i\s+(?:want|need)\s+|i'?d\s+like\s+)?"
    r"(?:give|make|export|download|put|create|generate|prepare|write|summari[sz]e|list|show|compile|draft|get|"
    r"build|produce|turn|convert|save|send\s+(?:me|us)|email\s+(?:me|us))\b")
_ASKS_IF = re.compile(r"(?i)^\s*(?:did|does|do|is|was|were|has|have|had|can|could|will|would|should|are|am|which|what|"
                      r"who|whom|whose|when|where|why|how)\b")
# A polite request for a file: "could you share the placements tracker as an excel sheet?", "can I get the rate
# confirmation details as a pdf?" (r4-fixed-a-4). Asked of the answer, unless what comes before the format is a
# document a person sends ("can I get Rhea's resume as a pdf?": that attachment, never the answer as a PDF).
_ASKS_POLITE = re.compile(r"(?i)^\s*(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:share|send|email|"
                          r"forward|mail)|(?:can|could|may)\s+(?:i|we)\s+(?:please\s+)?(?:get|have|see))\b")
_SENT_DOC = re.compile(r"(?i)^(?:resumes?|r[eé]sum[eé]s?|cvs?|sows?|letters?|contracts?|agreements?|i-?9s?|w-?2s?|w-?9s?|"
                       r"paystubs?|payslips?|passports?|licen[cs]es?|i-?797s?|eads?|transcripts?|certificates?|"
                       r"attachments?|ndas?|msas?|invoices?)$")
# "placements in 2024 excel": a format word that ends the question is the answer's, unless it follows "with", "a",
# "any" (a kind of file: "emails from Marcus with a pdf") or a document ("show me Rhea's resume pdf")
_LAST_FORMAT = re.compile(r"(?i)(?<![\w-])" + r"(?:pdf|excel|csv|word|docx?|xlsx?|spreadsheet|json|txt|html?|markdown)" +
                          r"(?:\s+(?:file|format|version|copy))?\s*[.?!]*\s*$")
_KIND_BEFORE = frozenset("with a an any or and nor has have had having attached containing contains including the that their his "
                         "her its our my your some no".split())


def _sent_doc(words: list[str]) -> bool:
    """A sending verb with a document after it, however far ("did Selma send the rate sheet as an excel?", "did
    Ben share the job description as a word doc?")."""
    return any(_SENT_VERB.match(w) and any(_DOC_NOUN.match(x) for x in words[k + 1:]) for k, w in enumerate(words))


def _said_as_answer(text: str) -> bool:
    """A format said as the answer's (_SAID_FORMAT) anywhere in text, and not as how a document was sent."""
    text = text or ""
    last = _LAST_FORMAT.search(text)
    if last:
        before = re.findall(r"[\w'-]+", text[:last.start()])
        if before and (before[-1].lower() in _KIND_BEFORE or _DOC_NOUN.match(before[-1])):
            last = None
    for m in [*_SAID_FORMAT.finditer(text), *([last] if last else [])]:
        clause = re.split(r"[,;:?!.\n]", text[:m.start()])[-1]
        every = re.findall(r"[\w'-]+", clause)
        words = every[-3:]
        if not words or _ASKS_FOR.match(clause):
            return True
        if _ASKS_POLITE.match(clause) and not _SENT_DOC.match(words[-1]):
            return True
        sentence = re.split(r"[?!.\n]", text[:m.start()])[-1]
        asks_if = bool(_ASKS_IF.match(sentence)) or re.match(r"[^.!\n]*\?", text[m.end():]) is not None
        if any(_SENT_VERB.match(w) for w in words) or \
                (asks_if and (any(_DOC_NOUN.match(w) for w in words) or _sent_doc(every))):
            continue
        return True
    return False


def sent_as(text: str) -> bool:
    """A format named only as how a document was sent ("did Ravi send the SOW as a pdf?"): never a file asked for."""
    return bool(_SAID_FORMAT.search(text or "")) and not _said_as_answer(text)


def wants_for(text: str, route: str | None) -> str | None:
    """The file a question's answer is downloaded as, once it is ready (the page's askWantFor): wants(), except
    that in a question for attachments a format word is a kind of file ("excel files we sent to ben") unless it
    is said as a format ("as excel", "in a zip"), and in a question answered in words ("answer") it is a kind of
    document asked about ("what does the pdf resume say?") unless said as the answer's format ("as a pdf", "pdf
    please", "a pdf of …"). "zip": the files of a list of attachments, else the emails."""
    fmt = wants(text)
    if route == "files" and fmt and fmt not in ("emails", "attachments") and not _AS_FORMAT.search(text or ""):
        return None
    if route != "files" and fmt and fmt not in ("emails", "attachments", "zip") and not _said_as_answer(text):
        # a list of emails or a table too: "emails Marcus sent with a spreadsheet attached" asks for those emails,
        # never an Excel file of them (r4-product-5)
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


# A message that only reshapes the answer above ("put that in a table", "shorter", "as bullet points", "in table
# format", "can you put it in a list"): every word is a shape or a word around one, and one is a shape. A word of
# anything else ("put that in a table with their rates", "list the emails from Ravi") is not only a reshaping.
_SHAPE = frozenset("""
table tables tabular grid list lists bullet bullets bulleted points numbered chart graph summary summarize summarise
summarized shorter short brief briefer briefly concise simpler simple sentence sentences paragraph paragraphs line
lines column columns tldr tabulate tabulated shorten shortened condense condensed simplify simplified simply plain
""".split())
_AROUND_SHAPE = frozenset("""
put make turn convert show give format formatted write rewrite redo display present lay out it that this them those
these the answer above results result counts numbers figures data info in into as a an one please pls plz can could
would will you me us i want need like now instead form way again just more less keep so ok okay thanks thank also
and same be is version style view its of but better with total totals explain english words
""".split())
# "by month", "per sender", "weekly": the answer's own counts laid out by a key, a reshaping too
_BY_KEY = re.compile(r"(?i)\b(?:by|per|for\s+each|each)\s+(?:week|month|day|year|quarter|sender|client|vendor|domain|"
                     r"person|company|companie)s?\b|\b(?:weekly|monthly|daily|yearly|quarterly)\b")


def reworks(text: str) -> bool:
    """A message that asks for the answer above in another shape ("put that in a table", "make it shorter", "as
    bullet points", "by month in a table"): answered again from that answer (with the AI that looked it up),
    never planned alone into a read of every conversation."""
    said = re.sub(r"\btl\W{0,2}dr\b", "tldr", _BY_KEY.sub(" ", text or "").lower().replace("'", ""))
    # a year ("put the 2023 numbers in a table") is a new period; "in 3 bullet points" is still a shape
    words = re.findall(r"[a-z]+|(?<!\d)(?:19|20)\d\d(?!\d)", said)
    return bool(words) and len(words) <= 14 and any(w in _SHAPE for w in words) and \
        all(w in _SHAPE or w in _AROUND_SHAPE for w in words)


_ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# what may be left of "and to x@y.com?" or "what about x@y.com" once its address is taken out: nothing to add.
# A set of words, not a pattern: a repeated group inside a repeat took minutes on "x@y.com ?????????? x".
_JOINING = frozenset("and also plus but what how about same for to with now then the one ones email emails mail "
                     "mails person instead please pls".split())


def leans(text: str) -> bool:
    """A message that only makes sense with the question before it ("and in 2023?", "what about them", "how many
    emails was that?")."""
    return bool(_LEANS.match(text or "") or BACK_REFERENCE.search(text or ""))


def asks_alone(text: str) -> bool:
    """A message that asks a question of its own by its first words ("who sent the most emails?", "list the
    invoices from Bluepeak"), not one that leans on the answer before ("only the ones in 2024", "how many are
    there?")."""
    t = " ".join((text or "").split())
    words = re.findall(r"[A-Za-z0-9@.']+", t)
    if leans(t) or len(words) < 4 or (len(words) < 6 and re.match(r"(?i)(?:how\s+many|count|total)\b", t)):
        return False
    return bool(_ASKS_IF.match(t) or _ASKS_FOR.match(t))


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


def with_context(text: str, before: str, *, limit: int = 1000, always: bool = False) -> str:
    """The question to ask for a follow-up: as typed when it stands on its own; the question before with its
    address swapped when the follow-up only names another one ("and to selma@x.test?"); else the question
    before with the follow-up added ("Emails we sent to Rhea in 2024 (follow-up: and in 2023?)"). always: a
    message that is about the answer before whatever its words ("add the visa status each email mentions" on a
    list of emails) is never asked alone."""
    text = " ".join((text or "").split())
    before = " ".join((before or "").split())
    if not before:
        return text[:limit]
    words = re.findall(r"[A-Za-z0-9@.']+", text)
    if len(words) > 6 and not leans(text) and not always:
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


# -------------------------------------------------------------------------------------------------- what the chat is about
# What a message in the middle of a chat is about, and what of the answers before it is proven.
_REFERENCE = re.compile(r"(?<![\w$€£₹.,/-])(?:[A-Za-z]{1,6}[-_#/]?)?\d[\w/-]*-?\d(?![\w,.]\d|[\w%])")
_A_DAY = re.compile(r"\d{4}-\d\d(?:-\d\d)?|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?")
LOOKS = frozenset(("search", "count", "sql", "files", "list_emails", "by_date", "collect"))
_BLOCK = re.compile(r"\nEarlier in this chat[^\n]*\n<<<\n(.*?)\n>>>(?:\n|$)", re.S)
_UNPROVED = re.compile(r"\(not confirmed: these numbers in it are in nothing it read: ([^)]*)\)")
_NUMBER = re.compile(r"(?<![\w#@.,-])\d[\d,]*(?:\.\d+)?(?![\w%])")
_ID = re.compile(r"\bfile_id\b|\bemail_id\b|\bthread\b|[#@]\d")
_NO_SUBJECT = frozenset("usd eur gbp inr cad aud the and for from with this that yes no re fw fwd date total amount status email emails invoice invoices bill bills file files page sheet row rows "
                    "january february march april may june july august september october november december monday tuesday wednesday thursday friday saturday sunday".split())


def last_turn(head_text: str) -> tuple[str, str]:
    """The question and the answer just before this one, as the head gives them ("", "" in a new chat)."""
    m = _BLOCK.search(head_text)
    if not m:
        return "", ""
    turns = re.split(r"(?m)^Q: ", m.group(1))
    q, _, a = turns[-1].partition("\nA: ")
    return q.strip(), a.strip()


def subjects(question: str, answer: str, names, codes) -> list[str]:
    """What the last exchange was about, the most telling first: the names and codes its question writes, then those its answer writes most. names, codes:
    askagent's readers of a text (the runs of capital words, the codes)."""
    def codes_in(t: str) -> list[str]:
        return list(dict.fromkeys([*codes(t), *(c for c in _REFERENCE.findall(t) if sum(ch.isdigit() for ch in c) >= 3 and not _A_DAY.fullmatch(c))]))

    def names_in(t: str) -> list[str]:
        return [n for x in names(t) if (n := re.sub(r"^(?:(?:the|our|your|their|a|an|dear|from|to) )+", "", x, flags=re.I))]
    asked = [*codes_in(question), *names_in(question)]
    words = fold(question)
    # a name typed small in the question ("did kestrel pay") is known by how the answer writes it
    said = names_in(answer)
    asked += [n for n in said if any(len(w) > 2 and w not in _NO_SUBJECT and re.search(rf"(?<!\w){re.escape(w)}(?!\w)", words) for w in fold(n).split())]
    told = sorted(set(said), key=lambda n: -said.count(n))
    out: list[str] = []
    for x in [*asked, *([] if asked else [*codes_in(answer)[:2], *told[:3]])]:
        if fold(x) not in _NO_SUBJECT and not any(fold(x) in fold(y) or fold(y) in fold(x) for y in out):
            out.append(x)
    return out[:5]


def dropped(said: str, about: list[str], action: dict, names, codes) -> bool:
    """Whether a follow-up's lookup went over everything: neither it nor the message names what the chat was about, nor anything else of its own."""
    tool = action.get("tool")
    if not about or tool not in LOOKS or names(said) or codes(said):
        return False
    text = json.dumps({k: v for k, v in action.items() if k not in ("tool", "title", "name")}, ensure_ascii=False)
    if tool == "sql":
        text = str((action.get("args") or {}).get("query") or "")
    if _ID.search(text):
        return False                    # it works on an email, a file or a result shown before
    held = fold(text)
    if tool == "sql" and re.search(r"\bfrom\s+(?!emails\b|files\b|attachments\b|people\b|person_emails\b|contacts\b|found_people\b|sheet|file_records\b|pdf_)[a-z_]\w*", held):
        return False                    # a saved result: already narrowed
    return not any(w in held for x in about for w in fold(x).split() if len(w) > 2 and w not in _NO_SUBJECT)


def scope_note(about: list[str], quoted, counted: bool = False) -> str:
    """counted: the RESULT itself says how much of it is about them (askagent.Mailbox.of_these), so there is nothing to look up again."""
    if counted:
        return (f"This message goes on with the chat, whose last question and answer were about {', '.join(quoted(x) for x in about)}; this lookup went over the whole mailbox, and its RESULT says "
                "at its end which emails are about them. If the message means them (\"we\", \"they\", \"it\" or nothing at all said), answer for those only; if it asks about everything, say "
                "in a few words that it is for all.")
    return (f"This message goes on with the chat, whose last question and answer were about {', '.join(quoted(x) for x in about)}, and this lookup names none of them: its RESULT is for the whole "
            "mailbox. If the message means them (\"we\", \"they\", \"it\" or nothing at all said), look again with them and answer for them only. If it does ask about everything, "
            "answer that and say in a few words that it is for all.")


def unproven_used(answer: str, head_text: str, shown: list[str]) -> list[str]:
    """The numbers an answer takes from an earlier answer that could not prove them, and that nothing read for this question shows either."""
    m = _BLOCK.search(head_text)
    listed = {x.strip() for part in _UNPROVED.findall(m.group(1)) for x in re.split(r",\s+", part) if x.strip()} if m else set()
    if not listed:
        return []
    key = lambda n: re.sub(r"\.0+$", "", n.replace(",", "")).lstrip("$€£₹")          # noqa: E731
    doubtful = {key(x): x for x in listed}
    here = {key(n) for t in shown for n in _NUMBER.findall(str(t or ""))}
    return [doubtful[k] for k in dict.fromkeys(key(n) for n in _NUMBER.findall(answer or "")) if k in doubtful and k not in here]
