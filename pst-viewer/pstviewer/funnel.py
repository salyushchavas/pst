"""The search funnel (no AI): from a plan to a ranked list of conversations worth reading.

Stages (spec 4.3.3): S1 match items, S2 set mass mail aside, S3 group into conversations (and the company
filter), S4 dates per conversation, S5 event words, S6 the candidate step, S7 rank. Only eligible items are
read (rows of ix.item_flags). Every FTS phrase goes through search._fts_term; symbol skills (C#, .NET) are
found only through ix.item_skills. Nothing here stores or returns email text, except short masked quotes in
Links (a subject line or one resume line).
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import skills
from .askplan import events_phrase, skill_labels, what_text
from .askstore import Link, Plan, Ranked
from .cues import EVENT_DOC_TYPES, PLACED_EVENTS, PLACED_OR_WORKING, PLACEMENT_TYPES
from .emlbuild import full_text
from .mask import Masker
from .people import own_mentions
from . import search as search_mod
from .search import _fts_term
from .textutil import emails_in, loose, name_key, signature_lines, split_quoted, strip_subject_prefixes

DOC_WEIGHT = {"start_confirmation": 6, "offer": 5, "po_sow": 5, "onboarding": 4, "rate_confirmation": 3,
              "submission": 2, "rtr": 2, "interview": 2, "requirement": 1}
DEFAULT_EVENTS = ("placed", "submitted", "interview")
# A tracker spreadsheet lists many candidates with their client, vendor, rate and dates: its conversation is read
# first, before any single email.
TRACKER_WEIGHT = 7
TRACKER_MATCH = "has a tracker spreadsheet"
TRACKER_ROW_KINDS = ("candidate", "event")
ITEM_FTS_COLUMNS = "{subject body_text att_names}"
MAX_LINKS_PER_CANDIDATE = 3
MAX_IDS = 50
MAX_TITLE = 120
QUOTE_CHARS = 200


@dataclass(slots=True)
class FunnelResult:
    ranked: list[Ranked]          # EVERY matched conversation, in rank order (askjob applies the cap)
    stages: list[dict]            # {"n","name","label","count"}
    piles: list[dict]             # {"name","label","count","sample"}
    links: list[Link]             # S6 candidate links; askjob turns them into code facts
    matched: int                  # S1 item count
    set_aside: int                # S2 count


@dataclass(slots=True)
class _Item:
    item_id: int
    conv: str
    mass: bool
    doc_type: str
    cues: frozenset[str]
    day: str                      # YYYY-MM-DD ("" when the item has no date)
    subject: str = ""


@dataclass(slots=True)
class _Hit:
    families: list[str] = field(default_factory=list)   # plan families found in the item
    words: list[str] = field(default_factory=list)      # plan words found in the item
    subject: bool = False
    body_att: int = 0                                   # body or attachment hits
    blobs: set[str] = field(default_factory=set)        # attachments that matched
    in_message: list[str] = field(default_factory=list)  # families/words found in the subject or the email's
    #                                                     own text (not only in an attachment)


def _json(values) -> str:
    return json.dumps(list(values))


def _in(values) -> tuple[str, str]:
    return "(SELECT value FROM json_each(?))", _json(values)


def event_targets(events: list[str]) -> tuple[frozenset[str], frozenset[str]]:
    """(event codes, doc types) an item must show for the plan's events. "placed" means offer accepted,
    placed or started. With no events: placements, submissions and interviews."""
    evs: set[str] = set()
    for e in events or DEFAULT_EVENTS:
        evs |= set(PLACED_OR_WORKING) if e == "placed" else {e}
    docs: set[str] = set()
    for e in evs:
        docs |= set(EVENT_DOC_TYPES.get(e, ()))
    if evs & set(PLACED_EVENTS):
        docs |= set(PLACEMENT_TYPES)
    return frozenset(evs), frozenset(docs)


def _shows_event(it: _Item, evs: frozenset[str], docs: frozenset[str]) -> bool:
    return it.doc_type in docs or bool(it.cues & evs)


def _window(plan_from: str | None, plan_to: str | None, meaning: str) -> tuple[str, str] | None:
    """The S4 window as ISO day strings, or None when the plan has no dates. Event dates are often written
    in emails sent before or after the event, so the window is widened by 60 days before and 30 after."""
    if not plan_from and not plan_to:
        return None
    lo, hi = "0000-00-00", "9999-99-99"
    try:
        if plan_from:
            d = date.fromisoformat(plan_from)
            lo = (d - timedelta(days=60) if meaning == "event" else d).isoformat()
        if plan_to:
            d = date.fromisoformat(plan_to)
            hi = (d + timedelta(days=30) if meaning == "event" else d).isoformat()
    except ValueError:
        return None
    return lo, hi


# Events whose date is the day of their email or a few days from it (a submission, an interview set up a week or
# two ahead, a rejection, an offer, a new requirement). Asked about alone, with dates, a conversation is read only
# when an email that shows one of them was sent near the dates: 21 days before to 7 days after (others in the dates
# that show the event go in the "event_not_near" pile). A placement keeps the wide window, since its start date is
# often written weeks before it.
NEAR_EVENTS = frozenset({"submitted", "interview", "rejected", "withdrawn", "offer", "requirement"})
NEAR_BEFORE, NEAR_AFTER = 21, 7


def _near_window(plan: Plan) -> tuple[str, str] | None:
    """The window an email showing the asked event must fall in, for event-only date questions about NEAR_EVENTS
    ("interviews in March 2024"), as ISO day strings; None otherwise."""
    if not (plan.events and plan.event_filter_required and set(plan.events) <= NEAR_EVENTS) \
            or plan.date_meaning != "event" or not (plan.date_from or plan.date_to):
        return None
    lo, hi = "0000-00-00", "9999-99-99"
    try:
        if plan.date_from:
            lo = (date.fromisoformat(plan.date_from) - timedelta(days=NEAR_BEFORE)).isoformat()
        if plan.date_to:
            hi = (date.fromisoformat(plan.date_to) + timedelta(days=NEAR_AFTER)).isoformat()
    except ValueError:
        return None
    return lo, hi


class _Index:
    """Read helpers over mail.db with the index attached as `ix`."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def fts_items(self, phrase: str, columns: str = ITEM_FTS_COLUMNS) -> set[int]:
        term = _fts_term(phrase, phrase=True)
        if term is None:
            return set()
        try:
            rows = self.conn.execute("SELECT rowid FROM fts WHERE fts MATCH ?", (f"{columns} : {term}",))
            return {r[0] for r in rows}
        except sqlite3.OperationalError:
            return set()

    def fts_att(self, phrase: str) -> dict[int, set[str]]:
        """item_id -> blobs, for attachments whose text or file name holds the phrase."""
        term = _fts_term(phrase, phrase=True)
        return {} if term is None else self.att_match(term)

    def att_match(self, term: str) -> dict[int, set[str]]:
        """item_id -> blobs, for attachments whose text or file name matches an FTS expression
        ('"parties" OR "party"')."""
        try:
            rows = self.conn.execute(
                """SELECT a.item_id, t.blob FROM ix.att_text t JOIN attachments a ON a.blob = t.blob
                   WHERE t.rowid IN (SELECT rowid FROM ix.fts_att WHERE fts_att MATCH ?)""", (term,))
            out: dict[int, set[str]] = {}
            for item_id, blob in rows:
                out.setdefault(item_id, set()).add(blob)
            return out
        except sqlite3.OperationalError:
            return {}

    def items(self, ids) -> dict[int, _Item]:
        frag, arg = _in(ids)
        rows = self.conn.execute(
            f"""SELECT f.item_id, f.conv, f.mass, f.doc_type, f.cues, substr(i.date,1,10) day, i.subject
                FROM ix.item_flags f JOIN items i ON i.id = f.item_id WHERE f.item_id IN {frag}""", (arg,))
        return {r[0]: _item(r) for r in rows}

    def conv_items(self, convs) -> dict[str, list[_Item]]:
        """Every eligible item of these conversations, in date order."""
        out: dict[str, list[_Item]] = {}
        if not convs:
            return out
        frag, arg = _in(convs)
        rows = self.conn.execute(
            f"""SELECT f.item_id, f.conv, f.mass, f.doc_type, f.cues, substr(i.date,1,10) day, i.subject
                FROM ix.item_flags f JOIN items i ON i.id = f.item_id WHERE f.conv IN {frag}
                ORDER BY i.date, f.item_id""", (arg,))
        for r in rows:
            it = _item(r)
            out.setdefault(it.conv, []).append(it)
        return out

    def all_items(self) -> list[_Item]:
        rows = self.conn.execute(
            """SELECT f.item_id, f.conv, f.mass, f.doc_type, f.cues, substr(i.date,1,10) day, i.subject
               FROM ix.item_flags f JOIN items i ON i.id = f.item_id""")
        return [_item(r) for r in rows]

    def candidates(self, cids) -> dict[int, dict]:
        if not cids:
            return {}
        frag, arg = _in(cids)
        out = {}
        for r in self.conn.execute(f"SELECT * FROM ix.candidates WHERE cid IN {frag}", (arg,)):
            out[r["cid"]] = _candidate(r)
        return out


def _item(r) -> _Item:
    return _Item(item_id=r[0], conv=r[1], mass=bool(r[2]), doc_type=r[3] or "other",
                 cues=frozenset(c for c in (r[4] or "").split(",") if c), day=r[5] or "", subject=r[6] or "")


def _candidate(r) -> dict:
    def lst(v):
        try:
            x = json.loads(v or "[]")
            return x if isinstance(x, list) else []
        except ValueError:
            return []
    return {"cid": r["cid"], "name": r["name"] or "", "name_key": r["name_key"] or "", "emails": lst(r["emails"]),
            "phones": lst(r["phones"]), "how": r["how"], "blob": r["blob"], "item_id": r["item_id"], "pid": r["pid"],
            "skills": lst(r["skills"]), "ambiguous": bool(r["ambiguous"])}


class _Funnel:
    def __init__(self, conn: sqlite3.Connection, plan: Plan, exclude: set[str]):
        self.ix = _Index(conn)
        self.conn = conn
        self.plan = plan
        self.exclude = exclude
        self.what = what_text(plan)
        self.labels = {s.family: s.label for s in skills.TAXONOMY}
        self.evs, self.docs = event_targets(plan.events)
        self.window = _window(plan.date_from, plan.date_to, plan.date_meaning)
        self.near = _near_window(plan)
        self.stages: list[dict] = []
        self.piles: list[dict] = []
        self._masker: Masker | None = None
        self.cands: dict[int, dict] = {}            # seed candidates (S6)
        self.cid_labels: dict[int, str] = {}        # cid -> skill label of its first link

    # ------------------------------------------------------------------ helpers
    def stage(self, n: int, name: str, label: str, count: int) -> None:
        self.stages.append({"n": n, "name": name, "label": label, "count": int(count)})

    def pile(self, name: str, label: str, count: int, sample: list[int], one: str = "") -> None:
        """A pile of set-aside conversations; `one` is its label for a count of 1 ("1 conversation outside the
        dates"), so every place that shows "{count} {label}" reads right."""
        if count:
            self.piles.append({"name": name, "label": one if count == 1 and one else label, "count": int(count),
                               "sample": sample[:20]})

    def in_dates(self, items: list[_Item]) -> bool:
        """True when a non-mass email of the conversation is in the S4 window (always, with no dates)."""
        if self.window is None:
            return True
        lo, hi = self.window
        return any(not it.mass and it.day and lo <= it.day <= hi for it in items)

    def event_near(self, items: list[_Item]) -> bool:
        """True when a non-mass email that shows the asked event was sent in the near window (always, with none).
        The near window holds the asked dates, so an event email sent on one of them always passes."""
        if self.near is None:
            return True
        lo, hi = self.near
        return any(not it.mass and it.day and lo <= it.day <= hi and _shows_event(it, self.evs, self.docs)
                   for it in items)

    def in_window(self, items: list[_Item]) -> bool:
        return self.in_dates(items) and self.event_near(items)

    @property
    def masker(self) -> Masker:
        if self._masker is None:
            self._masker = Masker()
        return self._masker

    # ------------------------------------------------------------------ S1
    def group_a(self) -> dict[int, _Hit]:
        hits: dict[int, _Hit] = {}
        if self.plan.skills:
            frag, arg = _in(skills.expand(self.plan.skills))
            rows = self.conn.execute(
                f"""SELECT s.item_id, s.family, s.source, s.blob FROM ix.item_skills s
                    JOIN ix.item_flags f ON f.item_id = s.item_id WHERE s.family IN {frag}""", (arg,))
            for item_id, family, source, blob in rows:
                h = hits.setdefault(item_id, _Hit())
                if family not in h.families:
                    h.families.append(family)
                if source in ("subject", "body") and family not in h.in_message:
                    h.in_message.append(family)
                if source == "subject":
                    h.subject = True
                else:
                    h.body_att += 1
                if source == "attachment" and blob:
                    h.blobs.add(blob)
        for word in [*self.plan.skill_words, *self.plan.extra_terms]:
            in_subject = self.ix.fts_items(word, "subject")
            in_message = self.ix.fts_items(word, "{subject body_text}")
            for item_id in self.ix.fts_items(word):
                h = hits.setdefault(item_id, _Hit())
                if word not in h.words:
                    h.words.append(word)
                if item_id in in_message and word not in h.in_message:
                    h.in_message.append(word)
                if item_id in in_subject:
                    h.subject = True
                else:
                    h.body_att += 1
            for item_id, blobs in self.ix.fts_att(word).items():
                h = hits.setdefault(item_id, _Hit())
                if word not in h.words:
                    h.words.append(word)
                h.body_att += 1
                h.blobs |= blobs
        return hits

    def group_b(self) -> set[int]:
        company = self.plan.company
        if not company:
            return set()
        return self.ix.fts_items(company) | set(self.ix.fts_att(company))

    def event_items(self) -> set[int]:
        """S1 with no skills, words or company: items showing the plan's events (or, with no events, the
        placement, submission and interview defaults, plus items that mention a known candidate)."""
        found = {it.item_id for it in self.ix.all_items() if _shows_event(it, self.evs, self.docs)}
        if not self.plan.events:
            found |= {r[0] for r in self.conn.execute(
                "SELECT DISTINCT item_id FROM ix.candidate_mentions WHERE part <> 'quoted'")}
        return found

    def tracker_items(self) -> dict[int, set[str]]:
        """item_id -> its tracker spreadsheets that fit the question: holding one of its skills or words and
        naming its company, when it has those."""
        out: dict[int, set[str]] = {}
        for item_id, blob in self.conn.execute(
                """SELECT a.item_id, a.blob FROM attachments a JOIN ix.att_text t ON t.blob = a.blob
                   WHERE t.is_tracker = 1 AND a.inline = 0 AND a.embedded_item_id IS NULL"""):
            out.setdefault(item_id, set()).add(blob)
        plan = self.plan
        if plan.skills or plan.skill_words or plan.extra_terms:
            ok: set[str] = set()
            if plan.skills:
                frag, arg = _in(skills.expand(plan.skills))
                ok |= {b for (b,) in self.conn.execute(
                    f"""SELECT DISTINCT blob FROM ix.item_skills WHERE source = 'attachment' AND blob IS NOT NULL
                        AND family IN {frag}""", (arg,))}
            for word in [*plan.skill_words, *plan.extra_terms]:
                for blobs in self.ix.fts_att(word).values():
                    ok |= blobs
            out = {i: bs & ok for i, bs in out.items() if bs & ok}
        if plan.company:
            named = set().union(set(), *self.ix.fts_att(plan.company).values())
            out = {i: bs & named for i, bs in out.items() if bs & named}
        return out

    def add_trackers(self, by_conv: dict[str, list[int]], added: dict[str, list[int]],
                     conv_items: dict[str, list[_Item]]) -> set[str]:
        """Every conversation carrying a tracker that fits the question (in the dates, when it has dates), into
        by_conv. Its emails need not say the event's words: the sheet's rows say it, row by row."""
        if self.plan.route != "table" or (self.plan.row_kind or "candidate") not in TRACKER_ROW_KINDS:
            return set()
        t_items = self.tracker_items()
        by_t: dict[str, list[int]] = {}
        for i, it in self.ix.items(set(t_items)).items():
            if not it.mass and it.conv not in self.exclude:
                by_t.setdefault(it.conv, []).append(i)
        new = [c for c in by_t if c not in by_conv and c not in added]
        if new:
            conv_items.update(self.ix.conv_items(new))
        out: set[str] = set()
        for c, ids in by_t.items():
            if self.window is not None and not self.in_dates(conv_items.get(c, [])):
                continue
            out.add(c)
            if c in added:
                added[c] = sorted(set(added[c]) | set(ids))
            else:
                by_conv[c] = sorted(set(by_conv.get(c, [])) | set(ids))
        return out

    # ------------------------------------------------------------------ run
    def run(self) -> FunnelResult:
        plan = self.plan
        use_a = bool(plan.skills or plan.skill_words or plan.extra_terms)
        use_b = bool(plan.company)
        hits = self.group_a() if use_a else {}
        b_items = self.group_b() if use_b else set()
        matched_ids = set(hits) if use_a else (b_items if use_b else self.event_items())
        info = self.ix.items(matched_ids | b_items)
        matched = {i: info[i] for i in matched_ids if i in info}

        # S1, S2
        self.stage(1, "match", f"emails mention {self.what}", len(matched))
        mass = sorted(i for i, it in matched.items() if it.mass)
        self.stage(2, "mass", "hotlists and mass emails set aside", len(mass))
        self.pile("mass", "hotlists and mass emails", len(mass), mass, one="hotlist or mass email")
        live = {i: it for i, it in matched.items() if not it.mass}

        # S3: conversations (and the company filter)
        by_conv: dict[str, list[int]] = {}
        for i in sorted(live):
            by_conv.setdefault(live[i].conv, []).append(i)
        if use_a and use_b:
            b_convs = {info[i].conv for i in b_items if i in info and not info[i].mass}
            failed = [c for c in by_conv if c not in b_convs]
            self.pile("no_company", f"conversations mention {self.what} but not {plan.company}", len(failed),
                      [by_conv[c][0] for c in failed], one=f"conversation mentions {self.what} but not {plan.company}")
            for c in failed:
                del by_conv[c]
            self.stage(3, "conversations", f"conversations that also mention {plan.company}", len(by_conv))
        else:
            self.stage(3, "conversations", "conversations", len(by_conv))
        conv_items = self.ix.conv_items(by_conv)

        # S4: dates, per conversation
        if self.window is not None:
            failed = [c for c in by_conv if not self.in_dates(conv_items.get(c, []))]
            self.pile("outside_dates", "conversations outside the dates", len(failed), [by_conv[c][0] for c in failed],
                      one="conversation outside the dates")
            for c in failed:
                del by_conv[c]
            self.stage(4, "dates", "conversations with an email in the dates", len(by_conv))

        # S5: event words
        if plan.events:
            phrase = events_phrase(plan.events) or "the events asked for"
            without = [c for c in by_conv
                       if not any(not it.mass and _shows_event(it, self.evs, self.docs) for it in conv_items.get(c, []))]
            if plan.event_filter_required:
                self.pile("no_event_words", f"conversations mention {self.what} but not {_singular(phrase)}",
                          len(without), [by_conv[c][0] for c in without],
                          one=f"conversation mentions {self.what} but not {_singular(phrase)}")
                for c in without:
                    del by_conv[c]
            with_words = len(by_conv) if plan.event_filter_required else len(by_conv) - len(without)
            if self.near is not None:
                # In the dates and showing the event, but no email showing it was sent near the dates.
                far = [c for c in by_conv if not self.event_near(conv_items.get(c, []))]
                self.pile("event_not_near", f"conversations in the dates with no email about {phrase} near them",
                          len(far), [by_conv[c][0] for c in far],
                          one=f"conversation in the dates with no email about {phrase} near it")
                for c in far:
                    del by_conv[c]
                self.stage(5, "events", f"conversations with an email about {phrase} near the dates", len(by_conv))
            else:
                self.stage(5, "events", f"conversations with {phrase} words", with_words)

        # S6: the candidate step
        links, reached = self.candidate_step(hits, info, b_items) if use_a else ([], {})
        added: dict[str, list[int]] = {}
        # Only conversations reached by following a candidate (those passed the event and company checks) are
        # added. A seed's own conversation is in `reached` just to carry its cids; if S3-S5 dropped it, it stays out.
        new_convs = [c for c in reached if c not in by_conv and reached[c]["items"]]
        if new_convs:
            extra_items = self.ix.conv_items(new_convs)
            conv_items.update(extra_items)
            for c in new_convs:
                if self.in_window(extra_items.get(c, [])):
                    added[c] = sorted(reached[c]["items"])
        if use_a:
            self.stage(6, "candidates",
                       f"conversations about candidates linked to {self.what} resumes or submissions", len(added))

        # S6b: tracker spreadsheets that fit the question
        trackers = self.add_trackers(by_conv, added, conv_items)

        # S7: rank
        ranked = self.rank(by_conv, added, reached, conv_items, hits, b_items, trackers)
        with_sheet = sum(1 for r in ranked if r.conv in trackers)
        self.stage(7, "ranked", "conversations to read" + (
            f" ({with_sheet} with a tracker spreadsheet, read first)" if with_sheet else ""), len(ranked))
        return FunnelResult(ranked=ranked, stages=self.stages, piles=self.piles, links=links,
                            matched=len(matched), set_aside=len(mass))

    # ------------------------------------------------------------------ S6
    def candidate_step(self, hits: dict[int, _Hit], info: dict[int, _Item],
                       b_items: set[int]) -> tuple[list[Link], dict[str, dict]]:
        seeds_items = [i for i in hits if i in info and not info[i].mass]
        if not seeds_items:
            return [], {}
        seeds: list[tuple[int, int, str, str | None, str]] = []    # (cid, item, how, blob, family-or-word)

        # (a) resume attachments of matched items whose candidate has a plan skill (or whose text matched a word)
        frag, arg = _in(seeds_items)
        resume_rows = self.conn.execute(
            f"""SELECT a.item_id, a.blob FROM attachments a JOIN ix.att_text t ON t.blob = a.blob
                WHERE a.item_id IN {frag} AND t.is_resume = 1""", (arg,)).fetchall()
        blobs = sorted({r[1] for r in resume_rows})
        by_blob: dict[str, list[dict]] = {}
        if blobs:
            bfrag, barg = _in(blobs)
            for r in self.conn.execute(f"SELECT * FROM ix.candidates WHERE blob IN {bfrag}", (barg,)):
                c = _candidate(r)
                by_blob.setdefault(c["blob"], []).append(c)
        for item_id, blob in resume_rows:
            for c in by_blob.get(blob, []):
                fam = next((f for f in skills.expand(self.plan.skills) if f in set(c["skills"])), None)
                h = hits[item_id]
                word = h.words[0] if h.words and blob in h.blobs else None
                if fam or word:
                    seeds.append((c["cid"], item_id, "resume", blob, fam or word))

        # (b) submission-subject candidates of matched items, and (c) candidates mentioned (not only in quoted
        # text) in matched items. They give a "subject" link only when the email itself (its subject or its own
        # text) names the skill. When the skill matched only inside an attachment, such as a resume that lists
        # Java on a QA submission, the candidate is still followed, but the email is no evidence of the job's
        # skill; a resume is linked by (a), with the candidate's own skills.
        for r in self.conn.execute(
                f"SELECT cid, item_id FROM ix.candidates WHERE how = 'submission_subject' AND item_id IN {frag}",
                (arg,)):
            seeds.append(self._message_seed(r[0], r[1], hits[r[1]]))
        ambiguous = {r[0] for r in self.conn.execute("SELECT cid FROM ix.candidates WHERE ambiguous = 1")}
        for cid, item_id, how in self.conn.execute(
                f"""SELECT DISTINCT cid, item_id, how FROM ix.candidate_mentions
                    WHERE item_id IN {frag} AND part IN ('subject','own','attachment')""", (arg,)):
            if how == "name" and cid in ambiguous:
                continue          # "Priya Sharma" could be either Priya: never seed or follow by name alone
            seeds.append(self._message_seed(cid, item_id, hits[item_id]))
        if not seeds:
            return [], {}

        cands = self.ix.candidates({s[0] for s in seeds})
        links = self.make_links(seeds, cands, info)

        # follow the seed candidates into other conversations that show the plan's events
        seed_cids = sorted(cands)
        cfrag, carg = _in(seed_cids)
        follow = self.conn.execute(
            f"""SELECT DISTINCT cid, item_id, how FROM ix.candidate_mentions
                WHERE cid IN {cfrag} AND part <> 'quoted'""", (carg,)).fetchall()
        target_ids = {r[1] for r in follow if not (r[2] == "name" and cands[r[0]]["ambiguous"])}
        targets = self.ix.items(target_ids)
        b_convs = {info[i].conv for i in b_items if i in info and not info[i].mass}
        reached: dict[str, dict] = {}
        for cid, item_id, how in follow:
            it = targets.get(item_id)
            if it is None or it.mass or (how == "name" and cands[cid]["ambiguous"]):
                continue
            if not _shows_event(it, self.evs, self.docs):
                continue
            if self.plan.company and it.conv not in b_convs:
                continue
            if it.conv in self.exclude:
                continue
            entry = reached.setdefault(it.conv, {"items": set(), "cids": set()})
            entry["items"].add(item_id)
            entry["cids"].add(cid)
        # seeds also count as links for the conversations they sit in
        for cid, item_id, *_ in seeds:
            if item_id in info and cid in cands:
                entry = reached.setdefault(info[item_id].conv, {"items": set(), "cids": set()})
                entry["cids"].add(cid)
        self.cands = cands
        for lk in links:
            self.cid_labels.setdefault(lk.cid, lk.label)
        return links, reached

    def _message_seed(self, cid: int, item_id: int, hit: _Hit) -> tuple[int, int, str, None, str]:
        """A (b)/(c) seed: a "subject" link when the email names the skill, else a follow-only seed."""
        for topic in hit.in_message:
            return cid, item_id, "subject", None, topic
        return cid, item_id, "follow", None, ""

    def _label_of(self, topic: str) -> str:
        return self.labels.get(topic, topic)

    def make_links(self, seeds, cands: dict[int, dict], info: dict[int, _Item]) -> list[Link]:
        order = {"resume": 0, "subject": 1}
        per_cid: dict[int, int] = {}
        seen: set[tuple] = set()
        links: list[Link] = []
        for cid, item_id, how, blob, topic in sorted(seeds, key=lambda s: (order.get(s[2], 2), s[1])):
            c = cands.get(cid)
            if c is None or how not in order or not topic or (cid, how, item_id, topic) in seen:
                continue
            if per_cid.get(cid, 0) >= MAX_LINKS_PER_CANDIDATE:
                continue
            quote = self._resume_quote(blob, topic) if how == "resume" else self._item_quote(item_id, topic)
            if how == "subject" and not quote:
                continue          # the email does not show the skill in words a person can check
            seen.add((cid, how, item_id, topic))
            per_cid[cid] = per_cid.get(cid, 0) + 1
            family = topic if topic in self.labels else ""
            links.append(Link(cid=cid, name=c["name"], name_key=c["name_key"] or name_key(c["name"]),
                              emails=c["emails"], phones=c["phones"], family=family, label=self._label_of(topic),
                              item_id=item_id, blob=blob, how=how, quote=quote))
        return links

    def _line_has(self, line: str, topic: str) -> bool:
        if topic in self.labels:
            return topic in skills.scan(line)
        return bool(loose(topic)) and loose(topic) in loose(line)

    def _short(self, line: str) -> str:
        return self.masker.mask(re.sub(r"\s+", " ", line).strip()[:QUOTE_CHARS])

    def _resume_quote(self, blob: str | None, topic: str) -> str:
        r = self.conn.execute("SELECT text FROM ix.att_text WHERE blob = ?", (blob,)).fetchone() if blob else None
        for line in ((r[0] if r else "") or "").splitlines():
            if line.strip() and self._line_has(line, topic):
                return self._short(line)
        return ""

    def _item_quote(self, item_id: int, topic: str) -> str:
        """The subject line when it names the skill, else the first line of the email's own text (signature
        left out) that does; "" when neither does, so a link is never shown with a quote that lacks the skill."""
        r = self.conn.execute("SELECT subject, body_text, body_full FROM items WHERE id = ?", (item_id,)).fetchone()
        if r is None:
            return ""
        subject = r["subject"] or ""
        if self._line_has(subject, topic):
            return self._short(subject)
        own, _ = split_quoted(full_text(r))
        signature = {line.strip() for line in signature_lines(own)}
        for line in own.splitlines():
            if line.strip() and line.strip() not in signature and self._line_has(line, topic):
                return self._short(line)
        return ""

    # ------------------------------------------------------------------ S7
    def rank(self, by_conv: dict[str, list[int]], added: dict[str, list[int]], reached: dict[str, dict],
             conv_items: dict[str, list[_Item]], hits: dict[int, _Hit], b_items: set[int],
             trackers: set[str] = frozenset()) -> list[Ranked]:
        cands = self.cands
        rows: list[Ranked] = []
        days = [it.day for c in (*by_conv, *added) for it in conv_items.get(c, []) if it.day]
        lo = date.fromisoformat(min(days)).toordinal() if days else 0
        hi = date.fromisoformat(max(days)).toordinal() if days else 0
        for conv, items in [*by_conv.items(), *added.items()]:
            if conv in self.exclude:
                continue
            all_items = conv_items.get(conv, [])
            live = [it for it in all_items if not it.mass] or all_items
            linked = reached.get(conv, {}).get("cids", set())
            score = max((DOC_WEIGHT.get(it.doc_type, 0) for it in live), default=0)
            conv_hits = [hits[i] for i in items if i in hits]
            if any(h.subject for h in conv_hits):
                score += 3
            score += min(3, sum(h.body_att for h in conv_hits))
            if linked:
                score += 3
            if conv in trackers:
                score += TRACKER_WEIGHT
            last = max((it.day for it in all_items if it.day), default="")
            first = min((it.day for it in all_items if it.day), default="")
            if last and hi > lo:
                score += (date.fromisoformat(last).toordinal() - lo) / (hi - lo)
            if conv in added:
                names = [cands[c]["name"] for c in sorted(linked) if c in cands][:2]
                topic = next((self.cid_labels[c] for c in sorted(linked) if c in self.cid_labels), self.what)
                match = f"mentions {' and '.join(names) or 'a candidate'}, linked to a {topic} resume or submission"
            elif conv in trackers and not conv_hits and not any(_shows_event(it, self.evs, self.docs) for it in live):
                match = TRACKER_MATCH
            else:
                match = self._match_label(conv_hits, items, b_items)
            title = strip_subject_prefixes((all_items[0].subject if all_items else "") or "")[:MAX_TITLE]
            ids = sorted(set(items) | set(reached.get(conv, {}).get("items", set())))[:MAX_IDS]
            rows.append(Ranked(conv=conv, rank=0, score=round(score, 3), match=match, item_ids=ids,
                               cids=sorted(linked)[:20], title=title, first_date=first, last_date=last))
        return _numbered(rows, by_score=True)

    def _match_label(self, conv_hits: list[_Hit], items: list[int], b_items: set[int]) -> str:
        names: list[str] = []
        for h in conv_hits:
            for t in (*h.families, *h.words):
                label = self._label_of(t)
                if label not in names:
                    names.append(label)
        if self.plan.company:        # every conversation that passed S3 mentions the company somewhere
            names.append(self.plan.company)
        if names:
            return "mentions " + " and ".join(names[:3])
        return f"has {events_phrase(self.plan.events) or 'placement'} words"


def _numbered(rows: list[Ranked], *, by_score: bool) -> list[Ranked]:
    """Rank order: best score first (when by_score), then newest last email, then conversation id; ranks 1..n."""
    rows.sort(key=lambda r: r.conv)
    rows.sort(key=lambda r: r.last_date or "", reverse=True)
    if by_score:
        rows.sort(key=lambda r: r.score, reverse=True)
    for n, r in enumerate(rows, start=1):
        r.rank = n
    return rows


def _singular(phrase: str) -> str:
    return {"placements": "a placement", "submissions": "a submission", "interviews": "an interview",
            "offers": "an offer", "requirements": "a requirement", "starts": "a start"}.get(phrase, phrase)


def run(conn: sqlite3.Connection, plan: Plan, *, exclude_convs: set[str] = frozenset()) -> FunnelResult:
    """Every conversation that matches the plan, ranked (conn has ix attached)."""
    return searched(conn, plan, _Funnel(conn, plan, set(exclude_convs)).run())


SEARCH_STAGE = "emails the search for your question finds"


def search_convs(conn: sqlite3.Connection, plan: Plan) -> list[str] | None:
    """The conversations holding an email the plan's search finds (the AI's search-box query, run as the search
    box runs it), newest first; None when the plan has no search."""
    q = getattr(plan, "search", "")
    if not q:
        return None
    try:
        clause, args = search_mod.ask_clause(q, has_index=True, db=conn)
        rows = conn.execute(f"""SELECT f.conv, max(i.date) FROM ix.item_flags f JOIN items i ON i.id = f.item_id
                                WHERE {clause} GROUP BY f.conv ORDER BY max(i.date) DESC, f.conv""", args).fetchall()
    except (search_mod.SearchError, sqlite3.OperationalError):
        return None
    return [r[0] for r in rows if r[0]]


def searched(conn: sqlite3.Connection, plan: Plan, res: FunnelResult, *, fill: int = 0) -> FunnelResult:
    """Only the conversations the plan's search finds, in the funnel's order. fill: when none of the funnel's
    are among them (a written answer whose words no found email holds), up to this many of the search's own,
    newest first, stand in: the search is what the question asked for."""
    convs = search_convs(conn, plan)
    if convs is None:
        return res
    allowed = set(convs)
    kept = [r for r in res.ranked if r.conv in allowed]
    if not kept and fill and convs:
        idx = _Index(conn)
        conv_items = idx.conv_items(convs[:fill])
        for conv in convs[:fill]:
            its = conv_items.get(conv) or []
            days = [it.day for it in its if it.day]
            kept.append(Ranked(conv=conv, rank=0, score=0.0, match="found by the search",
                               item_ids=sorted(it.item_id for it in its)[:MAX_IDS], cids=[],
                               title=strip_subject_prefixes(its[0].subject if its else "")[:MAX_TITLE],
                               first_date=min(days, default=""), last_date=max(days, default="")))
    for n, r in enumerate(kept, start=1):
        r.rank = n
    links = res.links
    if links:
        frag, arg = _in(sorted({lk.item_id for lk in links}))
        conv_of = dict(conn.execute(f"SELECT item_id, conv FROM ix.item_flags WHERE item_id IN {frag}", (arg,)))
        links = [lk for lk in links if conv_of.get(lk.item_id) in allowed]
    stages = [*res.stages, {"n": 8, "name": "search", "label": SEARCH_STAGE, "count": len(kept)}]
    return FunnelResult(ranked=kept, stages=stages, piles=res.piles, links=links, matched=res.matched,
                        set_aside=res.set_aside)


# --------------------------------------------------------------------------------------------- written answers

_BM25 = "bm25(fts, 6.0, 4.0, 2.0, 1.0, 3.0, 2.0)"


DEEP_MATCH = "read in depth: every conversation"


def all_conversations(conn: sqlite3.Connection, *, exclude: set[str] = frozenset()) -> list[Ranked]:
    """In depth: every conversation of the mailbox, those in `exclude` (already ranked by the search) left out.
    Conversations a person wrote come first, newest first; then bulk mail and machine-sent mail (no-reply,
    notifications), newest first, which In depth reads too: a vendor's requirement blast is "bulk" mail."""
    rows = conn.execute(
        """SELECT f.conv, min(i.date), max(i.date), max(f.mass = 0 AND NOT EXISTS (
               SELECT 1 FROM ix.person_items pi JOIN ix.people p ON p.pid = pi.pid
               WHERE pi.item_id = f.item_id AND pi.role = 'from' AND p.kind = 'role'))
           FROM ix.item_flags f JOIN items i ON i.id = f.item_id GROUP BY f.conv""").fetchall()
    convs = {conv: (first or "", last or "", bool(person)) for conv, first, last, person in rows
             if conv and conv not in exclude}
    titles: dict[str, str] = {}
    for conv, subject in conn.execute(
            """SELECT f.conv, i.subject FROM ix.item_flags f JOIN items i ON i.id = f.item_id
               ORDER BY i.date DESC, i.id DESC"""):
        if conv in convs:
            titles[conv] = subject or ""          # the oldest email's subject wins (the last one written)
    out = [Ranked(conv=conv, rank=0, score=1.0 if person else 0.0, match=DEEP_MATCH, item_ids=[], cids=[],
                  title=strip_subject_prefixes(titles.get(conv, ""))[:MAX_TITLE], first_date=first[:10],
                  last_date=last[:10]) for conv, (first, last, person) in convs.items()]
    out = _numbered(out, by_score=True)
    for r in out:
        r.score = 0.0
    return out


def answer_words(plan: Plan) -> list[str]:
    """What a written answer searches for: the plan's words, skills, client and person, in that order."""
    words = [*plan.extra_terms, *skill_labels(plan)]
    if plan.company:
        words.append(plan.company)
    if plan.person:
        words += emails_in(plan.person) or [plan.person]
    return list(dict.fromkeys(w for w in words if isinstance(w, str) and w.strip()))


def _in_window(day: str, date_from: str | None, date_to: str | None) -> bool:
    if not day:
        return False
    return (not date_from or day >= date_from[:10]) and (not date_to or day <= date_to[:10])


_PREFIX_MIN = 5          # a shorter word is never the start of longer ones ("ben" would find "bench")
# _more_forms are read when over 3 times as many emails hold them as the word's own forms: "bills" with two
# emails signed "Bill" and 23 that say "Billing"; never "notes" (six emails) with the one that says "as noted"
_MORE_FORMS_SHARE = 3
_VOWELS = "aeiou"
# Past forms English does not spell with -ed ("what did we pay?" finds "paid")
_IRREGULAR: dict[str, tuple[str, ...]] = {
    "pay": ("paid",), "lay": ("laid",), "meet": ("met",), "hold": ("held",), "keep": ("kept",), "sell": ("sold",),
    "buy": ("bought",), "win": ("won",), "lose": ("lost",), "take": ("took", "taken"), "hear": ("heard",),
    "mean": ("meant",), "deal": ("dealt",), "lend": ("lent",), "run": ("ran",), "feel": ("felt",),
    "spend": ("spent",), "build": ("built",), "bring": ("brought",), "begin": ("began", "begun"),
    "speak": ("spoke", "spoken"), "break": ("broke", "broken"), "choose": ("chose", "chosen"),
    "write": ("wrote", "written"), "teach": ("taught",)}
# Short words office staff type for longer ones, searched as both ("dev" finds "Java Developer", "subs" finds
# "Submission - Chen Wexley - Java")
_SHORT_FOR: dict[str, tuple[str, ...]] = {
    "dev": ("developer", "developers", "development"),
    "sub": ("submission", "submissions", "subcontractor", "subcontractors"),
    "req": ("requirement", "requirements", "requisition", "requisitions"), "mgr": ("manager", "managers"),
    "eng": ("engineer", "engineers", "engineering"), "doc": ("document", "documents"),
    "ref": ("reference", "references"), "exp": ("experience",), "info": ("information",),
    "app": ("application", "applications")}
_NOT_PLURAL = frozenset({"news"})       # "news" is not more than one "new"


def _plural(w: str) -> str:
    """"party" -> parties, "box" -> boxes, "bill" -> bills."""
    if w.endswith("y") and w[-2] not in _VOWELS:
        return w[:-1] + "ies"
    if w.endswith(("s", "x", "z", "ch", "sh")):
        return w + "es"
    return w + "s"


def _doubles(w: str) -> bool | None:
    """Whether English doubles the last letter before -ed, -ing, -er: "plan" -> planned, "quit" -> quitting
    (one vowel sound before one last consonant); "join" -> joined, "bill" -> billed, "pay" -> paying do not.
    None for a word of more vowel sounds, which goes either way ("submit" -> submitted, "open" -> opened)."""
    s = w.replace("qu", "qw")                       # the u of "qu" is not a vowel sound
    if len(s) < 3 or s[-1] in _VOWELS + "wxy" or s[-2] not in _VOWELS or s[-3] in _VOWELS:
        return False
    return True if len(re.findall(f"[{_VOWELS}]+", s)) == 1 else None


def _with_ending(w: str, ending: str) -> list[str]:
    """The word with an ending, spelled as English spells it: "bill" + ing -> billing, "hire" + ed -> hired,
    "agree" + ing -> agreeing, "copy" + ed -> copied, "plan" + ed -> planned, "submit" + ed -> submitted and
    submited (one of them is the word); "pay" + ment -> payment, "place" + ment -> placement."""
    if ending[0] not in _VOWELS:
        return [w + ending]
    if w.endswith("ee"):
        # "fee" + d would be "feed", another word
        return [w + ending] if ending == "ing" else [w[:-1] + ending] if len(w) > 3 else []
    if w.endswith("e"):
        return [w[:-1] + ending]                    # hired, hiring, manager
    if w.endswith("y") and w[-2] not in _VOWELS:
        return [w + ending] if ending == "ing" else [w[:-1] + "i" + ending]     # copying; copied, copier
    double = _doubles(w)
    if double is None:
        return [w + w[-1] + ending, w + ending]
    return [w + w[-1] + ending] if double else [w + ending]


def _inflections(w: str, *, agent: bool) -> list[str]:
    """The other whole forms of a singular word: "bill" -> bills, billed, billing; "join" -> joins, joined,
    joining; "pay" -> pays, paid, paying, payment, payments (a spare form like "billment" that no email holds
    finds nothing). With agent also -er and -ers ("manage" -> manager), which a short word does not get:
    "late" -> later and "form" -> former are other words."""
    out = [_plural(w)]
    for ending in ("ed", "ing", "ment", "ments") + (("er", "ers") if agent else ()):
        out += _with_ending(w, ending)
    return out + list(_IRREGULAR.get(w, ()))


def _singulars(w: str) -> tuple[list[str], list[str]]:
    """(the singular spellings of an -s word, the ones whose other forms it also finds); both empty for a word
    that is not one. "parties" -> party, partie (only party's forms: "movies" is not "moving"); "boxes" -> box,
    boxe; "bills" -> bill; "pays" -> pay; "news", "class", "status", "analysis" -> none."""
    if len(w) < 4 or w in _NOT_PLURAL or not w.endswith("s") or w.endswith(("ss", "us", "is")):
        return [], []
    if len(w) >= _PREFIX_MIN and w.endswith("ies"):
        return [w[:-3] + "y", w[:-3] + "ie"], [w[:-3] + "y"]
    if len(w) >= _PREFIX_MIN and w.endswith(("ches", "shes", "sses", "xes", "zes", "uses")):
        return [w[:-2], w[:-1]], [w[:-2], w[:-1]]               # "caches" -> cache, "statuses" -> status
    return [w[:-1]], [w[:-1]]


def _word_forms(word: str, *, name: bool = False) -> tuple[list[str], bool]:
    """(the whole words one question word is searched as, whether the first one also finds longer words in an
    email). A plural and its singular: "parties" -> parties, party, partie, partied, partying (never "part",
    which finds "Partners"); "boxes" -> boxes, box, boxe; "bills" -> bills, bill; "submits" -> submits, submit,
    submitted, submitting (a singular of _PREFIX_MIN letters or more brings its other forms; a shorter one's,
    "billed" and "billing", are _more_forms). A singular and its other forms: "party" -> party, parties,
    partied...; "bill" -> bill, bills, billed, billing; "pay" -> pay, pays, paid, paying, payment, payments;
    "dev" -> dev, devs..., developer, developers. A short name (name: "Ben" for Ben Achterberg, the company
    asked about) or a short word typed with a capital ("Ben", "Java") is the word and its plural only. Only a
    singular of _PREFIX_MIN letters or more is also the start of longer words ("agree" finds "agreement"); a
    shorter one would find "bench" for "ben"."""
    typed = word.strip()
    w = typed.casefold()
    if len(w) < 3:
        return [w], False                                       # "go", "qa": as typed
    short = len(w) < _PREFIX_MIN
    if short and (name or typed[:1].isupper()):
        return [w, _plural(w)], False                           # "Ben" is not "Benning", "Bill" not "billing"
    spellings, stems = _singulars(w)
    if spellings:
        forms = [w, *spellings]
        for s in stems:
            forms += _SHORT_FOR.get(s, ())                      # "devs" -> developers
            if len(s) >= _PREFIX_MIN:
                forms += _inflections(s, agent=True)            # "submits" -> submitted, as "submit" finds it
        return list(dict.fromkeys(forms)), False
    if not short:
        return [w, *_inflections(w, agent=True)], True
    return [w, *_inflections(w, agent=False), *_SHORT_FOR.get(w, ())], False


def _more_forms(word: str, *, name: bool = False) -> list[str]:
    """The forms a word is also searched with when few emails hold its own (_MORE_FORMS_SHARE), ranked below
    them: the other forms of a short singular for an -s word ("bills" -> billed, billing; "joins" -> joined,
    joining; "pays" -> paid, paying, payment), and of a short first name typed with a capital ("Bill" -> billed,
    billing: "Bill rates for our placements?" may only start with a capital, even with a contact called Bill).
    Not always: "notes" is in the tracker and three emails, and the one that says "as noted" is about something
    else; "Ben" is in eleven emails, and a few that say "Benning Road" are not read. None for any other word, or
    for a name searched only as written (name: the person or company asked about, a skill like "Java")."""
    typed = word.strip()
    w = typed.casefold()
    if not w.isalpha() or name:
        return []
    have = set(_word_forms(typed)[0])
    if len(w) < _PREFIX_MIN and typed[:1].isupper():
        more = _word_forms(w)[0] + _more_forms(w)               # "Bill": bill, bills, billed, billing
    else:
        more = [f for s in _singulars(w)[1] for f in _word_forms(s)[0]]
    return [f for f in dict.fromkeys(more) if f not in have]


def _word_match(word: str, *, whole: bool = False, name: bool = False, attachment: bool = False) -> str | None:
    """The FTS expression for one word of a question: as written when whole (a name or a phrase: "Zed Quill",
    not "Quill*"); else its whole forms (_word_forms: '"parties" OR "party" OR "partie"'). An email and its
    attachments are searched with the same forms, except that in an email a singular of _PREFIX_MIN letters
    or more also finds longer words ('"agree"* OR ...'); an attachment never does (resumes say "Harborview
    Logistics", which is not "harbor"). A word that is not only letters is searched as before in an email
    ("C#", "part-time"), and as written in an attachment."""
    w = word.strip()
    if whole or not w.isalpha():
        return _fts_term(w, phrase=whole or attachment)
    forms, prefix = _word_forms(w, name=name)
    return _any_of(forms, prefix=prefix and not attachment)


def _any_of(forms: list[str], *, prefix: bool = False) -> str | None:
    """'"bill" OR "bills" OR "billed"': the first one also the start of longer words with prefix."""
    terms = [t for t in (_fts_term(f, phrase=True) for f in dict.fromkeys(forms)) if t]
    if terms and prefix:
        terms[0] += "*"
    return " OR ".join(terms) or None


def _name_words(conn: sqlite3.Connection, plan: Plan, words: list[str]) -> set[str]:
    """The short words of a question searched as names (the word and its plural, never "benning" or
    "billing"): the person or company the question is about, and a word typed with a capital that is a skill
    ("Java") or a word of the name of someone who writes to or hears from the mailbox ("Ben" for Ben
    Achterberg) or of a person in a resume. A capital alone is not a name: "Bill rates for our placements?"
    only starts with one. Nor is a word of a newsletter's or a mailing list's name ("Tech Hiring Digest",
    "Vendor Desk 00"), or a word typed in lower case ("what are the bill rates?" with a contact called Bill).
    A first name's other forms are still read when few emails hold the name (_more_forms: "Bill" with a
    contact called Bill finds "Billing" after his emails)."""
    about = {plan.person, plan.company} - {None, ""}
    out: set[str] = set()
    for word in words:
        w = word.strip()
        if not (w.isalpha() and 3 <= len(w) < _PREFIX_MIN):
            continue
        if word in about or (w[:1].isupper() and
                             (skills.resolve(w) is not None or _known_name(conn, w.casefold()))):
            out.add(word)
    return out


def _known_name(conn: sqlite3.Connection, w: str) -> bool:
    """Whether a word is a word of the name of a person in a resume, or of someone with an email of the mailbox
    that is not mass mail (not a role box or a name with a number in it, like "Vendor Desk 00")."""
    like = f"% {w} %"
    try:
        return conn.execute(
            """SELECT 1 FROM ix.people p WHERE ' ' || p.name_key || ' ' LIKE ? AND p.kind <> 'role'
                   AND p.name_key NOT GLOB '*[0-9]*'
                   AND EXISTS (SELECT 1 FROM ix.person_items pi JOIN ix.item_flags f ON f.item_id = pi.item_id
                               WHERE pi.pid = p.pid AND f.mass = 0)
               UNION ALL SELECT 1 FROM ix.candidates WHERE ' ' || name_key || ' ' LIKE ? LIMIT 1""",
            (like, like)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def _full_name(conn: sqlite3.Connection, w: str, words: list[str]) -> bool:
    """Whether a first name is typed with another capitalised word of the question that is the rest of one
    person's name ("Mark" in "what did Mark Tollen say?" with a contact called Mark Tollen): a name, then."""
    others = [o.strip().casefold() for o in words if o.strip().isalpha() and o.strip()[:1].isupper()
              and o.strip().casefold() != w.casefold()]
    if not others:
        return False
    first, ors = f"% {w.casefold()} %", " OR ".join(["' ' || name_key || ' ' LIKE ?"] * len(others))
    rest = [f"% {o} %" for o in others]
    try:
        return conn.execute(
            f"""SELECT 1 FROM ix.people WHERE kind <> 'role' AND ' ' || name_key || ' ' LIKE ? AND ({ors})
                UNION ALL SELECT 1 FROM ix.candidates WHERE ' ' || name_key || ' ' LIKE ? AND ({ors}) LIMIT 1""",
            (first, *rest, first, *rest)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def _typed_inside(word: str, question: str) -> bool:
    """Whether a word is typed with its capital inside a sentence of the question, where a capital is a name
    ("what did Mark say?", "what does Mark want?"), not only at its start ("Bill rates for our placements?",
    "Thanks. Bill rate for Hugo?", "... (follow-up: Bill rates?)")."""
    for m in re.finditer(rf"(?<![\w'-]){re.escape(word)}(?![\w'-])", question or ""):
        before = question[:m.start()].rstrip(" \t\"'(")
        if before and before[-1] not in ".?!:;\n":
            return True
    return False


def top_conversations(conn: sqlite3.Connection, plan: Plan, *, limit: int = 12,
                      fallback: bool = True, exact: frozenset[str] = frozenset(),
                      question: str = "") -> FunnelResult:
    """_top_conversations, kept to the conversations the plan's search finds (see searched)."""
    res = _top_conversations(conn, plan, limit=limit, fallback=fallback, exact=exact, question=question)
    return searched(conn, plan, res, fill=max(limit, 12))


def _top_conversations(conn: sqlite3.Connection, plan: Plan, *, limit: int = 12,
                       fallback: bool = True, exact: frozenset[str] = frozenset(),
                       question: str = "") -> FunnelResult:
    """The conversations that best match a question to answer in words (no staffing bias, no mass-mail set
    aside): ranked by how many of the words they hold, then by how many in the words' own forms rather than
    _more_forms, then by not being mass mail, then by text relevance.
    With no word to search for, or no match, the newest conversations stand in (said in the stage label);
    fallback=False: none do when the words were searched and nothing held them (a person or an address that
    no email mentions is not answered from unrelated emails). question: the text asked, which tells a first
    name typed inside a sentence ("what did Mark say?") from a capital that only starts it ("Bill rates?")."""
    words = answer_words(plan)
    idx = _Index(conn)
    where, args = [], []
    if plan.date_from:
        where.append("i.date >= ?")
        args.append(plan.date_from)
    if plan.date_to:
        where.append("i.date < ?")
        args.append(plan.date_to + "T99")           # the whole last day (ISO text compares by character)
    dated = (" AND " + " AND ".join(where)) if where else ""
    score: dict[int, float] = {}
    cover: dict[int, set[str]] = {}

    def search(term: str, att_term: str | None) -> tuple[list, list[int]]:
        """(email rowid and relevance, attachment email ids) in the dates asked."""
        try:
            rows = conn.execute(f"""SELECT fts.rowid, -{_BM25} FROM fts JOIN ix.item_flags f ON f.item_id = fts.rowid
                                    JOIN items i ON i.id = fts.rowid WHERE fts MATCH ?{dated}
                                    ORDER BY {_BM25} LIMIT 2000""", (term, *args)).fetchall()
        except sqlite3.OperationalError:
            rows = []
        # the same words as in the email ("obligations" or "obligation"), never the start of a longer one
        att = list(idx.att_match(att_term)) if att_term else []
        if att and where:                           # an attachment's email, in the dates asked, as above
            att = [i for i, it in idx.items(att).items() if _in_window(it.day, plan.date_from, plan.date_to)]
        return rows, att

    names = _name_words(conn, plan, words)
    about = {plan.person, plan.company} - {None, ""}
    terms: dict[str, tuple[str | None, str | None, str | None]] = {}
    for w in words:
        whole = " " in w.strip() or "@" in w or w in exact     # a name asked about, an address or a phrase:
        name = w in names                                       # as written, not "Quill*"
        # a capital that is no one's name may only start the question: "Bill rates for our placements?"
        typed = w.casefold() if w.isalpha() and not (whole or name) else w
        # so may a first name ("Bill" with a contact called Bill), whose other forms are _more_forms; the person
        # or company asked about, a skill ("Java"), a first name with the rest of the name ("Mark Tollen") or
        # typed with its capital inside a sentence ("what did Mark say?") are only that, never "marked"
        only_name = name and (w in about or skills.resolve(w) is not None or _full_name(conn, w, words)
                              or _typed_inside(w, question))
        terms[w] = (_word_match(typed, whole=whole, name=name),
                    _word_match(typed, whole=whole, name=name, attachment=True),
                    None if whole else _any_of(_more_forms(typed, name=only_name)))
    held: dict[int, set[str]] = {}                  # the words an email holds in their own forms

    def add(w: str, rows: list, att: list[int]) -> None:
        for item_id, sc in rows:
            score[item_id] = max(score.get(item_id, 0.0), float(sc or 0.0))
            cover.setdefault(item_id, set()).add(w)
        for item_id in att:
            cover.setdefault(item_id, set()).add(w)
            score.setdefault(item_id, 0.5)

    for w, (term, att_term, more) in terms.items():
        if term is None:
            continue
        rows, att = search(term, att_term)
        add(w, rows, att)
        own = {i for i, _ in rows} | set(att)
        for item_id in own:
            held.setdefault(item_id, set()).add(w)
        if more:                                    # "bills": billed, billing, ranked after bill and bills
            more_rows, more_att = search(more, more)
            new = ({i for i, _ in more_rows} | set(more_att)) - own
            if len(new) > _MORE_FORMS_SHARE * len(own):
                add(w, [r for r in more_rows if r[0] in new], [i for i in more_att if i in new])
                if not own:                         # no email says bills or bill: "Billing" is as good
                    for item_id in new:
                        held.setdefault(item_id, set()).add(w)
    stage = "best matches for the words of your question"
    searched = any(t is not None for t, _, _ in terms.values())
    if not score and searched and not fallback:
        return FunnelResult(ranked=[], stages=[{"n": 1, "name": "answer", "label": "no email held the words of "
                                                "your question", "count": 0}], piles=[], links=[], matched=0,
                            set_aside=0)
    if not score:
        rows = conn.execute(f"""SELECT f.item_id FROM ix.item_flags f JOIN items i ON i.id = f.item_id
                                WHERE f.mass = 0{dated} ORDER BY i.date DESC LIMIT 200""", args).fetchall()
        score = {r[0]: 0.0 for r in rows}
        stage = "the newest conversations (no email held the words of your question)"
    items = idx.items(list(score))
    by: dict[str, dict] = {}
    for item_id, it in items.items():
        e = by.setdefault(it.conv, {"items": [], "score": 0.0, "words": set(), "held": set(), "mass": True,
                                    "last": ""})
        e["items"].append(item_id)
        e["score"] = max(e["score"], score.get(item_id, 0.0))
        e["words"] |= cover.get(item_id, set())
        e["held"] |= held.get(item_id, set())
        e["mass"] = e["mass"] and it.mass
        e["last"] = max(e["last"], it.day or "")
    # the most words first; of as many, the most in their own forms ("Bill" before "Billing" for "bills")
    order = sorted(by.items(), key=lambda kv: (len(kv[1]["words"]), len(kv[1]["held"]), not kv[1]["mass"],
                                               kv[1]["score"], kv[1]["last"], kv[0]), reverse=True)
    conv_items = idx.conv_items([c for c, _ in order[:limit]])
    ranked: list[Ranked] = []
    for n, (conv, e) in enumerate(order, start=1):
        its = conv_items.get(conv) or [items[i] for i in sorted(e["items"]) if i in items]
        days = [it.day for it in its if it.day]
        found = sorted(e["words"])
        ranked.append(Ranked(conv=conv, rank=n, score=round(e["score"], 3),
                             match=("mentions " + " and ".join(found[:3])) if found else "newest",
                             item_ids=sorted(e["items"])[:MAX_IDS], cids=[],
                             title=strip_subject_prefixes(its[0].subject if its else "")[:MAX_TITLE],
                             first_date=min(days, default=""), last_date=max(days, default="")))
    return FunnelResult(ranked=ranked, stages=[{"n": 1, "name": "answer", "label": stage, "count": len(ranked)}],
                        piles=[], links=[], matched=len(score), set_aside=0)


# --------------------------------------------------------------------------------------------- people

_LEAD = re.compile(r"^\s*(?:who\s+is|who's|tell\s+me\s+(?:everything\s+)?about|everything\s+about|"
                   r"what\s+do\s+(?:we|you|i)\s+know\s+about|show\s+me|find)\s+", re.I)


def _person_entry(r) -> dict:
    return {"pid": r["pid"], "name": r["name"] or "", "email": r["email"] or "",
            "n_items": int((r["n_from"] or 0) + (r["n_to"] or 0))}


def _candidate_entry(conn: sqlite3.Connection, c: dict) -> dict:
    # a name two people share counts only the emails tied to this one (people.own_mentions)
    n = len(own_mentions(conn, [c["cid"]])[0])
    return {"cid": c["cid"], "name": c["name"], "email": (c["emails"] or [""])[0], "n_items": int(n or 0)}


def resolve_person(conn: sqlite3.Connection, text: str) -> list[dict]:
    """People and candidates the text names, best first (most emails): an exact email address first, then the
    same name (in any order, initials ignored), then names holding every word typed. A person who is also a
    candidate is one entry carrying both "pid" and "cid"."""
    found: list[dict] = []
    addresses = emails_in(text or "")
    if addresses:
        afrag, aarg = _in(addresses)
        found += [_person_entry(r) for r in conn.execute(f"SELECT * FROM ix.people WHERE email IN {afrag}", (aarg,))]
        rows = conn.execute(f"""SELECT * FROM ix.candidates c WHERE EXISTS
                                (SELECT 1 FROM json_each(c.emails) e WHERE lower(e.value) IN {afrag})""", (aarg,))
        found += [_candidate_entry(conn, _candidate(r)) for r in rows]
    else:
        name = _LEAD.sub("", text or "").strip(" ?.!\"'")
        key = name_key(name)
        if key:
            found = _by_name(conn, key)
            if not found:
                found = _by_tokens(conn, key.split())
    return _merge_people(conn, found)


def _by_name(conn: sqlite3.Connection, key: str) -> list[dict]:
    out = [_person_entry(r) for r in conn.execute(
        "SELECT * FROM ix.people WHERE name_key = ? AND kind NOT IN ('role')", (key,))]
    first = key.split()[0]
    # other display names the person used (people.names), checked in Python
    for r in conn.execute("SELECT * FROM ix.people WHERE names LIKE ? AND name_key <> ? AND kind NOT IN ('role')",
                          (f"%{first}%", key)):
        try:
            names = json.loads(r["names"] or "[]")
        except ValueError:
            names = []
        if any(name_key(n) == key for n in names if isinstance(n, str)):
            out.append(_person_entry(r))
    out += [_candidate_entry(conn, _candidate(r)) for r in conn.execute(
        "SELECT * FROM ix.candidates WHERE name_key = ?", (key,))]
    return out


def _by_tokens(conn: sqlite3.Connection, tokens: list[str]) -> list[dict]:
    tokens = [t for t in tokens if len(t) >= 3]
    if not tokens:
        return []
    like = f"%{tokens[0]}%"
    want = set(tokens)
    out = [_person_entry(r) for r in conn.execute(
        "SELECT * FROM ix.people WHERE name_key LIKE ? AND kind NOT IN ('role') LIMIT 500", (like,))
        if want <= set((r["name_key"] or "").split())]
    out += [_candidate_entry(conn, _candidate(r)) for r in conn.execute(
        "SELECT * FROM ix.candidates WHERE name_key LIKE ? LIMIT 500", (like,))
        if want <= set((r["name_key"] or "").split())]
    return out[:20]


def _merge_people(conn: sqlite3.Connection, found: list[dict]) -> list[dict]:
    by_pid: dict[int, dict] = {}
    out: list[dict] = []
    seen_cids: set[int] = set()
    for e in found:
        if "pid" in e and e["pid"] is not None:
            if e["pid"] in by_pid:
                continue
            by_pid[e["pid"]] = e
            out.append(e)
    for e in found:
        if "cid" not in e or e["cid"] in seen_cids:
            continue
        seen_cids.add(e["cid"])
        r = conn.execute("SELECT pid FROM ix.candidates WHERE cid = ?", (e["cid"],)).fetchone()
        pid = r[0] if r else None
        if pid is not None and pid in by_pid:
            by_pid[pid].setdefault("cid", e["cid"])
            continue
        out.append(e)
    for e in out:          # a person who is also a candidate
        if "pid" in e and "cid" not in e:
            r = conn.execute("SELECT cid FROM ix.candidates WHERE pid = ? ORDER BY cid LIMIT 1", (e["pid"],)).fetchone()
            if r:
                e["cid"] = r[0]
    out.sort(key=lambda e: (-e.get("n_items", 0), e.get("name", ""), e.get("email", "")))
    return out


def person_convs(conn: sqlite3.Connection, who: dict) -> FunnelResult:
    """The conversations of one person (person asks): their own emails (people) and the emails that mention
    them (candidates), mass mail set aside, newest first. Optional keys of `who`: date_from, date_to and
    date_meaning (from the plan) apply the S4 date rule."""
    ix = _Index(conn)
    label = who.get("name") or who.get("email") or "this person"
    ids: set[int] = set()
    pid, cid = who.get("pid"), who.get("cid")
    if pid is not None:
        ids |= {r[0] for r in conn.execute("SELECT item_id FROM ix.person_items WHERE pid = ?", (pid,))}
    cids = {cid} if cid is not None else set()
    if pid is not None:
        cids |= {r[0] for r in conn.execute("SELECT cid FROM ix.candidates WHERE pid = ?", (pid,))}
    if cids:
        frag, arg = _in(sorted(cids))
        ids |= {r[0] for r in conn.execute(
            f"SELECT item_id FROM ix.candidate_mentions WHERE cid IN {frag} AND part <> 'quoted'", (arg,))}
    info = ix.items(ids)
    stages: list[dict] = [{"n": 1, "name": "match", "label": f"emails with {label}", "count": len(info)}]
    mass = sorted(i for i, it in info.items() if it.mass)
    stages.append({"n": 2, "name": "mass", "label": "hotlists and mass emails set aside", "count": len(mass)})
    piles = [{"name": "mass", "label": "hotlist or mass email" if len(mass) == 1 else "hotlists and mass emails",
              "count": len(mass), "sample": mass[:20]}] if mass else []
    by_conv: dict[str, list[int]] = {}
    for i in sorted(info):
        if not info[i].mass:
            by_conv.setdefault(info[i].conv, []).append(i)
    stages.append({"n": 3, "name": "conversations", "label": "conversations", "count": len(by_conv)})
    conv_items = ix.conv_items(by_conv)
    window = _window(who.get("date_from"), who.get("date_to"), who.get("date_meaning") or "event")
    if window is not None:
        lo, hi = window
        failed = [c for c in by_conv
                  if not any(not it.mass and it.day and lo <= it.day <= hi for it in conv_items.get(c, []))]
        if failed:
            piles.append({"name": "outside_dates", "count": len(failed), "sample": [by_conv[c][0] for c in failed][:20],
                          "label": "conversation outside the dates" if len(failed) == 1 else
                          "conversations outside the dates"})
        for c in failed:
            del by_conv[c]
        stages.append({"n": 4, "name": "dates", "label": "conversations with an email in the dates",
                       "count": len(by_conv)})
    rows = []
    for conv, items in by_conv.items():
        all_items = conv_items.get(conv, [])
        last = max((it.day for it in all_items if it.day), default="")
        first = min((it.day for it in all_items if it.day), default="")
        title = strip_subject_prefixes((all_items[0].subject if all_items else "") or "")[:MAX_TITLE]
        rows.append(Ranked(conv=conv, rank=0, score=0.0, match=f"emails with {label}", item_ids=items[:MAX_IDS],
                           cids=sorted(cids)[:20], title=title, first_date=first, last_date=last))
    rows = _numbered(rows, by_score=False)
    stages.append({"n": 7, "name": "ranked", "label": "conversations to read", "count": len(rows)})
    return FunnelResult(ranked=rows, stages=stages, piles=piles, links=[], matched=len(info), set_aside=len(mass))
