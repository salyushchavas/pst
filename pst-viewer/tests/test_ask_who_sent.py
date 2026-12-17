"""'Who sent or received everything' lists the emails, each with its sender and recipients, never the people list."""
from datetime import date

import pytest

from pstviewer import askplan

ALL_MAIL = ["who sent or received everything", "who sent and who received every email",
            "show me who sent and who received each email", "senders and recipients of all mails",
            "everyone who sent or received mail", "who received the emails"]


@pytest.mark.parametrize("q", ALL_MAIL)
def test_who_sent_everything_lists_every_email(q):
    plan = askplan.quick_route(q)
    assert plan is not None and plan.route == "mails"
    assert plan.person is None and not plan.extra_terms and plan.direction == "any"
    keys = [c["key"] for c in plan.columns]
    assert {"from", "to", "cc", "date", "subject"} <= set(keys)
    assert not next(c for c in plan.columns if c["key"] == "cc")["hidden"]


@pytest.mark.parametrize("q", ["everyone we emailed", "everyone in this mailbox", "list all contacts", "all vendors"])
def test_people_lists_stay_people_lists(q):
    assert askplan.quick_route(q).route == "directory"


def test_narrow_who_sent_goes_to_the_planner():
    assert askplan.quick_route("who sent the offer letter to Ravi Kumar") is None


def test_planner_directory_for_who_sent_becomes_the_email_list():
    data = {"route": "directory", "row_kind": "candidate", "columns": [], "skills": [], "events": [],
            "extra_terms": ["offer", "letter"], "person": None, "company": None}
    plan = askplan.validate(data, "who sent and received the offer letters", {}, date(2026, 12, 16))
    assert plan.route == "mails" and "offer" in plan.extra_terms
    assert not next(c for c in plan.columns if c["key"] == "cc")["hidden"]
    plan = askplan.validate(dict(data, extra_terms=[]), "everyone in this mailbox", {}, date(2026, 12, 16))
    assert plan.route == "directory"


def test_a_plain_email_list_keeps_cc_folded():
    plan = askplan.quick_route("list all emails")
    assert next(c for c in plan.columns if c["key"] == "cc")["hidden"]
