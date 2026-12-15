"""Bounty h5: a tracker attachment's matching rows past MAX_TRACKER_ROWS (40) are dropped from what the AI reads,
and nothing records or tells the user (the AI is told only "(tracker: rows that match)")."""
from conftest import make_plan
from pstviewer import units
from pstviewer.mask import Masker


def test_tracker_rows_past_40_are_dropped_without_a_word():
    plan = make_plan(skill_words=["Java"])
    b = units._Builder(None, plan, Masker(), unit_tokens=1300, resume_tokens=1500, cpt=3.0, sent=set())
    lines = ["Candidate | Skill | Client | Rate"] + [f"Person{i:03d} Example | Java | Northwind Bank | ${60 + i % 20}/hr"
                                                    for i in range(100)]
    att = units._AttInfo(blob="b" * 64, filename="Placement_Tracker.xlsx", status="ok", is_resume=False,
                         is_tracker=True, text="\n".join(lines), reason="tracker")
    note, pieces, keys = b.att_content(att, set(), [])
    # 100 rows match the question (all are Java); only 40 are sent ...
    assert len(pieces) == 100, (len(pieces), note)
