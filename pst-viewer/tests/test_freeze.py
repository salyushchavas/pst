"""No text may make a pattern of the app try for ever, and a question that hangs all the same ends by itself."""
import re
import subprocess
import sys
import textwrap
import time

import pytest

import regexpump
from pstviewer import askagent, evidence, workspace

MANY = ", ".join(f"#{n}" for n in range(2573, 2673))


def quick(fn, *args):
    t = time.perf_counter()
    got = fn(*args)
    assert time.perf_counter() - t < 1
    return got


# The text that stood still on 27 December: numbers in one bracket and an end that is none.
@pytest.mark.parametrize("text", [f"The total is 5 [{MANY} and more].", f"The total is 5 [{MANY}", f"5 [{MANY.replace(',', '')} | x]",
                                  f"5 ({MANY} and more)", "5. " + f"[{MANY} and more]", "[" + "1" * 400 + " x]"])
def test_a_long_list_of_emails_with_a_wrong_end_is_read_at_once(text):
    for rx in (askagent._CITE, askagent._WHOLE_END, askagent._AFTER_STOP):
        quick(lambda rx=rx: list(rx.finditer(text)))
    quick(askagent._counted, [], text)
    quick(askagent._uncut, text + askagent.CUT_SHORT)


OLD = re.compile(r"\[\s*[#@]?\d{1,12}(?:\s*[,;]?\s*[#@]?\d{1,12})*\s*\]")


@pytest.mark.parametrize("text", ["[1]", "[#12]", "[ @3 ]", "[#1, #2]", "[#1,#2;#3]", "[#1 #2]", "[#1#2]", "[1 , 2]", "[12@3]", "[1;\n#2]", "[1234567890123456]",
                                  "[]", "[#]", "[1,]", "[1,,2]", "[1 a]", "[#1 and #2]", "[1", "1]", "[[1]]", "[1.5]", "[#1, x, #2]", "[1##2]"])
def test_a_citation_is_what_it_was(text):
    assert [m.span() for m in OLD.finditer(text)] == [m.span() for m in askagent._CITE.finditer(text)]


def test_a_query_with_many_files_or_odd_quotes_is_read_at_once():
    many = ", ".join(str(n) for n in range(10000, 10100))
    q = f"SELECT * FROM attachments WHERE file_id IN ({many}"
    for end in (")", ", NULL)", " -- x", ""):
        quick(lambda end=end: list(workspace._FILE_IN.finditer(q + end)))
    assert workspace._FILE_IN.search("WHERE file_id IN (1, '@2' ,3 )").group(2) == "1, '@2' ,3 "
    assert workspace._FILE_IN.search("WHERE file_id NOT IN (7)")
    odd = "cell(cells, header, " + "''" * 200 + " AND x"
    quick(evidence._names_in, [odd])
    assert evidence._names_in(["cell(cells, header, 'Bill''s to') LIKE '%Bluepeak''s%'"]) == ["Bluepeak's"]


def test_the_attack_finds_a_pattern_that_hangs():
    """The test below is worth something only if it would have found the two that stood still."""
    for bad in (OLD.pattern, r"(\bfile_id\s+IN\s*\()((?:\s*'?@?\d{1,9}'?\s*,?)+)(\))"):
        code = f"import sys,re; sys.path[:0]=['tests','.']; import regexpump as R\nfor s in R.attacks({bad!r}, 0, 28): list(re.finditer({bad!r}, s))"
        with pytest.raises(subprocess.TimeoutExpired):
            subprocess.run([sys.executable, "-c", code], timeout=4, cwd=regexpump.ROOT)


def test_no_pattern_of_the_app_tries_for_ever():
    assert len(regexpump.patterns()) > 1200
    assert regexpump.slow(28, 1.0) == []


GUARD = textwrap.dedent("""
    import re, sys, threading, time
    from pstviewer import worker
    worker._end_when_frozen(1.2)
    {body}
    print("lived", flush=True)
""")


def _run(body):
    t = time.monotonic()
    r = subprocess.run([sys.executable, "-c", GUARD.format(body=body)], capture_output=True, text=True, timeout=40, cwd=regexpump.ROOT)
    return r, time.monotonic() - t


def test_a_process_that_stands_still_ends_and_one_that_works_or_waits_goes_on():
    r, took = _run("re.search(r'(?:a|a)*b', 'a' * 60 + ' SECRET TEXT')")
    assert r.returncode == 1 and "lived" not in r.stdout and took < 20
    assert "most recent call first" in r.stderr and "SECRET" not in r.stderr       # where it stood, not what it read
    r, _ = _run("t = time.time()\nwhile time.time() - t < 3: sum(range(1000))\ntime.sleep(2)")
    assert r.returncode == 0 and "lived" in r.stdout
    r, _ = _run("sys.stderr = None\nworker._end_when_frozen(1.2)\nre.search(r'(?:a|a)*b', 'a' * 60)")
    assert r.returncode == 1 and "lived" not in r.stdout


def test_the_child_of_a_question_is_guarded(monkeypatch):
    from pstviewer import worker
    seen = []
    monkeypatch.setattr(worker, "_limit_resources", lambda gb: None)
    monkeypatch.setattr(worker, "_end_when_frozen", lambda *a: seen.append(1))
    monkeypatch.setattr("pstviewer.askjob.run", lambda *a, **k: 0)
    with pytest.raises(SystemExit):
        worker.ask_main("a", "b", "c", 0.0, None, False, "local")
    assert seen == [1]
