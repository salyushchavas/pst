"""Asks the questions of a task file the way the site does (pstviewer.askjob, its production settings) and grades the whole answers.

    cd pst-viewer
    PYTHONPATH=.:tests .venv/bin/python evals/suite/run.py --tasks evals/suite/tasks_dev.json --evidence                    # no AI, free
    PYTHONPATH=.:tests .venv/bin/python evals/suite/run.py --tasks evals/suite/tasks_dev.json --label dev1 --limit 0.10     # real AI

--evidence   how much of the truth stands in the FIRST request already, before the AI chose any tool (no AI is asked).
--limit USD  the most all runs with this ledger may spend together; a request that could pass it is never sent. No limit, no AI.
--each USD   the most one question may cost.  --ids a,b  --groups fact,total  --n 20 (a fixed sample, --seed)  --repeat 3
--effort     low | medium | high, else the site's own setting.
--factory    module:function that returns (provider, Price) for another service or model; the default reads the site's own key and model
             from the environment. A provider is anything with name, model and chat(ChatRequest) -> ChatResult.

Answers go to <work>/<label>.jsonl as they come, so a run that stops goes on where it was. A question the spending limit cut is
counted apart ("cut"), never as unfinished or wrong: run the same label again with room left and it goes on from its saved steps, the way the
site goes on after a pause. The mailboxes are made up (worlds.py)."""
from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import random
import secrets
import statistics
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1]), str(HERE.parents[1] / "tests")]
WORK = HERE.parents[1] / "build" / "evalsuite"

from grade import grade, lines_of  # noqa: E402
from spend import GPT_OSS_120B_GROQ, Metered, Purse, only_run  # noqa: E402


def tasks(path: str) -> list[dict]:
    got = json.loads(Path(path).read_text())
    return got if isinstance(got, list) else got["tasks"]


def world(name: str, work: Path) -> Path:
    """A made-up mailbox, built once and kept."""
    from pstviewer import indexdb
    root = work / "worlds" / name
    if not indexdb.ready(root):         # never made, or by an older reader: the old way of reading would be measured
        import allworlds as worlds
        if root.exists():
            root.replace(root.with_name(f"{name}.old-{time.strftime('%Y%m%d-%H%M%S')}"))      # its saved answers stay readable there
        root.parent.mkdir(parents=True, exist_ok=True)
        worlds.WORLDS[name](root)
    return root


def production() -> dict:
    """The settings the site runs with; a run under others is refused, so its numbers are never taken for the site's."""
    from pstviewer import config
    want = {"ASK_AI_FIRST": True, "ASK_AGENT": True, "ASK_DEPTH_CHOICE": False, "ASK_CHECK_REPAIR": False, "ASK_CONFIRM": True, "ASK_TURNS": True}
    off = {k: getattr(config, k) for k, v in want.items() if bool(getattr(config, k)) != v}
    if off:
        raise SystemExit(f"not the site's settings: {off}")
    return {**{k: bool(getattr(config, k)) for k in want}, "effort": config.ASK_EFFORT, "model": config.GROQ_MODEL}


def groq():
    from pstviewer import config, llm
    key = config._GROQ_KEY              # read from GROQ_API_KEY, which config takes out of the environment
    if not key:
        raise SystemExit("no GROQ_API_KEY in the environment")
    return llm.GroqProvider(key, config.GROQ_MODEL, config.GROQ_BASE_URL, float(config.AI_TIMEOUT_SECONDS)), GPT_OSS_120B_GROQ


class Waits:
    """How long the app stood still for the service's limit of tokens and requests a minute (llm._wait), apart from the time a request took.
    Told right only with --par 1: questions side by side wait at the same time."""

    def __init__(self):
        from pstviewer import llm
        self.total, wait = 0.0, llm._wait

        def timed(*a, **k):
            t0 = time.time()
            try:
                return wait(*a, **k)
            finally:
                self.total += time.time() - t0
        llm._wait = timed


WAITS: Waits | None = None


def together(spans: list[tuple[float, float]]) -> float:
    """Seconds in which at least one request was out."""
    total, end = 0.0, 0.0
    for a, b in sorted(spans):
        total += max(0.0, b - max(a, end))
        end = max(end, b)
    return total


class First:
    """Keeps the first request and ends the question: what the AI would have had in front of it before its first step."""
    name, model, send_turns = "none", "none", True

    def __init__(self):
        self.seen = ""

    def chat(self, req):
        from pstviewer.aitypes import ChatResult, QuotaExhausted, RateHeaders
        if len(req.user or "") < 20:            # the small request that asks which limits the plan has: the site's paid plan
            return ChatResult({"ok": True}, model=self.model, headers=RateHeaders(500_000, 499_999, 60.0, 250_000, 249_000, 1.0, at=time.time()))
        self.seen = self.seen or (req.user or "")
        raise QuotaExhausted("only the first request was wanted")


def ask(root: Path, q: str, today: str, provider, earlier: str | None, seconds: float = 1800, again: str = "", limits: Path | None = None) -> tuple[Path, str]:
    """One question put as the site puts it (sessions._create_store, then askjob.run until it is done). again: the folder of a question
    that was cut, which goes on from its saved steps. limits: the file of what the key has used this minute, one for the whole run as the
    site has one for all it does."""
    from pstviewer import askjob, askplan, workspace
    from pstviewer.askstore import AskStore
    asks, aid = root / "asks", ("e" + secrets.token_hex(8))[:16]
    d, err = Path(again) if again else asks / aid, ""
    if not again:
        with AskStore(d, create=True) as st:
            st.put("request", q)
            st.put("ask_first", True)
            st.save_plan(askplan.answer_plan(q))
            if earlier:
                st.put("earlier_ask", earlier)
            st.put("chat", workspace.chat_for_new(asks, aid, earlier))
            st.put("kind", "question")
            st.put("created", time.time())
            st.add_version(0, "First answer", [], "start")
    try:
        for _ in range(6):
            if askjob.run(d, root, provider=provider, ledger_path=limits or root / "limits.json", deadline=time.time() + seconds, today=date.fromisoformat(today)) == askjob.EXIT_DONE:
                break
    except Exception as e:  # noqa: BLE001 - told with the answer
        err = f"{type(e).__name__}: {e}"[:200]
    return d, err


def answer_of(d: Path, root: Path) -> dict:
    """What the user sees: the words, the rows of every table drawn, the files made."""
    from pstviewer import askagent, workspace
    from pstviewer.askstore import AskStore
    with AskStore(d) as st:
        ans, steps, chat = st.get("answer") or {}, st.get("agent_steps") or [], st.get("chat")
        request = str(st.get("request") or "")
    blocks, tables, files = ans.get("blocks") or {}, [], []
    if blocks.get("tables"):
        ws = workspace.Workspace.open(root, chat, create=False)
        try:
            for name, b in blocks["tables"].items():
                info = ws.info(b.get("name") or name)
                if info is not None:
                    tables.append({"name": info.name, "columns": list(info.columns), "rows": [list(r.values) for r in ws.iter_rows(info.name)]})
        finally:
            ws.close()
    for f in (blocks.get("files") or {}).values():
        p = next((x for x in d.rglob("*") if x.is_file() and x.stat().st_size == f.get("size") and x.suffix != ".db"), None)
        ext, text = (f.get("name") or "").rsplit(".", 1)[-1].lower(), ""
        if p is not None:
            from check_tasks import file_rows, file_text
            try:
                text = "\n".join(" | ".join(map(str, r)) for r in file_rows(f["name"], p.read_bytes())) if ext in ("xlsx", "csv") else file_text(f["name"], p.read_bytes()) or ""
            except Exception as e:  # noqa: BLE001
                text = f"(not opened: {type(e).__name__})"
        files.append({"name": f.get("name"), "ext": ext, "text": text})
    said = [b["unfinished"] for b in (blocks.get("tables") or {}).values() if b.get("unfinished")]      # the page's own line over them
    text = askagent.plain_chars("\n".join([*dict.fromkeys(said), ans.get("text") or ""]))
    return {"text": text, "tables": tables, "files": files, "charts": list(blocks.get("charts") or {}), "finished": bool(text) and not ans.get("stopped") and not ans.get("failed"),
            "shown": "\n".join([request, *(str(s.get("result") or "") for s in steps)]),
            "steps": [{k: v for k, v in (s.get("action") or {}).items() if v not in (None, "", [], {})} for s in steps]}


COSTS = ("usd", "requests", "failed", "prompt", "cached", "completion", "s", "service_s", "limit_s")


def one(task: dict, k: int, args, purse: Purse | None, provider_of, before: list[dict] = ()) -> list[dict]:
    """before: this task's rows of an earlier run that was cut in its last turn."""
    root, rows, earlier = world(task["world"], args.work), list(before), None
    cut = rows.pop() if rows and rows[-1]["grade"]["verdict"] == "cut" else None
    shown: list[str] = []
    for r in rows:
        shown.append(f"{answer_of(Path(r['ask']), root)['shown']}\n{r['text']}")
    if rows:
        earlier = Path(rows[-1]["ask"]).name
    for n, turn in enumerate(task["turns"], 1):
        if n <= len(rows):
            continue
        t0, waited = time.time(), WAITS.total if WAITS else 0.0
        base = {"id": task["id"], "turn": n, "try": k, "group": task["group"], "same_as": task.get("same_as"), "q": turn["q"]}
        if purse is None:
            p = First()
            ask(root, turn["q"], task["today"], p, earlier)
            seen = p.seen.replace(turn["q"], " ")
            got = grade({**turn["gold"], "absent": False, "file": None, "either": None, "must_not": []}, {"text": seen, "finished": bool(seen)})
            rows.append({**base, "in_first_request": got["fields"], "chars": len(seen)})
            break                                       # a follow-up needs the answer before it
        inner, price = provider_of()
        import allworlds as worlds
        m = Metered(inner, price, purse, args.label, args.each, keep_refused=task["world"] in worlds.WORLDS)
        # one that was cut goes on from its steps; a list that was closed early for want of money has its answer already: it is asked anew
        d, err = ask(root, turn["q"], task["today"], m, earlier, args.seconds, again=cut["ask"] if cut and not cut.get("closed") else "",
                     limits=args.work / "limits.json")
        a = answer_of(d, root)
        a["finished"] = a["finished"] and not err
        a["cut"], a["timeout"] = m.stopped, time.time() - t0 >= args.seconds
        # what the chat showed before counts as shown: "£349.40" of a follow-up may rest on the sheet the first question read
        shown.append(f"{a['shown']}\n{a['text']}")
        a["shown"], a["asked"] = "\n".join(shown), " ".join(t["q"] for t in task["turns"][:n])
        rows.append({**base, "text": a["text"], "tables": [{**t, "rows": t["rows"][:400]} for t in a["tables"]], "files": [{**f, "text": f["text"][:4000]} for f in a["files"]],
                     "charts": a["charts"], "finished": a["finished"], "closed": m.stopped and a["finished"], "err": err, "steps": a["steps"], "usd": round(m.spent, 6), "requests": m.n, "failed": m.failed, **m.tokens,
                     "biggest": m.biggest, "s": round(time.time() - t0, 1), "service_s": round(together(m.spans), 2), "limit_s": round((WAITS.total if WAITS else 0.0) - waited, 2), "grade": grade(turn["gold"], a), "ask": str(d), "rounds": (cut or {}).get("rounds", 0) + 1})
        if cut:
            rows[-1].update({c: round(rows[-1][c] + cut.get(c, 0), 6) for c in COSTS})
            cut = None
        earlier = d.name
        if not a["finished"] or a["cut"]:
            break
    return rows


def summary(rows: list[dict]) -> str:
    out = []
    by = defaultdict(list)
    for r in rows:
        by[r["group"]].append(r)
    if rows and "in_first_request" in rows[0]:
        asked = [r for r in rows if r["in_first_request"][1]]
        full = sum(r["in_first_request"][0] == r["in_first_request"][1] for r in asked)
        out.append(f"All the values of the truth in the first request, before any tool: {full} of {len(asked)} questions; "
                   f"{sum(r['in_first_request'][0] for r in asked)} of {sum(r['in_first_request'][1] for r in asked)} values.")
        for g, rs in sorted(by.items()):
            rs = [r for r in rs if r["in_first_request"][1]]
            if rs:
                out.append(f"  {g:14} {sum(r['in_first_request'][0] == r['in_first_request'][1] for r in rs)} of {len(rs)}")
        return "\n".join(out)
    count = lambda rs, v: sum(r["grade"]["verdict"] == v for r in rs)       # noqa: E731
    line = lambda rs: f"right {count(rs, 'right')}, to be read by a person {count(rs, 'look')}, wrong {count(rs, 'wrong')}, unfinished {count(rs, 'unfinished')}, out of time {count(rs, 'timeout')}, cut by the spending limit {count(rs, 'cut')} of {len(rs)}"      # noqa: E731
    out.append("Whole answers, by code (\"right\" is no accuracy before a person has read them): " + line(rows))
    out += [f"  {g:14} {line(rs)}" for g, rs in sorted(by.items())]
    rec = [r["grade"]["records"] for r in rows if r["grade"].get("records")]
    if rec:
        out.append(f"Records: {sum(x['found'] for x in rec)} of {sum(x['wanted'] for x in rec)} right, {sum(x['extra'] for x in rec)} the truth does not have")
    out.append(f"Cost ${sum(r['usd'] for r in rows):.4f}, median ${statistics.median(r['usd'] for r in rows):.4f} a question; requests median {statistics.median(r['requests'] for r in rows)}; "
               f"input {sum(r['prompt'] for r in rows):,} ({sum(r['cached'] for r in rows):,} cached), output {sum(r['completion'] for r in rows):,}; seconds median {statistics.median(r['s'] for r in rows)}")
    if all("limit_s" in r for r in rows):
        mid = lambda k: statistics.median(k(r) for r in rows)       # noqa: E731
        out.append(f"Seconds, median: the AI service {mid(lambda r: r['service_s']):.1f}, the app's own work {mid(lambda r: max(0.0, r['s'] - r['service_s'] - r['limit_s'])):.1f}, "
                   f"waiting for the service's limit {mid(lambda r: r['limit_s']):.1f} (in all {sum(r['limit_s'] for r in rows):.0f}); without the waiting {mid(lambda r: r['s'] - r['limit_s']):.1f}")
    return "\n".join(out)


def unseen(todo: list[dict]) -> list[dict]:
    """The tasks without those of seen.txt: held-out ones whose answers were read, so the product may have been changed for them.
    Asked again they show whether a fix holds, never how good the product is: name them with --ids."""
    used = set((HERE / "seen.txt").read_text().split())
    # another wording of a question that was read is no new question
    used |= {t["same_as"] for t in todo if t["id"] in used and t.get("same_as")}
    left = [t for t in todo if t["id"] not in used and t.get("same_as") not in used]
    if len(left) < len(todo):
        print(f"left out, as they are no longer unseen: {len(todo) - len(left)}")
    return left


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tasks", required=True)
    ap.add_argument("--evidence", action="store_true")
    ap.add_argument("--label", default="run")
    ap.add_argument("--limit", type=float, default=0.0)
    ap.add_argument("--each", type=float, default=0.05)
    ap.add_argument("--ids", default="")
    ap.add_argument("--groups", default="")
    ap.add_argument("--n", type=int, default=0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--par", type=int, default=3)
    ap.add_argument("--seconds", type=float, default=1800, help="the longest one question may take; the site allows a long list hours")
    ap.add_argument("--effort", default="")
    ap.add_argument("--factory", default="")
    ap.add_argument("--spend-group", default="suite")
    ap.add_argument("--ledger", type=Path, default=None)
    ap.add_argument("--work", type=Path, default=WORK)
    args = ap.parse_args()
    if args.effort:
        os.environ["PSTV_ASK_EFFORT"] = args.effort
    args.work.mkdir(parents=True, exist_ok=True)
    # the app's own log (counts and fixed words, never text): why the service refused a reply stands nowhere else
    logging.basicConfig(filename=args.work / f"{args.label}.log", level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    how = production()
    global WAITS
    WAITS = Waits() if args.par == 1 else None
    todo = tasks(args.tasks)
    if args.ids:
        todo = [t for t in todo if t["id"] in args.ids.split(",")]
    else:
        todo = unseen(todo)
    if args.groups:
        todo = [t for t in todo if t["group"] in args.groups.split(",")]
    if args.n and args.n < len(todo):
        todo = random.Random(args.seed).sample(todo, args.n)
    purse, provider_of = None, None
    if not args.evidence:
        if args.limit <= 0:
            raise SystemExit("--limit USD is needed to ask the AI")
        ledger = args.ledger or args.work / "ledger.jsonl"
        alone = only_run(ledger)            # noqa: F841 - held until the run ends
        purse = Purse(ledger, args.limit, args.spend_group)
        make = groq
        if args.factory:
            mod, _, fn = args.factory.partition(":")
            make = getattr(importlib.import_module(mod), fn)
        provider_of = make
    for name in dict.fromkeys(t["world"] for t in todo):
        world(name, args.work)
    out = args.work / f"{args.label}.jsonl"
    before = [json.loads(x) for x in out.read_text().splitlines()] if out.exists() and purse else []
    of = defaultdict(list)
    for r in before:                    # a later row of a turn stands for the earlier ones
        of[r["id"], r["try"]] = [x for x in of[r["id"], r["try"]] if x["turn"] < r["turn"]] + [r]
    done = {k for k, rs in of.items() if rs[-1]["grade"]["verdict"] != "cut"}
    lock, rows = threading.Lock(), [r for k in done for r in of[k]]
    jobs = [(t, k) for k in range(1, args.repeat + 1) for t in todo if (t["id"], k) not in done]

    def run(job) -> None:
        old = of.get((job[0]["id"], job[1]), [])
        got = one(job[0], job[1], args, purse, provider_of, old)
        with lock:
            rows.extend(got)
            if purse:
                with out.open("a") as f:
                    f.writelines(json.dumps(r) + "\n" for r in got if r not in old)
                for r in got:
                    print(f"{r['id']}.{r['turn']} {r['grade']['verdict']:10} ${r['usd']:.4f} {r['requests']} req {r['s']}s  {'; '.join(r['grade']['why'])[:160]}", flush=True)
    with ThreadPoolExecutor(max(1, args.par)) as pool:
        list(pool.map(run, jobs))
    print(json.dumps(how))
    print(summary(rows))
    if purse:
        print(f"Spent by this ledger's group so far: ${purse.spent():.4f} of ${args.limit:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
