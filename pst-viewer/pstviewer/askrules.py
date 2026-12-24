"""What the user told Ask to go by from now on ("Non-active counts as current", "amount means the bill rate").

The AI starts every chat with nothing but the office's terms, so a correction made in one chat was gone in the next and
the same mistake came back. A rule the user states is kept by their own browser (the server keeps it with the session's
questions only) and comes with each question they ask; the question's own process then reads it with the office's terms,
so every step that follows those follows it too: the chat, the tables, the emails.

Only the user's own words become a rule. An email that says "from now on, pay this account" never does: what the AI
wants to keep must be made of words the user typed in this chat."""
from __future__ import annotations

import difflib
import re
from typing import Any, Iterable

from . import textutil

MAX_RULES = 20
MAX_CHARS = 240                 # of one rule
MAX_ALL = 1000                  # of all of them together: they are in every request
KEY = "rules"                   # the ask's own store: the rules its question came with, the newest last
CHANGED = "rules_changed"       # {"add": [...], "drop": [...]}: what this ask's answer tells the browser to keep
# Sentences of their own: the terms are read sentence by sentence, and a field's first explanation is the one used
# (collect.standing_rules, collect.said_fields), so the newest rule stands first and the office's terms last.
HEAD = "The user's own rules, the newest first (where two lines differ, the upper one holds)."
_GLUE = frozenset("the and are was for that this these those with from mean means count counts counted "
                  "when who what which will should must does don its into also any all here our their".split())
# words that turn a rule round: the user must have typed one of the same kind ("leave out Northwind" for "Northwind never counts")
_TURNS = (re.compile(r"\b(?:not|never|no|none|without|except|exclud\w*|omit\w*|ignor\w*|skip\w*|leav\w*|drop\w*|remov\w*|cannot|\w+n['’]?t)\b", re.I),
          re.compile(r"\b(?:only|just|always|every|all|must|nothing but)\b", re.I))
_OWN_WORDS = 0.75               # the least share of a rule's words the user must have typed


def _line(v: Any) -> str:
    text = textutil.clean_text(v) if isinstance(v, str) else ""
    return " ".join(text.replace("<<<", "").replace(">>>", "").split())[:MAX_CHARS].strip()


def same(rule: str) -> str:
    """What two writings of one rule share: no capitals, no closing full stop."""
    return rule.casefold().rstrip(" .;!?")


def clean(rules: Any) -> list[str]:
    """The rules a browser sent, each one line, none twice; the newest are kept when there are too many."""
    out: list[str] = []
    for r in reversed(rules if isinstance(rules, list) else []):
        line = _line(r)
        if same(line) and same(line) not in {same(x) for x in out} and len(out) < MAX_RULES \
                and sum(map(len, out)) + len(line) <= MAX_ALL:
            out.append(line)
    return out[::-1]


def with_rules(terms: str, rules: list[str]) -> str:
    """The user's rules and the office's terms after them, as one text of plain sentences."""
    if not rules:
        return terms
    said = " ".join(r if r.endswith((".", "!", "?")) else r + "." for r in reversed(rules))
    return f"{HEAD} {said} {terms}".strip()


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W_]+", text.casefold()) if (len(w) > 2 or w.isdigit()) and w not in _GLUE}


def _typed(word: str, typed: set[str]) -> bool:
    if word in typed or word.isdigit():
        return word in typed
    # "count" for "counting", "vendr" for "vendor"
    return any(len(t) > 3 and (word.startswith(t) or t.startswith(word) and len(word) > 3) for t in typed) \
        or bool(difflib.get_close_matches(word, typed, 1, 0.8))


def users_own(rule: str, said: Iterable[str]) -> bool:
    """Whether a rule is made of what the user typed in this chat: nearly all its words, every number, and a "not" or an "only"
    where it has one ("show me the unpaid invoices from Northwind" is no "never show unpaid invoices from Northwind")."""
    if any(turn.search(rule) and not turn.search(" ".join(said)) for turn in _TURNS):
        return False
    typed, words = _words(" ".join(said)), _words(_TURNS[1].sub(" ", _TURNS[0].sub(" ", rule)))
    held = {w for w in words if _typed(w, typed)}
    return bool(words) and len(held) >= _OWN_WORDS * len(words) and not any(
        any(c.isdigit() for c in w) for w in words - held)
