"""Every column a request lists is shown, whether PLAN or the simple rules read the request."""
from datetime import date

import pytest

from pstviewer import askplan

TODAY = date(2026, 12, 11)
STATS = {"date_from": "2022-01-03", "date_to": "2024-06-28", "companies": []}
LIST = "For every candidate placed: name, email, phone, vendor, client, rate, start date"


def _shown(plan):
    return [c["field"] for c in plan.columns if not c["hidden"]]


@pytest.mark.parametrize("text,fields", [
    (LIST, ["candidate_name", "candidate_email", "candidate_phone", "vendor", "end_client", "rate", "start_date"]),
    ("Java placements with recruiter email, vendor contact and the latest email date",
     ["recruiter_email", "vendor_contact_name", "last_email"]),
    ("submissions: implementation partner / end client, bill rate, visa", ["implementation_partner", "end_client",
                                                                          "rate", "work_authorization"]),
    ("placements at a client in 2024", []),          # one word is not a list of columns
    ("Java placements from the emails", []),         # "the emails" is where to look, not a column
    ("", []),
])
def test_named_fields(text, fields):
    assert askplan.named_fields(text) == fields


def test_rules_plan_shows_every_named_column():
    plan = askplan.rules_plan(LIST, TODAY, STATS)
    assert _shown(plan) == ["candidate_name", "candidate_email", "candidate_phone", "vendor", "end_client", "rate",
                            "start_date"]


def test_rules_plan_leads_with_the_name():
    plan = askplan.rules_plan("Java placements by vendor and client", TODAY, STATS)
    assert _shown(plan) == ["candidate_name", "vendor", "end_client"]


def test_rules_plan_without_a_list_keeps_the_defaults():
    plan = askplan.rules_plan("Java placements in 2024", TODAY, STATS)
    assert _shown(plan) == list(askplan.DEFAULT_COLUMNS["candidate"])


def test_plan_that_left_a_named_column_out_gets_it_back():
    data = {"route": "table", "row_kind": "placement", "events": ["placed"], "date_meaning": "event",
            "columns": [{"field": "candidate_name", "label": "Candidate"}, {"field": "vendor", "label": "Vendor"},
                        {"field": "end_client", "label": "Client"}, {"field": "rate", "label": "Rate"}],
            "assumptions": []}
    plan = askplan.validate(data, LIST, STATS, TODAY)
    shown = _shown(plan)
    assert shown[:4] == ["candidate_name", "vendor", "end_client", "rate"]      # PLAN's order and labels kept
    assert set(shown[4:]) == {"candidate_email", "candidate_phone", "start_date"}
    assert next(c for c in plan.columns if c["field"] == "end_client")["label"] == "Client"


@pytest.mark.parametrize("said", [True, False, None])
def test_event_filter_is_a_rule_not_plans_say(said):
    """The same question read twice got event_filter_required true once and false once; it decides which
    conversations are searched, so it follows the events named, whatever PLAN says."""
    data = {"route": "table", "row_kind": "event", "events": ["submitted", "placed"], "date_meaning": "event",
            "event_filter_required": said, "columns": [], "assumptions": []}
    assert askplan.validate(data, LIST, STATS, TODAY).event_filter_required is True
    data["events"] = []
    assert askplan.validate(data, "every candidate with a Java resume", STATS, TODAY).event_filter_required is False
