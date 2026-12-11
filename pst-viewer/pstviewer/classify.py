"""Cheap, explainable automatic labels: smart tags and suggested topics.

Everything here is deterministic (keyword and header rules), runs on the CPU in
microseconds per email, and sends nothing anywhere.
"""

from __future__ import annotations

import re

_AUTOMATED_SENDER = re.compile(
    r"(^|[._-])(no-?reply|do-?not-?reply|donotreply|mailer-daemon|postmaster|bounces?|notifications?|alerts?|automated)([._-]|@)",
    re.I,
)

TOPIC_RULES: dict[str, list[str]] = {
    "Finance": [
        "invoice", "invoices", "payment", "payments", "receipt", "purchase order", "quotation",
        "quote", "tax", "gst", "vat", "bank", "salary", "refund", "budget", "expense", "expenses",
        "reimbursement", "credit note", "debit note", "remittance", "accounts payable", "billing",
    ],
    "HR and people": [
        "leave", "vacation", "holiday request", "payroll", "appraisal", "performance review",
        "resume", "cv", "interview", "offer letter", "joining", "onboarding", "resignation",
        "recruitment", "hiring", "candidate", "training", "attendance",
    ],
    "Legal and contracts": [
        "contract", "agreement", "nda", "non-disclosure", "legal", "lawsuit", "litigation",
        "compliance", "terms and conditions", "amendment", "signed copy", "notice period", "court",
    ],
    "Meetings": [
        "meeting", "agenda", "minutes", "conference call", "call at", "schedule a call",
        "teams meeting", "zoom", "webex", "catch up", "reschedule",
    ],
    "Travel": [
        "flight", "itinerary", "boarding pass", "hotel", "booking", "reservation", "check-in",
        "visa", "travel", "e-ticket", "train ticket",
    ],
    "IT and accounts": [
        "password", "login", "log in", "account locked", "reset your", "server", "outage",
        "vpn", "software", "license", "licence", "it support", "helpdesk", "ticket #", "backup",
    ],
    "Orders and deliveries": [
        "order", "shipment", "shipping", "delivery", "dispatch", "tracking number", "courier",
        "purchase", "supplier", "vendor", "stock",
    ],
    "Customers and sales": [
        "proposal", "customer", "client", "rfp", "rfq", "tender", "sales", "deal", "pricing",
        "renewal", "lead",
    ],
}

_TOPIC_PATTERNS = {
    topic: re.compile(r"\b(" + "|".join(re.escape(w) for w in words) + r")\b", re.I)
    for topic, words in TOPIC_RULES.items()
}

# Fast path for topics(), same result as the regular expressions above. The text is lowercased
# and split into word runs (\w+) and the separators between them. Every phrase starts with a
# word character, so a match can only begin at a word run that equals the phrase's first run;
# the rest of the phrase must then equal the following parts exactly ("check", "-", "in").
# A phrase that ends in a separator ("ticket #") needs a word right after it, as \b requires.
_SPLIT = re.compile(r"(\w+)")
_TOPIC_NAMES = list(TOPIC_RULES)
_FIRST_RUN: dict[str, list[tuple[int, str, list[str]]]] = {}
for _ti, _words in enumerate(TOPIC_RULES.values()):
    for _w in _words:
        _seq = _SPLIT.split(_w.lower())[1:]
        if _seq and _seq[-1] == "":
            _seq.pop()
        # kept in alternation order: the regex tries a topic's phrases one after another
        _FIRST_RUN.setdefault(_seq[0], []).append((_ti, _w.lower(), _seq))
_FIRST_SET = frozenset(_FIRST_RUN)
# Per topic: one-word phrases, and phrases of several parts ("purchase order", "check-in").
_SINGLE = [frozenset(w.lower() for w in ws if _SPLIT.split(w.lower())[1:] in ([w.lower(), ""],))
           for ws in TOPIC_RULES.values()]
_MULTI = [tuple(w.lower() for w in ws if w.lower() not in _SINGLE[i]) for i, ws in enumerate(TOPIC_RULES.values())]
# ASCII text: \w is [a-z0-9_] once lowercased, so the words can be split off without a regex.
_ASCII_NONWORD = {c: " " for c in range(128) if not (chr(c).isascii() and (chr(c).isalnum() or chr(c) == "_"))}
# Characters where re.IGNORECASE and str.lower() disagree (dotted/dotless i, long s): such text
# goes through the regular expressions so the result is always the same.
_FOLD_SPECIAL = re.compile("[\u0130\u0131\u017f]")


def _phrase_at(parts: list[str], k: int, seq: list[str]) -> bool:
    end = k + len(seq)
    if parts[k:end] != seq:
        return False
    if len(seq) % 2 == 0:  # ends with a separator: a word must follow
        return end < len(parts) and parts[end] != ""
    return True


def _scan(text: str, first_only: bool) -> list[set[str]] | set[int]:
    parts = _SPLIT.split(text.lower())
    words = parts[1::2]
    present = _FIRST_SET.intersection(words)
    if first_only:
        found: set[int] = set()
        if present:
            for i, w in enumerate(words):
                if w in present:
                    for ti, phrase, seq in _FIRST_RUN[w]:
                        if ti not in found and _phrase_at(parts, 2 * i + 1, seq):
                            found.add(ti)
        return found
    hits: list[set[str]] = [set() for _ in _TOPIC_NAMES]
    if not present:
        return hits
    resume = [0] * len(_TOPIC_NAMES)
    for i in [i for i, w in enumerate(words) if w in present]:
        k = 2 * i + 1
        done = 0
        for ti, phrase, seq in _FIRST_RUN[words[i]]:
            bit = 1 << ti
            if done & bit or k < resume[ti]:
                continue
            if _phrase_at(parts, k, seq):
                hits[ti].add(phrase)
                resume[ti] = k + len(seq)
                done |= bit
    return hits


def _topics_regex(subject: str, body: str) -> list[str]:
    found = []
    for topic, pat in _TOPIC_PATTERNS.items():
        if subject and pat.search(subject):
            found.append(topic)
            continue
        hits = {m.group(1).lower() for m in pat.finditer(body)}
        if len(hits) >= 2:
            found.append(topic)
    return found


def topics(subject: str, body: str) -> list[str]:
    """Suggested topics: a subject hit, or at least two different body hits."""
    body = body[:4000]
    if _FOLD_SPECIAL.search(subject or "") or _FOLD_SPECIAL.search(body):
        return _topics_regex(subject, body)
    in_subject = _scan(subject, True) if subject else set()
    low = None
    present: frozenset | set = frozenset()
    full = None
    found = []
    for ti, topic in enumerate(_TOPIC_NAMES):
        if ti in in_subject:
            found.append(topic)
            continue
        if low is None:
            low = body.lower()
            words = low.translate(_ASCII_NONWORD).split() if low.isascii() else _SPLIT.split(low)[1::2]
            present = _FIRST_SET.intersection(words)
        if any(m in low for m in _MULTI[ti]):
            # a phrase of several parts may match: do the exact left-to-right scan
            if full is None:
                full = _scan(body, False)
            hits = full[ti]
        else:
            hits = _SINGLE[ti] & present
        if len(hits) >= 2:
            found.append(topic)
    return found


def smart_tags(*, message_class: str, item_type: str, sender_email: str, headers, crypto: str,
               size: int | None) -> list[str]:
    tags: list[str] = []
    cls = (message_class or "").lower()
    get = (lambda k: headers.get(k)) if headers is not None else (lambda k: None)

    if get("List-Unsubscribe") or get("List-Id"):
        tags.append("newsletter")
    else:
        prec = (get("Precedence") or "").lower()
        if prec in ("bulk", "list", "junk"):
            tags.append("newsletter")

    auto = (get("Auto-Submitted") or "").strip().lower()
    if (auto and auto != "no") or cls.startswith("report.") or (sender_email and _AUTOMATED_SENDER.search(sender_email)):
        tags.append("automated")
    if cls.startswith("ipm.schedule.meeting.request"):
        tags.append("invitation")
    if crypto in ("smime", "irm", "pgp", "legacy-secure"):
        tags.append("encrypted")
    elif crypto == "smime-signed":
        tags.append("signed")
    if size and size > 10 * 1024 * 1024:
        tags.append("large")
    return tags


PUBLIC_MAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "yahoo.in", "yahoo.ca",
    "yahoo.com.au", "ymail.com", "rocketmail.com", "hotmail.com", "hotmail.co.in", "hotmail.co.uk", "hotmail.ca",
    "outlook.com", "outlook.in", "live.com", "live.in", "live.co.uk", "live.ca", "msn.com", "aol.com", "aim.com",
    "icloud.com", "me.com", "mac.com", "rediffmail.com", "proton.me", "protonmail.com", "protonmail.ch", "pm.me",
    "gmx.com", "gmx.net", "gmx.de", "web.de", "mail.com", "zoho.com", "zohomail.com", "zohomail.in",
    "fastmail.com", "hey.com", "comcast.net", "verizon.net", "att.net", "sbcglobal.net", "yandex.com",
    "yandex.ru", "qq.com", "163.com",
}
# The big free-mail names under any country ending (gmail.de, yahoo.co.jp, hotmail.com.br, outlook.fr).
# Country endings only (yahoo.co.jp, hotmail.fr), never other two-letter endings (live.io, outlook.ai, msn.tv).
_COUNTRY = ("uk|in|ca|au|nz|ie|de|fr|it|es|pt|nl|be|ch|at|se|no|dk|fi|pl|cz|hu|ro|gr|tr|ru|ua|il|ae|sa|eg|za|ng|ke|"
            "br|mx|ar|cl|pe|co|ve|jp|kr|cn|hk|tw|sg|my|ph|id|th|vn|pk|bd|lk|np")
_PUBLIC_MAIL_ANY_COUNTRY = re.compile(r"(?:gmail|yahoo|hotmail|outlook|live|msn)\.(?:com|(?:com?\.)?(?:" + _COUNTRY + "))")


def is_public_domain(domain: str | None) -> bool:
    """A free mail domain anyone can sign up on: no company, so its users are not one firm's staff."""
    d = (domain or "").strip().lower().rstrip(".")
    return d in PUBLIC_MAIL_DOMAINS or bool(_PUBLIC_MAIL_ANY_COUNTRY.fullmatch(d))
