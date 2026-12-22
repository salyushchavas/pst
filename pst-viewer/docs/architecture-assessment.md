# Ask: engineering assessment (2026-12-23)

What Ask can and cannot do today, area by area: what causes wrong answers, what can be fixed inside the
current design, what truly needs a design change, and how to test each one objectively. It is based on five
independent read-only reviews of the code, offline probes, the offline evaluation in `evals/offline_eval.py`, and an
offline replay of the frozen benchmark. No paid AI run was made for it.

Words used here: a **source** is an email, an attachment or a spreadsheet row. A **record** is one thing
collect lists (a person, an invoice, a contract). An **event** is one occurrence that belongs to a record (a project
of a person, a payment of an invoice). The **gold plan** is the tool calls a careful assistant would make for a
question.

## 1. Summary

The architecture holds up: an agent loop over exact tools (search, count, read, SQL, sandboxed Python, collect),
with every table drawn from saved results. Every number shown in a table can be traced to a source. The
weaknesses are not in the tools. They are in what reaches the AI and what the AI is told:

1. **Relationships between facts were lost when records were joined.** A person's 2022 project and 2024 project
   became one row, so "Java under Dana at more than $80" could match values from two different projects. This is now
   fixed. Records keep their events apart (`event_on`, plus an events set with one row per event). When the main row
   still takes a value from an older event, that cell is marked. The probe and the offline eval both confirm it.
2. **Units were dropped.** "$90/hr" and "$120,000/yr" were both just numbers, so a sum mixed hourly and yearly
   rates. Fixed with `per()` in SQL and Python.
3. **The answer's words are not checked by default.** The production path shows the AI's reply exactly as written.
   Numbers in that reply that appear in no result were counted but never shown. Now they are shown under the answer,
   and earlier answers no longer count as evidence for later ones.
4. **Coverage gaps are not always said.** These are now said: words found only inside attachments, searches cut
   at 500 characters, a forced answer when no lookup was left, and spreadsheets that could not be read. Still not
   read at all: calendar items' attachments, inline images, sheets inside zips or attached .msg files, PDFs past
   page 6 (or 60).
5. **The test suite tested a different configuration from the site.** Tests defaulted to the opposite flags.
   There is now a full-chat test that runs with the site's flags, but that is one test, not a suite.

What cannot be fixed without paid runs: whether the real AI chooses the right plan, describes tables correctly
(MAP), and writes its answer from the results without error. The offline evaluation scripts the AI. It measures
the engine, not the AI's judgment. Section 5 proposes a $1 paid evaluation for when you approve it.

## 2. The 17 areas

Each area lists what works, what is partial or missing, what causes wrong answers, whether it is fixable in the
current design, and how to test it. **Done now** marks changes made in this pass. None are committed.

### 2.1 Intent understanding
- **Works:** the AI reads every message itself (no keyword routing on the live path). Follow-ups get the earlier
  questions and answers whole.
- **Partial:** conditions are free text. Collect's spec has no date range, threshold or exclusion fields, so the AI
  must apply those afterwards with SQL. Collect judged tables by the current message only.
- **Wrong answers come from:** a condition dropped between turns ("only the current ones", then "add rates");
  "paid" read too broadly. The system prompt says a word like "active" keeps every value that may mean it, which
  is right for listing and wrong for "only confirmed".
- **Done now:** collect is told the chat's earlier questions (oldest first, at most 3) together with the new one.
- **Fixable here:** yes. A "confirmed only" phrase in the question should make the system prompt's broad-reading
  rule step aside. That is a one-line prompt change, but it needs a paid check.
- **Test:** a multi-turn script where turn 2 narrows and turn 3 adds a column. Expected rows are known. Count rows
  that break a condition set in an earlier turn (target 0).

### 2.2 Dynamic schema understanding
- **Works:** sheets with stacked, side-by-side, titled or total rows; headers in different words (MAP maps by
  meaning); first and last names in two columns (now joined); a text-only table without headings (now read whole
  when the AI says its first row is a record).
- **Missing:** merged cells (no fill-down); headers that are periods ("2022 | 2023 | 2024"); two-row headers;
  key-value sheets; formulas with no cached value (read as blank, no note); hidden rows (read, not flagged); sheets
  inside zips or attached emails; tables inside docx, PDF or HTML (flattened to text).
- **Wrong answers come from:** a wrong header row, which shifts every column; a period header read as
  "Column 1..4".
- **Fixable here:** yes, in `sheets.py`: fill-down for merged cells, period headers kept as names, a note for
  formulas with no value. docx tables need a `doc_tables` reader, which is new code but no new design.
- **Test:** a folder of made-up workbooks, one per layout, each with a known cell-by-cell answer. Score: cells
  right per layout.

### 2.3 Planning and tool selection
- **Works:** one tool call per step. Repeated calls are steered elsewhere. The step budget is said to the AI.
- **Partial:** effort is always "low". There is no separate plan for simple and complex questions; the AI decides
  its own path.
- **Wrong answers come from:** stopping after one empty search; using sql over a few files instead of collect;
  answering when the step limit is hit without saying so.
- **Done now:** when the AI is forced to answer because no lookup is left, it is told to say what its answer leaves
  out, and the chat says it may be incomplete.
- **Fixable here:** yes. See 3.2 for the simple/complex split.
- **Test:** gold plans for 30 questions. Record the tool sequence from paid runs, then score the right tool family
  (collect vs sql vs search), steps used, and answers given at the cap.

### 2.4 Semantic understanding
- **Works:** MAP and FACT describe tables in their own words, and code decides from that description
  (`decide()`). Payments alone are never proof: they go to Needs a look with a question to the user.
- **Done now:** the benchmark wording was removed from the MAP and FACT prompts (it covered payroll, deposits,
  interviews and one company name). Examples now come from several businesses.
- **Missing:** search has no meaning-based matching: "invoice" does not find "bill" unless the AI adds the word
  with OR.
- **Wrong answers come from:** a table described wrongly, which no offline test can catch.
- **Test:** paid MAP micro-eval: 6 table packs from 6 industries, each with known decisions. About $0.10.

### 2.5 Entity, event and relationship resolution
- **Works:** exact keys; one record per name across spellings (word order, one changed letter, a short form);
  rows of one table never merged.
- **Done now:**
  - **Events.** A record keeps its events apart. With `event_on`, its row is its newest event whole, and blanks
    say what the other events hold. Without it, a value from an older event that disagrees is marked. Every event
    is also saved one row each.
  - **Contact guard.** One name with two different emails or phones is two records, said as such. This now also
    applies when records are joined by name (`match_on`), not only one per value.
  - **Joins by contact.** One name written two ways with the same email or phone is now joined.
  - **Fixed false merges.** Anagrams no longer join ("Dan Lee" / "Ed Lane"), and containment no longer joins
    organisations ("Acme Corp" / "Acme Corp East").
- **Missing:** typed relations between facts (memory has `relate()`, nothing calls it); organisations as records
  of their own; "who reported to whom" beyond what one row says.
- **Wrong answers come from:** two people with one name and no contact details (cannot be told apart, so they
  are joined and the join is said); the AI not using `event_on` when it should (now described in the tool).
- **Test:** the offline eval (staff-1 to staff-6, people-1) plus the frozen benchmark replay. Paid: does the AI
  pass `event_on` for event-level questions?

### 2.6 Temporal reasoning
- **Works:** the user's own days in search; ISO and written dates; newest-source-wins by date.
- **Done now:** a spreadsheet row's date is the first time its file was seen, so an old tracker sent again
  later no longer counts as new data.
- **Missing:** "Q3 2024", "FY24", "next Monday"; a source-date column in results; validity periods
  ("valid from/to") outside memory.
- **Wrong answers come from:** ambiguous dates like 03/11/2024 (read month first); a start date taken from the
  email date.
- **Test:** date-format packs with known ISO dates; legal-1 in the offline eval.

### 2.7 Cross-document reasoning
- **Works:** collect reads every table of every file and every matching email, and joins records across them.
  SQL joins across saved results.
- **Partial:** the AI reads emails in batches (read_all), and its notes are joined by the AI, not by code.
- **Wrong answers come from:** a status in one email and the amount in another not being joined because their
  keys differ ("INV-7" vs "Invoice 7").
- **Test:** the construction world (status changes across two sheets). Paid: "which invoices were paid after the
  reminder" across emails.

### 2.8 Financial accuracy
- **Works:** exact sums in SQL and Python; currency(); "(1,200)" read as negative; "2.5m" read as millions.
- **Done now:** `per()` gives the period of a rate (hour, day, week, month, year). "$85 hourly" and
  "4,000 monthly" are now read as numbers. The SQL help text says to sum or compare only within one per() and one
  currency().
- **Missing:** ranges like "$90-95/hr"; currency conversion (it should stay missing and be said); tax lines are
  read as data rows.
- **Wrong answers come from:** the AI writing a total in its words that it did not compute. That is now shown
  under the answer as "not in what Ask read".
- **Test:** the accounting world (credit notes, void invoices, outstanding totals) and staff-2 (mixed units).

### 2.9 Negative, missing and contradictory evidence
- **Works:** a blank cell has a reason; conflicts are kept with every value; Needs a look holds rows whose
  status cannot be told, each with why; unclear status values are listed.
- **Done now:**
  - Searches say when matches exist only inside attachments.
  - Spreadsheets that could not be read are named.
  - A summary bug was fixed: it said "No record of this kind was found" when records existed.
- **Missing:** answer-level labels (Confirmed / Contradicted / Uncertain / Unavailable). They exist per cell,
  not per answer sentence.
- **Wrong answers come from:** "none found" after one search miss; the AI not reading the Needs a look note.
  That note is now an APP NOTE outside the data fence, and it used to be cut off.
- **Test:** household world (missing month), logistics (unsorted status), legal-2 (blank date with reason).

### 2.10 Iterative self-correction
- **Works:** a zero-hit search gets a hint; repeated calls are steered; a call that fails is told back as a
  RESULT.
- **Missing:** a re-plan when a result contradicts the plan; a check of the draft on the production path
  (ASK_CHECK_REPAIR is off).
- **Fixable here:** yes. A cheap code check (prose numbers, links) could send one repair round only when it
  finds something. That costs nothing for clean answers.
- **Test:** an adversarial fake that writes an invented number. Count how often it is shown or repaired.

### 2.11 Memory and follow-ups
- **Works:** every turn verbatim; saved results reused; facts with evidence and dates; contradictions kept side
  by side; forget by id.
- **Done now:**
  - Facts below 0.5 confidence show NOT CONFIRMED with the reason.
  - Facts with no source say so.
  - An earlier answer whose numbers were found in nothing it read is said so to the next question.
  - Earlier answers' own words are no longer evidence for new answers. Earlier table rows still are, because
    they come from saved results.
- **Missing:** the spec or SQL that made each saved result is not in the memory brief.
- **Test:** the full-chat production test (follow-up keeps conditions). Paid: a 6-turn chat with known answers.

### 2.12 Dynamic reports and insights
- **Works:** tables, charts and xlsx/csv/pdf/docx files from saved results; formulas; split-by sheets.
- **Partial:** the AI can still type a markdown table or a SQL `VALUES` list itself, and those rows come from no
  source.
- **Fixable here:** mark tables and file parts with no source rows as "typed by the AI".
- **Test:** compare file cells with the saved result cells. Target: all equal.

### 2.13 Coverage
- **Works:** collect says what it read: tables, emails, budget left, Continue.
- **Done now:** the attachments-only note, the step-limit note, the unreadable-files line, and app notes no
  longer cut at 400 characters.
- **Missing:**
  - Calendar items' and contacts' attachments are neither read nor counted.
  - Inline images are not read.
  - The desktop app has no OCR.
  - PDFs are read to 6 pages (60 when small).
  - Search excludes attached emails; the SQL view includes them.
- **Test:** a mailbox with one of each unread kind. Every one must appear in `unread` or a collect line.

### 2.14 Hallucination protection
- **Works:** tables from saved results; cites filtered to emails the AI was shown; collect values checked word
  for word; made-up links shown as plain text with a warning.
- **Done now:** unbacked numbers are shown under the answer; earlier answers no longer prove later ones.
- **Still possible:**
  - invented names in prose;
  - a real cite that does not support the claim;
  - typed tables;
  - a `_src` with a valid shape but a wrong row (`parse_src` checks only the shape);
  - "complete" claims.
- **Test:** an adversarial fake per type. Count each that reaches the user unmarked (target 0 for numbers and
  links).

### 2.15 Privacy and prompt injection
- **Works:**
  - Mailbox text is fenced as untrusted.
  - Phone numbers, emails and IDs are masked before sending (by label).
  - Logs carry no content.
  - The sandbox is a separate process with an audit hook, Seatbelt or seccomp, and Landlock.
  - Each session's routes check the owner cookie.
- **Done now:**
  - The fence can no longer be closed or imitated by text in any case, in full-width letters, with
    &gt;-escapes, or with invisible characters.
  - "APP NOTE" lookalikes are defanged the same way.
  - Collect's key guidance is now outside the fence.
- **Missing:**
  - The masker misses unlabelled ID formats (SSN without a label, Aadhaar, PAN, UK NI, passwords).
  - Strict sandbox mode is off on the website.
  - The Linux sandbox layer has never run on a real kernel.
  - All sessions run as one Unix user.
  - There is no dollar cap per day.
- **Needs approval:** strict sandbox mode on Railway (it may refuse some Python the AI writes); a daily dollar cap.
- **Test:** the injection packs in the fence tests; the full-chat test turn 3. Paid: an email that tells the AI to
  forget memory or to make a file.

### 2.16 Generalization
- **Works:** the full system prompt, collect's prompts and decide() hold no business rule.
- **Done now:** MAP and FACT examples from six industries; the user's placement rule is passed as the user's own
  rules, never coded.
- **Still staffing-shaped:**
  - the free-plan system prompt (15 staffing words, which tests require);
  - the index (candidates, resume and tracker kinds, an IT skill list);
  - the answer checker's regexes on the old path.
- **Test:** the offline eval spans staffing, construction, accounting, legal, logistics and household. Paid: 24
  questions spread over six industries.

### 2.17 Cost
- **Today (from the reviews, at $0.33 / $0.71 per million tokens):** "hi" is about 6-8k input tokens (under $0.01);
  a simple question $0.005-0.008; a medium one with 4-6 calls $0.03-0.04; a complex one about $0.15; collect over a
  large mailbox $0.13-0.20.
- **Missing:** no per-question token cap on the loop itself (worst case about $1, inferred); after Continue,
  collect's budget is not capped.
- **Done now:** nothing adds an AI call. Every change is code-side or a few prompt words, and they appear only
  when they apply (the step-limit sentence, the notes).
- **Test:** the token ledger per question in a paid run, compared with these bands.

## 3. Design decisions

### 3.1 Is one row per person wrong?
No, but it was incomplete. One row per person is what users ask for ("list everyone placed"). It is wrong only
when conditions span two fields that can come from two events. The fix keeps both views:
- the main row (newest event; a value from another event is marked);
- the events set (one row per event, never mixed).

The collect result and an APP NOTE tell the AI which one to filter. Whether the real AI follows that is the main
item for the paid evaluation.

### 3.2 Simple questions vs complex ones
Simple questions should cost no extra AI calls. Today a simple question is about 2 calls (one tool step and the
answer), which is already near the floor. The proposal is not a router (routers broke on unfamiliar words before).
It is a code-side shortcut for questions whose answer is one exact count or list. The shortcut answers in the
same call only when the AI's first tool call is a count or search with no conditions on fields. Expected saving:
one call on about a third of questions. This needs a paid check of the shortcut's hit rate before it ships.

### 3.3 Can the agent change its approach?
Partly. It sees every RESULT and may change tools at any step. Repeats are steered. A forced answer now says
what is left out. It is never made to re-plan. A cheap addition: when a collect result says "Needs a look: N" or
"Files not read", the next step's APP NOTE asks the AI to say so. That is done now, through the app notes.

### 3.4 Assumptions challenged
- "More checks make answers better." The old path ran about 4,000 lines of regex checks, and they were
  staffing-shaped. The production path dropped them and shows the reply as written. Showing the problems
  (unbacked numbers, made-up links, forced answers) is cheaper and more honest than rewriting the reply.
- "Collect is the answer to everything." It is the answer to "every record of a kind". For "what did X say about
  Y", reading the emails is better and cheaper.
- "Tests passing means it works." The tests ran with the opposite flags from the site. That is now reduced by one
  production-config full-chat test, not eliminated.

## 4. Offline evaluation (no AI cost)

`evals/offline_eval.py` builds seven made-up worlds:
- staffing, two variants;
- people with one name;
- construction contracts;
- accounting invoices with a credit note;
- a legal docket;
- logistics with an unreadable workbook;
- household rent receipts.

It runs 19 questions with known answers through the real engine, using the scripted AI and the gold plan.

| | Last commit (695ed88) | Working tree |
|---|---|---|
| Cases right (18 comparable) | 12 | 18 |
| Plus the status-column case (newer table description only) | not comparable | 1 of 1 |

The last commit fails these:
- event-level conditions (staff-1, staff-3), because it had no events;
- mixed units (staff-2);
- a newest project with a blank lead (staff-6);
- two people of one name (people-1);
- the unreadable workbook not named (ship-2).

Limits of this measure:
- I wrote the cases after building the features. Two of them still found real failures in the new code, which
  were then fixed (two people of one name joined by `match_on`; the unreadable workbook not named).
- The scripted AI is an oracle for table descriptions.
- It does not measure the AI's plan or its prose.
- 19 cases is a small sample.

The frozen benchmark replay (run 6, no AI, frozen key and matcher) is identical before and after this pass:
199 found, 31 missed, precision 95.7%, recall 86.5%, F1 90.9%, 0 field changes.

### 4.1 Field accuracy on the benchmark (run 6 replayed, no AI)

The owner's rules are that Date is the start date and Amount is the bill rate with its unit. Each shown value was
traced to the spreadsheet column it was read from (aggregates only, no names):

| Field | Filled | Read from the column the rule means | Other columns |
|---|---|---|---|
| Date | 184 of 208 | 152 from start-date columns ("Project Start Date", "Project St Dt", "Start Date") | 32 from a column headed "DATE" in payment-collection sheets (a collection date) |
| Amount | 175 of 208 | 58 from rate columns ("PO Rate", "Billing rate") | 103 payment amounts ("Amount", "Collected amount"), 4 pay rates, about 10 plainly wrong columns ("Total Hours", "Till Date", "Years", "S No", a date) |

Of the 175 amounts, 11 write their period (all yearly, "K/PA") and 16 write a currency. The other values are bare
numbers ("96", "3000"), so "with its unit" cannot be met from the sources. A unit inferred from the column name
would be an assumption, and would have to be shown as one.

The cause is the spec, not the reader. The run asked for a field named "Amount", and MAP matched it to columns
named "Amount". The collect tool now tells the AI to name each field as exactly as the user means it ("Start
date", not "Date"). Whether that fixes this needs one new run, about $0.10.

Files not read in that mailbox: 1,415 of 4,215 attachments. Of these:
- 967 are images and 277 are scanned PDFs: no OCR on this Mac, because tesseract is not installed;
- 78 are partly scanned;
- 45 are attached emails' own attachments;
- 20 were cut at a size limit;
- 15 are empty, 6 unsupported, 5 locked and 2 too slow.

The website's Docker image installs tesseract with English only, so a server run would read most of the images and
scans.

## 5. Paid evaluation proposal ($1 at most; needs your approval)

| Pack | What it measures | Runs | Estimate |
|---|---|---|---|
| MAP/FACT micro-eval | Table descriptions and decisions on 6 table packs from 6 industries, known decisions | 6 x 3 | $0.10 |
| Simple and medium questions | 24 questions over the made-up worlds, known answers, production flags | 24 | $0.36 |
| Investigations | 6 compound or event-level questions (does the AI use event_on, per(), the events set?) | 6 | $0.36 |
| Field names as meant | Run 6 again with "Start date" and "Bill rate" as the fields: does Amount come from rate columns? | 1 | $0.10 |
| Reserve | Re-runs of failures after a fix | | $0.08 |

Each run is scored by code against known answers. Each AI call's tokens and cost are logged, and the total is
reported before the next pack starts.

## 6. Priorities and acceptance criteria

| Priority | Work | Accepted when |
|---|---|---|
| P0 | Paid eval (section 5) | Event-level questions: the AI filters the events set in 5 of 6; MAP decisions right in 16 of 18 |
| P0 | Strict sandbox on the website, daily dollar cap | A strict-mode run of the sandbox tests on Linux passes; the cap stops a job and says so |
| P1 | Sheets: merged cells, period headers, formula notes | The layout pack scores every cell right |
| P1 | Typed tables marked (markdown, VALUES, python save_table) | Every table with no source rows shows "typed by the AI" |
| P1 | Masker: unlabelled ID formats | A pack of 20 ID formats: 0 sent unmasked |
| P2 | Free-plan system prompt without staffing words | Same scores on the free-plan tests rewritten in neutral words |
| P2 | Calendar items' attachments, inline images, zip sheets | Every unread kind appears in `unread` |
| P2 | Simple-question shortcut (3.2) | One call saved on 30% or more of simple questions, with no answer changed |

## 7. What was not changed, and why
- **The free-plan system prompt** keeps its staffing words. About ten tests encode earlier approved fixes in those
  words, and only the free plan's fallback path uses it. Neutralizing it is P2 and needs your approval.
- **Strict sandbox mode and a dollar cap** are deploy changes, and neither was approved.
- **The answer check (ASK_CHECK_REPAIR)** stays off. The cheaper shown-not-rewritten checks were added instead.
