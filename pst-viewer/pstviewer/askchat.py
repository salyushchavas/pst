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


_FMT = r"(?:pdf|excel|csv|word|docx?|xlsx?|spreadsheet|sheet|json|txt|text|html?|web\s*page|markdown|md)"
# A format said as the answer's format in a question answered in words: "as a pdf", "in excel", "pdf please", "a
# pdf of …", "give me an excel", "excel format". Not a kind of document the question is about ("what does the pdf
# resume say", "the excel timesheet Selma sent", "did they sign the SOW pdf?", "which sheet has the rates?").
_SAID_FORMAT = re.compile(
    r"(?i)" + _AS_FORMAT.pattern + r"|"
    r"\b" + _FMT + r"\s+(?:please|pls|plz)\b|"
    r"\b(?:a|an)\s+" + _FMT + r"(?:\s+(?:file|sheet|document|doc|copy|version|report))?\s+(?:of|with|for|listing)\b|"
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


def _sent_doc(words: list[str]) -> bool:
    """A sending verb with a document after it, however far ("did Selma send the rate sheet as an excel?", "did
    Ben share the job description as a word doc?")."""
    return any(_SENT_VERB.match(w) and any(_DOC_NOUN.match(x) for x in words[k + 1:]) for k, w in enumerate(words))


def _said_as_answer(text: str) -> bool:
    """A format said as the answer's (_SAID_FORMAT) anywhere in text, and not as how a document was sent."""
    text = text or ""
    for m in _SAID_FORMAT.finditer(text):
        clause = re.split(r"[,;:?!.\n]", text[:m.start()])[-1]
        every = re.findall(r"[\w'-]+", clause)
        words = every[-3:]
        if not words or _ASKS_FOR.match(clause):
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
    if route == "answer" and fmt and fmt not in ("emails", "attachments", "zip") and not _said_as_answer(text):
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
