"""The AI reads each kind of table by itself, so two runs over one mailbox read some of them differently. What the tables
say together decides: copies of one sheet, one heading, one status word are read one way, and a list never depends on which
sheet the AI misread this time (no AI cost: scripted answers, made-up names).

Found by running one question twice on a real mailbox: 70 of 158 kinds of sheet were read differently, and the lists
differed with them (a pay rate for the bill rate, a rate column passed over, payroll@ as a person's own email)."""
import types

import pytest

from collect_mailbox import Mailbox, sheet, xlsx
from pstviewer import collect, config
from test_collect_map_v2 import go, rows_of
from test_collect_proof import SPEC, _ai, _joined, _rec

FIELDS = ["Name", "School", "Fee", "Email"]


class _Run:
    """The steps after the AI's answers, on tables given as lists."""
    def __init__(self, terms=""):
        self.spec, self.logs, self.run = types.SimpleNamespace(fields=FIELDS), [], "r"
        self.book = types.SimpleNamespace(log=lambda _run, name, **k: self.logs.append((name, k)))

    def _table_rows(self, t, *, limit=None, roles=()):
        return [(n, "data", c) for n, c in enumerate(t.rows_)][:limit]

    def __getattr__(self, name):
        return types.MethodType(getattr(collect._Run, name), self)


def _t(name, header, mp, rows=(), use="yes", n=0, **kw):
    s = collect.SigInfo(name, list(header), [types.SimpleNamespace(rows_=[list(r) for r in rows], n_rows=n or len(rows) or 1)],
                        use=use, map={f: list(header).index(h) for f, h in mp.items()}, **kw)
    return s


def _reads(s):
    return {f: s.header[i] for f, i in s.map.items()}


# ------------------------------------------------------------------------------------------------ copies of one sheet
def test_one_long_copy_misread_does_not_outvote_four():
    head = ["ID", "State", "Name", "Visa", "Start", "School", "Fee"]
    mp = {"Name": "Name", "School": "School", "Fee": "Fee"}
    long = _t("a", head, mp, use="no", n=562)
    short = [_t(f"s{k}", [*head, f"Extra {k}"], mp, n=72) for k in range(4)]
    _Run()._alike([long, *short])
    assert long.use == "yes" and all(s.use == "yes" for s in short)
    # as many each way: the answer with more rows; the same rows too: for a look
    one, two = _t("a", head, mp, use="no", n=9), _t("b", [*head, "Total"], mp, n=70)
    _Run()._alike([one, two])
    assert (one.use, two.use) == ("yes", "yes")
    one, two = _t("a", head, mp, use="no", n=70), _t("b", [*head, "Total"], mp, n=70)
    _Run()._alike([one, two])
    assert (one.use, two.use) == ("unsure", "unsure")


def test_a_table_taken_in_on_the_second_look_brings_its_copies():
    head = ["ID", "State", "Name", "Visa", "Start", "School", "Fee"]
    seen, copy = _t("a", head, {"Name": "Name", "Fee": "Fee"}), _t("b", [*head, "Total"], {}, use="no", n=900)
    ruled = _t("c", [*head, "Net"], {}, use="no", why=collect.RULE_AGAINST)
    other = _t("d", ["Item", "Price", "Stock"], {}, use="no")
    assert _Run()._alike([seen, copy, ruled, other], {"a"}) == [copy]
    assert copy.use == "yes" and _reads(copy) == {"Name": "Name", "Fee": "Fee"}
    assert ruled.use == "no" and other.use == "no"                      # what the user's rule leaves out stays out
    # a second look that says no again changes nothing
    seen.use, copy.use = "no", "yes"
    assert _Run()._alike([seen, copy], {"a"}) == [] and copy.use == "yes"


# ------------------------------------------------------------------------------------------------ one heading
def _fees(k, fee="Course fee", extra=()):
    return _t(f"t{k}", ["Name", "School", "Course fee", "Room fee", f"Note {k}", *extra],
              {"Name": "Name", "School": "School", **({"Fee": fee} if fee else {})}, [["Dana Whitfield", "Northwind", "50", "9", ""]])


def test_a_heading_most_tables_read_one_way_is_read_so_in_all():
    good = [_fees(k) for k in range(4)]
    wrong, missed = _fees(8, "Room fee"), _fees(9, None)
    alone = _t("x", ["Name", "Price"], {"Name": "Name", "Fee": "Price"}, [["Omar Haddad", "70"]])
    _Run()._one_heading([*good, wrong, missed, alone])
    assert _reads(wrong)["Fee"] == "Course fee" and _reads(missed)["Fee"] == "Course fee" and not wrong.aside
    assert _reads(alone)["Fee"] == "Price"                              # a heading no other table has: as the AI read it


def test_too_few_tables_or_an_empty_column_prove_nothing():
    a, b, missed = _fees(1), _fees(2), _fees(3, None)
    _Run()._one_heading([a, b, missed])
    assert "Fee" not in missed.map
    blank = _t("e", ["Name", "School", "Course fee"], {"Name": "Name", "School": "School"}, [["Dana Whitfield", "Northwind", ""]])
    _Run()._one_heading([*[_fees(k) for k in range(4)], blank])
    assert "Fee" not in blank.map


def test_a_column_the_other_tables_do_not_take_for_the_field_is_said_and_not_read(tmp_path):
    """Four sheets have an "Office email" the AI passes over; in a fifth it takes it for the pupil's own."""
    heads = ["Name", "School", "Office email"]
    mine = [_t(f"t{k}", [*heads, f"Note {k}"], {"Name": "Name", "School": "School"}) for k in range(3)]
    odd = _t("o", heads, {"Name": "Name", "School": "School", "Email": "Office email"})
    _Run()._one_heading([*mine, odd])
    assert "Email" not in odd.map and odd.aside == {"Email": 2}
    # never when it would leave the table next to nothing to read
    bare = _t("o", ["Name", "Office email"], {"Name": "Name", "Email": "Office email"})
    _Run()._one_heading([*mine, bare])
    assert "Email" in bare.map


# ------------------------------------------------------------------------------------------------ one meaning
def test_a_status_word_means_the_same_under_another_heading():
    head = ["Name", "School", "Status"]
    says = [_t(f"n{k}", [*head, f"Note {k}"], {"Name": "Name", "School": "School"}, only=(2, ["active"], ["paused"])) for k in range(2)]
    big = _t("b", ["Name", "Course status", "School"], {"Name": "Name", "School": "School"},
             [["Dana Whitfield", "Active", "Northwind"], ["Omar Haddad", "Paused", "Northwind"], ["Lena Moreau", "", "Bluepeak"]])
    visa = _t("v", ["Name", "Fee paid", "School"], {"Name": "Name", "School": "School"}, [["Omar Haddad", "Paused", "Northwind"]])
    _Run()._one_meaning([*says, big, visa])
    assert [collect.status_rows(big.only, r) for r in (["a", "Active"], ["a", "Paused"], ["a", ""])] == ["yes", "look", "yes"]
    assert visa.only is None                                            # no status column by its heading
    # and a word the user is asked about drops nobody anywhere: the two tables that called it "no" keep their rows for a look
    assert all(collect.status_rows(s.only, ["a", "b", "Paused"]) == "look" for s in says)
    # a word that no table has as unclear stays a no
    fair = [_t(f"n{k}", [*head, f"Note {k}"], {"Name": "Name", "School": "School"}, only=(2, ["active"], ["paused"])) for k in range(2)]
    assert _Run()._one_meaning(fair) == [] and collect.status_rows(fair[0].only, ["a", "b", "Paused"]) == "no"
    # tables already read are left as they are, but for such a word: those are returned, to be read again
    says = [_t(f"n{k}", [*head, f"Note {k}"], {"Name": "Name", "School": "School"}, only=(2, ["active"], ["paused"])) for k in range(2)]
    late = _t("l", ["Name", "Course status", "School"], {"Name": "Name", "School": "School"}, [["Omar Haddad", "Paused", "Northwind"]])
    assert _Run()._one_meaning([*says, late], [late]) == says
    again = _t("b", ["Name", "Course status", "School"], {"Name": "Name", "School": "School"}, [["Omar Haddad", "Paused", "Northwind"]])
    _Run()._one_meaning([*says, again], [])
    assert again.only is None
    # a plain "it did not happen" is no question: the tables that say so keep leaving it out
    no = [_t(f"n{k}", [*head, f"Note {k}"], {"Name": "Name", "School": "School"}, only=(2, ["active"], ["rejected"])) for k in range(2)]
    odd = _t("o", ["Name", "Course status", "School"], {"Name": "Name", "School": "School"}, [["Omar Haddad", "Rejected", "Northwind"]])
    _Run()._one_meaning([*no, odd])
    assert collect.status_rows(odd.only, ["a", "Rejected"]) == "look" and collect.status_rows(no[0].only, ["a", "b", "Rejected"]) == "no"


# ------------------------------------------------------------------------------------------------ one person
def test_a_rate_with_and_without_its_mark_is_one_fact():
    a, b = _rec(1, "Omar Karimhadad Sato", School="Northwind", Amount="55"), _rec(2, "Sato Omar Karim Haddad", School="Northwind", Amount="$55/hr")
    assert len(_joined(a, b)[0]) == 1
    a, b = _rec(1, "Omar Karimhadad Sato", School="Northwind", Amount="55"), _rec(2, "Sato Omar Karim Haddad", School="Northwind", Amount="55%")
    assert len(_joined(a, b)[0]) == 2


def test_another_middle_name_is_one_person_only_when_every_fact_agrees():
    one = dict(School="Northwind", Amount="85", Date="2025-02-12")
    assert len(_joined(_rec(1, "Omar Kamil Haddad", **one), _rec(2, "Omar Karim Reza Haddad", **one))[0]) == 1
    assert len(_joined(_rec(1, "Omar Kamil Haddad", **one), _rec(2, "Omar Karim Haddad", **{**one, "Date": "2025-03-01"}))[0]) == 2
    assert len(_joined(_rec(1, "Omar Kamil Haddad", **one), _rec(2, "Lena Kamil Haddad", **one))[0]) == 2
    assert len(_joined(_rec(1, "Omar Kamil Haddad", **one), _rec(2, "Omar Karim Haddad", **one), _rec(3, "Kenji Sato", **one))[0]) == 3


# ------------------------------------------------------------------------------------------------ blanks and the reply
@pytest.fixture
def listed(tmp_path, monkeypatch):
    mb = Mailbox(tmp_path / "mb")
    mb.mail("Fees", "attached", files=[("fees.xlsx", "xlsx", xlsx(sheet("F", [
        ["Name", "Email", "School", "Date"], ["Dana Whitfield", "dana@mail.test", "Northwind", "2025-02-03"],
        ["Omar Haddad", "payroll@bluepeak.test", "Bluepeak", "N/A"], ["Lena Moreau", "", "Bluepeak", ""]])))])
    root = mb.build()
    call = _ai({"Date": lambda n, a: a.update(evidence=[{"column": 4, "kind": "act"}])})
    out = go(root, SPEC, call)
    return {r.values[0]: r for r in rows_of(root, out.result)}, out


def test_every_blank_says_why(listed):
    got, _out = listed
    omar, lena = got["Omar Haddad"], got["Lena Moreau"]                 # (Lena sends the emails: her address is known)
    assert omar.values[1] == "" and "payroll@bluepeak.test is given in its place" in omar.cells["Email"]["note"]
    assert omar.values[4] == "" and "writes only N/A" in omar.cells["Date"]["note"]
    assert "empty in its sheet's column Date" in lena.cells["Date"]["note"]
    assert "its sheet has no column for it" in lena.cells["Amount"]["note"]
    for r in got.values():
        for f, v in zip(SPEC["fields"], r.values):
            assert v or r.cells[f].get("note"), (r.values[0], f)


def test_the_reply_is_told_a_few_short_lines_and_the_rest_is_kept_for_questions(listed):
    _got, out = listed
    say, details = out.result_text.split(collect.TELL)[1].split(collect.DETAILS)
    lines = [x for x in say.splitlines() if x.strip()]
    assert lines[0] == "- Found: 3." and len(lines) <= 8 and all(len(x) < 420 for x in lines)
    assert any(x.startswith("- Blank: Email 1, Amount 3, Date 2") for x in lines), lines
    assert "Blank by field" in details and "Say so to the user" not in details


# ------------------------------------------------------------------------------------------------ less AI
def _many(tmp_path, n=30):
    """A list, and many tables of other things: some speak of the people, none names them under a heading."""
    mb = Mailbox(tmp_path / "mb")
    tabs = [sheet("People", [["Name", "School", "Date"], ["Dana Whitfield", "Northwind", "2025-02-03"], ["Omar Haddad", "Bluepeak", "2025-02-04"]])]
    tabs += [sheet(f"T{k}", [["Item", f"Shelf {k}", "Note"], ["Pens", str(k), "Dana Whitfield" if k % 2 else ""]]) for k in range(n)]
    tabs.append(sheet("More", [["Pupil name", "School name", "Room"], ["Lena Moreau", "Bluepeak", "4"]]))
    mb.mail("Lists", "attached", files=[("l.xlsx", "xlsx", xlsx(*tabs))])
    return mb.build()


def test_the_second_look_asks_only_about_tables_that_may_hold_records(tmp_path):
    root = _many(tmp_path)
    call = _ai({"Date": lambda n, a: a.update(evidence=[{"column": 3, "kind": "act"}])})
    real, seen = call.ai._map, []

    def answer(req):
        data = real(req)
        seen.append(("set aside before" in req.user, len(data["tables"])))
        return data
    call.ai._map = answer
    go(root, SPEC, call)
    assert sum(n for again, n in seen if not again) == 32
    assert 1 <= sum(n for again, n in seen if again) <= 1 + collect.AUDIT_TABLE_SAMPLE


def test_headings_that_name_a_record():
    run = _Run()
    run.spec = types.SimpleNamespace(fields=["Name", "School", "Fee", "Date"], one_per="Name", match_on=["Name"], contact={})
    named = lambda *h: collect._Run._names_a_record(run, list(h))  # noqa: E731
    assert named("S.No", "Pupil name", "School names") and named("Name", "Course fee")
    assert not named("Item", "School", "Fee") and not named("Pupil name", "Room") and not named("Column 1", "Column 2")


def test_the_same_question_in_another_chat_pays_nothing_again(tmp_path, monkeypatch):
    root = _many(tmp_path, n=6)
    call = _ai({"Date": lambda n, a: a.update(evidence=[{"column": 3, "kind": "act"}])})
    one = go(root, SPEC, call, chat="chat0001", memory=True)
    asked = len(call.ai.requests)
    two = go(root, SPEC, call, chat="chat0002", memory=True)
    assert asked and len(call.ai.requests) == asked and two.coverage["tokens"]["reused"] >= 2
    assert [r.values for r in rows_of(root, two.result, "chat0002")] == [r.values for r in rows_of(root, one.result, "chat0001")]
    # another model reads for itself, and so does another condition
    monkeypatch.setattr(config, "GROQ_MODEL", "another/model")
    go(root, SPEC, call, chat="chat0004", memory=True)
    assert len(call.ai.requests) > asked
    monkeypatch.undo()
    asked = len(call.ai.requests)
    go(root, {**SPEC, "what": "a pupil who was expelled"}, call, chat="chat0003", memory=True)
    assert len(call.ai.requests) > asked


def test_a_row_for_a_look_says_when_it_may_be_someone_of_the_list():
    rec = lambda n: collect.Record((n,), [], {"Name": n}, {}, [])  # noqa: E731
    main = [rec("Dana Maria Rhea Whitfield"), rec("Kenji Sato"), rec("Omar Karim Haddad"), rec("Omar Karima Haddad")]
    look = [rec("Whitfeld Danamaria Rhea"), rec("Priya Nair"), rec("Omar Karimm Haddad")]
    why = {id(look[0]): 'its Status is "On hold"', id(look[1]): "x", id(look[2]): "x"}
    assert collect._Run._maybe_listed(look, main, "Name", why) == 1               # one that fits two people is not said
    assert why[id(look[0])] == 'its Status is "On hold"; may be the same person as Dana Maria Rhea Whitfield, who is in the list'
    assert "who is in the list" in look[0].cells["Name"]["note"] and why[id(look[1])] == "x"
    kind = next(iter(collect.LOOK_KINDS.values()))
    look2, why2 = [rec("Kenjii Sato")], {}
    why2[id(look2[0])] = kind
    assert collect._Run._maybe_listed(look2, main, "Name", why2) == 1 and why2[id(look2[0])] == kind
