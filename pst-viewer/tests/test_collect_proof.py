"""What counts as proof that something happened to a record: the office's own rules reach the table step, and money,
a bare Yes under no heading, a tally per person, an empty reply or a "Rejected" never do (no AI cost: scripted).

Found on a real mailbox: a list of people held those who made the sales (an incentive sheet: name, amount), people
whose only "Yes" answered another question, and people whose interviews say "Rejected"; a reply of 12 times "cannot
tell" outvoted the sheets that do show it. The domains vary on purpose."""
import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import collect, config
from test_collect_map_v2 import _Says, go, rows_of

FIELDS = ["Name", "Email", "School", "Amount", "Date"]
SPEC = {"what": "a pupil who was enrolled", "fields": FIELDS, "query": "", "match_on": ["Name"], "one_per": "Name",
        "scope": {"sheets": True, "emails": False}}
TERMS = ("Tutors are our own staff, never enrolled pupils. Enrolled means the pupil started a course at a school. "
         "A fee row that names a school counts as enrolled! Amount means the monthly fee.")


def _ai(by_column, fact="enrolled", money=False, **kw):
    ai = _Says(by_column, **kw)
    ai.fact = fact
    real = ai.__call__

    def call(req):
        r = real(req)
        if req.schema_name == "collect_fact":
            r.data["money"] = money
        return r
    call.ai = ai
    return call


def _sig(header):
    return collect.SigInfo("s1", header, [])


def _decide(header, answer, *, fact="enrolled", money=False, spec=SPEC):
    answer = {"table": 1, "row_is": "x", "one_record_per_row": "yes", "evidence": [], "status_column": None,
              "status_values": [], "rules_met": [], "rules_against": [], "why": "", **answer}
    return collect.parse_map({"tables": [answer]}, collect.parse_spec(spec), [_sig(header)], fact, money)["s1"]


def _cols(**k):
    return [{"field": FIELDS.index(f) + 1, "column": c, "and_column": None, "kind": ""} for f, c in k.items()]


# ------------------------------------------------------------------------------------------------ the office's rules
def test_the_offices_own_sentences_become_rules_for_their_own_fact_only():
    got = collect.standing_rules(TERMS, "enrolled at a school")
    assert got["counts"] == ["Enrolled means the pupil started a course at a school",
                             "A fee row that names a school counts as enrolled"]
    assert got["not"] == ["Tutors are our own staff, never enrolled pupils"]
    # another list's condition takes nothing from them, nor does a word the sentence only mentions
    for fact in ("paid", "shipped to a school", "", "was seen"):
        assert collect.standing_rules(TERMS, fact) == {"counts": [], "not": []}
    assert collect.standing_rules("Pupil means the person who gets enrolled.", "enrolled") == {"counts": [], "not": []}


def test_the_rules_are_sent_with_the_tables_and_a_table_that_meets_one_is_used(tmp_path, monkeypatch):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Fees", "attached", files=[("fees.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Fee period"], ["Dana Whitfield", "Northwind", "June"]])))])
    root = mb.build()
    monkeypatch.setattr(config, "ASK_TERMS", TERMS)
    call = _ai({"Fee period": lambda n, a: a.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[2])})
    out = go(root, SPEC, call)
    assert [r.values[0] for r in rows_of(root, out.result)] == ["Dana Whitfield"] and not out.look_result
    m = next(r for r in call.ai.requests if r.schema_name == "collect_map")
    assert "2. <<<A fee row that names a school counts as enrolled" in m.user and "NOT:\n1. <<<Tutors" in m.user


def test_a_rule_that_leaves_a_table_out_never_beats_what_its_rows_say():
    d = collect.decide
    assert d({"one_record_per_row": "yes", "rules_against": [1]}, "enrolled", 3)[0] == "no"
    assert d({"one_record_per_row": "yes", "rules_against": [1], "rules_met": [1]}, "enrolled", 3)[0] == "yes"
    use, _w, only = d({"one_record_per_row": "yes", "rules_against": [1], "status_column": 2,
                       "status_values": [{"value": "Active", "means": "yes"}]}, "enrolled", 3)
    assert use == "yes" and only == (1, ["active"], [])


# ------------------------------------------------------------------------------------------------ money, tallies
def test_a_name_and_an_amount_show_who_got_money_not_who_was_enrolled():
    a = {"evidence": [{"column": 2, "kind": "act"}, {"column": 1, "kind": "act"}], "columns": _cols(Name=1, Amount=2)}
    assert _decide(["Name", "Amount"], a)[0] == "unsure"
    assert _decide(["Name", "Amount"], a, fact="paid", money=True)[0] == "yes"       # money is that fact itself
    assert _decide(["Name", "Amount"], a, money=None)[0] == "yes"                     # not said: as the AI answered
    months = {"evidence": [{"column": 2, "kind": "act"}], "columns": _cols(Name=1, Amount=4)}
    assert _decide(["Name", "Nov'24", "Dec'2024", "Total Amt."], months)[0] == "unsure"
    # months without a total may be hours or visits: not money
    assert _decide(["Name", "Nov'24", "Dec'2024", "Room"], {**months, "columns": _cols(Name=1)})[0] == "yes"


def test_a_tally_per_person_is_about_who_did_it():
    heads = ["Name", "Visits", "Enrolments", "Joined", "Salary"]
    a = {"rules_met": [1], "columns": _cols(Name=1, Amount=5, Date=4),
         "evidence": [{"column": 4, "kind": "date"}, {"column": 5, "kind": "amount"}]}
    assert _decide(heads, a)[0] == "unsure"
    # with the other party named, or a column that records the act, it is the record's own
    assert _decide(heads, {**a, "evidence": [{"column": 2, "kind": "party"}]})[0] == "yes"
    assert _decide(heads, {**a, "evidence": [{"column": 3, "kind": "act"}]})[0] == "yes"
    assert _decide(["Name", "Joined", "Salary"], {**a, "columns": _cols(Name=1, Date=2, Amount=3),
                                                  "evidence": [{"column": 2, "kind": "date"}]})[0] == "yes"


# ------------------------------------------------------------------------------------------------ a bare Yes
@pytest.mark.parametrize("heads,value,use,rows", [
    (["Dana Whitfield", "dana@bluepeak.test", "Leeds", "Yes"], "Yes", "unsure", False),   # no heading: yes to what?
    (["Name", "Email", "City", "Enrolled"], "Yes", "yes", True),                          # the heading asks it
    (["Dana Whitfield", "dana@bluepeak.test", "Leeds", "Enrolled in May"], "Enrolled in May", "yes", True)])
def test_a_bare_yes_answers_only_its_own_heading(heads, value, use, rows):
    got = _decide(heads, {"status_column": 4, "status_values": [{"value": value, "means": "yes", "note": ""}],
                          "columns": _cols(Name=1, Email=2)})
    assert got[0] == use and (got[3] is not None) == rows


def test_a_table_with_no_column_for_the_name_is_not_used_for_a_list_of_people():
    a = {"evidence": [{"column": 1, "kind": "party"}], "rules_met": [1], "columns": _cols(School=1, Amount=2)}
    assert _decide(["School", "Fee"], a)[0] == "no"
    assert _decide(["School", "Fee"], a, spec={**SPEC, "one_per": ""})[0] == "yes"


# ------------------------------------------------------------------------------------------------ empty replies
def test_a_reply_that_says_nothing_is_asked_again_in_smaller_requests(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    for k, extra in enumerate(("Room", "Teacher", "Desk", "Bus")):
        mb.mail(f"List {k}", "attached", files=[(f"l{k}.xlsx", "xlsx", xlsx(sheet("L", [
            ["Name", "School", extra], [("Dana Whitfield", "Lena Moreau", "Omar Haddad", "Kenji Sato")[k], "Northwind", "4"]])))])
    root = mb.build()
    sizes = []

    def rushed(req, data):
        n = len(data["tables"])
        sizes.append(n)
        if n >= 3:
            for t in data["tables"]:
                t.update(one_record_per_row="unclear", evidence=[], row_is="unknown", why="cannot tell",
                         columns=[{**c, "column": None} for c in t["columns"]])
        else:
            for t in data["tables"]:
                t["evidence"] = [{"column": 2, "kind": "act"}]
        return data
    call = _ai({})
    real = call.ai._map
    call.ai._map = lambda req: rushed(req, real(req))
    out = go(root, SPEC, call)
    assert sizes[:3] == [4, 2, 2]
    assert sorted(r.values[0] for r in rows_of(root, out.result)) == ["Dana Whitfield", "Kenji Sato", "Lena Moreau",
                                                                      "Omar Haddad"]


def test_an_empty_reply_has_no_vote_among_copies_of_one_sheet():
    heads = ["Name", "School", "Start", "Fee", "Room"]
    big, small = _sig(heads), collect.SigInfo("s2", heads + ["Total June"], [])
    big.use, big.empty = "no", True
    small.use, small.map, small.why = "yes", {"Name": 0, "School": 1}, "x"
    log = []
    fake = type("R", (), {"book": type("B", (), {"log": staticmethod(lambda *a, **k: log.append(k))}), "run": "r"})()
    collect._Run._alike(fake, [big, small])
    assert (big.use, small.use) == ("yes", "yes") and big.map == {"Name": 0, "School": 1} and log


# ------------------------------------------------------------------------------------------------ it did not happen
def _trials(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    said = ["Rejected", "Went for next round", "rejected", "Did not happen", "Good", ""]
    who = ["Dana Whitfield", "Lena Moreau", "Omar Haddad", "Kenji Sato", "Priya Nair", "Arjun Mehta"]
    mb.mail("Trial days", "attached", files=[("t.xlsx", "xlsx", xlsx(sheet("T", [
        ["Name", "School", "Date", "Remarks"], *[[w, "Northwind", "2024-02-05", s] for w, s in zip(who, said)]])))])
    return mb.build()


def test_rows_that_say_it_did_not_happen_are_left_out_of_a_table_used_by_a_rule(tmp_path):
    root = _trials(tmp_path)
    call = _ai({"Remarks": lambda n, a: a.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[1])})
    call.ai.counts = ["a row that names a school counts"]
    out = go(root, SPEC, call)
    assert not out.n_records                                                  # naming a school is not enough here
    look = {r.values[0]: r.values[-1] for r in rows_of(root, out.look_result)}
    assert set(look) == {"Priya Nair", "Arjun Mehta"} and "Good" in look["Priya Nair"]


def test_a_table_that_records_the_act_loses_only_the_rows_that_say_no(tmp_path):
    root = _trials(tmp_path)
    call = _ai({"Remarks": lambda n, a: a.update(evidence=[{"column": 3, "kind": "act"}])})
    out = go(root, SPEC, call)
    assert sorted(r.values[0] for r in rows_of(root, out.result)) == ["Arjun Mehta", "Priya Nair"] and not out.look_result


# ------------------------------------------------------------------------------------------------ row by row
def test_the_party_a_rule_asks_for_is_looked_for_in_every_row(tmp_path):
    """A fee sheet has a School column, but a pupil whose row leaves it blank is not shown as enrolled by it."""
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Fees", "attached", files=[("fees.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "Email", "School", "Fee period"], ["Dana Whitfield", "dana@mail.test", "Northwind", "June"],
        ["Omar Haddad", "", "", "June"], ["Lena Moreau", "", "N/A", "June"], ["Kenji Sato", "", "", "June"],
        ["Kenji Sato", "payroll@bluepeak.test", "Bluepeak", "July"]])))])
    root = mb.build()
    call = _ai({"Fee period": lambda n, a: a.update(evidence=[{"column": 3, "kind": "party"}], rules_met=[1])})
    call.ai.counts = ["a fee row that names a school counts"]
    out = go(root, SPEC, call)
    got = {r.values[0]: r for r in rows_of(root, out.result)}
    assert set(got) == {"Dana Whitfield", "Kenji Sato"}                      # another row of theirs names one
    look = {r.values[0]: r.values[-1] for r in rows_of(root, out.look_result)}
    assert set(look) == {"Omar Haddad", "Lena Moreau"} and "names no School" in look["Omar Haddad"]
    # a shared mailbox is kept, marked and said
    assert got["Kenji Sato"].values[1] == "payroll@bluepeak.test" and "shared mailbox" in got["Kenji Sato"].cells["Email"]["note"]
    assert "shared mailbox" not in str(got["Dana Whitfield"].cells) and "shared mailbox (payroll@, hr@): 1" in out.result_text


def test_a_person_listed_under_one_spelling_is_not_also_for_a_look_under_another(tmp_path):
    """Whitfeld (newest, shown) and Whitfield are one person of the list; a third sheet's Whittfield row is unclear."""
    mb = Mailbox(tmp_path / "mb")
    for k, (name, col, val) in enumerate((("Dana Whitfield", "Term", "1"), ("Dana Whitfeld", "Term", "2"),
                                          ("Dana Whittfield", "Remarks", "Good")), 1):
        rows = [["Name", "School", col], [name, "Northwind", val]]
        if col == "Remarks":
            rows += [[w, "Northwind", "Rejected"] for w in ("Omar Haddad", "Lena Moreau", "Kenji Sato")]
        mb.mail(f"List {k}", "attached", date=f"2024-0{k}-10T09:00:00Z",
                files=[(f"l{k}.xlsx", "xlsx", xlsx(sheet("L", rows)))])
    root = mb.build()
    call = _ai({"Term": lambda n, a: a.update(evidence=[{"column": 2, "kind": "act"}]),
                "Remarks": lambda n, a: a.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[1])})
    call.ai.counts = ["a row that names a school counts"]
    out = go(root, SPEC, call)
    assert [r.values[0] for r in rows_of(root, out.result)] == ["Dana Whitfeld"] and not out.look_result
