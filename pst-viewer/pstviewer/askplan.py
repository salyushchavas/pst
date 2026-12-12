"""Understanding a question: quick routes (no AI), the PLAN call and its validation, a rules fallback,
counts about the mailbox for the PLAN prompt, and the "What I understood" chips."""

from __future__ import annotations

import calendar
import difflib
import json
import re
import sqlite3
from datetime import date
from typing import Callable

from . import prompts, skills
from .aitypes import BadOutput, ChatRequest, ChatResult, OutputTruncated, Refused, RequestTooLarge
from .askstore import Plan
from .cues import EVENTS, PLACED_EVENTS
from .llm import estimate_tokens
from .search import _fts_term
from .textutil import PHONE_RE, emails_in, loose, norm, norm_phone

PLAN_MAX_OUTPUT = 2000
MAX_COLUMNS = 10
MAX_SKILL_WORDS = 5
MAX_EXTRA_TERMS = 5
RULES_ASSUMPTION = "Understood with simple rules"

# "unsupported" is no longer chosen: older stored plans and a model that still says it are read as "answer".
ROUTES = ("table", "directory", "person", "mails", "answer", "unsupported")
ROW_KINDS = ("candidate", "event", "requirement", "person_event", "mail")
DIRECTIONS = ("sent", "received", "any")

DEFAULT_COLUMNS: dict[str, tuple[str, ...]] = {
    "candidate": ("candidate_name", "technology", "event", "event_date", "end_client", "vendor", "rate"),
    "event": ("candidate_name", "technology", "event", "event_date", "end_client", "vendor", "rate"),
    "requirement": ("job_title", "technology", "end_client", "vendor", "location", "rate", "event_date"),
    "person_event": ("event_date", "event", "vendor", "end_client", "job_title", "rate", "location"),
}

EVENT_LABELS = {
    "requirement": "requirement", "submitted": "submitted", "interview": "interview", "offer": "offer",
    "offer_accepted": "offer accepted", "placed": "placed", "start": "started", "end": "ended",
    "rejected": "rejected", "withdrawn": "withdrawn", "other": "other",
}

# Single words too broad to search on their own (an extra term like "developer" matches half the mailbox), and
# the question's own words for people ("java devs", "the guys we placed"): never a skill word, term or company.
_BROAD_TERMS = frozenset({
    "developer", "developers", "engineer", "engineers", "consultant", "consultants", "analyst", "analysts",
    "manager", "lead", "architect", "admin", "administrator", "tester", "recruiter", "candidate", "candidates",
    "resume", "resumes", "job", "jobs", "role", "roles", "position", "positions", "placement", "placements",
    "placed", "submission", "submissions", "requirement", "requirements", "opening", "openings", "contract",
    "senior", "junior", "sr", "jr", "it", "software", "remote", "onsite", "hybrid",
    "dev", "devs", "guy", "guys", "folk", "folks", "people", "person", "persons", "resource", "resources",
    "contractor", "contractors", "programmer", "programmers", "employee", "employees", "staff", "talent",
})


def is_broad(term) -> bool:
    """A word too general to search for, or the question's own word for people ("devs", "folks")."""
    return isinstance(term, str) and (loose(term) in _BROAD_TERMS or norm(term) in _BROAD_TERMS)


_DIRECTORY = re.compile(r"\b(everyone|everybody|all (?:the )?(?:contacts|people|companies|vendors|clients)|"
                        r"directory|who is in this mailbox|who'?s in this mailbox)\b", re.I)
# Words that make a question a table question even when it also says "everyone" or "all people".
_TABLE_WORDS = re.compile(r"\b(plac\w*|submi\w*|interview\w*|offer\w*|start\w*|join\w*|onboard\w*|hired|"
                          r"requirement\w*|req|reqs|rate|rates|resume\w*|skill\w*)\b", re.I)
# Words that make a question with nothing else to look for still a question about this mailbox's people ("list
# all candidates with rates"): without one of them, a rules plan with no skill, company, event, date or person
# is not a mailbox question ("what is the capital of France?") and must not read the whole mailbox.
_LISTING_WORDS = re.compile(r"\b(candidates?|consultants?|people|persons?|everyone|everybody|anyone|anybody|"
                            r"folks?|guys?|list|all|every|developers?|devs?|engineers?|vendors?|clients?|"
                            r"recruiters?|contractors?|resources?|talent|hires?|bench)\b", re.I)
RULES_NOTHING = ("The simple rules found nothing to look for in the emails (a skill, company, event, date, person, "
                 "email address or phone number).")
_PERSON_WORDS = re.compile(r"\b(who\s+is|who's|tell\s+me\s+(?:everything\s+)?about|everything\s+about|"
                           r"what\s+do\s+(?:we|you|i)\s+know\s+about|know\s+about|all\s+about|about|history\s+"
                           r"(?:of|with)|timeline|profile\s+of|details\s+(?:of|on|for)|info(?:rmation)?\s+"
                           r"(?:on|about))\b", re.I)
_PERSON_NAME = re.compile(r"^\s*(?:who\s+is|who's|tell\s+me\s+(?:everything\s+)?about|everything\s+about|"
                          r"what\s+do\s+(?:we|you|i)\s+know\s+about)\s+(.+?)[\s?.!]*$", re.I)
_MADE_UP = re.compile(r"(?i)\b(?:fictional|fictitious|made[- ]up|make[- ]up|invent(?:ed|ing|s)?|fake[ds]?|"
                      r"fabricat(?:ed|es|ing|ion)|placeholder|dummy|hypothetical|imaginary|pretend(?:ed|ing)?)\b")
NOTHING_MADE_UP = "Only what the emails say is shown: nothing is made up."
_YEAR = re.compile(r"\b(19[89]\d|20\d\d)\b")
_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
_MONTH_WORD = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|" \
              r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_RANGE_SEP = r"\.?\s*(?:-|–|to|through|thru|until|till)\s*"
_MONTH_RANGE = re.compile(r"(?<![a-z])" + _MONTH_WORD + _RANGE_SEP + _MONTH_WORD + r"(?![a-z])"
                          r"(?:,?\s*(19[89]\d|20\d\d))?", re.I)
_MONTH_BETWEEN = re.compile(r"(?i)\bbetween\s+" + _MONTH_WORD + r"\s+and\s+" + _MONTH_WORD + r"(?![a-z])"
                            r"(?:,?\s*(19[89]\d|20\d\d))?")
_ONE_MONTH = re.compile(r"\b(?:in\s+)?" + _MONTH_WORD + r"\b(?:,?\s*(19[89]\d|20\d\d))?", re.I)
_MONTH_AT = re.compile(r"(?<![a-z])" + _MONTH_WORD + r"(?![a-z])", re.I)
# What makes a month word a date ("in May", "since March", "mid-June", "Jan to Jun", "Mar 5", "5th of March"),
# and not the verb "may" or a first name ("Jan Novak").
_DATE_WORD_BEFORE = re.compile(r"(?i)\b(?:in|of|during|since|from|to|until|till|through|thru|between|before|"
                               r"after|early|mid|late)[\s-]+$")
_RANGE_BEFORE = re.compile(r"(?i)(?<![a-z])" + _MONTH_WORD + _RANGE_SEP + r"$")
_RANGE_AFTER = re.compile(_RANGE_SEP + _MONTH_WORD + r"(?![a-z])", re.I)
_DAY_AFTER = re.compile(r"(?:\.?\s*|[-/])\d{1,2}(?:st|nd|rd|th)?(?!\d)", re.I)
_DAY_BEFORE = re.compile(r"(?i)(?<!\d)\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?$")
# Part of a month ("mid-March", "first two weeks of March", "end of May"): never widened to the whole month.
_PART_OF_MONTH = re.compile(r"(?i)\b(?:weeks?|days?|mid|early|late|half|(?:beginning|end|start)\s+of)\b")
# "'24" is a year; a quoted count is not ("'10+ years'", "'15%", "'20 yrs", "'10'").
_QUOTED_YEAR = r"(?<![\w'’])['’](\d{2})\b(?!['’]|\s*(?:\+|%|(?:-\s*)?(?:years?|yrs?|yoe|months?|mos?|weeks?|" \
               r"days?|hours?|hrs?|plus|k)\b))"
# A year written in any form: "2024", "Mar2024", "FY24", "March '24" ("Mar-24": see _month_nn_years).
_WRITTEN_YEAR = re.compile(r"(?i)(?<!\d)(?:19[89]\d|20\d\d)(?!\d)|" + _QUOTED_YEAR + r"|\bfy\s*['’]?\d{2}\b")
_MONTH_NN = re.compile(r"(?i)(?<![a-z])" + _MONTH_WORD + r"\.?([-/'’])(\d{2})(?![\d/-])")
# The other side of a month-day range ("Mar-1 to", "to Mar-5", "to 9"): a one-digit or zero-padded day.
_DAY_SIDE = r"(?<![\w/-])(?:" + _MONTH_WORD + r"\.?[-/\s]?)?0?[1-9](?![\d/])"
_DAY_RANGE_BEFORE = re.compile(r"(?i)" + _DAY_SIDE + _RANGE_SEP + r"$")
_DAY_RANGE_AFTER = re.compile(r"(?i)" + _RANGE_SEP + _DAY_SIDE)
# A month the request starts from and leaves open ("since March", "from May", "after June", "March onwards"),
# never a range ("from March to June", "from Mar-1 to Mar-15").
_OPEN_MONTH = re.compile(r"(?i)\b(?:since|from|after|starting(?:\s+(?:in|from))?)\s+(?:(?:early|mid|late)[\s-]+)?"
                         + _MONTH_WORD + r"(?![a-z])(?!(?:[-/.\s]*\d{1,2}(?:st|nd|rd|th)?)?" + _RANGE_SEP + r"\w)|"
                         r"(?<![a-z])" + _MONTH_WORD + r"\s+(?:onwards?|forward)\b")
# Dates said relative to now: "last year", "this month", "past 6 months", "3 weeks ago", "recent", "ytd".
_RELATIVE = re.compile(r"(?i)\b(?:last|this|next|previous|past|prior|coming)\s+(?:\d+\s+|few\s+|couple\s+(?:of\s+)?)?"
                       r"(?:years?|yrs?|months?|quarters?|weeks?|days?)\b|\bago\b|\brecent(?:ly)?\b|\blately\b|"
                       r"\bytd\b|\byear[- ]to[- ]date\b|\btoday\b|\byesterday\b|\b(?:last|this|next)\s+" + _MONTH_WORD +
                       r"(?![a-z])")
# A client or vendor named after one of these words ("at Northwind", "thru larkspur", "for client Contoso").
_COMPANY_CUE = re.compile(r"(?i)\b(at|with|for|via|through|thru|clients?|customers?|vendors?)\s+"
                          r"(?:(?:the|our|end|prime|client|vendor)\s+)*")
# Cue words that also introduce a skill ("for Java", "with Spring"), a pay or visa term ("with C2C rates", "for W2
# roles"), a quarter ("for Q1 2024") or a person ("for Dana"): after them a name is a company only when this
# mailbox writes it, or when "client" or "vendor" says so ("for client Contoso").
_SOFT_CUES = frozenset({"with", "for"})
# Pay, tax, visa and calendar words: never a client, a vendor or a skill, whatever cue comes before them.
_NOT_A_NAME = re.compile(r"(?i)^(?:c2c|c2h|corp(?:-to-corp)?|w-?2|1099|h-?1-?b?|h4|opt|cpt|ead|gc|green|l-?1|tn|"
                          r"stem|usc|citizens?|q[1-4]|h[12]|fy\d*|ytd|mtd|eod|eow|asap)$")
_CAPITALISED = re.compile(r"[A-Z][\w&.'-]*(?:[ \t]+(?:[A-Z][\w&.'-]*|&)){0,3}")
_LOWER_WORDS = re.compile(r"[a-z0-9][\w&.'-]*(?:[ \t]+[a-z0-9][\w&.'-]*){0,2}")
# A name is written as a client or vendor when one of these words comes before it ("at Northwind", "for client
# Contoso", "via Larkspur", "joined Northwind", "placed in Contoso") or after it ("Northwind's", "Contoso client",
# "Contoso as the end client"); a role or skill word after it makes it the skill again ("Guidewire developers",
# "with Salesforce experience").
_AS_COMPANY_BEFORE = re.compile(r"\b(?:at|for|with|via|through|thru|from|to|by|client|clients|customer|customers|"
                                r"vendor|vendors|join(?:s|ed|ing)?|(?:placed|working|worked|works|deployed|"
                                r"onboarded|started|joined)\s+in(?:to)?)\s+"
                                r"(?:(?:the|our|end|prime|client|vendor)\s+)*$")
_AS_COMPANY_AFTER = re.compile(r"(?:'s|’s|\s+(?:client|clients|customer|customers|vendor|vendors|account)|"
                               r"\s+(?:as|is|was)\s+(?:(?:the|an?|our)\s+)?(?:(?:end|prime)\s+)?"
                               r"(?:client|customer|vendor))\b")
_AS_SKILL_AFTER = re.compile(r"\s+(?:developers?|devs?|engineers?|consultants?|architects?|analysts?|admins?|"
                             r"administrators?|programmers?|testers?|leads?|specialists?|experts?|resources?|"
                             r"roles?|positions?|jobs?|openings?|requirements?|reqs?|resumes?|experience|skills?|"
                             r"projects?|certifi\w*)\b")
_EACH = re.compile(r"\b(each|every|all)\b", re.I)
_SUB_OR_INT = re.compile(r"\b(submission\w*|submitted|submit\w*|interview\w*)\b", re.I)
_RULE_EVENTS: tuple[tuple[re.Pattern, tuple[str, ...]], ...] = (
    (re.compile(r"\b(plac(?:e|ed|ing|ements?)|hired|onboard\w*)\b", re.I), tuple(sorted(PLACED_EVENTS))),
    (re.compile(r"\b(start(?:ed|s|ing)?|join(?:ed|s|ing)?)\b", re.I), ("start",)),
    (re.compile(r"\b(submission\w*|submitted|submit\w*)\b", re.I), ("submitted",)),
    (re.compile(r"\binterview\w*\b", re.I), ("interview",)),
    (re.compile(r"\boffers?\b", re.I), ("offer", "offer_accepted")),
    (re.compile(r"\b(requirement\w*|job openings?|openings?|reqs?)\b", re.I), ("requirement",)),
)


# --------------------------------------------------------------------------------------------- columns

def _label(field: str) -> str:
    return prompts.FIELD_LABELS.get(field, field.replace("_", " ").capitalize())


def build_columns(row_kind: str, wanted: list[tuple[str, str]]) -> list[dict]:
    """Visible columns for the fields the user wanted (deduped by field, at most 10; the row kind's defaults
    when none are usable), then every other standard field as a hidden column, so "add rate" is instant."""
    cols: list[dict] = []
    seen: set[str] = set()
    for field, label in wanted:
        if field not in prompts.FIELDS or field in seen or len(cols) >= MAX_COLUMNS:
            continue
        seen.add(field)
        label = _clean(label, 40) or _label(field)
        cols.append({"key": field, "label": label, "field": field, "hidden": False})
    if not cols:
        for field in DEFAULT_COLUMNS.get(row_kind, DEFAULT_COLUMNS["candidate"]):
            seen.add(field)
            cols.append({"key": field, "label": _label(field), "field": field, "hidden": False})
    for field in prompts.STANDARD_FIELDS.get(row_kind, prompts.STANDARD_FIELDS["candidate"]):
        if field not in seen:
            seen.add(field)
            cols.append({"key": field, "label": _label(field), "field": field, "hidden": True})
    return cols


def _clean(text, limit: int) -> str:
    """A short single-line string from model or user text."""
    if not isinstance(text, str):
        return ""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:limit].strip()


# --------------------------------------------------------------------------------------------- quick routes

def _empty_plan(route: str, row_kind: str, row_definition: str, columns: list[dict], *, source: str,
                person: str | None = None, date_meaning: str = "event") -> Plan:
    return Plan(route=route, row_kind=row_kind, row_definition=row_definition, columns=columns, skills=[],
                skill_words=[], skill_meaning="any", events=[], event_filter_required=False, date_from=None,
                date_to=None, date_meaning=date_meaning, person=person, company=None, extra_terms=[],
                assumptions=[], note=None, source=source)


# Words that narrow a list of everyone ("everyone except acmetalent", "all people who work at bluepeak", "everyone
# sorted by company"): the list is built, then those words are its first change (one REFINE call).
_IN_MAILBOX = re.compile(r"(?i)\b(?:who\s+is|who'?s|that\s+(?:is|are))\s+in\s+(?:this|my|our|the)\s+mailbox\b|"
                         r"\bin\s+(?:this|my|our|the)\s+(?:mailbox|pst|file|inbox|e-?mails?)\b|\bhere\b")
_NARROWS = re.compile(r"(?i)\b(?:except|excluding|exclude|but|other\s+than|apart\s+from|aside\s+from|without|not|no|"
                      r"only|just|from|at|who|whom|whose|that|which|named|called|work(?:s|ed|ing)?|based|located|"
                      r"with\s+(?:a|an|no|any|at\s+least|more|less|over|under)|over|under|more|less|fewer|most|least|"
                      r"top|newest|oldest|latest|recent(?:ly)?|sort(?:ed)?|order(?:ed)?|by)\b|@")


def directory_narrows(request: str) -> bool:
    """A question for everyone in the mailbox that also says which of them, or in what order."""
    return bool(_NARROWS.search(_IN_MAILBOX.sub(" ", _DIRECTORY.sub(" ", request or ""))))


def directory_plan(request: str) -> Plan:
    """The plan of an "Everyone in this mailbox" ask (no AI)."""
    from .people import directory_columns     # people sits above askplan in the import order
    return _empty_plan("directory", "candidate", "one person or company in this mailbox",
                       directory_columns(request), source="quick", date_meaning="email")


def person_plan(person: str, *, source: str = "quick") -> Plan:
    """The plan of a question about one person (by email address, or by name after PLAN or the rules)."""
    return _empty_plan("person", "person_event", f"one event about {person}"[:200],
                       build_columns("person_event", []), source=source, person=person)


def quick_route(request: str, *, today: date | None = None, stats: dict | None = None) -> Plan | None:
    """Directory, mail-list and email-address person questions, answered without the PLAN call. `today` and
    `stats` (mailbox_stats) read the dates of a mail list; without them a month named alone is this year's."""
    text = request or ""
    if _DIRECTORY.search(text) and not _TABLE_WORDS.search(text) and not skills.scan(text):
        return directory_plan(text)
    found = mails_request(text)
    if found is not None:
        return mails_plan_for(text, found, today=today, stats=stats)
    addresses = emails_in(text)
    if len(addresses) == 1:
        rest = re.sub(re.escape(addresses[0]), " ", text, flags=re.I)     # emails_in gives the address in lower case
        rest_words = re.findall(r"[A-Za-z]+", rest)
        if _PERSON_WORDS.search(rest) or len(rest_words) <= 3:
            return person_plan(addresses[0])
    return None


# --------------------------------------------------------------------------------------------- mail lists
# "How many emails did we send to rhea@bluepeak.com, list them", "emails from Bob about the invoice in March":
# the emails themselves, counted and listed from their headers (mails.py), with no AI.
_MAIL_NOUN = r"(?:e-?mails?|mails?|messages?|correspondence|threads?)"
_MAILS = re.compile(r"(?i)\b(?:how\s+many|number\s+of|count(?:\s+(?:of|the|all))?|total|list|show|give\s+me|"
                    r"find|get|pull|export|print|all|every)\b[\w\s,'-]{0,40}?\b" + _MAIL_NOUN + r"\b"
                    r"|\b" + _MAIL_NOUN + r"\s+(?:(?:we|i|you)\s+)?(?:sent|send|received|got|exchanged|from|to|with|"
                    r"by|between|about|regarding|mentioning)\b"
                    r"|\b(?:did|have|has)\s+(?:we|i|you|he|she|they|\S+@\S+|[A-Za-z]+)\s+(?:sent|send|"
                    r"e-?mail(?:ed)?|mail(?:ed)?|written|wrote)\b")
# "candidates with their emails", "an email address column": the email address, not emails
_PEOPLE_NOUN = r"(?:vendors?|recruiters?|candidates?|clients?|contacts?|consultants?|people|employees?|customers?|" \
               r"managers?|leads?|everyone|everybody|partners?|suppliers?)"
_NOT_MAILS = re.compile(r"(?i)\b(?:their|his|her|with(?:\s+their)?|and)\s+e-?mails?\b(?!\s+(?:from|to|sent|received))|"
                        r"\be-?mail\s+(?:address(?:es)?|ids?|columns?)\b|"
                        # "the emails of all recruiters", "every vendor email": their addresses
                        r"\be-?mails?\s+(?:of|for)\s+(?:(?:all|every|each|the|our|my)\s+){0,3}" + _PEOPLE_NOUN + r"\b|"
                        r"\b" + _PEOPLE_NOUN + r"(?:'s?)?\s+e-?mails?\b(?!\s+(?:from|to|sent|received|about|we|i)\b)")
# "write an email to my boss" asks for a new email, which Ask does not write
_COMPOSE = re.compile(r"(?i)^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:write|draft|compose|reply|forward|"
                      r"answer|respond)\b")
_SENT = re.compile(r"(?i)\b(?:we|i|us|our\s+side)\s+(?:have\s+|had\s+|ever\s+)?(?:sent|send|wrote|written|"
                   r"e-?mail(?:ed)?|mailed|replied|messaged)\b|\b(?:sent|send|wrote|mailed|e-?mailed)\s+to\b|\bto\s+(?=\S+@)|"
                   r"\b(?:outgoing|outbox|sent\s+items)\b")
_RECEIVED = re.compile(r"(?i)\b(?:received|receive|got|incoming|inbox)\b|\b(?:we|i)\s+(?:ever\s+)?get\b|\b(?:from|by)\s+(?=\S+@)|"
                       r"\b(?:sent|wrote|e-?mailed)\s+(?:us|me)\b|\bdid\s+(?!we\b|i\b|you\b)\S+\s+(?:send|e-?mail|write)\b")
_ABOUT = re.compile(r"(?i)\b(?:about|regarding|re:?|mentioning|containing|with\s+(?:the\s+)?(?:subject|words?|"
                    r"phrase))\s+(?:the\s+)?[\"'“]?(.+?)[\"'”]?(?=\s+(?:from|to|with|by|in|since|before|after|"
                    r"between|during|on|last|this|sent|received|and\s+(?:list|show|make|give|put|export))\b|"
                    r"\s*[?.!,;]|$)")
# Who the emails were with, named rather than written as an address: "sent to Rhea Castellan", "from northwind",
# "did dana send". Up to three words, stopping at a word that is not part of a name.
_WHO_CUE = re.compile(r"(?i)(?=\b(to|from|with|by|between)\s+((?:[A-Za-z][\w.'&-]*\s*){1,3}))")
# words that end a name typed before them ("from rhea newest first", "to selma ordered by date", "dana to rhea")
_NAME_END = frozenset("""
to from with by cc bcc newest oldest first latest earliest recent recently ordered sorted sort order date dates
please only ascending descending asc desc sent received subject subjects listed list since until till during
""".split())
# "emails between me and Selma": with Selma, both ways
_BETWEEN_US = re.compile(r"(?i)\bbetween\s+(?:me|us|myself|ourselves)\s+and\s+([A-Za-z][\w.'-]*(?:\s+[A-Z][\w.'-]*)?)")
# "emails from me to Rhea", "sent from us": ours
_FROM_US = re.compile(r"(?i)\b(?:from|by)\s+(?:me|us|myself|our\s+side)\b")
_DID_WHO = re.compile(r"(?i)\bdid\s+([A-Za-z][\w.'-]+)\s+(?:send|e-?mail|mail|write)\b")
# "how many times did we email Selma", "have I written to Rhea Castellan": who we wrote to
_WE_WROTE = re.compile(r"(?i)\b(?:we|i)\s+(?:ever\s+|have\s+|had\s+)?(?:e-?mail(?:ed)?|mail(?:ed)?|messag(?:e|ed)|"
                       r"(?:wrote|written)\s+to)\s+([A-Za-z][\w.'-]+(?:\s+[A-Z][\w.'-]+){0,2})")
# "the messages Rhea sent about Guidewire": who sent them (a capitalised name)
_THEY_SENT = re.compile(r"(?i:\b" + _MAIL_NOUN + r")\s+(?:that\s+)?([A-Z][\w.'-]*(?:\s+[A-Z][\w.'-]*){0,2})\s+"
                        r"(?:has\s+|had\s+)?(?:sent|wrote|e-?mailed|forwarded)\b")
# "show emails rhea sent": one name typed in lower case
_THEY_SENT_LOW = re.compile(r"(?i)\b" + _MAIL_NOUN + r"\s+(?:that\s+)?([a-z][\w.'-]*)\s+(?:has\s+|had\s+)?"
                            r"(?:sent|wrote|e-?mailed|forwarded)\b")
_NOT_SENDER = frozenset("were was been being have has had already just ever never also still not who which "
                        "someone they she he".split())
# "did Ben send the contract": what was sent, searched as words
_DID_WHAT = re.compile(r"(?i)\bdid\s+\S+\s+(?:ever\s+)?(?:send|e-?mail|mail|write|forward)\s+(?:us\s+|me\s+)?(.{1,120})$")
_NOT_NAME = frozenset("""
the a an us me our we i you them him her his their they it this that these those my your all any every each
she he hers theirs myself ourselves
everyone everybody anyone anybody someone people person candidate candidates client clients vendor vendors
team teams company companies customer customers recruiter recruiters subject subjects words word phrase
attachment attachments email emails mail mails message messages thread threads inbox outbox folder folders
today yesterday week weeks month months year years last this next since before after during between until in on
at of for and or but about regarding mentioning containing please list them show give make export pdf excel csv
word sheet file how many much total count number send sent received got who what when where which why
""".split())
_RELATIVE_SPAN = re.compile(r"(?i)\b(today|yesterday|this\s+week(?!\s+of\b)|last\s+week(?!\s+of\b)|"
                            r"this\s+month(?!\s+of\b)|last\s+month(?!\s+of\b)|"
                       r"(?:last|past)\s+(\d{1,3})\s+(days?|weeks?|months?))\b")


def mails_request(text: str) -> dict | None:
    """{"person", "direction", "terms"} when the question asks for emails themselves (counted or listed by who
    sent them, to whom, when or with what words), else None. Pure text: names are matched later (mails.py)."""
    text = text or ""
    if not _MAILS.search(text) or _NOT_MAILS.search(text) or _COMPOSE.match(text):
        return None
    addresses = emails_in(text)
    if len(addresses) > 1 or (not addresses and (_TABLE_WORDS.search(text) or skills.scan(text))):
        # "list candidates we submitted by email", "Java emails": rows read from what the emails say
        return None
    sent, received = bool(_SENT.search(text)), bool(_RECEIVED.search(text))
    rest = re.sub(r"\S+@\S+", " ", text)
    person = addresses[0] if addresses else None
    they = None if person else (_THEY_SENT.search(rest) or _THEY_SENT_LOW.search(rest))
    if they and they.group(1).split()[0].lower() not in _NOT_NAME | _NOT_SENDER \
            and not they.group(1).lower().endswith("ly"):
        person, sent, received = they.group(1), False, True
    if not person:
        we = _WE_WROTE.search(rest)
        if we and we.group(1).split()[0].lower() not in _NOT_NAME:
            person, sent, received = _name_words(we.group(1)), True, False
    if not person:
        person, cue = _named_cue(rest)
        # "emails from Bob", "everything we got by Rhea": theirs; "emails to Selma", "from me to Rhea": ours
        if _FROM_US.search(rest) and cue != "between":
            sent, received = True, False
        elif cue == "between":
            sent = received = False
        elif person and not (sent or received):
            sent, received = cue == "to", cue in ("from", "by")
    direction = "sent" if sent and not received else "received" if received and not sent else "any"
    terms: list[str] = []
    m = _ABOUT.search(rest) or _DID_WHAT.search(rest)
    if m:
        named = {w.lower() for w in re.findall(r"[\w.'-]+", person or "")}
        terms = [t for t in _term_words(m.group(1), keep_broad=bool(person)) if t.lower() not in named]
    return {"person": person, "direction": direction, "terms": terms}


def _term_words(text: str, *, keep_broad: bool = False) -> list[str]:
    """The words to search for in "about the February invoice", "the signed contract". A word found in most
    emails ("contract") is kept only when the list is already narrowed to one person."""
    words = [w for w in re.findall(r"[\w#+.-]+", text) if len(re.sub(r"\W", "", w)) >= 3]
    words = [w.strip(".-") for w in words if w.lower() not in _RULE_STOP and w.lower() not in _NOT_NAME
             and w.lower() not in _NOT_TERMS and (keep_broad or not is_broad(w)) and not _YEAR.fullmatch(w)
             and not re.fullmatch(_MONTH_WORD, w.lower())]
    return _sanitised(words, 40, MAX_EXTRA_TERMS)


_NOT_TERMS = frozenset("anything something everything nothing ones one those these stuff things".split())


def _name_words(text: str) -> str:
    words = []
    for w in text.split():
        w = w.strip(".,;:!?'\"")
        if not w or w.lower() in _NOT_NAME or w.lower() in _RULE_STOP or w.lower() in _NAME_END \
                or _YEAR.fullmatch(w) or re.fullmatch(_MONTH_WORD, w.lower()):
            break
        words.append(w)
    return " ".join(words)[:80] or text.split()[0]


def _named_who(text: str) -> str | None:
    return _named_cue(text)[0]


def _named_cue(text: str) -> tuple[str | None, str]:
    """(a name the emails were with, the word before it: to, from, with, by, between; "did" for "did dana send")."""
    m = _DID_WHO.search(text)
    if m and m.group(1).lower() not in _NOT_NAME:
        return m.group(1), "did"
    m = _BETWEEN_US.search(text)
    if m and m.group(1).split()[0].lower() not in _NOT_NAME:
        return _name_words(m.group(1)), "between"
    for m in _WHO_CUE.finditer(text):
        words = []
        for w in m.group(2).split():
            w = w.strip(".,;:!?'\"")
            low = w.lower()
            if not w or low in _NOT_NAME or low in _RULE_STOP or low in _NAME_END or _YEAR.fullmatch(w) \
                    or re.fullmatch(_MONTH_WORD, low) or w.isdigit():
                break
            words.append(w)
        if words:
            return " ".join(words)[:80], m.group(1).lower()
    return None, ""


def relative_dates(text: str, today: date) -> tuple[date | None, date | None]:
    """"last month", "this week", "past 30 days", "today": dates rule_dates does not read."""
    m = _RELATIVE_SPAN.search(text or "")
    if not m:
        return None, None
    what = m.group(1).lower()
    if what == "today":
        return today, today
    if what == "yesterday":
        d = today.fromordinal(today.toordinal() - 1)
        return d, d
    if what.endswith("week") and m.group(2) is None:
        start = today.fromordinal(today.toordinal() - today.weekday())
        if what.startswith("last"):
            start = start.fromordinal(start.toordinal() - 7)
            return start, start.fromordinal(start.toordinal() + 6)
        return start, today
    if what.endswith("month") and m.group(2) is None:
        if what.startswith("last"):
            y, mo = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
            return date(y, mo, 1), date(y, mo, calendar.monthrange(y, mo)[1])
        return date(today.year, today.month, 1), today
    n = int(m.group(2))
    days = n * (1 if m.group(3).lower().startswith("day") else 7 if m.group(3).lower().startswith("week") else 30)
    return today.fromordinal(today.toordinal() - min(days, 3660)), today


def answer_plan(request: str, *, source: str = "rules") -> Plan:
    """A question answered in words from the best-matching emails (route "answer"): searched by its own words."""
    from .mails import mail_columns
    plan = _empty_plan("answer", "mail", "one email the answer quotes", mail_columns(), source=source,
                       date_meaning="email")
    plan.extra_terms = question_words(request)
    return plan


def mails_plan(person: str | None, *, direction: str = "any", date_from: str | None = None,
               date_to: str | None = None, terms: list[str] | None = None, company: str | None = None,
               source: str = "quick") -> Plan:
    """The plan of a list of emails (no AI). Its columns are mails.MAIL_COLUMNS."""
    from .mails import mail_columns      # mails sits above askplan in the import order
    plan = _empty_plan("mails", "mail", "one email", mail_columns(), source=source, person=person or None,
                       date_meaning="email")
    plan.direction = direction if direction in DIRECTIONS else "any"
    plan.date_from, plan.date_to = date_from, date_to
    plan.extra_terms = list(terms or [])
    plan.company = company
    return plan


def mails_plan_for(text: str, found: dict, *, today: date | None = None, stats: dict | None = None,
                   source: str = "quick") -> Plan:
    """A mail-list plan from mails_request's reading of the question, with its dates."""
    today, stats = today or date.today(), stats or {}
    d1, d2 = relative_dates(text, today)
    if not (d1 or d2):
        d1, d2 = rule_dates(text, today, stats)
        d1, d2, _ = fix_dates(d1, d2, text, stats)
    return mails_plan(found.get("person"), direction=found.get("direction") or "any",
                      date_from=d1.isoformat() if d1 else None, date_to=d2.isoformat() if d2 else None,
                      terms=found.get("terms") or [], source=source)


# --------------------------------------------------------------------------------------------- mail-list follow-ups
# A message typed after a list of emails, read against that list: "and in 2023?", "what about Selma?",
# "and the ones she sent us?", "only the ones about the invoice". Words are checked one by one (no nested
# repeats), so any typed text is read in a moment.
_FOLLOW_LEAN = frozenset("""
and also plus but what how about now then only just same instead too as well please pls ok okay so the a an
one ones those these them emails email mails mail messages message threads thread were was is are many much
how count number total show list give me us all any of in for to from with by were did does do have has had
there any get see before after previous prior preceding next following year month ones instead rather again
""".split())
_FOLLOW_RECEIVED = re.compile(r"(?i)\b(?:received|receive|got|incoming|inbox|repl(?:y|ies)|"
                              r"(?:who|wrote|written|sent|send|e-?mailed|mailed|replied)\s+(?:to\s+)?(?:us|me)|"
                              r"who\s+(?:wrote|sent|e-?mailed|replied)|"
                              r"(?:she|he|they|it)\s+(?:sent|send|wrote|write|e-?mailed|e-?mail|replied)|"
                              r"sent\s+(?:us|me|by)|"
                              r"(?:from|by)\s+(?:her|him|them)|(?:her|his|their)\s+(?:emails?|mails?|messages?|replies))\b")
_FOLLOW_SENT = re.compile(r"(?i)\b(?:we|i)\s+(?:sent|send|wrote|e-?mailed|mailed)\b|"
                          r"\b(?:sent|outgoing|outbox)\b(?!\s+(?:us|me|by)\b)|\b(?:to|for)\s+(?:her|him|them)\b")
_FOLLOW_ANY = re.compile(r"(?i)\b(?:both\s+ways|both\s+directions|either\s+way|any\s+direction|in\s+and\s+out|"
                         r"between\s+(?:me|us)\s+and|between\s+[\w.@'-]+(?:\s+[\w.@'-]+)?\s+and\s+(?:me|us)\b|"
                         r"sent\s+(?:and|or|&)\s+received|received\s+(?:and|or|&)\s+sent|both)\b")
# words that only place a date: dropped before looking for a name, words or a direction
_DATE_WORDS = re.compile(r"(?i)\b(?:(?:in|on|from|to|since|before|after|between|and|until|till|through|during|of|"
                         r"the|last|this|past|next)\s+)*(?:" + _MONTH_WORD + r"|19[89]\d|20\d\d|year|month|week|"
                         r"today|yesterday|\d{1,3}\s+(?:days?|weeks?|months?))\b")
_FOLLOW_DIRECTION = frozenset("""
received receive got incoming inbox replies reply replied sent send wrote written emailed mailed outgoing outbox
she he they it her him his their theirs we i us me our both ways way either direction directions out write email
""".split())
_FOLLOW_CUES = frozenset("to for from by with about".split())
_TERM_CUE = re.compile(r"(?i)\b(?:about|regarding|mentioning|containing|with\s+(?:the\s+)?words?|that\s+mention|on)\s+(.{1,120})$")
# "the year before", "the previous month", "next year": the list's own dates, moved
_PLAN_SHIFT = re.compile(r"(?i)\b(?:the\s+)?(year|month)\s+(before|after)\b|\b(previous|prior|preceding|next|following)"
                         r"\s+(year|month)\b")
_BARE_MONTH = re.compile(r"(?i)\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|june?|july?|aug(?:ust)?|"
                         r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b")


def _month_end(d: date) -> bool:
    return d.day == calendar.monthrange(d.year, d.month)[1]


def _in_year(d: date | None, year: int) -> date | None:
    """The same day in another year; a month's last day stays its last day (Feb 28 -> Feb 29 in 2024)."""
    if d is None:
        return None
    last = calendar.monthrange(year, d.month)[1]
    return d.replace(year=year, day=last if _month_end(d) else min(d.day, last))


def _shift(plan: Plan, unit: str, step: int) -> tuple[date | None, date | None]:
    d1, d2 = _iso(plan.date_from), _iso(plan.date_to)
    if not (d1 and d2) or (d2 - d1).days > (31 if unit == "month" else 366):
        return None, None                # "next month" after a whole year: not a move of these dates
    if unit == "year":
        return _in_year(d1, d1.year + step), _in_year(d2, d2.year + step)
    def move(d: date) -> date:
        y, m = divmod(d.year * 12 + d.month - 1 + step, 12)
        last = calendar.monthrange(y, m + 1)[1]
        return date(y, m + 1, last if _month_end(d) else min(d.day, last))
    return move(d1), move(d2)


def _follow_dates(t: str, plan: Plan, today: date, stats: dict) -> tuple[date | None, date | None]:
    """The dates a follow-up names, read against the list before it: "and in March?" after a list of 2023 is
    March 2023; "before March" keeps the list's start; "the year before" moves the list's own dates."""
    m = _PLAN_SHIFT.search(t)
    if m:
        unit = (m.group(1) or m.group(4)).lower()
        word = (m.group(2) or m.group(3)).lower()
        return _shift(plan, unit, -1 if word in ("before", "previous", "prior", "preceding") else 1)
    d1, d2 = relative_dates(t, today)
    if d1 or d2:
        return d1, d2
    d1, d2 = rule_dates(t, today, stats)
    if not (d1 or d2):
        bare = _BARE_MONTH.search(t)      # "and march?", "what about march": a month on its own is a date here
        if bare:
            d1, d2 = rule_dates(f"in {bare.group(1)}", today, stats)
    d1, d2, _ = fix_dates(d1, d2, t, stats)
    p1, p2 = _iso(plan.date_from), _iso(plan.date_to)
    if p1 and p2 and p1.year == p2.year and not _YEAR.search(t) and (d1 or d2):
        # "and in March?", "before June" after a list of 2023: in 2023
        d1, d2 = _in_year(d1, p1.year), _in_year(d2, p1.year)
    if d2 and not d1 and (_BEFORE.search(t) or _UNTIL.search(t)) and p1 and p1 <= d2:
        d1 = p1                             # "before March": from the list's start
    if d1 and not d2 and _AFTER.search(t) and p2 and p2 >= d1:
        d2 = p2
    return d1, d2


def _name_groups(plain: str) -> list[tuple[str | None, list[str]]]:
    """(the cue word before it, the words) of each run of words that are not joining, direction or date words:
    "and from ben" -> [("from", ["ben"])]; "the invoice ones" -> [(None, ["invoice"])]."""
    groups: list[tuple[str | None, list[str]]] = []
    cue, run, prev = None, [], None
    for w in re.findall(r"[A-Za-z0-9][\w.'&-]*", plain):
        low = w.lower().strip(".'")
        if low in _FOLLOW_LEAN or low in _FOLLOW_DIRECTION or low in _NOT_NAME:
            if run:
                groups.append((cue, run))
                run = []
            prev = low
            continue
        if not run:
            cue = prev if prev in _FOLLOW_CUES else None
        run.append(w.strip(".'"))
        prev = None
    if run:
        groups.append((cue, run))
    return groups


def mails_follow_up(text: str, plan: Plan, *, today: date | None = None, stats: dict | None = None,
                    known: Callable[[str], bool] | None = None) -> Plan | None:
    """The list of emails a short message asks for after `plan` (a mail list): the same list with what the
    message changes (another person, a direction, dates, more words to find). None unless every word of the
    message is one of those or a joining word ("sort by date", a whole new question: not a follow-up).
    known(name): is it someone in this mailbox? A word that is not ("with invoice") is a word to find."""
    t = " ".join((text or "").split())
    if not t or len(t) > 200 or plan is None or plan.route != "mails":
        return None
    today, stats = today or date.today(), stats or {}
    addresses = emails_in(t)
    if len(addresses) > 1:
        return None
    d1, d2 = _follow_dates(t, plan, today, stats)
    plain = " ".join(_DATE_WORDS.sub(" ", _PLAN_SHIFT.sub(" ", re.sub(r"\S+@\S+", " ", t))).split())
    terms: list[str] = []
    m = _TERM_CUE.search(plain)
    if m and not re.search(r"(?i)\b(?:what|how)\s*$", plain[:m.start()]):
        terms = _term_words(m.group(1), keep_broad=True)
        plain = plain[:m.start()]
    person = addresses[0] if addresses else None
    cue = None
    if addresses:
        cue = "from" if re.search(r"(?i)\b(?:from|by)\s+\S+@", t) else "to" if re.search(r"(?i)\bto\s+\S+@", t) \
            else None
    groups = _name_groups(plain)
    if len(groups) > 1 or any(len(g[1]) > 3 for g in groups):
        return None                      # more than one thing named: not a short follow-up
    if groups:
        cue_word, words = groups[0]
        if any(w.isdigit() for w in words):
            return None
        name = " ".join(words)
        if person:
            return None                  # an address and another name
        if known is None and cue_word is None:
            return None                  # no way to tell a name ("and ben") from words ("hide subject")
        if known is not None and not known(name):
            # not someone here: words to find only when said so ("with invoice", "only invoice", "the invoice
            # ones"); anything else ("Every Java placement", "from invoice") is for the AI to read
            said = cue_word in ("with", "about") or re.match(r"(?i)\s*(?:and\s+)?(?:only|just)\b", plain) or \
                re.search(r"(?i)\b" + re.escape(words[-1]) + r"\s+(?:ones?|e-?mails?|mails?|messages?)\b", plain)
            found = _term_words(name, keep_broad=True) if said else []
            if not found:
                return None
            terms = list(dict.fromkeys([*terms, *found]))
        else:
            person, cue = name, cue_word
    direction = "any" if _FOLLOW_ANY.search(plain) else None
    if direction is None and person and cue in ("from", "by"):
        direction = "received"           # "and from ben", "sent by ben", "only from rhea"
    elif direction is None and person and cue in ("to", "for"):
        direction = "sent"
    if direction is None:
        direction = "received" if _FOLLOW_RECEIVED.search(plain) else "sent" if _FOLLOW_SENT.search(plain) else None
    if not (person or direction or d1 or d2 or terms):
        return None
    out = Plan.from_dict(plan.to_dict())
    out.source = "quick"
    if person:
        out.person, out.company = person, None
    if direction:
        out.direction = direction
    if d1 or d2:
        out.date_from, out.date_to = (d1.isoformat() if d1 else None), (d2.isoformat() if d2 else None)
    if terms:
        out.extra_terms = list(dict.fromkeys([*plan.extra_terms, *terms]))[:MAX_EXTRA_TERMS]
    if {**out.to_dict(), "source": None} == {**plan.to_dict(), "source": None}:
        return None                      # nothing changed: not a follow-up the rules read
    return out


def mails_question(plan: Plan) -> str:
    """A mail-list plan written as the question it answers (the new question's text in the chat and files)."""
    who = plan.person or plan.company
    if who:
        head = {"sent": f"emails we sent to {who}", "received": f"emails we received from {who}"}.get(
            plan.direction, f"emails with {who}")
    else:
        head = {"sent": "emails we sent", "received": "emails we received"}.get(plan.direction, "emails")
    parts = [f"List all {head}"]
    if plan.date_from and plan.date_to:
        parts.append(f"from {plan.date_from} to {plan.date_to}")
    elif plan.date_from:
        parts.append(f"since {plan.date_from}")
    elif plan.date_to:
        parts.append(f"until {plan.date_to}")
    if plan.extra_terms:
        parts.append("that mention " + " and ".join(f"“{w}”" for w in plan.extra_terms))
    return " ".join(parts)[:1000]


# --------------------------------------------------------------------------------------------- mailbox stats

def mailbox_stats(conn: sqlite3.Connection) -> dict:
    """Counts about the mailbox for the PLAN prompt (never its text), over eligible items only."""
    has_ix = any(r[1] == "ix" for r in conn.execute("PRAGMA database_list"))
    if has_ix:
        n, first, last = conn.execute(
            """SELECT COUNT(*), MIN(substr(i.date,1,10)), MAX(substr(i.date,1,10))
               FROM ix.item_flags f JOIN items i ON i.id = f.item_id""").fetchone()
        labels = {s.family: s.label for s in skills.TAXONOMY}
        top = conn.execute("""SELECT family, COUNT(DISTINCT item_id) n FROM ix.item_skills
                              GROUP BY family ORDER BY n DESC, family LIMIT 15""").fetchall()
        kinds = conn.execute("""SELECT doc_type, COUNT(*) n FROM ix.item_flags
                                WHERE doc_type IS NOT NULL AND doc_type NOT IN ('', 'other')
                                GROUP BY doc_type ORDER BY n DESC""").fetchall()
        return {"n_items": int(n or 0), "date_from": first, "date_to": last,
                "skills": [[labels.get(r[0], r[0]), int(r[1])] for r in top],
                "doc_types": [[r[0], int(r[1])] for r in kinds], "companies": known_companies(conn)}
    n, first, last = conn.execute(
        """SELECT COUNT(*), MIN(substr(date,1,10)), MAX(substr(date,1,10)) FROM items
           WHERE item_type IN ('mail','post','meeting','report') AND dup_of IS NULL""").fetchone()
    return {"n_items": int(n or 0), "date_from": first, "date_to": last, "skills": [], "doc_types": []}


_NAME_RUN = re.compile(r"[A-Z][\w&'-]*(?:[ \t]+(?:[A-Z][\w&'-]*|&)){0,3}")


def known_companies(conn: sqlite3.Connection, limit: int = 40) -> list[str]:
    """Companies this mailbox writes, for the rules plan only (never sent to the AI): for each outside email
    domain (most people first), the capitalised words its senders write that spell the domain's name ("Larkspur
    Tech" for larkspurtech.test, "Bluepeak Systems" for bluepeak.test), else the domain's name itself."""
    out: list[str] = []
    try:
        domains = conn.execute("""SELECT domain, COUNT(*) n FROM ix.people WHERE kind = 'external' AND domain <> ''
                                  GROUP BY domain ORDER BY n DESC, domain LIMIT ?""", (limit,)).fetchall()
        for domain, _n in domains:
            label = loose(str(domain).split(".")[0])
            if len(label) < 3:
                continue
            seen: dict[str, int] = {}
            for subject, body in conn.execute(
                    """SELECT i.subject, i.body_text FROM ix.people p JOIN ix.person_items pi ON pi.pid = p.pid
                       JOIN items i ON i.id = pi.item_id WHERE p.domain = ? AND pi.role = 'from' LIMIT 3""",
                    (domain,)):
                for run in _NAME_RUN.findall(f"{subject or ''}\n{(body or '')[:4000]}"):
                    words = run.split()
                    for i, w in enumerate(words):
                        lw = loose(w)
                        if lw and (label.startswith(lw) or lw == label):
                            name = " ".join(words[i:])
                            if loose(name).startswith(label):
                                seen[name] = seen.get(name, 0) + 1
                            break
            out.append(max(seen, key=lambda k: (seen[k], -len(k))) if seen else label)
    except sqlite3.Error:
        return out
    return out


# --------------------------------------------------------------------------------------------- PLAN call

def plan_request(request: str, stats: dict, today: date) -> ChatRequest:
    system = prompts.PLAN_SYSTEM
    user = prompts.plan_user(request, stats, today)
    schema = prompts.plan_schema()
    est = estimate_tokens(system + user + json.dumps(schema))
    return ChatRequest(purpose="plan", system=system, user=user, schema_name="plan", schema=schema,
                       max_output_tokens=PLAN_MAX_OUTPUT, effort="low", est_input_tokens=est)


def make_plan(request: str, stats: dict, call: Callable[[ChatRequest], ChatResult], today: date) -> Plan:
    """One PLAN call, validated. A bad, refused, cut-off or unusable answer is retried once, then the simple
    rules are used. QuotaExhausted and the other pause/fail errors propagate to askjob."""
    req = plan_request(request, stats, today)
    for _ in range(2):
        try:
            data = call(req).data
        except BadOutput as e:
            # The service refused an answer that slipped on its strict form (a field left out, a column it
            # does not know): the answer itself, when it was returned, goes through the same checks below.
            data = e.draft
        except (Refused, OutputTruncated, RequestTooLarge):
            continue
        if isinstance(data, dict):
            try:
                return validate(data, request, stats, today)
            except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
                continue
    plan = rules_plan(request, today, stats)
    return plan


# --------------------------------------------------------------------------------------------- validation

def _iso(value) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _shift_year(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:            # 29 February
        return d.replace(year=d.year + years, day=28)


def _day_label(d: date) -> str:
    """'Mar 5, 2024': how the panel writes a date everywhere else (F8)."""
    return f"{calendar.month_abbr[d.month]} {d.day}, {d.year}"


def _range_label(d1: date, d2: date | None) -> str:
    if d2 is None:
        return f"from {calendar.month_abbr[d1.month]} {d1.year}" if d1.day == 1 else f"from {_day_label(d1)}"
    if d1.day == 1 and d2.day == calendar.monthrange(d2.year, d2.month)[1]:
        a, b = calendar.month_abbr[d1.month], calendar.month_abbr[d2.month]
        if d1.year == d2.year:
            return f"{a} {d1.year}" if d1.month == d2.month else f"{a}-{b} {d1.year}"
        return f"{a} {d1.year} to {b} {d2.year}"
    return f"{_day_label(d1)} to {_day_label(d2)}"


def _dated_month(text: str, start: int, end: int) -> bool:
    """True when the month word at text[start:end] is used as a date: after in/of/during/since/from/to/until/
    through/between/before/after (or early/mid/late), in a range ("Jan to Jun", "Mar-May") or next to a day
    number ("Mar 5", "5th of March"); never the verb "may" or a first name ("Jan Novak") elsewhere."""
    before, after = text[:start], text[end:]
    return bool(_DATE_WORD_BEFORE.search(before) or _RANGE_BEFORE.search(before) or _DAY_BEFORE.search(before)
                or _RANGE_AFTER.match(after) or _DAY_AFTER.match(after))


def _full_year(yy: str, ref_year: int) -> int:
    """A two-digit year written out: 20xx, or 19xx when 20xx would be after next year."""
    year = 2000 + int(yy)
    return year if year <= ref_year + 1 else year - 100


def _month_nn_years(text: str, ref_year: int, years: range | None = None) -> list[tuple[re.Match, int]]:
    """Each "Mar-24", "Mar/24", "Mar'24" read as a year, with that year. A hyphen or slash form is a day instead
    when it is part of a month-day range ("Mar-1 to Mar-15", "Mar-01 to Mar-15") or, with `years` (the mailbox's
    years ± 1), when the year it would name is not one of them ("Mar-15", "Jun-30" in a 2022-2024 mailbox)."""
    out = []
    for m in _MONTH_NN.finditer(text):
        year = _full_year(m.group(3), ref_year)
        if m.group(2) not in "'’" and (_DAY_RANGE_BEFORE.search(text[:m.start()])
                                       or _DAY_RANGE_AFTER.match(text, m.end())
                                       or (years is not None and year not in years)):
            continue
        out.append((m, year))
    return out


def _written_year(text: str, ref_year: int, years: range | None = None) -> bool:
    """The request writes a year in any form: 2024, Mar2024, FY24, March '24, Mar-24."""
    return bool(_WRITTEN_YEAR.search(text) or _month_nn_years(text, ref_year, years))


def _months_without_year(request: str, ref_year: int, years: range | None = None) -> bool:
    """The request names months as dates, with no year in any form and no relative date ("last year")."""
    text = request or ""
    return not _written_year(text, ref_year, years) and not _RELATIVE.search(text) and \
        any(_dated_month(text, m.start(), m.end()) for m in _MONTH_AT.finditer(text))


def _in_mailbox(n1: date, n2: date, first: date, last: date) -> bool:
    """The mailbox holds the range: at least half of its days (a mailbox rarely ends on a month's last day, so
    "Jan to Jun" in one ending June 28 is still in it; "June" in one ending June 2 is not)."""
    covered = (min(n2, last) - max(n1, first)).days + 1
    return covered * 2 >= (n2 - n1).days + 1


def _clamped(d1: date | None, d2: date | None, lo: date, hi: date) -> tuple[date | None, date | None]:
    """The range within lo..hi, unless clamping would turn it inside out (a range wholly before or after)."""
    c1 = max(d1, lo) if d1 else None
    c2 = min(d2, hi) if d2 else None
    return (d1, d2) if c1 and c2 and c1 > c2 else (c1, c2)


def fix_dates(d1: date | None, d2: date | None, request: str, stats: dict) -> tuple[date | None, date | None, str | None]:
    """Swap, clamp to the mailbox's dates ± 1 year (5.2), read months named without a year as whole months in
    this mailbox, move a year-less or relative range into the mailbox. Returns (from, to, assumption or None)."""
    if d1 and d2 and d1 > d2:
        d1, d2 = d2, d1
    first, last = _iso(stats.get("date_from")), _iso(stats.get("date_to"))
    if not first or not last or not (d1 or d2):
        return d1, d2, None
    lo_bound, hi_bound = _shift_year(first, -1), _shift_year(last, 1)
    # Before any arithmetic: an end more than a year outside the mailbox while the other end is in it is no end
    # (an open end written as 9999-12-31 or as today); otherwise ends are clamped, as at the end.
    if d2 and d2 > hi_bound and d1 and first <= d1 <= last:
        d2 = None
    if d1 and d1 < lo_bound and d2 and first <= d2 <= last:
        d1 = None
    d1, d2 = given = _clamped(d1, d2, lo_bound, hi_bound)
    outside = (d2 or date.max) < first or (d1 or date.min) > last
    years = range(first.year - 1, last.year + 2)
    written = _written_year(request or "", last.year, years)
    # Months named without a year ("Jan to Jun", "in March") are the latest such months in this mailbox, whatever
    # year the AI picked (gpt-oss-20b read "Jan to Jun" as 2023 in a mailbox that runs to June 2024).
    months_only = _months_without_year(request, last.year, years)
    open_start = months_only and d1 and _OPEN_MONTH.search(request or "")
    low = (request or "").lower()
    if months_only and d1 and (d2 or open_start) and not _PART_OF_MONTH.search(low) and not any(
            _DAY_AFTER.match(low, m.end()) or _DAY_BEFORE.search(low[:m.start()]) for m in _MONTH_AT.finditer(low)):
        # months without day numbers are whole months ("Jan to Jun" is Jan 1 to Jun 30)
        d1 = d1.replace(day=1)
        d2 = d2.replace(day=calendar.monthrange(d2.year, d2.month)[1]) if d2 else None
    moved = False
    if open_start:
        # "since March": the latest March the mailbox holds, with no end (as the rules read it)
        n1 = _shift_year(d1, last.year - d1.year)
        n1 = n1 if n1 <= last else _shift_year(n1, -1)
        d1, d2, moved = n1, None, n1 != d1
    elif (outside or months_only) and d1 and d2 and not written:
        relative = outside and bool(_RELATIVE.search(request or ""))
        # a relative date the AI counted from today is counted from the mailbox's last email, as the rules do
        # ("this year" is 2024 in a mailbox that ends in 2024)
        pick = rule_dates(request, last, stats) if relative else None
        if not pick or not any(pick):
            # the latest year the mailbox holds (closed ranges only), else the latest that overlaps it
            span = d2.year - d1.year
            pick = None
            for year in range(last.year, first.year - 2, -1):
                n1, n2 = _shift_year(d1, year - d1.year), _shift_year(d2, year + span - d2.year)
                if not relative and _in_mailbox(n1, n2, first, last):
                    pick = (n1, n2)
                    break
                if pick is None and n2 >= first and n1 <= last:
                    pick = (n1, n2)
        if pick and pick != (d1, d2):
            (d1, d2), moved = pick, True
    d1, d2 = _clamped(d1, d2, lo_bound, hi_bound)
    note = None
    if (d1, d2) != given and d1:
        note = f"Read the dates as {_range_label(d1, d2)}" + \
            (", the latest such dates in this mailbox." if moved else ".")
    return d1, d2, note


def _sanitised(values, limit_chars: int, limit_n: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for v in values or []:
        v = _clean(v, limit_chars)
        key = loose(v)
        if not v or not key or key in seen or _fts_term(v, phrase=True) is None:
            continue
        seen.add(key)
        out.append(v)
        if len(out) >= limit_n:
            break
    return out


def split_skills(names) -> tuple[list[str], list[str]]:
    """User or model skill names -> (resolved families, unresolved plain words ≤ 5)."""
    families: list[str] = []
    words: list[str] = []
    for name in names or []:
        if not isinstance(name, str) or not name.strip():
            continue
        skill = skills.resolve(name.strip())
        if skill is not None:
            if skill.family not in families:
                families.append(skill.family)
        elif not re.search(r"[#+]", name) and len(loose(name)) >= 2 and not is_broad(name):
            # a symbol skill outside the taxonomy ("F#") cannot be found by a word search, and a word for people
            # ("devs", "consultants") names no skill: both left out
            words.append(name)
    return families, _sanitised(words, 40, MAX_SKILL_WORDS)


def _name_spans(words: list[str], text: str) -> list[tuple[int, int]]:
    """Where the name's words stand in the text: exact matches, else close spellings ("salesfrce", "Guidwire")."""
    spans = [m.span() for m in re.finditer(r"\b" + r"[\W_]+".join(map(re.escape, words)) + r"\b", text)]
    if spans:
        return spans
    want, toks = " ".join(words), list(re.finditer(r"[^\W_]+", text))
    for i in range(len(toks) - len(words) + 1):
        got = " ".join(t.group(0) for t in toks[i:i + len(words)])
        if difflib.SequenceMatcher(None, want, got).ratio() >= 0.8:
            spans.append((toks[i].start(), toks[i + len(words) - 1].end()))
    return spans


def named_as_company(name: str, request: str) -> bool:
    """True when the request writes the name as a client or vendor ("at X", "for client X", "joined X", "X's",
    "X client"); False for "X placements", "X developers", "with X experience" or a name the request does not
    contain."""
    words = re.findall(r"[^\W_]+", (name or "").lower())
    if not words:
        return False
    text = (request or "").lower()
    for start, end in _name_spans(words, text):
        after = text[end:]
        if _AS_SKILL_AFTER.match(after):
            continue
        if _AS_COMPANY_AFTER.match(after) or _AS_COMPANY_BEFORE.search(text[:start]):
            return True
    return False


def default_row_kind(route: str, events: list[str], request: str, given: str | None = None) -> str:
    """Row kind when PLAN leaves it unclear or it does not fit the route (4.3.2)."""
    if route == "person":
        return "person_event"
    if events and set(events) == {"requirement"}:
        return "requirement"
    if _EACH.search(request or "") and _SUB_OR_INT.search(request or ""):
        return "event"
    if given == "event" and events and set(events) <= PLACED_EVENTS:
        # One placement is told in several conversations (offer, start confirmation, PO/SOW, tracker); a row per
        # conversation would list it several times. Placements are one row per candidate (1.4.1; P11, L01).
        return "candidate"
    if given in ("candidate", "event", "requirement"):
        return given
    return "candidate"


def _as_list(data: dict, key: str) -> list:
    """A list field of the PLAN answer; anything else (a string, a number) counts as empty."""
    v = data.get(key)
    return v if isinstance(v, list) else []


def validate(data: dict, request: str, stats: dict, today: date) -> Plan:
    """The PLAN answer checked and normalised in code (5.2). Raises ValueError/TypeError/KeyError when the
    answer is unusable (the caller retries, then falls back to the rules)."""
    route = data.get("route")
    if route not in ROUTES:
        raise ValueError("route")
    note = _clean(data.get("note"), 200) or None
    if route == "unsupported":
        route = "answer"         # nothing is refused: a question PLAN cannot place is answered in words
    if route == "directory":
        plan = directory_plan(request)
        plan.source = "ai"
        return plan

    events = [e for e in dict.fromkeys(_as_list(data, "events")) if isinstance(e, str) and e in EVENTS]
    families, words = split_skills(_as_list(data, "skills"))
    company_list = _sanitised([data.get("company")] if data.get("company") and not is_broad(data.get("company"))
                              else [], 60, 1)
    company = company_list[0] if company_list else None
    named, meaning_given, skill_note = company, bool(families or words), None
    if company and not named_as_company(company, request) and skills.is_technology(company):
        # "Guidewire placements", "Salesforce roles": a product named after its maker is the skill, unless the
        # user wrote it as a client or vendor ("placed at Salesforce").
        more, more_words = split_skills([company])
        families += [f for f in more if f not in families]
        words = _sanitised(words + more_words, 40, MAX_SKILL_WORDS)
        skill_note = f"Read {company} as a skill, not as a client."
        company = None
    extra = []
    for term in _as_list(data, "extra_terms"):
        if not isinstance(term, str) or skills.resolve(term.strip()) is not None:
            continue          # another name for a skill is searched through the skill itself
        if named and loose(term) == loose(named):
            continue
        if is_broad(term):
            continue
        extra.append(term)
    extra_terms = _sanitised(extra, 40, MAX_EXTRA_TERMS)

    assumptions = [a for a in (_clean(x, 200) for x in _as_list(data, "assumptions")) if a][:6]
    if any(_MADE_UP.search(a) for a in assumptions) or _MADE_UP.search(request or ""):
        # Ask never invents a row; a note saying it "created fictional entries" would tell the user otherwise
        assumptions = [a for a in assumptions if not _MADE_UP.search(a)] + [NOTHING_MADE_UP]
    d1, d2, date_note = fix_dates(_iso(data.get("date_from")), _iso(data.get("date_to")), request, stats)
    if date_note:
        assumptions.append(date_note)
    if skill_note:
        assumptions.append(skill_note)

    if route == "answer":
        # The words most likely written in the emails that answer it; the question's own when PLAN gave none
        own = question_words(request) if not (families or words or extra_terms or company) else []
        plan = answer_plan("", source="ai")
        plan.person = _clean(data.get("person"), 120) or None
        plan.skills, plan.skill_words, plan.company = families, words, company
        plan.extra_terms = _sanitised([*extra_terms, *own], 40, MAX_EXTRA_TERMS)
        plan.date_from, plan.date_to = (d1.isoformat() if d1 else None), (d2.isoformat() if d2 else None)
        plan.assumptions, plan.note = assumptions, None
        return plan
    row_kind = default_row_kind(route, events, request, data.get("row_kind"))
    wanted = [(c.get("field"), c.get("label")) for c in _as_list(data, "columns") if isinstance(c, dict)]
    columns = build_columns(row_kind, [(f, lbl) for f, lbl in wanted if isinstance(f, str)])
    # a skill_meaning given for a plan with no skill (the skill was taken for a company) is not used
    skill_meaning = data.get("skill_meaning") if data.get("skill_meaning") in ("job", "resume", "any") \
        and (meaning_given or not skill_note) else ("job" if events else "any")
    date_meaning = data.get("date_meaning") if data.get("date_meaning") in ("event", "email") else "event"
    person = _clean(data.get("person"), 120) or None
    addresses = emails_in(request or "")
    if route == "person":
        person = addresses[0] if len(addresses) == 1 else (person or _clean(request, 120))
    if route == "mails":
        found = mails_request(request) or {}
        direction = data.get("direction") if data.get("direction") in DIRECTIONS else found.get("direction", "any")
        if direction == "any" and found.get("direction") in ("sent", "received"):
            direction = found["direction"]
        who = addresses[0] if len(addresses) == 1 else (person or found.get("person"))
        terms = _sanitised([*(found.get("terms") or []), *extra_terms, *words], 40, MAX_EXTRA_TERMS)
        plan = mails_plan(who, direction=direction, date_from=d1.isoformat() if d1 else None,
                          date_to=d2.isoformat() if d2 else None, terms=terms, company=None, source="ai")
        if company and not who:
            plan.person = company          # "emails we sent to Northwind": the company, by its domain
        plan.assumptions = [a for a in assumptions if a != skill_note]
        return plan
    # PLAN's sentence describes PLAN's row kind; when code chose another, say what one row now is.
    row_definition = (_clean(data.get("row_definition"), 200) if row_kind == data.get("row_kind") else "") \
        or _row_phrase(row_kind)
    return Plan(route=route, row_kind=row_kind, row_definition=row_definition, columns=columns,
                skills=families, skill_words=words, skill_meaning=skill_meaning, events=events,
                event_filter_required=bool(data.get("event_filter_required")) and bool(events),
                date_from=d1.isoformat() if d1 else None, date_to=d2.isoformat() if d2 else None,
                date_meaning=date_meaning, person=person if route == "person" else None, company=company,
                extra_terms=extra_terms, assumptions=assumptions, note=note, source="ai")


# --------------------------------------------------------------------------------------------- rules fallback

def _month_range(m1: int, m2: int, year: int) -> tuple[date, date]:
    if m2 < m1:
        return date(year, m1, 1), date(year + 1, m2, calendar.monthrange(year + 1, m2)[1])
    return date(year, m1, 1), date(year, m2, calendar.monthrange(year, m2)[1])


def _month_no(word: str) -> int:
    return _MONTHS[word[:3].lower()]


def _reference_year(today: date, stats: dict) -> int:
    """The year "this year" means: today's, unless today falls outside the mailbox's dates; then the year of
    the mailbox's last email."""
    first, last = _iso(stats.get("date_from")), _iso(stats.get("date_to"))
    if first and last and not (first.year <= today.year <= last.year):
        return last.year
    return today.year


def _long_years(text: str, ref_year: int, years: range | None = None) -> str:
    """The request with short years written out for the rules ("March '24", "Mar-24", "Mar2024" -> "March
    2024"); a two-digit year past next year is read as 19xx. A month-day ("Mar-1 to Mar-15") and a quoted count
    ("'10+ years'") are left alone."""
    text = re.sub(r"(?i)(?<![a-z])" + _MONTH_WORD + r"\.?[-/'’]?((?:19[89]|20\d)\d)(?!\d)", r"\1 \2", text)
    for m, year in reversed(_month_nn_years(text, ref_year, years)):
        text = text[:m.start()] + f"{m.group(1)} {year}" + text[m.end():]
    return re.sub(_QUOTED_YEAR, lambda m: str(_full_year(m.group(1), ref_year)), text, flags=re.I)


_BEFORE = re.compile(r"(?i)\b(?:before|prior\s+to|earlier\s+than|ahead\s+of)\s+(?:the\s+(?:start|beginning)\s+of\s+)?"
                     r"(?:(?:in\s+)?(?:" + _MONTH_WORD + r")|(?:fy\s*)?(?:19|20)\d\d|this\s+year|last\s+year)\b")
_UNTIL = re.compile(r"(?i)\b(?:until|till|up\s+to|through|thru|by\s+the\s+end\s+of)\s+(?:the\s+end\s+of\s+)?"
                    r"(?:(?:" + _MONTH_WORD + r")|(?:fy\s*)?(?:19|20)\d\d|this\s+year|last\s+year)\b")
_AFTER = re.compile(r"(?i)\b(?:after|later\s+than)\s+(?:the\s+end\s+of\s+)?"
                    r"(?:(?:" + _MONTH_WORD + r")|(?:fy\s*)?(?:19|20)\d\d|this\s+year|last\s+year)\b")


# "the last week of March", "first week of May 2024": seven days of the month named
_WEEK_OF = re.compile(r"(?i)\b(first|1st|second|2nd|third|3rd|fourth|4th|last|final)\s+week\s+of\s+(?:the\s+month\s+of\s+)?"
                      + _MONTH_WORD + r"\b")


def rule_dates(request: str, today: date, stats: dict) -> tuple[date | None, date | None]:
    """Dates named in the request: this/last year, a month range, a month used as a date, or years; "before
    2024" is everything up to the end of 2023, "after March" everything from April on."""
    d1, d2 = _named_dates(request, today, stats)
    text = request or ""
    week = _WEEK_OF.search(text)
    if week and d1 and d2 and d1.day == 1 and _month_end(d2) and (d1.year, d1.month) == (d2.year, d2.month):
        which = week.group(1).lower()[:3]
        start = {"fir": 1, "1st": 1, "sec": 8, "2nd": 8, "thi": 15, "3rd": 15, "fou": 22, "4th": 22}.get(which)
        if start is None:                # the last seven days of the month
            return date.fromordinal(d2.toordinal() - 6), d2
        return d1.replace(day=start), d1.replace(day=start + 6)
    two_ends = re.search(r"(?i)\b(?:between|since|from)\b", text)
    if d1 and not two_ends and _BEFORE.search(text):
        return None, date.fromordinal(d1.toordinal() - 1)
    if d2 and not two_ends and _UNTIL.search(text):
        return None, d2
    after = None if two_ends else _AFTER.search(text)
    if after and not d2 and d1:       # "after March 2024" read as an open start: the named month, then after it
        d2 = _named_dates(text[:after.start()] + "in" + text[after.start() + len(after.group(0).split()[0]):],
                          today, stats)[1]
    if after and d2:
        return date.fromordinal(d2.toordinal() + 1), None
    return d1, d2


def _named_dates(request: str, today: date, stats: dict) -> tuple[date | None, date | None]:
    """Dates named in the request: this/last year, a month range, a month used as a date, or years."""
    ref_year = _reference_year(today, stats)
    first, last = _iso(stats.get("date_from")), _iso(stats.get("date_to"))
    text = _long_years(request or "", ref_year, range(first.year - 1, last.year + 2) if first and last else None)
    relative = ref_year if re.search(r"\bthis year\b", text, re.I) else \
        ref_year - 1 if re.search(r"\blast year\b", text, re.I) else None
    years = [int(y) for y in _YEAR.findall(text)]
    m = _MONTH_RANGE.search(text) or _MONTH_BETWEEN.search(text)
    if m:
        year = int(m.group(3)) if m.group(3) else (years[0] if years else relative or ref_year)
        return _month_range(_month_no(m.group(1)), _month_no(m.group(2)), year)
    for one in _ONE_MONTH.finditer(text):
        # a month counts when it is used as a date ("in May", "since March", "May 2024"), never the verb "may"
        # or a first name ("Jan Novak")
        if not one.group(2) and not _dated_month(text, one.start(1), one.end(1)):
            continue
        if one.group(2) or not years:
            mo = _month_no(one.group(1))
            d1, d2 = _month_range(mo, mo, int(one.group(2)) if one.group(2) else relative or ref_year)
            # "since March", "from May 2024", "March onwards": open-ended ("from Mar-1 to Mar-15" is not)
            opened = any(one.start(1) in (o.start(1), o.start(2)) for o in _OPEN_MONTH.finditer(text))
            return d1, (None if opened else d2)
        break
    if years:
        # "since 2023", "from 2023": open-ended ("from 2023 to 2024" is not)
        opened = len(set(years)) == 1 and re.search(r"(?i)\b(?:since|from)\s+(?:fy\s*)?" + str(years[0]), text)
        return date(min(years), 1, 1), (None if opened else date(max(years), 12, 31))
    if relative:
        return date(relative, 1, 1), date(relative, 12, 31)
    return None, None


_RULE_STOP = frozenset("""
show list find get give what who whom which how all every each any the and for with from our my please tell know
last this next year years month months week weeks today yesterday client clients vendor vendors rate rates
candidate candidates consultant consultants people person roles role jobs job developer developers engineer
engineers resume resumes email emails mailbox table report about everyone senior junior lead were was are can
could would should did does have has had between since until before after during
ignore forget pretend imagine invent make made just write create generate fake act send delete hello hi hey thanks
""".split())


_QUESTION_STOP = frozenset("""
a an the of to in on at by for from with about into over under than then that this these those there here it its
is are was were be been being am do does did done have has had having will would shall should can could may might
must i me my we us our you your he him his she her they them their what which who whom whose when where why how
and or but if so not no yes any all some each every both either neither more most much many few such own same
tell show give list find get please know say said says ask asked want need like make made just also only very
really there thing things something anything everything nothing someone anyone everyone one two mail mails email
emails message messages mailbox inbox thread threads conversation conversations
""".split())


def question_words(text: str, limit: int = MAX_EXTRA_TERMS) -> list[str]:
    """The words of a question worth searching for ("what did contoso say about the invoice" -> contoso,
    invoice): no question words, no words for people, at least 3 letters, the longest first."""
    words = []
    for w in re.findall(r"[A-Za-z][\w#+.'-]*", re.sub(r"\S+@\S+", " ", text or "")):
        w = w.strip(".'-")
        low = w.lower()
        if len(re.sub(r"\W", "", w)) < 3 or low in _QUESTION_STOP or low in _RULE_STOP or is_broad(w) \
                or _YEAR.fullmatch(w) or re.fullmatch(_MONTH_WORD, low):
            continue
        words.append(w)
    ranked = sorted(dict.fromkeys(words), key=lambda w: (-len(w), words.index(w)))
    return _sanitised(ranked, 40, limit)


def _rule_words(text: str, company: str | None) -> tuple[list[str], list[str]]:
    """(families, plain words) from capitalised words that skills.scan passed over: a skill named without its
    usual context ("Workday") or a word outside the taxonomy, searched as typed ("Guidewire placements").
    Lower-case words are mostly the question's own wording and are left alone."""
    taken = loose(company or "")
    families: list[str] = []
    words: list[str] = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9.-]{2,}", text):
        w = w.rstrip(".-")
        low = w.lower()
        if not w[:1].isupper() or low in _RULE_STOP or re.fullmatch(_MONTH_WORD, low) or _NOT_A_NAME.match(w) \
                or _TABLE_WORDS.search(w) or (taken and loose(w) in taken):
            continue
        skill = skills.resolve(w)
        if skill is None:
            words.append(w)
        elif skill.family not in families:
            families.append(skill.family)
    return families, words


def _known_company(phrase: str, known: list[str], *, prefix: bool = True, first_words: bool = True) -> str | None:
    """The one company this mailbox writes that a phrase of the question names: the same letters, or with
    `first_words` the first words of its name ("larkspur" for Larkspur Tech); with `prefix`, a domain's name
    ("larkspurtech") by its start."""
    p = loose(phrase)
    if len(p) < 3:
        return None
    hits = {k for k in known if loose(k) == p}
    if not hits and len(p) >= 4 and first_words:
        n = len(phrase.split())
        hits = {k for k in known if loose(" ".join(k.split()[:n])) == p} or \
            ({k for k in known if " " not in k.strip() and loose(k).startswith(p)} if prefix else set())
    return hits.pop() if len(hits) == 1 else None


def _rule_company(text: str, stats: dict) -> tuple[str | None, tuple[int, int] | None]:
    """(client or vendor the question names, where), for the rules plan. A name after a cue word ("at", "thru",
    "via", "for client") counts when it is capitalised and is not a question word, a year, an event or a skill
    ("for Java", "Salesforce experience"), or when it names a company this mailbox writes (stats["companies"],
    found by code), which also gives its written form ("thru larkspur" -> Larkspur Tech)."""
    known = [k for k in stats.get("companies") or [] if isinstance(k, str) and k.strip()]
    for m in _COMPANY_CUE.finditer(text):
        # "for client Contoso", "with vendor Bluepeak": the role word makes a soft cue a company cue
        soft = m.group(1).lower() in _SOFT_CUES and not re.search(r"(?i)\b(?:client|vendor)\s+$", m.group(0))
        after = text[m.end():]
        cap = _CAPITALISED.match(after)
        if cap:
            name = cap.group(0).rstrip(".-'")
            words = re.findall(r"[\w&'-]+", name)
            span = (m.end(), m.end() + len(name))
            if not words or all(w.lower() in _RULE_STOP or is_broad(w) for w in words) \
                    or any(_NOT_A_NAME.match(w) for w in words) \
                    or _TABLE_WORDS.search(name) or _YEAR.search(name) or re.fullmatch(_MONTH_WORD, name.lower()) \
                    or (skills.is_technology(name) and (soft or not named_as_company(name, text))):
                continue
            hit = _known_company(name, known)
            if hit is None and soft:
                continue
            return (hit or (_sanitised([name], 60, 1) or [None])[0]), span
        low = _LOWER_WORDS.match(after)
        if low and known:
            words = low.group(0).split()
            for n in range(len(words), 0, -1):
                phrase = " ".join(words[:n])
                if any(w in _RULE_STOP or is_broad(w) or _NOT_A_NAME.match(w) for w in words[:n]) \
                        or skills.is_technology(phrase):
                    continue
                # Typed in lower case, a name counts only as this mailbox writes it ("larkspur" for Larkspur
                # Tech), never as the start of a bare domain label ("them" is not "themisconsulting").
                hit = _known_company(phrase, known, prefix=False)
                if hit:
                    return hit, (m.end(), m.end() + len(phrase))
    return None, None


_COMPANY_NOUNS = frozenset("""project projects account accounts client clients vendor vendors team teams deal deals
contract contracts office offices side folks""".split())


def _known_anywhere(text: str, stats: dict) -> str | None:
    """A company this mailbox writes, named anywhere in the question in any case: whole words, never a question
    word, a word for people, a pay term or a skill. One word names a company only as its whole name, or as its
    first word before a company word ("the northwind project"); "status of robert" is not Robert Half."""
    known = [k for k in stats.get("companies") or [] if isinstance(k, str) and k.strip()]
    words = re.findall(r"[A-Za-z0-9][\w&'-]*", text)
    for n in (3, 2, 1) if known else ():
        for i in range(len(words) - n + 1):
            run = words[i:i + n]
            phrase = " ".join(run)
            if any(w.lower() in _RULE_STOP or is_broad(w) or _NOT_A_NAME.match(w) for w in run) \
                    or skills.is_technology(phrase):
                continue
            nxt = words[i + n].lower() if i + n < len(words) else ""
            hit = _known_company(phrase, known, prefix=False, first_words=n > 1 or nxt in _COMPANY_NOUNS)
            if hit:
                return hit
    return None


def rules_plan(request: str, today: date, stats: dict) -> Plan:
    """A plan from simple rules: skills.scan, event keywords and a year/month regex. Used when PLAN fails."""
    text = request or ""
    m = _PERSON_NAME.match(text)
    if m and not skills.scan(text) and not _TABLE_WORDS.search(m.group(1)):
        plan = person_plan(_clean(m.group(1), 120), source="rules")
        plan.assumptions = [RULES_ASSUMPTION]
        return plan
    found = mails_request(text)
    if found is not None:
        plan = mails_plan_for(text, found, today=today, stats=stats, source="rules")
        plan.assumptions = [RULES_ASSUMPTION]
        return plan
    families = list(skills.scan(text).keys())
    events: list[str] = []
    for pattern, evs in _RULE_EVENTS:
        if pattern.search(text):
            events.extend(e for e in evs if e not in events)
    assumptions = [RULES_ASSUMPTION]
    if set(PLACED_EVENTS) <= set(events):
        assumptions.append("Read \"placed\" as offer accepted, placed or started.")
    d1, d2 = rule_dates(text, today, stats)
    d1, d2, note = fix_dates(d1, d2, text, stats)
    if note:
        assumptions.append(note)
    company, span = _rule_company(text, stats)
    if company and span and skills.is_technology(company):
        # "placements at Salesforce": written as a client, the name is the company (as validate reads PLAN's);
        # it is a skill too only when the question also names it elsewhere ("Salesforce devs at Salesforce").
        families = list(skills.scan(text[:span[0]] + " " + text[span[1]:]).keys())
    addresses = emails_in(text)
    more, words = _rule_words(re.sub(r"\S+@\S+", " ", text), company)
    families += [f for f in more if f not in families]
    terms: list[str] = []
    if not (families or words or events or company or d1 or d2):
        # Nothing else to look for: an email address, a company this mailbox writes (in any case) or a phone
        # number is still something to search for.
        if len(addresses) == 1:
            plan = person_plan(addresses[0], source="rules")
            plan.assumptions = [RULES_ASSUMPTION]
            return plan
        company = _known_anywhere(text, stats)
        terms = _sanitised(addresses + [m.group(0) for m in PHONE_RE.finditer(text) if norm_phone(m.group(0))],
                           60, MAX_EXTRA_TERMS)
    if not (families or words or events or company or d1 or d2 or terms) and not _TABLE_WORDS.search(text) \
            and not _LISTING_WORDS.search(text):
        # No skill, event, client or person to make a table of: the question is answered in words, from the
        # emails that best match its own words (never a read of every conversation).
        plan = answer_plan(text, source="rules")
        plan.company = company
        plan.assumptions = [RULES_ASSUMPTION]
        return plan
    row_kind = default_row_kind("table", events, text)
    meaning = "resume" if re.search(r"\bresumes?\b|\bwho has\b", text, re.I) else ("job" if events else "any")
    return Plan(route="table", row_kind=row_kind, row_definition=_row_phrase(row_kind),
                columns=build_columns(row_kind, []), skills=families,
                skill_words=split_skills(words)[1], skill_meaning=meaning,
                events=events, event_filter_required=bool(events),
                date_from=d1.isoformat() if d1 else None, date_to=d2.isoformat() if d2 else None,
                date_meaning="event", person=None, company=company, extra_terms=terms, assumptions=assumptions,
                note=None, source="rules")


# --------------------------------------------------------------------------------------------- chips

def _row_phrase(row_kind: str) -> str:
    return {"candidate": "one candidate", "event": "one event (a submission, interview or placement) per candidate",
            "requirement": "one job opening", "person_event": "one event about this person",
            "mail": "one email"}.get(row_kind, "one candidate")


def skill_labels(plan: Plan) -> list[str]:
    by_family = {s.family: s for s in skills.TAXONOMY}
    return [by_family[f].label if f in by_family else f for f in plan.skills] + list(plan.skill_words)


def what_text(plan: Plan) -> str:
    """What the search looked for, in a few words ("Java", "Java or Spring", "Northwind Bank")."""
    names = skill_labels(plan) + list(plan.extra_terms[:2])
    if names:
        return " or ".join(names[:4])
    if plan.company:
        return plan.company
    return events_phrase(plan.events) or "the words of your question"


def events_phrase(events: list[str]) -> str:
    ev = set(events)
    if not ev:
        return ""
    # "placements" only when the table lets every placement event through ("placed", or several of them);
    # one placement event alone is named as it is ("starts"), as the Events chip names it.
    placed = "placements" if len(PLACED_EVENTS & ev) > 1 or "placed" in ev else \
        {"start": "starts", "offer_accepted": "accepted offers"}.get(next(iter(PLACED_EVENTS & ev), ""), "placements")
    if PLACED_EVENTS & ev and ev <= set(PLACED_EVENTS) | {"offer"}:
        return placed
    names = {"submitted": "submissions", "interview": "interviews", "offer": "offers", "requirement": "requirements",
             "rejected": "rejections", "withdrawn": "withdrawals", "end": "contract ends", "other": "other events"}
    words = []
    if PLACED_EVENTS & ev:
        words.append(placed)
    words += [names[e] for e in events if e in names and names[e] not in words]
    if len(words) <= 1:
        return words[0] if words else ""
    return ", ".join(words[:-1]) + " or " + words[-1]


def _or_list(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + " or " + items[-1]


def _dates_chip(plan: Plan) -> dict | None:
    d1, d2 = _iso(plan.date_from), _iso(plan.date_to)
    if not d1 and not d2:
        return None
    if d1 and d2:
        span = _range_label(d1, d2)
    elif d1:
        span = f"from {_day_label(d1)}"
    else:
        span = f"until {_day_label(d2)}"
    if plan.date_meaning == "email":
        meaning, say = "email date", f"only {(d2 or d1).year}"
    else:
        meaning = "start or offer date" if PLACED_EVENTS & set(plan.events) else "date of the event"
        say = "dates mean email dates"
    return {"k": "Dates", "v": f"{span} ({meaning})", "say": say}


_SYMBOL_DISPLAY = {"csharp": "C#", "cplusplus": "C++", "dotnet": ".NET", "nodejs": "Node.js", "vuejs": "Vue.js"}


def _skill_label(family: str) -> str:
    for s in skills.TAXONOMY:
        if s.family == family:
            return s.label
    return family


def _display_alias(alias: str) -> str:
    words = []
    for w in alias.split():
        if w in _SYMBOL_DISPLAY:
            words.append(_SYMBOL_DISPLAY[w])
        elif len(w) <= 3 or (len(w) <= 5 and any(ch.isdigit() for ch in w)):
            words.append(w.upper())
        else:
            words.append(w[:1].upper() + w[1:])
    return " ".join(words)


def _aliases(family: str) -> list[str]:
    """Up to 3 other names of a skill family, for the Skills chip ("Java (also: J2EE, Spring Boot)")."""
    for s in skills.TAXONOMY:
        if s.family == family:
            seen = {loose(s.label)}
            out = []
            for a in s.aliases:
                shown = _display_alias(a)
                if loose(shown) not in seen:
                    seen.add(loose(shown))
                    out.append(shown)
            return out[:3]
    return []


def _looking_say(events: list[str]) -> str:
    ev = set(events)
    if not ev or ("submitted" in ev and not PLACED_EVENTS & ev):
        return "only placements"
    if PLACED_EVENTS & ev:
        return "include offers" if "offer" not in ev else "include submissions"
    return "include offers"


def chips(plan: Plan, *, stages: list[dict], piles: list[dict], also_found: list[dict] | None = None) -> list[dict]:
    """The "What I understood" chips. Each "say" is an example sentence refine.parse_local understands; an
    "ask" is a new question for the request box. Chips hold the user's own words and counts, never email text."""
    out: list[dict] = []
    if plan.route == "directory":
        return [{"k": "One row is", "v": "one person or company in this mailbox", "say": None},
                {"k": "Built from", "v": "email headers and attachments, no AI", "say": None}]
    if plan.route == "mails":
        out = [{"k": "Emails", "v": {"sent": "emails we sent", "received": "emails we received"}.get(
            plan.direction, "emails sent and received"), "say": None}]
        if plan.person:
            out.append({"k": "With", "v": plan.person, "say": None})
        dates = _dates_chip(plan)
        if dates:
            out.append({**dates, "say": None})
        if plan.extra_terms:
            out.append({"k": "Words", "v": ", ".join(plan.extra_terms), "say": None})
        out.append({"k": "One row is", "v": "one email", "say": None})
        out.append({"k": "Built from", "v": "the emails' headers, no AI", "say": None})
        return out
    if plan.route == "answer":
        out = [{"k": "Searched for", "v": what_text(plan), "say": None}]
        if plan.person:
            out.append({"k": "About", "v": plan.person, "say": None})
        dates = _dates_chip(plan)
        if dates:
            out.append({**dates, "say": None})
        if plan.company:
            out.append({"k": "Client or vendor", "v": plan.company, "say": None})
        out.append({"k": "Answered from", "v": "the emails that match best", "say": None})
        return out
    labels = skill_labels(plan)
    if plan.route == "person":
        out.append({"k": "About", "v": plan.person or "", "say": None})
    else:
        looking = " ".join(x for x in (" or ".join(labels[:3]), events_phrase(plan.events) or "candidates") if x)
        if plan.company:
            # the filter takes the company in any role (client, vendor, prime vendor, partner): "thru larkspur"
            looking += f" with {plan.company}"
        out.append({"k": "Looking for", "v": looking, "say": _looking_say(plan.events)})
        if labels:
            parts = []
            for family in plan.skills:
                alias = _aliases(family)
                label = _skill_label(family)
                parts.append(f"{label} (also: {', '.join(alias)})" if alias else label)
            parts += plan.skill_words
            say = f"{_skill_label(plan.skills[0])} anywhere in the resume" \
                if plan.skills and plan.skill_meaning == "job" else None
            out.append({"k": "Skills", "v": "; ".join(parts), "say": say})
        # "placed" stands for every placement event in the search and the table filter (funnel, table._Ctx),
        # so the chip names all of them: it must say what the answer actually holds.
        wanted = set(PLACED_EVENTS) if "placed" in plan.events else set(plan.events)
        placed = [e for e in EVENTS if e in PLACED_EVENTS and e in wanted]
        if placed and "placed" not in plan.events and wanted - PLACED_EVENTS:
            # A placement event asked together with others ("submissions and starts"): name every event the
            # table lets through, not the placement one alone.
            out.append({"k": "Events", "v": _or_list([EVENT_LABELS[e] for e in EVENTS if e in wanted]),
                        "say": None})
        elif placed:
            out.append({"k": "Placed means" if "placed" in plan.events or len(placed) > 1 else "Event",
                        "v": _or_list([EVENT_LABELS[e] for e in placed]),
                        "say": "only started" if placed != ["start"] else "only placements"})
    dates = _dates_chip(plan)
    if dates:
        out.append(dates)
    if plan.route != "person" and plan.row_kind in ("candidate", "event"):
        out.append({"k": "Vendor means", "v": "the company you sent the candidate to", "say": "add prime vendor column"})
    if plan.company:
        out.append({"k": "Client or vendor", "v": plan.company, "say": "any client"})
    out.append({"k": "One row is", "v": _row_phrase(plan.row_kind), "say": None})
    linked = next((s for s in stages if s.get("name") == "candidates" and s.get("count")), None)
    if linked and labels:
        out.append({"k": "Also searched", "v": f"candidates linked to {' or '.join(labels[:3])} resumes or submissions",
                    "say": None})
    aside = [f"{p['count']} {p['label']}" for p in piles if p.get("count")]
    if aside:
        out.append({"k": "Set aside", "v": "; ".join(aside), "say": None})
    for other in (also_found or [])[:5]:
        who = other.get("email") or other.get("name") or ""
        name = other.get("name") or ""
        v = f"{name} <{other['email']}>" if name and other.get("email") else (name or who)
        n = other.get("n_items")
        if n:
            v += f" ({n} email{'s' if n != 1 else ''})"
        out.append({"k": "Also found", "v": v, "say": None, "ask": f"What do we know about {who}"})
    return out
