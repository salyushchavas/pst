"""cues (spec 4.1.4): strong and weak cues, requirement starts never count, doc types, name_like."""
import sqlite3

import pytest

from pstviewer import cues
from pstviewer.textutil import split_quoted


def _mail(s, item_id: int) -> tuple[str, str]:
    """(subject, own text) of a synthetic item."""
    con = sqlite3.connect(s.db_path)
    try:
        subject, body = con.execute("SELECT subject, body_text FROM items WHERE id=?", (item_id,)).fetchone()
    finally:
        con.close()
    return subject or "", split_quoted(body or "")[0]


# ---------------------------------------------------------------------------------------------- constants
def test_event_constants():
    assert cues.EVENTS[-1] == "other" and "offer_accepted" in cues.EVENTS
    assert cues.PLACED_EVENTS == frozenset({"offer_accepted", "placed", "start"})
    assert cues.EVENT_RANK["start"] > cues.EVENT_RANK["placed"] > cues.EVENT_RANK["offer_accepted"] \
        > cues.EVENT_RANK["offer"] > cues.EVENT_RANK["interview"] > cues.EVENT_RANK["submitted"]
    assert cues.PLACEMENT_TYPES == frozenset({"offer", "onboarding", "po_sow", "start_confirmation"})
    assert cues.EVENT_DOC_TYPES["placed"] >= cues.PLACEMENT_TYPES
    assert cues.EVENT_DOC_TYPES["submitted"] >= {"submission", "rtr"}


# ---------------------------------------------------------------------------------------------- cues
@pytest.mark.parametrize("text,event", [
    ("Nikhil Varmaan has joined Northwind Bank today.", "start"),
    ("Start date confirmed: 03/11/2024.", "start"),
    ("Sneha onboarded at Northwind Bank on 03/11/2024.", "start"),
    ("DOJ 11-Mar.", "start"),
    ("PO issued for Nikhil.", "placed"),
    ("Priya accepted the offer this morning.", "offer_accepted"),
    ("Offer letter attached.", "offer"),
    ("Interview scheduled for Tuesday 10 AM.", "interview"),
    ("Please find attached resume of Ravi.", "submitted"),
    ("Her last day is Friday.", "end"),
    ("The client passed on this profile.", "rejected"),
    ("He backed out yesterday.", "withdrawn"),
])
def test_strong_cues(text, event):
    assert event in cues.cues_in(text)


def test_weak_cue_needs_a_confirming_word():
    assert "start" not in cues.cues_in("Start date: 03/11/2024.")
    assert "start" not in cues.cues_in("He is available to start with 2 weeks' notice.")
    assert "start" in cues.cues_in("Start date is now final: 03/11/2024.")


def test_event_cue_ok_never_proves_a_start_inside_a_requirement():
    text = "Requirement: Java Developer. Start date: 03/11/2024. Budget confirmed."
    assert not cues.event_cue_ok("start", text, "requirement")
    assert not cues.event_cue_ok("start", text, "hotlist")
    assert cues.event_cue_ok("start", "Nikhil has joined on 03/11/2024", "requirement")   # strong cue wins


def test_d11_requirement_start_date_is_not_a_start(synth_small):
    subject, own = _mail(synth_small, synth_small.truth["cases"]["D11"]["item"])
    assert "Start date" in own
    assert cues.doc_type_of(subject, own, newsletter=False) == "requirement"
    assert "start" not in cues.cues_in(own)
    assert not cues.event_cue_ok("start", own, "requirement")


def test_d12_available_to_start_is_not_a_start(synth_small):
    subject, own = _mail(synth_small, synth_small.truth["cases"]["D12"]["item"])
    assert "start" not in cues.cues_in(own)
    assert not cues.event_cue_ok("start", own, cues.doc_type_of(subject, own, newsletter=False))
    assert "submitted" in cues.cues_in(own)


def test_in1_indian_english_wordings_pass(synth_small):
    case = synth_small.truth["cases"]["IN1"]
    for item_id, want in case["doc_types"].items():
        subject, own = _mail(synth_small, int(item_id))
        assert "start" in cues.cues_in(own)
        assert cues.doc_type_of(subject, own, newsletter=False) == want
    sub_subject, sub_own = _mail(synth_small, case["items"][0])
    assert "submitted" in cues.cues_in(sub_own)          # "PFA resume"
    onboarded = _mail(synth_small, case["items"][-1])[1]
    assert "start" in cues.cues_in(onboarded)


def test_p10_placement_in_own_text_beats_submission_subject(synth_small):
    for item_id, want in synth_small.truth["cases"]["P10"]["expect_doc_type"].items():
        subject, own = _mail(synth_small, int(item_id))
        assert subject.lower().startswith("re: submission")
        assert cues.doc_type_of(subject, own, newsletter=False) == want


@pytest.mark.parametrize("subject,own,want", [
    ("Hotlist - available consultants", "Java, .NET, QA consultants available", "hotlist"),
    ("Requirement - Java Developer", "Looking for a Java developer.", "requirement"),
    ("Submission - Ravi Kumar - Java", "Please find the resume of Ravi Kumar.", "submission"),
    ("RTR", "Please sign the right to represent.", "rtr"),
    ("Interview", "Interview scheduled for Tuesday.", "interview"),
    ("PO for Ravi", "The purchase order is attached.", "po_sow"),
    ("Timesheet", "Please approve the timesheet for week 12.", "timesheet_invoice"),
    ("Hello", "Just checking in.", "other"),
])
def test_doc_type_order(subject, own, want):
    assert cues.doc_type_of(subject, own, newsletter=False) == want


def test_newsletter_type():
    assert cues.doc_type_of("Tech Hiring Digest - June", "This week's news.", newsletter=True) == "newsletter"


# ---------------------------------------------------------------------------------------------- names
@pytest.mark.parametrize("s,want", [
    ("RAVI KUMAR", "Ravi Kumar"), ("Nikhil Varmaan", "Nikhil Varmaan"), ("Priya Kandaswamy", "Priya Kandaswamy"),
])
def test_name_like_accepts_names(s, want):
    assert cues.name_like(s) == want


@pytest.mark.parametrize("s", [
    "PROFESSIONAL SUMMARY", "Curriculum Vitae", "Java Developer", "Senior Consultant", "Northwind Bank",
    "Contoso Health", "Monday March", "New Jersey", "ravi.kumar@freemail.test", "Ravi 2024", "Resume",
    "Senior Java Developer Lead Architect Team",
])
def test_name_like_rejects_non_names(s):
    assert cues.name_like(s) is None


def test_j01_subjects_are_not_names(synth_small):
    """J01: "Java Developer - Northwind - Remote" and "Senior Consultant - Contoso Health" name nobody."""
    for item_id in synth_small.truth["cases"]["J01"]["items"]:
        subject, _ = _mail(synth_small, item_id)
        for part in subject.split(" - "):
            assert cues.name_like(part) is None, part


def test_filename_bonus():
    assert cues.filename_bonus("Ravi Kumar", "Ravi_Kumar_Java.pdf") == 2
    assert cues.filename_bonus("Ravi Kumar", "resume.pdf") == 0
