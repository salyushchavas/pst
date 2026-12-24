"""The agent's two tools whose engines are built in their own stages: python (stage 3, sandbox.py) and collect
(stage 4, collect.py). Each is reached only through this module, with the call shape its stage documents, so the
merge of those stages only has to point the two loaders below at the final modules. When a module is missing (or
its platform cannot run it) the tool says "That tool is not available here." and nothing else changes.

python: run the AI's code over named result sets of the chat in the sandbox; the tables it saves become new result
sets, its charts chart blocks, its printed text the RESULT (masked by the caller's masker, as every RESULT is).
collect: collect.run(spec, ctx) -> Outcome (columns, result name and id, n_records, coverage, result_text, error,
left = sources left for lack of budget, which "continue" reads).

Tests replace `load_sandbox` / `load_collect` with fakes; nothing here calls an AI or the network."""

from __future__ import annotations

import dataclasses
import re
import importlib
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("pstviewer.agentadapters")

NOT_AVAILABLE = "That tool is not available here."


def _load(name: str):
    try:
        return importlib.import_module(f"pstviewer.{name}")
    except ImportError:
        return None


def load_sandbox():
    """The stage 3 module (sandbox.run, inputs_from, save_results, Limits, available), or None."""
    return _load("sandbox")


def load_collect():
    """The stage 4 module (collect.run, Ctx), or None."""
    mod = _load("collect")
    return mod if mod is not None and callable(getattr(mod, "run", None)) else None


# ------------------------------------------------------------------------------------------------ python
@dataclass
class PyOutcome:
    ok: bool
    text: str                                       # for the AI (masked by run_python's mask)
    results: list = field(default_factory=list)     # workspace ResultInfo of every table it saved
    charts: list = field(default_factory=list)      # chart specs (each with "source" = a saved result name)
    error: str = ""
    seconds: float = 0.0
    trusted: bool = True                            # False: the run's status channel was lost (a security event)
    note: str = ""                                  # the app's own words on the run, for an APP NOTE (never in text, which is data)


def python_available() -> tuple[bool, str]:
    mod = load_sandbox()
    if mod is None or not callable(getattr(mod, "run", None)):
        return False, NOT_AVAILABLE
    avail = getattr(mod, "available", None)
    if callable(avail):
        try:
            ok, why = avail()
        except Exception as e:                    # noqa: BLE001 - a probe that fails means "not here"
            log.info("python sandbox probe failed: %s", type(e).__name__)
            return False, NOT_AVAILABLE
        if not ok:
            return False, f"{NOT_AVAILABLE} ({why})" if why else NOT_AVAILABLE
    return True, ""


def run_python(ws, code: str, inputs: list[str], *, mask: Callable[[str], str], ask: str = "", tz_min: int = 0,
               seconds: float = 60, should_stop: Callable[[], bool] | None = None) -> PyOutcome:
    """Stage 3's run -> save_results, as NOTES.md (stage 3) gives the call shapes. Never raises."""
    ok, why = python_available()
    if not ok:
        return PyOutcome(ok=False, text=why, error=why)
    mod = load_sandbox()
    try:
        tables = mod.inputs_from(ws, list(inputs))
    except Exception as e:                        # noqa: BLE001 - an unknown input is the AI's to fix
        text = mask(f"The inputs could not be read: {e}. Name saved results of this chat; to use a dataset view "
                    "(emails, sheet_rows ...), save what you need from it with sql first and name that.")
        return PyOutcome(ok=False, text=text, error=text)
    limits = mod.Limits(seconds=max(1, min(int(seconds or 60), 600)))
    work_root = ws.dir / "python"
    work_root.mkdir(mode=0o700, exist_ok=True)
    res = mod.run(code, tables, limits, work_root=work_root, tz_min=tz_min, should_stop=should_stop)
    try:
        text, note = res.text(mask=mask), ""
        missing = re.search(r"No module named '([\w.]+)'", text) if not res.ok else None
        if missing:
            # the AI reached for a library the sandbox does not have (pandas, numpy …): say what to use instead,
            # so the next step works instead of trying the same import again
            note = (f"{missing.group(1).split('.')[0][:40]} is not available here: the sandbox has the "
                    "standard library only (csv, json, statistics, math, decimal, collections, itertools, re, "
                    "datetime). table(name) gives a saved result's rows as dicts and save_table(name, rows) saves "
                    "one; sql does joins, filters, groups and sums.")
        trusted = not getattr(res, "status_lost", False)
        infos, charts = ([], [])
        if res.ok and trusted:
            infos, charts = mod.save_results(ws, res, code=code, inputs=list(inputs), ask=ask)
        return PyOutcome(ok=bool(res.ok) and trusted, text=text, results=list(infos), charts=list(charts),
                         error="" if res.ok else str(getattr(res, "error", "") or "the code failed"),
                         seconds=float(getattr(res, "seconds", 0.0) or 0.0), trusted=trusted, note=note)
    finally:
        close = getattr(res, "close", None)
        if callable(close):
            close()


# ------------------------------------------------------------------------------------------------ collect
def collect_available() -> tuple[bool, str]:
    return (True, "") if load_collect() is not None else (False, NOT_AVAILABLE)


def run_collect(spec: dict, **ctx: Any):
    """collect.run(spec, Ctx(**ctx)) -> its Outcome; None when the module is missing. Keys Ctx does not have are
    left out, so either side may add fields."""
    mod = load_collect()
    if mod is None:
        return None
    ctx_cls = getattr(mod, "Ctx", None)
    if ctx_cls is not None and dataclasses.is_dataclass(ctx_cls):
        names = {f.name for f in dataclasses.fields(ctx_cls)}
        ctx_obj = ctx_cls(**{k: v for k, v in ctx.items() if k in names})
    else:
        ctx_obj = ctx
    return mod.run(spec, ctx_obj)
