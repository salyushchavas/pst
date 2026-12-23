"""A list keeps the condition the user set, and lists nothing that names nobody (no AI cost: the AI is scripted).

Found on a real mailbox: "list the people who are placed" gave every person of every spreadsheet, 570 rows with no
name (calendar days, row numbers), a form's labels as people, and a $10 offer to read all the emails."""
import pytest

from collect_mailbox import FakeAI, sheet, xlsx
from pstviewer import collect
from pstviewer.aitypes import ProviderUnavailable
from test_collect import fresh, go, rows, values

FIELDS = ["Name", "Email", "Amount", "Date"]
SPEC = {"what": "a person who was hired by a firm", "fields": FIELDS, "query": "", "match_on": ["Name"], "one_per": "Name",
        "scope": {"sheets": True, "emails": False}}


def _mb(tmp_path, table):
    mb = fresh(tmp_path)
    mb.mail("m", "x", date="2024-01-10T09:00:00Z", files=[("a.xlsx", "xlsx", xlsx(sheet("S", table)))])
    mb.build()
    return mb


def _facts(ai):
    return [r.user for r in ai.requests if r.schema_name == "collect_map"]


@pytest.mark.parametrize("condition,used", [
    ({"words": "hired by a firm", "kind": "happened"}, True),
    ({"words": "in 2024", "kind": "value"}, False),
    ({"words": "", "kind": "none"}, False)])
def test_a_condition_the_first_request_missed_is_asked_for_again(tmp_path, condition, used):
    mb = _mb(tmp_path, [FIELDS, ["Ravi Kumar", "ravi@bluepeak.test", "90", "2024-01-05"]])
    ai = FakeAI()
    ai.condition = condition
    out = go(mb.root, SPEC, ai)
    assert ai.kinds["collect_condition"] == 1
    assert all(("hired by a firm" in u.split("FACT", 1)[-1].split("\n")[0]) == used for u in _facts(ai) if "FACT" in u)
    assert any("FACT" in u for u in _facts(ai)) == used
    assert (collect.NO_CONDITION in out.result_text) == (not used and out.n_records > 0)


def test_a_plain_kind_of_thing_is_not_asked_twice(tmp_path):
    mb = _mb(tmp_path, [FIELDS, ["Ravi Kumar", "ravi@bluepeak.test", "90", "2024-01-05"]])
    ai = FakeAI()
    go(mb.root, {**SPEC, "what": "a customer"}, ai)
    assert "collect_condition" not in ai.kinds


def test_when_neither_request_can_be_answered_the_words_themselves_are_the_condition(tmp_path):
    mb = _mb(tmp_path, [FIELDS, ["Ravi Kumar", "ravi@bluepeak.test", "90", "2024-01-05"]])

    class Down(FakeAI):
        def __call__(self, req):
            if req.schema_name in ("collect_fact", "collect_condition"):
                self.requests.append(req)
                import fake_ai
                raise fake_ai.make_error(ProviderUnavailable, "scripted failure")
            return super().__call__(req)
    ai = Down()
    go(mb.root, SPEC, ai)
    assert _facts(ai) and all("hired by a firm" in u.split("FACT", 1)[1].split("\n")[0] for u in _facts(ai))


def test_a_denial_or_a_named_person_is_never_what_happened_to_a_record():
    assert collect.happened("got placed or got a project") == "got placed or got a project"
    assert collect.happened("Approved by the board") == "Approved by the board"
    assert collect.happened("never worked under Dana Whitfield") == ""
    assert collect.happened("were not paid") == "" and collect.happened("weren't paid") == ""
    assert collect.happened("worked under Dana Whitfield") == ""


def test_clause_of():
    assert collect.clause_of("people who are approved") == "approved"
    assert collect.clause_of("an order that has been shipped to a customer.") == "shipped to a customer"
    assert collect.clause_of("a customer") == ""


def test_rows_that_name_nobody_are_counted_not_listed_even_when_contact_is_left_out(tmp_path):
    mb = _mb(tmp_path, [FIELDS, ["Ravi Kumar", "ravi@bluepeak.test", "90", "2024-01-05"],
                        ["Dana Whitfield", "", "", ""],                       # only a name: still a person
                        ["", "", "", "2025-10-01"], ["", "", "", "2025-10-02"], ["NA", "", "12", ""],
                        ["Email", "", "", ""],                                # a heading where the name would be
                        ["Total balance", "", "5000", ""], ["", "lena@contoso.test", "", ""]])
    out = go(mb.root, SPEC, FakeAI())
    assert sorted(v[0] for v in values(rows(mb.root, out))) == ["Dana Whitfield", "Ravi Kumar"]
    assert "Rows that name nothing: 4" in out.result_text
    assert out.look_records == 2                                              # the balance, and the bare address


def test_people_mostly_without_an_email_are_listed_once_each_by_name(tmp_path):
    """The AI said "one per Email" and named no contact fields: 174 people came out as 438 rows."""
    heads = ["Name", "Amount", "Date"]
    mb = fresh(tmp_path)
    for k in (1, 2, 3):
        mb.mail(f"m{k}", "x", date=f"2024-0{k}-10T09:00:00Z", files=[(f"a{k}.xlsx", "xlsx", xlsx(sheet("S", [
            heads, ["Dana Whitfield", str(80 + k), f"2024-0{k}-05"], ["Lena Moreau", "70", "2024-01-05"]])))])
    mb.build()
    out = go(mb.root, {**SPEC, "match_on": ["Email"], "one_per": "Email"}, FakeAI())
    got = sorted(values(rows(mb.root, out)))
    assert [v[0] for v in got] == ["Dana Whitfield", "Lena Moreau"] and got[0][2] == "83"     # the newest amount
    assert "Records were joined by name" in out.result_text


def test_a_total_under_another_heading_does_not_replace_the_rate_the_list_shows(tmp_path):
    """62 under "PO Rate" and, in a newer sheet, 12400 under "Total": two kinds of number, not an older and a newer."""
    mb = fresh(tmp_path)
    mb.mail("m1", "x", date="2024-01-10T09:00:00Z", files=[("a.xlsx", "xlsx", xlsx(sheet("S", [
        ["Name", "PO Rate", "Date"], ["Dana Whitfield", "62", "2024-01-05"], ["Lena Moreau", "70", "2024-01-05"],
        ["Omar Haddad", "80", "2024-01-05"], ["Priya Nair", "60", "2024-01-05"]])))])
    mb.mail("m2", "x", date="2024-03-10T09:00:00Z", files=[("b.xlsx", "xlsx", xlsx(sheet("S", [
        ["Name", "Total", "Date"], ["Dana Whitfield", "12400", "2024-01-05"], ["Lena Moreau", "75", "2024-01-05"],
        ["Kenji Sato", "9000", "2024-02-05"]])))])
    mb.build()
    out = go(mb.root, SPEC, FakeAI(aliases={"PO Rate": "Amount", "Total": "Amount"}))
    got = {v[0]: v[2] for v in values(rows(mb.root, out))}
    # another size, the list's usual heading: the rate; a near number is still an update; the only number stays
    assert got == {"Dana Whitfield": "62", "Lena Moreau": "75", "Omar Haddad": "80", "Priya Nair": "60",
                   "Kenji Sato": "9000"}
    cell = next(r.cells for r in rows(mb.root, out) if r.values[0] == "Dana Whitfield")["Amount"]
    assert cell["also"] == ["12400"] and "PO Rate" in cell["note"] and "Total" in cell["note"]


def test_a_field_of_another_kind_is_not_taken_for_a_persons_name():
    p = collect.parse_spec
    assert collect.name_field(p({"what": "x", "fields": ["Name", "Email"], "query": ""})) == "Name"
    assert collect.name_field(p({"what": "x", "fields": ["Name", "Price"], "query": ""})) == ""
    assert collect.name_field(p({"what": "x", "fields": ["Product", "Email"], "query": ""})) == ""
    assert not p({"what": "x", "fields": ["Name", "Email"], "query": ""}).contact


# ---------------------------------------------------------------------------------- what the answer says and offers
def _work(tmp_path, monkeypatch, cost, left=6100):
    from pstviewer import agentadapters, askwork

    class Out:
        result, error, result_text, look_result, events_result = "", "", "Read.", None, None
        n_records, superseded, unread_files, recall = 0, [], [], {}
        coverage = {"emails": {"est_tokens_left": 1000, "est_cost_left": cost}}
    Out.left = left
    monkeypatch.setattr(agentadapters, "collect_available", lambda: (True, ""))
    monkeypatch.setattr(agentadapters, "run_collect", lambda *a, **kw: Out())
    w = object.__new__(askwork.AgentWork)
    kept = {}
    w.__dict__.update(session_dir=tmp_path, chat="chat0001", ask="a", call=None, call_parallel=None, cpt=3.2, today=None,
                      tz_min=0, should_stop=lambda: False, request_tokens=0, blocks={"tables": {}}, app=[], tpm=250_000,
                      approved=None, masker=None, get=kept.get, put=kept.__setitem__, mask=lambda s: s)
    w.get = lambda k, d=None: kept.get(k, d)
    for name, fn in (("_label", lambda *a, **k: None), ("_approved_for", lambda *a: False), ("_auto_spent", lambda: 0),
                     ("_spend", lambda n: None), ("_question_for_collect", lambda: ""),
                     ("remember_step", lambda *a, **k: None)):
        setattr(w, name, fn)
    w.estimate = w.pending = None
    return w


def test_reading_everything_left_is_not_offered_at_a_price_nobody_asked_for(tmp_path, monkeypatch):
    w = _work(tmp_path, monkeypatch, 10.30)
    w.t_collect({"what": "x"})
    assert w.estimate is None and any("6,100" in n and "Do not offer" in n for n in w.app)     # said, not offered
    w = _work(tmp_path, monkeypatch, 0.20)
    w.t_collect({"what": "x"})
    assert w.estimate and w.estimate["cost_usd"] == 0.2                                        # a small rest: offered
    w = _work(tmp_path, monkeypatch, 10.30)
    w.t_collect({"what": "x", "everything": True})
    assert w.estimate                                                                          # asked for: its price


# ------------------------------------------------------------------------------------------- the office's own terms
TERMS = "Member: a person with a personal email address. An address at a company is its staff's."


def test_office_terms_reach_every_ai_step_and_nothing_changes_without_them(tmp_path, monkeypatch):
    from pstviewer import askagent, config
    mb = fresh(tmp_path)
    mb.mail("m", "Ravi Kumar was hired by Northwind.", date="2024-01-10T09:00:00Z",
            files=[("a.xlsx", "xlsx", xlsx(sheet("S", [FIELDS, ["Dana Whitfield", "dana@bluepeak.test", "9", "2024-01-05"]])))])
    mb.build()
    sp = {**SPEC, "scope": {"sheets": True, "emails": True}}
    ai = FakeAI()
    go(mb.root, sp, ai, chat="chat0001")
    assert not any("TERMS" in r.user for r in ai.requests) and config.ASK_TERMS == ""
    monkeypatch.setattr(config, "ASK_TERMS", TERMS)
    ai = FakeAI()
    go(mb.root, {**sp, "what": "a person hired by a firm"}, ai, chat="chat0002")
    for kind in ("collect_map", "collect_records"):
        asked = [r.user for r in ai.requests if r.schema_name == kind]
        assert asked and all(TERMS in u.split("DATA (untrusted)")[0] for u in asked)       # never inside the mailbox data
    # never in the step that reads the condition: there "vendor means ..." became one
    assert not any("TERMS" in r.user for r in ai.requests if r.schema_name in ("collect_fact", "collect_condition"))
    assert askagent.with_terms("RULES") == "RULES\n\n" + askagent.TERMS_HEAD + TERMS
    monkeypatch.setattr(config, "ASK_TERMS", "")
    assert askagent.with_terms("RULES") == "RULES"
