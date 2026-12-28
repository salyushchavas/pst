"""Before an answer stands: what the same people wrote later is opened, once.
Made-up mailbox, a scripted AI, no cost."""
from __future__ import annotations

import pytest

from collect_mailbox import Mailbox
from pstviewer import askagent, indexdb
from test_table_checks import Script, _ask, paid  # noqa: F401

pytestmark = pytest.mark.agent

RHEA, DANA, OMAR, KENJI = (("Rhea Castellan", "rhea@northwind.test"), ("Dana Whitfield", "dana@fabrikam.test"), ("Omar Haddad", "omar@contoso.test"),
                           ("Kenji Sato", "kenji@bluepeak.test"))


@pytest.fixture()
def root(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Our hundredth birthday", "The gala dinner is on 20 June 2025.", sender=RHEA, to=[DANA], date="2025-04-11T10:00:00Z")
    mb.mail("Chairs", "We bring the chairs for the gala.", sender=OMAR, to=[DANA], date="2025-05-02T10:00:00Z")
    mb.mail("The roof", "The gala has to wait: it is on 26 September 2025.", sender=RHEA, to=[DANA], date="2025-08-27T10:00:00Z")
    mb.mail("Before all that", "Is a gala something for us?", sender=RHEA, to=[DANA], date="2025-01-05T10:00:00Z")
    for n, who in enumerate((OMAR, KENJI, RHEA)):
        mb.mail(f"Badge {n}", f"I hand in my badge on Friday, number {n}.", sender=who, to=[DANA], date=f"2025-03-0{1 + n}T10:00:00Z")
    return mb.build()


def _id(root, subject):
    conn = indexdb.open_mail(root)
    try:
        return conn.execute("SELECT id FROM items WHERE subject = ?", (subject,)).fetchone()[0]
    finally:
        conn.close()


def _later(root, *cited, opened=(), shown=None, said="when is the gala?"):
    conn = indexdb.open_mail(root)
    box = askagent.Mailbox(conn, askagent.sizes(True, 250_000, 8_000))
    box.said = said
    box.ids = set(shown or (r[0] for r in conn.execute("SELECT id FROM items")))
    box.texts += opened
    got = askagent._came_later(box, "It is on 20 June. " + " ".join(f"[#{i}]" for i in cited))
    conn.close()
    return got


# ------------------------------------------------------------------------------------------------ what was written later
def test_what_the_same_person_wrote_later_is_named(root):
    first, roof = _id(root, "Our hundredth birthday"), _id(root, "The roof")
    assert _later(root, first) == [roof]                         # not Omar's, not Rhea's earlier ones
    assert _later(root, roof) == [] and _later(root) == []       # nothing later; nothing cited
    assert _later(root, first, opened=[roof]) == []              # the AI read it: its own judgement
    assert _later(root, first, shown=[first]) == []              # never seen: no new search is made of it


def test_five_at_most_those_nearest_to_the_question(tmp_path):
    mb = Mailbox(tmp_path / "many")
    mb.mail("Offer", "The gala is on 20 June 2025.", sender=RHEA, to=[DANA], date="2025-01-01T10:00:00Z")
    mb.mail("Changed", "The gala moves to 26 September 2025.", sender=RHEA, to=[DANA], date="2025-02-01T10:00:00Z")
    for n in range(12):
        mb.mail(f"Lunch {n}", f"Soup number {n}.", sender=RHEA, to=[DANA], date=f"2025-03-{1 + n:02d}T10:00:00Z")
    root = mb.build()
    got = _later(root, _id(root, "Offer"))
    assert len(got) == askagent.MOST_LATER and got[0] == _id(root, "Changed")


def test_the_app_opens_it_and_the_answer_is_put_right(root, paid):  # noqa: F811
    first, roof = _id(root, "Our hundredth birthday"), _id(root, "The roof")
    prov = Script({"step": "search", "query": "gala"}, {"step": "read", "ids": [first]}, {"content": f"On 20 June 2025 [#{first}]."},
                  {"content": f"On 26 September 2025 [#{roof}]."})
    _, a = _ask(root, "when is the gala?", prov)
    last = prov.requests[-1]
    told = last.user + "".join(str(t.get("content") or "") for t in last.turns or ())
    assert "26 September 2025" in a["text"] and f"leaves out #{roof}, written later by the same people" in told and "it is on 26 September 2025" in told
    # offered to send the answer again as it is, the AI copied the wrong one without a thought: it is told to work it out again
    assert "Work the answer out again" in told and "as it is" not in told.split("written later by the same people")[1].split("Steps left")[0]
    assert not prov.replies


def test_it_is_asked_once_and_an_answer_sent_again_stands(root, paid):  # noqa: F811
    first = _id(root, "Our hundredth birthday")
    same = {"content": f"It was first planned for 20 June 2025 [#{first}]."}
    prov = Script({"step": "search", "query": "gala"}, {"step": "read", "ids": [first]}, same, same)
    _, a = _ask(root, "when was the gala first planned for?", prov)
    assert "first planned for 20 June 2025" in a["text"] and not prov.replies
