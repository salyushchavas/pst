"""Which emails are one conversation (conversations.py), and what the assistant is told of the later ones. Made-up mail, no cost."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from collect_mailbox import OWNER, Mailbox
from pstviewer import askagent, conversations, indexdb
from pstviewer.conversations import Mail

RAVI, OMAR, RHEA, ME = "ravi@northwind.test", "omar@contoso.test", "rhea@fabrikam.test", "me@bluepeak.test"
DAY = date(2025, 3, 3)


def mail(n, subject, sender, to, day=0, **kw):
    d = DAY + timedelta(days=day)
    return Mail(n, f"{d}T{8 + n % 12:02d}:00:00Z", d.toordinal(), subject, sender=sender, to=frozenset(to), people=frozenset([sender, *to]), **kw)


def convs(*mails, **kw):
    got, _how = conversations.group(mails, common=lambda p: p == ME, **kw)
    return [got[m.id] for m in mails]


def together(*mails, **kw):
    return len(set(convs(*mails, **kw))) == 1


# ------------------------------------------------------------------------------------------------------------ what belongs together
def test_a_reply_by_its_id_whatever_program_wrote_it():
    a = mail(1, "Kiosk lease", ME, [RAVI], key="c:aa", message_id="a@x")
    b = mail(2, "RE: Kiosk lease", RAVI, [ME], 60, key="c:bb", message_id="b@y", in_reply_to="a@x")     # another index, two months later
    c = mail(3, "RE: Kiosk lease", ME, [RAVI], 61, key="t:kiosk lease", in_reply_to="b@y")
    assert together(a, b, c)
    assert convs(a, b, c)[0] == "c:aa"                      # named after its first email's index


def test_a_reply_whose_id_leads_nowhere_by_its_references():
    a = mail(1, "Kiosk lease", ME, [RAVI], key="c:aa", message_id="a@x")
    b = mail(2, "Your kiosk (was: Kiosk lease)", RAVI, [ME], 1, in_reply_to="lost@z", references=("lost@z", "a@x"))
    assert not together(a, b)                               # a subject of its own and no RE:
    assert together(a, mail(2, "RE: Your kiosk", RAVI, [ME], 1, in_reply_to="lost@z", references=("lost@z", "a@x")))


def test_references_are_read_from_folded_headers():
    raw = "Received: x\r\nReferences: <One@A>\r\n\t<two@B>\r\n <three@c>\r\nSubject: Hi <four@d>\r\n"
    assert conversations.references(raw) == ("three@c", "two@b", "one@a") and conversations.references("Subject: x") == ()
    assert conversations.message_id(" <One@A> ") == "one@a"


@pytest.mark.parametrize("subject", ["Charged twice", "RE: Charged twice", "Resume"])
def test_a_reply_without_any_id_by_who_wrote_to_whom(subject):
    """The owner and one firm: nobody else is in it, and the subject may say nothing."""
    assert together(mail(1, subject, ME, [RAVI]), mail(2, "Re: " + subject, RAVI, [ME], 1), mail(3, "RE: Re: " + subject, ME, [RAVI], 2))


def test_a_forward_of_what_was_received():
    assert together(mail(1, "Kiosk lease", RAVI, [ME]), mail(2, "FW: Kiosk lease", ME, [RHEA], 2))


def test_two_reminders_of_one_invoice_number():
    assert together(mail(1, "Invoice 2207 is open", RHEA, [RAVI]), mail(2, "Invoice 2207 is open", RHEA, [RAVI], 20))


# ------------------------------------------------------------------------------------------------------------ what does not
def test_one_subject_from_different_people_is_no_conversation():
    assert len(set(convs(mail(1, "Invoice", RAVI, [ME]), mail(2, "Invoice", OMAR, [ME], 1), mail(3, "Invoice", RHEA, [ME], 2)))) == 3


def test_a_reply_goes_to_the_one_it_answers():
    a, b = mail(1, "Invoice", RAVI, [ME]), mail(2, "Invoice", OMAR, [ME], 1)
    x, y = mail(3, "RE: Invoice", ME, [RAVI], 2), mail(4, "RE: Invoice", ME, [OMAR], 2)
    got = convs(a, b, x, y)
    assert got[0] == got[2] != got[1] == got[3]


def test_the_same_subject_every_week_is_no_conversation():
    weeks = [mail(k + 1, "Timesheet", RAVI, [RHEA], 7 * k) for k in range(6)]
    assert len(set(convs(*weeks))) == 6
    many = [mail(k + 1, "Timesheet", RAVI, [RHEA], 7 * k) for k in range(30)] + [mail(99, "RE: Timesheet", RHEA, [RAVI], 7 * 29 + 1)]
    got = convs(*many)
    assert got[-1] == got[-2] and len(set(got)) == 30       # the reply to the last week's alone


def test_forwards_of_a_monthly_notice_are_not_one():
    assert not together(mail(1, "FW: Payment notification", ME, [RHEA]), mail(2, "FW: Payment notification", ME, [RHEA], 28))


def test_a_new_subject_begins_anew_though_reply_was_pressed():
    a = mail(1, "Kiosk lease", RAVI, [ME], message_id="a@x")
    assert not together(a, mail(2, "Lunch on Friday?", ME, [RAVI], 90, in_reply_to="a@x"))


def test_too_long_ago_to_be_answered():
    assert not together(mail(1, "Price list", RAVI, [ME]), mail(2, "RE: Price list", ME, [RAVI], 200))


def test_a_colleague_ties_nothing_together_under_a_subject_that_says_nothing():
    pal = "pal@bluepeak.test"
    a, b = mail(1, "Resume", RAVI, [ME, pal]), mail(2, "Resume", OMAR, [ME, pal], 1)
    assert not together(a, b, colleague=lambda p: p == pal)


def test_an_email_that_names_itself_or_nobody():
    a = mail(1, "", None, [], message_id="a@x", in_reply_to="a@x")
    assert convs(a, mail(2, "", None, []))[0] == "i:1"


# ------------------------------------------------------------------------------------------------------------ what the assistant is told
SHOP, BUYER = ("Bluepeak Shop", "billing@bluepeak.test"), OWNER


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mb = Mailbox(tmp_path_factory.mktemp("later") / "mb")
    first = mb.mail("Charged twice", "You took the money for August twice, see receipts BP-108 and BP-199.", sender=BUYER, to=[SHOP], date="2025-08-06T10:00:00Z")
    reply = mb.mail("RE: Charged twice", "Sorry about that! We have paid back $13.99.", sender=SHOP, date="2025-08-07T10:00:00Z")
    pledge = mb.mail("Pledges", "Here is the list.", sender=("Rhea Castellan", RHEA), date="2025-05-01T10:00:00Z",
                     files=[("Pledges.csv", "csv", b"Donor,Pledged\nKenji Sato,600\nPriya Nair,300\nOmar Haddad,250\n")])
    out = mb.mail("My pledge", "I cannot keep my pledge. Kenji Sato", sender=("Kenji Sato", "kenji@mail.test"), date="2025-06-01T10:00:00Z")
    fine = mb.mail("RE: My pledge", "No matter, it is crossed out.", sender=BUYER, to=[("Kenji Sato", "kenji@mail.test")], date="2025-06-02T10:00:00Z")
    return mb.build(), dict(first=first, reply=reply, pledge=pledge, out=out, fine=fine)


@pytest.fixture()
def box(built):
    conn = indexdb.open_mail(built[0])
    yield askagent.Mailbox(conn, askagent.sizes(True, 60_000, 6_000))
    conn.close()


@pytest.mark.agent
def test_the_reply_that_settles_it_is_told_with_the_email_that_asks(box, built):
    ids = built[1]
    out = box.run(askagent._normal({"step": "search", "query": "BP-108"}))
    assert f"after #{ids['first']}: #{ids['reply']} 2025-08-07" in out and "paid back $13.99" in out and any("settles it" in n for n in box.app)
    out = box.run(askagent._normal({"step": "read", "ids": [ids["first"]]}))
    assert "Later in the same conversation, not opened" in out and "paid back $13.99" in out


@pytest.mark.agent
def test_nothing_is_said_of_a_later_email_that_is_there_already(box, built):
    ids = built[1]
    assert "Later in the same" not in box.run(askagent._normal({"step": "search", "query": "charged twice"}))
    box.run(askagent._normal({"step": "read", "ids": [ids["first"], ids["reply"]]}))
    assert "Later in the same" not in box.run(askagent._normal({"step": "search", "query": "BP-108"}))


@pytest.mark.agent
def test_a_file_is_told_of_the_newer_email_and_of_the_answer_to_it(box, built):
    out = box.run(askagent._normal({"step": "search", "query": "pledges"}))
    att = min(box.atts)
    out = box.run(askagent._normal({"step": "read_file", "ids": [att]}))
    assert "cannot keep my pledge" in out and "then #" in out and "crossed out" in out
