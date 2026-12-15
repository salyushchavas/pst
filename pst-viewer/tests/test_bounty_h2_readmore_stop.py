"""Bounty h2: Stop pressed while "read more" waits for the AI closes its chat message ("That change was not made.")
but leaves its read_more task pending; Continue then reads more and changes the answer while the chat still says
the change was not made (and a typed "read more" before Continue is refused as "Still working")."""
import pytest

pytest.importorskip("httpx")

import fake_ai  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401
from test_ask_chat_fixes3 import _answer, _settled, _type, _v  # noqa: E402


def test_stop_then_continue_during_read_more(site, monkeypatch):
    s = site()
    aid, a = _answer(s, monkeypatch)
    first = a["answer"]
    real = s.provider.chat
    seen = []

    def stop_during_more(req):
        if req.purpose == "answer" and "Earlier answer" in req.user and not seen:
            seen.append(1)
            (manager.ask_dir(s.sid, aid) / "stop.flag").touch()      # the person presses Stop during the wait
            raise fake_ai.rate_limited(retry_s=3)
        return real(req)

    monkeypatch.setattr(s.provider, "chat", stop_during_more)
    assert _type(s, aid, "read more")["kind"] == "queued"
    a = _settled(s, aid)
    e = a["chat"][-1]
    assert e["state"] == "error" and "not made" in e["reply"], e
    n = e["n"]
    # typing it again is refused although the chat says it was not made
    r = s.post(aid, "/refine", {"text": "read more", "base_v": _v(s, aid), "open": True})
    refused = r.status_code == 409
    assert not refused, r.json()
    # typed again, it runs as its own message, which owns the change it makes
    a = _settled(s, aid)
    again = a["chat"][-1]
    assert again["n"] != n and again["state"] == "done", again
    after_again = a["answer"]["read_convs"]
    assert after_again != first["read_convs"]
    assert s.post(aid, "/continue").status_code == 200
    a = _settled(s, aid)
    e = next(x for x in a["chat"] if x["n"] == n)
    # Continue never runs the stopped "read more" behind the message that says it was not made
    assert e["state"] == "error", e
    assert a["answer"]["read_convs"] == after_again, (a["answer"]["read_convs"], after_again)


def test_continue_after_stop_does_not_read_more_behind_a_not_made_message(site, monkeypatch):
    s = site()
    aid, a = _answer(s, monkeypatch)
    first = a["answer"]
    real = s.provider.chat
    seen = []

    def stop_during_more(req):
        if req.purpose == "answer" and "Earlier answer" in req.user and not seen:
            seen.append(1)
            (manager.ask_dir(s.sid, aid) / "stop.flag").touch()
            raise fake_ai.rate_limited(retry_s=3)
        return real(req)

    monkeypatch.setattr(s.provider, "chat", stop_during_more)
    assert _type(s, aid, "read more")["kind"] == "queued"
    a = _settled(s, aid)
    n = a["chat"][-1]["n"]
    assert s.post(aid, "/continue").status_code == 200
    a = _settled(s, aid)
    e = next(x for x in a["chat"] if x["n"] == n)
    assert e["state"] == "error", e
    assert a["answer"]["read_convs"] == first["read_convs"]
