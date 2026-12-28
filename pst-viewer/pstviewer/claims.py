"""Whether the value an answer gives belongs to the person, the matter and the time the answer says it does.

An email that says "75 for Morgan, 95 for Riley" holds both numbers, so an answer that gives Morgan 95 passes every check that only asks whether
a number was read. Here each value of an email keeps the words of its own part of the sentence: whose it is, what it is, for when. An answer's
sentence is doubted only when both sides are there: its value stands in the emails it names, everywhere with a word that contradicts the sentence,
and another value of the same kind stands there with everything the sentence says. Then the email's own words are shown. One side alone proves nothing
(people say a thing in other words), and nothing is said. Two more doubts need no value: the email says "not" where the answer says yes, or that
something will be done where the answer says it was; and who did it to whom, the two names turned round.

No list of any trade's words: only small words, "not", "will" and the forms of a verb, as English has them."""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Iterable

from . import closest

MOST_CHARS = 60_000         # of one email's text
MOST_DOUBTS = 3
_CITE = re.compile(r"\[\s*[#@][^\]\n]*\]")
_SENTENCE = re.compile(r"(?<=[.!?])[\"”')\]]*\s+(?=[\"“'(\[*]*[A-Z0-9$€£₹])|\n+")
_SHORT = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|No|Inc|Ltd|Co|Corp|vs|approx|e\.g|i\.e|a\.m|p\.m|[A-Z])\.$")
# where one part of a sentence ends and the next begins: only between two values of one kind
_JOINT = re.compile(r"\s*(?:[;:()]|,(?!\d{3}\b)|\s[-–—]\s|\b(?:and|but|while|whereas|then|or|plus|instead\s+of|not)\b)\s*", re.I)
_MONEY = re.compile(r"(?<![\w.,])(?P<cur>[$€£₹]|(?:USD|EUR|GBP|INR|CAD|AUD)\s?)\s?(?P<n>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?P<k>\s?[kK]\b)?(?!\w)|"
                    r"(?<![\w.,$€£₹])(?P<m>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?(?P<after>USD|EUR|GBP|INR|CAD|AUD|dollars?|euros?|pounds?|rupees)\b")
_SHARE = re.compile(r"(?<![\w.,])(\d+(?:\.\d+)?)\s?(?:%|per\s?cent\b|percent\b)")
_COUNT = re.compile(r"(?<![\w.,$€£₹#@/:-])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?![\w%/:]|[.,-]\d)")
_MONTH = {m: k // 2 + 1 for k, m in enumerate("january jan february feb march mar april apr may may june jun july jul august aug september sep october oct november nov december dec".split())}
_WORD = re.compile(r"[^\W\d_][^\W_]*(?:['’-][^\W\d_]+)*", re.U)
_NOT = frozenset("not no never without cannot neither nor nobody none nothing unable refused rejected declined".split())
_WILL = frozenset("will would shall should could may might to if unless until plan planned expect expected promise promised hope hoped intend".split())
_BE = frozenset("is was were are been be has have had did does do gets got get".split())
_ONES = {"$": "usd", "€": "eur", "£": "gbp", "₹": "inr", "dollar": "usd", "dollars": "usd", "euro": "eur", "euros": "eur", "pound": "gbp", "pounds": "gbp", "rupees": "inr"}


@dataclass(frozen=True)
class Said:
    """One value with the words of its own part of the sentence."""
    kind: str
    value: object
    written: str
    names: frozenset            # of its own part
    near: frozenset             # names of the sentence and of the one before, when its own part has none ("Her pay rate is …")
    words: frozenset
    when: frozenset             # months and years its part names, for a value that is no date
    sentence: str
    where: int = 0
    day: str = ""


@dataclass
class Doubt:
    claim: str                  # the answer's sentence
    value: str                  # its value as written
    where: int                  # the email that says otherwise
    quote: str
    why: str
    right: str = ""             # the value the email gives for what the sentence says


@lru_cache(maxsize=20_000)
def stem(w: str) -> str:
    """One form of a word for its others: paid, pays, payment -> pay; approved, approval -> approv."""
    w = w.replace("’", "'").removesuffix("'s")
    w = closest._IRREGULAR.get(w, w)
    for end in ("ments", "ment", "ations", "ation", "ings", "ing", "als", "al", "ied", "ies", "ers", "ed", "es", "s", "e", "y"):
        if w.endswith(end) and len(w) - len(end) >= 3:
            w = w[:-len(end)]
            break
    return w[:-1] if len(w) > 3 and w[-1] == w[-2] else w


def sentences(text: str) -> list[str]:
    out: list[str] = []
    for s in _SENTENCE.split(text or ""):
        s = " ".join((s or "").split())
        if not s:
            continue
        if out and _SHORT.search(out[-1]):
            out[-1] += " " + s
        else:
            out.append(s)
    return out


def _values(text: str, dates: Callable[[str], list]) -> list[tuple[int, int, str, object]]:
    """(from, to, kind, value) of every value written."""
    out: list[tuple[int, int, str, object]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y, _k, _v in out)
    for a, b, _written, options in dates(text):
        if free(a, b):
            out.append((a, b, "date", frozenset(d[1:] for d in options)))
    for m in _MONEY.finditer(text):
        if free(m.start(), m.end()):
            cur = (m["cur"] or m["after"] or "").strip().casefold()
            v = float((m["n"] or m["m"]).replace(",", "")) * (1000 if m["k"] else 1)
            out.append((m.start(), m.end(), "money:" + _ONES.get(cur, cur), v))
    for m in _SHARE.finditer(text):
        if free(m.start(), m.end()):
            out.append((m.start(), m.end(), "share", float(m[1])))
    for m in _COUNT.finditer(text):
        v = float(m[1].replace(",", ""))
        if free(m.start(), m.end()) and not ("," not in m[1] and 1900 <= v <= 2100):
            out.append((m.start(), m.end(), "count", v))
    return sorted(out)


def _parts(text: str, spots: list[tuple[int, int, str, object]]) -> list[tuple[int, int]]:
    """The stretch of the sentence each value stands in: cut at the last joint between it and its neighbour of the same kind."""
    out = []
    for k, (a, b, kind, _v) in enumerate(spots):
        left, right = 0, len(text)
        before = [s for s in spots[:k] if s[2] == kind]
        after = [s for s in spots[k + 1:] if s[2] == kind]
        if before:
            cuts = list(_JOINT.finditer(text, before[-1][1], a))
            left = cuts[-1].start() if cuts else before[-1][1]
        if after:
            cuts = list(_JOINT.finditer(text, b, after[0][0]))
            right = cuts[-1].start() if cuts else after[0][0]
        out.append((left, right))
    return out


def _split(text: str, common: Callable[[str], bool]) -> tuple[frozenset, frozenset, frozenset]:
    """(names, other words, months) of a stretch of text."""
    names, words, when = set(), set(), set()
    for m in _WORD.finditer(text):
        w = m[0].replace("’", "'").removesuffix("'s").removesuffix("'")
        low = w.casefold()
        if low in _MONTH and (w[0].isupper() or low not in ("may", "mar", "march")):
            when.add(_MONTH[low])
        elif low in closest._SMALL or low in closest._GRAMMAR or low in _BE or low in _WILL or low in _NOT or len(low) < 3:
            continue
        elif w[0].isupper() and not common(low) and not (w.isupper() and len(w) < 3):
            names.add(low)
        else:
            words.add(stem(low))
    when |= {int(y) for y in re.findall(r"(?<![\w$€£₹.,/-])(?:19|20)\d\d(?![\w/-]|[.,]\d)", text)}
    return frozenset(names), frozenset(words), frozenset(when)


def said_in(text: str, dates: Callable[[str], list], common: Callable[[str], bool], where: int = 0, day: str = "") -> list[Said]:
    """Every value of a text, each with the words of its own part."""
    out, before = [], frozenset()
    for s in sentences(text[:MOST_CHARS]):
        if len(s) > 1200:           # a table or a list run into one line: whose a value is cannot be told
            continue
        spots = _values(s, dates)
        whole = _split(s, common)[0]
        for (a, b, kind, value), (left, right) in zip(spots, _parts(s, spots)):
            names, words, when = _split(s[left:a] + " " + s[b:right], common)
            out.append(Said(kind, value, s[a:b], names, names or whole or before, words, when if kind != "date" else frozenset(), s, where, day))
        before = whole or before
    return out


def _same(kind: str, a, b) -> bool:
    return bool(a & b) if kind == "date" else a == b


def _kinds(a: str, b: str) -> bool:
    """A price written without its currency is still that price ("they agreed to 90"), a date is only a date."""
    return a == b or {a.split(":")[0], b.split(":")[0]} == {"money", "count"}


def _against(claim: Said, own: Said, better: Said) -> str:
    """What in the words of a value contradicts the sentence, where another value has it as the sentence says: "" for nothing."""
    if claim.names and own.names and not claim.names & own.names and claim.names & better.near:
        return "whose"
    if claim.when and own.when and not claim.when & own.when and claim.when & better.when:
        return "when"
    lacks = claim.words - own.words
    if lacks and lacks <= better.words and own.words - claim.words - better.words:
        return "what"
    return ""


def _holds(claim: Said, other: Said, why: str) -> bool:
    """Whether another value has what the sentence says of its own: every word of it, or, where the value is somebody else's, all its names in its own part
    and a word of it ("hour")."""
    if len(claim.names) + len(claim.words) + len(claim.when) < 2 or not claim.words & other.words or claim.when and not claim.when & other.when:
        return False
    return claim.names <= other.names if why == "whose" else claim.names <= (other.names | other.near) and claim.words <= other.words


def value_doubts(answer: list[Said], read: list[Said]) -> list[Doubt]:
    out: list[Doubt] = []
    for c in answer:
        same = [r for r in read if _kinds(c.kind, r.kind) and _same(c.kind.split(":")[0], c.value, r.value)] if c.kind != "date" else \
            [r for r in read if r.kind == "date" and c.value & r.value]
        if not same:
            continue                # stands nowhere: the check of numbers and dates says so
        rivals = [r for r in read if _kinds(c.kind, r.kind) and r not in same]
        newest = max(r.day for r in same)
        for r in sorted(rivals, key=lambda r: r.day, reverse=True):
            why = {_against(c, s, r) for s in same}
            if "" in why or r.day < newest or not all(_holds(c, r, w) for w in why):
                continue            # it stands somewhere as the answer says, or was said later than the other
            out.append(Doubt(c.sentence, c.written, r.where, r.sentence, "/".join(sorted(why)), r.written))
            break
    return out


def sum_doubts(answer: list[Said], read: list[Said]) -> list[Doubt]:
    """Where an answer gives the whole of something the email takes apart ("total 1,200, paid 900, outstanding 300") under a word that is not the whole's
    own: "owes 1,200". Only where the answer names neither part, and its value stands nowhere under a word it uses."""
    named = {c.value for c in answer if c.kind != "date"}
    out = []
    for c in answer:
        if c.kind in ("date", "share") or not c.words or not c.value:
            continue
        same = [r for r in read if _kinds(c.kind, r.kind) and r.value == c.value]
        for own in same:
            beside = [r for r in read if r.where == own.where and r.kind == own.kind and r.value and r.value != own.value]
            parts = next(((a, b) for k, a in enumerate(beside) for b in beside[k + 1:] if abs(a.value + b.value - c.value) < 0.005), None)
            if not parts or {p.value for p in parts} & named or not own.words or not all(p.words - own.words for p in parts):
                break
            if c.words & own.words and not any((c.words - own.words) & p.words for p in parts):
                break
        else:
            if same:
                quote = " / ".join(dict.fromkeys((same[-1].sentence, parts[0].sentence, parts[1].sentence)))
                out.append(Doubt(c.sentence, c.written, same[-1].where, quote, "part"))
    return out


def _verbs(tokens: list[tuple[str, bool]]) -> list[tuple[str, str]]:
    """(name, verb, name) wherever a name acts on another: "Bluebird paid Redleaf"."""
    out = []
    for k in range(1, len(tokens) - 1):
        (a, x), (v, y), (b, z) = tokens[k - 1], tokens[k], tokens[k + 1]
        if x and z and not y and a != b and (v.endswith("ed") or v in closest._IRREGULAR):
            out.append((a, stem(v), b))
    return out


def _tokens(text: str, common: Callable[[str], bool]) -> list[tuple[str, bool]]:
    out = []
    for m in _WORD.finditer(_CITE.sub(" ", text)):
        low = m[0].casefold()
        name = m[0][0].isupper() and not common(low) and low not in closest._SMALL and low not in closest._GRAMMAR and low not in _MONTH
        if name and out and out[-1][1] and text[:m.start()].endswith(" "):
            continue                # the second word of a name
        out.append((low, name))
    return out


def turned_round(answer: str, emails: Iterable[tuple[int, str, str]], common: Callable[[str], bool]) -> list[Doubt]:
    read: dict[tuple, tuple[int, str]] = {}
    for i, _day, text in emails:
        for s in sentences(text[:MOST_CHARS]):
            for t in _verbs(_tokens(s, common)):
                read.setdefault(t, (i, s))
    out = []
    for s in sentences(answer):
        for a, v, b in _verbs(_tokens(s, common)):
            if (b, v, a) in read and (a, v, b) not in read:
                i, quote = read[b, v, a]
                out.append(Doubt(s, v, i, quote, "turned"))
    return out


def _state(text: str, words: frozenset) -> str:
    """How a sentence says a thing: "not", "to come" or "done"; the small word must stand before a word the answer uses."""
    toks = [m[0].casefold().replace("’", "'") for m in _WORD.finditer(text)]
    for k, w in enumerate(toks):
        if stem(w) in words:
            for p in toks[max(0, k - 4):k]:
                if p in _NOT or p.endswith("n't"):
                    return "not"
    for k, w in enumerate(toks):
        if stem(w) in words and any(p in _WILL for p in toks[max(0, k - 2):k]) and not (w.endswith("ed") or w in closest._IRREGULAR):
            return "to come"
    return "done"


def state_doubts(answer: str, emails: Iterable[tuple[int, str, str]], common: Callable[[str], bool], dates: Callable[[str], list]) -> list[Doubt]:
    """Where the emails an answer names say of a thing only that it was not done, or that it will be, and the answer that it was."""
    read = []
    for i, day, text in emails:
        for s in sentences(text[:MOST_CHARS]):
            if len(s) <= 400:
                names, words, _when = _split(s, common)
                read.append((i, day, s, names, words, {(k.split(":")[0], v) for _a, _b, k, v in _values(s, dates) if k != "date"}))
    out = []
    for c in sentences(_CITE.sub(" ", answer)):
        names, words, _when = _split(c, common)
        acts = {stem(w) for m in _WORD.finditer(c) if (w := m[0].casefold()).endswith("ed") or w in closest._IRREGULAR} & words
        if not acts or len(c) > 400 or _state(c, acts) != "done" or "?" in c or re.search(r"(?i)\b(?:if|whether|not|no|never)\b|n't\b", c):
            continue
        amounts = {(k.split(":")[0], v) for _a, _b, k, v in _values(c, dates) if k != "date"}
        about = [r for r in read if acts <= r[4] and names <= r[3] and len(words & r[4]) + len(names) >= 2 and (not amounts or amounts & r[5])]
        if not about:
            continue
        states = {_state(r[2], acts) for r in about}
        if "done" in states:
            continue
        i, _day, quote = max(about, key=lambda r: r[1])[:3]
        out.append(Doubt(c, "", i, quote, "not" if "not" in states else "to come"))
    return out


def doubts(answer: str, emails: list[tuple[int, str, str]], common: Callable[[str], bool], dates: Callable[[str], list]) -> list[Doubt]:
    """What the emails an answer names say otherwise. emails: (id, day, text), of those the answer names."""
    text = re.sub(r"```.*?```", " ", _CITE.sub(" ", answer or ""), flags=re.S).replace("**", "")
    read = [s for i, day, t in emails for s in said_in(t, dates, common, i, day)]
    told = said_in(text, dates, common)
    found = [*value_doubts(told, read), *sum_doubts(told, read), *turned_round(text, emails, common), *state_doubts(text, emails, common, dates)]
    out: list[Doubt] = []
    for d in found:             # one that the answer names itself ("up from 70") is told apart there already
        if d.right and d.right.casefold() in d.claim.casefold():
            continue
        if all((d.claim, d.value) != (o.claim, o.value) for o in out):
            out.append(d)
    return out[:MOST_DOUBTS]


_LINE = re.compile(r"\s*(?:[-*•]|\d{1,3}[.)])\s|\s*\|(?!\s*:?-)")
_NUMBERS = re.compile(r"\d+")


def several(answer: str) -> bool:
    """Whether an answer puts several things together: two lines of a list or rows of a table that rest on emails of their own."""
    said = {tuple(_NUMBERS.findall(" ".join(_CITE.findall(line)))) for line in (answer or "").splitlines() if _LINE.match(line)}
    return len(said - {()}) >= 2


__all__ = ["Doubt", "Said", "doubts", "said_in", "sentences", "several", "stem"]
