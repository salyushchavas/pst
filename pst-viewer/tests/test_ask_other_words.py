"""One matter told in other words, by a number or by a family name: what a search shows beside its matches. Made-up mailbox, no AI, no cost."""
from __future__ import annotations

import re

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import askagent, closest, config, indexdb

pytestmark = pytest.mark.agent

DANA, OMAR, LENA = ("Dana Whitfield", "dana@fabrikam.test"), ("Omar Haddad", "omar@contoso.test"), ("Lena Moreau", "lena@northwind.test")
HEAD = "Said in other words"
PASSPORT = "K8305561"


@pytest.fixture(scope="module")
def conn(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("other") / "mb")
    jobs = xlsx(sheet("Jobs", [["Job", "What", "City"], ["J-2506", "Lighthouse stairs", "Leeds"], ["J-2507", "Harbour kiosk", "York"]]))
    mb.mail("Job list", "The list of our jobs.", sender=DANA, to=[OMAR], date="2024-01-05T10:00:00Z", files=[("Jobs.xlsx", "xlsx", jobs)])
    mb.mail("J-2506", "Signed off this morning, they are happy with it.", sender=OMAR, to=[DANA], date="2024-03-05T10:00:00Z", thread="stairs")
    mb.mail("RE: J-2506", "They took it back, two steps are loose.", sender=DANA, to=[OMAR], date="2024-03-09T10:00:00Z", thread="stairs")
    mb.mail("Hello from Kenji", "Kenji Sato joins the call. Regards, Kenji Sato", sender=("Kenji Sato", "kenji@contoso.test"), to=[DANA], date="2024-01-08T10:00:00Z")
    mb.mail("Friday", "Mr Sato has turned the offer down.", sender=OMAR, to=[DANA], date="2024-02-20T10:00:00Z")
    mb.mail("Good news", "Bluepeak awarded us the contract for the warehouse.", sender=LENA, to=[DANA], date="2024-02-02T10:00:00Z")
    for n in range(2):          # one notice, sent twice
        mb.mail("Work order", "Bluepeak: the work order for the warehouse is signed.", sender=LENA, to=[DANA], date=f"2024-02-0{4 + n}T10:00:00Z")
    mb.mail("Old award", "The warehouse contract was awarded to somebody else that year.", sender=LENA, to=[DANA], date="2021-02-02T10:00:00Z")
    mb.mail("Visa papers", f"Priya Nair needs a visa. Passport number: {PASSPORT}.", sender=OMAR, to=[DANA], date="2024-04-02T10:00:00Z")
    mb.mail("Scan", f"Passport {PASSPORT}, page two.", sender=OMAR, to=[DANA], date="2024-04-03T10:00:00Z")
    for n in range(12):
        mb.mail(f"Ferry timetable {n}: " + "summer season, both piers, with the changes asked for by the harbour office and the two schools " * 2, f"Crossing {n}. " + f"The ferry crossing number {n} leaves the pier in the morning when the wind allows it. " * 6,
                sender=LENA, to=[OMAR], date=f"2023-05-{1 + n:02d}T09:00:00Z")
    for n in range(40):
        mb.mail(f"Canteen menu {n}", f"Soup number {n} and bread, tables by the window.", sender=LENA, to=[OMAR], date=f"2023-{1 + n // 28:02d}-{1 + n % 28:02d}T09:00:00Z")
    c = indexdb.open_mail(mb.build())
    yield c
    c.close()


def _box(conn, said, paid=True):
    box = askagent.Mailbox(conn, askagent.sizes(paid, 250_000 if paid else 8_000, 8_000 if paid else 1_000))
    box.said = said
    return box


def _run(box, **step):
    return box.run(askagent._normal(step))


def _other(out: str) -> str:
    return out.partition(HEAD)[2]


def _id(conn, subject, like="%"):
    return conn.execute("SELECT id FROM items WHERE subject = ? AND body_text LIKE ? ORDER BY id", (subject, like)).fetchone()[0]


def test_the_other_wordings_bring_what_the_query_does_not_hold(conn):
    out = _run(_box(conn, "who got a project?"), step="search", query="project confirmed", also=["awarded the contract", "work order signed"])
    assert f"#{_id(conn, 'Good news')} " in _other(out) and f"#{_id(conn, 'Work order')} " in _other(out)


def test_they_are_never_counted_as_matches(conn):
    box = _box(conn, "who got a project?")
    out, plain = _run(box, step="search", query="work order", also=["awarded the contract"]), _run(_box(conn, ""), step="search", query="work order")
    assert out.partition(HEAD)[0].split("\n")[0] == plain.partition(HEAD)[0].split("\n")[0] and "2 emails" in plain.split("\n")[0]
    assert f"#{_id(conn, 'Good news')} " in _other(out) and "never count the rest" in " ".join(box.app)
    assert HEAD not in _run(_box(conn, "how many projects?"), step="count", query="warehouse")


def test_the_days_of_the_search_hold_for_its_other_wordings(conn):
    old = f"#{_id(conn, 'Old award')} "
    box = _box(conn, "")
    assert old not in _run(box, step="search", query="project after:2024-01-01", also=["awarded the contract"])
    assert old in _run(_box(conn, ""), step="search", query="project", also=["awarded the contract"])


def test_one_notice_sent_twice_takes_one_place(conn):
    other = _other(_run(_box(conn, ""), step="search", query="project", also=["work order warehouse"]))
    assert other.count("Subject: Work order") == 1


def test_a_thing_is_found_by_the_number_its_row_gives(conn):
    """No email about the stairs says "lighthouse": the list says that it is J-2506, and the emails say only that."""
    other = _other(_run(_box(conn, "are the lighthouse stairs finished?"), step="search", query="lighthouse finished"))
    assert f"#{_id(conn, 'RE: J-2506')} " in other and re.search(r"\[names J-2506: a row of @\d+ with \w+\]", other)


def test_a_person_is_found_by_the_family_name_alone(conn):
    other = _other(_run(_box(conn, "did Kenji take the job?"), step="search", query="kenji job"))
    assert f"#{_id(conn, 'Friday')} " in other


def test_an_identity_number_is_no_name_of_a_thing(conn):
    out = _run(_box(conn, "what is on the scan?"), step="search", query="zebra", also=["scan page two"])
    assert "Subject: Scan" in _other(out) and PASSPORT not in out and "[names" not in out
    assert not _box(conn, "")._linked("scan page two", [_id(conn, "Scan")], set())


def test_the_users_own_words_are_looked_for_once_a_question(conn):
    box = _box(conn, "was the warehouse contract awarded to us?")
    assert "the user's own words" in _run(box, step="search", query="zebra")
    assert HEAD not in _run(box, step="search", query="soup")
    box.ids.clear()             # nor because all of them were shown before
    assert HEAD not in _run(box, step="search", query="soup")


def test_a_message_that_names_nobody_is_looked_for_with_what_the_chat_is_about(conn):
    alone, talk = (_box(conn, "and was it signed?") for _ in range(2))
    talk.about = ["Bluepeak"]
    lists = [_other(_run(b, step="search", query="zebra")) for b in (alone, talk)]
    assert f"#{_id(conn, 'Good news')} " not in lists[0] and f"#{_id(conn, 'Good news')} " in lists[1]


def test_it_can_be_switched_off_and_a_free_plan_is_as_it_was(conn, monkeypatch):
    step = {"step": "search", "query": "project", "also": ["awarded the contract"]}
    assert HEAD not in _run(_box(conn, "who got a project?", paid=False), **step)
    monkeypatch.setattr(config, "ASK_OTHER_WORDS", False)
    assert HEAD not in _run(_box(conn, "who got a project?"), **step)


def test_the_list_stays_short(conn):
    box = _box(conn, "does the ferry leave the pier in the morning when the wind is strong?")
    other = _other(_run(box, step="search", query="zebra", also=["ferry crossing morning", "ferry timetable", "pier wind"]))
    assert other.count("Subject: Ferry") >= 8 and len(other) <= askagent.OTHER_ROOM


@pytest.mark.parametrize("given,kept", [(None, []), ("awarded", ["awarded"]), (["Awarded", "awarded", 7, "", "project"], ["Awarded", "awarded"]), (list("abcdefgh"), list("abcde"))])
def test_what_the_ai_may_write_as_other_wordings(given, kept):
    assert askagent._wordings(given, "project") == kept


def test_a_sentence_is_looked_for_by_its_telling_words(conn):
    words = closest.Words(conn, True)
    said = lambda text: [p.said for p in closest.sentence_parts(text, words)]           # noqa: E731
    assert said("is the contract of the warehouse on the list?") == ["contract", "warehouse", "list"]
    assert "IT".lower() in [s.lower() for s in said("did IT sign the contract?")] and said("did it sign?") == ["sign"]


def test_switched_off_the_ai_is_not_asked_for_other_wordings(monkeypatch):
    size = askagent.sizes(True, 250_000, 8_000)
    asked = lambda: [f["function"]["name"] for f in askagent.functions(size) if "also" in f["function"]["parameters"]["properties"]]      # noqa: E731
    assert asked() == ["search", "list_emails"]
    monkeypatch.setattr(config, "ASK_OTHER_WORDS", False)
    assert asked() == []
