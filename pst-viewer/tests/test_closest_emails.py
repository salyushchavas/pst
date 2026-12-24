"""Finding the right email: when no email matches a search whole, the AI is shown the closest ones and what each lacks
(closest.py); a plural finds what its singular finds, everywhere the app counts; and the quick HTML reader gives the
same text as the standard one. Made-up mailbox, no AI."""
from __future__ import annotations

import random
from html.parser import HTMLParser

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import askagent, closest, export, htmlsafe, indexdb, search, units

pytestmark = pytest.mark.agent

RAVI, PRIYA = ("Ravi Kumar", "ravi@northwind.test"), ("Priya Nair", "priya@bluepeak.test")
WILLIAM = ("William Haddad", "william@contoso.test")


@pytest.fixture(scope="module")
def ids(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("near") / "mb")
    out = {
        "fwd": mb.mail("FW: Harbour lease", "See below.\n\nFrom: Kenji Sato\nThe harbour lease renewal costs 4,200 a month.",
                       sender=PRIYA),
        "pay": mb.mail("Late payment", "We received your payment for the kiosk today.", sender=RAVI),
        "file": mb.mail("Figures", "Attached.", sender=RAVI,
                        files=[("greenhouse.xlsx", "xlsx", xlsx(sheet("Plan", [["Item", "Cost"], ["Greenhouse", "900"]])))]),
        "resume": mb.mail("My resume", "Here is my resume for the pilot job.", sender=RAVI),
        "resumes": mb.mail("Two resumes", "Both resumes are attached.", sender=PRIYA),
        "will": mb.mail("Hello", "Regards, William", sender=WILLIAM),
        "wills": mb.mail("Williams account", "The Williams account is closed.", sender=PRIYA),
    }
    for n in range(6):
        out[f"t{n}"] = mb.mail("RE: Orchard fence", f"The orchard fence quote, take {n}.", thread="orchard",
                               date=f"2024-04-0{n + 1}T10:00:00Z", sender=RAVI)
    out["alone"] = mb.mail("Orchard fence paint", "The orchard fence needs paint.", sender=PRIYA)
    return mb.build(), out


@pytest.fixture()
def box(ids):
    conn = indexdb.open_mail(ids[0])
    yield askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    conn.close()


def _near(text: str) -> str:
    assert "Closest emails" in text, text
    return text[text.index("Closest emails"):]


# ------------------------------------------------------------------------------------------------ the closest emails
def test_a_persons_words_in_an_email_somebody_else_sent_are_shown_and_never_counted(box, ids):
    got = box.search('from:"Kenji Sato" harbour lease')
    assert got.startswith("0 emails match") and f"#{ids[1]['fwd']}" in _near(got)
    assert "never count them" in " ".join(box.app)
    assert ids[1]["fwd"] in box.ids                 # shown, so it may be read and cited


def test_a_misspelling_another_form_and_a_word_only_in_a_file_find_their_email(box, ids):
    n = ids[1]
    assert f"#{n['pay']}" in _near(box.search("recieved paymant kiosk"))
    assert f"#{n['pay']}" in _near(box.search("paying kiosk"))
    got = _near(box.search("greenhouse figures lighthouse"))
    assert f"#{n['file']}" in got and "lacks lighthouse" in got


def test_what_an_email_lacks_is_said_and_a_filter_can_be_what_it_lacks(box, ids):
    got = _near(box.search("harbour lease after:2030/01/01"))
    row = next(x for x in got.splitlines() if f"#{ids[1]['fwd']}" in x)
    assert "lacks after:" in row
    # a plural is the same word as its singular here too: nothing differs in it
    got = _near(box.search("resumes pilot lighthouse"))
    assert f"#{ids[1]['resume']}" in got and "resumes:" not in got
    # what the user leaves out stays out of the closest emails too
    assert f"#{ids[1]['fwd']}" not in box.search("harbour lease lighthouse -renewal")


def test_one_conversation_takes_at_most_three_rows(box, ids):
    got, n = _near(box.search("orchard fence lighthouse")), ids[1]
    assert sum(f"#{n[f't{k}']} " in got or f"#{n[f't{k}']}\n" in got or f"#{n[f't{k}']}|" in got
               for k in range(6)) <= closest.PER_THREAD
    assert f"#{n['alone']}" in got


def test_what_the_ai_typed_is_no_evidence_when_a_row_says_it_lacks_it(box, ids):
    """"lacks after:2030-01-01" is the AI's own date: an answer may not give it as one an email holds."""
    got = box.search('harbour lease after:2030-01-01 "7,777"')
    assert "differs: lacks after:2030-01-01" in got and "7,777" in got
    check = askagent.Check()
    check.add(got, query='harbour lease after:2030-01-01 "7,777"')
    assert (2030, 1, 1) not in check.dates and 7777 not in check.numbers and 7777 not in check.money
    assert "4,200" in got and 4200 in check.numbers         # what the email itself says still is


def test_beside_a_match_a_filter_holds_and_a_list_shows_nothing_near(box, ids):
    n = ids[1]
    got = box.search("fence paint after:2024/04/04")
    assert "Closest emails" not in got or not any(f"#{n[f't{k}']} " in _near(got) for k in range(3))
    for more in ({"order": "newest"}, {"brief": True}):
        assert "Closest emails" not in box.search("fence paint", **more)
    assert f"#{n['t0']} " in _near(box.search("fence paint"))
    assert "Closest emails" not in box.search("from:william")       # who only: the matches are all of it


def test_a_small_result_shows_what_is_near_it_and_a_large_one_or_nothing_alike_does_not(box, ids):
    got = box.search("harbour lease renewal")
    assert got.startswith("1 email matches") or got.startswith("1 emails match")
    assert "Closest emails" not in box.search("orchard fence")
    box.app.clear()
    got = box.search("zeppelin")
    assert "Closest emails" not in got and "written nowhere: zeppelin" in " ".join(box.app)


# ------------------------------------------------------------------------------------------------ plural and singular
def _found(conn, text: str) -> set[int]:
    got = search.list_items(conn, {"q": text})
    assert got["total"] == len(got["items"]) == len(export._item_ids(conn, {"q": text}, has_index=True))
    return {r["id"] for r in got["items"]}


def test_a_plural_finds_its_singular_in_the_list_the_count_and_the_ai(box, ids):
    n = ids[1]
    both = {n["resume"], n["resumes"]}
    assert _found(box.conn, "resumes") == both == _found(box.conn, "resume")
    assert box.search("resumes").startswith("2 emails match") and "2" in box.count("resumes", "month")
    # the word as typed comes first, and quotes keep a search to exactly what is in them
    first = next(x for x in box.search("resumes").splitlines() if x.startswith("#") or x.startswith("- #"))
    assert f"#{n['resumes']}" in first or f"#{n['resume']}" in first
    assert _found(box.conn, '"resumes"') == {n["resumes"]}


def test_a_family_name_is_no_plural_of_a_first_name(box, ids):
    assert _found(box.conn, "Williams") == {ids[1]["wills"]}


def test_which_words_have_a_singular(box):
    one = lambda w: search.singular(box.conn, w, has_index=box.has_ix)          # noqa: E731
    assert one("invoices") == ["invoice"] and one("companies")[0] == "company" and "box" in one("boxes")
    assert one("status") == one("business") == one("analysis") == one("gas") == one("news") == []


# ------------------------------------------------------------------------------------------------ the HTML readers
_ODD = ["<p>a &amp; b</p>", "<P CLASS=x>c<br/>d", "<!-- x > y -->", "<!-->z-->", "<![if !mso]>q<![endif]>", "<!DOCTYPE html>",
        "<a href='u?a=1&amp;b=2'>k</a>", '<a href="x" title="a>b">m</a>', "<style>p{a:b}</style>", "<script>if(a<b){}</script>",
        "<title>T &lt; U</title>", "<textarea><b>v</b></textarea>", "a < b", "x <3 y", "&nbsp;&copy;&#8217;&bogus;", "</p >",
        "<td>1<td>2</tr>", "<o:p></o:p>", "<img src=a.png alt='p'>", "<", "</", "<style>p{", "<!", "<p a=1 a=2>", "&am"]


class _All:
    """What a parser says, in order."""
    ATTRS = ("a", "img", "p", "td")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.said = []

    def handle_starttag(self, tag, attrs):
        self.said.append(("<", tag, attrs if tag in self.ATTRS else None))

    def handle_endtag(self, tag):
        self.said.append((">", tag))

    def handle_data(self, data):
        if self.said and self.said[-1][0] == "t":
            data = self.said.pop()[1] + data
        self.said.append(("t", data))


class _Quick(_All, htmlsafe.QuickParser):
    pass


class _Standard(_All, HTMLParser):
    pass


def test_the_quick_reader_reads_as_the_standard_one_does():
    pick = random.Random(7)
    pages = _ODD + ["".join(pick.choices(_ODD, k=pick.randint(2, 9))) for _ in range(3000)]
    for page in pages:
        said = []
        for kind in (_Quick, _Standard):
            p = kind()
            p.feed(page)
            p.close()
            said.append(p.said)
        assert said[0] == said[1], page


def test_a_long_email_is_read_as_far_as_the_word_looked_for():
    html = "<table>" + "<tr><td>Filler</td><td>line</td></tr>" * 5000 + "<tr><td>Craft</td><td>the zeppelin</td></tr>" + \
        "<tr><td>Tail</td><td>end</td></tr>" * 9000 + "</table>"
    row = {"body_kind": "html", "raw_html": None, "body_html": html, "body_text": "", "body_full": ""}
    text, holds = units.email_start(row, "zeppelin")
    assert holds and "the zeppelin" in text and 0 < text.count("Tail") < 9000
    assert units.email_start(row, "lighthouse")[1] is False
    assert units.email_start({**row, "body_html": "<p>short</p>"}, "short") == ("", True)
