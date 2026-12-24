"""An email too long for one step comes in parts: each says how much is left, and asking again gives the next, never "its text is
above" about words never shown. Made-up mailbox, scripted AI, no cost."""
from __future__ import annotations

import re
from datetime import date

import pytest

from pstviewer import askagent, indexdb

from collect_mailbox import Mailbox
from fake_ai import ScriptedProvider, chat_result

RHEA, OMAR = ("Rhea Castellan", "rhea@northwind.test"), ("Omar Haddad", "omar@bluepeak.test")
LONG = "\n".join(f"Line {n}: crate {n * 7} went to bay {n % 9}." for n in range(1, 901)) + "\nThe agreed price is 4,410 a crate."
OLDER = "\n".join(f"> Older line {n}: pallet {n * 3} was counted." for n in range(1, 400)) + "\n> The first price was 3,905 a crate."


@pytest.fixture
def conn(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Crates", LONG, sender=RHEA, date="2026-01-15T10:00:00Z")
    mb.mail("Pallets", "Agreed, thank you.\n\nOn Mon, Jan 12, 2026 at 9:00 AM Rhea Castellan <rhea@northwind.test> wrote:\n" + OLDER, sender=OMAR, date="2026-01-16T10:00:00Z")
    mb.mail("Short", "The bay is closed on Friday.", sender=OMAR, date="2026-01-17T10:00:00Z")
    return indexdb.open_mail(mb.build())


def _run(conn, steps, *, stored=None, paid=True):
    box = askagent.Mailbox(conn, askagent.sizes(True, 250_000, 8_000) if paid else askagent.sizes(False, 8_000, 8_000))
    said, stored = "What do the emails about crates say?", stored if stored is not None else []
    prov = ScriptedProvider([chat_result(s) for s in [*steps, *[{"step": "answer", "answer": "They say how the crates went [#1]."}] * 3]])
    askagent.run(prov.chat, box, question=said, steps=stored, head_text=askagent.head(said, date(2026, 8, 1), "", {}), save=lambda s: None,
                 label=lambda s: None, checkpoint=lambda: None)
    return box, [s for s in stored if s["action"]["tool"] == "read"]


FIND = {"step": "list_emails", "query": ""}


def test_a_long_email_is_read_to_its_end(conn):
    box, reads = _run(conn, [FIND, *[{"step": "read", "ids": [1]}] * 9])
    said = [s["result"] for s in reads if not s.get("note")]
    assert "4,410 a crate" not in said[0] and re.search(r"\[… [\d,]+ more characters: read #1 again for them\]", said[0])
    assert "goes on, from character" in said[1] and "4,410 a crate" in said[-1] and "more characters" not in said[-1]
    lines = [int(n) for text in said for n in re.findall(r"^Line (\d+): crate \d+ went to bay \d\.$", text, re.M)]
    assert len(lines) == len(set(lines)) >= 900 - len(said)       # one line may be cut at each end of a part
    assert reads[-1].get("repeat") and box.rest[1] == 0           # whole now: only then is it "above"


def test_older_text_that_was_cut_says_so_and_can_be_read(conn):
    _, reads = _run(conn, [FIND, *[{"step": "read", "ids": [2]}] * 6])
    said = [s["result"] for s in reads if not s.get("note")]
    assert "more characters of the older text it quotes: read #2 again" in said[0] and "3,905" not in said[0] and any("3,905" in s for s in said[1:])


def test_a_short_one_is_read_once(conn):
    _, reads = _run(conn, [FIND, {"step": "read", "ids": [3]}, {"step": "read", "ids": [3]}])
    assert "more characters" not in reads[0]["result"] and reads[1].get("repeat")


def test_a_question_taken_up_again_goes_on_from_there(conn):
    stored: list = []
    _run(conn, [FIND, {"step": "read", "ids": [1]}], stored=stored)
    shown = [s for s in stored if s["action"]["tool"] == "read"][0]
    assert shown["rest"]["1"] > 0
    _, reads = _run(conn, [{"step": "read", "ids": [1]}], stored=__import__("json").loads(__import__("json").dumps(stored)))
    first = int(re.search(r"Line (\d+)", reads[-1]["result"].split("goes on, from character")[1]).group(1))
    last = int(re.findall(r"^Line (\d+):", shown["result"], re.M)[-1])
    assert first in (last, last + 1)


def test_on_a_small_plan_too(conn):
    _, reads = _run(conn, [FIND, {"step": "read", "ids": [1]}, {"step": "read", "ids": [1]}], paid=False)
    assert "more characters: read #1 again" in reads[0]["result"] and "goes on, from character" in reads[1]["result"]
