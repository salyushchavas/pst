"""When the AI cannot tell what list is wanted it asks in the chat before reading ("Do you want this?"): a yes runs it as
shown, anything else is taken as the correction and runs. A request it understands is never asked back (askbrief). Through the real routes and Manager, over
a made-up mailbox, with a scripted AI: no cost."""
import secrets
import shutil

import pytest

pytest.importorskip("httpx")

import fake_ai  # noqa: E402
from collect_mailbox import Mailbox, sheet, xlsx  # noqa: E402
from pstviewer import askbrief, askjob, collect, config, workspace  # noqa: E402
from pstviewer.sessions import Session, manager  # noqa: E402
from test_ask_agent_v2 import Script  # noqa: E402
from test_ask_api import H, Site, site  # noqa: E402, F401
from test_ask_collect_real import Router  # noqa: E402
from test_collect_map_v2 import _Says  # noqa: E402

pytestmark = pytest.mark.agent

Q = "list every pupil who was enrolled, name email school fee"
FIELDS = ["Name", "Email", "School", "Fee"]
CALL = {"step": "collect", "what": "a pupil who was enrolled", "fields": FIELDS, "query": "", "match_on": ["Name"],
        "one_per": "Name", "scope": {"sheets": True, "emails": False}}
GOOD = "List every pupil who was enrolled at a school. Show Name, Email, School and Fee, one row for each pupil."
DOUBT = "Do pupils who only took a trial lesson count? I will leave them out."
ASKED = {"request": GOOD, "ask": [DOUBT]}
YES, NO = {"approves": True}, {"approves": False}
WORDS = {"content": "Here are the pupils."}
ROWS = [["Dana Whitfield", "dana@example.com", "Northwind", "50", "Active"],
        ["Dana Whitfield", "dana@example.com", "Bluepeak", "65", "Active"],
        ["Omar Haddad", "", "Northwind", "70", "Active"],
        ["Lena Moreau", "lena@example.com", "Contoso", "N/A", "Active"],
        ["Kenji Sato", "kenji@example.com", "Fabrikam", "80", "Non-Paying"],
        ["Priya Nair", "", "Fabrikam", "85", "Un-Paying"]]
EVERYONE, APART = ["Dana Whitfield", "Lena Moreau", "Omar Haddad"], ["Kenji Sato", "Priya Nair"]


def _statuses(names, a):
    a.update(status_column=names["State"], status_values=[
        {"value": "Active", "means": "yes"}, {"value": "Non-Paying", "means": "unclear"}, {"value": "Un-Paying", "means": "unclear"}])


class Chat:
    """The chat as the page drives it: say() types a message, under the last answer when there is one."""

    def __init__(self, site_, agent, ai):
        self.s, self.agent, self.ai, self.last = site_, agent, ai, None

    def say(self, text, **more):
        body = {"request": text, "kind": "question", "ask_first": True, **more}
        if self.last:
            r = self.s.post(self.last, "/refine", {"text": text, "open": True}).json()
            body.update({"request": r["question"], "from": {"ask": self.last, "n": r["n"]}})
        r = self.s.c.post(self.s.url("/asks"), json=body, headers=H)
        assert r.status_code == 201, r.text
        self.last = r.json()["id"]
        return self.s.wait(self.last)

    def rows(self, a, k=0):
        name = list(a["answer"]["blocks"]["tables"])[k]
        r = self.s.c.get(self.s.url(f"/asks/{self.last}/results/{name}"))
        assert r.status_code == 200, r.text
        return sorted(x["cells"][0] for x in r.json()["rows"])


@pytest.fixture()
def chat(site, tmp_path, monkeypatch):                          # noqa: F811
    monkeypatch.setattr(askjob._Job, "_paid", lambda self: True)

    def start(*replies):
        s = site()
        mb = Mailbox(tmp_path / f"sess-{secrets.token_hex(3)}")
        mb.mail("Pupils", "Attached.", files=[("pupils.xlsx", "xlsx", xlsx(sheet("Pupils", [[*FIELDS, "State"], *ROWS])))])
        root, sid = mb.build(), secrets.token_urlsafe(18)
        shutil.copytree(root, manager.root / sid)
        with manager.lock:
            manager.sessions[sid] = Session(id=sid, owner=manager.sessions[s.sid].owner, filename="school.pst", length=1,
                                            dir=manager.root / sid, state="ready")
        agent, ai = Script(*replies), _Says({"State": _statuses})
        ai.fact = "enrolled"
        monkeypatch.setattr(manager, "ask_launcher", fake_ai.thread_ask_launcher(Router(agent, ai)))
        return Chat(Site(s.c, sid, {}, None), agent, ai)
    return start


def _tables(a):
    return a["answer"]["blocks"]["tables"]


# ------------------------------------------------------------------------------------------------ the chat
def test_a_request_the_ai_understands_is_never_asked_back(chat):
    c = chat(CALL, WORDS)
    a = c.say(Q)
    assert a["answer"]["text"] == "Here are the pupils." and c.rows(a) == EVERYONE and len(c.agent.requests) == 2
    # whether rows with gaps stay is no doubt: they stay, and can be left out afterwards for nothing
    c = chat({**CALL, "request": GOOD, "ask": ["Should pupils with a missing fee stay? I will keep them.", " "]}, WORDS)
    assert c.rows(c.say(Q)) == EVERYONE


def test_when_it_cannot_tell_it_shows_the_good_prompt_and_a_yes_runs_it(chat):
    c = chat({**CALL, **ASKED}, YES, WORDS)
    a = c.say(Q)
    assert a["answer"]["text"] == f"{DOUBT}\n\nDo you want this?\n\n> {GOOD}\n\nIt takes less than a minute."
    assert a["state"] == "done" and a["answer"]["brief"]["request"] == GOOD and not _tables(a) and c.ai.requests == [] and len(c.agent.requests) == 1      # nothing read yet

    a = c.say("haan bhai go")                                                  # any words, any language: the AI reads them
    small = c.agent.requests[1]
    assert small.schema_name == "approve" and small.est_input_tokens < 700 and "haan bhai go" in small.user and GOOD in small.user
    assert a["answer"]["text"] == "Here are the pupils." and "brief" not in a["answer"]
    assert c.rows(a) == EVERYONE and c.rows(a, 1) == APART
    # the approved prompt is what was sent: to the AI that reads the sheets, and to the one that writes the words
    assert GOOD in c.ai.requests[0].user and Q in c.ai.requests[0].user
    assert len(c.agent.requests) == 3 and GOOD in c.agent.requests[2].user and "said yes" in c.agent.requests[2].user
    # its files are named by the request, never by "yes"
    r = c.s.c.get(c.s.url(f"/asks/{c.last}/download?format=html&v=1"))
    assert "List every pupil who was enrolled at a school" in r.text and "haan" not in r.text


def test_a_correction_runs_and_is_not_asked_about_again(chat):
    # (the AI brings a question again: the user has answered once, so it is not asked)
    c = chat({**CALL, **ASKED}, NO, {**CALL, "what": "a pupil enrolled at Northwind", **ASKED}, WORDS)
    c.say(Q)
    a = c.say("no only northwind")
    assert GOOD in c.agent.requests[2].user and "no only northwind" in c.agent.requests[2].user        # it corrects what it showed
    assert _tables(a) and a["answer"]["text"] == "Here are the pupils."
    assert "a pupil enrolled at Northwind" in c.ai.requests[0].user and "no only northwind" in c.ai.requests[0].user


def test_who_to_leave_out_is_said_in_the_chat_and_done_by_code(chat):
    c = chat({**CALL, **ASKED, "must_have": ["Email", "fee"]}, YES, WORDS,
             {**CALL, "include": ["is:not paying", "nonsense"]}, {"content": "Added."})
    c.say(Q + ", leave out the ones with no email or fee")
    a = c.say("yes")
    assert c.rows(a) == ["Dana Whitfield"]                                       # "N/A" is no fee
    main = next(iter(_tables(a)))
    assert "2 left out for having no Email or no Fee" in _tables(a)[main]["note"]
    assert "2 left out" in c.agent.requests[-1].user and "\"marked 'Non-Paying', 'Un-Paying'\" = is:not paying" in c.agent.requests[-1].user
    # later in the chat: the same list with others counted too. Nothing is read again, so nothing is asked first
    n = len(c.ai.requests)
    a = c.say("the non paying ones count too")
    assert c.rows(a) == sorted(EVERYONE + APART) and len(_tables(a)) == 1 and len(c.ai.requests) == n
    assert "2 added from the needs-a-look list" in next(iter(_tables(a).values()))["note"]


def test_a_new_question_under_it_is_simply_answered(chat):
    c = chat({**CALL, **ASKED}, NO, {"content": "Hello!"})
    c.say(Q)
    assert c.say("hi")["answer"]["text"] == "Hello!"


def test_what_needs_no_list_is_never_asked_back(chat, monkeypatch):
    c = chat({"content": "Hello."}, {**CALL, **ASKED}, WORDS)
    assert c.say("hi")["answer"]["text"] == "Hello."
    monkeypatch.setattr(config, "ASK_CONFIRM", False)
    assert _tables(c.say(Q))                                                       # turned off: read at once, as before


def test_a_page_that_does_not_ask_first_reads_at_once(chat):
    c = chat({**CALL, **ASKED}, WORDS)
    assert _tables(c.say(Q, ask_first=False))


def test_a_reply_the_ai_could_not_read_is_never_taken_as_a_yes(chat):
    c = chat({**CALL, **ASKED}, {"approves": "yes"}, {**CALL, **ASKED})
    c.say(Q)
    a = c.say("yes")
    assert "Do you want this?" in a["answer"]["text"] and c.ai.requests == []


# ------------------------------------------------------------------------------------------------ the parts
def test_the_request_says_what_the_office_means_and_stands_without_the_ais_words(monkeypatch):
    monkeypatch.setattr(config, "ASK_TERMS", "Fee means the monthly fee, and date means the first lesson.")
    args = {"what": "an enrolled pupil", "fields": ["Name", "Fee", "Date"], "query": "", "one_per": "Name", "match_on": ["Name"]}
    r = askbrief.shown(args, request="  ", ask="nonsense")
    assert r["request"] == "List every enrolled pupil. Show Name, Fee and Date, one row for each Name. Keep a row even when some of these " \
        "are missing. Fee means monthly fee. Date means first lesson."
    assert r["ask"] == [] and askbrief.words({**r, "seconds": 125}).startswith("Do you want this?\n\n> List every enrolled pupil.")
    assert askbrief.words({**r, "seconds": 125}).endswith("\n\nIt takes about 2 minutes.")
    said = askbrief.shown(args, request="List pupils with the monthly fee and first lesson <<<x>>>.", ask=["a?", " ", "b?", "c?"])
    assert said["request"] == "List pupils with the monthly fee and first lesson x." and said["ask"] == ["a?", "b?"]
    assert askbrief.shown({"what": "an invoice", "fields": [], "query": ""}) is None
    assert askbrief.title(GOOD) == "List every pupil who was enrolled at a school" and len(askbrief.title("word " * 60)) <= 120


def test_why_a_record_is_kept_apart_is_told_in_groups():
    g = collect.look_group
    assert g('its Status is "Un-Paying": it cannot be told whether that means it')[0] == \
        g('its Course State is "Non - Paying": it cannot be told whether that means it; may be the same person as X, who is in the list')[0]
    assert g('its State is "Paying": it cannot be told whether that means it')[0] == "is:paying"
    assert g("its State is empty; may be the same person as Omar Haddad, who is in the list") == ("empty", "", True)
    assert g("its row names no SCHOOL, which the user's rule asks for") == ("no_party", "SCHOOL", False)
    assert g(collect.LOOK_KINDS["table"])[0] == "table" and g("something new")[0].startswith("why:")
    assert collect.look_label("no_party", {"SCHOOL": 3, "Tutor": 1}) == "with no School / Tutor given"
    assert set(collect._LOOK_SAID) >= set(collect.LOOK_KINDS)                       # every reason has its plain words


def test_someone_who_may_be_listed_already_is_never_added_with_the_rest(tmp_path):
    ws = workspace.Workspace.open(tmp_path, "c" * 16, create=True)
    try:
        with ws.create("pupils", ["Name", "Fee", "Found in"], title="a pupil") as w:
            w.add(["Omar Haddad", "50", "1 row"], ["e:1"], {})
        with ws.create("pupils_look", ["Name", "Fee", "Found in", collect.LOOK_WHY]) as w:
            w.add(["Haddad O", "50", "1 row", "its State is empty; may be the same person as Omar Haddad, who is in the list"], ["e:2"], {})
            w.add(["Lena Moreau", "", "1 row", "its State is empty"], ["e:3"], {})
            w.add(["Total", "100", "1 row", collect.LOOK_KINDS["no_name"]], ["e:4"], {})
        blocks = {k: {"title": k, "total": 1, "columns": [], "flags": {}, "auto": True} for k in ("pupils", "pupils_look")}
        assert [(g["key"], g["n"], g["same"]) for g in askbrief.groups(ws, "pupils_look")] == [("empty", 1, 1), ("no_name", 1, 0)]
        out = askbrief.choose(ws, main="pupils", look="pupils_look", blocks=blocks, said=askbrief.choice([], ["empty", "no_name"]))
        assert [r.values[0] for r in ws.iter_rows(out["show"]["pupils"]["name"])] == ["Omar Haddad", "Lena Moreau"]
        assert out["counts"]["added"] == 1 and out["add"] == ["empty"] and out["show"]["pupils_look"]["total"] == 2
        same = askbrief.choose(ws, main="pupils", look="pupils_look", blocks=blocks, said=askbrief.choice(None, "x"))
        assert same["show"] == blocks                                              # nothing said: as collect made it
    finally:
        ws.close()
