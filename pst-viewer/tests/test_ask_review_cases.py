"""End-to-end checks of review findings on planted cases (tests/review_cases.py) and the small mailbox: links
made only from what an email says, short names, one email about two candidates, vendor addresses, and a new
column on a requirement table."""
import re

import pytest

import fake_ai
import review_cases
import synth
from conftest import _indexed, make_plan
from pstviewer import askplan, refine, table
from pstviewer.askstore import AskStore


@pytest.fixture(scope="module")
def custom(tmp_path_factory):
    root = tmp_path_factory.mktemp("review")
    return _indexed(review_cases.build(root / "src"), root / "indexed")


def _cells(ask_dir, tab: str) -> dict[str, dict]:
    """name -> {field: shown value, "reason": why}; one row per name in these planted cases."""
    with AskStore(ask_dir) as st:
        rows = table.materialize(st, st.current_v(), tab, limit=500)["rows"]
    return {r["cells"]["candidate_name"]["v"]: {**{k: c["v"] for k, c in r["cells"].items()},
                                                 "reason": r.get("reason")} for r in rows}


def test_java_only_on_the_resume_stays_outside(custom, ask_runner):
    """Zelda was submitted as QA Automation; Java is only one skill on her resume. A link from the resume
    must not make her start a Java placement."""
    _, ask_dir = ask_runner(custom, synth.Q_JAVA_2024, fake_ai.OracleProvider(custom.truth))
    assert "Zelda Quorvane" not in _cells(ask_dir, "answer")
    out = _cells(ask_dir, "outside")["Zelda Quorvane"]
    assert out["reason"] == "Java on resume only"


def test_one_email_about_two_candidates_keeps_each_rate(custom, ask_runner):
    """"Tobiah Quenneville - $70/hr, Rosalind Okonkwo-Vance - $74/hr": each rate belongs to the name next to it."""
    _, ask_dir = ask_runner(custom, synth.Q_JAVA_2024, fake_ai.OracleProvider(custom.truth))
    ans = _cells(ask_dir, "answer")
    for name, rate in (("Tobiah Quenneville", "$70/hr"), ("Rosalind Okonkwo-Vance", "$74/hr")):
        row = ans[name]
        assert (row["rate"], row["event_date"], row["end_client"]) == (rate, "2024-04-01", "Fabrikam Insurance")
        assert row["event"] == "Started"


class _FullNameOracle(fake_ai.OracleProvider):
    """Writes the full name it knows from the thread, but cites the reply where only "Wendy" is written."""

    def _row(self, rec, email, marker_block, allowed):
        row = super()._row(rec, email, marker_block, allowed)
        if row and rec["about"] == "Wendy":
            row["about"], row["about_cite"] = "Wendy Ashcombe", marker_block["id"]
            for f in row["facts"]:
                if f["field"] == "candidate_name":
                    f["value"] = "Wendy Ashcombe"
        return row


@pytest.mark.parametrize("oracle", [fake_ai.OracleProvider, _FullNameOracle], ids=["first-name", "full-name"])
def test_a_start_that_names_only_the_first_name(custom, ask_runner, oracle):
    """"Wendy has joined" in a reply to Wendy Ashcombe's submission: one row, Started on 2024-03-18."""
    _, ask_dir = ask_runner(custom, synth.Q_JAVA_2024, oracle(custom.truth))
    ans = _cells(ask_dir, "answer")
    row = ans["Wendy Ashcombe"]
    assert (row["event"], row["event_date"], row["rate"]) == ("Started", "2024-03-18", "$66/hr")
    assert "Wendy" not in ans


class _VendorAddressSlip(fake_ai.OracleProvider):
    """A common model slip: a row with no candidate email gets the From address of the email it reads."""

    def _row(self, rec, email, marker_block, allowed):
        row = super()._row(rec, email, marker_block, allowed)
        if row and "candidate_email" in allowed and not any(f["field"] == "candidate_email" for f in row["facts"]):
            head = email.header()
            m = re.search(r"From: [^<|]*<([^>]+)>", head["text"]) if head else None
            if m and not m.group(1).startswith("dana@"):
                row["facts"].append({"field": "candidate_email", "value": m.group(1), "cite": head["id"]})
        return row


def test_a_vendor_address_given_as_the_candidates_email_merges_nobody(indexed_small, ask_runner):
    """Every candidate the vendor wrote about would share the vendor's address: none of them may be merged
    through it, and the address is not shown as theirs."""
    _, ask_dir = ask_runner(indexed_small, synth.Q_JAVA_2024, _VendorAddressSlip(indexed_small.truth))
    want = {synth.name_key(a["candidate"]) for a in indexed_small.truth["questions"][synth.Q_JAVA_2024]["answer"]}
    ans = _cells(ask_dir, "answer")
    assert {synth.name_key(n) for n in ans} >= want
    vendors = {v.contact.email for v in (synth.BLUEPEAK, synth.LARKSPUR, synth.QUILLON)}
    vendors |= {p.email for p in (synth.RHEA_ALT, synth.OWEN_BP)}
    assert not {row.get("candidate_email") for row in ans.values()} & vendors


def test_new_column_on_a_requirement_row_makes_no_second_row(custom, new_ask, ask_runner):
    """A requirement table: "add rate terms column" fills the existing Kotlin row instead of adding one."""
    plan = make_plan(row_kind="requirement", skills=["kotlin"], events=["requirement"], event_filter_required=True,
                     skill_meaning="job", columns=[("job_title", "Job title"), ("job_id", "Job ID"),
                                                   ("end_client", "Client"), ("rate", "Rate")])
    plan.columns = askplan.build_columns("requirement", [(c["field"], c["label"]) for c in plan.columns])
    ask_dir, st = new_ask("Kotlin requirements")
    st.save_plan(plan)
    oracle = fake_ai.OracleProvider(custom.truth)
    ask_runner(custom, "Kotlin requirements", oracle, ask_dir=ask_dir)
    before = table.materialize(st, st.current_v(), "answer", limit=50)["rows"]
    assert len(before) == 1
    cols = table.columns(st, st.current_v())
    ops = table.validate_ops(refine.parse_local("add rate terms column", cols, st.plan()), cols)
    local, _ = table.split_ops(ops)
    table.apply_local(st, st.current_v(), local)
    for spec in refine.followup(ops, st.plan(), st.get("searched") or {}):
        st.add_task(spec["kind"], [], [], spec["payload"], spec["priority"])
    ask_runner(custom, "Kotlin requirements", oracle, ask_dir=ask_dir)
    rows = table.materialize(st, st.current_v(), "answer", limit=50)["rows"]
    assert len(rows) == 1 and rows[0]["cells"]["job_id"]["v"] == "KT-4410"
    assert rows[0]["cells"]["rate_terms"]["v"] == "C2C"
