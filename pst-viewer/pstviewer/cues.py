"""Recruiting events, the words that signal them, email types, and the "is this a person's name" filter.

Constants and pure functions only, shared by the index, the search funnel, the checks, the table and the
prompts. Cue phrases are matched case-insensitively as whole words on norm() text."""

from __future__ import annotations

import re

from . import skills
from .textutil import GENERIC_SUBJECT_WORDS, norm, strip_subject_prefixes, title_case_caps

EVENTS = ("requirement", "submitted", "interview", "offer", "offer_accepted", "placed", "working", "start", "end",
          "rejected", "withdrawn", "other")
PLACED_EVENTS = frozenset({"offer_accepted", "placed", "start"})
# "working": a timesheet or an invoice for the consultant. It proves they work at the client, so "placed" counts
# it too (PLACED_OR_WORKING), but never when they started: a start or a dated question never takes it.
PLACED_OR_WORKING = PLACED_EVENTS | {"working"}
EVENT_RANK = {"start": 8, "placed": 7, "working": 6.5, "offer_accepted": 6, "offer": 5, "interview": 4, "submitted": 3,
              "requirement": 2, "end": 1, "rejected": 1, "withdrawn": 1, "other": 0}

STRONG_CUES: dict[str, tuple[str, ...]] = {
    "start": ("has joined", "have joined", "joined on", "joined today", "joined us", "joined the project",
              "joined the client", "started on", "has started", "started today", "start date confirmed",
              "start date is confirmed", "confirmed start date", "onboarded", "on-boarded", "doj",
              "date of joining", "will be joining", "will join on", "welcome aboard", "reported to work"),
    "placed": ("has been placed", "placement confirmed", "po issued", "po has been issued", "po is issued",
               "sow issued", "sow signed", "work order issued", "purchase order issued", "onboarding completed",
               "onboarding is complete"),
    "working": ("timesheet", "timesheets", "time sheet", "time sheets", "time-sheet", "hours worked",
                "approved hours", "billed hours", "billable hours", "invoice for", "invoice #", "invoice no",
                "consultant invoice"),
    "offer_accepted": ("offer accepted", "accepted the offer", "accepted our offer", "accepted the offer letter",
                       "signed the offer"),
    "offer": ("offer letter", "offer extended", "extended an offer", "offer released", "rolled out an offer"),
    "interview": ("interview scheduled", "interview is scheduled", "schedule an interview", "interview confirmation",
                  "client round", "technical round", "interview on"),
    "submitted": ("submitted", "submission", "please find the resume", "please find attached resume", "pfa resume",
                  "pfa the resume", "candidate profile", "right to represent", "rtr"),
    "requirement": ("requirement", "job description", "req id", "job id", "looking for", "opening"),
    "end": ("last day", "contract ended", "end date confirmed", "project ended", "released from the project"),
    "rejected": ("rejected", "not selected", "not shortlisted", "client passed", "position on hold"),
    "withdrawn": ("withdrew", "withdrawn", "backed out"),
}
WEAK_CUES: dict[str, tuple[str, ...]] = {
    "start": ("start date", "starting", "will start", "joining", "first day"),
    "placed": ("placed", "onboarding"),
    "offer_accepted": ("selected", "offer"),
    "interview": ("interview",),
    "requirement": ("position",),
    "rejected": ("declined",),
}
CONFIRM_WORDS = ("confirmed", "confirm", "final", "finalized", "finalised", "will start", "is starting",
                 "accepted", "has started", "is joining")
CONFIRM_WINDOW = 120

DOC_TYPES: tuple[str, ...] = ("hotlist", "requirement", "submission", "rtr", "rate_confirmation", "interview",
                              "offer", "onboarding", "po_sow", "start_confirmation", "timesheet_invoice",
                              "newsletter", "other")
PLACEMENT_TYPES = frozenset({"offer", "onboarding", "po_sow", "start_confirmation"})
EVENT_DOC_TYPES: dict[str, frozenset[str]] = {
    "requirement": frozenset({"requirement"}),
    "submitted": frozenset({"submission", "rtr"}),
    "interview": frozenset({"interview"}),
    "offer": frozenset({"offer"}),
    "offer_accepted": PLACEMENT_TYPES,
    "placed": PLACEMENT_TYPES,
    "working": frozenset({"timesheet_invoice"}),
    "start": PLACEMENT_TYPES,
    "end": frozenset(),
    "rejected": frozenset(),
    "withdrawn": frozenset(),
    "other": frozenset(),
}


def _phrase_re(phrases) -> re.Pattern:
    alts = sorted({re.escape(p).replace(r"\ ", r"\s+") for p in phrases}, key=len, reverse=True)
    return re.compile(r"(?<!\w)(?:" + "|".join(alts) + r")(?!\w)")


_STRONG_RE = {e: _phrase_re(p) for e, p in STRONG_CUES.items()}
_WEAK_RE = {e: _phrase_re(p) for e, p in WEAK_CUES.items()}
_CONFIRM_RE = _phrase_re(CONFIRM_WORDS)
_NEGATION = re.compile(r"(?:\bnot|\bnever|n't|\bno)\s+$")


def _weak_confirmed(event: str, text: str) -> bool:
    """A weak cue counts only when a confirming word that is not the cue itself is within 120 characters."""
    pat = _WEAK_RE.get(event)
    if pat is None:
        return False
    for m in pat.finditer(text):
        if _NEGATION.search(text[max(0, m.start() - 8):m.start()]):
            continue
        lo, hi = max(0, m.start() - CONFIRM_WINDOW), m.end() + CONFIRM_WINDOW
        for c in _CONFIRM_RE.finditer(text, lo, hi):
            if c.end() <= m.start() or c.start() >= m.end():
                return True
    return False


def _strong(event: str, text: str) -> bool:
    pat = _STRONG_RE.get(event)
    return bool(pat and pat.search(text))


def cues_in(text: str) -> set[str]:
    """Event codes with a strong cue in the text, or a weak cue with a confirming word near it."""
    t = norm(text)
    if not t:
        return set()
    return {e for e in EVENTS if _strong(e, t) or _weak_confirmed(e, t)}


def strong_events(text: str) -> set[str]:
    """Event codes with a strong cue in the text (weak cues are not counted)."""
    t = norm(text)
    return {e for e in EVENTS if _strong(e, t)} if t else set()


def event_cue_ok(event: str, text: str, doc_type: str | None) -> bool:
    """True when the text holds a strong cue for the event, or a confirmed weak cue in an email that is not a
    requirement or hotlist ("Start date: 03/11/2024" in a job description never proves a start). The event
    "other" claims nothing, so it needs no cue."""
    if event == "other":
        return True
    if event not in EVENT_RANK:
        return False
    if event == "working" and doc_type in ("requirement", "hotlist", "newsletter"):
        return False        # "weekly timesheets" in a job description proves nobody works anywhere
    t = norm(text)
    if _strong(event, t):
        return True
    return doc_type not in ("requirement", "hotlist") and _weak_confirmed(event, t)


# ---------------------------------------------------------------------------------------------------------
# Email types (section 4.1.8)

_PO_CUE = re.compile(r"(?<!\w)(?:po|sow|work order|purchase order)(?!\w)")
_ONBOARDING = _phrase_re(("onboarding", "background check", "i-9", "i9", "e-verify", "everify", "welcome aboard"))
_TYPE_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("hotlist", _phrase_re(("hotlist", "hot list", "hot-list", "available consultants", "bench list",
                            "bench consultants"))),
    ("requirement", re.compile(r"(?<!\w)(?:requirements?|req\s*#|req\s*id|job\s*id|looking\s+for|need\s+a|"
                               r"positions?|openings?)(?!\w)")),
    ("submission", re.compile(r"(?<!\w)(?:submission|submitting|please\s+find\s+(?:the\s+|attached\s+)?resume|"
                              r"candidate\s+profile|pfa\s+(?:the\s+)?resume)(?!\w)")),
    ("rtr", _phrase_re(("right to represent", "rtr"))),
    ("rate_confirmation", re.compile(r"(?<!\w)(?:rate\s+confirmation|confirm\s+(?:the\s+)?rate)(?!\w)")),
    ("interview", _phrase_re(("interview", "interviews", "schedule a call", "client round"))),
    ("offer", _phrase_re(("offer letter", "offer extended", "offer accepted"))),
    ("onboarding", _phrase_re(("onboarding", "background check", "i-9", "e-verify"))),
    ("po_sow", _phrase_re(("purchase order", "po", "sow", "statement of work", "work order"))),
    ("start_confirmation", _STRONG_RE["start"]),
    ("timesheet_invoice", _phrase_re(("timesheet", "timesheets", "time sheet", "invoice", "invoices"))),
]
_SPECIFIC_OVER_REQUIREMENT = ("offer", "onboarding", "po_sow", "start_confirmation")
_SUBJECT_OVER_BODY_REQUIREMENT = ("submission", "rtr", "rate_confirmation", "interview")


def _types_matching(text: str) -> list[str]:
    return [name for name, pat in _TYPE_PATTERNS if pat.search(text)]


def doc_type_of(subject: str, own_text: str, *, newsletter: bool) -> str:
    """The email's type, from its subject and its own text (never the quoted text)."""
    subj = norm(strip_subject_prefixes(subject or ""))
    own = norm(own_text or "")
    both = f"{subj}\n{own}"
    if _TYPE_PATTERNS[0][1].search(both):
        return "hotlist"
    # Recruiting threads keep their first subject ("RE: Submission - Ravi - Java") to the end, so a placement
    # stated in the email's own words outranks every pattern below.
    if _strong("start", own):
        return "start_confirmation"
    placed = [m.group(0) for m in _STRONG_RE["placed"].finditer(own)]
    if placed:
        return "po_sow" if any(_PO_CUE.search(p) for p in placed) else "start_confirmation"
    if _strong("offer_accepted", own) or _strong("offer", own):
        return "offer"
    if _ONBOARDING.search(own):
        return "onboarding"
    found = _types_matching(both)
    if not found:
        return "newsletter" if newsletter else "other"
    first = found[0]
    if first == "requirement":
        specific = [t for t in found if t in _SPECIFIC_OVER_REQUIREMENT]
        if specific:
            return specific[0]
        # A submission whose body mentions "the below requirement" is still a submission when its subject says so.
        in_subject = _types_matching(subj)
        if "requirement" not in in_subject:
            for t in in_subject:
                if t in _SUBJECT_OVER_BODY_REQUIREMENT:
                    return t
    return first


# ---------------------------------------------------------------------------------------------------------
# Names

# Skill words that are also common given names or surnames ("Ruby", "Sarah Jenkins") never block a name.
_NAMES_ALSO_SKILLS = frozenset({"ruby", "julia", "ada", "crystal", "dart", "cassandra", "hana", "dell", "jenkins",
                                "sharp", "power", "juniper", "cypress", "django", "fiori", "perl", "kafka", "scala"})
_TITLE_WORDS = frozenset({
    "developer", "developers", "engineer", "engineers", "analyst", "consultant", "consultants", "manager", "lead",
    "architect", "admin", "administrator", "tester", "recruiter", "recruiters", "sr", "jr", "senior", "junior",
    "principal", "staff", "intern", "specialist", "director", "owner", "scrum", "master", "programmer",
    "coordinator", "associate", "executive", "officer", "head", "vp", "president", "ceo", "cto", "cfo", "hr",
    "talent", "acquisition", "account", "sales", "team", "department", "support", "desk", "operations",
})
_COMPANY_WORDS = frozenset({
    "inc", "llc", "ltd", "corp", "corporation", "bank", "health", "healthcare", "solutions", "technologies",
    "systems", "services", "group", "partners", "staffing", "consulting", "labs", "global", "company", "co",
    "technology", "tech", "software", "infotech", "infosystems", "it", "international", "enterprises",
})
_HEADINGS = frozenset({
    "resume", "cv", "curriculum", "vitae", "summary", "profile", "professional", "objective", "experience",
    "education", "skills", "contact", "references", "certifications", "certification", "projects", "project",
    "technical", "career", "employment", "history", "work", "personal", "details", "name", "phone", "email",
    "mobile", "address", "linkedin", "page", "confidential", "updated", "final", "copy", "draft", "version",
})
_LOCATION_WORDS = frozenset({"remote", "onsite", "on-site", "hybrid", "usa", "us", "city", "state", "street",
                             "avenue", "suite", "road", "drive", "floor", "county", "united", "states", "america"})
# State names that are not also common given names or surnames; multi-word states are checked as phrases.
_STATES = frozenset({
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
    "hawaii", "idaho", "illinois", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland",
    "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "nebraska", "nevada", "ohio", "oklahoma",
    "oregon", "pennsylvania", "tennessee", "texas", "utah", "vermont", "wisconsin", "wyoming",
})
# Virginia, Georgia, Washington, Montana and Indiana are left out: they are also given names or surnames.
_STATE_PHRASES = ("new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota",
                  "rhode island", "south carolina", "south dakota", "west virginia")
# Two-letter codes; DE, LA, MA and AL are left out because they are also name particles and surnames.
_STATE_CODES = frozenset({
    "ak", "az", "ar", "ca", "co", "ct", "fl", "ga", "hi", "id", "il", "in", "ia", "ks", "ky", "me", "md", "mi",
    "mn", "ms", "mo", "mt", "ne", "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok", "or", "pa", "ri", "sc",
    "sd", "tn", "tx", "ut", "vt", "va", "wa", "wv", "wi", "wy", "dc",
})
# April, May, June and August are left out: they are also given names, and dates always hold digits.
_MONTHS_DAYS = frozenset({
    "january", "february", "march", "july", "september", "october", "november", "december", "jan", "feb", "mar",
    "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday", "mon", "tue", "tues", "wed", "thu", "thur", "thurs", "fri", "sat", "sun",
})


def _skill_tokens() -> set[str]:
    out: set[str] = set()
    for s in skills.TAXONOMY:
        if s.needs_context:
            continue
        for text in (s.label, *s.aliases):
            out.update(w for w in re.findall(r"[^\W_]+", skills.normalize_symbols(text)) if len(w) >= 2)
    return out - _NAMES_ALSO_SKILLS


NAME_STOPWORDS: frozenset[str] = frozenset(
    _skill_tokens() | _TITLE_WORDS | _COMPANY_WORDS | GENERIC_SUBJECT_WORDS | _HEADINGS | _LOCATION_WORDS
    | _STATES | _STATE_CODES | _MONTHS_DAYS
)

_NAME_TOKEN = re.compile(r"^[^\W\d_][^\W\d_'’.-]*(?:['’-][^\W\d_]+)*\.?$")
_PARTICLES = frozenset({"de", "da", "del", "della", "der", "den", "van", "von", "la", "le", "di", "du", "dos",
                        "das", "bin", "al", "el", "ter"})
_CREDENTIAL = re.compile(r",\s*(?:[A-Z]{2,6}|Ph\.?D|M\.?S|M\.?B\.?A|B\.?S|B\.?Tech|M\.?Tech)\.?(?:\s*,\s*[A-Z]{2,6})*\s*$")
_FILENAME_SPLIT = re.compile(r"[_\-.\s()\[\]]+|(?<=[a-z])(?=[A-Z])")


def _clean_token(t: str) -> str:
    return t.rstrip(".").replace("’", "'")


def _rejected(tokens: list[str]) -> bool:
    low = [re.sub(r"['.-]", "", t).casefold() for t in tokens]
    if any(t in NAME_STOPWORDS for t in low):
        return True
    joined = " ".join(low)
    return any(re.search(rf"(?<!\w){p}(?!\w)", joined) for p in _STATE_PHRASES)


def _from_filename(filename: str) -> str | None:
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    words = [w for w in _FILENAME_SPLIT.split(stem) if w]
    picked: list[str] = []
    for w in words:
        if any(ch.isdigit() for ch in w) or not w.isalpha():
            if picked:
                break
            continue
        if w.casefold() in NAME_STOPWORDS:
            if picked:
                break
            continue
        picked.append(w[:1].upper() + w[1:].lower() if w.isupper() or w.islower() else w)
        if len(picked) == 3:
            break
    if len(picked) < 2:
        return None
    return name_like(" ".join(picked))


def name_like(s: str, *, filename: str = "") -> str | None:
    """A cleaned "First Last" when `s` looks like a person's name: 2-4 words, each starting with a capital
    letter, no digits, no @, and none of them a skill, job title, company word, heading, place, month or
    weekday. ALL-CAPS input is title-cased first, and "Last, First" becomes "First Last". With an empty `s`,
    the name is taken from the words of `filename` instead ("Ravi_Kumar_Java.pdf" -> "Ravi Kumar")."""
    s = (s or "").strip()
    if not s:
        return _from_filename(filename) if filename else None
    if len(s) > 80 or "@" in s or any(ch.isdigit() for ch in s):
        return None
    s = title_case_caps(" ".join(s.split()))
    s = _CREDENTIAL.sub("", s).strip(" ,;:|-–—\"'()")
    if s.count(",") == 1:
        last, first = (p.strip() for p in s.split(","))
        if first and last and len(first.split()) <= 2 and len(last.split()) <= 2:
            s = f"{first} {last}"
    if "," in s:
        return None
    tokens = s.split()
    if not 2 <= len(tokens) <= 4:
        return None
    for i, t in enumerate(tokens):
        if 0 < i < len(tokens) - 1 and t in _PARTICLES:
            continue
        if not _NAME_TOKEN.match(t) or not t[0].isupper():
            return None
    if not any(sum(ch.isalpha() for ch in t) >= 2 for t in tokens):
        return None
    if _rejected(tokens):
        return None
    return " ".join(_clean_token(t) for t in tokens)


def filename_bonus(name: str, filename: str) -> int:
    """2 when every word of the name also appears in the file name ("Ravi_Kumar_Java.pdf"), else 0."""
    if not name or not filename:
        return 0
    words = {w.casefold() for w in _FILENAME_SPLIT.split(filename) if w}
    tokens = [t.casefold().rstrip(".") for t in name.split() if len(t.rstrip(".")) >= 2]
    return 2 if tokens and all(t in words for t in tokens) else 0


def generic_subject(subject: str) -> bool:
    """True when every word of the subject (after RE:/FW:) is a generic word such as "Resume" or "Hi"."""
    words = re.findall(r"[^\W_]+", norm(strip_subject_prefixes(subject or "")))
    return all(w in GENERIC_SUBJECT_WORDS for w in words)


__all__ = ["EVENTS", "PLACED_EVENTS", "PLACED_OR_WORKING", "EVENT_RANK", "STRONG_CUES", "WEAK_CUES", "CONFIRM_WORDS", "DOC_TYPES",
           "PLACEMENT_TYPES", "EVENT_DOC_TYPES", "cues_in", "event_cue_ok", "doc_type_of", "NAME_STOPWORDS",
           "name_like", "filename_bonus", "generic_subject"]
