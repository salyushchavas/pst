"""A month among a search's words: "project confirmation september 2026" looked for the word September, and an email sent in September seldom writes it.
The emails sent in that month with the other words are shown too (askagent._sent_in_month). Made-up mailbox, no AI."""
import pytest

from collect_mailbox import Mailbox as Box
from pstviewer import askagent, indexdb, store
from pstviewer.askagent import _month_said

pytestmark = pytest.mark.agent


@pytest.fixture()
def box(tmp_path):
    mb = Box(tmp_path / "s")
    for n, who in enumerate(("Priya Nair", "Omar Haddad", "Kenji Sato")):
        mb.mail(f"Project confirmation: {who}", f"Project confirmation for {who} with Contoso.", date=f"2025-09-{10 + n}T10:00:00Z")
    mb.mail("Project confirmation: Ravi Kumar", "Project confirmation for Ravi Kumar.", date="2025-08-05T10:00:00Z")
    mb.mail("Project confirmation: Arjun Mehta", "Project confirmation for Arjun Mehta.", date="2024-09-05T10:00:00Z")
    for n in range(4):
        mb.mail(f"Holiday list {n}", "The project confirmation form of September 2025 has a new layout.", date=f"2025-11-{10 + n}T10:00:00Z")
    root = mb.build()
    conn = store.connect(root / "mail.db", readonly=True)
    indexdb.attach(conn, root)
    yield askagent.Mailbox(conn, askagent.sizes(True, 120000, 8000))
    conn.close()


NAMES = ("Priya Nair", "Omar Haddad", "Kenji Sato")


def test_a_search_with_a_month_shows_what_was_sent_in_it(box):
    got = box.search("project confirmation september 2025")
    assert got.startswith("4 emails match") and "Sent in September 2025 and holding the other words" in got and "3 emails" in got
    assert all(f'"Project confirmation: {w}"' in got for w in NAMES) and "Arjun Mehta" not in got.split("Sent in")[1].split("Emails with")[0]
    assert any("project confirmation after:2025-09-01 before:2025-10-01" in x for x in box.app)


def test_two_months_and_a_month_without_a_year(box):
    got = box.search("project confirmation august september 2025")
    assert "Sent in August to September 2025" in got and "Ravi Kumar" in got and all(w in got for w in NAMES)
    assert "Sent in September 2025" in box.search("project confirmation September")          # the last September of the mailbox


def test_a_count_says_it_too_and_nothing_is_said_where_dates_are_given(box):
    got = box.count("project confirmation september 2025", None)
    assert got.startswith("Total: 4 emails") and "Sent in September 2025" in got and "3 emails" in got
    for q in ("project confirmation after:2025-09-01 before:2025-10-01", "project confirmation", '"september 2025" confirmation', "confirmation march 2025"):
        box.app.clear()
        assert "Sent in " not in box.search(q) and not any("WRITE that month" in x for x in box.app), q


def test_nothing_is_repeated_that_the_page_shows(box):
    got = box.search("Priya project confirmation september 2025")
    assert got.count('Project confirmation: Priya Nair"') == 1


@pytest.mark.parametrize("query,said", [
    ("invoice sep 2026", ("invoice", 2026, 9, 9)), ("bill 2026 march", ("bill", 2026, 3, 3)), ("hours July Samuel", ("hours Samuel", None, 7, 7)),
    ("invoice june to august 2026", ("invoice", 2026, 6, 8)), ("jan feb mar 2026 invoice", ("invoice", 2026, 1, 3)), ("May bill", ("bill", None, 5, 5)),
    ("subject:invoice december 2026", ("subject:invoice", 2026, 12, 12)),
    ("17 May fair", None), ("may start date", None), ("march OR april bill", None), ("september", None), ("september 2026", None), ("sep bill", None),
    ("june august bill", None), ("-september bill", None), ("bill september after:2026-01-01", None), ("august june bill 2026", None)])
def test_which_words_are_a_month(query, said):
    assert _month_said(query) == said
