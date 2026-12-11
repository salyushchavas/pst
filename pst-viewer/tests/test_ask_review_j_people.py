"""Review round J, group A step 2: our own people on a public mail domain (J-A3), header recruiters read per
email and review entries hidden only by code values read for the same email (J-A4)."""
import types
from datetime import date

from conftest import make_plan
from test_ask_table import Builder, ask, cell, page  # noqa: F401 (ask is a fixture)
from test_ask_verify import header, make_ctx, row, run
from pstviewer import verify
from pstviewer.askstore import Fact
from pstviewer.textutil import name_key, norm

GMAIL_OWNER = "dana.acmetalent@gmail.com"
NIKHIL = {1: {"name": "Nikhil Varmaan", "name_key": "nikhil varmaan", "emails": [], "phones": [], "blob": None}}


def _gmail_owner_ctx(plan=None):
    """The owner works from a gmail address (preindex stores owner_domain "gmail.com"); so do the vendor
    contact and the candidate."""
    ctx = make_ctx([{"e": 3, "date": date(2024, 2, 10), "doc_type": "submission", "blocks": [
        ("header", header("Rhea Castellan <rhea.castellan@gmail.com>", f"Dana Whitfield <{GMAIL_OWNER}>",
                          "Java req - Nikhil Varmaan", when="2024-02-10 09:00")),
        ("text", "Hi Dana, please submit Nikhil Varmaan (nikhil.varmaan@gmail.com) for the Java role at "
                 "Northwind Bank."),
        ("signature", "Rhea Castellan\nBluepeak Systems\nrhea.castellan@gmail.com"),
    ]}], candidates=NIKHIL, plan=plan)
    ctx.owner_email, ctx.owner_domain = GMAIL_OWNER, "gmail.com"
    return ctx


def test_gmail_vendor_contact_is_not_our_own_person_when_the_owner_uses_gmail():
    facts = run(_gmail_owner_ctx(), row("Nikhil Varmaan", "E3.B1",
                                        ("vendor_contact_name", "Rhea Castellan", "E3.B2"),
                                        ("vendor_contact_email", "rhea.castellan@gmail.com", "E3.B2"),
                                        ("candidate_email", "nikhil.varmaan@gmail.com", "E3.B1")))
    got = {f.field: f for f in facts if f.origin == "ai"}
    for fld in ("vendor_contact_name", "vendor_contact_email", "candidate_email"):
        assert got[fld].verdict in verify.VERIFIED, (fld, got[fld].verdict, got[fld].note)


def test_the_gmail_owners_own_address_and_name_are_still_ours():
    facts = run(_gmail_owner_ctx(), row("Nikhil Varmaan", "E3.B1",
                                        ("vendor_contact_name", "Dana Whitfield", "E3.B0"),
                                        ("vendor_contact_email", GMAIL_OWNER, "E3.B0")))
    for f in facts:
        if f.field.startswith("vendor_contact"):
            assert f.verdict == "bad_value" and verify.reason(f) == verify._OWN_PERSON


def test_gmail_owner_header_recruiter_is_the_owner_never_the_gmail_vendor():
    plan = make_plan(skills=["java"], columns=[("candidate_name", "Candidate"), ("recruiter_name", "Recruiter")])
    facts = run(_gmail_owner_ctx(plan), row("Nikhil Varmaan", "E3.B1", ("technology", "Java", "E3.B1")))
    rec = {f.field: f.value for f in facts if f.origin == "header" and f.field.startswith("recruiter")}
    assert rec == {"recruiter_name": "Dana Whitfield", "recruiter_email": GMAIL_OWNER}


# ------------------------------------------------------------------------------------------------- table (I6)
def _hdr(store, b, about, item, field, value):
    """A header fact as verify._header_facts stores it: one per row and email."""
    store.add_facts([Fact(fact_id=None, task_id=1, unit_id=b.items[item], grp=f"hdr:{item}",
                          row_key=name_key(about), about=about, field=field, value=value,
                          value_norm=norm(value) if field == "recruiter_name" else value.lower(),
                          cite=f"E{item}.B0", block_id=f"E{item}.B0", item_id=item, blob=None, quote=value,
                          q_start=0, q_end=len(value), verdict="ok", origin="header", round=1)])


def _two_submissions(new_ask, kind, ai=None):
    """Nikhil submitted to Northwind (item 10, Feb, header recruiter Dana Whitfield) and later to Contoso (item 5,
    Mar, header recruiter Mike Rowe): Northwind's "hdr:10" sorts before Contoso's "hdr:5"."""
    _, store = new_ask("each submission of Nikhil with recruiter")
    store.save_plan(make_plan(row_kind=kind, events=["submitted"], event_filter_required=True,
                              columns=[("candidate_name", "Candidate"), ("event", "Event"),
                                       ("event_date", "Date"), ("end_client", "Client"),
                                       ("recruiter_name", "Recruiter")]))
    b = Builder(store)
    b.conv("t:submission - nikhil - northwind#1", [(10, "2024-02-02")])
    b.conv("t:submission - nikhil - contoso#1", [(5, "2024-03-04")])
    b.group(10, "Nikhil Varmaan", event="submitted", event_date="02/02/2024", end_client="Northwind Bank",
            candidate_email="nikhil@freemail.test")
    g5 = b.group(5, "Nikhil Varmaan", event="submitted", event_date="03/04/2024", end_client="Contoso Health",
                 candidate_email="nikhil@freemail.test")
    _hdr(store, b, "Nikhil Varmaan", 10, "recruiter_name", "Dana Whitfield")
    _hdr(store, b, "Nikhil Varmaan", 5, "recruiter_name", "Mike Rowe")
    if ai:
        b.unverified(5, "Nikhil Varmaan", "recruiter_name", ai, "far", grp=g5)
    return store


def test_each_event_row_shows_its_own_emails_header_recruiter(new_ask):
    store = _two_submissions(new_ask, "event")
    got = {cell(r, "end_client")["v"]: cell(r, "recruiter_name") for r in page(store)["rows"]}
    assert (got["Northwind Bank"]["v"], got["Northwind Bank"]["flag"]) == ("Dana Whitfield", "ok")
    assert (got["Contoso Health"]["v"], got["Contoso Health"]["flag"]) == ("Mike Rowe", "ok")


def test_a_person_row_marks_another_conversations_header_recruiter(new_ask):
    """One row per person: the winning (Contoso) conversation's recruiter is the row's own."""
    store = _two_submissions(new_ask, "candidate")
    [r] = page(store)["rows"]
    assert (cell(r, "recruiter_name")["v"], cell(r, "recruiter_name")["flag"]) == ("Mike Rowe", "ok")


def test_another_emails_header_recruiter_never_hides_an_unchecked_ai_recruiter(new_ask):
    for kind in ("event", "candidate"):
        store = _two_submissions(new_ask, kind, ai="Dana Whitfield")
        rev = [(e["field"], e["value"]) for e in page(store, "review")["rows"]]
        assert ("recruiter_name", "Dana Whitfield") in rev, kind


def test_the_same_emails_header_recruiter_still_hides_the_same_ai_value(new_ask):
    store = _two_submissions(new_ask, "event", ai="Mike Rowe")
    assert not [e for e in page(store, "review")["rows"] if e["field"] == "recruiter_name"]


def test_a_resume_skill_never_hides_an_unchecked_job_technology(ask):
    """"Java placements": the start email's checked technology is Selenium; the AI's "Java" for the job is weak
    and her resume lists Java. The row is Outside and must keep the Java hint in Needs review."""
    store, b = ask()
    b.conv("t:start - ines#1", [(7, "2024-03-15")])
    g = b.group(7, "Ines Valcourt", event="start", event_date="03/18/2024", end_client="Northwind Bank",
                technology="Selenium")
    b.code("Ines Valcourt", "technology", "Java", "resume", 3)
    b.unverified(7, "Ines Valcourt", "technology", "Java", "weak", grp=g)
    assert [cell(r, "candidate_name")["v"] for r in page(store, "outside")["rows"]] == ["Ines Valcourt"]
    assert ("technology", "Java") in [(e["field"], e["value"]) for e in page(store, "review")["rows"]]


def test_a_public_mail_domain_is_never_the_owners_company():
    """An owner on gmail.com: a value "Gmail" is not "our own company"; a real company named by the owner still is."""
    ctx = types.SimpleNamespace(owner_domain="gmail.com", owner_names=["Acme Talent"])
    assert not verify._own_company("Gmail", ctx)
    assert verify._own_company("Acme Talent Inc", ctx)
    ctx2 = types.SimpleNamespace(owner_domain="acmetalentco.com", owner_names=[])
    assert verify._own_company("Acmetalentco", ctx2)
