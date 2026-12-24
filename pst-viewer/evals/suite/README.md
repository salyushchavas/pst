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
