"""Bounty h2: a "read more" cut short by the day's allowance is closed in the chat ("That change was not made"),
but its read_more task stays pending: every later "read more" is refused with "Still working on your last change"
and nothing ever runs it."""
import time

import pytest

pytest.importorskip("httpx")

import fake_ai  # noqa: E402
from pstviewer import askjob  # noqa: E402
from pstviewer.askstore import AskStore  # noqa: E402
from pstviewer.sessions import manager  # noqa: E402
from test_ask_api import site  # noqa: E402,F401
from test_ask_chat_fixes3 import _answer, _settled, _type, _v  # noqa: E402


def test_read_more_after_the_allowance_ran_out_is_not_refused_for_ever(site, monkeypatch):
    s = site()
    aid, a = _answer(s, monkeypatch)
    assert a["answer"]["read_more"] > 0
    real = s.provider.chat

    def quota_on_more(req):
        if req.purpose == "answer" and "Earlier answer" in req.user:
            raise fake_ai.quota(time.time() + 3 * 86400)        # back after this session's end
        return real(req)

    monkeypatch.setattr(s.provider, "chat", quota_on_more)
    assert _type(s, aid, "read more")["kind"] == "queued"
    a = _settled(s, aid)
    e = a["chat"][-1]
    assert e["state"] == "error" and e["reply"].startswith("That change was not made."), e
    with AskStore(manager.ask_dir(s.sid, aid)) as st:
        left = [t.status for t in st.tasks(kinds=("read_more",))]
    # the allowance is back (another day): the person types "read more" again
    monkeypatch.setattr(s.provider, "chat", real)
    r = s.post(aid, "/refine", {"text": "read more", "base_v": _v(s, aid), "open": True})
    assert r.status_code == 200, (left, r.status_code, r.json())
