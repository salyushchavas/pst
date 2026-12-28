"""Every text pattern of the package against texts made to make it try for ever.

For each repeat without an end inside a pattern: a beginning that fits, its body many times in different forms, and an end
that does not fit. A pattern that can read the same body in many ways needs twice the time (or more) for each body: 30 of
them are hours. A list of patterns is run in a child, which says which one it is at, so that one that hangs can be named."""
import ast
import importlib
import json
import random
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from re import _constants as K
from re import _parser as P

ROOT = Path(__file__).resolve().parent.parent
SKIP = {"pstviewer.__main__", "pstviewer.sandboxrun"}       # they act when imported


def patterns() -> list[tuple[str, int, str]]:
    """(pattern, flags, where) of every compiled pattern a module holds and every one written in a re.* call."""
    out: dict = {}
    for f in sorted((ROOT / "pstviewer").glob("*.py")):
        name = "pstviewer" if f.stem == "__init__" else f"pstviewer.{f.stem}"
        tree = ast.parse(f.read_text("utf-8"))
        if name not in SKIP:
            for k, v in vars(importlib.import_module(name)).items():
                for x in ([v] if isinstance(v, re.Pattern) else v.values() if isinstance(v, dict) else v if isinstance(v, (list, tuple, set)) else ()):
                    for y in (x if isinstance(x, tuple) else (x,)):
                        if isinstance(y, re.Pattern) and isinstance(y.pattern, str):
                            out.setdefault((y.pattern, y.flags), f"{name}.{k}")
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and getattr(n.func.value, "id", "") == "re" \
                    and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str) and n.func.attr != "escape":
                flags = 0
                for a in [*n.args[1:], *(k.value for k in n.keywords)]:
                    for x in ast.walk(a):
                        if isinstance(x, ast.Attribute) and getattr(x.value, "id", "") == "re" and isinstance(getattr(re, x.attr, None), re.RegexFlag):
                            flags |= getattr(re, x.attr)
                try:
                    out.setdefault((n.args[0].value, re.compile(n.args[0].value, flags).flags), f"{name}:{n.lineno}")
                except re.error:
                    pass
    return [(p, fl, w) for (p, fl), w in out.items()]


CHARS = " \t,.;:-_/'\"()[]<>=@#$&*?!|\n0123456789abcdefgrstxyzABCDEFGRSTXYZé"


def _fits(items, ch: str) -> bool:
    neg, ok = False, False
    for op, av in items:
        if op is K.NEGATE:
            neg = True
        elif op is K.LITERAL:
            ok |= ord(ch) == av
        elif op is K.RANGE:
            ok |= av[0] <= ord(ch) <= av[1]
        elif op is K.CATEGORY:
            rx = {K.CATEGORY_DIGIT: r"\d", K.CATEGORY_NOT_DIGIT: r"\D", K.CATEGORY_SPACE: r"\s", K.CATEGORY_NOT_SPACE: r"\S",
                  K.CATEGORY_WORD: r"\w", K.CATEGORY_NOT_WORD: r"\W"}[av]
            ok |= bool(re.match(rx, ch))
    return ok != neg


def text(tree, r: random.Random, groups: dict) -> str:
    """One text the parsed pattern would take (what stands around it is not looked at)."""
    out = ""
    for op, av in tree:
        if op is K.LITERAL:
            out += chr(av)
        elif op is K.NOT_LITERAL:
            out += r.choice([c for c in CHARS if ord(c) != av])
        elif op is K.ANY:
            out += r.choice("a1 .")
        elif op is K.IN:
            fit = [c for c in CHARS if _fits(av, c)]
            if fit:
                out += r.choice(fit)
            else:
                first = next((a for o, a in av if o in (K.LITERAL, K.RANGE)), None)
                out += chr(first if isinstance(first, int) else first[0]) if first else ""
        elif op in (K.MAX_REPEAT, K.MIN_REPEAT, K.POSSESSIVE_REPEAT):
            lo, hi, body = av
            for _ in range(r.randint(lo, min(int(hi), lo + 2)) if r.random() < .8 else lo):
                out += text(body, r, groups)
        elif op is K.SUBPATTERN:
            got = text(av[3], r, groups)
            if av[0] is not None:
                groups[av[0]] = got
            out += got
        elif op is K.ATOMIC_GROUP:
            out += text(av, r, groups)
        elif op is K.BRANCH:
            out += text(r.choice(av[1]), r, groups)
        elif op is K.GROUPREF:
            out += groups.get(av, "")
    return out


def attacks(pattern: str, flags: int, times: int, seed: int = 1, forms: int = 5) -> list[str]:
    r, out = random.Random(seed), []

    def walk(tree, before) -> None:
        for i, (op, av) in enumerate(tree):
            head = lambda i=i: before() + text(tree[:i], r, {})        # noqa: E731
            if op in (K.MAX_REPEAT, K.MIN_REPEAT):
                if av[1] == K.MAXREPEAT or av[1] > 20:
                    for _ in range(forms):
                        a, b = text(av[2], r, {}), text(av[2], r, {})
                        for body in {a, a + b}:
                            if body:
                                out.extend(head() + body * (times if times < 100 else times // len(body) + 1) + end for end in ("", " \x00", "!~"))
                walk(av[2], head)
            elif op is K.SUBPATTERN:
                walk(av[3], head)
            elif op is K.BRANCH:
                for b in av[1]:
                    walk(b, head)
            elif op in (K.ASSERT, K.ASSERT_NOT):
                walk(av[1], head)
    walk(P.parse(pattern, flags), lambda: "")
    return list(dict.fromkeys(out))


def child(times: int) -> None:
    """Reads patterns from the standard input, says each number before it begins and how long it took after."""
    todo = json.load(sys.stdin)
    for n, p, fl in todo:
        rx = re.compile(p, fl)
        tests = attacks(p, fl, times)
        print("at", n, flush=True)
        worst = (0.0, "")
        for s in tests:
            t = time.perf_counter()
            for _ in rx.finditer(s):
                pass
            worst = max(worst, (time.perf_counter() - t, s[:60]))
        print("done", n, round(worst[0], 3), json.dumps(worst[1]), flush=True)


def slow(times: int, seconds: float, only=None) -> list[tuple[str, float, str]]:
    """(where, seconds, text) of the patterns that need longer than `seconds` for one text; inf: it did not end in that time and was stopped."""
    all_ = patterns()
    todo = [(n, p, fl) for n, (p, fl, w) in enumerate(all_) if only is None or only(w, p)]
    out = []
    while todo:
        c = subprocess.Popen([sys.executable, __file__, str(times)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             cwd=ROOT, env={"PYTHONPATH": str(ROOT), "PATH": ""})
        c.stdin.write(json.dumps(todo))
        c.stdin.close()
        at, last = [None], [time.monotonic()]

        def read(c=c) -> None:
            for ln in c.stdout:
                a = ln.split(" ", 3)
                last[0] = time.monotonic()
                if a[0] == "at":
                    at[0] = int(a[1])
                else:
                    at[0] = None
                    done.add(int(a[1]))
                    if float(a[2]) > seconds:
                        out.append((all_[int(a[1])][2], float(a[2]), json.loads(a[3])))
        done: set[int] = set()
        t = threading.Thread(target=read, daemon=True)
        t.start()
        while c.poll() is None:
            time.sleep(.02)
            if at[0] is not None and time.monotonic() - last[0] > max(4.0, 4 * seconds):
                c.kill()
                out.append((all_[at[0]][2], float("inf"), ""))
                done.add(at[0])
                break
        c.wait()
        t.join(5)
        if not done:
            raise RuntimeError("the child ended before its first pattern")
        todo = [x for x in todo if x[0] not in done]
    return out


if __name__ == "__main__":
    child(int(sys.argv[1]))
