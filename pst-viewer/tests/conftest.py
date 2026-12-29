"""Shared fixtures for the Ask tests (spec section 14).

- Every test that is not marked `live` runs with Groq unreachable: no key and an unroutable base URL.
- `live` tests run only when selected with `-m live` AND a key is set; the lead engineer runs them by hand.
- Synthetic mailboxes (tests/synth.py) are built once per test session into temporary folders.

New modules are imported inside fixtures, never at the top: the existing tests must keep running even while an
Ask module is missing or broken."""

from __future__ import annotations

import dataclasses
import json
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))      # `import synth`, `import fake_ai` from any test

from pstviewer import classify, config  # noqa: E402

# The synthetic mailbox uses freemail.test as its public mail domain (gmail.com is never used in test data).
classify.PUBLIC_MAIL_DOMAINS.add("freemail.test")

TODAY = date(2024, 7, 1)          # "today" for every synthetic ask (the mailbox ends on 2024-06-30)
UNROUTABLE = "https://127.0.0.1:9/openai/v1"


def _live_selected(pyconfig) -> bool:
    expr = (pyconfig.option.markexpr or "").replace("not live", "")
    return "live" in expr


def pytest_collection_modifyitems(config, items):
    """Live tests never run by accident: they need `-m live` and a key (config removes GROQ_API_KEY from the
    environment at import and keeps it in config._GROQ_KEY)."""
    from pstviewer import config as pcfg
    if _live_selected(config) and pcfg._GROQ_KEY:
        return
    why = "live Groq test: run with -m live and GROQ_API_KEY set (lead engineer only)"
    for item in items:
        if "live" in item.keywords:
            item.add_marker(pytest.mark.skip(reason=why))


@pytest.fixture(autouse=True)
def _no_real_groq(request, monkeypatch):
    """No test can reach Groq by accident (spec 14). Live tests keep the real key and address."""
    if "live" in request.keywords:
        yield
        return
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(config, "_GROQ_KEY", "", raising=False)
    monkeypatch.setattr(config, "GROQ_BASE_URL", UNROUTABLE, raising=False)
    # Most tests check the word rules, which read a question when the AI is off; tests marked ai_first check
    # the AI reading every message first, as the site does when the AI is on (config.ASK_AI_FIRST)
    monkeypatch.setattr(config, "ASK_AI_FIRST", "ai_first" in request.keywords, raising=False)
    # one small request more before an answer from searches stands (askagent._every_one): scripted AIs have a reply for each request they
    # expect, so only the tests of it (test_ask_every_one.py) switch it on, as the site has it
    monkeypatch.setattr(config, "ASK_EVERY_ONE", False, raising=False)
    # nor does the app open the emails of whom a question names (askagent._of_the_named): test_ask_named.py switches it on
    monkeypatch.setattr(config, "ASK_NAMED", 0, raising=False)
    # nor is an answer checked by a request of its own (askagent._second_look): test_ask_second_look.py switches it on
    monkeypatch.setattr(config, "ASK_SECOND_LOOK", False, raising=False)
    # nor is a list from a mailbox read whole read for again: test_ask_read_again.py
    monkeypatch.setattr(config, "ASK_READ_AGAIN", 0, raising=False)
    # nor are the emails its searches showed opened, nor is it asked whether a question needs all of something: test_ask_records.py
    monkeypatch.setattr(config, "ASK_REST", 0, raising=False)
    # nor is a small mailbox put before the AI whole at its first lookup (every made-up one is small): test_ask_whole.py
    monkeypatch.setattr(config, "ASK_WHOLE", 0, raising=False)
    # nor does a file leave out all but the data: what else it can hold is tested as such; data alone: test_files_data_only.py
    monkeypatch.setattr(config, "FILES_DATA_ONLY", False, raising=False)
    monkeypatch.setattr(config, "ASK_SAY_SEARCHED", False, raising=False)
    # Questions answered in words: most tests check the reading by conversations (answer_step, as In depth still
    # does); tests marked agent check the AI looking things up itself (askagent), as the site does by default
    monkeypatch.setattr(config, "ASK_AGENT", "agent" in request.keywords, raising=False)
    # The chat shows the lookup AI's reply as written (config.ASK_CHECK_REPAIR off, as on the site); tests marked
    # check_repair check the old path, where Check sent a reply back, dropped what it could not find and noted it
    monkeypatch.setattr(config, "ASK_CHECK_REPAIR", "check_repair" in request.keywords, raising=False)
    # The site has no Moderate / In depth choice (config.ASK_DEPTH_CHOICE off): the API ignores "depth". The tests of
    # the In depth path (which old stored asks keep) still start it through the API; tests marked no_depth_choice
    # check the site's behaviour
    monkeypatch.setattr(config, "ASK_DEPTH_CHOICE", "no_depth_choice" not in request.keywords, raising=False)
    yield


# ---------------------------------------------------------------------------------------------- mailboxes
@pytest.fixture(scope="session")
def synth_small(tmp_path_factory):
    import synth
    return synth.build(tmp_path_factory.mktemp("synth") / "small", size="small")


@pytest.fixture(scope="session")
def synth_large(tmp_path_factory):
    import synth
    return synth.build(tmp_path_factory.mktemp("synth") / "large", size="large")


def _indexed(src, dest: Path):
    """A copy of a synthetic session with a built pre-index (the source stays untouched)."""
    import fake_ai
    import synth
    shutil.copytree(src.dir, dest)
    code = fake_ai.run_preindex(dest)
    status = json.loads((dest / "index" / "status.json").read_text())
    assert code == 0 and status.get("state") == "ready", f"pre-index failed: {status.get('error')}"
    return synth.load(dest)


@pytest.fixture(scope="session")
def indexed_small(synth_small, tmp_path_factory):
    return _indexed(synth_small, tmp_path_factory.mktemp("indexed") / "small")


@pytest.fixture(scope="session")
def indexed_large(synth_large, tmp_path_factory):
    return _indexed(synth_large, tmp_path_factory.mktemp("indexed") / "large")


@pytest.fixture()
def session_copy(tmp_path):
    """session_copy(synth) -> a private copy of a synthetic session (with its index, if built), for tests that
    add asks or change files."""
    import synth

    def make(src):
        dest = tmp_path / ("s-" + src.dir.name)
        shutil.copytree(src.dir, dest, ignore=shutil.ignore_patterns("asks"))
        return synth.load(dest)

    return make


# ---------------------------------------------------------------------------------------------- asks
@pytest.fixture()
def fast_limits():
    import fake_ai
    return fake_ai.fast_limits()


@pytest.fixture()
def new_ask(tmp_path):
    """new_ask(request, kind="question") -> (ask_dir, AskStore) with the request stored, as POST asks does."""
    from pstviewer.askstore import AskStore
    opened = []

    def make(request: str, kind: str = "question", *, root: Path | None = None):
        n = len(opened)
        ask_dir = (root or tmp_path / "asks") / f"ask{n:013d}xyz"[:16]
        store = AskStore(ask_dir, create=True)
        store.put("request", request)
        store.put("kind", kind)
        opened.append(store)
        return ask_dir, store

    yield make
    for s in opened:
        try:
            s.close()
        except Exception:
            pass


def make_plan(**kw):
    """A Plan with sensible defaults; columns may be given as [(field, label), ...] or as dicts."""
    from pstviewer.askstore import Plan
    cols = kw.pop("columns", [("candidate_name", "Candidate"), ("technology", "Technology"), ("event", "Event"),
                              ("event_date", "Date"), ("end_client", "Client"), ("vendor", "Vendor"),
                              ("rate", "Rate")])
    columns = [c if isinstance(c, dict) else {"key": c[0], "label": c[1], "field": c[0], "hidden": False}
               for c in cols]
    base = dict(route="table", row_kind="candidate", row_definition="One row per candidate.", columns=columns,
                skills=[], skill_words=[], skill_meaning="job", events=[], event_filter_required=False,
                date_from=None, date_to=None, date_meaning="event", person=None, company=None, extra_terms=[],
                assumptions=[], note=None, source="ai")
    base.update(kw)
    names = {f.name for f in dataclasses.fields(Plan)}
    return Plan(**{k: v for k, v in base.items() if k in names})


@pytest.fixture()
def plan_factory():
    return make_plan


def run_ask(session, request: str, provider, *, ask_root: Path, ledger: Path, limits=None, clock=None,
            deadline: float | None = None, kind: str = "question", ask_dir: Path | None = None):
    """Create (or continue) an ask on `session` and run askjob.run once in-process. Returns (code, ask_dir)."""
    import time

    import fake_ai
    from pstviewer import askjob
    from pstviewer.askstore import AskStore
    if ask_dir is None:
        ask_dir = ask_root / f"a{abs(hash((request, kind, time.time_ns()))) % 10**15:015d}"[:16]
        with AskStore(ask_dir, create=True) as st:
            st.put("request", request)
            st.put("kind", kind)
    kw = {"clock": clock} if clock is not None else {}
    now = clock() if clock is not None else time.time()
    code = askjob.run(ask_dir, session.dir, provider=provider, ledger_path=ledger,
                      deadline=deadline if deadline is not None else now + 6 * 3600,
                      limits=limits or fake_ai.fast_limits(), today=TODAY, **kw)
    return code, ask_dir


@pytest.fixture()
def ask_runner(tmp_path):
    """ask_runner(session, request, provider, **kw) -> (exit code, ask_dir); asks live under tmp_path."""

    def go(session, request, provider, **kw):
        kw.setdefault("ask_root", tmp_path / "asks")
        kw.setdefault("ledger", tmp_path / "ai-ledger.json")
        return run_ask(session, request, provider, **kw)

    return go
