"""Review round K, group B: which email's header recruiter a row shows (K-B1, K-B2) and free mail domains that are
no company (K-B3)."""
from datetime import date

import pytest

from conftest import make_plan
from test_ask_review_j_people import _hdr
from test_ask_table import Builder, cell, page
from test_ask_verify import header, make_ctx, row, run
from pstviewer import classify, table

NIKHIL = {1: {"name": "Nikhil Varmaan", "name_key": "nikhil varmaan", "emails": [], "phones": [], "blob": None}}


# ------------------------------------------------------------------------- K-B1: the winning email's recruiter
def _sub_then_offer(new_ask, kind, sub_id, offer_id):
    """One conversation: the Feb 2 submission (header recruiter Dana) and the Mar 4 offer (header recruiter Mike)."""
    _, store = new_ask("Nikhil with recruiter")
    store.save_plan(make_plan(row_kind=kind, events=["submitted", "offer"], event_filter_required=True,
                              columns=[("candidate_name", "Candidate"), ("event", "Event"), ("event_date", "Date"),
                                       ("recruiter_name", "Recruiter")]))
    b = Builder(store)
    b.conv("t:nikhil - northwind#1", [(sub_id, "2024-02-02"), (offer_id, "2024-03-04")])
    b.group(sub_id, "Nikhil Varmaan", event="submitted", event_date="02/02/2024")
    b.group(offer_id, "Nikhil Varmaan", event="offer", event_date="03/04/2024")
    _hdr(store, b, "Nikhil Varmaan", sub_id, "recruiter_name", "Dana Whitfield")
    _hdr(store, b, "Nikhil Varmaan", offer_id, "recruiter_name", "Mike Rowe")
    return store


@pytest.mark.parametrize("sub_id,offer_id", [(10, 5), (5, 10), (105, 210), (210, 105)])
@pytest.mark.parametrize("kind", ["candidate", "event"])
def test_the_offer_row_shows_the_offer_emails_recruiter_whatever_the_item_ids(new_ask, kind, sub_id, offer_id):
    store = _sub_then_offer(new_ask, kind, sub_id, offer_id)
    [r] = [r for r in page(store)["rows"] if cell(r, "event")["v"] == "Offer"]
    rec = cell(r, "recruiter_name")
    assert (rec["v"], rec["flag"]) == ("Mike Rowe", "ok")
    assert rec["also"], "the submission's recruiter is still also seen"


def test_without_a_header_on_the_winning_email_the_newest_email_of_its_conversation_gives_the_recruiter(new_ask):
    """Submission (item 20, Feb 2, Dana), interview (item 3, Feb 20, Mike), offer (item 9, Mar 4, no header):
    the newer email wins by its date, not by its id."""
    _, store = new_ask("Nikhil with recruiter")
    store.save_plan(make_plan(row_kind="candidate", events=["submitted", "interview", "offer"],
                              event_filter_required=True,
                              columns=[("candidate_name", "Candidate"), ("event", "Event"),
                                       ("recruiter_name", "Recruiter")]))
    b = Builder(store)
    b.conv("t:nikhil - northwind#1", [(20, "2024-02-02"), (3, "2024-02-20"), (9, "2024-03-04")])
    b.group(20, "Nikhil Varmaan", event="submitted", event_date="02/02/2024")
    b.group(3, "Nikhil Varmaan", event="interview", event_date="02/20/2024")
    b.group(9, "Nikhil Varmaan", event="offer", event_date="03/04/2024")
    _hdr(store, b, "Nikhil Varmaan", 20, "recruiter_name", "Dana Whitfield")
    _hdr(store, b, "Nikhil Varmaan", 3, "recruiter_name", "Mike Rowe")
    [r] = page(store)["rows"]
    assert cell(r, "event")["v"] == "Offer"
    assert (cell(r, "recruiter_name")["v"], cell(r, "recruiter_name")["flag"]) == ("Mike Rowe", "ok")


def test_code_facts_join_a_row_in_numeric_item_order():
    """'hdr:10' sorts before 'hdr:5' as text; the bundles are walked by item id."""
    class F:
        def __init__(self, item):
            self.grp, self.row_key, self.item_id, self.origin = f"hdr:{item}", "nikhil varmaan", item, "header"
            self.field, self.value_norm = "recruiter_name", str(item)

    g = table._Group("1:0")
    g.row_key, g.about, g.items = "nikhil varmaan", "Nikhil Varmaan", {5, 10}
    out = table._attach_code([F(10), F(5)], [[g]])
    assert [f.item_id for f in out[0]] == [5, 10]


# ------------------------------------------------- K-B2: the winning conversation's code value before another's AI
def test_the_winning_conversations_header_recruiter_beats_another_conversations_ai_recruiter(new_ask):
    _, store = new_ask("Nikhil with recruiter")
    store.save_plan(make_plan(row_kind="candidate", events=["submitted"], event_filter_required=True,
                              columns=[("candidate_name", "Candidate"), ("end_client", "Client"),
                                       ("recruiter_name", "Recruiter")]))
    b = Builder(store)
    b.conv("t:submission - nikhil - northwind#1", [(10, "2024-02-02")])
    b.conv("t:submission - nikhil - contoso#1", [(5, "2024-03-04")])
    b.group(10, "Nikhil Varmaan", event="submitted", event_date="02/02/2024", end_client="Northwind Bank",
            candidate_email="nikhil@freemail.test", recruiter_name="Dana Whitfield")
    b.group(5, "Nikhil Varmaan", event="submitted", event_date="03/04/2024", end_client="Contoso Health",
            candidate_email="nikhil@freemail.test")
    _hdr(store, b, "Nikhil Varmaan", 5, "recruiter_name", "Mike Rowe")
    [r] = page(store)["rows"]
    rec = cell(r, "recruiter_name")
    assert cell(r, "end_client")["v"] == "Contoso Health"
    assert (rec["v"], rec["flag"]) == ("Mike Rowe", "ok")
    assert len(rec["also"]) == 1, "Dana Whitfield (Northwind) is still shown as also seen"


def test_another_conversations_ai_recruiter_is_still_used_when_the_winning_one_has_none(new_ask):
    _, store = new_ask("Nikhil with recruiter")
    store.save_plan(make_plan(row_kind="candidate", events=["submitted"], event_filter_required=True,
                              columns=[("candidate_name", "Candidate"), ("recruiter_name", "Recruiter")]))
    b = Builder(store)
    b.conv("t:submission - nikhil - northwind#1", [(10, "2024-02-02")])
    b.conv("t:submission - nikhil - contoso#1", [(5, "2024-03-04")])
    b.group(10, "Nikhil Varmaan", event="submitted", event_date="02/02/2024",
            candidate_email="nikhil@freemail.test", recruiter_name="Dana Whitfield")
    b.group(5, "Nikhil Varmaan", event="submitted", event_date="03/04/2024", candidate_email="nikhil@freemail.test")
    [r] = page(store)["rows"]
    assert (cell(r, "recruiter_name")["v"], cell(r, "recruiter_name")["flag"]) == ("Dana Whitfield", "from_other")


# ----------------------------------------------------------------------- K-B3: free mail domains are no company
@pytest.mark.parametrize("dom", ["ymail.com", "rocketmail.com", "yahoo.in", "yahoo.ca", "yahoo.co.uk", "yahoo.com.au",
                                 "outlook.in", "hotmail.co.in", "hotmail.co.uk", "hotmail.ca", "live.in", "live.co.uk",
                                 "live.ca", "googlemail.com", "pm.me", "protonmail.ch", "proton.me", "zohomail.com",
                                 "zohomail.in", "fastmail.com", "hey.com", "aim.com", "gmx.net", "gmx.com", "web.de",
                                 "comcast.net", "verizon.net", "att.net", "sbcglobal.net", "rediffmail.com",
                                 "gmail.de", "yahoo.co.jp", "hotmail.com.br", "outlook.fr", "msn.in", "Live.Com"])
def test_free_mail_domains_are_public(dom):
    assert classify.is_public_domain(dom)


@pytest.mark.parametrize("dom", ["acmetalent.com", "mygmail.com", "gmailx.com", "outlook.acme.com", "yahoo-jobs.com",
                                 "", None])
def test_company_domains_are_not_public(dom):
    assert not classify.is_public_domain(dom)


@pytest.mark.parametrize("dom", ["ymail.com", "outlook.in", "hotmail.co.in", "yahoo.in"])
def test_an_owner_on_a_free_domain_never_claims_the_vendor_on_it(dom):
    """The gmail-owner case of J-A3 on other free domains: the vendor is not the header recruiter, and the vendor
    contact and the candidate's address on the same domain are not "our own"."""
    owner = f"dana.acmetalent@{dom}"
    plan = make_plan(skills=["java"], columns=[("candidate_name", "Candidate"), ("recruiter_name", "Recruiter")])
    ctx = make_ctx([{"e": 3, "date": date(2024, 2, 10), "doc_type": "submission", "blocks": [
        ("header", header(f"Rhea Castellan <rhea.castellan@{dom}>", f"Dana Whitfield <{owner}>",
                          "Java req - Nikhil Varmaan", when="2024-02-10 09:00")),
        ("text", f"Hi Dana, please submit Nikhil Varmaan (nikhil.varmaan@{dom}) for the Java role at Northwind Bank."),
        ("signature", f"Rhea Castellan\nBluepeak Systems\nrhea.castellan@{dom}"),
    ]}], candidates=NIKHIL, plan=plan)
    ctx.owner_email, ctx.owner_domain = owner, dom
    facts = run(ctx, row("Nikhil Varmaan", "E3.B1", ("technology", "Java", "E3.B1"),
                         ("vendor_contact_name", "Rhea Castellan", "E3.B2"),
                         ("candidate_email", f"nikhil.varmaan@{dom}", "E3.B1")))
    rec = {f.field: f.value for f in facts if f.origin == "header" and f.field.startswith("recruiter")}
    assert rec == {"recruiter_name": "Dana Whitfield", "recruiter_email": owner}
    ai = {f.field: f.verdict for f in facts if f.origin == "ai"}
    assert ai["vendor_contact_name"] == "ok" and ai["candidate_email"] == "ok", ai
