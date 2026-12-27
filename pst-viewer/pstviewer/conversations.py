"""Which emails are one conversation, for any mailbox: decided by what an email itself says of the one it answers, never by its subject alone.

The evidence, strongest first:
1. The ids: In-Reply-To and References name the message ids of the emails before it. An email that answers another under a subject of its own and
   without "RE:" was started by pressing reply to reach somebody: a new conversation.
2. Outlook's conversation index (keys "c:…"), the same for every email of one conversation written in Outlook.
3. A reply whose ids are missing or lead nowhere (an export drops them, a phone writes none): the newest email before it with the same subject that
   its writer was sent and whose sender it goes to. Both must hold: that is what answering is. A forward: one its writer sent or was sent.
4. Emails with neither (no ids, no index): the same subject and people in common within CONV_DAYS, two of them for a subject that says nothing
   ("Resume"). One that starts afresh with no code or number in its subject joins only what came within FRESH_DAYS: "Timesheet" of every week is no
   conversation.
5. A reply that names nothing and shares nobody (someone the first email was passed to answers): the only conversation of its subject within
   FORWARD_DAYS. Where there are two, it stays apart.
Everything else stays apart. Nothing here knows a business or a mailbox: people are ids, subjects are compared as written."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from . import cues
from .textutil import norm, strip_subject_prefixes

CONV_DAYS = 45
FRESH_DAYS = 3
FORWARD_DAYS = 21               # a notice of every month under one subject is passed on every month
MAX_REFS = 60                   # the newest ids of a References header that are looked at
MAX_BACK = 400                  # emails of one subject looked back over for the one a reply answers
_ID = re.compile(r"<([^<>\s]{3,400})>")
_REFERENCES = re.compile(r"^references[ \t]*:(.*?)(?=^[^\s]|\Z)", re.I | re.M | re.S)
_REPLY = re.compile(r"^\s*(?:\[ext(?:ernal)?\]\s*)*(?:re|aw|sv|vs|antw|rif|res|ref)\s*(?:\[\d+\]|\(\d+\)|\d{1,2})?\s*[:\uff1a]", re.I)
_FORWARD = re.compile(r"^\s*(?:\[ext(?:ernal)?\]\s*)*(?:fw|fwd|wg|tr|enc)\s*(?:\[\d+\]|\(\d+\))?\s*[:\uff1a]", re.I)
_MORE_PREFIX = re.compile(r"^\s*re\d{1,2}\s*:\s*", re.I)


@dataclass(slots=True)
class Mail:
    """What is known of one email. people and to: whoever stands in From, To, Cc / in To, Cc, as any comparable ids."""
    id: int
    date: str
    day: int
    subject: str
    key: str = ""                                       # "c:" + the conversation index, "t:" + the subject, or ""
    message_id: str = ""
    in_reply_to: str = ""
    references: Sequence[str] = ()
    sender: object = None
    to: frozenset = frozenset()
    people: frozenset = frozenset()


def message_id(raw: str | None) -> str:
    """A message id as it is compared: no brackets, no spaces, no case."""
    raw = str(raw or "").strip()
    m = _ID.search(raw)
    return (m.group(1) if m else raw.strip("<> \t\r\n")).casefold()


def references(headers: str | None) -> tuple[str, ...]:
    """The ids of a References header, the newest first."""
    m = _REFERENCES.search(str(headers or ""))
    return tuple(x.casefold() for x in _ID.findall(m.group(1))[-MAX_REFS:][::-1]) if m else ()


def subject_of(subject: str) -> str:
    """The subject without RE:/FW: as it is compared ("RE: RE3: Rent" is "rent")."""
    s = strip_subject_prefixes(subject or "")
    while (cut := strip_subject_prefixes(_MORE_PREFIX.sub("", s))) != s:
        s = cut
    return norm(s)


class _Sets:
    def __init__(self, n: int):
        self.up = list(range(n))

    def find(self, k: int) -> int:
        while self.up[k] != k:
            self.up[k] = self.up[self.up[k]]
            k = self.up[k]
        return k

    def join(self, a: int, b: int) -> bool:
        a, b = self.find(a), self.find(b)
        if a == b:
            return False
        self.up[max(a, b)] = min(a, b)
        return True


def _answers(m: Mail, before: Mail) -> bool:
    """Whether m can be the answer to `before`: its writer was sent it, and it goes to who wrote it."""
    return m.sender is not None and before.sender is not None and m.sender != before.sender and m.sender in before.to and before.sender in m.to


def _goes_on(m: Mail, before: Mail) -> bool:
    """Whether m can pass `before` on, or add to it: its writer was sent it, or wrote it (two forwards of one writer are two things passed
    on: the payment notice of May and that of June)."""
    return m.sender is not None and (m.sender in before.to or m.sender == before.sender and not _FORWARD.match(before.subject or ""))


def group(mails: Iterable[Mail], common: Callable[[object], bool] = lambda p: False, colleague: Callable[[object], bool] = lambda p: False) -> tuple[dict[int, str], dict]:
    """({email: its conversation}, counts of what joined them). common: a person in nearly every email (the owner, an office's shared address), who
    ties nothing together; colleague: one of our own, who does not either under a subject that says nothing."""
    ms = sorted(mails, key=lambda m: (m.date, m.id))
    sets, said = _Sets(len(ms)), Counter()
    base = [subject_of(m.subject) for m in ms]
    is_reply = [bool(_REPLY.match(m.subject or "")) for m in ms]
    is_forward = [bool(_FORWARD.match(m.subject or "")) for m in ms]
    by_id: dict[str, int] = {}
    for k, m in enumerate(ms):
        if m.message_id:
            by_id.setdefault(m.message_id, k)
    # 1. ids
    linked = [False] * len(ms)
    for k, m in enumerate(ms):
        j = next((by_id[r] for r in ((m.in_reply_to,) if m.in_reply_to else ()) + tuple(m.references) if r in by_id and by_id[r] != k), None)
        if j is None:
            continue
        if base[k] and base[k] != base[j] and not is_reply[k] and not is_forward[k]:
            said["new_subject"] += 1
            continue
        linked[k] = True
        said["ids"] += sets.join(j, k)
    # 2. the conversation index
    first: dict[str, int] = {}
    for k, m in enumerate(ms):
        if m.key.startswith("c:"):
            said["index"] += sets.join(first.setdefault(m.key, k), k)
    seen_index = Counter(m.key for m in ms if m.key.startswith("c:"))
    # 3 and 4. the subject, with who wrote to whom
    by_subject: dict[str, list[int]] = defaultdict(list)
    for k in range(len(ms)):
        if base[k]:
            by_subject[base[k]].append(k)
    for subject, ks in by_subject.items():
        if len(ks) < 2:
            continue
        vague = cues.generic_subject(ms[ks[0]].subject)
        coded = any(ch.isdigit() for ch in subject)
        last: dict[object, int] = {}                    # person -> the newest email so far they stand in, of those without an index
        for n, k in enumerate(ks):
            m = ms[k]
            loose = not m.key.startswith("c:")
            if (is_reply[k] or is_forward[k]) and not linked[k] and (loose or seen_index[m.key] == 1 or first.get(m.key) == k):
                rule = _answers if is_reply[k] else _goes_on
                most = CONV_DAYS if is_reply[k] or coded else FORWARD_DAYS
                for j in reversed(ks[max(0, n - MAX_BACK):n]):
                    if m.day - ms[j].day > most:
                        break
                    if rule(m, ms[j]):
                        said["answers"] += sets.join(j, k)
                        break
            if not loose:
                continue
            who = {p for p in m.people if not common(p) and not (vague and colleague(p))}
            fresh = not (is_reply[k] or is_forward[k] or linked[k])
            days = CONV_DAYS if coded or is_reply[k] or linked[k] else FRESH_DAYS if fresh else FORWARD_DAYS
            shared = Counter(last[p] for p in who if p in last)
            for j, count in shared.items():
                if count >= (2 if vague else 1) and m.day - ms[j].day <= days:
                    said["people"] += sets.join(j, k)
            for p in who:
                last[p] = k
        # 5. a reply that nothing above ties to anyone ("RE: Kiosk lease" by somebody who was copied in): it answers some email of that subject, and
        # where there is one conversation of it only, that one. Two of them: which one is not known, and it stays apart
        if not vague:
            for n, k in enumerate(ks):
                if is_reply[k] and not linked[k] and not ms[k].key.startswith("c:") and all(sets.find(k) != sets.find(j) for j in ks[:n]):
                    near = {sets.find(j) for j in ks[:n] if ms[k].day - ms[j].day <= FORWARD_DAYS}
                    if len(near) == 1:
                        said["only_one"] += sets.join(near.pop(), k)
    # names: an index stays the name of its conversation, so what is stored of one reads as before
    named: dict[int, str] = {}
    numbers: Counter = Counter()
    for k, m in enumerate(ms):
        root = sets.find(k)
        if root not in named or (m.key.startswith("c:") and not named[root].startswith("c:")):
            if m.key.startswith("c:"):
                named[root] = m.key
            elif root not in named:
                if m.key:
                    numbers[m.key] += 1
                named[root] = f"{m.key}#{numbers[m.key]}" if m.key else f"i:{m.id}"
    said["conversations"] = len(named)
    return {m.id: named[sets.find(k)] for k, m in enumerate(ms)}, dict(said)


__all__ = ["CONV_DAYS", "FRESH_DAYS", "Mail", "group", "message_id", "references", "subject_of"]
