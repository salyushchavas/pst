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


def topics(subject: str, body: str) -> list[str]:
    """Suggested topics: a subject hit, or at least two different body hits."""
    found = []
    body = body[:4000]
    for topic, pat in _TOPIC_PATTERNS.items():
        if subject and pat.search(subject):
            found.append(topic)
            continue
        hits = {m.group(1).lower() for m in pat.finditer(body)}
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
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "hotmail.com",
    "outlook.com", "live.com", "msn.com", "aol.com", "icloud.com", "me.com", "mac.com",
    "rediffmail.com", "proton.me", "protonmail.com", "gmx.com", "gmx.de", "mail.com", "zoho.com",
    "yandex.com", "yandex.ru", "qq.com", "163.com",
}
