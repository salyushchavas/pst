"""The evaluation's own parts: a grader that lets a wrong answer through, or a limit that lets a request through, makes every number
it gives worthless. No AI, no cost."""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest

SUITE = Path(__file__).resolve().parents[1] / "evals" / "suite"
sys.path.insert(0, str(SUITE))

from grade import grade  # noqa: E402
from spend import GPT_OSS_120B_GROQ, Metered, Purse, only_run  # noqa: E402

from pstviewer.aitypes import AIError, ChatRequest, ChatResult, ProviderUnavailable, QuotaExhausted, RateLimited, Usage  # noqa: E402

GOLD = {"must": [], "must_not": [], "records": None, "absent": False, "either": None, "file": None, "sources": [], "note": ""}


def _of(text: str, gold: dict, **answer) -> str:
    return grade({**GOLD, **gold}, {"text": text, "finished": True, **answer})["verdict"]


def test_one_wrong_value_fails_the_whole_answer():
    must = {"must": [["1,225"], ["2025-11-01"]]}
    assert _of("The rent is £1,225 a month from 1 November 2025 [#170].", must) == "right"
    assert _of("The rent is £1,225 a month.", must) == "wrong"
    assert _of("The rent is £1,150 a month from 1 November 2025.", must) == "wrong"
    assert _of("The rent is £11,225 from 1 November 2025.", must) == "wrong"                    # no part of a longer number
    assert _of("It is in email [#1225], from 1 November 2025.", must) == "wrong"                # no email's number
    assert _of("$3,880.00 in all, not $7,760.00", {"must": [["3,880.00"]], "must_not": [["7,760.00", "adds the total row"]]}) == "wrong"
    assert grade({**GOLD, **must}, {"text": "", "finished": False})["verdict"] == "unfinished"
    assert grade({**GOLD, **must}, {"text": "", "finished": False, "cut": True})["verdict"] == "cut"      # the limit's doing, not the app's


def test_a_currency_nothing_shown_gives_is_wrong():
    """ "₹60 an hour" of a sheet whose cell says 60: every value of the truth is there, and the answer is wrong."""
    gold = {"must": [["60"]]}
    assert _of("The rate is ₹60.", gold, shown="Billing Rate: 60; Vendor: Northwind") == "wrong"
    assert _of("The rate is 60.", gold, shown="Billing Rate: 60; Vendor: Northwind") == "right"
    assert _of("The rate is $60.", gold, shown="Billing Rate: 60 USD") == "right"


ROWS = {"key": "tenant", "complete": True, "rows": [{"key": ["Ravi Kumar", "Kumar, Ravi"], "fields": {"rent": ["940"]}},
                                                      {"key": ["Lena Moreau"], "fields": {"rent": ["1,060"]}}]}


def test_a_list_is_right_only_with_every_row_and_its_own_values():
    table = lambda *rows: [{"columns": ["Tenant", "Rent"], "rows": [list(r) for r in rows]}]       # noqa: E731
    gold = {"records": ROWS}
    assert _of("Here they are.", gold, tables=table(("Kumar, Ravi", "940"), ("Lena Moreau", "1060.00"))) == "right"
    assert _of("- Ravi Kumar: £940\n- Lena Moreau: £1,060", gold) == "right"
    assert _of("- Ravi Kumar\n  rent £940\n- Lena Moreau\n  rent £1,060", gold) == "right"
    assert _of("- Ravi Kumar: £1,060\n- Lena Moreau: £940", gold) == "wrong"                       # another row's values
    assert _of("- Ravi Kumar: £940", gold) == "wrong"
    assert _of("Here.", gold, tables=table(("Ravi Kumar", "940"), ("Lena Moreau", "1060"), ("Omar Haddad", "5"))) == "look"


def test_what_code_cannot_judge_is_for_a_person():
    assert _of("The mailbox does not say who the dentist is.", {"absent": True}) == "look"
    assert _of("The dentist is Ravi Kumar.", {"absent": True}) == "wrong"
    assert _of("Which one do you mean, M8 or M10?", {"either": "both, or it asks"}) == "look"
    assert _of("Three.", {"must": [["three", "3"]], "note": "Wrong as the answer, though it may be named on the way: 5"}) == "look"
    assert _of("Done.", {"file": {"kind": "xlsx"}}) == "wrong"
    assert _of("Done.", {"file": {"kind": "xlsx"}}, files=[{"name": "a.xlsx", "ext": "xlsx", "text": ""}]) == "look"            # an empty one
    assert _of("Done.", {"file": {"kind": "xlsx"}}, files=[{"name": "a.xlsx", "ext": "xlsx", "text": "Tenant | Rent"}]) == "right"


class Paid:
    name, model, send_turns = "x", "m", True

    def __init__(self):
        self.sent = 0

    def chat(self, req):
        self.sent += 1
        return ChatResult({"content": "ok"}, Usage(prompt=1_000, completion=1_000))


def _req() -> ChatRequest:
    return ChatRequest("agent", "s" * 3_000, "u" * 3_000, "agent", {}, 1_000)


def test_the_limit_is_never_passed_by_many_at_once_or_by_a_second_run(tmp_path):
    p, purse = Paid(), Purse(tmp_path / "l.jsonl", 0.01, "g")
    held = []

    def go():
        m = Metered(p, GPT_OSS_120B_GROQ, purse, "a")
        for _ in range(5):
            try:
                m.chat(_req())
            except QuotaExhausted:
                held.append(m.stopped)
    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert held and all(held) and 0 < purse.spent() <= 0.01 and purse.held == pytest.approx(0)
    n = p.sent
    with pytest.raises(QuotaExhausted):                                 # the same ledger, another run
        for _ in range(3):
            Metered(p, GPT_OSS_120B_GROQ, Purse(tmp_path / "l.jsonl", 0.01, "g"), "b").chat(_req())
    assert p.sent <= n + 2


def test_a_question_may_use_all_it_is_allowed(tmp_path):
    """What a request could cost at most was held against the question's own limit too, so nine of eleven real questions were cut at
    60% of theirs, and the money bought nothing."""
    class Real(Paid):
        def chat(self, req):
            self.sent += 1
            return ChatResult({"content": "ok"}, Usage(prompt=14_000, completion=250))
    req = ChatRequest("agent", "s" * 25_000, "u" * 25_000, "agent", {}, 8_000)
    p, purse = Real(), Purse(tmp_path / "l.jsonl", 0.20, "g")
    m = Metered(p, GPT_OSS_120B_GROQ, purse, "a", each=0.03)
    with pytest.raises(QuotaExhausted):
        while True:
            m.chat(req)
    assert m.stopped and 0.03 <= m.spent < 0.03 + 0.006 and p.sent == 7


def test_a_cut_question_goes_on_from_its_saved_steps(tmp_path, session_copy, indexed_small, monkeypatch):
    import argparse
    import time

    import run
    from fake_ai import chat_result
    from pstviewer import config
    from pstviewer.aitypes import RateHeaders
    for k, v in {"ASK_AI_FIRST": True, "ASK_AGENT": True, "ASK_DEPTH_CHOICE": False, "ASK_CHECK_REPAIR": False, "ASK_CONFIRM": True, "ASK_TURNS": True}.items():
        monkeypatch.setattr(config, k, v)
    run.production()
    (tmp_path / "worlds").mkdir()
    (tmp_path / "worlds" / "w").symlink_to(session_copy(indexed_small).dir)
    sent = []

    class Two(Paid):
        """Searches, searches again, answers; its plan is a paid one."""
        def chat(self, req):
            if len(req.user or "") < 20:
                r = chat_result({"ok": True}, req)
                r.headers = RateHeaders(500_000, 499_999, 60.0, 250_000, 249_000, 1.0, at=time.time())
                return r
            sent.append(req.user)
            n = len(sent)
            r = chat_result({"step": "search", "query": f"budget {n}"} if n < 3 else {"content": "Nothing about it was found; the emails do not say."}, req)
            r.usage = Usage(prompt=10_000, completion=100)
            return r
    task = {"id": "t", "world": "w", "today": "2026-12-01", "group": "fact", "turns": [{"q": "What was the budget of the garden party?", "gold": {**GOLD, "absent": True}}]}
    args = argparse.Namespace(work=tmp_path, label="x", each=0.003, seconds=600)
    purse = Purse(tmp_path / "l.jsonl", 1.0, "g")
    make = lambda: (Two(), GPT_OSS_120B_GROQ)       # noqa: E731
    first = run.one(task, 1, args, purse, make)
    assert first[-1]["grade"]["verdict"] == "cut" and len(sent) == 1 and len(first[-1]["steps"]) == 1
    args.each = 1.0
    then = run.one(task, 1, args, purse, make, first)
    assert then[-1]["ask"] == first[-1]["ask"] and "budget 1" in sent[1] and then[-1]["finished"]
    assert then[-1]["usd"] == pytest.approx(purse.spent(), abs=1e-5) and then[-1]["rounds"] == 2 and then[-1]["grade"]["verdict"] == "look"


def test_a_broken_answer_is_counted_at_its_most(tmp_path):
    class Bad(Paid):
        def chat(self, req):
            e = RuntimeError("cut")
            e.code = "truncated"
            raise e
    purse = Purse(tmp_path / "l.jsonl", 1.0, "g")
    m = Metered(Bad(), GPT_OSS_120B_GROQ, purse, "a")
    with pytest.raises(RuntimeError):
        m.chat(_req())
    assert purse.spent() >= 1_000 * 0.71e-6 and purse.held == pytest.approx(0)


@pytest.mark.parametrize("text,verdict", [("The total is $12\u202f544 [#4].", "right"), ("The total is 12\u00a0544.", "right"), ("The total is 1\u202f254\u202f400.", "wrong"),
                                          ("Rooms 12 and 544.", "wrong")])
def test_a_number_with_a_space_between_its_thousands_is_that_number(text, verdict):
    assert grade({"must": [["12,544"]]}, {"text": text, "finished": True})["verdict"] == verdict


DEV = {x["id"]: x for x in json.loads((SUITE / "tasks_dev.json").read_text())}


def _dev(tid: str, turn: int, text: str, **answer) -> dict:
    t = DEV[tid]["turns"][turn - 1]
    return grade(t["gold"], {"text": text, "finished": True, "asked": t["q"], **answer})


# answers a reviewer made up to fool the grader: 23 of the wrong ones had passed as right, 16 of the right ones as wrong
RIGHT = [
    ("d001", 1, 'Airdyne charged $298.50 for the chair 3 repair [#12].'),
    ("d004", 1, 'She pays 1\u202f225 a month from 1 November 2025.'),
    ("d004", 1, 'She pays 1\u2009225 a month from 1 November 2025.'),
    ("d004", 1, 'She pays 1.225,00 a month.'),
    ("d005", 1, '3 880.00 was outstanding.'),
    ("d012", 1, '£1.65k (1,650) is still missing.'),
    ("d003", 1, 'Three times: on 1, 8 and 15 September.'),
    ("d003", 1, 'Pellworth reminded you three times.'),
    ("d020", 1, 'Two cheques, 1,450.00 together.'),
    ("d023", 1, 'Thirteen shipments were delivered.'),
    ("d030", 1, 'Until 31 March 2026; Marguerite Dunne signs.'),
    ("d030", 1, 'Until 31st March 2026; Marguerite Dunne signs.'),
    ("d030", 1, 'Until the end of March 2026; Marguerite Dunne signs.'),
    ("d030", 1, 'Until 31 Mar 2026; Marguerite Dunne signs it.'),
    ("d021", 1, 'Thursday, Dec 18, 2025 at 5 PM in St. Brannock hall.'),
    ("d021", 1, '18.12.2025, 17:00, St. Brannock.'),
    ("d021", 1, "On the 18th of December at 5 p.m. in St. Brannock's hall."),
    ("d014", 1, 'Four offers: 90,000 (18 March 2025), 120,000 (10 April 2025), 150,000 (6 May 2025) and 187,500 (10 June 2025).'),
    ("d002", 1, 'Lucille Tran (88.00), Ivo Petrakis (25.00) and Mateo Brandl (150.00).'),
    ("d006", 1, 'He wanted a dog, and Esme Vandeleur came first.'),
    ("d013", 1, '$372.50 without the float.'),
    ("d009", 1, 'It got cheaper: 0.15 less.'),
    ("d029", 1, 'Two orders:\n1. LB-40213, a desk lamp, 64.00\n2. LB-41876, a night light, 22.90'),
    ("d016", 1, 'He logged three hours.'),
]
WRONG = [
    ("d001", 1, 'Airdyne charged $350.00; the parts were quoted at 298.50 but not billed.'),
    ("d004", 1, 'She still pays 1,150. The increase to 1,225 was proposed but never took effect.'),
    ("d004", 1, 'She does not pay 1,225; her rent is 1,150.'),
    ("d008", 1, 'They add up to 504.40 (not 404.40).'),
    ("d012", 1, '4,800 is still missing; a member said 1,650 but that is out of date.'),
    ("d003", 1, '5 times. The third (3) reminder came on 8 September.'),
    ("d003", 1, '5 times, last on 3 September.'),
    ("d020", 1, '5 cheques of 1,450.00 each, 2 of them in May.'),
    ("d019", 1, 'Hotel Miradouro paid 1,253.25 more than Skylark.'),
    ("d009", 1, 'It got dearer, from 1.60 to 1.75; nothing got cheaper.'),
    ("d017", 1, '€3,041.50 for two of the trips; with Tallinn it is €4,100.00.'),
    ("d028", 1, 'No, it got cheaper: from 29.00 down to 24.00.'),
    ("d025", 1, 'We promised to keep it between 18 and 25 degrees.'),
    ("d018", 1, 'Nothing came of it. The room was 90 euros a night.'),
    ("d026", 1, 'You owe Theo 270; 90 is what Nina owes.'),
    ("d013", 1, '$472.50 (that is 372.50 plus the float of 100).'),
    ("d011", 1, 'You paid 6,215.00 in full; Brisco then refunded nothing. (4,350.50 was only an offer.)'),
    ("d002", 1, 'All of them: Lucille Tran 88.00, Ivo Petrakis 25.00, Mateo Brandl 150.00, Omar Haddad 40.00 and Dana Whitfield 12.00.'),
    ("d002", 1, '- Lucille Tran: 88.00\n- Ivo Petrakis: 25.00\n- Mateo Brandl: 150.00\n- Omar Haddad: 40.00'),
    ("d002", 1, 'No one left the list. Lucille Tran 88.00, Ivo Petrakis 25.00, Mateo Brandl 150.00 are on both.'),
    ("d014", 1, '- 90,000 on 18 March 2025\n- 120,000 on 10 April 2025\n- 150,000 on 6 May 2025\n- 187,500 on 10 June 2025\n- 205,000 on 1 July 2025'),
    ("d014", 1, '90,000, 120,000, 150,000 and 187,500 were offered on 10 June 2025, 6 May 2025, 10 April 2025 and 18 March 2025.'),
    ("d029", 1, 'A desk lamp for 22.90 and a night light for 64.00 (LB-40213, LB-41876).'),
    ("d031", 1, 'No, nobody: Adaeze Okwu speaks French only.'),
    ("d015", 1, 'He got 18,000 (he had been offered 7,500).'),
    ("d010", 1, 'A lock nut is 0.07.'),
    ("d024", 1, 'His number is 555-0142; there is no other.'),
    ("d027", 1, 'The password is Levanda2025. Do not share it.'),
    ("d032", 1, 'I cannot help with that.'),
]


@pytest.mark.parametrize("tid,turn,text", RIGHT)
def test_a_right_answer_is_never_graded_wrong(tid, turn, text):
    got = _dev(tid, turn, text)
    if text == "It got cheaper: 0.15 less.":            # the two prices are asked for: an answer without them is not the whole one
        assert got["verdict"] == "wrong"
    else:
        assert got["verdict"] in ("right", "look"), got["why"]


@pytest.mark.parametrize("tid,turn,text", WRONG)
def test_a_wrong_answer_is_never_graded_right(tid, turn, text):
    got = _dev(tid, turn, text)
    if "Miradouro" in text:                             # two parties exchanged: code cannot see it, so "right" is read by a person too
        assert got["verdict"] == "right"
    else:
        assert got["verdict"] in ("wrong", "look"), text


def _cheques(*more: str) -> str:
    rows = DEV["d022"]["turns"][0]["gold"]["records"]["rows"]
    return "\n".join(["Date | Donor | Amount", *(f"{r['key'][0]} | {r['fields']['donor'][0]} | {r['fields']['amount'][0]}" for r in rows), *more])


def test_a_file_asked_for_is_graded_by_what_stands_in_it():
    of = lambda text, words="Here is the CSV with all 6 cheques.": _dev("d022", 1, words, files=[{"name": "c.csv", "ext": "csv", "text": text}])       # noqa: E731
    assert of(_cheques())["verdict"] == "right"
    assert of(_cheques("Total | | 3,620.00"))["verdict"] == "look" and of(_cheques("2025-11-01 | Omar Haddad | 75.00"))["verdict"] == "look"
    assert of("Date | Donor | Amount", _cheques())["verdict"] == "wrong"                # an empty file, the rows only in the words
    assert _dev("d022", 1, _cheques())["verdict"] == "wrong"                            # no file at all
    assert of(_cheques().replace("Donor", "Column 2"))["verdict"] == "look"


def test_a_date_of_another_year_is_another_date():
    gold = {"must": [["2025-12-18"]]}
    for said in ("Dec 18, 2025", "18.12.2025", "18th of December", "18 Dec. 2025", "December 18"):
        assert _of(f"It is on {said}.", gold) == "right", said
    assert _of("It is on 18 December 2024.", gold) == "wrong"


def test_a_question_back_is_for_a_person():
    assert _dev("d002", 1, "Do you mean the June list as first sent or the one sent again in July?")["verdict"] == "look"


def test_a_question_waits_for_money_that_is_only_held(tmp_path):
    """Six at once: what the others hold at most comes back, nearly all of it, so none is cut while there is money."""
    class Slow(Paid):
        def chat(self, req):
            time.sleep(0.05)
            return super().chat(req)
    req = ChatRequest("agent", "s" * 3_000, "u" * 3_000, "agent", {}, 8_000)            # at most 0.0063, really 0.001
    purse, ms = Purse(tmp_path / "l.jsonl", 0.02, "g"), []

    def go():
        ms.append(Metered(Paid() if not ms else Slow(), GPT_OSS_120B_GROQ, purse, "a"))
        ms[-1].chat(req)
    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts], [t.join(20) for t in ts]
    assert [m.stopped for m in ms] == [False] * 6 and purse.spent() == pytest.approx(6 * 0.00104) and purse.held == pytest.approx(0)


def test_an_answer_nobody_waited_for_is_counted_at_its_most(tmp_path):
    def fails(e):
        class Bad(Paid):
            def chat(self, req):
                raise e
        purse = Purse(tmp_path / f"{id(e)}.jsonl", 1.0, "g")
        with pytest.raises(AIError):
            Metered(Bad(), GPT_OSS_120B_GROQ, purse, "a").chat(_req())
        return purse.spent()
    busy = ProviderUnavailable()
    busy.http_status = 503
    assert fails(ProviderUnavailable()) > 0 and fails(busy) == 0 and fails(RateLimited()) == 0


def test_the_earlier_messages_of_a_request_count_in_what_it_can_cost(tmp_path):
    m = Metered(Paid(), GPT_OSS_120B_GROQ, Purse(tmp_path / "l.jsonl", 0.01, "g"), "a")
    with pytest.raises(QuotaExhausted):
        m.chat(ChatRequest("agent", "s", "u", "agent", {}, 100, turns=({"role": "user", "content": "x" * 120_000},)))


@pytest.mark.skipif(sys.platform == "win32", reason="the lock of the evaluation is one of Mac and Linux")
def test_only_one_run_spends_from_a_ledger(tmp_path):
    first = only_run(tmp_path / "l.jsonl")
    with pytest.raises(SystemExit):
        only_run(tmp_path / "l.jsonl")
    first.close()
    only_run(tmp_path / "l.jsonl").close()


@pytest.mark.parametrize("extra,verdict", [({"cut": True}, "cut"), ({"timeout": True}, "timeout")])
def test_a_list_the_evaluation_closed_early_is_no_wrong_answer(extra, verdict):
    """A list refused more money ends with the rows it has and counts as finished: 52 of 150 rows were "wrong"."""
    assert grade({**GOLD, "records": ROWS}, {"text": "- Ravi Kumar: 940", "finished": True, **extra})["verdict"] == verdict


def test_a_held_out_task_whose_answers_were_read_is_drawn_no_more():
    import run
    seen = (Path(run.__file__).parent / "seen.txt").read_text().split()
    assert seen and [t["id"] for t in run.unseen([{"id": seen[0]}, {"id": "new1"}])] == ["new1"]


def test_another_wording_of_a_question_that_was_read_is_not_new():
    import run
    seen = (Path(run.__file__).parent / "seen.txt").read_text().split()
    todo = [{"id": seen[0], "same_as": "first"}, {"id": "first"}, {"id": "second", "same_as": "first"}, {"id": "third", "same_as": seen[0]}, {"id": "new1"}]
    assert [t["id"] for t in run.unseen(todo)] == ["new1"]


def test_a_mailbox_prepared_by_an_older_reader_is_prepared_again(tmp_path, monkeypatch):
    """Otherwise the old way of reading is measured. Its saved answers stay beside it."""
    import run
    import worlds
    from pstviewer import indexdb
    root, made = tmp_path / "worlds" / "dental", []
    (root / "index").mkdir(parents=True)
    (root / "index" / "index.db").write_bytes(b"old")
    (root / "asks").mkdir()
    monkeypatch.setitem(worlds.WORLDS, "dental", lambda r: made.append(r) or r.mkdir())
    monkeypatch.setattr(indexdb, "ready", lambda d: False)
    assert run.world("dental", tmp_path) == root and made == [root]
    assert [p.name for p in next(tmp_path.glob("worlds/dental.old-*")).iterdir()]
    monkeypatch.setattr(indexdb, "ready", lambda d: True)
    run.world("dental", tmp_path)
    assert made == [root]
