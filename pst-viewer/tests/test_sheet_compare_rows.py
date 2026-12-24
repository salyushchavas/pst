"""Two lists where a name stands on several rows are compared row by row: amounts that changed places between two months are a change,
though each name holds the same amounts as before. Made-up data."""
from __future__ import annotations

import time

from pstviewer import comparing


def _told(head, left, right, by="Name"):
    a, b = (comparing.side_of_result(n, head, [([str(c) for c in r], "") for r in rows]) for n, rows in (("March", left), ("April", right)))
    c = comparing.compare(a, b, by)
    return comparing.told(c, str), c


HEAD = ["Name", "Month", "Amount"]


def test_amounts_that_changed_places_are_a_change():
    said, c = _told(HEAD, [["Ravi Kumar", "January", 100], ["Ravi Kumar", "February", 200], ["Lena Moreau", "January", 50]],
                    [["Ravi Kumar", "January", 200], ["Ravi Kumar", "February", 100], ["Lena Moreau", "January", 50]])
    assert "Nothing else changed" not in said
    assert "- Amount: 1 of 2" in said and "100 (January) -> 200 (January)" in said and "200 (February) -> 100 (February)" in said
    assert "Month:" not in said.split("What changed")[1]
    rows = {r[0][0]: r[0][2] for r in comparing.rows(c)[1]}
    assert "Amount: 100 (January) -> 200 (January)" in rows["Ravi Kumar"] and rows["Lena Moreau"] == ""


def test_the_same_rows_in_another_order_or_another_form_are_no_change():
    said, _c = _told(HEAD, [["Ravi Kumar", "January", "100"], ["Ravi Kumar", "February", "200"], ["Kenji Sato", "May", "7"]],
                     [["Ravi Kumar", "February", "200.00"], ["Ravi Kumar", "January", "100"], ["Kenji Sato", "May", "7"]])
    assert "Nothing else changed for those in both." in said


def test_a_status_and_a_date_that_changed_places():
    head = ["Name", "Project", "Status", "Due"]
    said, _c = _told(head, [["Omar Haddad", "Kiosk", "Open", "2024-05-01"], ["Omar Haddad", "Depot", "Closed", "2024-06-01"]],
                     [["Omar Haddad", "Kiosk", "Closed", "2024-05-01"], ["Omar Haddad", "Depot", "Open", "2024-06-01"]])
    assert "- Status: 1 of 1" in said and "Open (Kiosk) -> Closed (Kiosk)" in said and "- Project" not in said and "- Due" not in said


def test_a_new_value_is_told_as_before_and_a_moved_one_beside_it():
    head = ["Name", "Month", "Amount", "Note"]
    said, _c = _told(head, [["Ravi Kumar", "January", 100, "old"], ["Ravi Kumar", "February", 200, "old"]],
                     [["Ravi Kumar", "January", 200, "new"], ["Ravi Kumar", "February", 100, "new"]])
    assert "- Note: 1 of 1 (Ravi Kumar: old -> new)" in said and "100 (January) -> 200 (January)" in said


def test_a_name_on_very_many_rows_is_compared_quickly_or_says_what_was_not_compared():
    left = [["Ravi Kumar", f"Order {k}", k] for k in range(3000)]
    right = [["Ravi Kumar", f"Order {k}", (k + 1) % 3000] for k in range(3000)]
    started = time.process_time()
    said, _c = _told(["Name", "Order", "Amount"], left, right)
    assert time.process_time() - started < 20
    assert "Nothing else changed" not in said
    assert "- Amount: 1 of 1" in said or "which row holds which value was not compared" in said
