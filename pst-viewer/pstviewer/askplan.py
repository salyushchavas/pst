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

from . import askchat, prompts, skills
from .aitypes import BadOutput, ChatRequest, ChatResult, OutputTruncated, Refused, RequestTooLarge
from .askstore import Plan
from .cues import EVENTS, PLACED_EVENTS
from .llm import estimate_tokens
from .search import _fts_term
from .textutil import PHONE_RE, emails_in, loose, norm, norm_phone

PLAN_MAX_OUTPUT = 2000
# Every field the user names is a visible column: a long question ("name, email, phone, ... start date") gets
# all of them, never the first 10 with the rest silently dropped.
MAX_COLUMNS = len(prompts.FIELDS)
MAX_SKILL_WORDS = 5
MAX_EXTRA_TERMS = 5
RULES_ASSUMPTION = "Understood with simple rules"

# "unsupported" is no longer chosen: older stored plans and a model that still says it are read as "answer".
ROUTES = ("table", "directory", "person", "mails", "files", "answer", "unsupported")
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
    "offer_accepted": "offer accepted", "placed": "placed", "working": "working (timesheet or invoice)",
    "start": "started", "end": "ended",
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
# Dates said relative to now: "last year", "this month", "past 6 months", "3 weeks ago", "recent", "ytd". Never
# "the last week of december", "the last 10 days of november": part of a month, read like "the final week of it"
_RELATIVE = re.compile(r"(?i)\b(?:last|this|next|previous|past|prior|coming)\s+(?:\d+\s+|few\s+|couple\s+(?:of\s+)?)?"
                       r"(?:years?|yrs?|months?|quarters?|weeks?|days?)\b(?!\s+of\b)|\bago\b|\brecent(?:ly)?\b|\blately\b|"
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
    (re.compile(r"\b(time\s?sheets?|invoices?|invoiced)\b", re.I), ("working",)),
    (re.compile(r"\b(requirement\w*|job openings?|openings?|reqs?)\b", re.I), ("requirement",)),
)


# --------------------------------------------------------------------------------------------- columns

def _label(field: str) -> str:
    return prompts.FIELD_LABELS.get(field, field.replace("_", " ").capitalize())


# Column words a request lists ("name, email, phone, vendor, client, rate, start date"), longest first so
# "start date" is read before "date" and "recruiter email" before "email". Only words that name one field.
_NAMED_FIELDS = (
    (r"(?:latest|last|most recent) email(?: date)?|last contacted|last contact", "last_email"),
    (r"vendor contact(?:'s)? email", "vendor_contact_email"),
    (r"vendor contacts?", "vendor_contact_name"),
    (r"recruiter(?:'s)? emails?", "recruiter_email"),
    (r"recruiters?", "recruiter_name"),
    (r"implementation partners?", "implementation_partner"),
    (r"prime vendors?|prime", "prime_vendor"),
    (r"vendors?(?: names?)?", "vendor"),
    (r"(?:end clients?|clients?|customers?)(?: names?)?", "end_client"),
    (r"(?:person|perosn|candidate|consultant|employee)s?(?:['’]s?)? (?:e-?mails?|email addresses?)", "candidate_email"),
    (r"(?:event|placement|submission) dates?", "event_date"),
    (r"email dates?", "last_email"),
    (r"(?:email|e-mail|mail) (?:address(?:es)?|ids?)|e-?mail", "candidate_email"),
    (r"phone numbers?|phones?|mobile(?: numbers?)?|contact numbers?", "candidate_phone"),
    (r"(?:candidate|person|perosn|employee|full|consultant)(?:'s)? names?|names?", "candidate_name"),
    (r"(?:bill|pay) rates?|rates?", "rate"),
    (r"(?:rate|tax) terms", "rate_terms"),
    (r"(?:project |contract )?(?:start(?:ing)?|joining) dates?", "start_date"),
    (r"(?:project |contract )?(?:end(?:ing)?|finish) dates?", "end_date"),
    (r"job titles?|titles?|roles?|positions?", "job_title"),
    (r"technolog(?:y|ies)(?: names?)?|skills?|tech stack", "technology"),
    (r"locations?|cit(?:y|ies)", "location"),
    (r"visa(?: status)?|work authori[sz]ation", "work_authorization"),
    (r"(?:job|req|requirement) ids?", "job_id"),
)
# A list of headings describes the output, not search terms. The same grammar is
# used after a failed PLAN and when the model leaves out a requested heading.
_REPORT_FIELDS = _NAMED_FIELDS + (
    (r"(?:project |contract )?start(?:ing)? times?", "start_time"),
    (r"(?:project |contract )?(?:end(?:ing)?|finish) times?", "end_time"),
    (r"(?:how (?:many|much) )?dol{1,2}ars?|amounts?", "amount"),
    (r"(?:e-?mails|dates?|person)", "generic"),
    (r"(?:project|contract) start", "start_date"),
    (r"(?:project|contract) end", "end_date"),
)
_NAMED_FIELD_RE = re.compile(r"(?i)\b(?:" + "|".join(f"(?P<f{i}>{p})" for i, (p, _) in enumerate(_REPORT_FIELDS))
                             + r")\b")
_EXTRA_LABELS = {"start_time": "Start time", "end_time": "End time", "amount": "Amount or rate"}
_COLUMN_LIST = re.compile(r"(?i)\b(?:columns?|fields?)\s*:\s*([^\n]+)")
_REPORT_WORDS = re.compile(r"(?i)\b(?:excel|xlsx?|spreadsheet|csv|table|columns|fields|report|list|show|export)\b")
_FILLER = re.compile(r"(?i)\b(?:list|show|me|i|want|need|like|give|make|create|build|prepare|generate|export|"
                     r"please|a|an|the|that|this|all|each|for|and|with|in|as|their|of|to|per|by|project[s]?|"
                     r"candidates?|consultants?|people|persons?|excel|xlsx?|sheet|spreadsheet|csv|table|"
                     r"answer|use|columns?|fields?|report|include|including|s\.?no)\b")


_VIEW_SUFFIX = re.compile(
    r"(?:\nColumns: [^\n]*)?\n(?:Export the answer as Excel|Use a table|Use a numbered list|"
    r"Answer briefly|Explain in detail)\.$")


def _question_text(text: str) -> str:
    """Keep the composer's presentation settings out of keyword and criteria matching."""
    return _VIEW_SUFFIX.sub("", text or "")


def requested_columns(text: str) -> list[str]:
    """Explicit headings in any domain. Prefer the last set on a follow-up."""
    matches = _COLUMN_LIST.findall(text)
    if not matches:
        return []
    labels = {}
    for raw in matches[-1].split(","):
        label = _clean(raw, 60)
        if label:
            labels.setdefault(label.casefold(), label)
    return list(labels.values())


def _headings(text: str, *, report: bool = False) -> list[str]:
    out = []
    for m in _NAMED_FIELD_RE.finditer(text):
        field = _REPORT_FIELDS[int(m.lastgroup[1:])][1]
        if field == "generic":
            # Bare date or plural emails can also be part of a question about messages.
            if not report:
                continue
            word = m[0].lower()
            field = "last_email" if word.startswith("date") else "candidate_name" if word == "person" else "candidate_email"
        if field not in out:
            out.append(field)
    return out


def named_fields(request: str) -> list[str]:
    """Two or more named standard fields, in first-mention order."""
    out = [f for f in _headings(request or "") if f in prompts.FIELDS]
    return out if len(out) >= 2 else []


def _report_columns(request: str) -> list[tuple[str, str]]:
    """Map a list of staffing fields. Other domains use the general mailbox lookup."""
    if not _REPORT_WORDS.search(request):
        return []
    explicit = requested_columns(request)
    headings = []
    if explicit:
        # Match only whole headings. "Team name" is different from "Name".
        for label in explicit:
            match = _NAMED_FIELD_RE.fullmatch(label)
            headings.append((_headings(label, report=True)[0], "") if match else ("custom", label))
    else:
        headings = [(f, "") for f in _headings(request, report=True)]
    fields = {f for f, _ in headings}
    if len(headings) < 3 or not (
            {"candidate_name", "candidate_email"} & fields and
            {"technology", "rate", "start_date", "end_date", "start_time", "end_time", "vendor"} & fields):
        return []
    labels = {"last_email": "Latest email date", "candidate_name": "Person", "candidate_email": "Email"}
    out = []
    slots = iter(prompts.COL_FIELDS)
    for field, custom in headings:
        if field in ("start_time", "end_time"):
            day = field.replace("_time", "_date")
            if day not in fields:
                out.append((day, _label(day)))
        label = custom or _EXTRA_LABELS.get(field)
        if label:
            slot = next(slots, None)
            if slot is None:
                return []  # leave wider custom reports to the general planner
            out.append((slot, label))
        else:
            out.append((field, labels.get(field, _label(field))))
    return out


def _column_only_plan(text: str, source: str) -> Plan | None:
    """Only override a route if the whole question is a list of known headings.
    Any remaining name, constraint or unfamiliar phrase stays with normal planning."""
    cols = _report_columns(text)
    if not cols or re.search(r"\w", _FILLER.sub("", _NAMED_FIELD_RE.sub("", text))):
        return None
    project = bool(re.search(r"(?i)\bprojects?\b", text))
    kind = "event" if project else "candidate"
    return _empty_plan("table", kind, "one person per conversation" if project else "one candidate",
                       build_columns(kind, cols), source=source)


def _rule_columns(row_kind: str, text: str) -> list[tuple[str, str]]:
    """The columns a request lists, led by what a row is (the candidate's name) when it does not list that."""
    named = named_fields(text)
    first = DEFAULT_COLUMNS.get(row_kind, DEFAULT_COLUMNS["candidate"])[0]
    return [(f, "") for f in ([first] if named and first not in named else []) + named]


def build_columns(row_kind: str, wanted: list[tuple[str, str]]) -> list[dict]:
    """Visible columns for the fields the user wanted (deduped by field; the row kind's defaults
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
# sorted by company", "everyone in bluepeak", "everyone we emailed in 2024"): the list is built, then those words
# are its first change (one REFINE call).
_IN_MAILBOX = re.compile(r"(?i)\b(?:who\s+is|who'?s|that\s+(?:is|are))\s+in\s+(?:this|my|our|the)\s+mailbox\b|"
                         r"\bin\s+(?:this|my|our|the|your)\s+(?:mailbox|pst(?:\s+file)?|file|inbox|e-?mails?|mails?|"
                         r"contacts|address\s+book|outlook|account|archive|directory|list)\b|"
                         # "everyone in it", "all contacts in a table", "everyone in excel": not which of them
                         r"\bin\s+(?:it|here|there|total|all|full|general|excel|csv|pdf|word)\b|\bhere\b|"
                         # "everyone in a pdf", "in an excel sheet", "in a word file", "in one big list": a file
                         # or the shape of the list, not which of them
                         r"\bin\s+(?:a|an|one)\s+(?:(?:big|single|simple|plain|nice|full|long|complete|new|"
                         r"separate|ms|microsoft)\s+)*(?:pdf|excel|csv|word|docx?|document|list|table|spreadsheet|"
                         r"sheet|file|workbook)(?:\s+(?:file|sheet|doc|document|format|form|spreadsheet|workbook))?\b|"
                         # "everyone in the whole mailbox", "in the entire pst": all of it
                         r"\bin\s+(?:the|this|my|our|your)\s+(?:whole|entire|full|complete)\s+(?:mailbox|pst(?:\s+file)?|"
                         r"file|inbox|archive|account|list|directory|outlook)\b")
_NARROWS = re.compile(r"(?i)\b(?:except|exclud\w*|but|other\s+than|apart|aside|besides?|minus|save\s+for|barring|"
                      r"without|not|no|omit\w*|skip\w*|ignor\w*|leav\w*\s+out|remov\w*|drop\w*|hid(?:e|ing)|"
                      r"only|just|from|at|who|whom|whose|that|which|named|called|work(?:s|ed|ing)?|based|located|"
                      r"with\s+(?:a|an|no|any|at\s+least|more|less|over|under)|over|under|more|less|fewer|most|least|"
                      r"top|first\s+\d+|last\s+\d+|newest|oldest|latest|recent(?:ly)?|lately|sort(?:ed)?|"
                      r"order(?:ed)?|alphabetic\w*|by|"
                      # when: "everyone from 2023", "everyone we emailed last month", "everyone since march"
                      r"(?:19|20)\d\d|january|february|march|april|june|july|august|september|october|november|"
                      r"december|today|yesterday|weeks?|months?|years?|quarters?|since|until|till|before|after|during|"
                      r"between|ago|"
                      # "everyone we emailed", "everyone I've never written to": who did something with them
                      r"(?:we|i)(?:'ve|'d)?\s+(?:have\s+|had\s+|ever\s+|never\s+|recently\s+|did\s+not\s+|"
                      r"didn'?t\s+|haven'?t\s+)*(?:e-?mail(?:ed)?|mail(?:ed)?|sent|send|wrote|written|contact(?:ed)?|"
                      r"receiv(?:e|ed)|got|get|hired?|placed?|met|meet|spoke|talk(?:ed)?|call(?:ed)?|"
                      r"work(?:ed)?|repl(?:y|ied)|answer(?:ed)?|heard))\b|@|"
                      # "everyone in bluepeak", "all people in our company": what is left of "in" names which
                      r"\bin\s+[^\s?.!,;]")
# "all vendors", "all the clients": some of everyone ("with their vendor" or "and clients" asks for a column)
_ROLES = re.compile(r"(?i)(?<!their\s)(?<!with\s)(?<!and\s)\b(?:vendors?|clients?|customers?|suppliers?|partners?|"
                    r"candidates?|recruiters?|consultants?|contractors?|employees?|colleagues?|co-?workers?|"
                    r"managers?|staff)\b")


# "who sent or received everything", "senders and recipients of all mails", "to whom did we send it": the
# emails themselves, each with who sent it and who got it, never the list of people in the mailbox.
_SEND_WORDS = re.compile(r"(?i)\b(?:who|whom)\s+(?:\w+\s+){0,3}?(?:sent|sends?|sending|received|receives?|"
                         r"receiving|got|gets|wrote|writes|e-?mailed|mailed|forwarded|replied|cc'?d)\b|"
                         r"\bsenders?\b|\brecipients?\b|\breceivers?\b|\b(?:from|to)\s+whom\b|"
                         r"\b(?:sent|received)\s+by\s+whom\b")
# How many emails (or emails counted per month, sender, domain …): counted exactly by the lookup ("answer"), never
# a table that reads every matching conversation ("how many emails we got each month in 2026, as a table" was
# once planned as one: about 1,600 AI calls for a count the mailbox gives at once)
EMAIL_COUNT = re.compile(
    r"(?i)\b(?:how\s+many|number\s+of|count(?:\s+of)?|total(?:\s+number\s+of)?|the\s+most)\s+(?:\w+\s+){0,2}?"
    r"(?:e-?mails|e-?mail\s+messages|messages|mails)\b|"
    r"\b(?:e-?mails|messages|mails)\s+(?:(?:we|i)\s+(?:got|get|received|sent)\s+|came\s+in\s+|were\s+sent\s+)?"
    r"(?:per|each|every|by)\s+(?:month|year|week|day|quarter|sender|domain|folder|person|vendor|client|company|"
    r"recipient)\b|\bbusiest\s+(?:month|week|day|year|quarter)\b|"
    r"\b(?:month|week|day|year|quarter)\s+(?:was|is|were)\s+(?:the\s+)?busiest\b")
# A question made only of these words asks for every email with its sender and recipients.
_ALL_MAIL_WORDS = re.compile(r"(?i)^(?:\s|[,?.!/&+-]|\b(?:show|list|give|tell|find|get|me|us|who|whom|all|"
                             r"everything|every|each|both|and|or|of|the|this|our|my|in|is|are|was|were|has|have|"
                             r"had|did|do|does|it|them|with|their|mailbox|pst|file|inbox|email|emails|e-mails?|"
                             r"mails?|messages?|sent|send|sends|received|receive|receives|got|sender|senders|"
                             r"recipient|recipients|receiver|receivers|from|to|whom|by|please|pls|plz|bro|"
                             r"what|which|one|ones|that|ever|anything|everyone|everybody)\b)+$")


def with_cc(plan: Plan, request: str) -> Plan:
    """A question about who received emails shows the Cc column too: those people received them as well."""
    if plan.route == "mails" and _SEND_WORDS.search(request or ""):
        for c in plan.columns:
            if c.get("key") == "cc":
                c["hidden"] = False
    return plan


def asks_all_mail(request: str) -> bool:
    """ "Who sent or received everything", "senders and recipients of all emails": every email, listed."""
    text = request or ""
    return bool(_SEND_WORDS.search(text) and _ALL_MAIL_WORDS.match(text.strip()))


def directory_narrows(request: str) -> bool:
    """A question for everyone in the mailbox that also says which of them, or in what order."""
    text = _question_text(request)
    return bool(_ROLES.search(text) or _NARROWS.search(_IN_MAILBOX.sub(" ", _DIRECTORY.sub(" ", text))))


def directory_plan(request: str) -> Plan:
    """The plan of an "Everyone in this mailbox" ask (no AI)."""
    from .people import directory_columns     # people sits above askplan in the import order
    return _empty_plan("directory", "candidate", "one person or company in this mailbox",
                       directory_columns(request), source="quick", date_meaning="email")


def person_plan(person: str, *, source: str = "quick") -> Plan:
    """The plan of a question about one person (by email address, or by name after PLAN or the rules)."""
    return _empty_plan("person", "person_event", f"one event about {person}"[:200],
                       build_columns("person_event", []), source=source, person=person)


def quick_route(request: str, *, today: date | None = None, stats: dict | None = None,
                known: Callable[[str], bool | None] | None = None) -> Plan | None:
    """Directory, mail-list and email-address person questions, answered without the PLAN call. A mail list only
    when every word of the question is understood (mails_request). `today` and `stats` (mailbox_stats) read the
    dates of a mail list; without them a month named alone is this year's. known: who is in this mailbox
    (mails.is_known), also carried by mails.mailbox_dates ("did we send invoices": no one here is called that)."""
    known = known or getattr(stats, "known", None)
    text = spelled(request or "", known)       # "emails we recieved from selma", "mails frm rhea"
    if askchat.glued(text):
        return None        # "Everyone in this mailbox (follow-up: and emails to selma?)": the AI reads it (PLAN)
    report = _column_only_plan(request, "rules")
    if report:
        return report
    # "resumes we received from rhea", "pdfs from 2024": the attachments themselves
    found_files = files_request(text, known, today=today, stats=stats)
    if found_files is not None:
        return files_plan_for(text, found_files, today=today, stats=stats)
    # "emails from everyone except rhea", "emails to all vendors": emails, never the list of everyone
    asks_mails = _mail_reading(text) is not None
    if asks_all_mail(text):
        return with_cc(mails_plan_for(text, {"person": None, "direction": "any", "terms": []}, today=today,
                                      stats=stats), text)
    if _DIRECTORY.search(text) and not _TABLE_WORDS.search(text) and not skills.scan(text) and not asks_mails \
            and not _SEND_WORDS.search(text):
        return directory_plan(text)
    found = mails_request(text, known)
    if found is not None:
        return mails_plan_for(text, found, today=today, stats=stats)
    if asks_mails:
        # "first email from x@y", "emails from x@y about the 2023 audit": emails the rules did not read in full,
        # for PLAN; never the person's timeline, which would drop the dates, words and direction asked for
        return None
    addresses = emails_in(text)
    if len(addresses) == 1:
        rest = re.sub(re.escape(addresses[0]), " ", text, flags=re.I)     # emails_in gives the address in lower case
        rest_words = re.findall(r"[A-Za-z]+(?:['’][a-z]+)?", rest)
        # "who is x@y", "tell me about x@y", "x@y?": the person's timeline. Only those words: "the ones x@y sent",
        # "the latest from x@y", "did x@y reply" ask for emails, which PLAN (or the list above) reads
        if (_PERSON_WORDS.search(rest) or len(rest_words) <= 3) and \
                all(w.lower().replace("’", "'") in _ABOUT_SOMEONE for w in rest_words):
            return person_plan(addresses[0])
    return None


# the words of a question about the person at an address ("what do we know about x@y", "show me the history with
# x@y", "info on x@y please")
_ABOUT_SOMEONE = frozenset("""
who is who's whos was tell me us everything all about what do does we you i know history of with timeline profile
details detail on for info information please pls kindly show give the a an this that person contact summary
overview background can could would full whole complete look up lookup and how summarize summarise describe
""".split())


# --------------------------------------------------------------------------------------------- mail lists
# "How many emails did we send to rhea@bluepeak.com, list them", "emails from Bob about the invoice in March":
# the emails themselves, counted and listed from their headers (mails.py), with no AI.
# ("replies from x@y" asks for emails too: PLAN reads which, never the person's timeline)
_MAIL_NOUN = r"(?:e-?mails?|mails?|messages?|correspondence|threads?|repl(?:y|ies))"
_MAILS = re.compile(r"(?i)\b(?:how\s+many|number\s+of|count(?:\s+(?:of|the|all))?|total|list|show|give\s+me|"
                    r"find|get|pull|export|print|all|every)\b[\w\s,'-]{0,40}?\b" + _MAIL_NOUN + r"\b"
                    r"|\b" + _MAIL_NOUN + r"\s+(?:(?:we|i|you|\S+@\S+)\s+)?(?:sent|send|received|got|exchanged|"
                    r"from|to|with|by|between|about|regarding|mentioning)\b"
                    r"|\b(?:did|have|has)\s+(?:we|i|you|he|she|they|\S+@\S+|[A-Za-z]+)\s+(?:ever\s+)?(?:sent|send|"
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
_US = r"(?:us|me|myself|ourselves)"
# "sent to Rhea" is ours; "sent to me", "emails to us" are theirs
_SENT = re.compile(r"(?i)\b(?:we|i|us|our\s+side)\s+(?:have\s+|had\s+|ever\s+)?(?:sent|send|wrote|written|"
                   r"e-?mail(?:ed)?|mailed|replied|messaged)\b|\b(?:sent|send|wrote|mailed|e-?mailed)\s+to\b"
                   r"(?!\s+" + _US + r"\b)|\bto\s+(?=\S+@)|\b(?:outgoing|outbox|sent\s+items)\b|"
                   # "all sent emails": the Sent folder's ("how many emails were sent": by whom? PLAN reads it)
                   r"\bsent\s+(?:e-?mails?|mails?|messages?)\b")
_RECEIVED = re.compile(r"(?i)\b(?:received|receive|got|incoming|inbox)\b|\b(?:we|i)\s+(?:ever\s+)?get\b|\b(?:from|by)\s+(?=\S+@)|"
                       r"\b(?:sent|wrote|written|e-?mailed|mailed|addressed)\s+(?:to\s+)?" + _US + r"\b|"
                       r"\b" + _MAIL_NOUN + r"\s+(?:addressed\s+)?to\s+" + _US + r"\b|"
                       # "did ben send", "did rhea@x.test ever email us", "did ben mail the contract": theirs
                       r"\bdid\s+(?!we\b|i\b|you\b)\S+\s+(?:ever\s+)?(?:send|e-?mail|mail|write)\b|"
                       # "emails rhea@x.test sent": theirs
                       r"\S@\S+\s+(?:has\s+|had\s+)?(?:sent|wrote|e-?mailed|forwarded)\b")
# "emails to and from Rhea", "to/from rhea", "sent and received", "we got and sent", "did we send and receive":
# both ways
_SENT_WORD, _GOT_WORD = r"(?:sent|send)", r"(?:received|receive|got|get)"
_BOTH_WAYS = re.compile(r"(?i)\b(?:" + _SENT_WORD + r"\s*(?:and|or|&|/|plus)\s*" + _GOT_WORD + r"|" + _GOT_WORD +
                        r"\s*(?:and|or|&|/|plus)\s*" + _SENT_WORD + r"|to\s*(?:and|or|&|/)\s*from|"
                        r"from\s*(?:and|or|&|/)\s*to|both\s+ways|both\s+directions|either\s+way|in\s+and\s+out)\b")
_ABOUT = re.compile(r"(?i)\b(?:about|regarding|concerning|re:?|mention(?:s|ed|ing)?|contain(?:s|ing)?|"
                    r"with\s+(?:the\s+)?(?:subject|words?|phrase))\s+(?:the\s+)?[\"'“]?(.+?)[\"'”]?(?=\s+(?:from|to|"
                    r"with|by|in|since|before|after|between|during|on|last|this|sent|received|and\s+(?:list|show|"
                    r"make|give|put|export))\b|\s*[?.!,;]|$)")
# Who the emails were with, named rather than written as an address: "sent to Rhea Castellan", "from northwind",
# "did dana send". Up to three words, stopping at a word that is not part of a name.
_WHO_CUE = re.compile(r"(?i)(?=\b(to|from|with|by|between)\s+((?:[A-Za-z][\w.'&-]*\s*){1,3}))")
# words that end a name typed before them ("from rhea newest first", "to selma ordered by date", "dana to rhea",
# "from rhea except march", "we sent out to rhea", "from ben on friday"). Words that change what is asked stay out
# of _NOT_NAME, which a follow-up passes over ("except ben" is not "ben").
_NAME_END = frozenset("""
to from with by cc bcc newest oldest first latest earliest recent recently ordered sorted sort order date dates
please only ascending descending asc desc sent received subject subjects listed list since until till during
older newer most least often frequently top except excluding without besides not unread flagged attached
replies reply replied forwarded concerning mention mentions mentioned onwards through thru starting beginning
dated within mine ours out over past previous prior current quarter half second third fourth final ytd
monday tuesday wednesday thursday friday saturday sunday weekend anything something everything nothing
""".split())
# "emails between me and Selma": with Selma, both ways
_BETWEEN_US = re.compile(r"(?i)\bbetween\s+(?:me|us|myself|ourselves)\s+and\s+([A-Za-z][\w.'-]*(?:\s+[A-Z][\w.'-]*)?)")
# "emails from me to Rhea", "sent from us": ours
_FROM_US = re.compile(r"(?i)\b(?:from|by)\s+(?:me|us|myself|our\s+side)\b")
# "did dana send", "did selma ever email us": who sent them ("did she ever", "did anyone": no one named)
_DID_WHO = re.compile(r"(?i)\bdid\s+([A-Za-z][\w.'-]+)\s+(?:ever\s+)?(?:send|e-?mail|mail|write)\b")
# "how many times did we email Selma", "have I written to Rhea Castellan", "how many have we sent rhea": who we
# wrote to
_WE_WROTE = re.compile(r"(?i)\b(?:we|i)\s+(?:ever\s+|have\s+|had\s+)?(?P<verb>e-?mail(?:ed)?|mail(?:ed)?|"
                       r"messag(?:e|ed)|(?:wrote|written)\s+to|sent|send)\s+"
                       r"(?P<who>[A-Za-z][\w.'-]+(?:\s+[A-Z][\w.'-]+){0,2})")
# "the messages Rhea sent about Guidewire": who sent them (a capitalised name)
_THEY_SENT = re.compile(r"(?i:\b" + _MAIL_NOUN + r")\s+(?:that\s+)?([A-Z][\w.'-]*(?:\s+[A-Z][\w.'-]*){0,2})\s+"
                        r"(?:has\s+|had\s+)?(?:sent|wrote|e-?mailed|forwarded)\b")
# "show emails rhea sent": one name typed in lower case
_THEY_SENT_LOW = re.compile(r"(?i)\b" + _MAIL_NOUN + r"\s+(?:that\s+)?([a-z][\w.'-]*)\s+(?:has\s+|had\s+)?"
                            r"(?:sent|wrote|e-?mailed|forwarded)\b")
_NOT_SENDER = frozenset("were was been being have has had already just ever never also still not who which "
                        "someone they she he".split())
# "did Ben send the contract": what was sent, searched as words (from the verb on: who sent it is read apart)
_DID_WHAT = re.compile(r"(?i)\bdid\s+\S+\s+(?:ever\s+)?(?P<verb>send|e-?mail|mail|write|forward)\s+"
                       r"(?P<us>(?:us|me)\s+)?(?P<what>.{1,120})$")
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
# never someone: "emails from others", "emails to the rest" (who is not in the answer above, which only the AI
# knows). Still words to find in a topic ("about other expenses", "about rest days", "remainder payment").
_NEVER_SOMEONE = frozenset("others other rest remainder remaining else".split())
# "about the remaining", "the remaining ones", "about the others", "the rest of them", "anything else": the rows
# not in the answer above, never a word to find ("about remaining work", "the remaining hours", "about other
# expenses", "about the rest api" are words to find)
_REMAINING = re.compile(r"(?i)\bthe\s+(?:remaining|others|rest)\b(?=[\s?.!,;]*$)|\bremaining\s+(?:ones?|rows?|"
                        r"people|persons?|contacts?|e-?mails?|mails?|messages?|names?|companies|entries|results)\b|"
                        r"\bthe\s+rest\s+of\b|\belse\b")
# a word inside a name that never is one: a quarter, a half year or anything with a digit ("q1", "2024-03-05"), or
# two months joined ("march-may")
_NOT_NAME_WORD = re.compile(r"(?i)^(?:q[1-4]|h[12])$|\d|^" + _MONTH_WORD + r"\.?[-–/](?:" + _MONTH_WORD + r"|\d)")


# Well-known misspellings of the words a question for emails is read by ("emails we recieved", "emials from ben").
# Only these: any other misspelling is for PLAN.
_MISSPELT = {"recieved": "received", "recived": "received", "recieve": "receive", "emials": "emails",
             "emial": "email"}
_MISSPELT_RE = re.compile(r"(?i)\b(" + "|".join(_MISSPELT) + r")\b")
# "mails frm rhea", "emails form selma": "from" mistyped, read so only right after a word for emails or for getting
# them and before an address or someone this mailbox has ("the email form selma filled", "emails form data",
# "emails about frm": never)
_FROM_TYPO = re.compile(r"(?i)(\b(?:" + _MAIL_NOUN + r"|received|got)\s+)(frm|form)(\s+)(\S+@\S+|[A-Za-z][\w.'-]*)")


def spelled(text: str, known: Callable[[str], bool | None] | None = None) -> str:
    """The question with the well-known misspellings of its reading words put right (_MISSPELT; "frm"/"form" as
    "from" only before an address, or before a name `known` says is someone here)."""
    text = _MISSPELT_RE.sub(lambda m: _MISSPELT[m.group(1).lower()], text or "")

    def fix(m: re.Match) -> str:
        who = m.group(4).rstrip(".,;:!?")
        # the whole name that follows, as "from" would read it ("the email form selma filled": "selma filled",
        # no one here)
        name = _name_words(text[m.start(4):m.start(4) + 80])
        sure = "@" in who or (known is not None and not _ends_name(who) and known(name) is True)
        return m.group(1) + ("from" if sure else m.group(2)) + m.group(3) + m.group(4)
    return _FROM_TYPO.sub(fix, text)


def _ends_name(word: str) -> bool:
    low = word.lower()
    # ("emails to overseas clients": no one named; "emails from Ahead Talent": a name)
    return not word or low in _NOT_NAME or low in _NEVER_SOMEONE or low in _RULE_STOP or low in _NAME_END \
        or (word.islower() and low in _ADVERBS) or bool(_YEAR.fullmatch(word)) or bool(re.fullmatch(_MONTH_WORD, low)) \
        or bool(_NOT_NAME_WORD.search(word))


def _adverb(word: str) -> bool:
    """A word that says when, how or how often ("earlier", "via", "internally", "quickly", "weekly", "daily"),
    never a name typed in lower case. A short name that ends the same way ("emily", "kelly") is a name; a longer
    one ("shelly") is read as one only when someone in this mailbox has it (_mail_reading), else PLAN reads it."""
    low = word.lower()
    return low in _ADVERBS or (word.islower() and len(low) > 4 and low.endswith("ly")
                               and (len(low) > 5 or low in _SHORT_LY))


# the words of five letters that end in "ly" and say how or when ("emails we sent daily"); any other ("emily",
# "kelly", "molly") is a name
_SHORT_LY = frozenset("daily fully truly newly oddly badly sadly madly hotly shyly slyly wryly dryly gaily lowly "
                      "apply reply".split())


def _mail_reading(text: str, known: Callable[[str], bool | None] | None = None) -> dict | None:
    """What a question for emails asks, read word by word: {"person", "direction", "terms"}, with how the person
    was named ("cue"), the direction its words say ("said") and where the words to find stand ("span"). None
    when it does not ask for emails themselves. known(name) (mails.is_known, when the mailbox is open): is it
    someone here? Without it a lower-case word after "send" is neither someone nor what was sent (PLAN reads it)."""
    text = text or ""
    if not _MAILS.search(text) or _NOT_MAILS.search(text) or _COMPOSE.match(text):
        return None
    addresses = emails_in(text)
    rest = re.sub(r"\S+@\S+", lambda m: " " * len(m.group(0)), text)        # same length: places stay
    # "emails from selma about offer", "with the word interview": a skill or event word only as the word to find
    # is searched as typed (the answer says it lists the emails that mention it)
    topic = _ABOUT.search(rest)
    outside = text if not topic else text[:topic.start(1)] + " " * (topic.end(1) - topic.start(1)) + \
        text[topic.end(1):]
    if len(addresses) > 1 or (not addresses and (_TABLE_WORDS.search(outside) or skills.scan(outside))):
        # "list candidates we submitted by email", "Java emails": rows read from what the emails say
        return None
    sent, received = bool(_SENT.search(text)), bool(_RECEIVED.search(text))
    said = "sent" if sent and not received else "received" if received and not sent else ""
    # "emails I sent to myself": ours and theirs at once, which only PLAN can tell apart
    both = sent and received and not _BOTH_WAYS.search(text)
    person, cue = (addresses[0], "address") if addresses else (None, "")
    they = None if person else (_THEY_SENT.search(rest) or _THEY_SENT_LOW.search(rest))
    if they and they.group(1).split()[0].lower() not in _NOT_NAME | _NOT_SENDER | _NEVER_SOMEONE \
            and not they.group(1).lower().endswith("ly"):
        person, cue, sent, received = they.group(1), "they", False, True
    if not person:
        we = _WE_WROTE.search(rest)
        first = we.group("who").split()[0].strip(".,;:!?'\"") if we else ""
        # "have we sent so far", "emails we sent as a pdf", "did we send ever", "emails we sent earlier", "we
        # sent via outlook": no one named. Only a name typed with no "to" is read here ("we sent Rhea", "did we
        # email marcus", "have we emailed emily"; "we sent to rhea" is read below). In lower case after "send"
        # ("did we send rhea", "did we send invoices", "have we sent contract") or a longer word in ly ("shelly",
        # "internally"), it is someone only when this mailbox has them (known); else what was sent, or for PLAN.
        sending = bool(we) and we.group("verb").lower() in ("sent", "send")
        if we and not _ends_name(first) and first.lower() not in _MAIL_FILLER and first.lower() not in _ADVERBS:
            ask = first.islower() and (sending or _adverb(first))
            # more of the name only when capitalised ("we sent Rhea Castellan"), or when someone here has the whole
            # of it ("did we email rhea castellan"); "did we send rhea invoices", "did we email selma updates": PLAN
            # ("have i written to rhea castellan": read below, after "to", as "emails to rhea castellan" is)
            who = re.match(r"\S+(?:\s+[A-Z][\w.'-]+)*", we.group("who")).group(0)
            longer = _name_words(we.group("who"))
            cut = len(longer.split()) > len(_name_words(who).split())
            if cut and known is not None and known(longer) is True:
                who, cut = longer, False
            if not cut and (not ask or (known is not None and known(first) is True)):
                person, cue, sent, received = _name_words(who), "we", True, False
    if not person:
        person, cue = _named_cue(rest)
        # "emails from Bob", "everything we got by Rhea": theirs; "emails to Selma", "from me to Rhea": ours
        if _FROM_US.search(rest) and cue != "between":
            sent, received = True, False
        elif cue == "between":
            sent = received = False
        elif person and not (sent or received):
            sent, received = cue == "to", cue in ("from", "by")
    if not person and not (sent or received) and known is not None:
        # "all mails rhea", "emails selma about offer": a name right after the word for emails, with no "to" or
        # "from", is read only when this mailbox has someone called that; the emails with them, both ways
        person, cue = _bare_who(rest, known)
    if _BOTH_WAYS.search(text):
        sent = received = False
    direction = "sent" if sent and not received else "received" if received and not sent else "any"
    terms: list[str] = []
    span = None
    m = _ABOUT.search(rest)
    did = None if m else _DID_WHAT.search(text)     # "did ben@x.test send": the address is who (same places)
    if m or did:
        # "about the invoice": from "about"; "did ben ever send the invoice": from "send", so a word between
        # "did" and it that was not read as the person ("did she", "did anyone") is still read (_understood)
        start, (g1, g2) = (m.start(), m.span(1)) if m else (did.start("verb"), did.span("what"))
        named = {w.lower() for w in re.findall(r"[\w.'-]+", person or "")}
        # "did selma send in the past six months", "did we send emails in the past week": the dates say when,
        # never words to find (each date read exactly is taken out, numbers in words too)
        dated = _read_dates(text, date.today(), {})
        undated = rest
        for s, e in (dated[2] if dated else []):
            undated = undated[:s] + " " * (e - s) + undated[e:]
        # "did we send and receive", "about the invoice as a pdf": list words, never words to find
        terms = [t for t in _term_words(undated[g1:g2], keep_broad=bool(person))
                 if t.lower() not in named and t.lower() not in _MAIL_FILLER]
        if _REMAINING.search(text):
            terms = [t for t in terms if t.lower() not in _NEVER_SOMEONE]      # "about the rest": the rows
        terms = _quoted_phrases(text, g1, g2, terms)
        span = (start, g1, g2, bool(m))
    # "did rhea email selma": who it went to, not what was sent ("did ben send the invoice", "did ben email us
    # the invoice": what was sent)
    verb = "" if m or not did else did.group("verb").lower().replace("-", "")
    # "did we send invoices", "did rhea send timesheet": the word right after "send" is what was sent only when no
    # one in this mailbox is called that (known gives False); "did ben send selma", "did we send tech": PLAN
    bare = re.match(r"\s*([A-Za-z][\w'-]*)", did.group("what")) if verb == "send" and known is not None else None
    word_sent = bool(bare) and bare.group(1).islower() and known(bare.group(1)) is False
    return {"person": person, "direction": direction, "terms": terms, "cue": cue, "said": said, "span": span,
            "both": both, "verb": verb, "to_us": bool(did and not m and did.group("us")), "word_sent": word_sent}


# "start date" in double quotes: those words together, in that order
_QUOTED = re.compile(r"[\"“]([^\"“”]{1,80})[\"”]")


def _quoted_phrases(text: str, g1: int, g2: int, terms: list[str]) -> list[str]:
    """The words to find with each phrase typed in quotes among them kept whole ('emails with the phrase "start
    date"': the emails that say "start date", never the ones that say "start" and "date" apart)."""
    out = list(terms)
    for q in _QUOTED.finditer(text):
        phrase = " ".join(q.group(1).split()).strip(".,;:!?'’-")
        words = re.findall(r"[\w'’.&+#-]+", phrase)
        if q.start() < g1 - 1 or q.end() > g2 + 1 or len(words) < 2:
            continue
        inside = {w.strip(".'’-").lower() for w in words}
        at = next((i for i, t in enumerate(out) if t.lower() in inside), len(out))
        out = [t for t in out[:at] if t.lower() not in inside] + [phrase] + \
            [t for t in out[at:] if t.lower() not in inside]
    return _sanitised(out, 80, MAX_EXTRA_TERMS)


# --------------------------------------------------------------------------------------------- every word understood
# A question goes onto the no-AI list only when every word of it is read: the one person, the direction, the
# dates, the words to find, and these list and count words around them. Anything left over ("except", "with
# attachments", "most", "and selma", "my manager", "last friday") is for PLAN to read.
_MAIL_FILLER = frozenset("""
how many much number count counts total totals list lists listing show shows showing give get getting find pull
export print display see view check tell all every any the a an of in on at for from to by with between and also
too plus please pls kindly just only exactly can could would will you your i me we us our ours my myself
ourselves i've we've i'm we're is are was were be been being have has had do does did done ever there that which
what e-mail e-mails email emails mail mails message messages correspondence sent send sends sending received
receive receives receiving got gotten incoming inbox outgoing outbox wrote write writes writing written emailed
e-mailed mailed messaged exchanged exchange out over items them it its those these ones this here times mailbox
pst make put into as file files pdf excel csv word docx xlsx spreadsheet sheet document table download so far
altogether overall hi hello hey thanks thank thx btw ok okay need want thread threads
""".split())
# Words that say when, how often or how ("did ben send the invoice yet", "have we sent so far", "did rhea send the
# contract back", "emails we sent earlier", "we sent via outlook"): never a person or a word to find. Those that
# are not list words either ("yet", "back", "again", "earlier") leave the question to PLAN. Words that end in
# "ly" ("internally", "weekly", "quickly") are read the same way when typed in lower case (_adverb).
_ADVERBS = frozenset("""
yet already back over still ever again too so far overall altogether also once twice pls please plus
earlier later late early soon sooner asap via overseas abroad offshore onshore offsite onsite online offline home
ahead together anyway instead fast slow quick right away tonight overnight everywhere anywhere somewhere elsewhere
outside inside wrong alone now thx btw
""".split())
# Words of one direction, understood only when the question was read that way: "how many emails were sent" (by
# whom?) and "emails received by rhea" (hers, so ours) are for PLAN
_SENT_WORDS = frozenset("sent send sends sending outgoing outbox wrote write writes writing written emailed "
                        "e-mailed mailed messaged".split())
_GOT_WORDS = frozenset("received receive receives receiving got gotten incoming inbox".split())
_ONE_WAY = {"any": _SENT_WORDS | _GOT_WORDS, "sent": _GOT_WORDS, "received": frozenset({"outgoing", "outbox"})}
_GOT_BY = re.compile(r"(?i)\b(?:received|receive[sd]?|got|gotten)\s+by\b")
# "as a pdf", "into excel", "in a table": the file asked for, never words to find
_FILE_TAIL = re.compile(r"(?i)\b(?:as|in|into|to)\s+(?:an?\s+)?(?:pdf|excel|csv|word|docx|xlsx|spreadsheet|sheet|"
                        r"table|document|file|json|txt|plain\s+text|text|html|web\s*page|markdown|md|zip)"
                        r"(?:\s+(?:file|sheet|document|table|format))?\b")
# "emails from ben in it", "on that", "to them", "about the same thing": the answer above, which only the AI
# reads ("in this mailbox" is the mailbox)
_POINTS_BACK = re.compile(r"(?i)\b(?:in|on|at|about|from|to|for|with|by|regarding|like)\s+(?:it|that|those|these|"
                          r"them|the\s+same|this(?!\s+(?:mailbox|pst|inbox|file|account|outlook|archive)\b))\b|"
                          r"\bsame\b")
# "newest first", "sorted by date": the list's own order
_LIST_ORDER = re.compile(r"(?i)\b(?:(?:sorted|ordered|order|sort|arranged)\s+(?:by\s+)?(?:date|newest(?:\s+first)?|"
                         r"latest(?:\s+first)?)|(?:newest|latest|most\s+recent)\s+(?:first|on\s+top|to\s+oldest)|"
                         r"by\s+date|in\s+date\s+order)\b")
# "what's the count of emails grace sent", "whats the number of emails from rhea": a count asked for ("what's in the
# emails from rhea" asks what they say, for PLAN)
_WHATS_COUNT = re.compile(r"(?i)\bwhat(?:['’]?s|\s+is)\s+the\s+(?:total\s+)?(?:count|number|total)\s+of\b")
# What a list of emails from their headers cannot do: leave some out, filter by what the header list does not
# hold (attachments, unread, flags, the subject alone, replies), rank or pick the newest few, or say who.
_LEFT_TO_AI = re.compile(
    r"(?i)\b(?:except|excluding|exclude[sd]?|other\s+than|without|besides|apart\s+from|aside\s+from|instead\s+of|"
    r"unless|not|never|nor|neither|none|minus|attach\w*|unread|unopened|opened|flag(?:s|ged)?|important|starred|"
    r"urgent|priority|subjects?|body|bodies|cc|bcc|cc'?d|copied|repl(?:y|ies|ied|ying)|respon(?:d|ds|ded|se|ses)|"
    r"answered|unanswered|forward(?:s|ed|ing)?|fwd|drafts?|deleted|junk|spam|archived?|folders?|sizes?|larger|"
    r"bigger|smaller|most|least|often|frequent(?:ly)?|top|bottom|biggest|largest|longest|shortest|average|per|each|"
    r"recent(?:ly)?|lately|newest|oldest|latest|earliest|older|newer|first|last|who|whom|whose)\b|n['’]t\b")
# words inside "about the signed contract" that are not searched for and change nothing
_TERM_GLUE = frozenset("the a an of for on in at and our my your this that these those some any anything "
                       "something everything".split())
# Words that may stand among the words to find and change nothing ("about the invoice please", "did ben send the
# invoice to us", "did ben send any emails", "did we send ever"); any other word there is for PLAN ("about the
# invoice total", "did ben send the invoice yet")
_SPAN_OK = _TERM_GLUE | frozenset("to us me please pls kindly just only email emails e-mail e-mails mail mails "
                                  "message messages ever so far overall altogether all".split())
_SPAN_END = re.compile(r"(?i)\s*(?:[?!,;]|\.(?!\w))|\s+and\s+(?:list|show|make|give|put|export|count)\b")
_ADDRESS_SHOWN = re.compile(r"<\s*[\w.+'-]+@[\w-]+(?:\.[\w-]+)+\s*>|\S+@\S+")
# "now emails from ben", "ok, now emails to selma": typed after an answer, a new question starts. Only at the
# start: in "emails from 2023 to now" it is a date, which PLAN reads.
_LEAD_NOW = re.compile(r"(?i)^\s*(?:(?:and|ok(?:ay)?)[\s,]+)?now\b")


def _understood(text: str, found: dict) -> bool:
    """Every word of a question for emails is one the rules read exactly (see _MAIL_FILLER). Pure text: the
    same answer with or without the mailbox's dates."""
    if len(text) > 400 or found.get("both"):
        return False                     # "emails I sent to myself": ours and theirs at once
    person, cue = found.get("person") or "", found.get("cue") or ""
    if cue == "with" and person == person.lower() and not _BOTH_WAYS.search(text) \
            and not re.search(r"(?i)\bexchang(?:e|ed|ing)\s+with\b", text):
        return False                     # "emails with invoices": a word to find or someone here, PLAN tells
    plain = {"to": "sent", "from": "received", "by": "received"}.get(cue)
    if plain and found.get("said") and found["said"] != plain and not _BOTH_WAYS.search(text) \
            and not _FROM_US.search(text):
        return False                     # "emails we sent from rhea": two directions at once
    if _GOT_BY.search(text):
        return False                     # "emails received by rhea": the ones she got, which are ours
    dates = _read_dates(text, date.today(), {})
    if dates is None:
        return False
    mask = list(text)

    def blank(start: int, end: int) -> None:
        mask[start:end] = " " * (end - start)

    lead = _LEAD_NOW.match(text)
    if lead:
        blank(*lead.span())
    for m in _ADDRESS_SHOWN.finditer(text):
        blank(*m.span())
        if m.group(0).startswith("<"):   # "Rhea Castellan <rhea@x.test>": the name shown with the address
            start = m.start()
            for _ in range(3):
                w = re.search(r"[\"“]?([A-Za-z][\w.'’-]*)[\"”]?\s*$", text[:start])
                if not w or not w.group(1)[0].isupper() or _ends_name(w.group(1)) or _LEFT_TO_AI.match(w.group(1)):
                    break
                start = w.start()
            blank(start, m.start())
    for start, end in dates[2]:
        blank(start, end)
    for m in _LIST_ORDER.finditer(text):
        blank(*m.span())
    for m in _WHATS_COUNT.finditer(text):
        blank(*m.span())
    for m in _BOTH_WAYS.finditer(text):
        blank(*m.span())
    for m in _FILE_TAIL.finditer(text):
        blank(*m.span())
    # what was read stays a word here, so "from <the dates> that mention" is never "from that"
    marked = "".join("x" if m == " " and c != " " else c for m, c in zip(mask, text))
    # ("about the rest in 2024", "about the remaining as a pdf": the dates and the file asked for taken out)
    if _LEFT_TO_AI.search("".join(mask)) or _POINTS_BACK.search(marked) or _REMAINING.search(text) or \
            _REMAINING.search("".join(mask)):
        return False
    if person and cue != "address":
        words = person.split()
        at = re.search(r"(?i)(?<![\w'’])" + r"[\s\"'“”.,;:!?]+".join(map(re.escape, words)) + r"(?![\w'’])",
                       "".join(mask))
        if not at:
            return False
        blank(*at.span())
        after = re.match(r"\s+([A-Za-z]+)\b", "".join(mask)[at.end():])
        # "emails from rhea herself", "emails from rhea now": still Rhea's ("emails from now on": a date, PLAN)
        if after and after.group(1).lower() in _REFLEXIVE | {"now"} and cue in ("from", "by", "to", "with"):
            blank(at.end(), at.end() + after.end())
    span = found.get("span")
    if span:
        start, g1, g2, about = span
        if not about:
            # "did ben send the invoice? list them": what was sent ends with the sentence
            unaddressed = re.sub(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+", lambda a: "x" * len(a.group(0)), text)
            stop = _SPAN_END.search(unaddressed, g1, g2)      # never the dot of an address
            g2 = stop.start() if stop else g2
        end = g1 + len(text[g1:g2].rstrip())
        for s, e in sorted(dates[2]):
            if s < g2 and g1 < e:
                # "about the invoice yesterday", "did ben send the invoice in march": a date after what to find
                # says when; "about the 2023 audit", "about the invoice for march", "did ben send the 2023
                # invoice": a date in what to find, for PLAN
                after = re.findall(r"[\w'’.&+#-]+", "".join(mask[e:end]))
                if (about and (s <= g1 or e < end)) or any(w.strip(".'’-").lower() not in _SPAN_OK for w in after) \
                        or (s > g1 and re.match(r"(?i)(?:of|for)\b", text[s:e])):
                    return False
                g2 = s
                break
        if about and not found.get("terms"):
            return False                 # "about the", "about it": nothing to find
        # (each word of a phrase typed in quotes, "start date", is one of the words to find)
        terms = {w.strip(".'’-").lower() for t in found.get("terms") or [] for w in [t, *t.split()]}
        words = [w.strip(".'’-").lower() for w in re.findall(r"[\w'’.&+#-]+", "".join(mask[g1:g2]))]
        for i, w in enumerate(words):
            if w and w not in terms and w not in _SPAN_OK:
                return False             # "about invoices or payments", "the february invoice", "the invoice yet"
            if w in ("to", "from", "by", "with", "between") and i + 1 < len(words) and words[i + 1] in terms:
                return False             # "did rhea send the invoice to selma": a second person
        if not about and found.get("verb") == "send" and words[:1] == ["in"] and len(words) > 2 and \
                words[1] in ("the", "a", "an", "our", "my", "your") and not set(words[2:]) & _WHEN_WORDS:
            words = words[1:]            # "did rhea send in the timesheet": sent it ("send in the morning": when)
        if not _one_thing(words, terms, said_how=not about):
            return False                 # "did ben send the invoice on time", "... quickly": not one thing sent
        if not about and terms and not found.get("to_us"):
            at = [i for i, w in enumerate(words) if w in terms]
            if found.get("verb") in ("email", "mail", "write") and not (cue == "we" and words[:1] and
                                                                       words[0] in _SECOND_OBJECT):
                # "did rhea email selma", "did ben mail the manager", "did rhea email the invoice": who it went
                # to, or what was sent? PLAN tells ("did we email rhea the invoice": who is read, then what)
                return False
            if at and at[0] == 0 and not (cue == "to" or (found.get("word_sent") and len(at) == 1)):
                # "did rhea send selma", "did we send rhea invoices", "did we send marcus": maybe someone, PLAN
                # tells ("did we send invoices", "did rhea send timesheet" when no one here is called that, "did
                # we send invoices to rhea": what was sent)
                return False
            if at and any(w in _SECOND_OBJECT for w in words[at[-1] + 1:]):
                return False             # "did rhea send selma anything", "did ben send the manager the contract"
        blank(start, g2)
    left = [w.strip(".'’-").lower() for w in re.findall(r"[A-Za-z0-9][\w'’.&+#-]*", "".join(mask))]
    # "how many emails were sent", "emails we sent between me and selma": a direction word the reading does not
    # agree with (both ways said in words is read above; "emails sent between me and selma" is both ways)
    direction = found.get("direction") or "any"
    one_way = frozenset() if cue == "between" and not found.get("said") else _ONE_WAY[direction]
    if any(w in one_way for w in left):
        return False
    return all(w in _MAIL_FILLER for w in left)


# a word after what was sent that starts a second thing sent: "did rhea send selma anything", "send the manager
# the contract" (the first is who it went to)
_SECOND_OBJECT = frozenset("anything something everything the a an any some our my your his her their this that "
                           "these those it".split())
# "did rhea send in the morning", "send in the meantime": when it was sent, never "send in" (sent) a thing
_WHEN_WORDS = frozenset("""
morning mornings evening evenings afternoon afternoons night nights noon meantime meanwhile past future
end beginning start middle weekend weekends week weeks day days time times summer winter spring autumn fall
interim moment hour hours minute minutes month months year years quarter holidays holiday
monday tuesday wednesday thursday friday saturday sunday
""".split())


def _one_thing(words: list[str], terms: set[str], *, said_how: bool = False) -> bool:
    """The words to find stand together as one thing ("the signed contract", "any invoices", "the statement of
    work"), not two ("the invoice on time", "invoices and payments") and not ended by a word that says how ("the
    invoice quickly"). said_how (what was sent): right after the verb ("did we send to rhea on time", "did ben
    send quickly")."""
    at = [i for i, w in enumerate(words) if w in terms]
    if not at:
        return True
    if said_how and any(w in _TIED for w in words[:at[0]]):
        return False
    together = all(w in terms or w == "of" for w in words[at[0]:at[-1] + 1])
    return together and not ((said_how or len(at) > 1) and _adverb(words[at[-1]]))


_TIED = frozenset("on in at of for to from by with into about".split())


def mails_request(text: str, known: Callable[[str], bool | None] | None = None) -> dict | None:
    """{"person", "direction", "terms"} when the question asks for emails themselves (counted or listed by who
    sent them, to whom, when or with what words) and every word of it is understood, else None: PLAN reads it.
    Pure text unless known (see _mail_reading) is given: names are matched later (mails.py)."""
    text = spelled(text or "", known)          # "emails we recieved from selma", "mails frm rhea"
    found = _mail_reading(text, known)
    if found is None or not _understood(text, found):
        return None
    return {"person": found["person"], "direction": found["direction"], "terms": found["terms"]}


def _term_words(text: str, *, keep_broad: bool = False) -> list[str]:
    """The words to search for in "about the February invoice", "the signed contract". A word found in most
    emails ("contract") is kept only when the list is already narrowed to one person."""
    words = [w for w in re.findall(r"[\w#+.-]+", text) if len(re.sub(r"\W", "", w)) >= 3]
    # ("emails from grace about java developer": a word for people is searched as typed once the list is one
    # person's)
    words = [w.strip(".-") for w in words if (w.lower() not in _RULE_STOP or (keep_broad and is_broad(w)))
             and w.lower() not in _NOT_NAME
             and w.lower() not in _NOT_TERMS and (keep_broad or not is_broad(w)) and not _YEAR.fullmatch(w)
             and not re.fullmatch(_MONTH_WORD, w.lower())]
    return _sanitised(words, 40, MAX_EXTRA_TERMS)


# never words to find: "about anything", "the same thing" (the answer above), "the invoice yet" (_ADVERBS)
_NOT_TERMS = frozenset("anything something everything nothing ones one those these stuff things thing same".split()) \
    | _ADVERBS


def _name_words(text: str) -> str:
    words = []
    for w in text.split():
        w = w.strip(".,;:!?'\"")
        if _ends_name(w) or (words and _not_more_name(w)):
            break
        words.append(w)
    return " ".join(words)[:80] or text.split()[0]


def _not_more_name(word: str) -> bool:
    """A word after a name that is not more of it ("rhea so far", "selma again", "ben as a pdf", "rhea quickly",
    "rhea now", "rhea herself"; "Rhea Kelly" is one name)."""
    return word.lower() in _MAIL_FILLER or word.lower() in _REFLEXIVE or _adverb(word)


# "emails from rhea herself": from her, said with more weight ("emails rhea sent herself": to herself, PLAN reads it)
_REFLEXIVE = frozenset("herself himself themselves themself".split())


_BARE_WHO = re.compile(r"(?i)\b" + _MAIL_NOUN + r"\s+([A-Za-z][\w.'-]*)(?:\s+([A-Za-z][\w.'-]*))?")


def _bare_who(text: str, known: Callable[[str], bool | None]) -> tuple[str | None, str]:
    """(the name right after the word for emails, "bare") when known says it is someone here: "all mails rhea",
    "emails rhea castellan". Never a word that ends a name, a list word or a word that says how ("emails today",
    "mails please", "emails weekly")."""
    m = _BARE_WHO.search(text)
    if not m:
        return None, ""
    first = m.group(1)
    if _ends_name(first) or first.lower() in _MAIL_FILLER or _adverb(first) or known(first) is not True:
        return None, ""
    second = m.group(2)
    if second and not _ends_name(second) and second.lower() not in _MAIL_FILLER and \
            known(f"{first} {second}") is True:
        return f"{first} {second}", "bare"
    return first, "bare"


def _named_who(text: str) -> str | None:
    return _named_cue(text)[0]


def _named_cue(text: str) -> tuple[str | None, str]:
    """(a name the emails were with, the word before it: to, from, with, by, between; "did" for "did dana send")."""
    m = _DID_WHO.search(text)
    if m and not _ends_name(m.group(1)):
        return m.group(1), "did"
    m = _BETWEEN_US.search(text)
    if m and not _ends_name(m.group(1).split()[0]):
        return _name_words(m.group(1)), "between"
    for m in _WHO_CUE.finditer(text):
        words = []
        for w in m.group(2).split():
            w = w.strip(".,;:!?'\"")
            if _ends_name(w) or (words and _not_more_name(w)):
                break
            words.append(w)
        if words:
            return " ".join(words)[:80], m.group(1).lower()
    return None, ""


# "last month", "past 30 days", "the past week": counted back from today; never "the last 2 weeks of March"
_COUNT_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10}
_COUNT = r"(?:\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten)"
_RELATIVE_SPAN = re.compile(r"(?i)\b(today|yesterday|(?:this|current|last|past|previous|prior)\s+(?:week|month)"
                            r"(?!\s+of\b)|"
                            r"(?:last|past|previous|prior)\s+(" + _COUNT + r")\s+(days?|weeks?|months?|years?)"
                            r"(?!\s+of\b))\b")
# "since last month", "until last week": one end left open
_RELATIVE_LEAD = re.compile(r"(?i)\b(since|after|before|until|till|up\s+to|through|thru)\s+(?:the\s+)?$")


def _days(d: date, n: int) -> date:
    return date.fromordinal(d.toordinal() + n)


def _months_back(d: date, months: int) -> date:
    """The same day `months` calendar months before d (the month's last day when it has fewer days)."""
    y, mo = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, mo + 1, min(d.day, calendar.monthrange(y, mo + 1)[1]))


def relative_dates(text: str, today: date) -> tuple[date | None, date | None]:
    """"last month", "this week", "past 30 days", "the past week", "today", "until last month": dates rule_dates
    does not read. "Last week" and "last month" are the calendar week and month before this one."""
    m = _RELATIVE_SPAN.search(text or "")
    if not m:
        return None, None
    what = " ".join(m.group(1).lower().split())
    if what in ("today", "yesterday"):
        d1 = d2 = today if what == "today" else _days(today, -1)
    elif m.group(2) is None:
        word, unit = what.split()
        word = "this" if word == "current" else word
        if word == "past":               # "the past week": the seven days before today
            d1, d2 = _days(today, -(7 if unit == "week" else 30)), today
        elif unit == "week":
            start = _days(today, -today.weekday())
            d1, d2 = (_days(start, -7), _days(start, -1)) if word != "this" else (start, today)
        elif word != "this":
            y, mo = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
            d1, d2 = date(y, mo, 1), date(y, mo, calendar.monthrange(y, mo)[1])
        else:
            d1, d2 = date(today.year, today.month, 1), today
    else:
        # "the last 30 days": 30 days, today the last of them; "the last 3 months": the same day 3 calendar months
        # back (2024-04-01 for 2024-07-01, never 3 x 30 days), "the last 2 years" the same day 2 years back
        n = _COUNT_WORDS.get(m.group(2).lower()) or int(m.group(2))
        unit = m.group(3).lower()[0]
        if unit in "dw":
            d1 = _days(today, -min(n * (7 if unit == "w" else 1) - 1, 3660))
        else:
            d1 = _months_back(today, min(n * (12 if unit == "y" else 1), 120))
        d2 = today
    lead = _RELATIVE_LEAD.search(text[:m.start()])
    if lead:
        word = lead.group(1).lower()
        if word == "since":
            return d1, None
        if word == "after":
            return _days(d2, 1), None
        if word == "before":
            return None, _days(d1, -1)
        return None, d2
    return d1, d2


# --------------------------------------------------------------------------------------------- exact dates
# The dates of a question, read only when each date in it is understood exactly: "on March 5 2024", "Q1 2024",
# "from Dec 2023 to Feb 2024", "March-May 2024", "the last 2 weeks of March", "since last year", "the past week".
# Anything else ("mid-March", "last Friday", "03/05/2024", "from March 2024": since then, or during it?) is not.
_YEAR_AFTER = r"(?:,?\s*(?:of\s+)?(?P<y>19[89]\d|20\d\d)|\s+(?:of\s+)?(?P<ry>this|last)\s+year)?"
_NTH_START = {"fir": 1, "1st": 1, "sec": 8, "2nd": 8, "thi": 15, "3rd": 15, "fou": 22, "4th": 22}
_NTH_NO = {"fir": 1, "1st": 1, "sec": 2, "2nd": 2, "thi": 3, "3rd": 3, "fou": 4, "4th": 4, "las": 4, "fin": 4}


def _date_point(body: str) -> re.Pattern:
    return re.compile(r"(?i)(?<![\w@/.'’])(?:" + body + r")(?![\w'’@/])")


_DATE_POINTS: tuple[tuple[str, re.Pattern], ...] = (
    ("part", _date_point(r"(?P<nth>first|last|final)\s+(?P<n>" + _COUNT + r")\s+(?P<unit>days?|weeks?)\s+of\s+"
                         r"(?:the\s+month\s+of\s+)?(?P<m>" + _MONTH_WORD + r")\.?" + _YEAR_AFTER)),
    ("week", _date_point(r"(?P<nth>first|1st|second|2nd|third|3rd|fourth|4th|last|final)\s+week\s+of\s+"
                         r"(?:the\s+month\s+of\s+)?(?P<m>" + _MONTH_WORD + r")\.?" + _YEAR_AFTER)),
    # "last quarter", "previous quarter", "this quarter": the calendar quarter before this one, or this one so far
    # ("the last quarter": the one before this one, or Q4? "last quarter of 2023", "last quarter 2023": Q4)
    ("relq", _date_point(r"(?P<rq>(?<!the\s)last|previous|prior|this|current)\s+quarter(?!\s*,?\s*(?:of\s+)?"
                         r"(?:19[89]\d|20\d\d|this\s+year|last\s+year))(?!\s+of\b)")),
    # "2024 q2", "2024-Q2", "2023 H2": the year written first
    ("yq", _date_point(r"(?P<y>19[89]\d|20\d\d)\s*[-/]?\s*(?:q(?P<q>[1-4])|h(?P<h>[12]))")),
    ("quarter", _date_point(r"(?:(?P<nth>first|1st|second|2nd|third|3rd|fourth|4th|last|final)\s+quarter|"
                            r"q(?P<q>[1-4]))" + _YEAR_AFTER)),
    ("half", _date_point(r"(?:(?P<nth>first|1st|second|2nd)\s+half|h(?P<h>[12]))" + _YEAR_AFTER)),
    # "spring 2024": March to May; "summer 2024": June to August; "fall 2024", "autumn 2024": September to November.
    # Only with a year, and never winter (December to February: which year?)
    ("season", _date_point(r"(?P<s>spring|summer|fall|autumn)\s+(?:of\s+)?(?P<y>19[89]\d|20\d\d)")),
    ("iso", _date_point(r"(?P<y>19[89]\d|20\d\d)-(?P<a>\d{1,2})-(?P<b>\d{1,2})")),
    ("num", _date_point(r"(?P<a>\d{1,2})/(?P<b>\d{1,2})/(?P<y>19[89]\d|20\d\d)")),
    # a month written in numbers with its year: "03/2024", "3-2024", "2024-03" (the month, never a day)
    ("mnum", _date_point(r"(?P<a>\d{1,2})[/-](?P<y>19[89]\d|20\d\d)")),
    ("mnum", _date_point(r"(?P<y>19[89]\d|20\d\d)[/-](?P<a>\d{1,2})")),
    ("md", _date_point(r"(?P<m>" + _MONTH_WORD + r")\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?" + _YEAR_AFTER)),
    ("dm", _date_point(r"(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<m>" + _MONTH_WORD + r")\.?" + _YEAR_AFTER)),
    ("month", _date_point(r"(?P<m>" + _MONTH_WORD + r")\.?" + _YEAR_AFTER)),
    ("year", _date_point(r"(?:(?:the\s+)?year\s+)?(?P<y>19[89]\d|20\d\d)")),
    ("rel", _date_point(r"(?:today|yesterday|ytd|year[- ]to[- ]date|(?:this|current|last|past|previous|prior)\s+"
                        r"(?:week|month|year)|"
                        r"(?:last|past|previous|prior)\s+" + _COUNT + r"\s+(?:days?|weeks?|months?|years?))"
                        r"(?!\s+of\b)(?:['’]s)?")),
)
# the word that says how a date is meant: during it, from it on, up to it, before or after it
_DATE_LEAD = re.compile(r"(?i)(?:\b(?P<lead>in|on|during|of|for|within|dated|from|since|after|before|until|till|"
                        r"through|thru|between|up\s+to|prior\s+to|earlier\s+than|later\s+than|as\s+of|"
                        r"(?:starting|beginning)(?:\s+(?:in|on|from))?)\s+)?(?:\bthe\s+)?$")
# a word before a date that says something else about it ("emails to March", "sent by March 2024")
_DATE_ODD_BEFORE = re.compile(r"(?i)\b(?:to|by|with|at|or|than|but|from|between)\s+$")
# part of a month or year said in words the rules do not read ("mid-March", "end of May", "early 2024")
_DATE_PART_BEFORE = re.compile(r"(?i)\b(?:mid|early|late|end|start|beginning|middle)(?:\s+of)?(?:\s+the)?[\s-]*$")
_DATE_ONWARDS = re.compile(r"(?i)\s*(?:onwards?|forward|and\s+(?:later|after)|or\s+later)\b")
_RANGE_JOIN = re.compile(r"(?i)\s*(?:-|–|to|through|thru|until|till|and)\s*(?:the\s+)?$")


_SEASONS = {"spring": 3, "summer": 6, "fall": 9, "autumn": 9}
# "emails from 2024", "the ones from 2023", "from 2024 only": during that year ("emails to rhea from 2023", "we
# sent from 2024": since then, or during it? PLAN reads it)
_FROM_DURING_BEFORE = re.compile(r"(?i)(?:^\s*(?:(?:only|just)\s+)?|\b(?:e-?mails?|mails?|messages?|ones?|those|"
                                 r"these|are|were)\s+)$")
# "from 2024 on", "from 2024 to date", "from 2024 and after": from then on, never during it
_FROM_ON_AFTER = re.compile(r"(?i)\s*(?:[-–/+]|(?:to|till|until|through|thru|on|onwards?|forward|and|or|up|ahead|"
                            r"plus|till|thereafter|since)\b)")


def _point_year(m: re.Match, ref_year: int) -> int | None:
    g = m.groupdict()
    if g.get("y"):
        return int(g["y"])
    if g.get("ry"):
        return ref_year if g["ry"].lower() == "this" else ref_year - 1
    return None


def _point_span(kind: str, m: re.Match, year: int, today: date) -> tuple[date, date] | None:
    """The first and last day of one date in the question, in `year` when it names none."""
    g = {k: (v.lower() if isinstance(v, str) else v) for k, v in m.groupdict().items()}
    nth = (g.get("nth") or "")[:3]
    if kind == "yq":
        kind = "quarter" if g.get("q") else "half"
    try:
        if kind == "relq":
            start = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
            if g["rq"] in ("this", "current"):
                return start, today
            end = _days(start, -1)
            return date(end.year, end.month - 2, 1), end
        if kind == "season":
            first = _SEASONS[g["s"]]
            return date(year, first, 1), date(year, first + 2, calendar.monthrange(year, first + 2)[1])
        if kind == "mnum":
            mo = int(g["a"])
            return date(year, mo, 1), date(year, mo, calendar.monthrange(year, mo)[1])
        if kind in ("iso", "num"):
            a, b = int(g["a"]), int(g["b"])
            if kind == "num":
                if a > 12 >= b:
                    a, b = b, a              # 25/03/2024
                elif not (b > 12 >= a or a == b):
                    return None              # 03/05/2024: the 3rd of May or the 5th of March
            d = date(int(g["y"]), a, b)
            return d, d
        if kind == "year":
            return date(int(g["y"]), 1, 1), date(int(g["y"]), 12, 31)
        if kind == "quarter":
            if nth in ("las", "fin") and not (g.get("y") or g.get("ry")):
                return None                  # "the last quarter": the one before this one, or Q4?
            q = int(g["q"]) if g.get("q") else _NTH_NO[nth]
            return date(year, 3 * q - 2, 1), date(year, 3 * q, calendar.monthrange(year, 3 * q)[1])
        if kind == "half":
            first = g.get("h") == "1" or nth in ("fir", "1st")
            return (date(year, 1, 1), date(year, 6, 30)) if first else (date(year, 7, 1), date(year, 12, 31))
        if kind == "rel":
            what = " ".join(re.sub(r"['’]s$", "", m.group(0).lower()).split())
            if what.endswith(" year") and what.split()[0] in ("this", "current", "last", "previous", "prior"):
                return None                  # read with the mailbox's years by the caller
            if what in ("ytd", "year to date", "year-to-date", "year-to date", "year to-date"):
                return date(today.year, 1, 1), today         # "ytd": this year's first day to today
            if what == "past year":
                return _months_back(today, 12), today       # as "the last 12 months"
            d1, d2 = relative_dates(what, today)
            return (d1, d2) if d1 and d2 else None
        mo = _month_no(g["m"])
        last = calendar.monthrange(year, mo)[1]
        if kind == "month":
            return date(year, mo, 1), date(year, mo, last)
        if kind in ("md", "dm"):
            d = date(year, mo, int(g["d"]))
            return d, d
        if kind == "week":
            start = _NTH_START.get(nth)
            return (date(year, mo, last - 6), date(year, mo, last)) if start is None else \
                (date(year, mo, start), date(year, mo, start + 6))
        if kind == "part":
            n = _COUNT_WORDS.get(g["n"]) or int(g["n"])
            days = n * (7 if g["unit"].startswith("w") else 1)
            if not 1 <= days <= last:
                return None
            return (date(year, mo, 1), date(year, mo, days)) if nth == "fir" else \
                (date(year, mo, last - days + 1), date(year, mo, last))
    except (ValueError, KeyError):
        return None
    return None


def _read_dates(text: str, today: date, stats: dict, *, and_range: bool = True) -> tuple | None:
    """(from, to, the spans read, counted from today?, what was read) of the dates a question names, or None when
    one of them is not read exactly. What was read: "" (no date), "day", "range", or the kind of the one date.
    and_range: two dates joined by "and" that follow on ("in may and june 2024") are read as one range."""
    text = text or ""
    ref_year = _reference_year(today, stats)
    taken: list[tuple[int, int]] = []
    points: list[tuple[str, re.Match]] = []
    for kind, rx in _DATE_POINTS:
        for m in rx.finditer(text):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append(m.span())
            points.append((kind, m))
    points.sort(key=lambda p: p[1].start())
    leads = [_DATE_LEAD.search(text, 0, m.start()) for _, m in points]
    keep = []
    for i, (kind, m) in enumerate(points):
        if _DATE_PART_BEFORE.search(text[max(0, m.start() - 40):m.start()]):
            return None                      # "mid-March", "end of May"
        joined = (i > 0 and _RANGE_JOIN.fullmatch(text[points[i - 1][1].end():m.start()])) or \
            (i + 1 < len(points) and _RANGE_JOIN.fullmatch(text[m.end():points[i + 1][1].start()]))
        if kind == "month" and _point_year(m, ref_year) is None and not leads[i].group("lead") and not joined:
            continue                         # "may" the verb, "Jan" a first name: not a date
        keep.append((kind, m, leads[i]))
    if not keep:
        return None, None, [], False, ""
    if len(keep) > 2:
        return None
    lead_m = keep[0][2]
    lead = " ".join((lead_m.group("lead") or "").lower().split())
    start = lead_m.start()
    if not lead_m.group("lead") and _DATE_ODD_BEFORE.search(text[:start]):
        return None
    if len(keep) == 2:
        (k1, m1, _), (k2, m2, _) = keep
        join = _RANGE_JOIN.fullmatch(text[m1.end():m2.start()])
        # "in may and june 2024", "in 2023 and 2024": both, which follow on, so one range (checked below)
        both = bool(join) and "and" in join.group(0).lower() and lead != "between"
        if not join or {"rel", "relq"} & {k1, k2} or \
                (both and not (and_range and lead in ("", "in", "during", "for"))) or \
                (not both and (("and" in join.group(0).lower()) != (lead == "between"))) or \
                lead not in ("", "from", "between", "in", "during", "for", "dated"):
            return None                      # "in 2024 and 2023", "since March to May"
        y1, y2 = _point_year(m1, ref_year), _point_year(m2, ref_year)
        a1, a2 = y1 or y2 or ref_year, y2 or y1 or ref_year
        p1, p2 = _point_span(k1, m1, a1, today), _point_span(k2, m2, a2, today)
        if p1 and p2 and p1[0] > p2[1] and not both:
            # "Dec to Feb 2024": December 2023; "Nov 2023 to Feb": February 2024
            if y1 is None:
                p1 = _point_span(k1, m1, a1 - 1, today)
            elif y2 is None:
                p2 = _point_span(k2, m2, a2 + 1, today)
        if not p1 or not p2 or p1[0] > p2[1] or (both and _days(p1[1], 1) != p2[0]):
            return None                      # "in april and june": two months apart, never one range
        return p1[0], p2[1], [(start, m2.end())], False, "range"
    kind, m, _ = keep[0]
    end = m.end()
    onwards = _DATE_ONWARDS.match(text, end)
    if onwards:
        end = onwards.end()
    year = _point_year(m, ref_year)
    rel = " ".join(re.sub(r"['’]s$", "", m.group(0).lower()).split())
    relative = kind == "relq" or (kind == "rel" and not re.fullmatch(r"(?:this|current|last|previous|prior)\s+year",
                                                                    rel))
    if kind == "rel" and not relative:
        year = ref_year if rel.split()[0] in ("this", "current") else ref_year - 1
        span = (date(year, 1, 1), date(year, 12, 31))
    else:
        span = _point_span(kind, m, year or ref_year, today)
    if span is None:
        return None
    d1, d2 = span
    spans = [(start, end)]
    what = "day" if kind in ("iso", "num", "md", "dm") else "month" if kind == "mnum" else "rel" if kind == "relq" \
        else ("quarter" if m.group("q") else "half") if kind == "yq" else kind
    if onwards:
        return (d1, None, spans, relative, what) if lead in ("", "from", "since", "starting", "beginning") else None
    if lead in ("", "in", "on", "during", "of", "for", "within", "dated"):
        return d1, d2, spans, relative, what
    if lead == "from":
        # "emails from last week": during it; "emails from March 2024": since then, or during it? PLAN reads it.
        # "emails from 2024", "the ones from 2023", "from 2024 only": during the year (_FROM_DURING_BEFORE)
        during = kind in ("rel", "relq") or (kind == "year" and _FROM_DURING_BEFORE.search(text[:start]) and
                                             not _FROM_ON_AFTER.match(text, end))
        return (d1, d2, spans, relative, what) if during else None
    if lead in ("since", "as of") or lead.startswith(("starting", "beginning")):
        return d1, None, spans, relative, what
    if lead in ("after", "later than"):
        return _days(d2, 1), None, spans, relative, what
    if lead in ("before", "prior to", "earlier than"):
        return None, _days(d1, -1), spans, relative, what
    if lead in ("until", "till", "through", "thru", "up to"):
        return None, d2, spans, relative, what
    return None                              # "between March" with no other end


def mail_dates(text: str, today: date, stats: dict) -> tuple[date | None, date | None]:
    """The dates of a question for a list of emails: read exactly (_read_dates), then, unless counted from today,
    moved into the mailbox as the rules do (a month named without a year is the latest such month it holds)."""
    read = _read_dates(text, today, stats)
    if read is None:                     # not one mails_request passes; read as before
        d1, d2 = relative_dates(text, today)
        if not (d1 or d2):
            d1, d2 = rule_dates(text, today, stats)
            d1, d2, _ = fix_dates(d1, d2, text, stats)
        return d1, d2
    d1, d2, spans, relative, _ = read
    if relative or not (d1 or d2):
        return d1, d2
    d1, d2, _ = fix_dates(d1, d2, " ".join(text[s:e] for s, e in spans), stats)
    return d1, d2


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
    d1, d2 = mail_dates(spelled(text), today, stats)
    return mails_plan(found.get("person"), direction=found.get("direction") or "any",
                      date_from=d1.isoformat() if d1 else None, date_to=d2.isoformat() if d2 else None,
                      terms=found.get("terms") or [], source=source)


# --------------------------------------------------------------------------------------------- attachments
# "Resumes we received from Rhea in 2024", "PDFs from selma", "attachments named invoice", "files that mention
# java", "the resume of Priya Sharma": the attachments themselves, listed from the mailbox with no AI (files.py).
# Read word by word: a question with a word these rules do not place goes to PLAN, which can list files too.
_KIND_WORDS = (
    ("resume", r"r[eé]sum[eé]s?|cvs?|curriculum\s+vitaes?|bio-?datas?"),
    ("tracker", r"(?:placement\s+|weekly\s+)?trackers?"),
    ("pdf", r"pdfs|pdf\s+(?:files?|attachments?|documents?|docs?|copies)"),
    ("word", r"(?:ms\s+)?word\s+(?:files?|attachments?|documents?|docs?)|docx?\s+(?:files?|attachments?)"),
    ("excel", r"excel\s+(?:files?|attachments?|documents?|sheets?|workbooks?|spreadsheets?)|spreadsheets|workbooks|"
              r"xlsx?\s+(?:files?|attachments?)"),
    ("powerpoint", r"power\s*points?|ppts?|presentations|slide\s*decks?"),
    ("image", r"images?|photos?|pictures?|pics|screenshots?|jpe?gs|pngs"),
    ("archive", r"zips|zip\s+(?:files?|attachments?|archives?)"),
    ("email", r"attached\s+e-?mails?|(?:msg|eml)\s+files?"),
    ("calendar", r"calendar\s+(?:files?|invites?)|ics\s+files?"),
    ("text", r"te?xt\s+files?|txt\s+files?"),
)
_KIND_RE = [(k, re.compile(r"(?i)\b(?:" + rx + r")\b")) for k, rx in _KIND_WORDS]
_FILE_NOUN = re.compile(r"(?i)\b(?:attachments?|attached\s+(?:files?|documents?|docs?)|files?|documents?|docs)\b")
# "attachments in emails from rhea", "files of the emails we sent": the emails the files are in
_IN_EMAILS = re.compile(r"(?i)\b(?:in|of|on|inside|within|from|attached\s+to)\s+(?:the\s+|our\s+|my\s+|all\s+)*"
                        r"(?:e-?mails?|mails?|messages?)\b")
_NAME_STOP = frozenset("""
from to by with of for in on at since before after during between that which who whose and or but sent send
received got get we i us me our my you they them that this these those were was is are have has had did do does
named called titled mention mentions mentioning mentioned contain contains containing about regarding concerning
as a an the please pls only just all any every ever so far yet till until now today year month week last this
attachments attachment files file documents document docs doc
""".split())
_WORDS = r"((?:[\w#+.&'’-]+(?:\s+|$)){1,4})"
_NAMED = re.compile(r"(?i)\b(?:named|called|titled|(?:with|having)\s+(?:the\s+|a\s+)?(?:file\s*)?names?"
                    r"(?:\s+(?:containing|including|like|with|of))?|whose\s+(?:file\s*)?names?\s+"
                    r"(?:contains?|ha(?:s|ve)|includes?))\s+" + _WORDS)
_HOLDING = re.compile(r"(?i)\b(?:(?:that|which)\s+)?(?:mention(?:s|ing|ed)?|contain(?:s|ing)?|about|regarding|"
                      r"concerning|(?:with|having|has|have)\s+the\s+words?|(?:that\s+)?says?|saying)\s+" + _WORDS)
_PERSON_CUE = re.compile(r"(?i)\b(sent\s+by|sent\s+to|from|by|to|with)\s+" + _WORDS)
_ABOUT_CUE = re.compile(r"(?i)\b(?:of|for|belonging\s+to)\s+" + _WORDS)
_POSSESSIVE = re.compile(r"(?i)\b([A-Za-z][\w.-]*(?:\s+[A-Za-z][\w.-]*)?)['’]s\s+(?=" +
                         "|".join(f"(?:{rx})" for _k, rx in _KIND_WORDS) + r"|attachments?|files?|documents?)")
_DID_SEND = re.compile(r"(?i)\b(?:did|has|have)\s+([A-Za-z][\w.'-]*)\s+(?:ever\s+)?(?:sen[dt]|share[d]?|attach(?:ed)?|"
                       r"forward(?:ed)?|e-?mail(?:ed)?)\b(?:\s+(?:us|me))?")
_FILES_SENT = re.compile(r"(?i)\b(?:we|i)\s+(?:have\s+|had\s+|ever\s+)?(?:sent|send|shared|share|attached|attach|"
                         r"forwarded|forward|e-?mailed|mailed|submitted)\b|\boutgoing\b|\bsent\s+out\b")
_FILES_GOT = re.compile(r"(?i)\b(?:we|i)\s+(?:have\s+|had\s+|ever\s+)?(?:received|receive|got|get)\b|\breceived\b|"
                        r"\bincoming\b|\bsent\s+(?:to\s+)?(?:us|me)\b|\b(?:came|come)\s+in\b")
_FILES_FILLER = frozenset("""
list show give find get fetch pull download export collect gather see display bring me us i we you please pls
kindly can could would will do did does is are was were be been have has had there here which what where how many
much number count total of in on this mailbox ever so far yet till now only just them those these ones one
that all every each any the a an our my your attachment attachments file files document documents docs doc
attached kind kinds type types every some received sent got to with and also plus
""".split())
# "send me the resumes", "i need all pdfs from rhea": asked of the viewer, never "send them to rhea" or "the
# documents we need from rhea" (those words stay, and PLAN reads the question)
_FILES_ASKED = re.compile(r"(?i)^\s*(?:(?:please|pls|kindly)\s+)?(?:send\s+(?:me|us)(?:\s+over)?|(?:i|we)\s+"
                          r"(?:need|want|would\s+like)(?:\s+to\s+(?:see|get|have|download))?)\b")
# "anyone", "somebody": no one in particular ("did anyone send pdfs": the ones we received)
_NOBODY = frozenset("anyone anybody someone somebody everyone everybody people they he she you it".split())
# "resumes received by rhea": the ones she received, so the ones we sent her
_FILES_GOT_BY = re.compile(r"(?i)\b(?:received|receive[sd]?|got|gotten)\s+by\s+" + _WORDS)
# "attachments in the inbox", "pdfs in the sent items folder": one folder of the mailbox
_FOLDER = re.compile(r"(?i)\b(?:in|from|inside|within)\s+(?:the\s+|my\s+|our\s+)?(?:(?P<known>inbox|sent\s+items|"
                     r"sent\s+mail|outbox|drafts|deleted\s+items|trash|junk(?:\s+e-?mail)?|spam|archive)"
                     r"(?:\s+folder)?|(?P<named>[A-Za-z][\w&' -]{0,30}?)\s+folder)\b")
_FOLDER_SAID = {"sent mail": "sent", "sent items": "sent", "trash": "deleted items", "spam": "junk",
                "junk e-mail": "junk", "junk email": "junk"}


_QUOTE_CUE = re.compile(r"(?i)(?:\b(?:(?:that|which)\s+)?(?:mention(?:s|ing|ed)?|contain(?:s|ing)?|about|regarding|"
                        r"concerning|(?:with|having|has|have)\s+the\s+words?|says?|saying)|"
                        r"(?P<named>\b(?:named|called|titled|(?:with\s+|having\s+)?(?:the\s+|a\s+)?(?:file\s*)?"
                        r"names?(?:\s+(?:containing|including|like|with|of))?)))\s*$")


def _blank(text: str, span: tuple[int, int]) -> str:
    return text[:span[0]] + " " * (span[1] - span[0]) + text[span[1]:]


def _phrase_at(m: re.Match, g: int, *, joins: bool = False) -> tuple[list[str], int]:
    """The words of a name or of what to find at group g of m, up to the first word that starts another part of
    the question, and where they end in the text. joins: "java and python" is two things to find."""
    out: list[list[str]] = [[]]
    end = m.start(g)
    toks = list(re.finditer(r"\S+", m.group(g)))
    for k, tok in enumerate(toks):
        word = tok.group(0)
        bare = word.strip(".,;:!?\"'“”’").casefold()
        if joins and bare in ("and", "or", "&") and out[-1] and k + 1 < len(toks):
            nxt = toks[k + 1].group(0).strip(".,;:!?\"'“”’").casefold()
            if nxt and nxt not in _NAME_STOP and not _YEAR.fullmatch(nxt):
                out.append([])
                continue
        if not bare or bare in _NAME_STOP or _YEAR.fullmatch(bare):
            break
        out[-1].append(word.strip(".,;:!?\"“”"))
        end = m.start(g) + tok.end()
        if word[-1:] in ",;:!?":
            break
    return [" ".join(x) for x in out if x], end


def _files_text(text: str) -> str:
    """"pdfs from 2024", "files from march": during then, as "in 2024" reads (never "from 2024 to 2025")."""
    return re.sub(r"(?i)\bfrom(\s+(?:(?:19|20)\d\d|" + _MONTH_WORD + r"(?:\s+(?:19|20)\d\d)?|last\s+(?:year|month|"
                  r"week|quarter)|this\s+(?:year|month|week|quarter)))\b(?!\s*(?:-|–|to|till|until|through|thru|"
                  r"onwards?|and)\b)", r"in\1", text)


def files_request(text: str, known: Callable[[str], bool | None] | None = None, *, today: date | None = None,
                  stats: dict | None = None) -> dict | None:
    """{"person", "direction", "terms", "names", "kinds"} when the question asks for attachments themselves and
    every word of it is placed, else None (PLAN reads it). Never a question for emails ("emails with
    attachments", "how many emails had a pdf"): the emails come first there, and a list of emails answers it."""
    t = _files_text(spelled(text or "", known))
    if askchat.glued(t) or _COMPOSE.match(t) or askchat.file_only(t) or len(t) > 300:
        return None
    t = _FILE_TAIL.sub(lambda m: " " * len(m.group(0)), t)          # "as a pdf": the answer's format
    t = _FILES_ASKED.sub(lambda m: " " * len(m.group(0)), t)
    terms: list[str] = []
    names: list[str] = []
    any_of = {"terms": False, "names": False}
    # "Priya Sharma's resume": the files that name her (read before the kinds are taken out)
    for m in list(_POSSESSIVE.finditer(t)):
        who, _end = _phrase_at(m, 1)
        if who and who[0].casefold() not in ("our", "my", "your", "their", "his", "her", "its"):
            terms += who
            t = _blank(t, (m.start(1), m.end(1) + 2))      # the name and its 's
    for q in list(_QUOTED.finditer(t)):
        # the cue right before a phrase typed in quotes says where it is looked for: 'named "offer"' in the
        # file's name, 'that mention "start date"' (or nothing) anywhere in the file
        if not re.search(r"\w", q.group(1)):
            return None                 # '"-"', '"#"': nothing a search can find
        cue = _QUOTE_CUE.search(t, 0, q.start())
        named = bool(cue and cue.group("named"))
        (names if named else terms).append(q.group(1).strip())
        t = _blank(t, (cue.start() if cue else q.start(), q.end()))
    for rx, into, key in ((_NAMED, names, "names"), (_HOLDING, terms, "terms")):
        for m in list(rx.finditer(t)):
            words, end = _phrase_at(m, 1, joins=True)
            if not words or any(not re.search(r"\w", w) for w in words):
                return None
            said = t[m.start(1):end]
            ors = len(words) > 1 and re.search(r"(?i)\bor\b", said) is not None
            if ors and re.search(r"(?i)\band\b|&", said):
                return None             # "java or python and sql": PLAN reads which
            if (ors or any_of[key]) and into:
                return None             # "or" next to another phrase of the same kind
            any_of[key] = ors
            into += words
            t = _blank(t, (m.start(), end))
    kinds: list[str] = []
    first_file = None
    for k, rx in _KIND_RE:
        for m in rx.finditer(t):
            kinds.append(k)
            first_file = m.start() if first_file is None else min(first_file, m.start())
            t = _blank(t, m.span())
    for m in _FILE_NOUN.finditer(t):
        first_file = m.start() if first_file is None else min(first_file, m.start())
    if first_file is None:
        return None
    mail = re.search(r"(?i)\b" + _MAIL_NOUN + r"\b", t)
    if mail and mail.start() < first_file:
        return None                     # "emails with attachments", "emails that have resumes": emails
    t = _IN_EMAILS.sub(lambda m: " " * len(m.group(0)), t)
    direction = ""
    person: str | None = None
    folder = ""
    fm = _FOLDER.search(t)
    if fm:
        said = " ".join((fm.group("known") or fm.group("named") or "").lower().split())
        if fm.group("named") and said.split()[0] in _NAME_STOP:
            return None                 # "files from that folder": PLAN reads which
        folder = _FOLDER_SAID.get(said, said)
        t = _blank(t, fm.span())
        if _FOLDER.search(t):
            return None                 # two folders
    got_by = _FILES_GOT_BY.search(t)
    if got_by:
        words, end = _phrase_at(got_by, 1)
        if len(words) != 1 or words[0].casefold() in _NOBODY:
            return None
        person, direction = words[0], "sent"
        t = _blank(t, (got_by.start(), end))
    addresses = emails_in(t)
    if len(addresses) > 1:
        return None
    if _FILES_SENT.search(t) and _FILES_GOT.search(t):
        return None                     # ours and theirs at once: PLAN tells which
    if _FILES_SENT.search(t):
        if direction == "sent" and person:
            pass
        elif direction:
            return None
        direction = "sent"
    elif _FILES_GOT.search(t):
        if direction:
            return None                 # "files we got, received by rhea": PLAN reads which
        direction = "received"
    dated = t                           # the dates are read here, never inside a name or words typed in quotes
    read = _read_dates(t, today or date.today(), stats or {})
    if read is None:
        return None
    for s, e in read[2]:
        t = _blank(t, (s, e))
    if addresses:
        m = re.search(r"(?i)(?:\b(sent\s+by|sent\s+to|from|by|to|with)\s+)?" + re.escape(addresses[0]), t)
        if not m:
            return None
        cue = " ".join((m.group(1) or "").lower().split())
        if person:
            return None
        person = addresses[0]
        if cue in ("to", "sent to"):
            direction = direction or "sent"
        elif cue in ("from", "by", "sent by"):
            direction = direction or "received"
        t = _blank(t, m.span())
    did = _DID_SEND.search(t)
    if did and did.group(1).casefold() in _NOBODY - {"you", "they", "he", "she", "it"}:
        direction = direction or "received"         # "did anyone send pdfs": the ones we received
        t = _blank(t, did.span())
    elif did and did.group(1).casefold() not in _NAME_STOP | _NOBODY:
        if person:
            return None
        person, direction = did.group(1), direction or "received"
        t = _blank(t, did.span())
    for m in list(_PERSON_CUE.finditer(t)):
        cue = " ".join(m.group(1).lower().split())
        first = (m.group(2).split() or [""])[0]
        if first.strip(".,;:!?").casefold() in ("us", "me", "myself", "ourselves"):
            direction = direction or ("received" if cue in ("to", "sent to") else "sent")
            t = _blank(t, (m.start(), m.start(2) + len(first)))
            continue
        words, end = _phrase_at(m, 2)
        if not words:
            continue
        if person or words[0].casefold() in _NOBODY:
            return None                 # two people, or "from anyone": PLAN reads how
        person = words[0]
        if cue in ("to", "sent to"):
            direction = direction or "sent"
        elif cue in ("from", "by", "sent by"):
            direction = direction or "received"
        t = _blank(t, (m.start(), end))
    for m in list(_ABOUT_CUE.finditer(t)):
        words, end = _phrase_at(m, 1)
        if not words:
            continue
        terms += words
        t = _blank(t, (m.start(), end))
    t = _FILES_SENT.sub(" ", t)
    t = _FILES_GOT.sub(" ", t)
    left = [w.casefold() for w in re.findall(r"[\w'’-]+", t)]
    if any(w not in _FILES_FILLER for w in left):
        return None
    return {"person": person, "direction": direction or "any", "terms": _sanitised(terms, 60, MAX_EXTRA_TERMS),
            "names": _sanitised(names, 60, MAX_EXTRA_TERMS), "kinds": list(dict.fromkeys(kinds)),
            "any_terms": any_of["terms"], "any_names": any_of["names"], "folder": folder, "dated": dated}


def files_plan(person: str | None, *, direction: str = "any", date_from: str | None = None,
               date_to: str | None = None, terms: list[str] | None = None, names: list[str] | None = None,
               kinds: list[str] | None = None, source: str = "quick", any_terms: bool = False,
               any_names: bool = False, folder: str = "") -> Plan:
    """The plan of a list of attachments (no AI). Its columns are files.FILE_COLUMNS."""
    from .files import KINDS, file_columns
    plan = _empty_plan("files", "file", "one attachment of one email", file_columns(), source=source,
                       person=person or None, date_meaning="email")
    plan.direction = direction if direction in DIRECTIONS else "any"
    plan.date_from, plan.date_to = date_from, date_to
    plan.extra_terms = list(terms or [])
    plan.name_terms = list(names or [])
    plan.file_kinds = [k for k in dict.fromkeys(kinds or []) if k in KINDS]
    plan.any_terms = bool(any_terms) and len(plan.extra_terms) > 1
    plan.any_names = bool(any_names) and len(plan.name_terms) > 1
    plan.folder = " ".join(str(folder or "").split())[:40]
    return plan


def files_plan_for(text: str, found: dict, *, today: date | None = None, stats: dict | None = None,
                   source: str = "quick") -> Plan:
    """A files plan from files_request's reading of the question, with its dates."""
    today, stats = today or date.today(), stats or {}
    d1, d2 = mail_dates(found.get("dated") or _files_text(spelled(text)), today, stats)
    return files_plan(found.get("person"), direction=found.get("direction") or "any",
                      date_from=d1.isoformat() if d1 else None, date_to=d2.isoformat() if d2 else None,
                      terms=found.get("terms"), names=found.get("names"), kinds=found.get("kinds"), source=source,
                      any_terms=bool(found.get("any_terms")), any_names=bool(found.get("any_names")),
                      folder=found.get("folder") or "")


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
# "the ones she sent us" are theirs, "the ones we sent" ours ("her replies", "our replies": which of them are
# replies, for the AI, _FOLLOW_NOT_READ)
_FOLLOW_RECEIVED = re.compile(r"(?i)\b(?:received|receive|got|incoming|inbox|"
                              r"(?:we|i)\s+(?:ever\s+)?get|"
                              r"(?:who|wrote|written|sent|send|e-?mailed|mailed)\s+(?:to\s+)?(?:us|me)|"
                              r"who\s+(?:wrote|sent|e-?mailed)|"
                              r"(?:she|he|they|it)\s+(?:sent|send|wrote|write|e-?mailed|e-?mail)|"
                              r"sent\s+(?:us|me|by)|"
                              r"(?:from|by)\s+(?:her|him|them)|(?:her|his|their)\s+(?:emails?|mails?|messages?))\b")
# ("the ones for her": hers in place of these, or the ones we sent her? The AI reads it, as "for ben")
_FOLLOW_SENT = re.compile(r"(?i)\b(?:we|i)\s+(?:sent|send|wrote|e-?mailed|mailed)\b|"
                          r"\b(?:sent|outgoing|outbox)\b(?!\s+(?:us|me|by)\b)|\bto\s+(?:her|him|them)\b")
# "who is selma?", "what's bluepeak", "tell me about ben": a question about someone, not this list changed
_FOLLOW_NOT_LIST = re.compile(r"(?i)\b(?:who|what)(?:'s|s\b|\s+(?:is|are|was|were)\b)|\btell\s+me\b|"
                              r"\b(?:everything|anything)\s+about\b")
# "the latest ones", "the oldest emails", "who sent the most", "first 5": an order or a count of this list, which
# the rules cannot apply; never words to find
_FOLLOW_ORDER = frozenset("""
latest newest oldest earliest recent recently lately new newer older old most least fewest top bottom first last
sort sorted order ordered biggest largest smallest longest shortest often frequently
mine ours yours
""".split())                             # "only mine": whose, said too loosely for the rules
# "the ones ben sent", "did selma write?", "ben to us": the person named wrote them (see _wrote_them)
_WROTE = r"(?:sent|send|sends|wrote|write|writes|written|replied|reply|replies|e-?mailed|e-?mails|mailed|forwarded)"
_MAIL_THINGS = r"(?:e-?mails?|mails?|messages?|repl(?:y|ies)|threads?|notes?)"
# a word that says who wrote: when no rule read which way from it ("and did we email marcus", "and the one we
# mail"), the AI changes the list; this list's own direction is never kept for it
_FOLLOW_VERB = re.compile(r"(?i)\b(?:send|sends|sent|wrote|write|writes|written|e-?mail|e-?mailed|mail|mailed|"
                          r"messaged|replied|forwarded|received|receive|got)\b")
_FOLLOW_ANY = re.compile(r"(?i)\b(?:both\s+ways|both\s+directions|either\s+way|any\s+direction|in\s+and\s+out|"
                         r"between\s+(?:me|us)\s+and|between\s+[\w.@'-]+(?:\s+[\w.@'-]+)?\s+and\s+(?:me|us)\b|"
                         r"to\s*(?:and|or|&|/)\s*from|from\s*(?:and|or|&|/)\s*to|" + _SENT_WORD +
                         r"\s*(?:and|or|&|/|plus)\s*" + _GOT_WORD + r"|" + _GOT_WORD + r"\s*(?:and|or|&|/|plus)\s*" +
                         _SENT_WORD + r"|both)\b")
# A date word left once the dates read exactly are taken out ("and in april or may", "and 2023 too", "the week
# after"): a date the rules did not read, for the AI
_FOLLOW_DATE_LEFT = re.compile(r"(?i)\b(?:" + _MONTH_WORD + r"|\d+(?:st|nd|rd|th)?|q[1-4]|h[12]|fy\d*|days?|weeks?|"
                               r"weekends?|months?|years?|quarters?|today|tonight|yesterday|tomorrow|ago|since|until|"
                               r"till|during|before|after|previous|prior|preceding|next|following|past|this|"
                               r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b")
# What the list of emails before cannot be changed into by the rules: some left out ("and from anyone but rhea",
# "except ben"), what the header list does not hold ("only unread ones", "with attachments", "her replies"), more
# added rather than the list changed ("and selma too"), or the answer above pointed at ("the ones in it")
_FOLLOW_NOT_READ = re.compile(
    r"(?i)\b(?:except|excluding|exclude[sd]?|other\s+than|besides|apart\s+from|aside\s+from|without|unless|not|"
    r"never|nor|neither|none|nobody|minus|anyone|anybody|everyone|everybody|someone|somebody|every|each|all\s+but|"
    r"unread|unopened|opened|flag(?:s|ged)?|important|starred|urgent|priority|attach\w*|subjects?|body|bodies|cc|"
    r"bcc|cc'?d|copied|repl(?:y|ies|ied|ying)|respon(?:d|ds|ded|se|ses)|answered|unanswered|forward(?:s|ed|ing)?|"
    r"fwd|drafts?|deleted|junk|spam|archived?|folders?|sizes?|larger|bigger|smaller|average|per|whom|whose|"
    r"too|also|plus|as\s+well|additionally|in\s+addition|"
    # "what about the others", "the rest", "the remaining": who is not in this list, which only the AI knows
    r"others?|rest|remaining|remainder|else|"
    # "only the ones with pdfs", "the big ones", "the ones in sent items": what is attached, how big, or a folder,
    # which the header list does not hold
    r"pdfs?|images?|pictures?|photos?|files?|documents?|docs?|links?|spreadsheets?|big|small|large|huge|tiny|"
    r"long|longer|short|shorter|items?|"
    r"(?:in|on|at|about|from|to|for|with|by|of)\s+(?:it|that|this|those|these))\b|n't\b|"
    # "who did ben email": whom he wrote to ("who wrote to us" is the emails we got)
    r"\bwho\b(?!\s+" + _WROTE + r"\b)|"
    # "the ones she sent them": between two others
    r"\b(?:she|he|they)\s+(?:\w+\s+)?" + _WROTE + r"\s+(?:her|him|them)\b")
# "everything but ben", "the list but rhea": some left out. "same but for 2023", "same but from ben": the same
# list with that changed (read on the message as typed, before its dates are taken out)
_FOLLOW_BUT = re.compile(r"(?i)\w\W+but\b(?!\s+(?:for|from|to|by|with|in|on|during|about|now|only|just|this|"
                         r"last)\b)")
# a pronoun with someone named: "what ben sent her", "the ones she sent to selma" (between two others)
_FOLLOW_PRONOUN = re.compile(r"(?i)\b(?:she|he|they|her|him|them|hers|his|their|theirs)\b")
# whose, said of someone else: "only her colleagues", "the ones with her manager", "their invoices" ("her emails",
# "the ones we sent her about the invoice" are hers and to her)
_FOLLOW_WHOSE = re.compile(r"(?i)\b(?:her|his|their|its)\s+(?!(?:e-?mails?|mails?|messages?|ones?|about|regarding|"
                           r"mentioning|containing|and|or|in|on|at|from|to|for|with|by|too|again|instead|only|just|"
                           r"please|then|now|as|that|which|who|so|either|both)\b)[a-z]")
# words the rules pass over in a follow-up: joining, direction, cue and these ("the bluepeak team", "the ones that
# were sent to us"); any other word that never names someone ("this", "or", "my", "vendors") is for the AI
_FOLLOW_OK = frozenset("that who between team teams people company".split())
_FOLLOW_DIRECTION = frozenset("""
received receive got incoming inbox replies reply replied sent send wrote written emailed mailed outgoing outbox
she he they it her him his their theirs we i us me our both ways way either direction directions out write email
""".split())
_FOLLOW_CUES = frozenset("to for from by with about".split())
# ("and from ben on time": "on" is not one of these, so the AI reads it)
_TERM_CUE = re.compile(r"(?i)\b(?:about|regarding|mentioning|containing|with\s+(?:the\s+)?words?|that\s+mention)\s+"
                       r"(.{1,120})$")
# "the year before", "the previous month", "next year": the list's own dates, moved
_PLAN_SHIFT = re.compile(r"(?i)\b(?:the\s+)?(year|month)\s+(before|after)\b|\b(previous|prior|preceding|next|following)"
                         r"\s+(year|month)\b")
_BARE_MONTH = re.compile(r"(?i)\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|june?|july?|aug(?:ust)?|"
                         r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b")


# "how many of those are ...", "and how many of them were ...": a count of these emails, narrowed
_OF_THESE = re.compile(r"(?i)^(?:(?:and|so|ok(?:ay)?)[\s,]+)?how\s+many\s+of\s+(?:those|these|them)\b")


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


def _follow_dates(t: str, plan: Plan, today: date,
                  stats: dict) -> tuple[date | None, date | None, list[tuple[int, int]]] | None:
    """(from, to, where they stand in t) of the dates a follow-up names, read exactly (_read_dates) against the
    list before it, or None when one is not read exactly ("and in april and may", "and on or after april 5"):
    "and in March?" after a list of 2023 is March 2023; "before March" keeps the list's start; "the year before"
    moves the list's own dates; "and last year", "and april last year", "last month" are counted from today."""
    m = _PLAN_SHIFT.search(t)
    if m:
        unit = (m.group(1) or m.group(4)).lower()
        word = (m.group(2) or m.group(3)).lower()
        d1, d2 = _shift(plan, unit, -1 if word in ("before", "previous", "prior", "preceding") else 1)
        return (d1, d2, [m.span()]) if d1 and d2 else None
    # ("and in april and may" after a list: added to it, or in its place? The AI reads it)
    read = _read_dates(t, today, stats, and_range=False)
    if read is None:
        return None
    d1, d2, spans, relative, _ = read
    if not spans:
        bare = _BARE_MONTH.search(t)      # "and march?", "what about march": a month on its own is a date here
        read = _read_dates(f"in {bare.group(1)}", today, stats) if bare else None
        if read is None:
            return None, None, []
        d1, d2, _, relative, _ = read
        spans = [bare.span()]
    said = " ".join(t[s:e] for s, e in spans)
    if relative or re.search(r"(?i)\b(?:this|last|current|previous|prior)\s+year\b", said):
        return d1, d2, spans                # from today, as in a first question, never in the list's year
    d1, d2, _ = fix_dates(d1, d2, said, stats)
    p1, p2 = _iso(plan.date_from), _iso(plan.date_to)
    if p1 and p2 and p1.year == p2.year and not _YEAR.search(said) and (d1 or d2):
        # "and in March?", "before June" after a list of 2023: in 2023
        d1, d2 = _in_year(d1, p1.year), _in_year(d2, p1.year)
    if d2 and not d1 and (_BEFORE.search(t) or _UNTIL.search(t)) and p1 and p1 <= d2:
        d1 = p1                             # "before March": from the list's start
    if d1 and not d2 and _AFTER.search(t) and p2 and p2 >= d1:
        d2 = p2
    return d1, d2, spans


def _name_groups(plain: str) -> list[tuple[str | None, list[str]]]:
    """(the cue word before it, the words) of each run of words that are not joining, direction or date words:
    "and from ben" -> [("from", ["ben"])]; "the invoice ones" -> [(None, ["invoice"])]; "and from the bluepeak
    team" -> [("from", ["bluepeak"])]. A name ends at its "'s": "ben's emails" -> [(None, ["ben"])]; "ben's
    invoice" -> two runs."""
    groups: list[tuple[str | None, list[str]]] = []
    cue, run, prev = None, [], None
    for w in re.findall(r"[A-Za-z0-9][\w.'&-]*", plain):
        w = w.strip(".'")
        own = len(w) > 2 and w.lower().endswith("'s")
        if own:
            w = w[:-2]
        low = w.lower()
        if low in _FOLLOW_LEAN or low in _FOLLOW_DIRECTION or low in _NOT_NAME:
            if run:
                groups.append((cue, run))
                run = []
            if not (prev in _FOLLOW_CUES and low in ("the", "our", "my", "a", "an")):
                prev = low               # "from the bluepeak team": still from
            continue
        if not run:
            cue = prev if prev in _FOLLOW_CUES else None
        run.append(w)
        prev = None
        if own:
            groups.append((cue, run))
            run = []
    if run:
        groups.append((cue, run))
    return groups


def _wrote_them(text: str, who: str) -> bool:
    """`who` (a name or an address in the message) wrote the emails asked for: "the ones ben sent", "selma
    replied", "did selma write?", "what did ben send", "ben to us", "ben's emails", "rhea@bluepeak.test sent"."""
    w = re.escape(who)
    return bool(re.search(r"(?i)(?<![\w.@'-])(?:did\s+" + w + r"\s+(?:ever\s+)?"
                          r"(?:send|write|e-?mail|mail|reply|forward)\b|"
                          + w + r"\s+(?:(?:has|have|had|ever|just|also|already)\s+)*" + _WROTE + r"\b|"
                          + w + r"\s+(?:to|for)\s+(?:us|me)\b|" + w + r"'s\s+" + _MAIL_THINGS + r"\b)", text))


def follow_up_narrows(text: str) -> bool:
    """A message after a list of emails that keeps only some of them ("how many of those are from 2024", "only
    the ones from 2023"), never another list ("and in 2023?", "what about selma?")."""
    t = " ".join((text or "").replace("’", "'").split())
    return bool(_OF_THESE.match(t) or re.search(r"(?i)\b(?:only|just)\b", t))


def mails_follow_up(text: str, plan: Plan, *, today: date | None = None, stats: dict | None = None,
                    known: Callable[[str], bool | None] | None = None) -> Plan | None:
    """The list of emails a short message asks for after `plan` (a mail list): the same list with what the
    message changes (another person, a direction, dates, more words to find). None unless every word of the
    message is one of those or a joining word ("sort by date", a whole new question: not a follow-up), and
    whenever something in it is not read exactly (a date, "except", "unread", "she sent to selma"): the AI
    changes the list then. known(name): is it someone in this mailbox? A word that is not ("with invoice") is a
    word to find; None, a word of longer names ("bench" in "Bench Partner 01"), is for the AI."""
    t = " ".join(spelled((text or "").replace("’", "'"), known).split())
    if not t or len(t) > 200 or plan is None or plan.route != "mails":
        return None
    # "how many of those are from 2023": these emails narrowed, then counted
    of_these = _OF_THESE.match(t)
    if of_these:
        t = "how many" + t[of_these.end():]
    narrows = follow_up_narrows(text)
    if _FOLLOW_NOT_LIST.search(t):
        return None                      # "who is selma?": its own question
    today, stats = today or date.today(), stats or {}
    addresses = emails_in(t)
    if len(addresses) > 1:
        return None
    dates = _follow_dates(t, plan, today, stats)
    if dates is None:
        return None                      # "and in april and may", "and on or after april 5": for the AI
    d1, d2, spans = dates
    if narrows and (d1 or d2):
        # "only 2024", "only the ones from 2024", "how many of those are from 2023": the dates of this list that
        # are also in the ones named; none at all ("only 2023" after a list of March 2024) is for the AI
        p1, p2 = _iso(plan.date_from), _iso(plan.date_to)
        d1 = max(d for d in (d1, p1) if d) if d1 or p1 else None
        d2 = min(d for d in (d2, p2) if d) if d2 or p2 else None
        if d1 and d2 and d1 > d2:
            return None
    mask = list(t)
    for s, e in spans:
        mask[s:e] = " " * (e - s)
    plain = " ".join(re.sub(r"\S+@\S+", " ", "".join(mask)).split())
    # what was read stays a word here, so "to selma@x.test that" is never "to that"
    marked = re.sub(r"\S+@\S+", "x", "".join("x" if m == " " and c != " " else c for m, c in zip(mask, t)))
    if _FOLLOW_DATE_LEFT.search(plain) or _FOLLOW_NOT_READ.search(marked) or _FOLLOW_BUT.search(t) or \
            _FOLLOW_WHOSE.search(plain):
        return None                      # "and in april or may", "and from anyone but rhea", "only her colleagues"
    if any(w in _FOLLOW_ORDER for w in re.findall(r"[a-z]+", plain.lower())):
        return None                      # "the latest ones", "who sent the most": for the AI, never words to find
    terms: list[str] = []
    m = _TERM_CUE.search(plain)
    if m and not re.search(r"(?i)\b(?:what|how)\s*$", plain[:m.start()]):
        terms = _term_words(m.group(1), keep_broad=True)
        wanted = {w.lower() for w in terms}
        words = [w.strip(".'-").lower() for w in re.findall(r"[\w'.&+#-]+", m.group(1))]
        if not terms or any(w not in wanted | _SPAN_OK for w in words) or any(
                w in ("to", "for") and nxt in wanted for w, nxt in zip(words, words[1:])) or \
                not _one_thing(words, wanted):
            return None                  # "and about it", "about the invoice for ben", "about the invoice quickly"
        plain = plain[:m.start()]
    for w in re.findall(r"[A-Za-z0-9][\w.'&-]*", plain):
        low = re.sub(r"'s$", "", w.strip(".'").lower())
        if low in _NOT_NAME and low not in _FOLLOW_LEAN | _FOLLOW_DIRECTION | _FOLLOW_CUES | _FOLLOW_OK:
            return None                  # "and to all vendors", "from my manager", "this one": not read exactly
    person = addresses[0] if addresses else None
    cue, theirs = None, False
    if addresses:
        cue = "from" if re.search(r"(?i)\b(?:from|by)\s+\S+@", t) else "to" if re.search(r"(?i)\bto\s+\S+@", t) \
            else "with" if re.search(r"(?i)\bwith\s+\S+@", t) else "for" if re.search(r"(?i)\bfor\s+\S+@", t) \
            else None
        theirs = _wrote_them(t, person)
    groups = _name_groups(plain)
    if len(groups) > 1 or any(len(g[1]) > 3 for g in groups):
        return None                      # more than one thing named: not a short follow-up
    if cue == "for" or (groups and groups[0][0] == "for"):
        # "same but for selma", "and for ben": the same list with her in place of rhea, or the ones we sent her?
        # The AI reads it with the list
        return None
    if groups:
        cue_word, words = groups[0]
        if any(w.isdigit() for w in words):
            return None
        name = " ".join(words)
        if person:
            return None                  # an address and another name
        if known is None and cue_word is None:
            return None                  # no way to tell a name ("and ben") from words ("hide subject")
        theirs = _wrote_them(plain, name)
        if not theirs and re.search(r"(?i)(?<![\w.@'-])" + re.escape(name) + r"'s\b", plain):
            return None                  # "and ben's?", "ben's invoice": whose, but not which emails
        here = known(name) if known is not None else True
        if here is None:
            return None                  # "the bench ones", "with sales": a word of longer names, someone or a word
        if not here:
            # not someone here: words to find only when said so ("with invoice", "only invoice", "the invoice
            # ones"); anything else ("Every Java placement", "from invoice") is for the AI to read
            said = cue_word in ("with", "about") or re.match(r"(?i)\s*(?:and\s+)?(?:only|just)\b", plain) or \
                re.search(r"(?i)\b" + re.escape(words[-1]) + r"\s+(?:ones?|e-?mails?|mails?|messages?)\b", plain)
            found = _term_words(name, keep_broad=True) if said and not theirs else []
            if not found or len(found) != len(words) or any(_adverb(w) for w in words):
                return None              # "and john's emails", "the ones john sent", "only via outlook", "only
                #                          quickly": someone, or not only words to find
            terms = list(dict.fromkeys([*terms, *found]))
        else:
            person, cue = name, cue_word
    if person and _FOLLOW_PRONOUN.search(re.sub(r"\S+@\S+", " ", t)):
        return None                      # "what ben sent her", "the ones she sent to selma": between two others
    direction = "any" if _FOLLOW_ANY.search(plain) or (person and cue == "with") else None
    if theirs and cue == "to":
        return None                      # "our replies to ben's emails": ours or theirs, the AI reads it
    if direction is None and person and cue in ("from", "by"):
        direction = "received"           # "and from ben", "sent by ben", "only from rhea"
    elif direction is None and person and cue == "to":
        direction = "sent"
    elif direction is None and person and theirs:
        direction = "received"           # "the ones ben sent", "did selma write?", "ben's emails", "ben to us"
    if direction is None:
        direction = "received" if _FOLLOW_RECEIVED.search(plain) else "sent" if _FOLLOW_SENT.search(plain) else None
    if direction is None and _FOLLOW_VERB.search(plain):
        # "and did we email marcus": which way, said in words the rules do not read. Never the words to find,
        # cut off above ("about the mail server", "only about the write-up")
        return None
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
    if of_these and (out.person != plan.person or out.direction != plan.direction):
        return None                      # "how many of those are from selma": of Rhea's, none, or hers? The AI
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

def plan_request(request: str, stats: dict, today: date, chat: str = "") -> ChatRequest:
    system = prompts.PLAN_SYSTEM
    user = prompts.plan_user(request, stats, today, chat)
    schema = prompts.plan_schema()
    est = estimate_tokens(system + user + json.dumps(schema))
    return ChatRequest(purpose="plan", system=system, user=user, schema_name="plan", schema=schema,
                       max_output_tokens=PLAN_MAX_OUTPUT, effort="low", est_input_tokens=est)


def make_plan(request: str, stats: dict, call: Callable[[ChatRequest], ChatResult], today: date,
              chat: str = "") -> Plan:
    """One PLAN call, validated. A bad, refused, cut-off or unusable answer is retried once, then the simple
    rules are used. QuotaExhausted and the other pause/fail errors propagate to askjob. chat: the chat the question
    was typed in, before it (prompts.plan_user)."""
    req = plan_request(request, stats, today, chat)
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
    moved = counted_back = False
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
        if relative and not (pick and any(pick)):
            # "this week", "this month", "today": the rules above do not read them. Never a year back (an export
            # read after its last email made "this week" a week of the year before): the mailbox's last week,
            # month or day, else the same span ending on its last email
            pick = relative_dates(request, last)
            if not any(pick):
                pick = (date.fromordinal(last.toordinal() - (d2 - d1).days), last)
            counted_back = True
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
    if (d1, d2) != given and (d1 or d2) and counted_back:
        # said so: "this week" is then not this week, but the last one the mailbox holds
        said = _day_label(d1) if d1 and d1 == d2 else _range_label(d1, d2) if d1 else f"up to {_day_label(d2)}"
        note = f"Read the dates as {said}, counted back from this mailbox's last email ({_day_label(last)})."
    elif (d1, d2) != given and d1:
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


# Words for kinds of things, never written as such in the emails a question is about: a search for them would
# find too little ("candidate details" finds no email that does not say "candidate").
_SEARCH_GENERIC = frozenset("""candidate candidates consultant consultants people person persons details detail list
lists email emails mail mails message messages info information everyone everybody everything all every each name
names placement placements data record records received receive sent send sending got get us we our""".split())


# Words of events: a table reads events from the emails itself (cues and the AI), so they never narrow its search
# ("placed" misses the email that says "has joined").
_SEARCH_EVENT_WORDS = frozenset("""place placed placement placements placing submit submits submitted submission
submissions submittal submittals interview interviews interviewed interviewing start starts started starting joined
joining onboard onboarded onboarding offer offers offered accepted hire hired hires hiring selected selection
confirmed confirmation requirement requirements req reqs""".split())
_SEARCH_DATE_FIELDS = frozenset({"after", "before", "year", "date", "on", "since", "until"})
_SEARCH_PEOPLE_FIELDS = frozenset({"from", "to", "cc"})


def plan_search(value, route: str, plan: Plan | None = None) -> str:
    """The AI's search-box query for the question, as the search box will run it: generic words dropped, and ""
    when nothing is left, the query cannot be read, or the route reads no emails by search (directory, person).
    Its dates go when the plan has checked dates of its own (every route applies those; the AI's guess of a year
    in the search can be off by one) and always for a table (its dates are when events happened, not when the
    emails were sent); a table's search keeps no event or skill words (the table finds those in the emails
    themselves, in any wording)."""
    if route in ("directory", "person") or not isinstance(value, str):
        return ""
    from . import search as search_mod       # search sits beside askplan; imported here to keep the order light
    kept = []
    for m in search_mod._TOKEN.finditer(value[:500]):
        neg, fld, phrase, word = m.group(1), (m.group(2) or "").lower(), m.group(3), m.group(4)
        text = (phrase if phrase is not None else word or "").casefold().strip(".,;:!?")
        if fld in _SEARCH_DATE_FIELDS and (route == "table" or (plan is not None and (plan.date_from or plan.date_to))):
            continue
        if not fld and phrase is None and not neg and text in _SEARCH_GENERIC:
            continue
        if route == "table" and not neg and fld in ("", "subject", "body") and \
                (text in _SEARCH_EVENT_WORDS or skills.resolve(text) is not None
                 or skills.resolve(phrase if phrase is not None else word or "") is not None):
            continue
        kept.append(m.group(0))
    out = search_mod.ask_check(" ".join(kept))
    if plan is not None and route in ("mails", "files") and any(
            (m.group(2) or "").lower() in _SEARCH_PEOPLE_FIELDS and not m.group(1)
            for m in search_mod._TOKEN.finditer(out)):
        plan.direction = "any"    # the search names who sent or got them; a direction on top could only empty it
    return out


def validate(data: dict, request: str, stats: dict, today: date) -> Plan:
    """_validate, with the AI's search-box query for the question (plan_search)."""
    report = _column_only_plan(request, "ai")
    if report is not None:
        return report
    plan = _validate(data, request, stats, today)
    plan.search = plan_search(data.get("search"), plan.route, plan)
    return plan


def _validate(data: dict, request: str, stats: dict, today: date) -> Plan:
    """The PLAN answer checked and normalised in code (5.2). Raises ValueError/TypeError/KeyError when the
    answer is unusable (the caller retries, then falls back to the rules)."""
    route = data.get("route")
    if route not in ROUTES:
        raise ValueError("route")
    note = _clean(data.get("note"), 200) or None
    if route == "unsupported":
        route = "answer"         # nothing is refused: a question PLAN cannot place is answered in words
    if route == "directory" and _SEND_WORDS.search(request or ""):
        route = "mails"          # who sent or received them: the emails, each with its sender and recipients
    if route == "table" and EMAIL_COUNT.search(request or ""):
        route = "answer"         # emails counted (also "as a table"): the lookup counts them exactly at once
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
        # when the dates say: the emails' own ("emails from May") are the lookup's search dates, an event's
        # ("who started in March") never (the email telling it may be sent before)
        plan.date_meaning = data.get("date_meaning") if data.get("date_meaning") in ("event", "email") else "email"
        plan.assumptions, plan.note = assumptions, None
        return plan
    row_kind = default_row_kind(route, events, request, data.get("row_kind"))
    wanted = [(c.get("field"), c.get("label")) for c in _as_list(data, "columns") if isinstance(c, dict)]
    wanted = [(f, lbl) for f, lbl in wanted if isinstance(f, str)]
    # every column the user named is shown, even one PLAN left out ("email" and "start date" hidden is a miss)
    wanted += [(f, "") for f in named_fields(request) if f not in {w for w, _ in wanted}]
    report = _report_columns(request) if route == "table" else []
    if report:
        # Retain additional user-defined headings suggested by PLAN, assigning free slots.
        extras = [label for f, label in wanted if f in prompts.COL_FIELDS and isinstance(label, str)
                  and not _COLUMN_LIST.search(request) and not _headings(label, report=True)]
        used = {f for f, _ in report}
        report.extend(zip((f for f in prompts.COL_FIELDS if f not in used), extras))
        wanted = report + [(f, label) for f, label in wanted if f not in prompts.COL_FIELDS and
                           f not in used and not _COLUMN_LIST.search(request)]
    columns = build_columns(row_kind, wanted)
    # a skill_meaning given for a plan with no skill (the skill was taken for a company) is not used
    skill_meaning = data.get("skill_meaning") if data.get("skill_meaning") in ("job", "resume", "any") \
        and (meaning_given or not skill_note) else ("job" if events else "any")
    date_meaning = data.get("date_meaning") if data.get("date_meaning") in ("event", "email") else "event"
    person = _clean(data.get("person"), 120) or None
    addresses = emails_in(request or "")
    if route == "person":
        person = addresses[0] if len(addresses) == 1 else (person or _clean(request, 120))
    if route == "files":
        found = files_request(request, today=today, stats=stats) or {}
        direction = data.get("direction") if data.get("direction") in DIRECTIONS else found.get("direction", "any")
        if direction == "any" and found.get("direction") in ("sent", "received"):
            direction = found["direction"]
        who = addresses[0] if len(addresses) == 1 else (person or found.get("person"))
        kinds = [k for k in _as_list(data, "file_kinds") if isinstance(k, str)] + list(found.get("kinds") or [])
        names = [n for n in _as_list(data, "name_terms") if isinstance(n, str)] + list(found.get("names") or [])
        # a skill named ("resumes that mention java") is a word the file must hold here
        terms = _sanitised([*(found.get("terms") or []), *extra_terms, *words,
                            *((skills.get(f).label if skills.get(f) else f) for f in families)], 60, MAX_EXTRA_TERMS)
        folder = data.get("folder") if isinstance(data.get("folder"), str) else ""
        plan = files_plan(who or company, direction=direction, date_from=d1.isoformat() if d1 else None,
                          date_to=d2.isoformat() if d2 else None, terms=terms,
                          names=_sanitised(names, 60, MAX_EXTRA_TERMS), kinds=kinds, source="ai",
                          any_terms=data.get("any_words") is True or bool(found.get("any_terms")),
                          any_names=data.get("any_words") is True or bool(found.get("any_names")),
                          folder=_clean(folder, 40) or found.get("folder") or "")
        plan.assumptions = [a for a in assumptions if a != skill_note]
        return plan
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
        return with_cc(plan, request)
    # PLAN's sentence describes PLAN's row kind; when code chose another, say what one row now is.
    row_definition = (_clean(data.get("row_definition"), 200) if row_kind == data.get("row_kind") else "") \
        or _row_phrase(row_kind)
    return Plan(route=route, row_kind=row_kind, row_definition=row_definition, columns=columns,
                skills=families, skill_words=words, skill_meaning=skill_meaning, events=events,
                # by rule, not PLAN's say: the same question read twice got true once and false once, and
                # that decides which conversations are searched at all (named events are what rows must show)
                event_filter_required=bool(events),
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
# "since March", "from 2023", "between Jan and Jun": a date said with two ends or an open one ("emails from rhea
# before March" has one end: "from" names a person there)
_TWO_ENDS = re.compile(r"(?i)\b(?:between|since|from)\s+(?:the\s+)?(?:(?:early|mid|late)[\s-]+)?(?:" + _MONTH_WORD +
                       r"(?![a-z])|(?:fy\s*)?(?:19|20)\d\d|['’]\d\d|\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?" +
                       _MONTH_WORD + r"|this\b|last\b|next\b|q[1-4]\b|h[12]\b)")


def rule_dates(request: str, today: date, stats: dict) -> tuple[date | None, date | None]:
    """Dates named in the request: this/last year, a month range, a month used as a date, or years; "before
    2024" is everything up to the end of 2023, "after March" everything from April on. A day, a quarter, the last
    weeks of a month, or a range with a year ("Dec 2023 to Feb 2024") is read exactly (_read_dates)."""
    text = request or ""
    exact = _read_dates(text, today, stats)
    if exact is not None:
        d1, d2, spans, _, what = exact
        said = " ".join(text[s:e] for s, e in spans)
        written = _YEAR.search(said)
        # "april last year", "march this year": that month, never the whole year
        year_said = written or re.search(r"(?i)\b(?:this|last)\s+year\b", said)
        if what in ("part", "quarter", "half", "season") or (what in ("day", "range") and written) or \
                (what == "month" and year_said):
            return d1, d2
    d1, d2 = _named_dates(request, today, stats)
    week = _WEEK_OF.search(text)
    if week and d1 and d2 and d1.day == 1 and _month_end(d2) and (d1.year, d1.month) == (d2.year, d2.month):
        which = week.group(1).lower()[:3]
        start = {"fir": 1, "1st": 1, "sec": 8, "2nd": 8, "thi": 15, "3rd": 15, "fou": 22, "4th": 22}.get(which)
        if start is None:                # the last seven days of the month
            return date.fromordinal(d2.toordinal() - 6), d2
        return d1.replace(day=start), d1.replace(day=start + 6)
    two_ends = _TWO_ENDS.search(text)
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
        # "since last year": from its first day on
        opened = re.search(r"(?i)\b(?:since|starting(?:\s+(?:in|from))?|as\s+of)\s+(?:this|last)\s+year\b", text)
        return date(relative, 1, 1), (None if opened else date(relative, 12, 31))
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
    text = _question_text(text)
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
    report = _column_only_plan(text, "rules")
    if report is not None:
        report.assumptions = [RULES_ASSUMPTION]
        return report
    projection = _report_columns(text)
    text = _question_text(text)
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
    if not projection and requested_columns(request) and not _TABLE_WORDS.search(text):
        plan = answer_plan(text, source="rules")
        plan.assumptions = [RULES_ASSUMPTION]
        return plan
    if _mail_reading(text) is not None or EMAIL_COUNT.search(text):
        # emails asked for with words the rules do not read ("except from ben", "with attachments"), or counted:
        # answered in words from the best-matching emails, never as a list that leaves those words out
        plan = answer_plan(text, source="rules")
        plan.assumptions = [RULES_ASSUMPTION]
        return plan
    families = list(skills.scan(text).keys())
    events: list[str] = []
    criteria = _NAMED_FIELD_RE.sub(" ", text) if projection else text
    for pattern, evs in _RULE_EVENTS:
        if pattern.search(criteria):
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
                columns=build_columns(row_kind, projection or _rule_columns(row_kind, text)), skills=families,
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
    if plan.route == "files":
        from .files import KIND_NAMES
        kinds = ", ".join(KIND_NAMES[k][1] for k in plan.file_kinds if k in KIND_NAMES) or "every kind of file"
        out = [{"k": "Files", "v": kinds, "say": None},
               {"k": "In", "v": {"sent": "emails we sent", "received": "emails we received"}.get(
                   plan.direction, "emails sent and received"), "say": None}]
        if plan.person:
            out.append({"k": "With", "v": plan.person, "say": None})
        dates = _dates_chip(plan)
        if dates:
            out.append({**dates, "say": None})
        if getattr(plan, "folder", ""):
            out.append({"k": "Folder", "v": plan.folder, "say": None})
        if plan.name_terms:
            out.append({"k": "Name holds", "v": (" or " if plan.any_names else ", ").join(plan.name_terms),
                        "say": None})
        if plan.extra_terms:
            out.append({"k": "Words", "v": (" or " if plan.any_terms else ", ").join(plan.extra_terms),
                        "say": None})
        out.append({"k": "One row is", "v": "one attachment of one email", "say": None})
        out.append({"k": "Built from", "v": "the mailbox's attachments, no AI", "say": None})
        return out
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
