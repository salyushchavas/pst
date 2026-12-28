"""The app's checks of a table the AI saved, found on a real mailbox (2026-12-23): a list of unpaid invoices whose
"amount" for one row was the invoice's number (2207, not $900), whose "email_id" column showed the app's own email
numbers (read by the user as a broken email address), which left out another person's invoice reminders of the
same kind, and a follow-up ("so he did not reply?") answered with the same table again. Made-up names only; a
scripted AI (never Groq)."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

import fake_ai
from collect_mailbox import Mailbox
from conftest import TODAY
from pstviewer import askexport, askjob, askplan, askwork, tablecheck, workspace
from pstviewer.askstore import AskStore

ACCOUNTS = ("Accounts", "accounts@northwind.test")
RAVI = ("Ravi Kumar", "ravi.kumar@mail.test")
RHEA = ("Rhea Castellan", "rhea.c@mail.test")


def _reminder(n: str, amount: str) -> str:
    return (f"Hello,\nI'm writing to follow up on the outstanding balance of ${amount} for invoice #{n}, which "
            f"covers the period from Aug 03 to Sep 02 2024.\nRouting Number for ACH Transfer: 111000025\nThanks")


def _invoices(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    a = mb.mail("Payment Follow-Up - Outstanding Balance for Invoice #2207 !!!", _reminder("2207", "900.00"),
                date="2024-10-23T10:00:00Z", sender=ACCOUNTS, to=[RAVI])
    b = mb.mail("Payment Follow-Up - Outstanding Balance for Invoice #2208 !!!", _reminder("2208", "900.00"),
                date="2024-10-23T10:05:00Z", sender=ACCOUNTS, to=[RAVI])
    c = mb.mail("RE: Payment Follow-Up - Outstanding Balance for Invoices #2207 , #2208 & #2290 !!!",
                "Invoice Payment Summary:\nInvoice Number: 2207 | Duration: Aug 03 to Sep 02 | Invoice Amount: $900 | "
                "Payment Status: Pending\nInvoice Number: 2208 | Duration: Sep 03 to Oct 02 | Invoice Amount: $900 | "
                "Payment Status: Pending\nInvoice Number: 2290 | Duration: Oct 03 to Nov 02 | Invoice Amount: $900 | "
                "Payment Status: Pending\nTotal Outstanding: $2,700", date="2024-11-06T10:00:00Z", sender=ACCOUNTS,
                to=[RAVI])
    d = mb.mail("Re: Payment Follow-Up - Outstanding Balance for Invoice #2207 !!!",
                "My pay has not come in yet: my timesheets are waiting for approval. I will pay once it does.",
                date="2024-11-02T10:00:00Z", sender=RAVI, to=[ACCOUNTS])
    e = mb.mail("RE: Payment Follow-Up - Outstanding Balance for Invoices_ Rhea Castellan !!!",
                "Hello Rhea,\nThe outstanding balance of $1,600 for invoices #3001 and #3002 is still pending.",
                date="2024-11-16T10:00:00Z", sender=ACCOUNTS, to=[RHEA])
    f = mb.mail("Team lunch on Friday", "Pizza at noon. Invoice the caterer 3001 times if you like.",
                date="2024-11-17T10:00:00Z")
    return mb.build(), {"a": a, "b": b, "c": c, "d": d, "e": e, "f": f}


# the query the AI wrote: the first number after "balance of $" or "Number: " (the summary email's invoice number)
SQL_INVOICES = (r"SELECT e.id AS email_id, r.email AS recipient, CAST(replace(regex_find(e.body, "
                r"'(?:balance of \$|Number: )([0-9,]+)', 1), ',', '') AS INTEGER) AS amount, 'Pending' AS status "
                r"FROM emails e JOIN recipients r ON r.email_id = e.id WHERE r.email = 'ravi.kumar@mail.test' "
                r"ORDER BY e.id")


def _ask(root, request: str, provider, *, earlier: str | None = None):
    asks = root / "asks"
    aid = ("a" + str(time.monotonic_ns()))[:16]
    ask_dir = asks / aid
    with AskStore(ask_dir, create=True) as st:
        st.put("request", request)
        st.put("kind", "question")
        st.put("chat", workspace.chat_for_new(asks, aid, earlier))
        if earlier:
            st.put("earlier_ask", earlier)
        st.save_plan(askplan.answer_plan(request))
    askjob.run(ask_dir, root, provider=provider, ledger_path=root.parent / "ledger.json",
               deadline=time.time() + 3600, limits=fake_ai.fast_limits(), today=TODAY)
    with AskStore(ask_dir) as st:
        return ask_dir, st.get("answer")


class Script:
    name, model = "scripted", "scripted-model"

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []

    def chat(self, req):
        self.requests.append(req)
        r = self.replies.pop(0)
        return fake_ai.chat_result(r(req) if callable(r) else r, req)


@pytest.fixture()
def paid(monkeypatch):
    monkeypatch.setattr(askjob._Job, "_paid", lambda self: True)


# ------------------------------------------------------------------------------------------------ the checks alone
def test_an_invoice_number_taken_for_an_amount_is_found_and_a_real_amount_is_not():
    text = {1: _reminder("2207", "900.00"),
            2: "Invoice Number: 2207 | Invoice Amount: $900\nQty Rate Amount\n1 $900.00 $900.00"}.get
    rows = [(1, ["x", 900, "Pending"], [1]), (2, ["x", 2207, "Pending"], [2]), (3, ["x", "$900.00", "P"], [2])]
    mc = tablecheck.money_findings(["recipient", "amount", "status"], rows, text)
    assert mc.columns == ["amount"] and mc.checked == 3
    assert [(f.row, f.value, f.email) for f in mc.wrong] == [(2, "2207", 2)]
    assert "Invoice Number: 2207" in mc.wrong[0].around and mc.wrong[0].amounts == ["$900", "$900.00"]
    # a count column, a column of invoice numbers and a short number are never money cells
    assert not tablecheck.money_head("total emails") and not tablecheck.money_head("invoice_no")
    assert tablecheck.money_head("Bill Rate") and tablecheck.money_head("amountPaid")
    small = tablecheck.money_findings(["fee"], [(1, [12], [1])], lambda i: "We met 12 times.")
    assert small.checked == 0 and not small.wrong
    # a number its emails do not write at all (a sum worked out) is only counted
    summed = tablecheck.money_findings(["total"], [(1, [1800], [1])], text)
    assert summed.absent == 1 and not summed.wrong


def test_an_amount_read_from_a_spreadsheets_own_column_is_not_doubted():
    """107 right amounts of a list were called "may be the wrong number": their emails' text writes a cell bare."""
    def row(src):
        return workspace.Row(n=1, values=["Ravi Kumar", "1400"], src=["s:ab:0:0:2"], cells={"Amount": {"src": src}})
    cols = ["Name", "Amount"]
    assert askwork.AgentWork._unproved(cols, row(["s:ab:0:0:2"])) == ["Ravi Kumar", None]
    for src in (["e:7"], ["s:ab:0:0:2", "e:7"], []):               # an email's own words are still checked
        assert askwork.AgentWork._unproved(cols, row(src)) == ["Ravi Kumar", "1400"]


def test_a_column_of_the_rows_own_email_numbers_is_found_and_a_count_is_not():
    rows = [([12, "a@x.test", 3], ["e:12"]), ([13, "b@x.test", 3], ["e:13"]), ([14, "c@x.test", 9], ["e:14"])]
    assert tablecheck.ref_columns(["email_id", "recipient", "n"], rows, lambda n: True) == [0]
    # no refs: the heading names an id and the numbers are emails of the mailbox
    bare = [([12, "a"], []), ([13, "b"], [])]
    assert tablecheck.ref_columns(["email_id", "who"], bare, lambda n: n in (12, 13)) == [0]
    assert tablecheck.ref_columns(["email_id", "who"], bare, lambda n: False) == []
    # one row whose count happens to equal its email's number: not an id column (fewer than 3, no id heading)
    assert tablecheck.ref_columns(["n", "who"], [([5, "a"], ["e:5"])], lambda n: True) == []
    # never every column
    assert tablecheck.ref_columns(["id"], [([5], ["e:5"])], lambda n: True) == []


def test_look_alike_emails_are_another_persons_reminders_and_replies_never_unrelated_mail():
    subjects = [(1, "2024-10-23", "Payment Follow-Up - Outstanding Balance for Invoice #2207 !!!"),
                (5, "2024-11-16", "RE: Payment Follow-Up - Outstanding Balance for Invoices_ Rhea Castellan !!!"),
                (4, "2024-11-02", "Re: Payment Follow-Up - Outstanding Balance for Invoice #2207 !!!"),
                (6, "2024-11-17", "Team lunch on Friday"), (7, "2024-11-18", "Balance sheet review")]
    assert [i for i, _d, _s in tablecheck.lookalikes([1], subjects)] == [5, 4]
    assert tablecheck.lookalikes([], subjects) == [] and tablecheck.lookalikes([6], subjects) == []
    assert tablecheck.subject_key("RE: Fw: Invoices #12 !!") == frozenset({"invoice"})


# ------------------------------------------------------------------------------------------------ in an ask
@pytest.mark.agent
def test_the_ai_is_told_of_the_wrong_amount_the_id_column_and_the_left_out_reminders(tmp_path, paid):
    root, ids = _invoices(tmp_path)
    prov = Script({"step": "sql", "query": SQL_INVOICES, "name": "inv", "title": "Unpaid invoices"},
                  {"content": "Here are the invoices:\n\n[[table:inv]]"})
    ask_dir, answer = _ask(root, "list the invoices still unpaid", prov)
    told = prov.requests[1].user
    # the RESULT says what is wrong (data), the APP NOTEs what to do (outside DATA)
    assert f"row 3's amount 2207 is in email #{ids['c']} only as a number naming something" in told
    assert "that email writes as money: $900" in told and askwork.NOTE_MONEY in told
    assert 'Columns holding only the app\'s own numbers for each row\'s email or file: "email_id"' in told
    assert askwork.NOTE_IDS in told
    assert f"#{ids['e']} 2024-11-16" in told and f"#{ids['d']} 2024-11-02" in told and askwork.NOTE_LOOK in told
    assert f"#{ids['f']} " not in told.partition("\nSaid in other words")[0]      # the team lunch is not a look-alike
    # shown anyway: the chat leaves the id column out, rows still open their email, the wrong amount is said
    t = answer["blocks"]["tables"]["inv"]
    assert t["columns"] == ["recipient", "amount", "status"] and t["hide"] == ["email_id"]
    assert "Check: 1 amount may be the wrong number (row 3: 2207" in t["note"]
    page = askwork.results_page(root, ask_dir, answer, "inv")
    assert page["columns"] == ["recipient", "amount", "status"]
    assert [r["cells"] for r in page["rows"]][2] == ["ravi.kumar@mail.test", "2207", "Pending"]
    assert [r["item"] for r in page["rows"]] == [ids["a"], ids["b"], ids["c"]]
    assert all(len(r["flags"]) == len(r["items"]) == 3 for r in page["rows"])
    with AskStore(ask_dir) as st:
        blocks = askexport._result_blocks(st, "inv", t, None)
    assert blocks[0].columns == [askexport.SNO, "recipient", "amount", "status"]
    assert any(isinstance(b, str) and "may be the wrong number" in b for b in blocks)


@pytest.mark.agent
def test_a_right_table_gets_no_checks(tmp_path, paid):
    root, _ids = _invoices(tmp_path)
    sql = (r"SELECT r.name AS name, r.email AS email, CAST(replace(regex_find(e.body, 'balance of \$([0-9,.]+)', 1), "
           r"',', '') AS REAL) AS amount, e._src AS _src FROM emails e JOIN recipients r ON r.email_id = e.id "
           r"WHERE e.subject LIKE '%Follow-Up%' AND e.body LIKE '%balance of $%' ORDER BY e.id")
    prov = Script({"step": "sql", "query": sql, "name": "inv"}, {"content": "[[table:inv]]"})
    _ask_dir, answer = _ask(root, "list the invoices still unpaid", prov)
    told = prov.requests[1].user
    assert askwork.NOTE_MONEY not in told and askwork.NOTE_IDS not in told
    t = answer["blocks"]["tables"]["inv"]
    assert t["columns"] == ["name", "email", "amount"] and "hide" not in t and "note" not in t


@pytest.mark.agent
def test_a_follow_up_gets_words_not_the_table_an_earlier_answer_drew(tmp_path, paid):
    root, _ids = _invoices(tmp_path)
    first = Script({"step": "sql", "query": SQL_INVOICES, "name": "inv"}, {"content": "Here:\n\n[[table:inv]]"})
    d1, a1 = _ask(root, "list the invoices still unpaid", first)
    assert "inv" in a1["blocks"]["tables"]
    words = "He replied on 2024-11-02: his timesheets are waiting for approval.\n\n[[table:inv]]"
    d2, a2 = _ask(root, "so he did not reply?", Script({"content": words}), earlier=d1.name)
    assert a2["text"] == ("He replied on 2024-11-02: his timesheets are waiting for approval.\n\n"
                          + askwork.SAME_TABLE)
    assert a2["blocks"]["tables"] == {}
    # asked for the table again: drawn again
    _d3, a3 = _ask(root, "show that table again", Script({"content": "[[table:inv]]"}), earlier=d2.name)
    assert "inv" in a3["blocks"]["tables"]
    # a reply that is only the table keeps it (no words would be left)
    _d4, a4 = _ask(root, "and the amounts?", Script({"content": "[[table:inv]]"}), earlier=d1.name)
    assert "inv" in a4["blocks"]["tables"]


def test_the_instructions_ask_for_words_first_and_plain_columns():
    from pstviewer import askagent
    s = " ".join(askagent.SYSTEM_FULL.split())
    assert "Paragraphs for what happened and why" in s and "a table only for several records side by side or when asked for one" in s
    assert "never the app's ids (id, email_id" in s and "never a number naming" in s


def test_the_money_check_reads_at_most_so_many_emails():
    rows = [(n, [900], [n]) for n in range(1, 11)]
    mc = tablecheck.money_findings(["amount"], rows, lambda i: "Invoice Number: 900", max_emails=4)
    assert mc.checked == 4 and len(mc.wrong) == 4 and mc.unchecked == 6


def test_each_word_of_a_query_that_found_nothing_is_counted_alone():
    from pstviewer import askagent
    counts = {"amount": 4, "invoice": 13}
    got = askagent.word_counts("paid amount invoice", lambda q: counts.get(q, 0))
    assert got == [("paid", 0), ("amount", 4), ("invoice", 13)]
    assert askagent.word_counts_line(got) == ("Each word alone (with the query's other parts): paid 0 emails, "
                                              "amount 4, invoice 13.")
    # filters and OR groups stay with each word; one word, or only OR'd words, give nothing to split
    seen = []
    askagent.word_counts('from:accounts paid "amount due" OR balance invoice', lambda q: seen.append(q) or 0)
    assert seen == ['from:accounts paid "amount due" OR balance', 'from:accounts "amount due" OR balance invoice']
    assert askagent.word_counts("paid", lambda q: 0) == [] and askagent.word_counts("paid OR payment", len) == []


@pytest.mark.agent
def test_read_all_and_search_that_find_nothing_tell_the_ai_what_each_word_finds(tmp_path, paid):
    root, _ids = _invoices(tmp_path)
    prov = Script({"step": "read_all", "args": {"query": "paid amount invoice", "instruction": "who paid"}},
                  {"step": "search", "query": "paid", "order": "oldest", "page": 1, "brief": True},
                  {"content": "None found."})
    _ask(root, "who paid their invoices?", prov)
    assert "Each word alone (with the query's other parts): paid 0 emails, amount 1, invoice" in prov.requests[1].user
    assert "written nowhere: paid" in prov.requests[2].user
    assert "A word for a kind of thing: search other words for it, joined with OR" in prov.requests[2].user
