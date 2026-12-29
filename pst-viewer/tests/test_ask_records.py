"""Whether an answer's value belongs to the person, the matter and the time it says (pstviewer/claims.py), the emails searches showed and nobody opened,
and what is said under an answer that rests on searches. Made-up mailboxes, a scripted AI, no cost."""
from __future__ import annotations

import time

import pytest

import fake_ai
from collect_mailbox import Mailbox
from pstviewer import askagent, askexport, askjob, claims, config
from pstviewer.askstore import AskStore
from test_table_checks import Script, _ask, paid  # noqa: F401

RHEA, DANA = ("Rhea Castellan", "rhea@northwind.test"), ("Dana Whitfield", "dana@fabrikam.test")


def doubts(answer, *emails):
    return claims.doubts(answer, [(k + 1, f"2025-0{k + 1}-05", t) for k, t in enumerate(emails)], askagent._common, askagent._date_hits)


RATES = "Hi all,\nPriya Nair stays at $88 an hour. Kenji Sato goes to $102 an hour from May.\nThanks"
BOTH = "Bill rate: $96\nPay rate: $61\nStart date: 14 April 2025\nEnd date: 30 September 2025"
SPLIT = "Omar Haddad worked 120 hours in June and 144 in July."
OPEN = "Fabrikam will pay the $4,300 next week, once the board has met."
SIGNED = "Contoso signed the lease on 3 March 2025. They moved in on 17 March 2025."
REFUSED = "The client did not approve the overtime of Lena Moreau."
BILL = "For Bluepeak: billed $3,400 in all. Received so far $1,900. Open $1,500."
SHEETS = "We posted 80 cards. Of these, 65 were birthday cards and 15 were invitations."
PAID = "Bluepeak paid Contoso $2,150 for the desks."

WRONG = [("Kenji Sato is at $88 an hour.", RATES, "whose", "$102"), ("Priya Nair's rate is $102 an hour.", RATES, "whose", "$88"),
         ("The bill rate is $61.", BOTH, "what", "$96"), ("The end date is 14 April 2025.", BOTH, "what", "30 September 2025"),
         ("Omar Haddad worked 144 hours in June.", SPLIT, "when", "120"), ("Contoso moved in on 3 March 2025.", SIGNED, "what", "17 March 2025"),
         ("Fabrikam paid the $4,300.", OPEN, "to come", ""), ("The client approved the overtime of Lena Moreau.", REFUSED, "not", ""),
         ("Contoso paid Bluepeak $2,150 for the desks.", PAID, "turned", ""),
         ("Bluepeak still owes $3,400.", BILL, "part", ""), ("We posted 80 birthday cards.", SHEETS, "part", "")]
RIGHT = [("Priya Nair stays at $88 an hour, and Kenji Sato moves to $102.", RATES), ("Kenji gets $102 from May.", RATES), ("$96 is billed, $61 is paid.", BOTH),
         ("He starts on 14 April 2025 and ends on 30 September 2025.", BOTH), ("In June it was 120 hours, in July 144.", SPLIT), ("264 hours in June and July together.", SPLIT),
         ("Fabrikam has promised the $4,300 for next week.", OPEN), ("Fabrikam has not paid the $4,300 yet.", OPEN), ("The lease was signed on 3 March 2025.", SIGNED),
         ("The client refused the overtime of Lena Moreau.", REFUSED), ("Lena Moreau's overtime was not approved.", REFUSED), ("Contoso was paid $2,150 by Bluepeak.", PAID),
         ("Bluepeak paid $2,150.", PAID), ("Bluepeak still owes $1,500.", BILL), ("Bluepeak was billed $3,400.", BILL), ("Of the $3,400 Bluepeak still owes $1,500.", BILL),
         ("We posted 80 cards.", SHEETS), ("65 birthday cards went out.", SHEETS)]


@pytest.mark.parametrize("answer, email, why, right", WRONG)
def test_a_value_of_something_else_is_seen(answer, email, why, right):
    d = doubts(answer, email)
    assert [(x.why, x.right) for x in d] == [(why, right)] and d[0].where == 1 and all(q in email for q in d[0].quote.split(" / "))


@pytest.mark.parametrize("answer, email", RIGHT)
def test_what_the_email_says_in_other_words_is_left_alone(answer, email):
    assert doubts(answer, email) == []


def test_where_another_email_says_it_as_the_answer_does_nothing_is_doubted():
    assert doubts("Kenji Sato is at $88 an hour.", RATES, "Kenji Sato now has the same $88 an hour.") == []
    assert doubts("Fabrikam paid the $4,300.", OPEN, "Fabrikam paid the $4,300 this morning.") == []
    assert doubts("The bill rate is $99.", BOTH) == []                         # stands nowhere: the check of numbers says so


@pytest.mark.parametrize("text", ["", "|" * 5000, "a " * 40_000, "$" * 9000, "1,2;3 and " * 6000, "Rhea paid Dana " * 4000])
def test_odd_text_is_read_quickly(text):
    import time
    t0 = time.time()
    doubts(text[:6000], text)
    assert time.time() - t0 < 3


@pytest.fixture()
def root(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Rates", RATES.replace("\n", " "), sender=RHEA, to=[DANA], date="2025-05-03T10:00:00Z")
    for n, who in enumerate(("Bluepeak", "Contoso", "Northwind", "Orchard")):
        mb.mail(f"Crates {n}", f"The crates of {who} came broken.", sender=(f"Clerk of {who}", f"clerk@{who.lower()}.test"), to=[DANA], date=f"2025-06-0{1 + n}T10:00:00Z")
    return mb.build()


def _told(req):
    return req.user + "".join(str(t.get("content") or "") for t in req.turns or ())


ASK, SEARCH, READ = "what does kenji cost us per hour?", {"step": "search", "query": "Kenji"}, {"step": "read", "ids": [1]}
BAD, GOOD = {"content": "Kenji Sato is at $88 an hour [#1]."}, {"content": "Kenji Sato is at $102 an hour [#1]."}


@pytest.mark.agent
def test_it_is_sent_back_once_with_the_emails_own_words(root, paid):  # noqa: F811
    ai = Script(SEARCH, READ, BAD, GOOD)
    _, a = _ask(root, ASK, ai)
    told = _told(ai.requests[-1])
    assert "$102" in a["text"] and not ai.replies and "belongs to somebody else" in told and "Kenji Sato goes to $102 an hour from May" in told
    assert not (a.get("checks") or {}).get("notes")
    ai = Script(SEARCH, READ, GOOD)
    _ask(root, ASK, ai)
    assert len(ai.requests) == 3                        # a right one costs nothing more


@pytest.mark.agent
def test_an_answer_that_keeps_it_says_what_the_email_says_everywhere(root, paid, monkeypatch):  # noqa: F811
    where, a = _ask(root, ASK, Script(SEARCH, READ, BAD, BAD))
    note, = a["checks"]["notes"]
    assert "$88" in a["text"] and "“Kenji Sato goes to $102 an hour from May.”" in note and "“Rates” of 2025-05-03" in note     # the AI's words stay as written
    with AskStore(where) as st:
        doc = askexport.document(st, st.get("version") or 1)
        assert any("goes to $102" in str(b) for b in doc.blocks), doc.blocks       # a file is passed on without the chat
        assert "goes to $102" in askjob._earlier_words(st)[0] if hasattr(askjob, "_earlier_words") else True
    monkeypatch.setattr(config, "ASK_RECORDS", False)
    ai = Script(SEARCH, READ, BAD)
    assert not (_ask(root, ASK, ai)[1].get("checks") or {}).get("notes") and not ai.replies


LIST = "which firms got broken crates?"
FIRST = {"content": "- Bluepeak [#2]\n- Contoso [#3]"}


@pytest.mark.agent
def test_what_a_search_showed_is_opened_before_a_list_stands(root, paid, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ASK_REST", 16)
    ai = Script({"step": "search", "query": "crates"}, {"step": "read", "ids": [2, 3]}, FIRST, {"content": "- Bluepeak [#2]\n- Contoso [#3]\n- Northwind [#4]\n- Orchard [#5]"})
    _, a = _ask(root, LIST, ai)
    told = _told(ai.requests[-1])
    assert "Orchard" in a["text"] and "The crates of Orchard came broken" in told and "which your searches showed" in told and not ai.replies
    ai = Script({"step": "search", "query": "crates"}, {"step": "read", "ids": [2]}, {"content": "Bluepeak did [#2]."})
    _ask(root, "did bluepeak get broken crates?", ai)
    assert len(ai.requests) == 3                        # one thing: no further step


class Sorter(Script):
    """Answers the one small request that asks whether every one of something is needed."""
    def __init__(self, kind, *replies):
        super().__init__(*replies)
        self.kind, self.asked = kind, 0

    def chat(self, req):
        if req.schema_name == "every":
            self.asked += 1
            return fake_ai.chat_result({"kind": self.kind, "what": "a firm that got broken crates" if self.kind == "every" else "", "fields": ["firm"] if self.kind == "every" else []}, req)
        return super().chat(req)


@pytest.mark.agent
def test_a_list_from_searches_says_so_under_it_and_in_its_files(root, paid, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "ASK_SAY_SEARCHED", True)
    ai = Sorter("every", {"step": "search", "query": "crates"}, {"step": "read", "ids": [2, 3]}, FIRST)
    where, a = _ask(root, LIST, ai)
    note, = a["checks"]["notes"]
    assert ai.asked == 1 and "2 of the 5 emails were opened" in note and "some may be missing" in note
    with AskStore(where) as st:
        assert any("2 of the 5 emails were opened" in str(b) for b in askexport.document(st, st.get("version") or 1).blocks)
    ai = Sorter("one", SEARCH, READ, GOOD)
    assert not (_ask(root, ASK, ai)[1].get("checks") or {}).get("notes") and ai.asked == 1


# ---------------------------------------------------------------------------- how the sources stand in the answer (29 December)
@pytest.mark.parametrize("written, shown", [
    ("They pay after 45 days [[#6]].", "They pay after 45 days [1]."),
    ("40 days on average [[#6] [#7] [#8]]", "40 days on average [1][2][3]"),
    ("Ten emails [#6, [#7][#8], #9] name it.", "Ten emails [1][2][3][4] name it."),
    ("The rent is 3,880 [#6][[#6]].", "The rent is 3,880 [1]."),
    ("The rent is 3,880 [#6] and the fee 40 [#6].", "The rent is 3,880 [1] and the fee 40 [1]."),
])
def test_sources_in_brackets_of_their_own_are_plain_source_numbers(written, shown):
    """Two of 180 saved answers showed "[[1] [2] [3]]" and "[#204, [2][3], #78]"."""
    assert askagent._number_cites(askagent._open_nested(written), {6, 7, 8, 9})[0] == shown


@pytest.mark.parametrize("text", ["[[table:paid]]", "[see [#4]]", "[[#4](https://x.test)]", "[[#4], 2024]", "[a [b] c]"])
def test_other_brackets_stay_as_written(text):
    assert askagent._open_nested(text) == text


def test_many_brackets_are_read_at_once():
    began = time.monotonic()
    for t in ("[" * 20_000, "[a" * 20_000, "[[#1]" * 8_000, "[[#1] " * 8_000 + "x"):
        askagent._open_nested(t)
    assert time.monotonic() - began < 1
