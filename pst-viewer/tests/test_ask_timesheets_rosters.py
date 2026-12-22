"""A timesheet or invoice proves a consultant works at the client (a placement, never a start), and a wide roster
row keeps its email and phone (they sit at its far end)."""

from __future__ import annotations

from pstviewer import askplan, cues, funnel, units, verify


def test_a_wide_roster_row_keeps_its_email_and_phone():
    row = " | ".join([f"Notes: {'long remark ' * 80}", "Consultant: Kavya Raghunathan", "Client: Northwind Bank",
                      "Email: kavya.r@example.test", "Phone: (555) 201-7788"])
    fitted = units.fit_row(row)
    assert len(fitted) <= units.ROW_CHARS
    assert "kavya.r@example.test" in fitted and "(555) 201-7788" in fitted
    assert units.fit_row("Name: Ravi Kumar | Phone: 555-201-7788") == "Name: Ravi Kumar | Phone: 555-201-7788"


def test_a_title_line_above_the_header_is_kept_as_text_not_used_as_the_header():
    # Changed on purpose (stage 1 spreadsheets): the title line used to be dropped; every non-empty row of a
    # sheet is now kept, a row outside the table as its own text line (it often names the month or status).
    text = "Active consultants June 2024 |  | \nName | Client | Email\nRavi Kumar | Bluepeak | ravi@example.test"
    assert units._tracker_lines(text) == ["Active consultants June 2024",
                                          "Name: Ravi Kumar | Client: Bluepeak | Email: ravi@example.test"]
    assert units._tracker_lines("Name\nRavi Kumar") == ["Name: Ravi Kumar"]     # a one-column sheet


def test_a_timesheet_proves_working_not_a_start():
    text = "Please find attached the approved timesheet for Kavya Raghunathan, week ending 06/14/2024."
    assert cues.event_cue_ok("working", text, "timesheet_invoice")
    assert not cues.event_cue_ok("start", text, "timesheet_invoice")
    assert not cues.event_cue_ok("working", "Weekly timesheets are required for this role.", "requirement")
    assert "working" in cues.PLACED_OR_WORKING and "working" not in cues.PLACED_EVENTS
    assert cues.EVENT_RANK["placed"] > cues.EVENT_RANK["working"] > cues.EVENT_RANK["offer_accepted"]
    assert verify.norm_event("Timesheet") == "working"


def test_placed_searches_timesheets_and_invoices():
    evs, docs = funnel.event_targets(["placed"])
    assert "working" in evs and "timesheet_invoice" in docs
    evs, docs = funnel.event_targets(["start"])
    assert "working" not in evs
    assert ("working",) in [e for _, e in askplan._RULE_EVENTS]
