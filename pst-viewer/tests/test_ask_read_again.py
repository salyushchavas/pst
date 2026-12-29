"""A list from a small mailbox is read for on several paths while the AI writes its first answer (asklist.py): what the question means is fixed once, everybody
named gets a file of all their emails, others go by the kind of email, and the answer is written from what was found alone. Made-up mailbox, a scripted AI, no cost."""
from __future__ import annotations

import re
import threading

import pytest

import fake_ai
from pstviewer import asklist, config
from pstviewer.aitypes import BadOutput, QuotaExhausted, SpendLimit
from test_ask_whole import SEARCH, _told, root  # noqa: F401
from test_table_checks import _ask, paid  # noqa: F401

pytestmark = pytest.mark.agent
ASK = "list everybody who got a job"
BOTH = "list who got a job: who, start, joining day"            # one thing in two words of the user's own
ONE = {"content": "| Name | Start |\n|---|---|\n| Kenji Sato | 3 March 2025 [#1] |"}
MEANS = {"think": "t", "must": "The person began a job.", "details": [
    {"what": "who", "type": "own name", "is": "the name", "not": "", "same_as": ""}, {"what": "start", "type": "day", "is": "first day", "not": "day of the email", "same_as": ""},
    {"what": "joining day", "type": "day", "is": "first day", "not": "", "same_as": "Start"}]}
FILES = re.compile(r"(?s)=== FILE (\d+): (.*?) ===\n(.*?)\n=== END OF FILE")
NAMES = {1: ["Kenji Sato"], 2: ["Priya Nair"], 3: [], 4: ["Omar Haddad"]}


class AI:
    """Answers each kind of reader by what it is shown. no: whom neither of the two who judge counts; doubt: whom only the second one counts."""
    name = model = "scripted"

    def __init__(self, *steps, is_list="yes", more="yes", form="other", names=NAMES, no=(), doubt=(), settled="yes", written=None, fails=(), other=(), whose=None):
        self.replies, self.steps, self.seen, self.lock = list(steps), [], [], threading.Lock()
        self.is_list, self.names, self.no, self.doubt, self.settled, self.words, self.fails = is_list, names, no, doubt, settled, list(written or []), dict(fails)
        self.other, self.whose, self.more, self.form = other, whose or {}, more, form

    def of(self, kind):
        return [r for r in self.seen if r.schema_name == kind]

    def chat(self, req):
        if req.schema_name == "agent":
            self.steps.append(req)
            return fake_ai.chat_result(self.replies.pop(0), req)
        with self.lock:
            self.seen.append(req)
            if e := self.fails.get(req.schema_name):
                raise e
            return fake_ai.chat_result(getattr(self, f"_{req.schema_name}")(req), req)

    def _sort(self, req):
        return {"list": self.is_list, "each": "person", "form": self.form, "more": self.more}

    def _meaning(self, req):
        return MEANS

    def _names(self, req):
        return {"emails": [{"email": int(i), "names": [n for n in self.names[int(i)] if n not in self.other], "other": [n for n in self.names[int(i)] if n in self.other]} for i in re.findall(r"(?m)^#(\d+) \|", req.user) if int(i) in self.names]}

    def _proof(self, req):
        """A passage that stands there for whoever has one, and for everybody one that is made up."""
        out = {}
        for n, who, text in FILES.findall(req.user):
            i, subject = re.search(r"(?m)^#(\d+) \|.*Subject: (.*)$", text).groups()
            real = [] if "@" in who or who in self.no else [{"email": int(i), "words": subject}]
            out[f"file_{n}"] = {"passages": [*real, {"email": int(i), "words": "nobody ever wrote this"}], "furthest": f"{who} came so far"}
        return out

    def _verdict(self, req):
        return {f"file_{n}": {"story": f"{who} was there", "email": int(re.search(r"#(\d+), headed", text)[1]), "whose": self.whose.get(who, who),
                              "belongs": "no" if who in self.doubt and asklist.TESTS[0] in req.system else "yes"} for n, who, text in FILES.findall(req.user)}

    def _details(self, req):
        def one(what, value, i, per=""):
            return {"what": what, "value": value, "email": i, "per": per}

        # by detail and by email: each lacks something the other has
        has = [{"Priya Nair": [one("start", "14 April 2025", 1)], "Omar Haddad": [one("start", "June", 4)]}, {"Kenji Sato": [one("start", "3 May 2031", 1)], "Priya Nair": [one("Start", "14 April 2025", 2)]}][asklist.COLLECT[1] in req.system]
        return {"files": [{"file": int(n), "values": has.get(who, []), "note": "not paid" if who == "Omar Haddad" else "", "note_email": 4} for n, who in re.findall(r"=== FILE (\d+): (.*?) ===", req.user)]}

    def _cells(self, req):
        return {"cells": [{"cell": int(n), "pick": 0 if who == "Kenji Sato" else 1, "same": "no" if who == "Omar Haddad" else "yes", "label": "billed month" if who == "Omar Haddad" else "", "text": "04/14/2025" if who == "Priya Nair" else ""}
                          for n, who in re.findall(r"=== CELL (\d+): (.*?) \|", req.user)]}

    def _around(self, req):
        return {"before": "3 people got a job.", "after": "No email says when Kenji Sato started [#77]. Omar Haddad has not paid [#4]."}

    def _settled(self, req):
        return {"test": "it could not have been written", "email": 4, "words": "support for June", "whose": "", "belongs": self.settled}

    def _written(self, req):
        if self.words:
            return {"answer": self.words.pop(0)}
        found = req.user.split("BELONGS:")[1].split("CAME NEAR:")[0]
        return {"answer": "3 people got a job.\n\n| Name | Start |\n|---|---|\n" + "\n".join(f"| {w} | |" for w in re.findall(r"(?m)^- (.+?):", found))}


@pytest.fixture(autouse=True)
def readers(monkeypatch):
    monkeypatch.setattr(config, "ASK_READ_AGAIN", 10)


def test_whom_the_first_answer_lacks_is_in_the_answer(root, paid):  # noqa: F811
    ai = AI(SEARCH, ONE)
    _, a = _ask(root, ASK, ai)
    assert all(w in a["text"] for w in ("Kenji Sato", "Priya Nair", "Omar Haddad")) and len(ai.steps) == 2 and not ai.of("settled")
    assert len(ai.of("meaning")) == 3 and len({r.system for r in ai.of("meaning")}) == 3                    # each in a way of its own
    assert all(ASK not in r.user and ASK not in r.system for r in ai.of("names"))                           # who names is not told what for
    assert all("The person began a job." in r.user for r in ai.of("proof") + ai.of("verdict") + ai.of("details") + ai.of("written"))      # all judge by the same words
    assert "3 March 2025 [#1] |" not in "".join(r.user for r in ai.seen)                                    # nobody is shown the first answer


def test_what_the_program_sees_is_marked(root, paid):  # noqa: F811
    ai = AI(SEARCH, ONE)
    _ask(root, BOTH, ai)
    told = ai.of("written")[0].user
    assert "start: 04/14/2025 [#2]" in told and "also: not paid [#4]" in told and "nobody ever wrote" not in "".join(r.user for r in ai.seen)          # (the first reader said #1)
    assert "who: " not in told and told.count("joining day: the same as start") == 3
    assert "start: June (billed month) [#4]" in told and told.count("start: NO EMAIL GIVES IT") == 1                    # a day no email has was brought for the third
    assert len(ai.of("details")) == 2 and len({r.system for r in ai.of("details")}) == 2 and len(ai.of("cells")) == 2 and len({r.user for r in ai.of("cells")}) >= 1
    assert "1) 14 April 2025 | in #2: “" in ai.of("cells")[0].user and "Start date: 14 April 2025" in ai.of("cells")[0].user


def test_a_table_is_made_by_the_program(root, paid):  # noqa: F811
    ai = AI(SEARCH, more="no", form="table")
    _, a = _ask(root, BOTH, ai)
    lines = [re.sub(r" \[\d+\]", "", x) for x in a["text"].splitlines() if x.startswith("|")]
    assert lines[0] == "| Who | Start | Joining day |" and sorted(lines[2:]) == ["| Kenji Sato |  |  |", "| Omar Haddad | June (billed month) | June (billed month) |", "| Priya Nair | 04/14/2025 | 04/14/2025 |"]
    assert a["text"].startswith("3 people got a job.") and "#77" not in a["text"] and not ai.of("written") and a["text"].count("[") >= 3


def test_only_a_question_for_a_list_is_read_for(root, paid):  # noqa: F811
    ai = AI(SEARCH, {"content": "Kenji Sato starts on 3 March 2025 [#1]."}, is_list="no")
    _, a = _ask(root, "when does Kenji start?", ai)
    assert "3 March 2025" in a["text"] and {r.schema_name for r in ai.seen} <= {"sort", "check"}
    ai = AI({"content": "Hello!"})
    _ask(root, "hello", ai)
    assert not ai.seen


def test_where_the_two_paths_differ_two_more_settle_it(root, paid):  # noqa: F811
    ai = AI(SEARCH, ONE, doubt=("Omar Haddad",), settled="no")
    _, a = _ask(root, ASK, ai)
    assert len(ai.of("settled")) == 2 and len({r.system for r in ai.of("settled")}) == 2 and "Omar Haddad" in ai.of("settled")[0].user and "Omar Haddad" not in a["text"]
    ai = AI(SEARCH, ONE, doubt=("Omar Haddad",), settled="yes")
    _, a = _ask(root, ASK, ai)
    assert len(ai.of("settled")) == 2 and len({r.system for r in ai.of("settled")}) == 2 and "Omar Haddad" in a["text"]


def test_whom_only_the_first_answer_has_is_looked_at_again(root, paid):  # noqa: F811
    ai = AI(SEARCH, ONE, no=("Kenji Sato",), settled="yes")
    _, a = _ask(root, ASK, ai)
    assert len(ai.of("settled")) == 2 and len({r.system for r in ai.of("settled")}) == 2 and "Kenji Sato" in ai.of("settled")[0].user and "Kenji Sato" in a["text"]


def test_an_email_nobody_answered_for_is_asked_for_again(root, paid):  # noqa: F811
    ai = AI(SEARCH, ONE, names={1: ["Kenji Sato"], 2: ["Priya Nair"], 3: []})
    _ask(root, ASK, ai)
    names = ai.of("names")
    assert len(names) == 2 and "#4 |" in names[1].user and "#3 |" in names[1].user and "#1 |" not in names[1].user          # (nor is "it names nobody" taken at once)


def test_a_writer_who_leaves_somebody_out_writes_again_and_the_program_adds_who_is_still_missing(root, paid):  # noqa: F811
    short = "One person.\n\n| Name | Start |\n|---|---|\n| Kenji Sato | |"
    ai = AI(SEARCH, ONE, written=[short])
    _, a = _ask(root, ASK, ai)
    assert len(ai.of("written")) == 2 and "it left out Omar Haddad, Priya Nair" in ai.of("written")[1].user.replace("Priya Nair, Omar Haddad", "Omar Haddad, Priya Nair") and "Omar Haddad" in a["text"]
    ai = AI(SEARCH, ONE, written=[short, short])
    _, a = _ask(root, ASK, ai)
    assert "**Omar Haddad**" in a["text"] and "**Priya Nair**" in a["text"]


@pytest.mark.parametrize("kind, error", [("meaning", BadOutput("x")), ("proof", QuotaExhausted("x")), ("verdict", SpendLimit()), ("written", QuotaExhausted("x"))])
def test_when_the_readers_give_out_the_first_answer_stands_and_that_is_said(root, paid, kind, error):  # noqa: F811
    ai = AI(SEARCH, ONE, ONE, ONE, fails={kind: error})
    _, a = _ask(root, ASK, ai)
    assert "Kenji Sato" in a["text"] and any("could not be finished" in n for n in a["checks"]["notes"])


def test_after_a_calculation_the_ai_puts_it_together_itself(root, paid):  # noqa: F811
    ai = AI(SEARCH, {"step": "sql", "query": "SELECT COUNT(*) AS n FROM emails"}, ONE, {"content": "Kenji Sato [#1], Priya Nair [#2] and Omar Haddad [#4]."})
    _, a = _ask(root, ASK, ai)
    assert "BELONGS" in _told(ai.steps[-1]) and "Omar Haddad" in a["text"] and not ai.of("written")


def test_off_or_in_a_larger_mailbox_nobody_is_sent_out(root, paid, monkeypatch):  # noqa: F811
    for name, value in (("ASK_WHOLE", 0), ("ASK_READ_AGAIN", 0)):
        with monkeypatch.context() as mp:
            mp.setattr(config, name, value)
            ai = AI(SEARCH, ONE, ONE)
            _ask(root, ASK, ai)
            assert not [r for r in ai.seen if r.schema_name != "check" and r.schema_name != "every"]


# ------------------------------------------------------------------------------------------------ the program's own part
def _box(*emails, talks=None, domains=("northwind.test",)):
    return asklist.Whole({i: (f"#{i} | 1 May 2025 | From: {frm} | To: {to} | Subject: {subject}", text.split("\n"), "") for i, (frm, to, subject, text) in enumerate(emails, 1)},
                         talks or {}, ["Northwind Traders"], list(domains))


DESK = "Desk <desk@northwind.test>"


def test_the_program_gathers_every_email_of_a_person():
    box = _box((DESK, "rk77@mail.test", "Agreement Ravi Kumar", "Please sign."), ("Ravi K <rk77@mail.test>", DESK, "Re: Agreement", "Signed."), (DESK, "rk77@mail.test", "Invoice 9", "For June."),
               (DESK, "Boss <boss@northwind.test>", "Lunch", "Pizza?"), ("Boss <boss@northwind.test>", DESK, "Re: Lunch", "Yes"), (DESK, "lena@mail.test", "Hello", "Dear Lena Moreau"),
               talks={4: [4, 5], 5: [4, 5]})
    files = {f.who: f for f in asklist.files_of(box, [("Ravi Kumar", 1), ("Ravi", 2), ("Lena Moreau", 6), ("Ravi Kumar", 6)])}
    assert files["Ravi Kumar"].ids == [1, 2, 3]             # by the name, by the address alone, and not the one a reader gave without a word of his
    assert 6 not in files["Ravi Kumar"].ids and files["Lena Moreau"].ids == [6] and files["Lena Moreau"].addresses == {"lena@mail.test"}


def test_the_subjects_stand_once_for_each_kind():
    box = _box(*((DESK, "a@mail.test", f"Waiting for approval number {n}", "x") for n in range(5)), (DESK, "a@mail.test", "Invoice 77", "y"))
    assert box.subjects() == "- Waiting for approval number 0\n- Invoice 77"


def test_whoever_writes_from_outside_gets_a_file_though_nobody_named_them():
    reading = _read(_box((DESK, "ravi@mail.test", "a", "x"), ("Lena Moreau <lm@mail.test>", DESK, "b", "y"), (DESK, "Lena <lm@mail.test>", "c", "z"), ("Ravi Kumar <rk@other.test>", "Bank Desk <info@bank.test>", "d", "x")),
                    asklist.File("Ravi Kumar", [1], {"ravi@mail.test"}))
    reading.others = {"bankdesk"}
    assert [(f.who, f.ids, f.addresses) for f in reading._unnamed()] == [("Lena Moreau", [2, 3], {"lm@mail.test"})]


def test_a_part_holds_its_paragraphs_in_full():
    long = "Everybody who takes part has to confirm the address on file before the end of the month, or it is taken off."
    box = _box((DESK, "a@mail.test", "One", long), (DESK, "b@mail.test", "Two", long))
    assert "[the same paragraph as in #1]" in box.text([1, 2]) and long in box.text([2])


@pytest.mark.parametrize("words, there", [("$1,350 / month", True), ("Start ... month", True), ("350 month", True), ("1,35", False), ("", False), ("…", False), ("$1,350 a month", False)])
def test_copied_words_stand_there(words, there):
    assert asklist.stands_in(words, "Start: August. Fee $1,350/month.") is there


def _read(box, *files, wanted=()):
    """A reading that is over: its files as given."""
    reading = object.__new__(asklist.Reading)
    reading.box, reading.files, reading.wanted, reading.columns, reading.others, reading.again = box, list(files), {w: "other" for w in wanted}, ["Name", *wanted], set(), {}
    reading.words = set()
    reading.for_list, reading.form, reading.more = False, "other", False
    return reading


def _value(value, email, per=""):
    return {"what": "x", "value": value, "per": per, "email": email}


def test_only_values_that_hold_are_chosen_from():
    ravi, lena = asklist.File("Ravi Kumar", [1, 3], {"ravi@mail.test"}, {}, True), asklist.File("Lena Moreau", [2], {"lena@mail.test"}, {}, False)
    box = _box((DESK, "ravi@mail.test", "a", "x lena@mail.test Northwind Traders LLC Northwind-Traders"), (DESK, "lena@mail.test", "b", "y Bluepeak"), (DESK, "ravi@mail.test", "c", "Start: June 12, 2025. $1,350.00 per month"))
    reading = _read(box, ravi, lena)
    assert reading._candidates(ravi, [_value(v, 1) for v in ("lena@mail.test", "Northwind Traders LLC", "NORTHWIND-TRADERS", "Bluepeak", "", "-", "June 13, 2025")]) == []
    assert reading._candidates(ravi, [_value("June 12 2025", 1), _value("June 12, 2025", 3), _value("$1,350.00/month", 3, "month")]) == [
        {"value": "June 12 2025", "per": "", "email": 3, "also": []}, {"value": "$1,350.00/month", "per": "month", "email": 3, "also": []}]
    assert "Start: June 12, 2025. $1,350.00" in box.around(3, "June 12 2025") and box.around(3, "Bluepeak") == ""


def test_one_day_in_several_emails_is_one_choice_that_says_so():
    """The day a job was offered stood in a table under "Date", the first day of work in three emails, each in another form: it lost, three times one against one."""
    ravi = asklist.File("Ravi Kumar", [1, 2, 3, 4], set(), {"test": "Offered in September, began in October."}, True, cells={})
    box = _box(*((DESK, "a@mail.test", "a", t) for t in ("Date: 09/17/2025", "Actual start date: 10-31-2025", "expected to start on 10/31/2025", "We confirm 10/31/2025 again")))
    reading, sent = _reading(box, lambda key, text: {"cells": []})
    found = reading._candidates(ravi, [_value(v, i) for v, i in (("09/17/2025", 1), ("10-31-2025", 2), ("10/31/2025", 3), ("31 October 2025", 3))])
    assert [(d["value"], d["email"], d["also"]) for d in found] == [("09/17/2025", 1, []), ("10-31-2025", 2, [3, 4])]
    reading._choose([(ravi, "date", found)])
    assert "What became of that one: Offered in September" in sent[0][1] and re.search(r"2\) 10-31-2025 \| in #2: “.*” \| in #3: “.*expected to start on 10/31/2025” \| and in 1 more", sent[0][1])
    assert asklist.same_value("$900.00") == asklist.same_value("$900") != asklist.same_value("$9,000") and asklist.same_value("9 March 2025") == asklist.same_value("03/09/2025")


def test_a_day_the_email_does_not_call_a_start_stands_there_with_the_emails_own_words():
    box = _box((DESK, "a@mail.test", "a", "The balance for invoice 12, covering the period from June 12, 2025, to July 11, 2025."), (DESK, "a@mail.test", "b", "Verified start date: 10/31/2025"), (DESK, "a@mail.test", "c", "Table | 10/31/2025"))
    reading, _sent = _reading(box, lambda key, text: {"cells": [{"cell": n, "pick": 1, "same": "yes", "label": "", "text": ""} for n in (1, 2)]})
    reading.words, reading.wanted = {"star", "proj"}, {"start": "day"}
    ravi, lena = (asklist.File(who, [1, 2, 3], set(), {}, True, cells={}) for who in ("Ravi Kumar", "Lena Moreau"))
    reading._choose([(ravi, "start", [{"value": "June 12, 2025", "per": "", "email": 1, "also": []}]), (lena, "start", [{"value": "10/31/2025", "per": "", "email": 3, "also": [2]}])])
    assert ravi.cells["start"][0] == "June 12, 2025 (“covering the period from”)" and lena.cells["start"][0] == "10/31/2025"


def test_who_says_that_a_value_only_comes_near_is_heard_though_the_others_say_nothing():
    f, asked = asklist.File("Ravi Kumar", [1], set(), {}, True, cells={}), []

    def answer(key, text):
        asked.append(1)
        return {"cells": [{"cell": 1, "pick": 1, "same": "no" if len(asked) == 2 else "yes", "label": "first billed day" if len(asked) == 2 else "", "text": ""}]}

    reading, _sent = _reading(_box((DESK, "a@mail.test", "a", "May June")), answer)
    reading._choose([(f, "start", [{"value": "May", "per": "", "email": 1}])])
    assert len(asked) == 3 and f.cells == {"start": ("May (first billed day)", 1)}


def test_the_one_who_chooses_cannot_put_in_what_the_email_has_not():
    texts = {1: "03/09/2025", 2: "03/10/2025", 3: "Contoso", 4: "$900/month"}
    f = asklist.File("Ravi Kumar", [1], set(), {}, True, cells={})
    reading, sent = _reading(_box((DESK, "a@mail.test", "a", "9 March 2025, 11 March 2025, Bluepeak Ltd, 900 USD")), lambda key, text: {"cells": [
        {"cell": n, "pick": 1, "same": "no" if n == 4 else "yes", "label": "four | months" if n == 4 else "", "text": t} for n, t in texts.items()] + [{"cell": 5, "pick": 0, "same": "no", "label": "", "text": "x"}]})
    found = [("a", "9 March 2025", ""), ("b", "11 March 2025", ""), ("c", "Bluepeak Ltd", ""), ("d", "900 USD", "month"), ("e", "900 USD", ""), ("f", "Bluepeak Ltd", "")]
    reading._choose([(f, what, [{"value": v, "per": per, "email": 1}]) for what, v, per in found])
    assert {k: v[0] for k, v in f.cells.items()} == {"a": "03/09/2025", "b": "03/10/2025", "c": "Bluepeak Ltd", "d": "$900/month (four / months)", "f": "Bluepeak Ltd"} and len(sent) == 2


def test_all_days_of_the_table_in_one_form_and_an_amount_with_what_it_is_for():
    def cells(*days):
        files = [asklist.File(f"Person {n}", [1], set(), {}, True, cells={}) for n in range(len(days))]
        reading, _sent = _reading(_box((DESK, "a@mail.test", "a", "x")), lambda key, text: {"cells": []})
        reading.files, reading.wanted = files, {"start": "day", "amount": "amount"}
        reading._choose([(f, "start", [{"value": d, "per": "", "email": 1}]) for f, d in zip(files, days)])
        return [f.cells["start"][0] for f in files]

    assert cells("10/31/2025", "09-04-2025", "June 12 2025", "9th March 2025", "Sept. 5th, 2025", "in spring", "3/4/25") == ["10/31/2025", "09/04/2025", "06/12/2025", "03/09/2025", "09/05/2025", "in spring", "3/4/25"]
    assert cells("31.10.2025", "March 9, 2025") == ["31/10/2025", "09/03/2025"]
    assert cells("09-04-2025", "June 12 2025") == ["09-04-2025", "June 12 2025"] and cells("31/10/2025", "10/31/2025", "June 12 2025") == ["31/10/2025", "10/31/2025", "June 12 2025"]         # which comes first is not known
    f = asklist.File("Ravi Kumar", [1], set(), {}, True, cells={})
    reading, _sent = _reading(_box((DESK, "a@mail.test", "a", "x")), lambda key, text: {"cells": [{"cell": n, "pick": 1, "same": "yes", "label": "", "text": t} for n, t in enumerate(("$900", "$62/hr", "$900 a month", "$3,600", "$900"), 1)]})
    reading.files, reading.wanted = [f], dict.fromkeys("abcde", "amount")
    reading._choose([(f, what, [{"value": v, "per": per, "email": 1}]) for what, v, per in (("a", "$900", "month"), ("b", "$62/hr", "hour"), ("c", "$900 a month", "month"), ("d", "$3,600", "all four months"), ("e", "$900", "per month"))])
    assert [f.cells[x][0] for x in "abcde"] == ["$900/month", "$62/hr", "$900 a month", "$3,600", "$900/month"]


def test_what_is_said_under_the_table():
    files = [asklist.File("Ravi Kumar", [1], set(), {}, True, cells={"start": ("June", 1)}, note="it is over [#1]"), asklist.File("Lena Moreau", [1], set(), {}, True, cells={"firm": ("Bluepeak", 1)}),
             asklist.File("Omar Haddad", [1], set(), {"test": "two talks"}, False, settled=True), asklist.File("Kenji Sato", [1], set(), {"test": "signed"}, False), asklist.File("Priya Nair", [1], set())]
    reading = _read(_box((DESK, "a@mail.test", "a", "x")), *files, wanted=["start", "firm", "amount"])
    assert reading._to_say().splitlines() == ["- No email gives the start of Lena Moreau.", "- No email gives the firm of Ravi Kumar.", "- No email gives the amount of any of them.", "- About Ravi Kumar: it is over [#1]",
                                              "- Came near, but is not counted: Omar Haddad. two talks", "- Could not be read for, ask again: Priya Nair."]
    assert "CAME NEAR:\n- Omar Haddad" in reading.findings(for_writer=True) and "Kenji Sato" not in reading.findings(for_writer=True) and "Kenji Sato" in reading.findings()


def test_a_list_is_made_by_the_program_too(root, paid):  # noqa: F811
    ai = AI(SEARCH, more="no", form="list")
    _, a = _ask(root, BOTH, ai)
    lines = [re.sub(r" \[\d+\]", "", x) for x in a["text"].splitlines() if x.startswith("- ")]
    assert sorted(lines) == ["- **Kenji Sato**", "- **Omar Haddad**: start June (billed month), joining day June (billed month)", "- **Priya Nair**: start 04/14/2025, joining day 04/14/2025"] and not ai.of("written")


def test_a_name_that_was_looked_up_after_all_has_no_column_of_its_own():
    files = [asklist.File(who, [1], set(), {}, True, cells={}) for who in ("Ravi Kumar", "Lena Moreau")]
    reading, _sent = _reading(_box((DESK, "a@mail.test", "a", "x")), lambda key, text: {"cells": []})
    reading.files, reading.wanted, reading.again, reading.columns = files, {"user name": "other", "firm": "other"}, {}, ["user name", "firm"]
    reading._choose([(f, what, [{"value": v, "per": "", "email": 1}]) for f in files for what, v in (("user name", f.who), ("firm", "Bluepeak"))])
    assert reading.entries(True).splitlines()[0] == "| User name | Firm |" and reading.entries(True).splitlines()[2] == "| Ravi Kumar [#1] | Bluepeak |"


def test_the_columns_stand_as_the_user_named_them(root, paid):  # noqa: F811
    ai = AI(SEARCH, more="no", form="table")
    _, a = _ask(root, "list who got a job: who, joining day, start", ai)
    assert "| Who | Joining day | Start |" in a["text"]


def test_a_large_table_goes_to_several_whole_rows_each():
    files = [asklist.File(f"Person {n}", [1], set(), {}, True, cells={}) for n in range(20)]
    reading, sent = _reading(_box((DESK, "a@mail.test", "a", "Bluepeak")), lambda key, text: {})
    reading._choose([(f, what, [{"value": "Bluepeak", "per": "", "email": 1}]) for f in files for what in "abcde"])
    assert len(sent) == 6 and all(re.findall(r"Person \d+", text).count(who) == 5 for _k, text in sent for who in set(re.findall(r"Person \d+", text)))
    assert all(f.cells == {what: ("Bluepeak", 1) for what in "abcde"} for f in files)            # nobody chose: what was found stands


def test_who_does_not_belong_and_who_was_not_read_for():
    reading = _read(_box((DESK, "a@mail.test", "a", "x")), asklist.File("Ravi Kumar", [1], set(), {}, True, cells={}), asklist.File("Lena Moreau", [1], set(), {"test": "only a talk"}, False), asklist.File("Omar Haddad", [1], set()), wanted=["start"])
    text = reading.findings()
    assert "- Ravi Kumar: \n  start: NO EMAIL GIVES IT" in text and "- Lena Moreau: only a talk" in text and "COULD NOT BE READ FOR (say so): Omar Haddad" in text
    assert reading.missing("| Ravi Kumar | Lena Moreau |") == ([], []) and reading.missing("| Lena Moreau |") == (["Ravi Kumar"], ["Lena Moreau"])


def test_a_line_with_a_number_nobody_found_is_noticed():
    reading = _read(_box((DESK, "a@mail.test", "a", "x")), asklist.File("Ravi Kumar", [1], {"ravi22@mail.test"}, {}, True, cells={"start": ("06/12/2025 (first billed day)", 1), "amount": ("$1,350.00/month", 1)}), wanted=["start", "amount"])
    assert reading.not_found("| 14 | Ravi Kumar [#22] | ravi22@mail.test | 06/12/25 | 1350 |\n14. **Ravi Kumar**: June 12, 2025, $1,350 a month [#99]\nIn 1999 Ravi Kumar was 44.") == []
    assert reading.not_found("- Ravi Kumar, $900 since 2024") == ["the line of Ravi Kumar has 900, 2024"]


def test_a_company_gets_no_file_where_people_are_looked_for(root, paid):  # noqa: F811
    ai = AI(SEARCH, ONE, names={**NAMES, 1: ["Kenji Sato", "Contoso"], 2: ["Priya Nair", "Contoso"]}, other=("Contoso",))
    _, a = _ask(root, ASK, ai)
    assert not any(": Contoso ===" in r.user for r in ai.of("proof")) and "**Contoso**" not in a["text"]
    assert all("Every entry of the answer is one person." in r.user for r in ai.of("proof"))


def test_an_email_about_somebody_else_does_not_count_for_who_is_named_in_it(root, paid):  # noqa: F811
    ai = AI(SEARCH, ONE, whose={"Omar Haddad": "Kenji Sato"}, settled="no")
    _, a = _ask(root, ASK, ai)
    assert len(ai.of("settled")) == 2 and len({r.system for r in ai.of("settled")}) == 2 and "Omar Haddad" not in a["text"] and "Omar Haddad" not in "".join(r.user for r in ai.of("details"))


def test_who_only_gets_every_email_has_none_of_their_matters_in_his_file():
    box = _box(*((DESK, "Boss Haddad <boss@northwind.test>", f"Start of {name}", f"{name} begins on Monday.") for name in ("Ravi Kumar", "Lena Moreau", "Omar Diaz")), (DESK, "x@mail.test", "Lunch", "Boss Haddad pays."))
    files = {f.who: f.ids for f in asklist.files_of(box, [("Ravi Kumar", 1), ("Lena Moreau", 2), ("Omar Diaz", 3), *(("Boss Haddad", i) for i in (1, 2, 3, 4))])}
    assert files == {"Ravi Kumar": [1], "Lena Moreau": [2], "Omar Diaz": [3], "Boss Haddad": [4]}


def _reading(box, answer):
    """A reading whose requests are answered by a function of (kind, text); the jobs that went out are kept."""
    reading, sent = object.__new__(asklist.Reading), []

    def all_(jobs):
        sent.extend((key, data) for _system, _form, key, data in jobs)
        return [answer(key, data) for _system, _form, key, data in jobs]

    reading.box, reading.files, reading._all, reading.wanted = box, [], all_, {}
    reading.words = set()
    return reading, sent


def test_notices_alike_but_for_the_name_are_read_once_and_get_one_verdict():
    names = [f"{a} {b}" for a, b in zip("Ravi Lena Omar Kenji Priya Arjun Dana Rhea".split(), "Kumar Moreau Haddad Sato Nair Mehta Whitfield Castellan".split())]
    box = _box(*((DESK, "a@mail.test", f"Waiting {n}", f"An agreement is waiting for approval. Consultant: {name}. Number {n}.") for n, name in enumerate(names)), (DESK, "a@mail.test", "Invoice", "Ines Tanaka owes 900 for June."))
    reading, sent = _reading(box, lambda key, text: {f"file_{n}": {"passages": [{"email": 9, "words": "owes 900 for June"}] if "Ines" in who else [], "furthest": "f", "story": "s", "email": 9, "whose": who, "belongs": "yes"}
                                                for n, who, _text in FILES.findall(text)})
    files = asklist.files_of(box, [*((name, i) for i, name in enumerate(names, 1)), ("Ines Tanaka", 9)])
    reading._judge(files)
    assert {f.who: f.belongs for f in files} == {**dict.fromkeys(names, False), "Ines Tanaka": True} and [k for k, _t in sent] == ["proof", "proof", "verdict", "verdict"] and "".join(t for _k, t in sent).count("=== FILE") == 6


def test_a_file_nobody_answered_for_is_asked_for_by_itself_and_all_fit_their_request():
    long = "Everybody who takes part has to confirm the address on file before the end of the month, or it is taken off."
    box = _box(*((DESK, "a@mail.test", "Report", f"{name} {word} {long * 20}\n{long}") for name, word in zip(("Ravi Kumar", "Lena Moreau", "Omar Haddad", "Kenji Sato"), ("left", "stayed", "won", "lost"))))
    asked = []

    def answer(key, text):
        ns = re.findall(r"=== FILE (\d+): (.*?) ===", text)
        asked.append([who for _n, who in ns])
        return {f"file_{n}": {"passages": [], "furthest": "nowhere"} for n, who in ns if who != "Kenji Sato" or len(ns) == 1}

    reading, sent = _reading(box, answer)
    files = asklist.files_of(box, [("Ravi Kumar", 1), ("Lena Moreau", 2), ("Omar Haddad", 3), ("Kenji Sato", 4)])
    reading._judge(files)
    assert all(f.belongs is False for f in files) and asked[-1] == ["Kenji Sato"] and sorted(sum(asked[:-2], [])) == sorted(["Kenji Sato", "Lena Moreau", "Omar Haddad", "Ravi Kumar"] * 2) and asked[-2] == ["Kenji Sato"]


def test_the_words_that_decide_it_have_to_be_about_that_one():
    reading = _read(_box((DESK, "a@mail.test", "a", "x")), *(asklist.File(who, [1], set(), {}, True) for who in ("Boss Haddad", "Ravi Kumar", "Lena Moreau")))
    boss, ravi, _lena = reading.files
    assert reading._of_another(boss, {"whose": "Ravi Kumar"}) and reading._of_another(boss, {"whose": "ravi"})
    assert not reading._of_another(ravi, {"whose": "Ravi"}) and not reading._of_another(ravi, {"whose": "the consultant"}) and not reading._of_another(ravi, {"whose": ""})


def test_with_every_word_before_the_readers_nobody_else_reads_the_mailbox(root, paid):  # noqa: F811
    ai = AI(SEARCH, more="no")
    _, a = _ask(root, ASK, ai)
    assert all(w in a["text"] for w in ("Kenji Sato", "Priya Nair", "Omar Haddad")) and len(ai.steps) == 1
    ai = AI(SEARCH, ONE, more="no", no=("Kenji Sato", "Priya Nair", "Omar Haddad"), settled="no")       # nobody found: the AI reads it itself
    _, a = _ask(root, ASK, ai)
    assert len(ai.steps) == 2
    ai = AI(SEARCH, ONE, more="no", fails={"written": QuotaExhausted("x")})
    _, a = _ask(root, ASK, ai)
    assert "Kenji Sato" in a["text"] and any("could not be finished" in n for n in a["checks"]["notes"])


def test_what_several_got_alike_stands_once_and_what_is_somebodys_own_stands_with_them():
    """Notices to approve were most of the text; that a project began stood at the end of a long forwarded email."""
    people = ("Ravi Kumar", "Lena Moreau", "Omar Diaz", "Kenji Sato")
    foot = "Our office is open from nine to five, and this address is not read by anybody."
    box = _box(*((DESK, "a@mail.test", f"Waiting {n}", f"An agreement is waiting for your approval in the dashboard.\nConsultant: {who}\nRoom: {2 if n == 3 else 1}\n{foot}") for n, who in enumerate(people)),
               (DESK, "a@mail.test", "Fwd", f"See below.\n{'Long talk about a name. ' * 300}\nStart of Kenji Sato: 09-04-2025\n{foot}"),
               (DESK, "a@mail.test", "Waiting 9", f"An agreement is waiting for your approval in the dashboard.\nConsultant: Kenji Sato\nRoom: 1\n{foot}"))
    files = [asklist.File(who, [n], set()) for n, who in enumerate(people, 1)]
    files[3].ids += [5, 6]
    common, (ravi, _lena, _omar, kenji) = _read(box, *files)._pages(files)
    assert common == {1: f"An agreement is waiting for your approval in the dashboard. / Room: 1 / {foot}"} or common[1].count("waiting for your approval") == 1
    assert "waiting for your approval" not in ravi + kenji and "Consultant: Ravi Kumar" in ravi and "(and the text of #1 above)" in ravi
    assert "Start of Kenji Sato: 09-04-2025" in kenji and "Room: 2" in kenji and "[…]" in kenji and len(kenji) < 5000


def test_a_few_are_read_for_proof_at_a_time_each_in_two_companies():
    """Of thirty in one request the reader found the first who belonged, and stopped."""
    people = [f"Person{chr(97 + n)} Family{chr(97 + n)}" for n in range(12)]
    box = _box(*((DESK, "a@mail.test", f"About {who}", " ".join(f"{who[6]}{'word' * (k % 9)}" for k in range(60 - 4 * n))) for n, who in enumerate(people)))
    reading, sent = _reading(box, lambda key, text: {f"file_{n}": {"passages": [], "furthest": "f"} for n, _w, _t in FILES.findall(text)})
    reading._judge(files := [asklist.File(who, [n], set()) for n, who in enumerate(people, 1)])
    parts = [frozenset(who for _n, who, _t in FILES.findall(text)) for _k, text in sent]
    assert all(sum(who in part for part in parts) == 2 for who in people) and max(map(len, parts)) <= asklist.FEW and len(set(parts)) == len(parts)
    assert all(f.belongs is False for f in files) and {k for k, _t in sent} == {"proof"}


def test_a_passage_counts_only_where_it_stands():
    f = asklist.File("Ravi Kumar", [1, 3], set())
    reading = _read(_box((DESK, "a@mail.test", "a", "He began in May"), (DESK, "b@mail.test", "b", "The project is over"), (DESK, "a@mail.test", "c", "The bill for June")), f)
    said = [{"email": 1, "words": "began in May"}, {"email": 1, "words": "bill for June"}, {"email": 2, "words": "project is over"}, {"email": 1, "words": "began in June"}, {"email": None, "words": None}]
    assert reading._holds(f, said) == [(1, "began in May"), (3, "bill for June")]            # a wrong number is put right; somebody else's email is not
    reading.files.append(asklist.File("Lena Moreau", [1], set()))
    reading.box.texts[1] = "Start of Lena Moreau: 1 May. Start of Ravi Kumar: 2 May."
    assert reading._holds(f, [{"email": 1, "words": "Start of Lena Moreau: 1 May"}, {"email": 1, "words": "Start of Ravi Kumar: 2 May"}]) == [(1, "Start of Ravi Kumar: 2 May")]
    f.proof = [(3, "bill for June"), (1, "began in May")]
    assert reading._passages(f) == "1 May 2025 #1, headed “a”: “began in May”\n1 May 2025 #3, headed “c”: “bill for June”"


def test_a_name_only_under_the_table_is_not_in_it():
    reading = _read(_box((DESK, "a@mail.test", "a", "x")), *(asklist.File(who, [1], set(), {}, True) for who in ("Ravi Kumar", "Lena Moreau")))
    assert reading.missing("| Name | Start |\n|---|---|\n| Ravi Kumar | |\n| | |\n\nNo email gives the start of Lena Moreau.") == (["Lena Moreau"], [])
    assert reading.missing("Ravi Kumar and Lena Moreau.") == ([], [])


def test_a_long_table_is_left_to_the_ai_that_can_open_it_and_long_prose_is_named():
    def tail(name, body):
        return f"Attachments: @1 {name}\n[{name} begins: {body} … {asklist.CUT_FILE}]"

    box = asklist.Whole({1: ("#1 | x", ["Hello"], tail("Terms.pdf", "This agreement is made")), 2: ("#2 | y", ["Hi"], tail("People.xlsx", "Name | Start | " * 9)), 3: ("#3 | z", ["Hey"], "[Bill.pdf begins: a | b | c | d | e | f | g]")})
    assert box.cut_files() == {"Terms.pdf": False, "People.xlsx": True}
    reading = _read(box)
    reading._sorted, reading.for_list, reading.more = threading.Event(), True, False
    reading._sorted.set()
    assert not reading.alone()
    del box.pieces[2]
    assert reading.alone()
    reading.more = True
    assert not reading.alone()


def test_what_the_user_wants_is_looked_up_once_and_the_name_never():
    def one(what, type_="other", same=""):
        return {"what": what, "type": type_, "is": "x", "not": "y", "same_as": same}

    rows, again = asklist.to_look_up({"details": [one("user names", "own name"), one("his mail", "address"), one("date", "day", "joining date"), one("vendor", "own name"), one("joining date", "day", "Date")]})
    assert [x["what"] for x in rows] == ["his mail", "date", "vendor"] and again == {"joining date": "date"}


def test_the_people_themselves_are_no_columns():
    """Twelve names from the subjects came back as "details": each was the name of a column nobody had anything in."""
    def one(what, type_="own name"):
        return {"what": what, "type": type_, "is": "x", "not": "y", "same_as": ""}

    def kinds(question, *rows):
        return [x["what"] for x in asklist.kinds_only({"must": "m", "details": list(rows)}, question)["details"]]

    assert kinds("who got a job", one("Ravi Kumar"), one("Lena Moreau"), one("start", "day")) == ["start"]
    assert kinds("the table should have the user names and vendor", one("user names"), one("vendor"), one("Ravi Kumar"), one(" - ")) == ["user names", "vendor"]
    assert kinds("who got a job", one("name"), one("start", "day")) == ["name", "start"]


def test_what_two_of_three_agree_on_is_what_it_means():
    def one(must, *rows):
        return {"must": must, "details": [{"what": w, "type": t, "is": "", "not": "", "same_as": ""} for w, t in rows]}

    def told(question, *said):
        got = asklist.agreed(list(said), question)
        return got.get("must"), [x["what"] for x in got.get("details", [])]

    people = one("Ravi Kumar began at Northwind on 10/31/2025.", ("Ravi Kumar", "own name"), ("Lena Moreau", "own name"))
    a = one("The person began a job with a client.", ("name", "own name"), ("client name", "other"), ("project start date", "day"))
    c = one("The person began a project or job with a client.", ("client", "other"), ("start date", "day"), ("bill rate", "amount"))
    assert told("who got a job", people, a, c) == ("The person began a job with a client.", ["name", "client name", "project start date"])
    assert told("who got a job", c) == (c["must"], ["client", "start date"]) and told("who got a job", {}, {}) == (None, [])
    # what the user wrote stays, whoever of the three has it
    assert told("who got a job, their bill rate and mail", a, c, one("The person got a job.", ("client", "other"), ("mail", "email address")))[1] == ["client", "start date", "bill rate", "mail"]
    # a client is no name of the person's own; and one detail is not enough where another one was thought of
    b = one("The person began a project.", ("person", "own name"), ("client", "own name"), ("start date", "day"))
    assert told("who got a job", b, a)[1] == ["person", "client", "start date"] and told("who got a job", people, one("A person began.", ("start date", "day")), one("B", ("bill rate", "amount")))[1] == ["start date", "bill rate"]


def test_one_thing_in_two_words_stands_twice_only_where_the_user_wrote_both(root, paid):  # noqa: F811
    for question, both in ((ASK, False), ("list who got a job: who, start, joining day", True)):
        _, a = _ask(root, question, AI(SEARCH, more="no", form="table"))
        assert ("| Who | Start | Joining day |" in a["text"]) is both and "| Start |" in a["text"]


def test_who_reads_a_file_and_brings_nothing_is_asked_once_more():
    asked = []

    def answer(key, text):
        asked.append(re.findall(r"=== FILE \d+: (.*?) ===", text))
        return {"files": [{"file": int(n), "values": [_value("Bluepeak", 1) | {"what": "firm"}] if who == "Ravi Kumar" or len(asked) > 2 else [], "note": "", "note_email": 0} for n, who in re.findall(r"=== FILE (\d+): (.*?) ===", text)]} \
            if key == "details" else {"cells": []}

    reading, _sent = _reading(_box((DESK, "a@mail.test", "a", "Bluepeak")), answer)
    reading.files, reading.wanted = [asklist.File(who, [1], set(), {}, True) for who in ("Ravi Kumar", "Lena Moreau")], {"firm": "other"}
    reading._look_up()
    assert asked[2:4] == [["Lena Moreau"], ["Lena Moreau"]] and [f.cells["firm"][0] for f in reading.files] == ["Bluepeak", "Bluepeak"]


def test_the_days_and_amounts_of_the_proof_are_there_to_choose_from():
    """The first billed day stood in what showed that she worked there, and her row had no day: neither of the two who collect had brought it."""
    shown = []

    def answer(key, text):
        shown.append(text)
        return {"files": [{"file": 1, "values": [_value("Sept 22, 2025", 1) | {"what": "start"}], "note": "", "note_email": 0}]} if key == "details" else {"cells": []}

    reading, _sent = _reading(_box((DESK, "a@mail.test", "a", "It is over since Sept 22, 2025. $900 is open for June 12, 2025 to July 11, 2025.")), answer)
    f = asklist.File("Ravi Kumar", [1], set(), {}, True, proof=[(1, "$900 is open for June 12, 2025 to July 11, 2025")])
    reading.files, reading.wanted = [f], {"start": "day", "rate": "amount", "firm": "other"}
    reading._look_up()
    cells = re.findall(r"column: (\w+) ===|(?m:^\d\) (.+?) \|)", shown[2])
    assert [a or b for a, b in cells] == ["start", "Sept 22, 2025", "June 12, 2025", "July 11, 2025", "rate", "$900"]


def test_the_program_looks_at_the_first_days_too_not_only_the_last_ones():
    days = [f"01/{n:02d}/2025" for n in range(1, 21)]
    shown = []

    def answer(key, text):
        shown.append(text)
        return {"files": [{"file": 1, "values": [], "note": "", "note_email": 0}]} if key == "details" else {"cells": []}

    reading, _sent = _reading(_box((DESK, "a@mail.test", "a", ", ".join(days))), answer)
    reading.files, reading.wanted = [asklist.File("Ravi Kumar", [1], set(), {}, True)], {"start": "day"}
    reading._look_up()
    assert re.findall(r"(?m)^\d\) (\S+)", shown[-2]) == days[:4] + days[-4:]


def test_a_value_that_only_comes_near_is_shown_as_what_it_is():
    f = asklist.File("Ravi Kumar", [1], set(), {}, True, cells={})
    n_asked = []

    def answer(key, text):
        n_asked.append(1)
        near = {"cell": 1, "pick": 1, "same": "no", "label": "first billed day", "text": ""}
        return {"cells": [near if len(n_asked) == 1 else {**near, "pick": 0, "label": ""}, {"cell": 2, "values": [{"value": 1, "is": "the day | it was offered"}], "pick": 1, "same": "no", "label": "", "text": ""}]}

    reading, _sent = _reading(_box((DESK, "a@mail.test", "a", "May June")), answer)
    reading._choose([(f, what, [{"value": "May", "per": "", "email": 1}]) for what in ("start", "end")])
    assert f.cells == {"start": ("May (first billed day)", 1), "end": ("May (the day / it was offered)", 1)}


def test_a_broken_reply_is_asked_for_again_and_only_the_last_try_thinks_less():
    asked = []

    def call(req):
        asked.append((req.effort, req.max_output_tokens))
        if len(asked) < 3:
            raise BadOutput("x")
        return fake_ai.chat_result({"must": "m"}, req)

    reading = _read(_box((DESK, "a@mail.test", "a", "x")))
    reading.call, reading.top, reading.meaning, reading._stop = call, "", "", threading.Event()
    assert reading._ask((asklist.MEANING, asklist.MEANING_FORM, "meaning", "x")) == {"must": "m"} and asked == [("medium", 3000), ("medium", 6000), ("low", 6000)]


def test_where_the_two_who_choose_differ_a_third_decides():
    f = asklist.File("Ravi Kumar", [1], set(), {}, True, cells={})
    asked = []

    def answer(key, text):
        asked.append(re.findall(r"=== CELL (\d+)", text))
        pick = {1: (1, 1, 1), 2: (1, 2, 2), 3: (1, 2, 0), 4: (1, 1, 1)}
        return {"cells": [{"cell": int(n), "pick": pick[int(n)][len(asked) - 1], "same": "no" if n == "4" and len(asked) != 1 else "yes", "label": "offered", "text": ""} for n in asked[-1]]}

    reading, _sent = _reading(_box((DESK, "a@mail.test", "a", "May June")), answer)
    reading._choose([(f, what, [{"value": "May", "per": "", "email": 1}, {"value": "June", "per": "", "email": 1}]) for what in "abcd"])
    assert asked == [["1", "2", "3", "4"], ["1", "2", "3", "4"], ["2", "3", "4"]] and {k: v[0] for k, v in f.cells.items()} == {"a": "May", "b": "June", "d": "May (offered)"}


def test_a_lookup_that_failed_is_not_told_as_missing_from_the_emails():
    reading = _read(_box((DESK, "a@mail.test", "a", "x")), asklist.File("Ravi Kumar", [1], set(), {}, True), wanted=["start"])
    assert "start: COULD NOT BE LOOKED UP" in reading.findings() and "NO EMAIL GIVES IT" not in reading.findings()


def test_two_judge_by_tests_of_their_own_and_nobody_is_told_what_proves_it(root, paid):  # noqa: F811
    """"A bill does not show it" stood in what all were given: everybody passed over the same people, and nobody differed."""
    ai = AI(SEARCH, more="no", form="list", doubt=("Omar Haddad",), settled="yes")
    _, a = _ask(root, ASK, ai)
    proof, verdict = ai.of("proof"), ai.of("verdict")
    assert "Omar Haddad" in a["text"] and [{t for t in some if t in r.system} for some, of in ((asklist.FROM, proof), (asklist.TESTS[:2], verdict)) for r in of].count(set()) == 0
    assert len({r.system for r in proof}) == len({r.system for r in verdict}) == 2 and "PASSAGES COPIED OUT" in ai.of("settled")[0].user
    assert len({r.user.split("<<<")[0] for r in proof + verdict + ai.of("settled")}) == 1 and "Must have come about: The person began a job." in proof[0].user


def test_a_loosely_copied_passage_is_given_in_the_emails_own_words():
    """"Invoice #12 covers the period from" for "invoice #12, which covers the period from": all bills were thrown out, and who had worked there did not belong."""
    text = "Hello Ravi,\nI'm writing to follow up on the balance of $900.00 for invoice #12, which covers the period from June 03 to July 02 2025.\nPlease pay soon. | Room 4 | Duration: July 3 2025 to Aug 2 2025 | Open"
    assert asklist.own_words("Invoice #12 covers the period from June 03 to July 02 2025", text) == "invoice #12, which covers the period from June 03 to July 02 2025"
    assert asklist.own_words("Duration July 03 2025 to Aug 02 2025 open", text) == "Duration: July 3 2025 to Aug 2 2025 | Open"           # its own numbers, not the reader's
    assert not any(asklist.own_words(x, text) for x in ("Ravi began to work at Northwind in June 2025", "Room 4", "", "He was hired for the period of a year by the client"))
    f = asklist.File("Ravi Kumar", [1], set())
    reading = _read(_box((DESK, "a@mail.test", "a", text)), f)
    assert reading._holds(f, [{"email": 1, "words": "Invoice #12 covers the period from June 03 to July 02 2025"}]) == [(1, "invoice #12, which covers the period from June 03 to July 02 2025")]


def test_where_both_found_proof_a_no_is_not_taken_before_all_emails_were_looked_at():
    """Three lines of one email had been copied, and none of the bills: both who decided said no."""
    box = _box((DESK, "a@mail.test", "a", "Ravi Kumar began in May"), (DESK, "a@mail.test", "b", "An agreement of Lena Moreau"))
    asked = []

    def answer(key, text):
        asked.append(key)
        if key == "proof":
            return {f"file_{n}": {"passages": [{"email": int(re.search(r"#(\d+) \|", t)[1]), "words": "began in May"}] if "Ravi" in who or len(asked) == 1 else [], "furthest": "f"} for n, who, t in FILES.findall(text)}
        return {f"file_{n}": {"story": "s", "email": 1, "whose": who, "belongs": "no"} for n, who, _t in FILES.findall(text)} if key == "verdict" else {"test": "t", "email": 1, "words": "began in May", "whose": "", "belongs": "yes"}

    reading, _sent = _reading(box, answer)
    reading.files = [asklist.File("Ravi Kumar", [1], set()), asklist.File("Lena Moreau", [2], set())]
    reading._judge(reading.files)
    assert [f.belongs for f in reading.files] == [True, False] and asked == ["proof", "proof", "verdict", "verdict", "settled", "settled"]


def test_what_is_open_is_settled_and_a_third_decides_between_two():
    box = _box(*((DESK, "a@mail.test", "a", f"{who} began. The end.") for who in ("Ravi Kumar", "Lena Moreau", "Omar Haddad", "Kenji Sato")))
    says = {"Ravi Kumar": ("yes", "yes"), "Lena Moreau": ("yes", "no", "no"), "Omar Haddad": ("no", "yes", "yes"), "Kenji Sato": (None, None, None)}
    asked = []

    def answer(key, text):
        who = text.split("\n")[0]
        asked.append(who)
        verdict = says[who][asked.count(who) - 1]
        return {"test": f"because {verdict}", "email": 1, "words": "began", "whose": who, "belongs": verdict} if verdict else {}

    reading, _sent = _reading(box, answer)
    files = reading.files = [asklist.File(who, [n], set(), {"test": "x"}, False, open=True) for n, who in enumerate(says, 1)]
    reading._settle(files)
    assert [f.belongs for f in files] == [True, False, True, None] and [asked.count(w) for w in says] == [2, 3, 3, 3]
    assert files[2].found["test"] == "because yes" and files[1].found["test"] == "because no"


def test_the_second_who_chooses_sees_the_newest_value_first():
    f = asklist.File("Ravi Kumar", [1], set(), {}, True, cells={})
    reading, sent = _reading(_box((DESK, "a@mail.test", "a", "May June")), lambda key, text: {"cells": []})
    reading._choose([(f, "start", [{"value": "May", "per": "", "email": 1}, {"value": "June", "per": "", "email": 1}])])
    assert sent[0][1].index("1) May") < sent[0][1].index("2) June") and sent[1][1].index("2) June") < sent[1][1].index("1) May")


def test_no_day_or_amount_is_said_to_be_missing_before_the_program_looked():
    box = _box((DESK, "ravi@mail.test", "a", "You owe $900 for the time from June 12, 2025 to 07/11/2025. Room 12 2025, form 20 2025. Rs. 1,200/month, 45 USD and $90 and more"))
    assert box.written(1, "amount") == ["$900", "Rs. 1,200/month", "45 USD", "$90"]
    assert box.written(1, "day") == ["June 12, 2025", "07/11/2025"] and box.written(1, "other") == []
    asked = []

    def answer(key, text):
        asked.append((key, text))
        return {"files": [{"file": 1, "values": [], "note": "", "note_email": 0}]} if key == "details" else {"cells": [{"cell": 1, "pick": 1, "same": "no", "label": "bill", "text": "$900"}]}

    reading, _sent = _reading(box, answer)
    f = asklist.File("Ravi Kumar", [1], set(), {}, True)
    reading.files, reading.wanted = [f], {"rate": "amount", "firm": "other"}
    reading._look_up()
    assert f.cells == {"rate": ("$900 (bill)", 1)} and "column: firm" not in asked[-1][1]
