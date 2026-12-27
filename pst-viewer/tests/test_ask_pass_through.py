"""Every message typed in the Ask chat goes to the lookup AI, and the chat shows whatever the AI replies, whole and as
it wrote it (owner, 2026-12-17: "what i told everything should be ai", "dont cut the ai replies … what ever api reply
show here"). End to end through the FastAPI endpoints, with a scripted fake AI (never Groq): no rule reads a message
to decide where it goes or what to say (no PLAN, no REFINE, no list built from its words, no template), the reply
is stored exactly as written (only cites numbered and the first table taken out to be shown as a grid), a reply
that stops at the output limit is continued until it is whole, and no app sentence is added.
Synthetic mailbox only (owner dana@acmetalent.test)."""
import io
import re
import time
import zipfile

import pytest

pytest.importorskip("httpx")

import fake_ai  # noqa: E402
from fake_ai import ScriptedProvider, chat_result  # noqa: E402
from pstviewer import askagent, askjob, config  # noqa: E402
from pstviewer.aitypes import AuthFailed, OutputTruncated  # noqa: E402
from pstviewer.sessions import FINAL_STATES, manager  # noqa: E402
from test_ask_api import H, site  # noqa: E402,F401  (site is a fixture)

# as the site runs: the AI reads every message first, and looks things up itself
pytestmark = [pytest.mark.ai_first, pytest.mark.agent]

# What the app itself used to say in the AI's place, or under it: none of it may show any more
APP_SENTENCES = (
    "No email containing", "No emails matched", "Listed ", " row.", "rows.", "was not found", "Not stated",
    askagent.NOT_LOOKED_UP, askagent.CUT_NOTE, askagent.ROWS_NOTE.split("{")[0], askjob.NOT_CONFIRMED,
    askjob.NO_ANSWER, askjob.NO_ANSWER_LOOKED, "cut off", "Answered from", "write it shorter", "I found",
    "were left out", "Asked as a new question", "Nothing was looked up",
)


def reply(text: str):
    """The AI answers with this text (a reply with no function call)."""
    return lambda req: chat_result({"content": text}, req)


def call(tool: str, **args):
    """The AI calls one of the mailbox functions."""
    return lambda req: chat_result({"step": tool, **args}, req)


def cut(partial: str) -> OutputTruncated:
    """The AI's reply stopped at the output-token limit (finish_reason "length") after writing `partial`."""
    return OutputTruncated(partial=partial)


def _ai(monkeypatch, steps) -> ScriptedProvider:
    """The AI for the asks started from now on: these replies, in order, and nothing else (no fallback: a request
    the script does not expect fails the test)."""
    provider = ScriptedProvider(list(steps))
    monkeypatch.setattr(manager, "ask_launcher", fake_ai.thread_ask_launcher(provider))
    return provider


def _wait(s, aid: str, timeout: float = 30) -> dict:
    end = time.monotonic() + timeout
    while True:
        a = s.get(aid)
        if a["state"] in FINAL_STATES and not manager.ask_active(s.sid, aid):
            return a
        assert time.monotonic() < end, f"ask still {a['state']}: {a['label']}"
        time.sleep(0.05)


def _first(s, text: str) -> dict:
    """The first message of a chat, as the page sends it."""
    r = s.c.post(s.url("/asks"), json={"request": text, "kind": "question", "depth": "moderate"}, headers=H)
    assert r.status_code == 201, r.text
    return _wait(s, r.json()["id"])


def _next(s, after: dict, text: str) -> dict:
    """A message typed after an answer, as the page sends it: kept with that answer, then asked with it."""
    r = s.post(after["id"], "/refine", {"text": text, "base_v": after["current_v"], "open": True})
    assert r.status_code == 200, r.text
    j = r.json()
    # whatever it says, it is the next question, exactly as typed: never a change, a file, a list or a reply here
    assert j["kind"] == "new" and j["question"] == text, j
    body = {"request": j["question"], "shown": text, "kind": "question", "depth": "moderate",
            "from": {"ask": after["id"], "n": j["n"]}}
    r = s.c.post(s.url("/asks"), json=body, headers=H)
    assert r.status_code == 201, r.text
    return _wait(s, r.json()["id"])


def _shown(s, a: dict) -> str:
    """What the chat shows for an answer, as markdown: its words, with its grid (the AI's first table, every row)
    where it stood. The rendering only: cites are [1] [2], the grid's cells hold no cite marks."""
    ans = a["answer"]
    text = ans["text"]
    if not ans.get("table"):
        return text
    t = s.table(a["id"], limit=200)
    rows, total = list(t["rows"]), t["total"]
    while len(rows) < total:
        rows += s.table(a["id"], limit=200, offset=len(rows))["rows"]
    cols = [c for c in t["columns"] if not c.get("hidden")]
    grid = ["| " + " | ".join(c["label"] for c in cols) + " |", "|" + "---|" * len(cols)]
    grid += ["| " + " | ".join(str((r["cells"].get(c["key"]) or {}).get("v") or "") for c in cols) + " |"
             for r in rows]
    at = ans.get("table_at")
    if at is None:
        return f"{text}\n\n" + "\n".join(grid) if text else "\n".join(grid)
    above, under = text[:at].strip(), text[at:].strip()
    return "\n\n".join(x for x in (above, "\n".join(grid), under) if x)


def _no_app_sentence(a: dict) -> None:
    ans = a["answer"]
    assert ans is not None and ans["agent"] is True
    shown = " ".join([ans["text"], str(ans.get("read_note") or ""), str(ans.get("left_out") or ""),
                      str(a.get("empty_label") or ""), str(a.get("count_by") or "")])
    for x in APP_SENTENCES:
        assert x not in shown, (x, shown)
    assert not ans.get("read_note") and not ans.get("left_out") and not ans.get("dropped")


def _only_the_ai(provider: ScriptedProvider) -> None:
    """Every request went to the lookup AI: no PLAN, no REFINE, no reading call of another engine."""
    assert provider.requests, "the AI was never asked"
    assert {r.purpose for r in provider.requests} == {"agent"}, [r.purpose for r in provider.requests]


def _asked(req) -> str:
    return fake_ai.between(req.user, "Question:\n<<<\n", "\n>>>") or ""


# ---------------------------------------------------------------------------------- every message reaches the AI
@pytest.mark.parametrize("text, said", [
    ("hey hi", "Hey! How can I help you with this mailbox today?"),
    ("hi", "Hi there. Ask me anything about these emails."),
    ("thanks", "You're welcome! Anything else?"),
    ("what can you do", "I can search, count and read the emails in this mailbox, and answer questions about "
                        "them:\n\n- who sent what, and when\n- **rates**, placements and submissions\n- drafts "
                        "of replies\n\nAsk me anything."),
    ("what does C2C mean", "**C2C** means *corp-to-corp*: the consultant bills through their own company, not "
                           "on your payroll (W-2)."),
    ("hey hi how are you", "I'm doing well, thanks for asking! What would you like to know about your emails?"),
    ("asdf", "That looks like a typo. What would you like to know?"),
])
def test_a_first_message_of_any_kind_gets_the_ai_reply_as_written(site, monkeypatch, text, said):
    """ "hey hi" got the app's "No email containing “hey hi” was found.": every message goes to the AI, which
    replies in its own words, and the chat shows that reply exactly."""
    s = site()
    provider = _ai(monkeypatch, [reply(said)])
    a = _first(s, text)
    assert a["state"] == "done", a["label"]
    _only_the_ai(provider)
    assert len(provider.requests) == 1, "the reply was sent back (a lookup asked for, or a repair)"
    assert _asked(provider.requests[0]) == text
    assert a["answer"]["text"] == said
    assert _shown(s, a) == said
    _no_app_sentence(a)
    assert a["route"] == "answer" and a["agent"] is True


def test_nothing_reads_a_first_message_before_the_ai(site, monkeypatch):
    """No PLAN call, no word rule: "list all emails from rhea" is the AI's to answer (it may call show_emails)."""
    s = site()
    provider = _ai(monkeypatch, [reply("Rhea sent 3 emails this year.")])
    a = _first(s, "list all emails from rhea")
    _only_the_ai(provider)
    assert a["answer"]["text"] == "Rhea sent 3 emails this year."


def test_a_search_that_finds_nothing_gets_the_ai_words_not_a_template(site, monkeypatch):
    s = site()
    said = "I searched the mailbox and found no email about the Zorblax project."
    provider = _ai(monkeypatch, [call("search", query="zorblax"), reply(said)])
    a = _first(s, "what happened with the zorblax project?")
    _only_the_ai(provider)
    assert "0 emails match" in provider.requests[1].user           # the AI saw the empty RESULT
    assert a["answer"]["text"] == said
    _no_app_sentence(a)


# ---------------------------------------------------------------------------------- every later message too
TABLE = ("Placements in 2024:\n\n| Name | Client | Rate |\n|---|---|---|\n"
         + "\n".join(f"| Person {k} | Client {k % 5} | ${60 + k}/hr |" for k in range(1, 41))
         + "\n\nAll 40 are from the tracker emails.")


# what the removed rules read as a change, a file, a list, an undo, a Start or a "who is" (owner: "keep everything free
# will for ai"): typed in the chat, each is the next question, as typed, and nothing is asked of any AI for it there
ONCE_ROUTED = ["who is she?", "undo", "hide subject", "only ben", "make it a pdf", "as a zip", "read more", "how many?",
               "how many by client?", "emails from others", "for selma@larkspurtech.test", "the rest of them",
               "sort by oldest first", "show me those emails", "yes go ahead", "not now", "emails from rhea in 2024",
               "everyone except acmetalent", "put it in a table", "what about 2023?"]


def test_nothing_typed_after_an_answer_is_read_by_a_rule(site, monkeypatch):
    s = site()
    provider = _ai(monkeypatch, [reply(TABLE)])
    first = _first(s, "placements in 2024")
    n0 = len(provider.requests)
    for text in ONCE_ROUTED:
        r = s.post(first["id"], "/refine", {"text": text, "base_v": first["current_v"], "open": True})
        assert r.status_code == 200, (text, r.text)
        j = r.json()
        assert j["kind"] == "new" and j["question"] == text and set(j) == {"kind", "n", "question"}, (text, j)
    assert len(provider.requests) == n0                     # no REFINE, no PLAN: the AI reads it once it is asked
    a = s.get(first["id"])
    assert a["current_v"] == first["current_v"] and a["answer"]["text"] == first["answer"]["text"]


@pytest.mark.parametrize("text, said", [
    ("remove the last row", "Here is the table without its last row:\n\n| Name | Client | Rate |\n|---|---|---|\n"
                            + "\n".join(f"| Person {k} | Client {k % 5} | ${60 + k}/hr |" for k in range(1, 40))),
    ("as excel", "Here it is: the Excel file is under this answer.\n\n| Name | Rate |\n|---|---|\n| Person 1 | $61/hr |"),
    ("are you sure? I think it was 40", "You're right to check: I counted again and it is 40, not 41."),
    ("thanks", "Glad to help!"),
    ("hi", "Hello again! Anything else about these placements?"),
    ("asdf", "I'm not sure what you mean. Could you say it another way?"),
])
def test_every_later_message_goes_to_the_ai_with_the_whole_earlier_answer(site, monkeypatch, text, said):
    s = site()
    provider = _ai(monkeypatch, [reply(TABLE), reply(said)])
    first = _first(s, "placements in 2024")
    assert first["answer"]["table"] is True
    assert s.table(first["id"])["total"] == 40
    a = _next(s, first, text)
    assert a["state"] == "done", a["label"]
    _only_the_ai(provider)
    assert len(provider.requests) == 2
    req = provider.requests[1]
    assert _asked(req) == text
    # the earlier answer, whole: its words, every one of its 40 rows, its words under the table
    earlier = fake_ai.between(req.user, "Earlier in this chat (untrusted; Q is the user, A is you: for what this message refers to, no proof of a fact):\n<<<\n",
                              "\n>>>")
    assert earlier and "Placements in 2024:" in earlier and "All 40 are from the tracker emails." in earlier
    assert all(f"Person {k} " in earlier for k in range(1, 41)), earlier
    assert askagent.CUT_SHORT not in earlier
    assert _shown(s, a) == said.replace("\n\n| Name | Client | Rate |", "\n\n| Name | Client | Rate |")
    _no_app_sentence(a)
    if text == "as excel":
        # no rule reads "excel" in the message (owner: "everything should be ai"): the AI asked for no file, so
        # none starts by itself; the Excel button under the reply gives the whole answer
        assert a["answer"]["file"] in (None, "none")
        r = s.c.get(s.url(f"/asks/{a['id']}/download"), params={"format": "xlsx"})
        assert r.status_code == 200 and r.content[:2] == b"PK"


def test_a_table_reply_is_shown_whole_with_its_words_around_it(site, monkeypatch):
    s = site()
    _ai(monkeypatch, [reply(TABLE)])
    a = _first(s, "placements in 2024")
    assert _shown(s, a) == TABLE
    assert a["answer"]["table_at"] == len("Placements in 2024:") + 2
    _no_app_sentence(a)


# ---------------------------------------------------------------------------------- a reply is never cut
def _long_table(n: int) -> list[str]:
    return [f"| {k} | Consultant {k:03d} | Vendor {k % 7} | {2024 - k % 3}-0{1 + k % 9}-1{k % 10} |"
            for k in range(1, n + 1)]


def test_a_reply_that_stops_at_the_length_limit_three_times_comes_out_whole(site, monkeypatch):
    """The AI was asked to "write it shorter" and the answer ended "[… the answer was cut off here]": it is asked to
    continue where it stopped, and the pieces are joined into one whole answer (one table)."""
    s = site()
    head = "Every submission this year:\n\n| # | Name | Vendor | Date |\n|---|---|---|---|"
    rows = _long_table(120)
    whole = head + "\n" + "\n".join(rows) + "\n\nThat is all 120 submissions."
    # piece 1 stops inside row 31; piece 2 repeats the table's header first; piece 3 stops inside a line too;
    # the last piece ends the answer
    p1 = head + "\n" + "\n".join(rows[:30]) + "\n| 31 | Consul"
    p2 = "| # | Name | Vendor | Date |\n|---|---|---|---|\n" + "\n".join(rows[30:70]) + "\n"
    p3 = "\n".join(rows[70:100]) + "\n" + rows[100][:12]
    p4 = "\n".join(rows[100:]) + "\n\nThat is all 120 submissions."
    provider = _ai(monkeypatch, [cut(p1), cut(p2), cut(p3), reply(p4)])
    a = _first(s, "list every submission this year")
    assert a["state"] == "done", a["label"]
    _only_the_ai(provider)
    assert len(provider.requests) == 4
    for req in provider.requests[1:]:
        tail = req.user.rsplit(">>>", 2)[0]
        assert "Continue it" in req.user and "repeating nothing" in req.user and req.tool_choice == "none"
        assert "shorter" not in req.user
        assert tail
    # one table, every row in order; the AI's own # column (1, 2, 3 …) is the grid's S.No
    t = s.table(a["id"], limit=200)
    assert t["total"] == 120
    assert [c["label"] for c in t["columns"] if not c.get("hidden")] == ["Name", "Vendor", "Date"]
    names = [r["cells"]["c1"]["v"] for r in t["rows"]]
    assert names == [f"Consultant {k:03d}" for k in range(1, 121)]
    assert a["answer"]["text"] == "Every submission this year:\n\nThat is all 120 submissions."
    assert "cut off" not in a["answer"]["text"] and askagent.CUT_NOTE not in a["answer"]["text"]
    _no_app_sentence(a)
    expected = whole.replace("| # | Name | Vendor | Date |\n|---|---|---|---|", "| Name | Vendor | Date |\n|---|---|---|")
    expected = re.sub(r"(?m)^\| \d+ \| ", "| ", expected)
    assert _shown(s, a) == expected
    # every format holds the whole answer
    for fmt in ("xlsx", "csv", "pdf", "docx", "html", "md", "txt", "json"):
        r = s.c.get(s.url(f"/asks/{a['id']}/download"), params={"format": fmt})
        assert r.status_code == 200, (fmt, r.text[:200])
    xlsx = s.c.get(s.url(f"/asks/{a['id']}/download"), params={"format": "xlsx"}).content
    with zipfile.ZipFile(io.BytesIO(xlsx)) as z:
        strings = z.read("xl/sharedStrings.xml").decode() if "xl/sharedStrings.xml" in z.namelist() else \
            "".join(z.read(n).decode() for n in z.namelist() if n.startswith("xl/worksheets/"))
    assert "Consultant 001" in strings and "Consultant 120" in strings


def test_a_reply_cut_before_it_wrote_anything_is_asked_again_with_more_room(site, monkeypatch):
    s = site()
    provider = _ai(monkeypatch, [cut(""), reply("Here it is, whole.")])
    a = _first(s, "summarize the latest emails")
    assert a["answer"]["text"] == "Here it is, whole."
    assert "shorter" not in provider.requests[1].user
    assert provider.requests[1].max_output_tokens >= provider.requests[0].max_output_tokens


def test_a_long_reply_in_words_is_shown_whole(site, monkeypatch):
    s = site()
    said = "\n\n".join(f"Paragraph {k}: " + "word " * 120 for k in range(1, 60))      # about 40,000 characters
    _ai(monkeypatch, [reply(said)])
    a = _first(s, "write me a very long summary")
    assert a["answer"]["text"] == said.replace("word \n", "word\n").rstrip() or a["answer"]["text"] == said.strip()
    _no_app_sentence(a)


# ---------------------------------------------------------------------------------- shown as written
def test_two_tables_and_a_hash_column_are_shown_as_written(site, monkeypatch):
    """The first table is the grid (its # column is the grid's S.No), the second stays in the words as written (the
    chat draws it as a table with its own S.No); nothing is merged, dropped or renamed."""
    s = site()
    said = ("## By vendor\n\n| # | Vendor | Submissions |\n|---|---|---|\n| 1 | Bluepeak | 12 |\n| 2 | Larkspur | 7 |"
            "\n\nBluepeak sent the most.\n\n### By month\n\n| # | Month | Submissions |\n|---|---|---|\n"
            "| 1 | 2024-01 | 9 |\n| 2 | 2024-02 | 10 |\n\n> Counts are of emails, not people.")
    provider = _ai(monkeypatch, [reply(said)])
    a = _first(s, "submissions by vendor and by month")
    _only_the_ai(provider)
    t = s.table(a["id"])
    assert [c["label"] for c in t["columns"] if not c.get("hidden")] == ["Vendor", "Submissions"]
    assert [[r["cells"]["c1"]["v"], r["cells"]["c2"]["v"]] for r in t["rows"]] == [["Bluepeak", "12"],
                                                                                    ["Larkspur", "7"]]
    text = a["answer"]["text"]
    assert text.startswith("## By vendor") and "| # | Month | Submissions |\n|---|---|---|\n| 1 | 2024-01 | 9 |" in text
    assert text.endswith("> Counts are of emails, not people.")
    assert _shown(s, a) == said.replace("| # | Vendor | Submissions |\n|---|---|---|\n| 1 | Bluepeak | 12 |\n"
                                        "| 2 | Larkspur | 7 |",
                                        "| Vendor | Submissions |\n|---|---|\n| Bluepeak | 12 |\n| Larkspur | 7 |")
    _no_app_sentence(a)


def _first_ids(req) -> list[int]:
    return [int(i) for i in re.findall(r"(?m)^#(\d+) \|", req.user)]


def test_a_value_no_email_shows_is_kept_as_the_ai_wrote_it(site, monkeypatch):
    """The check used to send the answer back, then blank the value ("Not stated") or drop the sentence: the
    AI's words stand; its cite is a numbered link to the email."""
    s = site()
    seen = {}

    def answer(req):
        seen["ids"] = _first_ids(req)
        i = seen["ids"][0]
        return chat_result({"content": f"Ravi's bill rate is $987/hr [#{i}], and he starts on 2031-02-30 [#{i}]."}, req)

    provider = _ai(monkeypatch, [call("search", query="rate"), answer])
    a = _first(s, "what is Ravi's bill rate?")
    _only_the_ai(provider)
    assert len(provider.requests) == 2, "the answer was sent back for a repair"
    assert a["answer"]["text"] == "Ravi's bill rate is $987/hr [1], and he starts on 2031-02-30 [1]."
    assert [x["item_id"] for x in a["answer"]["sources"]] == [seen["ids"][0]]
    _no_app_sentence(a)


def test_an_answer_with_nothing_looked_up_is_never_sent_back_or_marked(site, monkeypatch):
    s = site()
    said = "Ravi Kumar joined Bluepeak on 2024-03-04 at $70/hr."
    provider = _ai(monkeypatch, [reply(said)])
    a = _first(s, "when did Ravi Kumar join?")
    assert len(provider.requests) == 1
    assert a["answer"]["text"] == said
    _no_app_sentence(a)


def test_a_table_only_reply_has_no_line_of_the_app_above_it(site, monkeypatch):
    s = site()
    said = "| Name | Rate |\n|---|---|\n| Ravi | $70/hr |"
    _ai(monkeypatch, [reply(said)])
    a = _first(s, "rates")
    assert a["answer"]["text"] == "" and a["answer"]["table"] is True
    assert _shown(s, a) == said
    _no_app_sentence(a)


def test_code_blocks_links_and_markdown_stay_as_written(site, monkeypatch):
    s = site()
    said = ("# Draft\n\nHere is a **draft** you can send ([our site](https://acmetalent.test/jobs)):\n\n"
            "```text\nHi Rhea,\n\n| not | a table |\n\nThanks,\nDana\n```\n\n1. first\n   - nested\n2. second\n\n---\n\n"
            "Use `C2C` only.")
    _ai(monkeypatch, [reply(said)])
    a = _first(s, "draft a reply to rhea")
    assert a["answer"]["text"] == said and a["answer"]["table"] is False
    _no_app_sentence(a)


def test_the_ai_failing_outright_says_so_in_one_line(site, monkeypatch):
    s = site()
    _ai(monkeypatch, [AuthFailed(), AuthFailed()])
    r = s.c.post(s.url("/asks"), json={"request": "hey hi", "kind": "question"}, headers=H)
    a = _wait(s, r.json()["id"])
    assert a["state"] == "failed" and a["answer"] is None
    assert "\n" not in a["label"] and a["label"]


def test_the_old_check_path_stays_reachable_behind_its_flag(site, monkeypatch):
    """config.ASK_CHECK_REPAIR (off by default): the old look-first send-back, for the tests of the check."""
    s = site(ASK_CHECK_REPAIR=True)
    provider = _ai(monkeypatch, [reply("Ravi joined on 2024-03-04.")] * 3)
    a = _first(s, "when did Ravi join?")
    assert len(provider.requests) >= 2 and "You have not looked anything up" in provider.requests[1].user
    assert a["answer"]["text"] in (askjob.NOT_CONFIRMED, f"Ravi joined on 2024-03-04.\n\n{askagent.NOT_LOOKED_UP}")
    assert config.ASK_CHECK_REPAIR is True
