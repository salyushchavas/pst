"""Review round K, follow-ups: wordings the strict date rule (K-A1) turned away although they state the event's own
date, the public-mail-domain helper used everywhere (K-B3), and times written like dates ("10/15 AM")."""
from datetime import date

import pytest

from test_ask_review_j_dates import _date_fact
from test_ask_review_k_dates import _kept
from pstviewer import classify, table, textutil, verify


@pytest.mark.parametrize("ev,field,line,want", [
    ("interview", "event_date", "Nikhil Varmaan's client interview is scheduled for 02/19/2024.", "2024-02-19"),
    ("interview", "event_date", "Nikhil Varmaan's final interview is scheduled on 02/19/2024.", "2024-02-19"),
    ("interview", "event_date", "Interview scheduled for Nikhil Varmaan via Teams on 02/19/2024.", "2024-02-19"),
    ("start", "start_date", "Nikhil Varmaan's start date will be 03/11/2024.", "2024-03-11"),
    ("start", "start_date", "Nikhil Varmaan's start date has been confirmed as 03/11/2024.", "2024-03-11"),
    ("start", "start_date", "Start date for Nikhil Varmaan confirmed: 03/11/2024.", "2024-03-11"),
])
def test_plain_wordings_of_the_events_own_date_are_read(ev, field, line, want):
    f = _date_fact(ev, line, field=field)
    assert f.verdict == "ok_near" and f.value_norm == want and f.note == verify.STATED_DATE, (f.value, f.note)
    assert table._check_of(f) == "ok_read"


@pytest.mark.parametrize("ev,field,line", [
    ("interview", "event_date", "Nikhil Varmaan's manager interview is scheduled for 02/19/2024."),
    ("interview", "event_date", "Nikhil Varmaan's replacement interview is scheduled for 02/19/2024."),
    ("start", "start_date", "Nikhil Varmaan's start date will be moved to 03/11/2024."),
    ("start", "start_date", "Nikhil Varmaan's start date will be confirmed after 03/11/2024."),
    ("interview", "event_date", "Interview scheduled for Nikhil Varmaan was 02/09/2024; second round TBD."),
])
def test_owned_roles_moves_and_doubts_still_keep_the_sent_date(ev, field, line):
    _kept(_date_fact(ev, line, field=field))


@pytest.mark.parametrize("text", ["at 10/15 AM", "10/15 am", "10/15 a.m.", "11/30 PST", "3/11 est", "10/15 hrs"])
def test_a_time_written_like_a_date_is_no_date(text):
    assert textutil.dates_in(text, date(2024, 2, 16)) == []


@pytest.mark.parametrize("text,want", [("Monday 3/11", date(2024, 3, 11)), ("on 3/11.", date(2024, 3, 11)),
                                       ("03/11/2024 AM", date(2024, 3, 11)), ("3/11 start", date(2024, 3, 11))])
def test_real_dates_next_to_words_are_still_read(text, want):
    assert [d for _, _, d in textutil.dates_in(text, date(2024, 2, 16))] == [want]


@pytest.mark.parametrize("domain,public", [("gmail.com", True), ("hotmail.fr", True), ("outlook.de", True),
                                           ("yahoo.co.jp", True), ("gmail.de", True), ("acmetalentco.com", False),
                                           ("northwindbank.com", False), ("", False)])
def test_public_mail_domains_any_country(domain, public):
    assert classify.is_public_domain(domain) is public


def test_an_owner_on_a_country_free_mail_domain_has_no_company_name():
    import types
    ctx = types.SimpleNamespace(owner_domain="hotmail.fr", owner_names=[])
    assert not verify._own_company("Hotmail", ctx)


# ---- round L: the last review of the follow-ups
@pytest.mark.parametrize("ev,field,line", [
    ("interview", "event_date", "Interview scheduled for Nikhil Varmaan on 02/19/2024, shifted to Tue 2/20 PM."),
    ("interview", "event_date", "Interview scheduled for Nikhil Varmaan on 02/19/2024, client prefers 2/20 PM."),
    ("start", "start_date", "Nikhil Varmaan's start date will be confirmed on 02/20/2024."),
    ("end", "end_date", "Nikhil Varmaan's last day will be confirmed on 02/20/2024."),
    ("interview", "event_date", "Interview scheduled for Nikhil Varmaan will be confirmed on 02/19/2024."),
    ("start", "start_date", "Nikhil Varmaan's start date has been confirmed on 02/15/2024."),
    ("interview", "event_date", "Interview scheduled for Nikhil Varmaan for 1/2 hour."),
    ("start", "start_date", "Nikhil Varmaan's start date is 03/04/2024. The client now wants 03/11/2024."),
])
def test_moved_confirmed_on_and_second_dates_keep_the_sent_date(ev, field, line):
    _kept(_date_fact(ev, line, field=field))


@pytest.mark.parametrize("text", ["1/2 hour", "1/2 day", "3/4 hours", "2/3 minutes", "10/15 hours"])
def test_fractions_of_time_are_no_dates(text):
    assert textutil.dates_in(text, date(2024, 2, 16)) == []


@pytest.mark.parametrize("text,want", [
    ("3/11\nAM shift", [date(2024, 3, 11)]), ("start 3/11 HR will call", [date(2024, 3, 11)]),
    ("Available Mon 3/11 AM or Tue 3/12 PM", [date(2024, 3, 11), date(2024, 3, 12)]),
])
def test_dates_before_a_new_line_hr_or_after_a_weekday_are_read(text, want):
    assert [d for _, _, d in textutil.dates_in(text, date(2024, 2, 16))] == want


def test_all_dates_in_counts_times_too():
    assert [d for _, _, d in textutil.all_dates_in("on 02/19/2024, moved to 2/20 PM", date(2024, 2, 16))] == \
        [date(2024, 2, 19), date(2024, 2, 20)]


@pytest.mark.parametrize("domain", ["live.io", "live.tv", "live.ai", "live.me", "outlook.ai", "msn.tv"])
def test_other_two_letter_endings_are_not_public_mail(domain):
    assert not classify.is_public_domain(domain)
