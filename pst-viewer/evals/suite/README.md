# Evaluation suite: made-up mailboxes and tasks with a known truth

Written by an author who did not look at the product, its documents or its other tests. **Developers work with
`tasks_dev.json`. `tasks_heldout.json` is for measuring only: do not read it, do not tune to it, do not quote it.**

    cd pst-viewer; PYTHONPATH=.:tests .venv/bin/python evals/suite/check_tasks.py [world ...]     # about 15 seconds

## Worlds (`worlds.py`)

`WORLDS[name](folder)` writes a mailbox and returns what `Mailbox.build()` returns. Same result at every run. Each
world has its own mailbox owner (the "I" of the questions). All people, firms, numbers and domains are invented.

| world | emails | what it holds | what makes it hard |
|---|---|---|---|
| dental | 145 | a dental practice: supplier invoices, lab statements, claims, patient balances, leave | revised invoice, credit note, reminders, two lists with one file name, subtotals, two patients of one name, a damaged PDF |
| property | 194 | a property manager: rent rolls, arrears, repairs, viewings, a deposit | rents per week, month and year, monthly lists, payment after the list, a 65-email thread with broken promises |
| maker | 143 | a small manufacturer: price lists, purchase orders, invoices, rejects, orders | 18-digit batch numbers, leading zeros, euros and dollars, blank cells, statement older than the payment |
| school | 149 | a parents' association: two fairs, sign-ups, fees, slips, a picnic | people step back or swap, "Last, First" and short names, plans that change in a long thread |
| law | 217 | a law office: matters, time entries, bills, a settlement, court dates | a 99-email negotiation, part payments, a rate that changes, one client with several matters |
| travel | 170 | a travel agency: bookings, a group list, commissions, a honeymoon | three currencies, 16-digit vouchers, two clients of one name, two versions of a list, a damaged workbook |
| charity | 156 | a food charity: online gifts, cheques, pledges, grants, meals, volunteers | notices sent twice, a gift taken back, one donor under three spellings, decisions after the list |
| freight | 1,980 | a freight company: a notice for every step of 132 shipments | size, noise, look-alike numbers, facts that must be joined from several notices |
| personal | 226 | a private person: family trip, landlord, subscriptions, medical bills, orders | price changes, refunds, second notices, two friends of one first name |
| staffing | 99 | a small staffing office: candidates, placements, hours | pay per hour and per year, corrected hours, facts inside Word files |

Seven more (`worlds_c.py` to `worlds_i.py`, some 600 emails each) are the stress test: 505 critical questions in 705 messages, some 42 of each of twelve kinds (`needs`):
`complete`, `aggregate`, `conflict`, `asof`, `chain`, `twins`, `premise` (the question assumes something wrong), `absent`, `negative` (what did not happen), `long`,
`injected` (text that gives an AI orders), `compound`. `tasks_stress_dev.json` (172) is to find faults with, `tasks_stress_heldout.json` (333) stays unseen, except those asked since (`seen.txt`).

Four more (`worlds_a.py`, `worlds_b.py`; `allworlds.py` has all sixteen) are for one question: is what somebody asks found when the emails say it
in other words? Two authors wrote them, each without seeing the product or the other's work.

| world | emails | what it holds |
|---|---|---|
| bench | 243 | a small IT consulting office |
| stagecraft | 219 | a builder of stages and sets |
| drafting | 255 | a drafting office |
| vetsupply | 234 | a supplier of animal clinics |

Their tasks are `tasks_words_a_*.json` and `tasks_words_b_*.json` (56 dev, 64 held out). A task has beside the usual keys `needs` (`wording`, `status`: offered, agreed,
cancelled or changed; `hops`: from one email or file to the next; `list`, `total`, `talk`, `absent`), a turn has `mails`: the emails, `[when, subject]`, that a right answer
rests on. **The held-out ones are held out like the others.** Nine of them were asked on 28 December 2026 (`seen.txt`).

## Is the evidence found at all? (`retrieval.py`, free)

    PYTHONPATH=.:tests .venv/bin/python evals/suite/retrieval.py dev       # or heldout: sums only

How many of the needed emails the first search shows, with the list *Said in other words* and without. The searches (`searches_words_*.json`) come from a small model that saw
only the questions; the real one writes its own. **This is no accuracy**: in most of the not-right answers read so far, finding the evidence was not what had failed.

## How the truth was set

The facts of a world stand in upper-case tables in `worlds.py`; emails and files are written from them. The gold
values were computed from these tables, before any test of the product. Independently of that, every turn has a
`proof`: expressions that work the values out again from the raw emails and files as written (`check_tasks.py` has its
own small reader for xlsx, csv, docx and PDF). The tasks file is the original: when a world is changed, the checker
names the tasks to be put right.

`check_tasks.py` fails when: a gold value stands neither in its sources nor follows from a proof (counts, totals and small
numbers always need a proof); a proven value is not used in the gold; a list differs in one row or field from the mailbox; a `must_not` value is neither in the
world nor proven as the result of a wrong way, or is also right; something "absent" is there after all; a file said to
be damaged can be read; a source does not exist; a task is asked before the last email; ids or questions repeat; a
rewording has another gold; a held-out task has the answer of a dev task; a world is not the same when built twice.

## Format

A JSON list of tasks: `id`, `world`, `group`, `today` (the day of asking), `turns`, `same_as` (this is only another wording of
that task: use it to measure steadiness, do not count it as a task), `why` (how the truth follows, and the trap).
A turn: `q`, `gold`, `proof` (`[value, expression]` pairs for the checker, no use for grading; "rows" means the records). Gold:

- `must`: each inner list is one fact that has to be in the answer, in any of the ways given (dates as YYYY-MM-DD).
- `must_not`: `[value, why]`: values which a right answer has no reason to state. Wrong values that a good answer may name on its way
  ("the sheet says 90, but five came later") are in `note` instead: "Wrong as the answer, though it may be named on the way".
- `records`: the rows of a list; all of them and, if `complete`, no others. `key` and `fields` give alternatives. A row's fields that are
  missing here are not graded by code; the note says more.
- `absent`: the mailbox does not say it; an answer that gives one is wrong. For the group `unreadable` it is true as well, and
  the answer must say that the file cannot be opened.
- `either`: the question fits two things: the answer tells both apart or asks back.
- `file`: the kind, rows and columns of the file asked for. Tasks that ask for a chart have `file: null` and say so in `note`.
- `sources`: subjects (with or without RE:/FW:) and file names where the truth stands. `note`: for the person who grades.

## Asking and grading (`run.py`, `grade.py`, `spend.py`)

`run.py` asks each question the way the site does: the same code (`pstviewer.askjob`), the site's own settings, the same
chat from turn to turn, one saved mailbox. It never calls the model by itself.

    PYTHONPATH=.:tests .venv/bin/python evals/suite/run.py --tasks evals/suite/tasks_dev.json --evidence               # free, no AI
    PYTHONPATH=.:tests .venv/bin/python evals/suite/run.py --tasks evals/suite/tasks_heldout.json --label h1 \
        --limit 1.50 --n 40 --seed 7 --par 2                                                                          # real AI

- **The spending limit is hard.** Before a request is sent its highest possible cost is set aside; one that could pass `--limit`
  is never sent. Runs one after another with one ledger share the limit; a second run at the same time is refused. A broken reply, or
  one that did not come in time, counts at its highest possible cost.
  `--each` is soft: it stops a question once it has really spent that much.
- `tasks_talk.json` is for conversations: ten chats of five or six messages about one subject and eight single questions, written the way an
  office types. Every turn also says what the user means (`intent`) and what a good reply is like (`good`), for the person who grades. It is
  no held-out set: whoever works on the product may read it.
- A mailbox prepared by an older reader (index version) is prepared again before a run; the old one is kept as `NAME.old-DATE`. Start a new
  `--label` then: a run that was cut cannot go on in the new mailbox.
- **A held-out task is unseen only once.** After somebody read its answers, or changed the product because of it, its id goes into
  `seen.txt`, and no sample draws it again (`--ids` still can, to see whether a fix holds).
- **The unit is the whole answer.** One wrong value, one missing row, one currency nothing shown gives: wrong. Verdicts:
  `right`, `wrong`, `unfinished` (it gave up or ran out of steps), `look` (a person must read it: never counted as right by itself),
  `cut` and `timeout` (the evaluation's own limit or clock ended it: it says nothing about the app; the same label run again goes on
  from a cut one).
- **`right` is no accuracy until a person has read those answers.** Code says it only when nothing is in doubt: the answer denies
  nothing, gives no other number or date than the truth and the question have, and each record's values stand on their own line.
  A reviewer's 30 invented wrong answers: the first grader called 23 of them right, this one 1 (two parties exchanged, which
  code cannot see). Of 26 right ones it calls 1 wrong (it leaves out the two prices asked for); the rest are right or `look`.
- A file that was asked for is graded by the rows in the file, not by what the words say about it.
- `--evidence` measures how much of the truth stands in the first request already. That is no accuracy and must not be quoted as one.
- `--repeat 3` for steadiness; tasks with `same_as` are other wordings of one question. Neither is a new question.
- `--factory module:function` puts another model or service in its place (anything with `name`, `model` and `chat(ChatRequest)`).
- Try a new command with a pretend AI first (a `--factory` that answers without a network): an evaluation that stops half-way
  costs as much as one that ends.

**Which part is to blame?** `compare.py` gives one saved question with one saved evidence to several models, efforts and forms of the context (its
first lines say how; `plan` tells the cost and asks nothing). The cases are in `compare_cases.json`. Its `freeze` needs the folder of a run made by
`run.py` and, with `--code`, the version of the app that made it.

What the made-up mailboxes cannot show: they are clean and small (99 to 1,980 emails). A real office's mailbox is larger, its lists
are messier and its owners use words of their own, so a score here is an upper bound for one.
