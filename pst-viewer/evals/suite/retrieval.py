"""What the first search of a question puts before the AI, with the other wordings (PSTV_ASK_OTHER_WORDS) and without. No AI, free, about 20 seconds.

    cd pst-viewer; PYTHONPATH=.:tests .venv/bin/python evals/suite/retrieval.py dev|heldout

Counted: the emails a turn needs (its "mails") that stand in the RESULT. This is no accuracy: an answer can be wrong with every email in
front of it, and right after a second search. The searches (searches_words_*.json) were written once from the questions alone by a small
model that stands in for the real one and saw neither the mailboxes nor the truth. Of the held-out half only sums are printed: keep it so."""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from run import world  # noqa: E402

from pstviewer import askagent, config  # noqa: E402

WORK = HERE.parents[1] / "build" / "evalsuite"


def emails_of(conn: sqlite3.Connection, mails: list) -> set[int]:
    """The ids of [[when, subject], ...]; when is a day or a day and a time."""
    out = set()
    for when, subject in mails:
        got = [r[0] for size in (16, 10) for r in conn.execute(
            "SELECT id FROM items WHERE subject = ? AND replace(substr(date, 1, ?), 'T', ' ') = ? ORDER BY id", (subject, size, when[:size]))]
        if not got:
            raise SystemExit("a needed email is not in its mailbox: run check_tasks.py")
        out.add(got[0])
    return out


def shown(conn: sqlite3.Connection, q: str, search: dict, on: bool) -> str:
    config.ASK_OTHER_WORDS = on
    box = askagent.Mailbox(conn, askagent.sizes(True, 7_500, 1_500))
    box.said = q
    return box.run(askagent._normal({"step": "search", **(search if on else {"query": search["query"]})}))


def main() -> int:
    which = sys.argv[1] if len(sys.argv) > 1 else "dev"
    searches = json.loads((HERE / f"searches_words_{which}.json").read_text())
    sums: dict[str, Counter] = defaultdict(Counter)
    conns: dict[str, sqlite3.Connection] = {}
    was = config.ASK_OTHER_WORDS
    try:
        for t in (t for s in "ab" for t in json.loads((HERE / f"tasks_words_{s}_{which}.json").read_text())):
            for k, turn in enumerate(t["turns"]):
                search = searches.get(f"{t['id']}.{k}")
                if not turn.get("mails") or not search:
                    continue
                if t["world"] not in conns:
                    root = world(t["world"], WORK)
                    c = conns[t["world"]] = sqlite3.connect(f"file:{root / 'mail.db'}?mode=ro", uri=True)
                    c.row_factory = sqlite3.Row
                    c.execute("ATTACH DATABASE ? AS ix", (f"file:{root / 'index' / 'index.db'}?mode=ro",))
                need = emails_of(conns[t["world"]], turn["mails"])
                for on in (False, True):
                    text = shown(conns[t["world"]], turn["q"], search, on)
                    have = need & {int(n) for n in re.findall(r"#(\d+)", text)}
                    for g in ("all", t["needs"]):
                        sums[g].update({"turns": not on, "need": 0 if on else len(need), f"shown {on}": len(have), f"whole {on}": have == need, f"chars {on}": len(text)})
    finally:
        config.ASK_OTHER_WORDS = was
    print(f"{which}: kind, turns, emails needed | shown without -> with | turns with every email without -> with | characters a search without -> with")
    for g, c in sums.items():
        print(f"{g:8} {c['turns']:3} {c['need']:4} | {c['shown False']:3} -> {c['shown True']:3} | {c['whole False']:3} -> {c['whole True']:3} | "
              f"{c['chars False'] // c['turns']:6,} -> {c['chars True'] // c['turns']:6,}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
