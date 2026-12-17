"""Bounty h2: "read more" typed after a list made without the AI (everyone, a list of emails) is read by
refine.parse_local as a read_more op; refine.followup makes no task for a list and the op has no local part, so
nothing happens, yet the chat replies "Done: Reading 50 more conversations." (state done, version unchanged)."""
import pytest

pytest.importorskip("httpx")

from test_ask_api import site  # noqa: E402,F401
from test_ask_chat_fixes3 import _list, _settled, _type  # noqa: E402


@pytest.mark.parametrize("first,kind", [("Everyone in this mailbox", "directory"),
                                        ("list all emails we sent to rhea@bluepeak.test", "question")])
def test_read_more_after_a_list_never_claims_a_reading_that_does_not_happen(site, first, kind):
    s = site()
    aid = _list(s, first, kind)
    before = s.get(aid)
    j = _type(s, aid, "read more")
    a = _settled(s, aid)
    e = a["chat"][-1]
    assert a["current_v"] == before["current_v"] and a["usage"]["requests"] == before["usage"]["requests"]
    # nothing was read or changed: the reply must not say it is reading more conversations
    assert "Reading" not in e["reply"] and e["state"] != "done", (j, e)


@pytest.mark.planned
def test_read_more_after_a_table_with_everything_read_never_claims_more_reading(site):
    import synth
    s = site()
    aid = s.ask(synth.Q_JAVA_2024).json()["id"]
    a = s.wait(aid)
    assert a["label"].startswith("Done: read all")           # every matching conversation was read already
    calls = len(s.provider.requests)
    _type(s, aid, "read more")
    a = _settled(s, aid)
    e = a["chat"][-1]
    assert len(s.provider.requests) == calls                 # nothing more was read
    assert "Reading" not in e["reply"], e
