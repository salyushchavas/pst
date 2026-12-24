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
    # a company's shared mailbox is not shown as a person's own address, and is said
    assert got["Kenji Sato"].values[1] == "" and "payroll@bluepeak.test is given in its place" in got["Kenji Sato"].cells["Email"]["note"]
    assert "shared mailbox" not in str(got["Dana Whitfield"].cells) and "shared mailbox (payroll@, hr@) is given: 1" in out.result_text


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


# ------------------------------------------------------------------------------------ a rule said to be met
RULES = ["Enrolled means the pupil started a course at a school", "A fee row that names a school counts as enrolled",
         "Anyone with a start date counts as enrolled", "A paid deposit slip counts as enrolled"]


def _with_rules(header, answer, rules=RULES):
    answer = {"table": 1, "row_is": "x", "one_record_per_row": "yes", "evidence": [], "status_column": None,
              "status_values": [], "rules_met": [], "rules_against": [], "why": "", "columns": _cols(Name=1), **answer}
    return collect.parse_map({"tables": [answer]}, collect.parse_spec(SPEC), [_sig(header)], "enrolled", False,
                             rules)["s1"]


def test_a_rule_said_to_be_met_needs_a_column_that_shows_what_it_asks_for():
    """Found on a real mailbox: a sheet of names, amounts and months "meets the rule" of a row that names a vendor,
    with no vendor in it."""
    heads = ["Name", "Deposit", "Amount", "Month"]
    money = [{"column": 2, "kind": "amount"}, {"column": 3, "kind": "amount"}, {"column": 4, "kind": "date"}]
    for rule in (1, 2):
        got = _with_rules(heads, {"evidence": money, "rules_met": [rule]})
        assert got[0] == "unsure" and collect.RULE_NOT_SHOWN in got[2]
        assert _with_rules(heads, {"rules_met": [rule]})[0] == "unsure"           # nothing shown: looked at, not lost
    assert _with_rules(heads, {"evidence": [{"column": 3, "kind": "payments"}], "rules_met": [2]})[2].endswith(
        collect.PAYS_ONLY)
    with_school = {"evidence": [{"column": 2, "kind": "party"}], "rules_met": [2]}
    got = _with_rules(["Name", "School", "Fee"], with_school)
    assert got[0] == "yes" and got[4]["party"] == [1]
    # what the rule asks for need not be a party: the date it names, or a heading that shares its words
    assert _with_rules(["Name", "DOJ"], {"evidence": [{"column": 2, "kind": "date"}], "rules_met": [3]})[0] == "yes"
    # a rule that asks for nothing special is the AI's to read, and an act is its own proof
    assert _with_rules(["Name", "Slip"], {"rules_met": [4]})[0] == "yes"
    assert _with_rules(["Name", "Course start"], {"evidence": [{"column": 2, "kind": "act"}], "rules_met": [1]})[0] == "yes"
    # a rule against it still leaves it out
    assert _with_rules(heads, {"evidence": money, "rules_met": [2], "rules_against": [1]})[0] == "no"


def test_a_name_of_0_is_an_empty_linked_cell_and_no_person(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Fees", "attached", files=[("fees.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Fee period"], ["Dana Whitfield", "Northwind", "June"], ["0", "0", "0"], ["0", "0", "0"],
        ["Omar Haddad", "0", "June"]])))])
    root = mb.build()
    call = _ai({"Fee period": lambda n, a: a.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[1])})
    out = go(root, SPEC, call)
    assert [r.values[0] for r in rows_of(root, out.result)] == ["Dana Whitfield"]
    assert [r.values[0] for r in rows_of(root, out.look_result)] == ["Omar Haddad"]          # a school of 0 is none


def test_a_newer_na_never_hides_the_older_value():
    def draft(n, day, **vals):
        return collect.Draft(f"c{n}", "sheet", f"t:{n}", vals, {f: {"src": [f"s:{n}"]} for f in vals}, [f"s:{n}"], day, n)
    old = draft(1, "2024-01-05", Name="Dana Whitfield", Amount="62", Date="2024-01-02")
    for said in ("N/A", "-", "n.a."):
        new = draft(2, "2024-06-05", Name="Dana Whitfield", Amount="62", Date=said)
        r = collect.build_record([old, new], ["Name", "Amount", "Date"], ("k",), history=True, entity=["Name"])
        assert r.values["Date"] == "2024-01-02" and len(r.events) <= 1
        assert "a newer source writes only" in r.cells["Date"]["note"] and r.cells["Date"]["src"] == ["s:1"]
    # when no source gives more, what they write is shown as it is; "TBD" is a statement and stays the newest
    r = collect.build_record([new], ["Name", "Date"], ("k",), history=True, entity=["Name"])
    assert r.values["Date"] == "n.a."
    tbd = draft(3, "2024-07-05", Name="Dana Whitfield", Date="TBD")
    assert collect.build_record([old, tbd], ["Name", "Date"], ("k",), history=True, entity=["Name"]).values["Date"] == "TBD"


def test_a_mapping_answer_has_room_for_every_table_of_its_request():
    """Measured on a real mailbox: 12 tables took 4,000 to 4,600 tokens, against 4,640 allowed, and 6 of 13 requests
    were cut off, paid for and asked again."""
    run = collect._Run(collect.parse_spec(SPEC), collect.Ctx(session_dir=".", chat="c", request_tokens=16_000))
    assert run.map_effort == "medium" and run.map_out(collect.SIGS_PER_REQUEST) >= 8_000
    assert run.map_out(1) < run.map_out(6) < run.map_out(12) < 16_000 // 2 + 1_000


# ------------------------------------------------------------------------ one person, one address, one meaning
def _rec(n, name, day="2024-01-05", **vals):
    vals = {"Name": name, **vals}
    d = collect.Draft(f"c{n}", "sheet", f"t:{n}", vals, {f: {"src": [f"s:{n}"], "flag": "ok"} for f in vals},
                      [f"s:{n}"], day, n)
    return collect.build_record([d], FIELDS, (name,), history=True, entity=["Name", "Email"])


def _joined(*recs, apart_on=("Email",)):
    out, st = collect.one_per_records(list(recs), "Name", FIELDS, ["Name", "Email"], (), apart_on, True)
    return sorted(r.values["Name"] for r in out), st


def test_two_spellings_with_two_facts_nobody_else_has_are_one_person():
    a = _rec(1, "Kavitha Ramesh Rao", School="Northwind", Date="2024-03-04")
    b = _rec(2, "Kavita Ramish Rao", School="Northwind", Date="2024-03-04")        # two letters off: not one spelling
    assert len(_joined(a, b)[0]) == 1
    # one fact is not two, and a pair of facts a third name has too says nothing
    names, st = _joined(_rec(1, "Kavitha Ramesh Rao", School="Northwind", Date="2024-03-04"),
                        _rec(2, "Kavita Ramish Rao", School="Northwind", Date="2024-05-06"))
    assert len(names) == 2 and len(st["maybe_pairs"]) == 1
    names, _st = _joined(_rec(1, "Kavitha Ramesh Rao", School="Northwind", Date="2024-03-04"),
                         _rec(2, "Kavita Ramish Rao", School="Northwind", Date="2024-03-04"),
                         _rec(3, "Omar Haddad", School="Northwind", Date="2024-03-04"))
    assert len(names) == 3
    # their own addresses say they are two
    names, _st = _joined(_rec(1, "Kavitha Ramesh Rao", School="Northwind", Date="2024-03-04", Email="k.ramesh@example.com"),
                         _rec(2, "Kavita Ramish Rao", School="Northwind", Date="2024-03-04", Email="kr77@example.com"))
    assert len(names) == 2
    # different people of one school and day are never alike
    assert _joined(_rec(1, "Priya Nair", School="Northwind", Date="2024-03-04"),
                   _rec(2, "Arjun Mehta", School="Northwind", Date="2024-03-04"))[1]["maybe_pairs"] == []


def test_names_alike_is_open_but_not_loose():
    like = collect.names_alike
    assert like("Kenji Sato", "Kenji R Sato") and like("Anu Priya Nair", "Priya Nair") and like("Anu P Nair", "Anu Priya Nair")
    assert not like("Priya Nair", "Priya Mehta") and not like("Priya", "Priya Nair") and not like("", "Priya Nair")
    assert like("Priya", "Priya Nair", one_word=True)
    # two words written as one, other letters doubled, a long word two letters off, the short form of a long name
    assert like("Dana Maria Whitfield", "Danamaria Whitfield") and like("Omar Haddad", "Omar Hadad")
    assert like("Rhea Castellano", "Rhea Castellannos") and like("Mohd. Omar Haddad", "Mohammed Omar Haddad")
    assert not like("Ravi Kumar", "Raghavi Kumar") and not like("Omar Kumar Haddad", "Omar Karim Haddad")
    assert len(collect.same_groups(["Ravi Buddila", "Ravi Budilla"])[0]) == 1
    # one letter in a word that sorts on the other side of the next one
    assert len(collect.same_groups(["Cristin Krol Mehta", "Kristin Krol Mehta"])[0]) == 1




def test_an_address_written_like_one_persons_name_is_not_another_persons(tmp_path):
    """Found on a real mailbox: an "Email ID" column that holds the account holder's address, not the pupil's."""
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Old", "attached", date="2024-01-05", files=[("old.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Email ID"], ["Omar Haddad", "Contoso", "omar.h@example.com"]])))])
    mb.mail("Fees", "attached", date="2024-06-05", files=[("fees.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Email ID"],
        ["Arjun Whitfield", "Northwind", "arjunwhitfield7@example.com"], ["Omar Haddad", "Contoso", "arjunwhitfield7@example.com"],
        ["Rhea Castellan", "Fabrikam", "arjunwhitfield7@example.com"],
        ["Kenji Sato", "Northwind", "family55@example.com"], ["Priya Nair", "Contoso", "family55@example.com"]])))])
    root = mb.build()
    call = _ai({"Email ID": lambda n, a: a.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[1])},
               aliases={"Email ID": "Email"})
    out = go(root, SPEC, call)
    got = {r.values[0]: r.values[1] for r in rows_of(root, out.result)}
    assert got == {"Arjun Whitfield": "arjunwhitfield7@example.com", "Omar Haddad": "omar.h@example.com", "Rhea Castellan": "",
                   "Kenji Sato": "family55@example.com", "Priya Nair": "family55@example.com"}
    assert "written like another person's name: 2" in out.result_text
    assert "given for several people of different names: 2 rows" in out.result_text


def _status_sheets(mb, odd=None, bare=None):
    """Four kinds of sheet with a Status column, and one more the AI reads another way or not at all."""
    for k, extra in enumerate(("Room", "Tutor", "Book", "Bus")):
        mb.mail(f"S{k}", "attached", files=[(f"s{k}.xlsx", "xlsx", xlsx(sheet("F", [
            ["Name", "School", "Status", extra], [f"Pupil{'abcd'[k]} Whitfield", "Northwind", "Active", "x"],
            [f"Pupil{'abcd'[k]} Haddad", "Northwind", "On hold", "x"]])))])
    mb.mail("Last", "attached", files=[("last.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Status", "Garden"], ["Lena Moreau", "Contoso", "Active", "x"],
        ["Kenji Sato", "Contoso", "on-hold", "x"]])))])


@pytest.mark.parametrize("named", [True, False])
def test_a_status_value_most_sheets_read_as_no_is_for_a_look_where_one_does_not(tmp_path, named):
    mb = Mailbox(tmp_path / "mb")
    _status_sheets(mb)
    root = mb.build()

    def says(on_hold):
        return lambda n, a: a.update(status_column=3, status_values=[
            {"value": "Active", "means": "yes", "note": ""}, {"value": on_hold[0], "means": on_hold[1], "note": ""}])
    usual = says(("On hold", "no"))
    last = says(("on-hold", "yes")) if named else (
        lambda n, a: a.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[1]))
    call = _ai({"Room": usual, "Tutor": usual, "Book": usual, "Bus": usual, "Garden": last})
    out = go(root, SPEC, call)
    names = {r.values[0] for r in rows_of(root, out.result)}
    assert "Lena Moreau" in names and "Kenji Sato" not in names and not any("Haddad" in n for n in names)
    # asked about, not dropped: in every sheet, or the user would be asked about one of five and never hear of the others
    look = [r.values for r in rows_of(root, out.look_result)]             # (four names one letter apart are one row here)
    assert {v[0].split()[-1] for v in look} == {"Sato", "Haddad"} and any("4 files" in str(v) for v in look)
    assert "Values read so" not in out.result_text and 'does a status of "on-hold" count?' in out.result_text.replace("on hold", "on-hold")


def test_numbers_of_another_size_that_nothing_better_replaces_are_said(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    people = [f"Pupil{chr(97 + i)} Whitfield{chr(97 + i)}" for i in range(12)]
    mb.mail("Rates", "attached", files=[("r.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Rate"], *[[p, "Northwind", str(50 + i)] for i, p in enumerate(people)]])))])
    mb.mail("Sums", "attached", files=[("s.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Collected amount"], ["Omar Haddad", "Contoso", "1480"], ["Lena Moreau", "Contoso", "61"]])))])
    root = mb.build()
    yes = lambda n, a: a.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[1])  # noqa: E731
    out = go(root, SPEC, _ai({"Rate": yes, "Collected amount": yes},
                               aliases={"Rate": "Amount", "Collected amount": "Amount"}))
    assert "Amount: 1 rows show a number of another size than the rest, from other columns (Collected amount: 1)" in out.result_text
    r = next(r for r in rows_of(root, out.result) if r.values[0] == "Omar Haddad")
    assert r.values[FIELDS.index("Amount")] == "1480"                      # shown as it is, and marked


def test_a_row_for_a_look_still_gives_a_confirmed_person_the_rate_of_the_same_job(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    people = [f"Pupil{chr(97 + i)} Whitfield{chr(97 + i)}" for i in range(12)]
    mb.mail("Rates", "attached", files=[("r.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Status", "Rate"], *[[p, "Northwind", "Active", str(50 + i)] for i, p in enumerate(people)],
        ["Omar Haddad", "Contoso", "Paused", "64"], ["Kenji Sato", "Fabrikam", "Paused", "66"]])))])
    mb.mail("Sums", "attached", files=[("s.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Collected amount"], ["Omar Haddad", "Contoso", "1480"], ["Kenji Sato", "Northwind", "1733"]])))])
    root = mb.build()
    rates = lambda n, a: a.update(status_column=3, status_values=[  # noqa: E731
        {"value": "Active", "means": "yes", "note": ""}, {"value": "Paused", "means": "unclear", "note": "maybe"}])
    sums = lambda n, a: a.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[1])  # noqa: E731
    out = go(root, SPEC, _ai({"Rate": rates, "Collected amount": sums},
                             aliases={"Rate": "Amount", "Collected amount": "Amount"}))
    got = {r.values[0]: r.values[FIELDS.index("Amount")] for r in rows_of(root, out.result)}
    assert got["Omar Haddad"] == "64"             # the same school: the same job's rate
    assert got["Kenji Sato"] == "1733"            # another school: another job, so its rate says nothing here
    assert not out.look_result


def test_the_usual_size_of_a_list_decides_not_which_heading_is_a_little_more_common(tmp_path):
    """Found on a real mailbox: totals headed "Amount" stood on one more record than rates headed "Billing Rate", so
    the total was shown though most of the list (headed "PO Rate") held rates."""
    mb = Mailbox(tmp_path / "mb")
    a = [f"Pupil{chr(97 + i)} Whitfield{chr(97 + i)}" for i in range(8)]
    b = [f"Tutor{chr(97 + i)} Haddad{chr(97 + i)}" for i in range(4)]
    mb.mail("PO", "attached", date="2024-01-05", files=[("p.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "PO Rate"], *[[p, "Northwind", str(50 + i)] for i, p in enumerate(a)]])))])
    mb.mail("Bill", "attached", date="2024-01-06", files=[("b.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Billing Rate"], *[[p, "Contoso", str(60 + i)] for i, p in enumerate(b)]])))])
    mb.mail("Sums", "attached", date="2024-06-05", files=[("s.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Total amount"], *[[p, "Contoso", str(9000 + i)] for i, p in enumerate(b)],
        ["Omar Mehta", "Contoso", "7000"]])))])
    root = mb.build()
    yes = lambda n, x: x.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[1])  # noqa: E731
    out = go(root, SPEC, _ai({"PO Rate": yes, "Billing Rate": yes, "Total amount": yes},
                             aliases={"PO Rate": "Amount", "Billing Rate": "Amount", "Total amount": "Amount"}))
    got = {r.values[0]: r.values[FIELDS.index("Amount")] for r in rows_of(root, out.result)}
    assert [got[p] for p in b] == ["60", "61", "62", "63"] and got["Omar Mehta"] == "7000"


def _yes(n, a):
    a.update(evidence=[{"column": 2, "kind": "party"}], rules_met=[1])


def test_the_rate_in_the_same_row_is_shown_when_the_ai_took_the_total(tmp_path):
    """Found on a real mailbox: an invoice sheet with "Billing rate" and "Amount" side by side."""
    mb = Mailbox(tmp_path / "mb")
    a = [f"Pupil{chr(97 + i)} Whitfield{chr(97 + i)}" for i in range(12)]
    mb.mail("Rates", "attached", date="2024-01-05", files=[("r.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Fee rate"], *[[p, "Northwind", str(50 + i)] for i, p in enumerate(a)]])))])
    mb.mail("Bills", "attached", date="2024-06-05", files=[("b.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Fee rate", "Hours", "Pay", "Bill total"], ["Omar Haddad", "Contoso", "64", "160", "40", "10240"],
        [a[0], "Northwind", "51", "160", "40", "0"]])))])
    root = mb.build()

    def total(n, x):
        _yes(n, x)
        for c in x["columns"]:
            if c["column"] == n["Fee rate"]:
                c["column"] = n["Bill total"]
    out = go(root, SPEC, _ai({"Fee rate": _yes, "Bill total": total}, aliases={"Fee rate": "Amount"}))
    rows = {r.values[0]: r for r in rows_of(root, out.result)}
    k = FIELDS.index("Amount")
    assert rows["Omar Haddad"].values[k] == "64" and rows[a[0]].values[k] == "51"      # that row's own rate, no "0"
    assert "another size than the rest" not in out.result_text


def test_a_party_who_is_one_of_the_people_of_the_list_is_no_party(tmp_path):
    """Found on a real mailbox: "PAID TO" held the person who received the money, a record of the list himself."""
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Pupils", "attached", files=[("p.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Room"], ["Omar Haddad", "Contoso", "1"], ["Kenji Sato", "Northwind", "2"]])))])
    mb.mail("Paid", "attached", files=[("q.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "Paid to", "Pay period"], ["Priya Nair", "Omar Haddad", "June"], ["Kenji Sato", "Omar Haddad", "June"],
        ["Arjun Mehta", "Fabrikam", "June"]])))])
    root = mb.build()
    call = _ai({"Room": _yes, "Pay period": _yes}, aliases={"Paid to": "School"})
    out = go(root, {**SPEC, "contact": {"name": "Name", "email": "Email"}}, call)
    got = {r.values[0]: r.values[2] for r in rows_of(root, out.result)}
    assert got == {"Omar Haddad": "Contoso", "Kenji Sato": "Northwind", "Arjun Mehta": "Fabrikam"}
    look = rows_of(root, out.look_result)
    assert [r.values[0] for r in look] == ["Priya Nair"]
    assert any("Paid to names Omar Haddad, who is one of the people of this list" in str(v) for v in look[0].values)
    assert "1 because the party its row names is one of the people of this list" in out.result_text


# ------------------------------------------------------------------------------------- the office's words for a field
def test_the_offices_terms_name_the_column_a_field_is_read_from():
    got = collect.said_fields("Amount means the bill rate, and date means the project start date. School means the "
                              "place between us and the family where lessons happen. Name is a name.", FIELDS)
    assert got == {"Amount": ("bill", "rate"), "Date": ("project", "start", "date")}
    assert collect.said_fields("Amount means the bill rate and date means the start date", FIELDS) == {
        "Amount": ("bill", "rate"), "Date": ("start", "date")}
    assert collect.said_fields("", FIELDS) == {} and collect.said_fields("Amounts vary. Email", FIELDS) == {}
    assert collect._headed("Billing Rate", ("bill", "rate")) and collect._headed("BILL RATE ($)", ("bill", "rate"))
    assert not collect._headed("Pay Rate", ("bill", "rate")) and not collect._headed("Billed", ("bill", "rate"))


def test_the_column_the_office_means_is_read_whatever_the_ai_picked(tmp_path, monkeypatch):
    """Found on a real mailbox: one sheet with "Billing Rate" and "Amount" was read from one in one run, from the
    other in the next, though the office's terms say which it means."""
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Bills", "attached", files=[("b.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Billing Rate", "Total sum"], ["Omar Haddad", "Contoso", "64", "10240"],
        ["Kenji Sato", "Northwind", "", "9000"]])))])
    mb.mail("Paid", "attached", files=[("p.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Billed rate", "Fee total"], ["Priya Nair", "Contoso", "", "1500"]])))])
    root = mb.build()
    monkeypatch.setattr(config, "ASK_TERMS", TERMS.replace("the monthly fee", "the bill rate"))
    out = go(root, SPEC, _ai({"Total sum": _yes, "Fee total": _yes},
                             aliases={"Total sum": "Amount", "Fee total": "Amount"}))
    got = {r.values[0]: r.values[FIELDS.index("Amount")] for r in rows_of(root, out.result)}
    assert got["Omar Haddad"] == "64" and got["Kenji Sato"] == ""       # never the total in its place
    assert got["Priya Nair"] == "1500"                                    # the office's column is empty in that sheet


# ----------------------------------------------------------------------------------- one status word, however written
def test_a_word_turned_round_is_one_value_however_it_is_written():
    known = {"productive", "active", "started"}
    for v in ("Non-Productive", "non- productive", "Un-Productive", "Unproductive", "Non Productive"):
        assert collect.status_key(v, known) == "not productive"
    assert collect.status_key("Not started", known) == "not started" and collect.status_key("In-active", known) == "not active"
    # a word that only begins like one is itself
    for v in ("Interview", "Union", "Notice", "Productive", "Internal"):
        assert not collect.status_key(v, known).startswith("not ")


def test_two_sheets_that_read_a_status_as_no_are_enough_to_ask_about_a_third(tmp_path):
    """Found on a real mailbox: "Non-Productive" people stood in the list because one sheet's status column went
    unread and the word is written four ways."""
    mb = Mailbox(tmp_path / "mb")
    mb.mail("A", "attached", files=[("a.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Status", "Room"], ["Omar Haddad", "Contoso", "Productive", "1"],
        ["Kenji Sato", "Contoso", "Non- Productive", "2"]])))])
    mb.mail("B", "attached", files=[("b.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Status", "Floor"], ["Priya Nair", "Contoso", "Productive", "1"],
        ["Dana Whitfield", "Contoso", "Unproductive", "2"]])))])
    mb.mail("C", "attached", files=[("c.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Status", "Wing"], ["Lena Moreau", "Contoso", "Productive", "1"],
        ["Arjun Mehta", "Contoso", "Un-Productive", "2"]])))])
    root = mb.build()

    def status(no):
        return lambda n, a: a.update(status_column=3, status_values=[
            {"value": "Productive", "means": "yes", "note": ""}, {"value": no, "means": "no", "note": ""}])
    out = go(root, SPEC, _ai({"Room": status("Non- Productive"), "Floor": status("Unproductive"), "Wing": _yes}))
    assert {r.values[0] for r in rows_of(root, out.result)} == {"Omar Haddad", "Priya Nair", "Lena Moreau"}
    look = rows_of(root, out.look_result)
    # one word, written three ways: whoever has it is asked about, in all three sheets, and the user is asked once
    assert {r.values[0] for r in look} == {"Arjun Mehta", "Kenji Sato", "Dana Whitfield"}
    assert any("Un-Productive" in str(v) for r in look for v in r.values) and out.result_text.count("does a status of") == 1
    assert out.result_text.split("does a status of")[1].split("?")[0].count('"') == 2


# ------------------------------------------------------------------------------------ a number that is something else
def _rates(mb, extra=()):
    a = [f"Pupil{chr(97 + i)} Whitfield{chr(97 + i)}" for i in range(12)]
    mb.mail("Rates", "attached", date="2024-01-05", files=[("r.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Fee rate"], *[[p, "Northwind", str(50 + i)] for i, p in enumerate(a)], *extra])))])
    return a


def test_one_number_under_two_headings_of_a_row_gives_way_to_the_rate_another_sheet_has(tmp_path):
    """Found on a real mailbox: a newer sheet writes the margin under the rate as well ("rate 14, margin 14")."""
    mb = Mailbox(tmp_path / "mb")
    a = _rates(mb, [["Omar Haddad", "Contoso", "71"], ["Kenji Sato", "Contoso", "70"]])
    mb.mail("End", "attached", date="2024-06-05", files=[("e.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Billing rate", "Margin"], ["Omar Haddad", "Contoso Inc", "14", "14"],
        ["Kenji Sato", "Fabrikam", "14", "14"], ["Priya Nair", "Contoso", "11", "11"],
        *[[p, "Northwind", str(50 + i), "5"] for i, p in enumerate(a[:6])]])))])
    root = mb.build()
    out = go(root, SPEC, _ai({"Fee rate": _yes, "Margin": _yes}, aliases={"Fee rate": "Amount", "Billing rate": "Amount"}))
    rows = {r.values[0]: r for r in rows_of(root, out.result)}
    k = FIELDS.index("Amount")
    assert rows["Omar Haddad"].values[k] == "71"
    note = str(rows["Omar Haddad"].cells["Amount"]["note"])
    assert "14 under both Billing rate and Margin" in note and "Fee rate an older sheet gives" in note
    assert rows["Kenji Sato"].values[k] == "14"       # the older rate is another school's: another job
    assert rows["Priya Nair"].values[k] == "11"       # nothing else is known: shown as written, and said
    assert "far below the rest" in out.result_text and "Priya Nair" in out.result_text


def test_two_headings_that_always_hold_one_number_change_nothing(tmp_path):
    mb = Mailbox(tmp_path / "mb")
    a = _rates(mb, [["Omar Haddad", "Contoso", "71"]])
    mb.mail("New", "attached", date="2024-06-05", files=[("n.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School", "Billing rate", "Net"], ["Omar Haddad", "Contoso", "20", "20"],
        *[[p, "Northwind", str(50 + i), str(50 + i)] for i, p in enumerate(a[:6])]])))])
    root = mb.build()
    out = go(root, SPEC, _ai({"Fee rate": _yes, "Net": _yes}, aliases={"Fee rate": "Amount", "Billing rate": "Amount"}))
    got = {r.values[0]: r.values[FIELDS.index("Amount")] for r in rows_of(root, out.result)}
    assert got["Omar Haddad"] == "20"                 # the newest value, as always


def test_a_column_headed_as_the_field_beats_a_newer_one_headed_otherwise(tmp_path):
    """Found on a real mailbox: a transfer sheet's "Company name" (one's own company) hid the "Vendor name"."""
    mb = Mailbox(tmp_path / "mb")
    a = _rates(mb, [["Omar Haddad", "Contoso", "71"]])
    mb.mail("Moves", "attached", date="2024-06-05", files=[("m.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "Company", "Wing"], ["Omar Haddad", "Fabrikam", "1"], ["Kenji Sato", "Bluepeak", "2"]])))])
    mb.mail("Later", "attached", date="2024-05-05", files=[("l.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "School name", "Fee rate", "Hall"], [a[0], "Bluepeak", "50", "2"]])))])
    root = mb.build()
    out = go(root, SPEC, _ai({"Fee rate": _yes, "Wing": _yes, "Hall": _yes},
                             aliases={"Fee rate": "Amount", "Company": "School", "School name": "School"}))
    rows = {r.values[0]: r for r in rows_of(root, out.result)}
    assert rows["Omar Haddad"].values[2] == "Contoso"
    assert "a newer sheet writes Fabrikam under Company" in rows["Omar Haddad"].cells["School"]["note"]
    assert rows[a[0]].values[2] == "Bluepeak"         # both headed as the field: the newest, as always
    assert rows["Kenji Sato"].values[2] == "Bluepeak"
    assert "School: 1 rows have it only from a column with another name (Company: 1)" in out.result_text
