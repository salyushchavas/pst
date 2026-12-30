# Ask: build progress

This is the live log of the build. Every stage adds its entry here before the next stage starts. The
requirements are in `ask-requirements.md` and the plan in `ask-architecture.md`.

## Before the build (2026-12-21)

- **The cause of the 2-person answer (read-only audit).** The agent's room allowed about 5 lookups. The big
  workbook takes 4 read_file parts, and the AI had to re-type every row, with no completeness check.
  Spreadsheet text has a leading-cell bug and skips hidden sheets. In depth re-sends the whole running answer
  every round and sends each attachment once per conversation; its estimate of 24.9M tokens, $5.96 and 1 h 51
  min comes from that.
- **Done earlier, not yet committed:**
  - A table row opens only its own email, in a new tab.
  - The Sources list under answers is removed.
  - The agent's lookup limit on a paid plan is raised from 8 to 16 steps.
- **Baseline test suite:** 11 failing, 5,034 passing and 11 skipped.
  - 8 of the failures encode the old 8-step limit or the old SYSTEM size.
  - 3 are timing tests in tests/test_ask_table.py.

## Stage 1: spreadsheets (done 2026-12-22)

- **First pass:**
  - Built `pstviewer/sheets.py`, the index tables sheet_tabs and sheet_rows (index VERSION 3; v2 indexes are
    still read but rebuilt), a preindex "sheets" stage, `DocPool.sheets`, and `tests/test_sheets.py` with 32
    tests.
  - On the test mailbox: 132 xlsx files give 620 tabs and 9,674 rows (4,160 distinct) in about 4 s.
  - 19 hidden tabs holding 1,062 rows were never visible to the AI before.
  - 20 .xls files were still unreadable.
- **Completion (owner's additional requirements 1, 5 and 7):**
  - New formats: .xls/.xlt through xlrd 2.0.2 (new dependency, BSD). .xlsb with the standard library (pyxlsb was
    rejected: it writes parts to temporary files, has no byte budget, and reads neither date styles nor hidden
    sheets). .ods/.ots/.fods with the standard library, with repeated rows and cells capped. Also .xltx/.xltm.
    - Dates read as dates. A file is read as what its bytes are, whatever its name. Locked, damaged and capped
      files say so in a status.
    - These formats now have text in att_text, and `_is_tracker` checks them too.
  - Several tables in one worksheet are found with a generic method:
    - Tables stacked with blank rows, a new header row, or titled sections between them.
    - Tables side by side with blank columns between them.
    - Two header rows.
    - Titles, notes and "Label: value" blocks are kept as text segments.
    - Totals are flagged "summary" and kept.
    - New index table sheet_tables. sheet_rows gains a segment and a role, so every non-empty row is kept.
    - Index VERSION 4, so existing indexes are rebuilt. A sheet that is one table reads as before.
  - Audit fixes:
    - Rows with empty first cells keep their columns (`doctext.split_row`).
    - Tracker rows name their sheet.
    - Each table uses its own header, and a title is never taken as the header.
    - `_is_tracker` checks the first 10 lines of every sheet.
  - Failing tests:
    - Real regression: the system prompt had grown, so the free plan lost its third lookup. The tracker rule is
      now sent to paid plans only (`askagent.system(size)`).
    - Two step-count tests now take the count from the plan.
    - Environmental: the 3 timing tests also failed at HEAD under outside machine load. They now take the best of
      3 cold runs in CPU time, with the same bounds.
- **Tests:**
  - New: tests/test_sheet_formats.py (31), tests/test_sheet_segments.py (20), and byte-level writers in
    tests/sheet_files.py. The writers were checked against LibreOffice and pyxlsb in a scratch folder.
  - Changed tests carry their reason in the test.
  - Full suite: **5,098 passed, 11 skipped, 0 failed**. After the verifier fixes: **5,107 passed, 11 skipped, 0
    failed**.
- **Measured on the test mailbox (read-only, the index was not rebuilt):**
  - 20 distinct .xls files: all read, 0 failures, 40 tabs (14 empty), 1,087 rows. 14 of these tabs hold more
    than one table.
  - 132 .xlsx files: 801 tables in 586 tabs with rows.
    - 156 tabs hold more than one table.
    - 735 rows sit outside any table, kept as text.
    - 577 total rows are flagged.
    - 106 files are now flagged as trackers (51 before).
  - Reading all 152 files takes 1.3 s of CPU time (largest file 0.11 s).
- **Verifier fixes (S1 to S5):**
  - Fixed S1: two tables stacked with a blank row between them are now split when the second starts with a row
    of new column names. Before, the second header was read as a data row and its rows took the first table's
    labels.
    - The split needs one of two signs: the values under the new row are of other kinds, or the row puts words
      where the table had numbers or dates and numbers or dates follow again.
    - A row of words over more rows of words stays data, because a record read as a header would be lost from
      the table's rows.
    - Spreadsheet text now has an empty line where the sheet has blank rows, so the tracker text splits tables
      at the same places as the index.
  - Fixed S2: a one-column cover sheet (a title over "Label: value" lines) is now text, not a list named by its
    title.
  - Fixed S3: an OpenDocument cell whose text is only in its value attribute is no longer dropped.
  - Fixed S4: the text and the index now read a misnamed file the same way. An .ods named .xlsx used to have no
    text; comma-separated text named .xlsx, .ods or .xlsb used to fail.
  - Fixed S5: a sheet with many blank columns now costs about as much as its cells. Two crafted sheets went
    from 17 s to 3 s and from 13 s to 2 s of CPU time.
  - Nothing was rejected. Tests were added for each fix. One test changed on purpose: the roster text now
    has an empty line for its blank row.
- **Measured after the fixes (read-only, aggregates only):**
  - The verifier's count of likely missed splits went from 29 to 0.
    - 44 tables are new (852 to 896), and 208 rows now carry their own table's header.
    - The 44 new headers have 8 distinct signatures, and none of them appears as a data row anywhere in the
      mailbox.
  - Every non-empty row is still kept, with 12,165 rows before and after.
  - .xls: 61 tables. .xlsx: 835 tables. 184 tabs hold more than one table. 829 rows are kept as text.
  - Reading all 152 files takes 1.2 s of CPU time.
- **Verifier fixes, round 2 (F1 to F4):** all four were confirmed with made-up sheets, and all four were fixed.
  Nothing was rejected.
  - Fixed F1 (blocker): the claim above that every row was kept was wrong for the index. A band cut at a spacer
    column could continue the same table from both sides. The table then got each row twice as two half rows,
    and INSERT OR REPLACE kept only one half.
    - Such blocks are now joined back into one block.
    - A table merges any second part of a row it already holds.
    - sheet_rows is written with plain INSERTs. A repeated key would mark the tab failed/duplicate_rows, never
      overwrite.
  - Fixed F2 (major): a first record with a word where a date or number goes (TBD, Pending, N/A) is no longer
    taken as the header with the real header made a title.
    - The two-header-rows rule now needs group names (fewer cells, or a repeated name).
    - It also needs a lower row with no number over numbers.
  - Fixed F3 (major): OpenDocument repeats now share one budget for the whole file (1,000,000 made cells).
    Before, the caps were per sheet.
    - A crafted 1 KB file of 16 sheets used to add 849 MB to the index in 128 s. It now adds 21 MB in 6 s, and
      every sheet says truncated/repeat.
  - Fixed F4 (minor): the line-up rule compares a block cut from a wider table against that table's header over
    the block's columns.
    - A row is never a new header when it holds a number or date where the column holds those, or when it only
      fills word columns the header already names.
  - Tests: 15 new tests in test_sheet_segments, test_sheets (end to end through preindex) and
    test_sheet_formats. Each fails on the code before the fixes.
  - Full suite: **5,122 passed, 11 skipped, 0 failed**.
- **Measured after round 2 (read-only, aggregates only):**
  - Before: 1 tab had 31 duplicated keys, and 265 of 88,272 non-empty cells would have been dropped. After: 0
    duplicated keys and all 88,272 cells stored.
  - The verifier's suspect count (a header right under an equally wide header-like text row) went from 67 to 0.
  - 58 rows became headers, and all of them are rows of column names only.
  - 66 rows stopped being headers. 50 of these held a number or date (records).
  - .xls: 60 tables. .xlsx: 815 tables. 171 tabs hold more than one table. 750 rows are kept as text.
  - Reading all 152 files takes 0.96 s of CPU time.
  - Seeded fuzz of 5,000 spacer-column sheets: duplicated keys went from 3 to 0, and records taken as headers
    from 458 to 149.
- **Open issues:**
  - A full-width band under two side-by-side tables matches neither of them, so it starts a new table. Its first
    record may then become a header. This was seen only in random fuzz.
  - A band whose two sides fill different rows (less than 75% overlap) under one header row is still split
    side by side.
  - Not split: a new all-text header with no blank row above it, and a form-like row with only one row under
    it before the next blank row. Both stay data rows, so nothing is lost.
  - Tracker text shows two blank rows as one empty line.
  - A one-cell row inside a table (a sub-heading) stays a data row.
  - Totals in .xls are found only by their label or position, not by formula.
  - .numbers files are reported as unsupported.

## Memory requirement added (2026-12-21)

- The owner approved a persistent session memory, kept out of the LLM. See ask-requirements.md section 8 and
  ask-architecture.md "Memory layers".
- Stage 2 built L2, the result sets. The other stores (L3 to L7) and their APIs are stage 2b, done before stage
  4. Collect writes facts per batch in stage 4, and every turn is connected to memory in stage 6.
- An evaluation of external frameworks (Supermemory, Mem0, Zep/Graphiti, Letta, local semantic options) is
  running. Its result will go into docs/memory-frameworks.md.

## Audit finished (2026-12-21)

- **In depth's real cost.** Measured over all 3,106 conversations with no AI, today's In depth sends 14.87M tokens
  in 984 rounds that run one after another. The start card's 24.9M came from sampling 24 conversations.
  - Sending each attachment once per ask, using big rounds and never re-sending the running answer brings it to
    about 9.05M tokens.
  - Stage 6 builds read_all this way, and estimates will use exact indexed sizes instead of a sample.
- **Prices.** Groq's model page now lists $0.33 per 1M input tokens, $0.17 per 1M cached input and $0.71 per 1M
  output. The app's defaults are still $0.15 and $0.60, and stage 6 updates them.
  - Groq caches repeated prompt beginnings automatically (half price), so fixed text goes first in every request.
- **Patterns borrowed from the frameworks reviewed (DocETL, LOTUS, Docling and others), with no new
  dependencies:**
  - Line-numbered extraction, where the AI returns line ranges and code takes the exact text.
  - A quote check for every value.
  - A selective second pass asking "anything missed?".
  - Exact-key de-duplication before any AI matching.
  - Caching by (prompt hash, source hash).

## Memory frameworks evaluated (2026-12-22)

See docs/memory-frameworks.md.
- **Verdict: no external framework is adopted.**
  - Each candidate either sends data out (Supermemory's cloud, Zep, the Mem0 Platform, Memori) or ships closed
    binaries or default telemetry.
  - None has a measured advantage on mailbox retrieval or counting.
  - Their extraction adds paid AI calls on every write.
- **We keep our own SQLite memory and borrow these ideas:**
  - Fact timestamps.
  - Typed fact links (updates, extends, derives); a derived fact is never used as evidence.
  - Facts and notes searchable through FTS5.
  - Forgetting by exact id only.
  - A two-part memory brief.
- **A local semantic search layer is optional.** It ships only if a local measurement shows it finds more than
  keyword search does.

## Stage 5: charts and files (2026-12-22)
- Built in a separate copy, checked twice and fixed twice, then copied into the main checkout. 396 tests pass there.
- New modules:
  - charts.py: chart specs, a fixed colour order, SVG drawing and native Excel/Word charts.
  - formulas.py: same-row Excel formulas. Values are computed the way Excel computes them; a check in LibreOffice found 0 differences in 631 formulas. Errors become #NUM! instead of failing the file.
  - artifacts.py: make_file builds xlsx, csv, pdf and docx with several sheets, totals, highlights and charts.
- The 5,000-row caps on PDF and Word are gone. Very long tables carry on to a second sheet, and the row counts are checked after writing.
- Open: PDF text is cp1252 only (needs an embedded font). Memory for 300k-row sorted or split files is about 240 MB. Stage 6 wires make_file into the agent.

## Stage 2: chat workspace, result sets, dataset views and the SQL tool (2026-12-22)
- **Where results live.** A chat is a chain of asks (each follow-up keeps the ask it was typed after). Its id is
  the first ask's id, now stored in every new ask; older asks find it by walking the chain. Each chat has one
  workspace file, `<session>/chats/<chat id>/workspace.db`. Follow-ups share it, other chats cannot see it, it is
  removed with the session, and it is removed with the chat's last ask. Asks made before this keep working
  without one.
- **New modules:**
  - workspace.py: result sets and the SQL tool.
  - values.py: deterministic parsing of numbers, money, dates, names and regular expressions. SQL uses it now,
    and the Python sandbox will use it in stage 3.
- **Result sets.**
  - Each one is an immutable named table with a catalog row: name, title, columns, row count, who made it and
    from what, created, state, column summaries and a content hash.
  - Every row keeps its sources (email ids, files, spreadsheet rows), and each cell can keep its own sources and
    a flag (ok, missing, by_name, conflict, unverified).
  - Rows are written as they stream and read page by page.
  - The only caps are safety caps of 20,000,000 rows and 2 GB of data per result, so one query cannot fill the
    disk. Reaching either is reported, never silent.
- **Views for SQL.** Emails (with whole bodies and the user's own day), recipients, attachments, full-text search,
  files, sheets, spreadsheet tables, rows and cells (by column name), people, contacts and people found in
  documents. A short generated description tells the AI what is there.
- **The SQL tool.**
  - It runs one SELECT or WITH statement over the dataset and the chat's results. The databases are attached
    read-only before any check is set.
  - An authorizer allows only reads, functions and recursive queries. Writes, ATTACH, PRAGMA, transactions,
    schema changes and extension loading are refused.
  - Each query has a time limit, a small memory budget and helper functions for dates, money, names and patterns.
    The time limit also stops a regular expression that is still searching (see the verifier fixes below).
  - The whole output is saved as a new result. Its `_src` column carries the evidence through joins and grouping.
  - The AI gets a masked preview with per-column counts, ranges and sums.
- **Tests:**
  - 180 new tests: values (88), result sets and chats (40) and SQL (52), plus 1 Manager test.
  - Escape attempts are all refused, with the source files unchanged byte for byte: ATTACH, PRAGMA, writes
    through CTEs, temp tables, several statements, load_extension, file functions, raw pages, huge values and
    unsafe patterns.
  - Recursive bombs and huge cross joins stop at the time limit and save nothing.
  - A 1,000,000-row result is saved whole with bounded memory.
  - Chats are isolated from each other.
  - Full suite at the end of the stage: 5,472 passed, 11 skipped, 0 failed.
- **Measured on the test mailbox (read-only, aggregates only; a fresh version 4 index was built in a scratch
  folder; the machine was very heavily loaded, so CPU times are given):**
  - Emails per month: 33 months and 6,256 emails, in 0.08 s of CPU time.
  - Rows per spreadsheet table: 862 tables with 10,432 records. The median table has 6 rows and the largest
    has 113.
  - Every spreadsheet record joined to the emails that carry it: 13,508 rows from 188 emails, each with both
    references, in 0.23 s of CPU time.
  - 88,272 non-empty cells, the same count stage 1 stored.
  - Saving the whole emails view with bodies takes 1.4 s of CPU time.
  - A 1,000,000-row result costs about 5.5 s of CPU time.
- **Open issues:**
  - The memory stores beyond result sets (facts, notes, calculation log, working memory, turns, recall and the
    memory brief) are a separate step. Their per-chat tables belong in the same workspace file.
  - (Corrected by the verifier fixes below: the regular expression checks did not refuse every exponential
    pattern, and an allowed pattern could run far past the time limit.)
  - A query that reads a body longer than 32 MB fails with a clear message.

## Stage 2 verifier fixes (2026-12-22)
An independent verifier found 10 problems in stage 2. All 10 were confirmed and fixed.
- **Regular expressions can no longer run past the time limit (major).**
  - The checks missed exponential patterns nested under a small bound, such as `(\w+\s?){1,10}`. They now refuse
    any part of variable length, and any choice of alternatives, inside a repeat, whatever its bound.
  - Checks alone cannot bound the time: even `\w+@` is quadratic on long text. Every search now has a hard limit.
    On the main thread, where ask jobs run their tools, a timer signal stops the search. On other threads, the
    search runs in a helper process that is killed at the limit.
  - A query given 1 s used to run for minutes; it now stops at about 1 s, on and off the main thread.
- **No silent loss of evidence (major).**
  - Sources that src_union() cannot keep, past 50,000 in one row, are counted and reported to the AI.
  - Per-cell evidence and flags follow renamed columns (`amount AS "Amount (USD)"`). In a join of two results,
    the second result's cells follow its renamed columns (`amount_2`).
  - Evidence that no output column carries, such as a computed column, is counted with its flags and reported.
- **Smaller fixes.**
  - Names that would hide SQLite's table functions or raw tables (json_each, items, pragma_...) can no longer be
    taken by a result. Before, a result named json_each broke the sheet_cells view for the rest of the chat.
  - The record of how a result was made is always valid JSON, and it keeps the whole query.
  - run_sql returns refusals (too many columns, another write in progress) instead of raising them.
  - Column summaries count distinct values within one memory budget per result. A wide result's memory went
    from 413 MB to 52 MB, and -1 and -2 now count as two values.
  - For chats made before chat ids were stored, deleting the first ask no longer deletes the workspace that its
    follow-ups still use.
  - The schema text tells the AI to prefer JOIN or NOT IN over correlated subqueries.
  - The architecture's stage table now lists the memory stores (L3 to L7) as stage 2b.
- **Tests:** 38 new regression tests (values 11, workspace 15, SQL 12); 218 in the stage's files, all pass.
  Full suite: 5,511 passed, 11 skipped, 0 failed.
- **Measured on the real mailbox (read-only, aggregates only, machine heavily loaded):**
  - The orphan-record check took 317 s as NOT EXISTS. It takes 0.16 s as NOT IN, the form the schema text now
    suggests.
  - A regular expression over every email body takes about 1.0 s with the limit in place, on and off the main
    thread. A slow pattern given 2 s stopped at 2.08 s.
- **Open issues:**
  - Off the main thread, a search over long text costs one round trip to the helper process.
  - Computed columns do not inherit their source column's cell flags. Their evidence is reported as not kept.

## Stage 2 verifier fixes, round 2 (2026-12-22)
A second independent check found 10 problems. All 10 were confirmed in the code and fixed.
- **Memory and time are bounded by bytes, not rows (major).**
  - The email-body helper inflated any blob a query built, with no limit: 200 MB inflated grew memory by 606 MB.
    It now has a random name on each connection, so only the dataset views can call it, and it stops at the 32 MB
    value limit.
  - cell() cached up to 4,096 headers of any size: 40 headers of 5 MB held 784 MB. Only headers up to 8 KB are
    cached now, and only short rows are kept between calls.
  - Rows were fetched and buffered 2,000 at a time whatever their size, and the time limit was checked once per
    batch. Batches now start at one row and grow to about 32 MB of data. The writer flushes by bytes, the time
    limit is checked after every row, and wide rows are hashed without repr().
    - 60 rows of 8 MB with a 2 s limit: from 21 s and 2,400 MB down to 2.0 s and 76 MB.
    - 200 rows of 1,000,000 characters with a 1 s limit: from 4.3 s down to 1.0 s.
  - SQLite's heap is capped at 1 GB for the process, so a single row of many 32 MB values fails with a clear
    message instead of filling memory.
- **Cell evidence follows values, not names (major).** Each cell's evidence now keeps a short fingerprint of the
  value it is for. A query carries it only to an output column that still holds that value. Before, swapped
  names, coalesce() from another table and literals kept evidence that described another value. Evidence a query
  writes by hand is not kept. Everything not kept is counted and reported.
- **Smaller fixes.**
  - The content hash covers the column names.
  - Values past a result's last column are counted and reported.
  - Regular expressions search the whole text, not only its first 2,000,000 characters.
  - Exponential patterns inside atomic groups and possessive repeats are refused.
  - A query waits for another writer only within its own time limit, and says so clearly.
  - A new items view holds every item of any kind: calendar items, tasks, contacts and notes, with start, end,
    location and recurrence.
  - Saved results have storage budgets: 8 GB per chat, 32 GB per upload, and never past the disk's reserve.
  - The stale line above about stage 2 and the memory stores is corrected.
- **Tests:**
  - 25 new regression tests: values 7, workspace 6 and SQL 12.
  - One old test was changed on purpose: the list of views now includes items. The made-up test mailbox gained
    one calendar item.
  - All 243 tests in the stage's files pass, and so do the 47 in test_ask_sessions.py.
  - Full suite: 5,536 passed, 11 skipped, 0 failed (824 s).
- **Measured on the real mailbox (read-only, aggregates only, machine load about 115; CPU times):**
  - The counts are unchanged:
    - 33 months and 6,256 emails, in 0.05 s;
    - 862 tables and 10,432 records, in 0.06 s;
    - 13,508 records joined to their emails, every one with its sources, in 0.20 s.
  - The items view: 4 kinds and 6,259 items, 9 of them with a start time.
  - Saving the whole emails view with bodies takes 1.1 s.
  - 10,000 cells of evidence pass through a rename, with none lost.
  - Peak memory of the whole measurement was 115 MB, down from 202 MB.
  - A 1,000,000-row result still takes 5.5 s.
- **Open issues:**
  - The SQLite heap cap applies to the whole process and can only be lowered. Nothing else in the app comes close
    to it.
  - Evidence does not follow a value that a query changes, even trivially (upper(), CAST). It is reported as not
    kept.
  - Storage budgets compare approximate data sizes with the files on disk.

## Stage 8 started (2026-12-22)
- Runs in a separate copy, alongside round 1 (stage 2 is in progress). The copy starts from a snapshot of the current main code, so the merge applies only stage 8's own changes.
- Plan:
  - Measure which attachments are still unreadable, using counts only.
  - Add small readers for those formats.
  - Add an optional OCR hook, used when tesseract is present.
  - Report what can't be read, by count.
  - Re-measure on a copy of the index.

## Stage 8: formats (2026-12-22)
- Checked twice and fixed twice (14 findings, all fixed with tests), then merged into the main checkout. 498 related tests pass.
- Measured on the real index (counts only). Before this stage:
  - 419 attachment files (979 rows) were skipped silently: pictures, 26 old .doc files, .eml and others.
  - 6 ".txt" files were really pictures and were indexed as garbage text.
- Now every attachment file gets an index row, so 0 are skipped silently.
- New readers:
  - old Word .doc (cfb.py, worddoc.py)
  - .eml and .msg, with their attachments (mailfile.py)
  - zip archives, with bomb and traversal limits
  - ODT and ODP
  - file type detected from the first bytes
- OCR is optional (ocr.py): it runs only if tesseract is installed and is off with PSTV_OCR=0. It is untested with a real tesseract.
- readability.py reports what was not read, by reason. Stage 6 wires it into the agent.
- Still unread (counted): 395 picture files, 190 scanned PDF/docx (both need OCR), and 45 attached Outlook items with no data from pypff. Also emz, mso, .ppt, winmail.dat and 7z/rar.
- Suggested for the Dockerfile, not applied: `apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng`.

## Stage 2 done; stage 2b (memory) started (2026-12-22)
- Stage 2 added the chat workspace, result sets, read-only dataset views and the read-only SQL tool.
  - Two rounds of checks found 20 problems, all fixed. They included runaway regular expressions and helpers with no memory limit.
  - Full suite: 5,536 passed, 0 failed.
- Stage 2b is building the memory stores in a separate copy while stage 3 (the Python sandbox) runs in the main checkout:
  - facts with evidence, kept session-wide
  - notes reused by hash
  - per chat: a calculation log, working memory and the conversation word for word
  - search over all of these with FTS5
  - memory_brief, and forget by exact id

## Stage 3: sandboxed Python engine (2026-12-22)
- Built, with no AI involved:
  - `sandbox.py`: the parent side. `run(code, inputs, limits)` returns a Result. `save_results` stores the run's tables and charts in the chat.
  - `sandboxrun.py`: the child runner.
  - `sandboxos.py`: the OS layer.
- Each run gets a separate Python process in isolated mode:
  - a cleared environment;
  - a fresh folder that holds only its inputs, as JSON lines;
  - the job sent over stdin.
- Layers:
  - Resource limits: wall time, CPU, memory, file size, open files, files, folder size, threads, output size and no core dumps. Memory is watched by the parent because RLIMIT_AS does not work on macOS.
  - Dangerous modules and os functions are removed before the user's code starts.
  - An audit hook, installed before the user's code, blocks network, subprocesses, ctypes and file access outside the folder. Read-only access to the Python installation is allowed. Paths are checked after resolving symlinks.
  - A stand-in sqlite3 module refuses ATTACH, extensions and unsafe PRAGMAs.
  - An OS layer, in force before the child's Python starts (changed by the verifier fixes below):
    - macOS: a Seatbelt profile, applied by starting the child under `sandbox-exec`.
    - Linux: no_new_privs, seccomp-BPF and Landlock, applied by a launcher that then execs the runner.
- Every run records its OS layer, the limits it hit, and every blocked attempt, even when the code catches the error.
- `PSTV_SANDBOX_STRICT=1` refuses to run without an OS layer that isolates files (seccomp alone is not enough).
- Inside the sandbox:
  - `table`/`rows` return rows with `_src`; there are also `columns`, `save_table` (keeps `_src`), `chart`, `db`/`sql` and the values.py parsers.
  - Most of the standard library is available.
- `charts.py` now has its own `escape()`. The one it imported pulled the network stack into the sandbox.
- Tests: 54 new tests, all passing. The full suite: 5,685 passed, 11 skipped, 0 failed (948 s).
  - test_sandbox.py (24): group and sum, median, percentage growth, a regression forecast, 10,000 rows, unicode, workspace round trip, errors and output caps.
  - test_sandbox_escape.py (20): about 55 escape attempts, all blocked and reported.
    - Attempts include a local listener (it received nothing), urllib, /etc/passwd, a mail.db by absolute path, planted symlinks, a fake secret in the environment, subprocess/os.system/posix_spawn, ctypes three ways, _posixsubprocess and writing outside the folder.
    - Also tested: an infinite loop, memory bombs, a fork bomb, a huge print, deep recursion and many threads.
    - On macOS, a further test runs the same attempts against Seatbelt alone, with the hook off.
  - test_sandbox_os.py (10): runs the seccomp program in a small BPF interpreter, and checks the Landlock rules and the Seatbelt profile.
- Measured while the machine's load average was 60 to 110:
  - Startup takes about 0.27 to 0.40 s.
  - A 10,000-row group and sum takes 0.57 s.
  - On a copy of the real index (aggregates only), about 9,800 spreadsheet records from 862 tables took 2.0 s (0.35 s CPU), with a peak of 38 MB.
- Open issues:
  - The Linux layers have not been run on a real kernel; only their builders are tested. The syscall tables are written by hand. Whether Docker and Railway allow seccomp and Landlock is unknown. Check the recorded layer on the first deploy before turning on strict mode.
  - Windows has no OS layer, and its launch and memory watch are untested.
  - On Linux, os.stat can still read metadata outside the folder; on macOS, Seatbelt limits it.
  - Memory can overshoot the limit by up to about 70 MB before the kill.
  - The thread cap counts thread starts, not live threads.
  - Not wired into the agent yet; that is stage 6.

## Stage 3 verifier fixes (2026-12-22)
The verifier found 9 problems (4 major, 5 minor). All 9 are fixed, and so are 3 more holes of the same kind found
while fixing them. Each has a regression test.
- **The OS layer now holds before Python starts, and ctypes is never loaded where the code runs (F2, major).**
  - Before, ctypes in the child left its C types reachable, which allowed raw memory reads and writes with no
    audited call.
  - macOS: the child is started under `sandbox-exec` with the run's profile. The profile now allows listing "/"
    (needed at start) and running the interpreter, and nothing else.
  - Linux: a launcher applies no_new_privs, Landlock and seccomp, then execs the interpreter.
    - Seccomp therefore allows execve.
    - Landlock lets only the interpreter and its loader run, and the library folders are readable.
- **The sqlite stand-in no longer leaks real connections (F1, major).**
  - Reading row_factory gives back the code's own function.
  - iterdump uses the dump function kept at start, so a planted `sqlite3.dump` module is never called.
  - Found while fixing:
    - Every broker name must be exactly a string. A str subclass had reached a real cursor's `.connection`.
    - connect() options must be plain values. The code's objects had run while a connection was being made.
    - Module specs are copied from values read once. A spec that changed its name loaded `_ctypes`.
    - Error formatting no longer runs the code's `__str__` while frames are open.
- **Status comes over a pipe, not a file (F3, major).**
  - The layer is taken only from lines written before the code starts.
  - Each line starts on a fresh line, so partial junk cannot swallow a real line.
  - The last line carries a nonce the code never sees. A run without it is reported as "StatusLost" and not
    trusted.
- **Strict mode needs an OS layer that isolates files (F4).** Seccomp alone is refused, and the AI's text says when
  files are guarded by the Python layer only.
- **Priority calls (F5).** setpriority and the CPU affinity and scheduling calls are removed for the code. On Linux,
  seccomp allows these and prlimit64 only for the process itself.
- **Values (F6).**
  - Rows with number keys keep their values.
  - Big integers and long decimals are kept exactly as text, and each case is counted.
  - Every conversion count is shown to the AI and stored in the result set's note and stats.
- **Per-cell evidence travels (F7).** It reaches the code as `row["_cells"]` and is saved back for cells whose value
  the code did not change. Cells whose value changed are counted.
- **Sources pass through whole (F8).** The workspace caps them and counts what it cuts.
- **Limits (F9).** The thread and file caps now show in limits_hit.
- When the OS layer cannot start Python at all, a run that is not strict is retried once without it and says so.
- **Tests:**
  - 25 new: test_sandbox.py +3, test_sandbox_escape.py +14, test_sandbox_os.py +8. Most new escape tests run with
    the OS layer off, so the Python layer is shown to hold by itself.
  - All 9 verifier probes now fail.
  - Full suite: **5,710 passed, 11 skipped, 0 failed** (984 s, load average about 76).
- **Measured:**
  - Startup is best 0.148 s (was 0.27 s). A 10,000-row run takes 0.72 s.
  - On the real-index copy (aggregates only): 9,839 records from 862 tables, 1.87 s, peak 35 MB, 0 blocked.
- **Open issues:**
  - The Linux launcher, its exec under Landlock, the new seccomp argument rules and Linux start-up have still not
    run on a Linux kernel; only the builders and the exec chain (through the launcher on macOS) are tested. If
    Landlock stops the exec'd Python from starting, a non-strict run falls back to no OS layer, with a note. Check
    res.os_layer and res.notes on the first deploy.
  - At the OS level the code could re-exec the interpreter, after first beating the Python layers. It would get a
    Python with no hook, still under every OS layer.
  - The race between the hook's path check and the open is left to the OS layer.

## Stage 2b: memory (2026-12-22)
- Merged into the main checkout; 320 related tests pass.
- Two rounds of checks found 12 problems, all fixed with tests. The second fix round was not re-checked; the final review covers it.
- New files:
  - memory.py: session-wide facts and entities, with evidence, four timestamps, updates/extends/derives links, contradictions kept, and exact-key dedup. Also notes keyed by prompt hash + source hash.
  - chatmemory.py: per-chat calculation log, full tool results per ask, and verbatim turns.
- Search:
  - recall uses FTS5. User text is always quoted.
  - memory_brief stays within its token budget and every line has an id.
  - fetch and forget work by exact id only.
- Writes:
  - Batches are atomic and idempotent.
  - The ingest queue survives a crash. A writer killed partway through 8,000 facts resumes with exact counts.
- Stage 6 wires it in: the brief in each request, recall/fetch/forget tools, and saving turns, steps, calculations and notes. The masker runs before anything goes to the AI.

## Stage 4 started: collect (2026-12-22)
- Runs in a separate copy, from a snapshot that includes stages 1, 2, 2b, 5 and 8.
- Records go to a workspace result set, and memory facts are written per batch.
- It includes:
  - adaptive search expansion and an audit of rejected sources;
  - an exhaustive fallback when the budget allows;
  - recall reported separately from coverage;
  - identity and value checks (line-numbered spans, a quote check, exact-key merge);
  - estimates from exact sizes, with continue to resume.
- Up to 3 rounds of checks against made-up ground truth, using a deliberately imperfect scripted AI.

## Stages 6 and 7 started in parallel (2026-12-22)
- The owner asked for speed, so the build no longer waits for stages 3 and 4.
- docs/ask-answer-contract.md fixes the answer shape both stages build against:
  - marker lines with blocks;
  - paged /results and /files routes;
  - progress counts;
  - an estimate card with Continue.
- Stage 6 wires python and collect through small adapters. They point at the real modules when stages 3 and 4 merge.
- Stage 7 is tested against a fake backend with Playwright.

## Stage 3 verifier fixes, round 2 (2026-12-22)
The second verifier found 6 problems: 1 blocker, 2 major and 3 minor. All 6 are fixed. Four more holes of the same
kind were found while fixing them and are fixed too. Each fix has a regression test, and each new test fails on the
code from before the fix.
- **The code could get the hook's own frames (B1, blocker).**
  - Frames are not audited once held: their locals and the frames above them can be read freely.
  - Through `gc.garbage` with DEBUG_SAVEALL, the code got the hook's frames. From them it reached the real
    SQLite connections (it switched the authorizer off and read a database outside the folder) and the original
    module creator (`_ctypes`, raw memory writes). It could also silence block reports.
  - Every route to a frame is now shut:
    - DEBUG_SAVEALL is refused, and `gc.garbage` is an empty list.
    - Signal handlers may only be the defaults. A handler is called with whatever frame is running, the hook's
      included (found while fixing).
    - A module that was loaded before the code started cannot be created or set up again. A fresh `posix` brought
      back the removed os functions (found while fixing).
    - The garbage collector is off while the hook reads the code's traceback. The code's finalizers had run in that
      window and reached the runner's main frame and its nonce (found while fixing).
  - The hook's frames now hold nothing worth having. The checking happens in frames that are gone before the
    exception is raised. The one frame an exception carries holds only the event and the exception.
  - Stand-ins the code sees (gc switches, signal.signal, the module runners) reach the originals only through the
    hook.
- **Hiding blocked attempts (M1, major).**
  - Before: the code made the status pipe non-blocking and kept it full, so the hook's reports failed silently.
  - Now: the hook makes the pipe blocking again and retries. The parent never parses long lines. The end line
    carries the hook's own count, and that count is the one reported.
  - A run whose reports did not all arrive is marked not trusted. So is a run where the code replaced the pipe with
    one of its own; the hook writes nothing to such a pipe (found while fixing).
- **Windows (M2, major).** Python is switched off on Windows. `available()` says so, and a run is refused with a
  clear message. The child there would have no status channel and no CPU, file or open-file limits, and none of it
  has been run.
- **Minor fixes:**
  - m1: lines the code writes to the status pipe can no longer crash the parent's reader thread.
  - m2: chmod, utime, chown, truncate and xattr calls made through a descriptor are judged by where the descriptor
    points.
  - m3:
    - Row counts told to the AI are counted by the parent from the saved file.
    - `save_table` refuses an input's name, and column names that are repeated or longer than 200 characters.
    - Input columns named `_src`, `_cells` or `_row` are renamed, and the AI is told. The AI's text now includes
      the run's notes.
- **Tests:**
  - 15 new: test_sandbox_escape.py +11 (42) and test_sandbox.py +4 (31).
  - The 79 earlier sandbox tests still pass, and every verifier probe now fails.
  - Full suite: **5,866 passed, 11 skipped, 0 failed** (873 s).
- **Measured** with the machine's load average at 66 to 79:
  - Startup is best 0.116 s.
  - A 10,000-row group and sum takes 0.41 s.
  - The parent's own row count takes 0.016 s for 10,000 rows and 2.3 s for 200,000 rows.
  - On the real-index copy (aggregates only): 9,839 records from 862 tables in 1.96 s, peak 39 MB, 0 blocked.
- **Open issues:**
  - The Linux layers still have not run on a Linux kernel. Neither has the new descriptor lookup through
    /proc/self/fd; if the lookup fails, the change is blocked.
  - Windows stays off until it has a status channel, a Job Object for its limits, and a machine to test on.
  - The Python layer depends on CPython auditing the ways to a frame. Each new Python version must be checked for
    new routes. The escape tests cover the known ones.

## Stage 3: Python sandbox (2026-12-22)
- Done in the main checkout. The full suite passes: 5,866 passed, 11 skipped, 0 failed.
- New files:
  - sandbox.py: the parent side. run(code, inputs, limits) returns a Result with text, tables carrying provenance, charts, limits hit, blocked attempts and the OS layer in force.
  - sandboxrun.py: the child. It runs a separate interpreter with a cleared environment and a fresh folder, under an audit hook.
  - sandboxos.py: the OS layer. sandbox-exec on macOS; no_new_privs plus seccomp plus Landlock on Linux.
- Two rounds of checks found 15 problems (1 blocker, 5 major), all fixed, plus 7 more of the same kind. The blocker was frame access to the hook. The last round has not been re-checked; it goes into the final security review.
- Open:
  - The Linux layers have never run on a real kernel. Whether Railway allows seccomp/Landlock is unknown; check the recorded os_layer on the first deploy.
  - Windows Python is off (available() False).

## Stage 7: front end (2026-12-22)
- Passed independent verification in the first round, with 3 minor notes. Merged into the main checkout.
- Answer v2 is drawn:
  - The AI's words, with blocks at their marker lines.
  - Tables show every row inline, loaded 500 at a time as they scroll into view, or with "Show all". A 10,000-row table draws only the rows near the view.
  - Row click opens the row's email in a new tab.
  - Cell flags appear as a dotted underline with a tooltip, plus a coverage line under the table.
  - SVG charts have a Table switch. File cards have a Download button. The estimate card has Continue.
  - Progress shows real counts.
- The depth toggle is removed. Old answers draw exactly as before.
- XSS probe: every field rendered as text.
- To settle when stage 6 merges: where `counts` lives (both places are accepted), a short page from /results, and stage 6's own edits to the contract file.

## Stage 6: agent integration (2026-12-22)
- Merged into the main checkout. Two rounds of checks found 5 major problems, all fixed:
  - read_all claimed everything was read when it stopped partway;
  - the shared sent set hid attachments from a second read;
  - downloads left out the v2 blocks;
  - an oversized email went out as one request;
  - backend marker ids were narrower than the contract.
- What is built:
  - The AI's tools: sql, python, collect, read_all, chart, make_file, recall, fetch, forget, unread (askwork.py).
  - python and collect reach their engines through agentadapters.py.
  - read_all is a map-reduce with notes reused by hash (askreadall.py).
  - A SYSTEM_FULL prompt for paid plans; the memory brief goes after the static prefix.
  - Answer v2 with the /results and /files routes. Downloads hold every row of every table.
  - The depth toggle is ignored (PSTV_ASK_DEPTH_CHOICE is off). Estimates past AGENT_AUTO_TOKENS (400,000) wait for Continue.
  - Prices: $0.33 input, $0.17 cached, $0.71 output per 1M tokens; the 8 phantom tokens are removed.
  - Memory L4–L7 is saved.
- New test test_ask_python_real.py: the python tool runs in the real sandbox. Code reading a saved result makes a new table block, and a network attempt is blocked (macos-seatbelt).
- The free plan keeps its original 7 lookups; the work tools need a 16K request.
- Full suite after merging stages 3, 6 and 7 (2026-12-22): 5,911 passed, 11 skipped, 0 failed.

## Stage 4: collect (2026-12-22)
- Merged into the main checkout. Three rounds of checks found 20 problems (1 blocker, 9 major), all fixed with tests. The last fix round was not re-checked; it goes to the final review.
- What it does:
  - Stage 1 table segments are the unit: each data row becomes exactly one record.
  - Email text is numbered line by line, and each value is checked by code against the lines the AI cites. A value not found there is flagged unverified.
  - Records merge only on exact keys. Dates keep their times; numbers are parsed exactly with Decimal; currency, % and rates are part of the key.
  - Contact fill uses exact full names.
  - Search expansion runs until a round adds nothing new.
  - Rejected sources are audited.
  - Everything is read when the budget allows (estimated from exact sizes).
  - "continue" resumes; batches are saved immediately, with memory facts.
  - Coverage and recall are reported separately, and "complete" is never claimed.
- Measured on the real session (no AI, counts only):
  - 875 tables in 152 files and 158 signatures.
  - 9,839 sheet rows give 9,838 records in 23.6 s; validation passes.
  - Reading every email would cost about 24M tokens (each file counted once).
- New test test_ask_collect_real.py: the agent calls the real collect, which finds 172 records in a made-up workbook. All 172 are served exactly across /results pages, and each row opens its email.
- Full suite with every stage merged (2026-12-22): 5,993 passed, 11 skipped, 0 failed (17 min). Final reviews and the offline benchmark are running.

## Final review fixes (2026-12-22)
- Every verified finding of the final reviews (data loss, security, requirements, integration) was fixed with a
  regression test, or set aside with a reason. Tests: test_final_review_fixes.py, test_ask_export_final_fixes.py,
  test_mask_columns.py, test_sandbox_private_hook.py, and updates to the sheet, collect, workspace and export tests.
- Data kept as written:
  - Sheets past a safety cap are counted and said (tab note, collect coverage and a WARNING). The caps can be set
    lower with PSTV_SHEET_MAX_ROWS / PSTV_SHEET_MAX_CELLS_PER_ROW.
  - Number formats are applied (zero-padded ids, %, currency, decimals) and never round. Cell spaces and line breaks
    are kept.
  - Identical rows of one table stay two records, with a note.
  - Downloads: ambiguous slash days stay as written; numbers keep their digits; a signed number is no CSV formula;
    the CSV names the tables it leaves out; the PDF/Word note names Excel only; marked cells (flags, other values,
    notes) are listed under each table and on their own Excel sheet; v2 tables download up to 500,000 rows
    (PSTV_V2_DOWNLOAD_ROWS) instead of 413 past 50,000.
  - Charts read every common way of writing a number and count the values they could not place.
  - read_all counts attachments indexed only in part.
- Security:
  - The sandbox's audit hook runs on private copies of its functions, modules and builtins, so code in the sandbox
    cannot change what the hook reads. SandboxBlocked is built without calling patchable code. The status pipe's
    JSON comes from the runner's own encoder.
  - Limit lines count only before a valid end line, and are marked "not confirmed".
  - A run's whole text is masked again at the end. Table, column and chart names hide long digit runs.
  - The server never falls back to running without the OS layer.
  - ID values are masked by column name in SQL previews and summaries, python output, collect samples and sheet
    text (tabular text and label|value pairs too).
  - SQLite's heap limit is one budget for the process: queries take turns in PSTV_SQL_SLOTS (4) slots of 512 MB.
- Requirements and integration:
  - `sheet_rows` has file_name and row_hash. The new `sheet_records` view holds each row once across files sent
    again. A count over `sheet_rows` with repeated rows gets a WARNING, and the system prompt says to use
    `sheet_records`.
  - read_all states its scope and counts emails of the same conversations that the query left out.
  - The automatic budget is one running total per question.
  - Follow-up markers draw earlier charts and files. Memory keeps each chart's type, title and source, and each
    file's name.
  - v2 answers carry a quiet prose-number check (`checks`).
  - collect: `also`/`notes` reach /results and the chat's tooltips. The block note shows recall and a failed
    check. A failed check keeps the saved set. A Continue no longer shows replaced sets. Progress uses
    emails_done/emails_total. COLLECT_PARALLEL is used. The schema has `continue` and `scope`.
  - python's message about dataset views now says to save them with sql first.
- Full suite after these fixes (2026-12-22): 6,050 passed, 11 skipped, 0 failed (17 min).
- Set aside, with reasons: highlight rules in chat tables (req-F11: a new feature, not in the contract); the PDF's
  cp1252 font (req-F6: the owner must choose a font; the AI already offers docx/xlsx); the first ask on a fresh
  paid deploy (int-F8: sized as free until Groq states its limits once, after which the ledger keeps them; setting
  PSTV_GROQ_TOKENS_PER_MINUTE / PSTV_GROQ_REQUESTS_PER_DAY sizes it as paid from the first ask).

## Offline benchmark and the free plan's request limit (2026-12-22)

- Offline benchmark (no AI; scripted column mapping; a copy of the real index; aggregates only):
  - The reference list has 173 entries (138 distinct names), not 172. All come from workbooks attached to 3 emails.
  - Spreadsheets path: all 173 found, by name and by name and client; start date and rate agree for all 173.
  - It also returns 371 extra records (179 names not in the reference) and 49 with a blank name. 116 reference
    names are split over more than one record. Tightening this is open.
- Problem found: on the free plan every mapping request (8.4k–12.2k input plus 4,000 allowed output) was over the
  8,000-token per-request limit and was refused. collect then mapped by column names only and found 33 of 173,
  and its result did not say anything had failed.
- Fixed:
  - collect takes `request_tokens` (the plan's per-request limit; the job passes min(request size, tokens per
    minute)). Mapping packs fewer table kinds per request, then fewer sample rows, so each request fits.
    Extraction sizes its data and answer room to fit, and shortens the KNOWN hint, never the data. Matching packs
    fewer blocks per request.
  - A table kind too big for any request is not sent. It is mapped by column names and the result says so.
  - The result now WARNs when columns could not be checked with the AI, for failed or too-big requests.
  - The Continue offer shows collect's own price, so one price is shown, not two.
  - Tests: tests/test_collect_request_cap.py (4).
- Re-run with the 6,500-token cap: 26 mapping requests, 0 refused, 173 of 173 found. With emails in scope: 99
  extraction requests, 0 refused.
- Cost of a real run of the placements question on a paid plan: about $0.05–$0.07 for spreadsheets only. Reading
  every email: about 34M tokens, about $14.
- Full suite with the request cap (2026-12-22): 6,054 passed, 11 skipped, 0 failed (16 min).

## The real Groq test (2026-12-22)

- Three runs of one question ("Which candidates were placed with a client? List each one with the client, start
  date and bill rate.") on a copy of the real session. Masking on. A script stopped each run before its cost cap.
  - Total: 29 requests, about 263k input and 3.3k output tokens, $0.089 (approved budget $0.10). No further real
    calls.
  - Run 1 ($0.005): the key had never been used on this machine, so the job sized it as the free plan and gave a
    lookup-only answer. Groq then reported 250,000 tokens a minute, which is a paid key. The answer said no email
    held the details.
  - Run 2 ($0.027): full tools, but the AI only searched and read emails. It did not know about the spreadsheets.
    It gave a one-person answer.
  - Run 3 ($0.056, with the dataset line below): the AI queried the spreadsheet tables. Its first two queries
    guessed column names ('Candidate', 'Bill Rate') and got 0 rows. It then found the real ones and got 349 rows
    from 13 placement workbooks (126 distinct people). It hit the run's cost cap before writing its answer.
- Fixed from what the runs showed:
  - The opening context gives counts of attachments, spreadsheet files, tables and rows (counts only), and says
    that lists usually live in those tables (askagent.head, Mailbox._data_counts).
  - A one-time plan probe (askjob.learn_plan) runs when Groq has not yet reported its limits and the owner set
    none. It is one tiny request, so a paid key gets the full tools on its first question. The ledger keeps the
    limits. Tests: tests/test_ask_plan_probe.py.
  - SQL hint: when cell(cells, header, 'X') names a column no table has, the result says so and lists the closest
    real names and the 30 most common column names (workspace._column_hint). Test in test_workspace_sql.py.
- Open:
  - Per-step input is about 11k tokens, because every step resends the system prompt, functions and views. Groq's
    prefix cache halves the cost of the repeated part.
  - A list over sheet_rows repeats rows sent again in later monthly files. The WARNING fires only for counts and
    sums.
- Full suite with every change of 2026-12-22: 6057 passed, 11 skipped in 907.43s (0:15:07).

## Real tests of the owner's own question (2026-12-22, after the push)

The owner's exact question: "provide data in excel format … only the candidates who are placed" (name, phone,
email, date, vendor, amount). It was run on a copy of the real session with the real AI, masking on, with a cost
stop on each run, and checked row by row against the 173-entry reference (138 people).

| Run | What the AI did | Reference people found | Cost |
|---|---|---|---|
| A | 12 searches for the word "placed", the same call 7 times, said "no data" | 0 | $0.045 |
| B (catalog, loop guard) | went to the tables, then Groq output_parse_failed ended the answer | – | $0.024 |
| C (retry fix, pandas note) | collect + make_file, but collect's mapping said "no" to 157 of 158 layouts | 6 records | $0.058 |
| collect alone (mapping fix) | 43 layouts yes, 1,026 records | 138 of 138 (173 of 173 entries) | $0.055 |
| D | SQL on 2 files, "Productive" only, no phone/email | 120 of 138 | $0.033 |
| E (collect rule) | collect; whole table shown under the reply (1,107 rows) | 138 of 138 (173 of 173 entries) | $0.069 |

The round cost $0.284 in total. With the earlier $0.089 the real-AI total for the day is $0.373.

Fixed from these runs (each with a test):
- Data catalog in every full-tools request: each spreadsheet layout with file_name, sheet, columns and row
  counts, largest first, about 700 tokens (Mailbox.catalog; tests/test_ask_catalog.py).
- Loop guard: a call repeated again gets REPEAT_AGAIN, which turns the AI to another approach.
- Groq output_parse_failed is retried as bad output, like tool_use_failed (test in test_ask_llm.py).
- A missing library in python (pandas) gets an APP NOTE: standard library only, use table()/sql
  (test_ask_python_real.py).
- collect mapping:
  - 12 table kinds per request, not 40. At 40 the model rushed and mapped none.
  - The rules say: decide by what a row is; never reject for a missing field; match columns by meaning in any
    wording.
- SYSTEM_FULL:
  - A list of every record of a kind is collect's job, even when the files are found.
  - A status word keeps every value that may mean it, and the answer says which values there are and how many
    rows each has.

Open:
- Precision: 259 people beyond the reference. Part are real placements from C2C and invoice sheets that the
  hand-made reference does not hold. Part come from bench hotlists, payroll and employee lists.
- One person appears on many rows (monthly copies).
- The answer did not make the Excel file it was asked for. The table's own download is Excel.
- The AI's path still varies between runs (run D against run E).
- Python has the standard library only. The spec says "maths and data libraries"; adding numpy/pandas to the
  sandbox is open.

## Offline fixes from the requirement cross-check (2026-12-22, no AI cost)

docs/ask-requirements-map.md checks 90 requirements from the owner's messages against the code and tests. These
gaps from it are now closed, each with a test:
- One S.No: a saved table whose first column is the AI's own 1, 2, 3 under an S.No heading (SQL
  `row_number() AS "S.No"`) shows only the app's S.No, in the chat, its pages and the files
  (askwork.own_sno_column; tests/test_ask_one_sno.py). A "#" column of other numbers stays as data.
  make_file no longer refuses a source with its own S.No column.
- SYSTEM_FULL now says that the app adds S.No itself, and that a record whose requested fields are blank stays in
  the list.
- The viewer's top bar no longer has the "Temporary: deleted automatically …" hover tip.
- The search box: a minus now leaves out what year:, before:, after:, type: and category: find
  (`-year:2025`), and type:email works as the Help says (test_search7.py).
- Made-up links (problem list #2, marked Critical and Missing in the map): the server lists each web link in an
  answer that no RESULT of its ask holds, nor the question (askagent.links_not_in_results, kept in the answer's
  checks). The chat shows such a link as its words, followed by "(not found in the emails Ask read: check this
  link before you use it)", and never as a link to open. A real link stays a link, and the words stay as the AI
  wrote them (tests/test_ask_made_up_links.py). Still open: the downloaded files still write such a link as a
  link.
- A file the mailbox held only part of (extract's "Only N of M bytes" note) is now told to the AI as
  "incomplete: the mailbox held only part of this file", in read_file, the files list and an email's attachment
  list, with the read-in-part APP NOTE (test_viewer7.py).

## Engineering assessment and offline fixes (2026-12-23, no AI cost; committed as 1d97c75)

The full assessment is in `architecture-assessment.md`. What changed, all without a paid run:

- **Events.** A record keeps its events apart (`event_on`; without it, a value from an older event that disagrees
  is marked). Every event is saved one row each, and the AI is told by an APP NOTE to filter that set when
  conditions span two fields.
- **Identity.** One name with two emails or phones stays two records, now also when records are joined by
  `match_on` on the person's name. One name written two ways with the same email or phone is joined. Anagrams and
  company containment no longer join. "First Name" / "Last Name" columns join.
- **Units.** `per()` in SQL and Python. "$85 hourly" and "4,000 monthly" are read as numbers.
- **Prompts.** The MAP and FACT prompts use examples from many businesses, with no benchmark wording. Payments are
  never proof by code.
- **Coverage said:**
  - words found only inside attachments;
  - searches over 500 characters refused with a reason (no longer cut);
  - an answer forced by the step limit;
  - spreadsheets that could not be read, named.
- **Checks shown.** Numbers in an answer that no result holds are shown under it. Earlier answers' own words are no
  longer evidence. A later question is told which numbers of an earlier answer were unconfirmed. Memory facts below
  0.5 confidence show NOT CONFIRMED.
- **Injection.** The data fence and "APP NOTE" can no longer be imitated in any case, in full-width letters, with
  escapes or with invisible characters.
- **Bugs found and fixed:**
  - the app's notes on one step were cut at 400 characters, so later notes were lost;
  - "No record of this kind was found" was printed when records existed;
  - the heading-less row was never read;
  - "First Name" / "Last Name" never matched;
  - first-pass MAP decisions were lost on a stop;
  - the request-size check counted the schema without spaces.
- **Follow-ups.** Collect is told the chat's earlier questions.
- **Offline eval.** `evals/offline_eval.py` covers 7 made-up worlds and 19 questions: 18 of 18 comparable cases
  right, against 12 for the last commit.
- **Benchmark replay.** Run 6 (frozen key and matcher) is unchanged: F1 90.9%, 0 field changes.
- **Field check of run 6:**
  - Date is a start date in 152 of 184;
  - Amount is a rate in only 58 of 175, because the field was named "Amount" (the collect tool now asks for
    precise field names);
  - 164 amounts write no period.

## The paid test round (2026-12-23, $0.753 of the approved $1)

Real AI runs over the made-up worlds and the benchmark mailbox. Results and costs are in
`docs/architecture-assessment.md` section 5.1.

- **Fact step.** A condition on one particular value (a date, an amount, a named person) is no longer the fact,
  and a fact holding a number is dropped in code. The happening keeps the kind of party it is with ("placed with
  a client"). Pack A went from 10 to 15-17 of 19.
- **sql refuses two traps:** `iso_year() = '2024'` (no row ever matches) and `src_union()` with no GROUP BY (one
  row). Each refusal gives a one-line way to write the query.
- **sql notes as APP NOTEs:**
  - a record in two files with other values (named files, the record's key column, collect suggested);
  - amounts per different periods or currencies;
  - every value of a filtered status column;
  - the files and sheets there are, when a file or sheet filter keeps no row;
  - spreadsheets not read, named.
- **unread** names the files it could not read.
- **Answers.**
  - A table marker inside a sentence is put on its own line. Before, the chat showed "[[table:x]]" as text in
    about 1 answer of 5.
  - Narrow no-break spaces and non-breaking hyphens are shown as plain ones.
- **Pack B (whole asks):** 17 of 31 turns right before the fixes and 23 of 31 after, checked by hand.
- **Pack C (benchmark with "Start date" / "Bill rate"):**
  - the rate comes from a rate column in 78% of filled cells, against 33% for "Amount";
  - recall was the same as run 6 (86.5%);
  - precision fell to 74.8%, because the AI's table decisions change from run to run (37 of 158 tables flipped
    across 3 runs).
- Proposed: ask MAP twice and set aside the tables it reads two ways.


## Matching files, MAP in parallel, multi-pass test (2026-12-23, $0.161 more of the same $1)

- **Every matching file.** After a file is read, the other files the last search found and not yet read are named
  in the result (newer or older), with an APP NOTE to read them before answering from one alone. Paid check: "two
  people of one name" went from 0 of 2 to 2 of 2 ($0.044).
- **MAP in parallel.** Table-decision requests go out up to 4 at once when the AI call is thread-safe (paid plan),
  read in order, so the decisions are the same. The same 4 requests: 66.9 s one by one, 35.7 s together.
- **Multi-pass retrieval tested, voting not built.** Results are in `docs/architecture-assessment.md` 5.2 ($0.117):
  - identical requests agree on 33 of 48 fragile tables;
  - order, batch-mates and position show no effect beyond that noise;
  - two reads plus a third for disagreements gave no gain (81.8% against 82.6% for one read).
- Round total $0.914 of the approved $1.

## Table checks and words-first follow-ups (2026-12-23, no AI cost)

Found by the owner on the live site: an "invoices paid" list whose third amount was the invoice's number (2207,
not $900), whose `email_id` column showed the app's email numbers (read as a broken address), which left out a
second person's invoice reminders, and a follow-up ("so he didn't reply?") answered with the same table again.
- **Checks of every saved table** (`tablecheck.py`, no AI): a column of the rows' own email numbers is left out of
  the chat and its files; a money cell whose email writes the number only as a reference number is told to the AI
  (with the amounts that email does write) and noted under the table if shown unfixed; other emails that read
  like the table's emails and are not in it are named to the AI.
- **Words first.** The AI answers in words and draws a table only for a list; a follow-up is not drawn with a table
  an earlier answer drew unless the user asks for a table, list or file.
- Replayed on the owner's mailbox with a scripted AI: all three checks fire on the exact table; the follow-up gets
  words. Real-AI behaviour not measured (no paid run).
- Noticed, not changed: the `emails` view's `body` is the plain text Outlook keeps, where an HTML table is
  flattened column by column (headings first, then the values), so "the number after the table" is easy to take
  wrongly. The money check reads the email as the chat shows it ("Header: value" rows).
- **Real check ($0.027 for the two questions):** the follow-up ("so he didn't reply?") was answered in words, rightly
  (he replied, with the reason). The first question failed another way: the AI searched the word "paid", which no
  email holds (they write "payment", "balance", "pending"), found nothing and said so. Fixed offline: a search or
  read_all of several words that finds nothing now tells the AI how many emails each word finds alone ("paid 0,
  amount 4, invoice 13"), and a single word that finds nothing is told the emails may write it other ways. A
  further $0.0415 was spent by mistake (a test script imported another pack, which ran at import).

## Preparing starts when the file is read (2026-12-23, no AI cost)

- The index was started only when Ask was first opened. It now starts as soon as the file is read, while the person
  looks at the mailbox (`PSTV_PREINDEX_EARLY`, on; not with an Ask access code). The work takes as long as before;
  it is the wait after opening Ask that shrinks.
- A mailbox with a question waiting is prepared before the others.
- Not overlapped: reading needs the whole file, so it still starts after the upload.

## A list that lost its condition (2026-12-23, about $0.13 of AI)

Found by the owner on the live site: "list the people who are placed" gave 1,281 rows from 613 of 875 tables: every
person of every spreadsheet, 567 rows with only a date, a number or an address, a form's labels as people, and a
$10.30 offer to read all emails.
- **Cause 1: no condition.** collect asks the AI once what must have happened to each record; an empty (or failed)
  answer meant "none", and every table that lists people was taken. The live run's log cannot be seen, but a replay of
  saved table answers with no condition gives nearly the same numbers (621 tables, 7,261 rows; live 613 and 7,511).
  Now an empty answer is asked again another way when the words hold a condition; when neither request can be
  answered, the words themselves are the condition; a list made with none says so. Emails are read with it too.
- **Cause 2: the name rules were off.** They ran only when the AI said which field is the person's name. A field headed
  "Name" beside an email or phone is now taken as one.
- Rows that name nobody (blank name and only dates or numbers, or a column heading in its place) are counted in words,
  in no list. A list offers to read the rest only up to `PSTV_ASK_OFFER_USD` ($1). The AI is told not to write the
  app's own set names.
- **Office terms** (`PSTV_ASK_TERMS`): the owner writes once what the office's words mean (client, vendor, whose a
  personal address is); every question, table and email request gets them. The program itself knows no business.
- **Real check of the owner's exact question** ($0.111, one run, with office terms, collect limited to 265,000 tokens;
  the site's limit is 400,000): the condition held (317 of 875 tables) and no $10 offer was made, but the list was not
  right yet: 438 rows for 174 people, and "107 amounts may be the wrong number", which was untrue.
- **Fixed after it, checked by replaying that run's saved table answers (no AI):**
  - one row per person: the AI had said "one per Email" and named no contact fields, and most rows have no email. The
    name field is now found by its heading, so the list is one per Name: 159 rows for 159 people.
  - an amount read from a spreadsheet's own cell is no longer doubted (its column heading says what it is).
  - a newer sheet's total replaced an hourly rate. When two numbers under different headings are ten times
    apart or more, the heading most of the list uses is shown and the cell says what the other source writes: 27
    amounts changed. 17 amounts of 1,000 or more remain: no usual rate was found for those people.
- **A sentence in the office terms finds the payroll people** ($0.009, the 13 refused layouts asked again): with "A
  payroll row that names a vendor or a client counts as placed", 162 of the 169 people of a list checked by hand are
  found (136 without it). The list has 230 rows: 171 on the checked list, 30 on its "needs a look" part, 29 on
  neither, not checked one by one. Emails were not read in these replays.
- Tried and removed: giving the terms to the step that reads the condition. It took no rule from them and made "list
  all vendors" a condition.

## What counts as proof (2026-12-23, about $0.18 of AI)

The owner's whole question was run again with the real AI on a clean copy, at the site's own limit ($0.135, 141 s): 200
rows, no blank names, nobody twice. Checked row by row against the attachments, about 26 rows were wrong and 174 more sat
under "needs a look". Each cause was fixed in code, by a rule that knows no business:
- **The office's rules now act as rules.** Sentences of `PSTV_ASK_TERMS` such as "X counts as placed", "Placed means ..." and
  "... never placed" are read in code and sent to the table step as the user's own rules, only for a list about that
  same fact. Before, the AI saw them as background and often answered "no column shows it".
- **The party a rule asks for is looked for in every row**, not only in the headings: 34 people of payroll sheets whose
  vendor cell is blank go to "needs a look", with that reason.
- **Money is no proof** of a fact that is not about money: name-and-incentive sheets listed the people who made the sales.
  The condition step now also says whether the fact is about money. A tally per person ("Placements: 4") is no proof either.
- **A bare Yes under no heading is no proof.** On a sheet with no heading row it answered "would relocate".
- **"Rejected", "Waiting", "next round"** in many rows of one column: those rows are left out, and the other rows of a sheet
  used only by a rule go to "needs a look" (interview sheets).
- **An empty reply is asked again.** One request answered "cannot tell" for all 12 of its tables; that outvoted the
  copies of the same payroll the AI did read. It has no vote now.
- Sheets with no name column are not used for a list of people. Shared mailboxes (payroll@, hr@) are marked.
- **Result, replaying the saved real answers ($0.049 for the 36 layouts that were wrong or unsure):** 204 rows. All 150
  people the attachments show as placed are there. The checked list used before had 169: 17 of them only have interview
  rows and 2 are marked not productive with no start date, so that list was wrong, not the app. No recruiter, bench, interview-only or name-only row is left in it; 54 rows
  are under "needs a look" (one person was in both lists, under another spelling of the name: fixed). About 47 rows are not on the checked list and were not proved right or wrong one by one.
- Tried and removed: a line telling the AI that interviews meet no rule. It changed nothing; the code rule does it.
- The whole question was then run again: see the next section.

## The same question again, and what it cost (2026-12-23)

Run on a clean copy with the code pushed above, with the office's terms set. **The test's own cost stop ended it before
the AI wrote its answer**; the list itself was saved: 242 rows, 54 under "needs a look". Checked row by row:
- **A rule the AI only said was met.** Four sheet kinds with names, amounts and a month but no vendor were used, because the
  AI said they meet the rule "a payroll row that names a vendor". Now a rule counts only when a column shows what the
  rule's own words ask for (`rule_shown`); else the rows go to "needs a look" and say so.
- **A mapping answer had too little room.** 12 sheet kinds need 4,000 to 4,600 tokens and more; 4,640 were allowed. 6 of the
  first 13 requests were cut off, paid for and asked again. The room now grows with the number of sheet kinds. Groq
  reports a JSON answer that ran out of room as an error 400; it is now read as cut off, so the same request is not sent twice.
- **A name of "0"** (a spreadsheet link to an empty cell) was listed as a person. It is a blank now, for a party too.
- **A newer "N/A" or "-" hid an older real value.** The newest value that says something is shown; the cell notes the "N/A".
- **One person listed twice.** When the call did not say which field is a person's name, names were joined as if they were
  companies'. The sheets' own column kinds now tell. Two spellings that also share two facts nobody else has (the same
  vendor and start date) are one person; other look-alike names are listed as pairs, not joined. One letter changed in a word
  that sorts elsewhere ("Cristin" / "Kristin" beside "Krol") is found now.
- **Another person's email.** An "Email ID" column held the account holder's address. An address written like one person's
  name is not shown for another; one given for several people and like nobody's name is kept and marked. A resume's `info@`
  is no longer filled in as a person's address.
- **One status read both ways** ("Non-Productive": yes in one sheet kind, no in six, not looked at in two). The odd ones go to
  "needs a look" with the value named, and the note lists which status values were left out, so the user can say otherwise.
- **Totals in a list of rates.** The number shown was chosen by which heading is more common, so "Amount" beat "Billing
  Rate" by one record. Now it is chosen by the list's usual size of number; a "0" is no rate; and when the AI took an
  invoice's total, the rate in the same row is used. What nothing better replaces is marked and counted (10 rows, were 84).
- **"Paid to" is not a vendor** when it names one of the people of the same list: it says who got the money. Those 19 people
  go to "needs a look". A row there still gives a confirmed person what it says of the same job.
- **Result, the saved list built again (no AI):** 164 rows (was 242), 111 under "needs a look", each with its reason. Of
  the 150 people on the checked list, 146 are in it and 4 are under "needs a look" because their status is
  "Non-Productive". No recruiter, bench or interview-only row, no "0". 16 rows are not on the checked list: 12 name a
  vendor (one is probably another spelling), 4 have only a name, an amount and "Active". Of 136 amounts compared
  with the checked list, 115 are equal; most of the others are another rate of the same person.
  Four sheet kinds were decided from assumed AI evidence (its own words were not kept), so this still needs a real run.
- **Costs told before were too low.** The test meter left out requests that failed. This run: $0.155 told, $0.179 known, and
  12 more failed requests whose tokens Groq does not report (at most about $0.06). The run before: $0.135 told, $0.149
  known, at most about $0.03 more. The meter counts failed requests now, at their most when the service gives no number.
- A full run with these fixes, to its written answer: the next section.

## The whole question to its written answer (2026-12-24)

Run on a clean copy with the code above, live AI: 115 seconds, 35 requests answered and 4 failed, **$0.129 known and at most
$0.161** (the failed ones counted at their most). About 290,000 tokens, under the 400,000 a question may read by itself, so the
site would not stop to ask. The AI wrote its answer: the list, what needs a look and why, the look-alike names, the blanks, and
one question. 175 rows, 116 under "needs a look". 149 of the 150 checked people were in it, no recruiter. What was wrong:
- **The amount depended on luck.** For the same sheet the AI took "Billing Rate" in one run and "Amount" (hours times rate) in
  the next. The office's terms say "Amount means the bill rate": a field the terms explain by a column's name is now read from
  the column of that name in every sheet that has one (`said_fields`, `_by_the_terms`).
- **The margin written as the rate.** A newer sheet writes one number under both "PO rate" and "Margin" for people whose real
  rate is in an older sheet. Where the two columns normally differ and another row of the same person and company has a number
  three times apart, that one is shown and the cell says so (`_written_twice`). Numbers far below the rest that nothing
  corrects are shown as written, marked and counted.
- **Two "Non-Productive" people listed.** Only two sheet kinds had read it as "no", and the word is written four ways. The
  ways are one word now, and two sheets are enough when none says otherwise (`status_key`).
- **One's own company shown as the vendor (5 people).** A newer sheet's "Company name" hid the "Vendor" of the others. A
  column headed as the field is comes first; rows with nothing else are counted and said (`_named_column_first`).
- **"Not in this mailbox" was untrue for some emails.** Only the longest spelling of a name was looked for ("... 1" in one
  sheet), and an address that fits two people was dropped even when it is plainly one's. Both fixed in `contacts.py`; an
  address given for several people gives way to the person's own; the note now says what was looked for.
- **Result, this run's list built again (no AI):** 169 rows, 123 under "needs a look". Of the 150 checked people, 145 are in
  it, 4 are under "needs a look" ("Non-Productive") and 1 is left out because the only sheet that places them says
  "Un-Productive" (the checked list was wrong there). Compared with the checked list: amounts 134 of 142 equal (114 of 146
  before), the other 8 are another job's or blank on the checked list; vendors differ for 4, all people with two jobs.
- **The checked list was short, too.** 24 rows are not on it: 20 are placed people it had missed (vendor and start date, or
  "Productive" with a vendor), 4 have only a company, one flat sum and "Active" in a transfer sheet and are not proved.
- **Left as it is:** a person with two jobs has one row (the newest sheet's); the other job is in the cell's history and in the
  events set.
- **Not done:** a live run with these last fixes.

## Missing emails and people written in emails only (2026-12-24, no AI cost)

The list above was checked again, person by person, against an independent search of the mailbox. What was wrong:

- **About 20 emails were left blank though the mailbox has them.** They stand in lines such as "Name: … / Marketing Email id: …",
  in quoted "From: … [mailto:…]" lines, in work orders, at the top of a resume, under another spelling, or in sheets whose
  columns have no headings. `contacts.py` reads all of these now, each with its own proof rule.
- **Two addresses were another person's** (a mass email's receiver and a recruiter). An address that only looks like a name
  must now hold every word of it, or stand beside it.
- **Two placed people were missing.** They are only in confirmation emails, and the list was read from spreadsheets only.
  Emails written as a form of the list's own fields are now found by code and read (`mailforms.py`): 27 forms, 46,000
  characters, under one cent.
- **Five people were listed twice** under two spellings with one same email address. They are one row now (`same_address`).
- **Result, the same saved AI choices built again (no AI):** 166 rows, 123 under "needs a look". All 150 checked people are
  accounted for: 146 in the list, 4 under "needs a look" ("Non-Productive"). Blank emails: 56 (were 83).
- **Correction:** very low amounts (3 to 15) are real: on-demand and referral deals written as "$5/Hr". They are not mistakes.
- **Not proved:** 3 people have only a company and one flat sum in a transfer sheet; 10 have a vendor but no amount and no date.
- **Speed:** 6,000 people with 36,000 rows take 3.7 seconds of processor time (1.5 before the new spelling rules).
- **Rows that mixed two jobs, or showed the job before (10 rows).** The newest file is not always about the newest job: an invoice
  sheet of September still lists the contract that ended in May. And when the newest number was a bonus, the rate that
  replaced it could be the other company's. A row now shows one job whole, the one that started last and is still written of
  (`_whole_events`); 41 people have more than one company, and their cells and the events set say the others.
- **Wrong start dates (9 rows).** Sheets write one day two ways (2026-01-12 and 2026-12-01), and the newest is often the wrong one: a
  job that a sheet of March lists does not start in December. `_right_day` takes the one that fits the other rows. Two of
  them could be checked against a payroll or paperwork email; both agree.
- The rule needs five different companies in a list, so a very small list keeps the newest source's values.

## The same list whichever way the AI reads the sheets, for less money (2026-12-24)

One approved live run of the whole question with the changes above: 126 seconds, 38 requests, **$0.163 at most** ($0.140 told by
the service). All 150 checked people were found. But the AI read 70 of the 158 kinds of sheet differently from the run of the
day before, and the list differed with it: a pay rate for the bill rate, a rate column passed over, payroll@ as a person's
email, "Non-Productive" counted in one run and not in the other. The closing text was 13 technical points.

What changed (no AI cost; both live runs rebuilt from their saved answers):

- **Copies of a sheet vote once each.** The biggest copy's "no" used to outvote four copies' "yes". A table taken in on the second look
  brings its copies with it.
- **One heading, one field; one status word, one meaning**, in every table of the list (`_one_heading`, `_one_meaning`).
- **One person under more spellings:** "55" and "$55/hr" are one rate, and two names with the same first and last word are one
  person when company, rate and start date all agree.
- **A word the user is asked about drops nobody.** "Inactive" was asked about in one sheet and dropped in silence in others: 5 people
  were in no list at all. Their rows are all under "needs a look" now. A plain "Rejected" or "went for next round" is still left out.
- A row under "needs a look" says when it may be someone already in the list under another spelling.
- **A company's shared mailbox is never shown as a person's email.** Every blank cell says why it is blank.
- **The reply is told seven short lines at most**; the other notes are kept for questions.
- **Result:** the two runs now give the same 165 people, and 5 of their 660 cells differ (before: 8 people and 21 cells). No company mailbox is left as an email. 146 of the 150 checked people are in the list, 4 are under "needs a look" in both
  runs ("Non-Productive": the office has to say whether it counts).
- **Less AI.** Reading sheet columns is most of the cost ($0.121 of $0.140). The second look now asks about 46 tables, not 103 (nothing
  that it had brought into the main list is lost), which should save about $0.02 a question. The same question asked again
  reuses its answers. These savings are calculated from the run's own figures, not yet measured live.

## "Do you want this?" (2026-12-24, no AI cost)

The owner: "user asks question, you reply like do you want this, the good prompt you create; if there is any mistake he will clarify; if he
replied positive, send it, or check the requirement again". Others do the same: [ChatGPT deep research](https://help.openai.com/en/articles/10500283-deep-research-in-chatgpt)
asks and shows its plan before the long part starts, and [work on ambiguous questions](https://arxiv.org/pdf/2412.17867) found answers clearly better after one
clarification (34.5% to 49.0% there).

- **A first version was a card** with options, tick boxes, a list of ready requests and saved requests. The owner rejected it the same day ("wtf the
  tables and check boxes", "i want like gpt styles"). All of it was removed. What is left is chat text and typed answers.
- **Then it asked every time**, and the owner: "u should not ask every time, only when the ai cant understand the input". Now only a list the AI cannot
  tell is asked about, once; a clear request is read at once, and rows with something missing are kept without asking.
- **Built** (`askbrief.py`; how-it-works.md 7.2b): the request said back when it is unclear, the reply read by the AI, and what is said about a finished
  list applied by code with no new reading.
- **Cost.** Writing the prompt is the request that decided the list before, so it is no extra one (about $0.002). Reading a "yes" is about $0.0002. The other
  $0.13 to $0.14 is spent at once for a clear request, and only after the answer for an unclear one.
- **Checked on the real mailbox data, free:** the reply says "Amount means bill rate. Date means project start date." and about 2 minutes (the two live
  runs took 114 s and 124 s). Leaving out blank emails gives 109 rows, counting "Non-Productive" and "Inactive" too gives 174, each in under a quarter of a
  second. Both live runs rebuilt give the same list as before, cell for cell.
- **Not yet seen live:** how well the real AI writes the prompt, and how often it finds a request unclear. The tests use a scripted AI.

## Finding the right email, and remembering what the user says (2026-12-24, no AI cost)

The owner: "see what are existing things, like api chat bots where they are having accurate answers; see what we are lacking". What the
others have that we did not:

- **Search that forgives wording.** [Lost in the Request](https://arxiv.org/pdf/2610.02627) shows that plain keyword search loses the right
  email when a question is worded another way, and that the AI then often answers confidently from the wrong one.
  [Anthropic](https://www.anthropic.com/engineering/contextual-retrieval) and [Microsoft](https://learn.microsoft.com/en-us/microsoftsearch/semantic-index-for-copilot)
  add related words and word forms to keyword search.
- **Rules a person has confirmed**, kept for the next question
  ([Snowflake](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst/verified-query-repository),
  [Databricks](https://docs.databricks.com/aws/en/genie/best-practices)).
- Not built: a second AI that checks the first ([+0.09 points](https://arxiv.org/html/2605.15467v1) in a published test, for twice the cost).

**Measured** on 300 questions of a public email test (EnronQA, 6 inboxes, 7,737 emails), the first search only, with searches written
without seeing the emails:

| | Before | Now |
|---|---|---|
| The right email is among those shown | 73% | 97% |
| It is in the first five | 66% | 89% |
| The search shows nothing at all | 24% | 0% with something near |

These are searches, not answers: in real use the AI may search again. How much better its answers get has not been measured with the real AI.

- **Built:** the closest emails and plurals (how-it-works.md 7.2c), remembered rules (7.2d).
- **Plurals had under-counted** on the real mailbox: "resumes" found 16 emails and "resume" 1,049; now 1,048 and 1,049.
- **Speed.** Long HTML emails are read about twice as fast (68 s to 30 s of processor time for all of them), with the same text for every email.
- **Not yet seen live:** how the real AI uses the closest emails, and when it chooses to remember something.

## Whole answers, checked against the truth (2026-12-24, $0.99 of AI)

The owner: "u r showing fake answers like every time u shown 90 percent 100 percent correct, while i started using full of bugs, improper
answers; people use multiple inputs with different words, similar meanings too, test like that way". They were right: the 97% above is the
first search alone. Since then **only whole answers by the real AI count as accuracy.**

**How it is tested now.** 15 everyday needs on a real mailbox, each asked in full sentences and in short words with typing mistakes. Two
checkers worked out the true answers by hand, apart from each other, and agree on all 15. An answer is right only when every fact asked for is right.

| | Before | After |
|---|---|---|
| Short wording, the 11 needs finished in both runs | 5 right | 9 right |
| Short wording, all 14 finished after | not asked | 10 right |
| Both wordings, before the changes | 11 of 24 | **not measured yet** |
| Public email test (Enron) | 13 of 19 | **not measured yet** |

It is one run on one mailbox, so a few answers can go the other way next time. The four wrong ones and one unfinished:

- A bill rate: two sheets give two rates, and the AI took the newest. Rows that do not agree are now pointed out. Asked again: right.
- The hours of a month: a timesheet printed in two halves, sent ten times. Asked again after a first fix: still wrong. After a second
  fix the test money was used up. **Open.**
- Whether a payment came: 128 emails of one thread. The deciding email is now among those shown. **Not asked again.**
- Everyone followed up with: the AI listed the vendors' contacts, not the people. **Open.**
- Two payroll files compared: unfinished, because SQL did not know the files' numbers. Fixed. **Not asked again.**

**Found on the way:** 37 people had a wrong start date, because Excel had swapped day and month (how-it-works.md 7.2f).

**Size.** 73,772 public emails in one mailbox: opened in 61 s, prepared for questions in 12.5 minutes (2.7 minutes of processor time, on a very
busy computer), at most 494 MB of memory. A lookup takes 0.05 to 2.2 s. A spreadsheet row is found among 600,000 rows in 0.3 s.

**What others reach.** [Vals Finance Agent](https://www.vals.ai/benchmarks/finance_agent): about 70% for the best.
[Anthropic's own data questions](https://claude.com/blog/how-anthropic-enables-self-service-data-analytics-with-claude): about 95%, after people wrote down
what each term means. Nobody reports 100%.

## All 30 questions again, and what others do that we did not (2026-12-24, $0.491 of AI)

**The result, whole answers by the real AI: 24 of 30 finished, 17 right (71%).** The money cap stopped the other six. On the same 20
questions finished in both runs: **11 right before, 13 now.** A small gain. Full sentences 7 of 12, short wording 10 of 12; seven needs are
right in both wordings (4 of 13 before). These are questions the fixes were made for, on one mailbox: new questions may do worse.

| Wrong | Why | What was built |
|---|---|---|
| The latest invoice (both wordings) | a reminder of an older invoice was the newest email | an attachment that first came earlier says so |
| Reminders counted (both) | replies counted in | `count` says how many are replies |
| Who takes a fee off a payment | read off a list line, the email never opened | the program opens what an answer cites |
| A bill rate | two values given, none chosen | the row with the asked columns filled comes first |
| The hours of a month | half of a table printed in two parts | the totals of the parts are added up |

These fixes were asked of the real AI in the next round (below).

**Compared with about 30 products and teams** (email assistants, company search, legal search, "ask your data" tools, document readers) and the
model's own documents. What we already had: keyword search with an AI that searches in steps (it beats vector search in the tests that
compared both), exact counts by code, a quote for each value, office terms written down. What we lacked:

| Missing here | Who does it, and what it gave | Now |
|---|---|---|
| The AI's own thinking kept between steps | [OpenAI's guide for this model](https://developers.openai.com/cookbook/articles/gpt-oss/handle-raw-cot): "crucial". How much it gives is open: on other models [Cursor](https://cursor.com/blog/codex-model-harness) lost 30% without it, OpenAI 3% | built, on |
| One file read whole in SQL | our own check: 80 of 152 files lost rows | built, 152 of 152 right |
| Worked queries for the AI | [LinkedIn](https://arxiv.org/html/2507.14372v1): 48% good answers with them, 24% without | built |
| The same words in other forms, in lists | our own check: 12 of 35 people | built, 32 of 35 |
| A second reader | [Anthropic](https://claude.com/blog/how-anthropic-enables-self-service-data-analytics-with-claude): +6% | built, measured, taken out again: it saw none of 6 wrong answers (below) |
| A pause when the service's allowance ends in a big read | our own check: 2 of 2 such reads failed with a wrong message | built |
| High thinking effort | [this model, one test](https://arxiv.org/html/2508.10925): 62.0 at medium, 67.8 at high | a setting; not measured here |
| Facts of every email taken out when a mailbox is loaded | [one study](https://arxiv.org/html/2511.08505v1): 0.90 against 0.33 with fields designed by hand, but worse than plain search on another set with guessed ones | not built: it costs money for every mailbox |
| Saved right answers used again | [Databricks](https://www.databricks.com/blog/genie-one-accuracy-why-curated-agents-need-governed-context) | not built |

**Still weak:** "everyone we ..." from emails, one long payment thread, and different answers to different wordings.

## Asked again, with new questions too (2026-12-24, $0.986 of AI)

**Whole answers by the real AI, checked against the truth by hand:**

| | Asked | Right |
|---|---|---|
| The same 24 wordings as the round before | 24 | **19** (17 before) |
| 10 questions never asked before, truth written down first | 10 | **8** |
| The wrong and unfinished ones asked once more, after more fixes | 11 | 2 (5 wrong, 4 cut off by the money cap) |

The last line is the one to learn from. **A question can be right in one run and wrong in the next.** The first line was run
without the office's terms that the live site has (a mistake of the test); the other two had them.

**Why the last ones were wrong.** Read step by step, the right value was mostly already in front of the AI:

| Wrong | What the app had shown | What the AI did |
|---|---|---|
| Reminders and new requests counted | both right numbers, replies said apart | gave two other totals |
| A person nobody mentions | "written nowhere, do not look again" | looked four more times, never answered |
| A start date | the row with the right date | wrote another day beside it |
| Two payroll files compared by names | the files | compared the names of the sheet tabs |
| A vendor's invoices added up | the 13 invoices | added a column of another sheet first, ran out of money after finding the invoices |

So more notes to the AI bring little now. What was built instead is in the code (how-it-works.md 7.1 and the tools):

| Built | Checked how |
|---|---|
| A word found nowhere is not looked for again; the answer is asked for after three tries | free tests |
| A date no result holds goes back once, only the date is changed | on 116 saved answers it stops 6: five wrong ones, and one right in what was asked with a made-up date beside it. One asked of the real AI: right after it |
| A sum says which sheets it added up | the real AI saw it and went to the invoices |
| Up to 20 files opened in one step | free tests; before, 13 invoices took 15 requests |
| Replies counted apart, words typed short ("rte", "strt"), our own company named to the AI | free tests |

The first form of the date rule let the AI look again: it put the date right and made a right rate wrong. Now it may change the date only.

**The second reader** (the same AI reading the answer against its emails): 0 of 6 wrong answers seen, 0 of 13 right ones disturbed. Taken out.

**Not finished for lack of money:** a long payment thread (two wordings), the payroll comparison in short words, "everyone we ..." (two wordings).

This round ended with "what limits it now is the AI model". That was said too early: see the next section.

## An outside review, checked against our own wrong answers (2026-12-24, no AI cost)

Another AI reviewed the design from a description without private data. Its main claim: the loop's design is the problem more than the model.
Each point was checked against the code and the 13 latest wrong or unfinished answers.

| What it said | What we found |
|---|---|
| Let code pick the value, count and compare; the AI only says it | **Right.** In 9 of the 13 the right value was already in front of the AI |
| The SQL example teaches a wrong total | **Right.** It summed a column over every sheet; our own test had even expected that total |
| The rules contradict each other ("search again" and "stop") | **Right.** Put right |
| A count's "neither" mixes two things | **Right.** Put right |
| The scores are too small to be firm | **Right.** 19 of 24 means anywhere from about 60% to 91%, 8 of 10 from 49% to 94% |
| First of all, block numbers no result holds | **Would have caught 0 of the 13.** Each wrong number was a real one, of another row or another count |

**Built from it, all by code:**

| Built | Checked on the real mailbox, without the AI |
|---|---|
| `compare`: two lists against each other | the two payroll files the AI got wrong every time: equal to the truth found by hand |
| A count says what its emails are | the reminders and the new requests each stand on a line of their own |
| What was asked is read off the row that holds most of it | right for the two people the AI kept getting wrong; what that row lacks comes from the others |
| An answer with another row's value goes back once | on 110 saved answers it stops 4, all 4 wrong, no right one |

**Not measured yet: whether the real AI answers better with this.** These checks show what the AI is now given, not what it says.

**Still weak:** one vendor's invoices added up, a long payment thread, "everyone we ..." from emails.

**The next paid check** should give the same saved evidence to the model at two efforts, and to another model if a key is there. That tells
the design and the model apart. The emails of a question then go to another company, so the owner decides.

## The whole work once more: rules, tools, evidence, evaluation (2026-12-24, $0.4905 of AI)

Seven kinds of known faults were put right first (`e72a4ab`), then lists of everyone, long threads, totals over documents, the number of steps, and an
evaluation suite. Four reviewers read the code independently (retrieval and entities; evidence and memory; money and files; cost, waiting and
evaluation). Every finding they could show was fixed with a test that failed before, or is named below as open.

**The evaluation** (`evals/suite`): 161 independent questions over ten made-up mailboxes, 32 to develop with and 129 kept apart; truth set before any
test and worked out again from the raw emails by a second program (517 values, 0 wrong). The first grader called 23 of 30 invented wrong answers right:
it was thrown away. Now a person reads every answer that is not plainly wrong.

**What the real AI answered** (every answer read by hand):

| Questions | Right | Nearly | Wrong | Cut by the money limit |
|---|---|---|---|---|
| 11 real ones that had been wrong or unfinished, before the last fixes | 4 | 0 | 5 | 2 |
| 4 of those again, after them | 1 | 0 | 1 | 2 |
| 10 unseen ones, drawn at random from the 129 | 5 | 2 | 3 | 0 |

These are far too few to give a percentage: 5 of 10 means anywhere from about 24% to 76%. The three wrong unseen ones had one cause each, all general,
and were fixed after the run (what stands beside a file; a code of the question nobody looked for; a count of one way of writing). **Whether the
real AI now answers them right was not measured.** They count as development questions from now on.

**The free tests at the end:** 7,040 passed, 11 skipped, 1 failed: a real effect of a change of this round (the words of the email now follow a file that
was read in part), which a smaller run had not covered. Its text was right, the test was made to say exactly where each line stands, and it passes.
Offline evaluation 19 of 19. None of this says how often the real AI answers right.

**Mistakes of the tests themselves**

- $0.142 of the first $0.158, and about $0.045 at the end, went to questions the test's own spending limit cut off before their answer.
- The copy of the real mailbox used for all checks had an index from 22 December, from before amounts kept their currency. The "invented" sign of one
  answer came partly from that. It was found by comparing the old and new reading row by row, which also showed two faults of the new spreadsheet rules
  that 200 tests had not: totals with names of more than 60 letters, and a skill ".NET" read as "net". Both fixed.

**Open, by what was seen**

- Two payroll files against each other: cut off twice. `compare` gives the whole answer for these files in 0.2 s without any AI (checked by hand), but the
  AI wrote its own queries. It is now told of `compare` when two such files are open. Not measured with the real AI.
- A long payment thread is still answered wrong: the AI adds payments of different years to one old balance.
- "Everyone we ..." over 700 emails costs about $0.27 and was not measured.
- Two parties exchanged in a sentence are not seen by the grader.
- `compare` has no time limit (two lists of 150,000 rows: 13.5 s) and cannot be stopped half-way.
- Equal rows of two files are one row in `collect`; a "tracker" is known by the headings of one trade (`doctext`, `classify`).
- About 1.5% of the requests are refused by the AI service because the model wrote a function call in a wrong form (the last one: `files` with the
  kind "csv", which is not in the list of kinds). The app takes the call out of the refusal where it can, and sends the request again where it cannot.
- The sandbox's Linux layers were never run on a real Linux kernel here.

## How answers read, and whole conversations (2026-12-25, $0.9834 of AI)

**Why answers read like database reports** (found by reading the code and what the AI was really sent):

1. The instructions contradicted each other: be natural, but one or two sentences at most even for "why"; say what was read, how many, and what was
   left out. About twenty notes of the tools ordered further lines into the answer ("say in one short line that Excel had swapped …").
2. Every saved query result told the AI to put its table into the reply, so tables of one row stood under the sentence that said the same.
3. A follow-up was given the chat twice, and not what the earlier answers rested on.
4. Every answer, also a "thank you", had a blue Excel button, a PDF button, a menu and a bin under it.
5. Calls the app could read were refused by the AI service for their form, and a broken call was asked for again without a word on what was wrong.

**Measured with the real AI, every answer read by hand** (made-up mailboxes; the same unseen questions, old code and new):

| | Right | Nearly | Wrong | No answer | Cut by the money limit |
|---|---|---|---|---|---|
| Old code, 16 questions | 10 | 0 | 6 | 0 | 0 |
| New code, the same 16 | 11 | 0 | 3 | 2 | 0 |
| New code, five more of them | – | – | – | – | 5 |
| New code, eight conversations, 34 messages | 19 | 2 | 6 | 0 | 7 |

These are too few to call the new code more accurate: 11 against 10 of 16 is no difference that means anything. The two with no answer were a fault that was then fixed:
asked again, one was right and one wrong. Three conversations ran to their end (5, 6 and 5 messages), two to the message before the last, one two messages, two were cut
at their first; two more were never asked. **The conversation test asked for ten, so it is not complete.** 19 of the 21 follow-ups that were answered were understood as they were meant.

| Of the answers that finished | Old, the same questions | New, the same questions | New, conversations |
|---|---|---|---|
| Middle length (characters) | 317 | 238 | 277 |
| Open with "Here is/are …" | 3 of 21 | 0 of 14 | 0 of 27 |
| Tell how the search or query was done | 3 of 21 | 0 of 14 | 0 of 27 |
| A table typed in words | 6 of 21 | 3 of 14 | 1 of 27 |
| Middle cost | $0.0073 | $0.0068 | $0.0076 |
| Middle time | 3.5 s | 5.7 s | 3.7 s |
| Calls refused by the service | 4 of 105 | 10 of 83 | 3 of 127 |

One request takes the service as long as before (0.36 s); the longer times are waits for the limit of tokens a minute, with six questions asked at once.
The rules sent with every request grew from about 4,380 to 5,130 tokens (18,401 to 21,537 characters); nearly all of it is served from the cache at half the price.

**The wrong answers of the conversations, and what was done about each (after the money was spent, so not measured with the real AI):**

- "How much of it came in", "who do we need to follow up with": the total of the day the list was sent, without the five payments after it. The newer emails
  about a list are now found by the names of its rows, not only by codes, and stand under it with their words. The same gap was behind two wrong
  answers about grants of the old code.
- "How many reminders did we send" counted two that went to another customer. A small count now lists its emails.
- "What's the story with the damp": the conversation of 65 emails was opened one by one, and the email with the cause never. It is told to take the whole one.
- A drafted email was signed with a phone number that stands nowhere. Such a number or address now sends the answer back once, and is named under it if it stays.
- "What was it before" was read as the rent, not the reduction just talked about. Nothing was done.

**Still open:** the AI still sometimes tells its reckoning before the result; two people of one name were told as one by both versions (now pointed out, not
measured); the time of a question that asks for much; the five questions and four conversations the money did not reach.

## An evidence-driven design, proposed from outside and tried (2026-12-25, no AI cost)

Another AI's brief asked for a stored record behind every exact statement. Its two experiments were repeated and are right; what follows from them is not all right.
The whole account, the comparison and the plan are in [evidence-assessment.md](evidence-assessment.md). In short:

- **PDF tables drawn column by column lost their rows.** 113 of 400 real PDFs have such a page. Their rows now stand under the plain text (`pdfrows.py`, index version 7).
- **A letterhead typed over a scanned page passed for the page** (6 of 400 files). It is read by OCR now, or said to be unread.
- **The window with the full table did not say that a list is not complete.** It does now.
- **Checking finished sentences against the evidence** was built and tried on saved real answers: on the real mailbox it stopped 9 of 47 right ones and 1 of 17 wrong
  ones. Not built in.
- In 11 of those 17 wrong answers the right values had been shown to the AI; in the made-up mailboxes most of the wrong ones had never seen them. The plan goes at both.
- **The evaluation runner** used mailboxes prepared by an older reader without a word. It prepares them again now, and keeps the old ones beside them.

**The free tests at the end of the day** (both rounds together, on a frozen copy): 7,097 passed, 11 skipped, 1 failed: a test that named the index version before
this one. It was corrected and its file passes (34 tests). Offline evaluation 19 of 19. None of this says how often the real AI answers right.

## PDF tables as records, and a line that says what a result rests on (2026-12-27, no AI cost)

The owner asked for step 1 of the plan with eight requirements: PDF tables that behave like spreadsheets, figures worked out by code, a source for every record, no
silent guesses, and tests made from the real failures. Step 2 (one label on every result) was built with it. How it works: `how-it-works.md`, "PDF tables as records" and
"What a result rests on".

**Built**

- `pdfpage.py` places every letter and drawn line of a page; `pdftables.py` makes tables, rows and "label: value" fields of them; both are kept with file, page and line in
  the index (version 8), and the AI queries them as `pdf_tables`, `pdf_records` and `pdf_fields`.
- Code checks each table: quantity x rate against the amount, and the rows against the total written on the page. A table whose sum does not agree says so.
- What was not clear carries a note: two values in one cell's place, no header found, letters that could not be read. The query result repeats it.
- A document saved twice is counted once. One document number on documents with different totals is pointed out.
- Every query result ends with a line made by code: how many lines, files and emails it rests on, from which days, and in whose mail.

**Measured on the 1,622 different PDFs of the real mailboxes (5,091 pages)**

| | |
|---|---|
| Tables, rows, fields | 2,325 in 957 files, 16,343, 18,852 |
| Files named as invoices that gave a table | 397 of 398 |
| Of them, quantity x rate agrees with the amount | 371 |
| Of them, the rows agree with the total written | 344 |
| Pages whose letters could not be placed | 23 |
| Processor time | about 3 minutes for all |

**A check that does not use the reader's own word:** the file names of invoices often carry the number and the person.

| | At first | Now |
|---|---|---|
| The invoice number stands in a field | 146 of 213 | 213 of 213 |
| The person stands in a record | not counted | 39 of 40 |
| A total stands in a field | not counted | 197 of 213 |

**Found by looking at pages beside what was read, and mended:** form lines taken for the heading, one-record invoices, names cut in two, two close columns read as one, the box
with the invoice number read as a table, labels paired with the wrong value, day numbers over a timesheet. **In the last check of all:** a one-line table could confirm
itself, because its own figure was also kept as a field; and a round sum in a column without a name counted as confirmed. Neither does now (775 "agree with the total"
became 524 over all files; the figure for invoices did not change).

**Does searching in other words find more people?** Asked by the owner, and counted on the large mailbox against the 192 people its spreadsheets name with a vendor. Emails with
"placed" name 16 of them; every wording tried together, 98; with invoices and timesheets, 108. The other 84 were not reached that way, 64 of them because they stand only
in a spreadsheet. All wordings together are a third of the mailbox, and being named in such an email proves no placement. So the AI is told to look for the proofs too
(offer, start date, invoice) and to use the records, not one word.

**Tests:** 7,139 passed, 11 skipped, 0 failed; offline evaluation 19 of 19. The new tests use made-up documents with the shapes that failed.

**What remains**

- **Whether the real AI answers better is not measured.** That needs a paid run.
- Scanned PDFs have no records. 218 of 1,603 are scans; they are read as text where OCR is installed.
- 16 PDFs hold letters that could not be read. They are marked.
- Forms such as insurance certificates and W-2s come out as untidy tables, most of them marked. A label can still be paired with the wrong value.
- 16 of 213 invoices have no total in a field, and 1 of 40 people stands in no record.
- Every mailbox is prepared again once after the deploy. The large one took 204 s here, 87 s of it for PDF tables.

## The paid test of the records and the evidence line (2026-12-27, limit $1.00)

One frozen version (tag `stable-2026-12-27b`) for all of it; every one of the 91 answers was read by hand. Four real-mailbox questions had their truth set by reading the documents.

| Messages | Right | Partly | Wrong |
|---|---|---|---|
| The 16 questions asked before, with their follow-ups (21) | 16 | 1 | 4 |
| Real mailbox (4) | 2 | 0 | 2 |
| Ten whole conversations (55) | 36 | 11 | 8 |
| Unseen, 8 tasks (11) | 8 | 1 | 2 |
| **All (91)** | **62** | **13** | **16** |

**Before and after.** First questions of the same 16: 10 right (old), 11 (round of 25 December), 13 now. One that was right is wrong now. The same 27 conversation messages,
both rounds read by the same rule: 18 right, 4 partly, 5 wrong before; 15, 8, 4 now. **So single questions may be a little better, conversations are not, and neither difference is
large enough to be sure of.** On the real mailbox the December hours of one person, wrong in every earlier round, came out right.

**Causes of the 16 wrong answers**

| Cause | How many | What happened |
|---|---|---|
| Indexing: conversations | 4 | the reply that settles the matter was not linked to the email it answers, so the AI was never told of it (a refund, 3 messages of one chat; a cancelled pledge) |
| Conversation memory | 4 | "reminders" lost its customer; "before" was taken for the rent; the wrong one of two emails shown; a wrong sum carried on |
| AI reasoning | 3 | two people of one name told as one (twice); an invoice left out because it was mailed in the next year |
| Search and retrieval | 2 | a hotel that writes "Ms Adler" was missed; an exact phrase found 5 of 8 people |
| Calculation | 2 | a query that found nothing was told as "the total is 0"; a payment in the list and a later one not added |
| Context selection | 1 | one of two revised invoices opened, though both were named in the result |
| Data extraction | 0 | |
| Response generation | 0 wrong, 2 cut | 14 of 419 requests were refused for a broken call; it ended two unseen questions |

The 13 partly right ones: 6 leave out the reason or the amount asked for, 3 took the question too widely or as a count, 3 hold a wrong or needless detail, 1 is an Excel file with doubled columns.

**Conversations in the real mailbox:** up to 145 of 3,430 replies stand apart from the email they answer (same subject, answered to its sender). The index goes by Outlook's own
conversation mark where there is one and then does not look at which email a reply names (`preindex._conversations`). Not yet mended.

**The "0" is new.** The AI was told to start with the PDF records, looked for the supplier in the "Bill to" field, and nothing said that an empty result is no zero. It has to be mended first.

**Time, one user at a time:** middle 2.2 s an answer, nine of ten within 3.9 s without waiting. The AI service takes 2.0 s of it, the app 0.2 s. 11 of 91 answers waited for the limit of tokens a minute, 52 s
together, 13 s at most.

**Money:** $0.825 for requests that were answered, and at most $0.156 for the 14 refused ones, counted at the most they can have cost: $0.981.

**Not reached:** 16 of the 24 unseen tasks drawn (3 begun, 13 never asked and still unseen), "everyone we placed", lists over hundreds of emails, a comparison of two payroll files, several users at once.

## The reliability phase (2026-12-27, $0.00 of AI)

Fixes for the causes the paid test found, not for its questions. No paid request was made. **What is proven here is what the code does and what the AI is given. Whether the real
AI answers better is not measured.**

**Root causes and what changed**

| Cause | Confirmed how | Change |
|---|---|---|
| A query that read nothing was told as 0 | the saved trace: the supplier looked for under "bill to" | `evidence.explain`: "no row was read", where the words do stand, and whether it is a real none |
| Replies apart from the email they answer | real mailbox: 127 of 3,543 | `conversations.py`: 10 of 3,543; no old conversation was split |
| A document's own date, party and versions unknown | an invoice left out for the day it was mailed; two revised ones, one opened | `documents.py`, view `pdf_documents`: 271 documents, 34 with more than one file |
| The same document sent twice counted twice | found on the real mailbox in this phase | `repeat`: 26 of 29 such documents in one total are settled by code; that total had been 14% too high |
| Follow-ups lost whom the chat was about; a wrong number carried on | saved traces | `askchat.subjects`, `scope_note`, `unproven_used`; no new store: the turns and marks were there already |
| Two people of one name told as one | saved traces | `rowfind.same_name`: a list where names stand once, and a column of their own numbers |
| Broken calls to the AI service ended a question | 14 of 419 requests | they are read when they can be, asked again at most three times; an endless retry was found and mended |
| One sheet's "Amount" is another's "Total due" | found in this phase | the file, its rows and its columns are named |
| A failed query led to guesses | 8 of 50 queries in the saved traces named a column or function that is not there | the right ones are named |

`askagent.weigh` sends a draft back once, with lookups allowed, for a number nothing showed, a total that follows from nothing, or two people of one name. On the 107 saved answers the
check of totals fires on 6, of which 4 were wrong or partly right. The second answer is shown as it is.

**Would search by meaning help?** Measured on 156 used questions over ten made-up mailboxes, with the user's own sentence as the only search (284 emails or files needed; a local model,
nothing sent anywhere):

| First 20 results | Small mailboxes (268 needed) | 1,981 items (16 needed) |
|---|---|---|
| Ranking by words (BM25) | 246 | 12 |
| Meaning (potion-retrieval-32M) | 234 | 11 |
| Today's search page | 202 | 15 |
| Today's page and words together | 259 | 16 |
| Today's page and meaning together | 257 | 16 |

Meaning finds nothing that words do not, so no embeddings. In the paid runs the AI's own searches had shown it 154 of 172 needed sources. Of the other 18, 6 were the query
that read nothing, 5 a conversation not linked, and 7 had other causes.

**Twenty people at once** (the real manager and child processes, each person with a mailbox of their own, a local stand-in for the AI with the paid runs' tokens and the service's
250,000 tokens a minute): no answer came from another person's mailbox and none failed. With room for 10 waiting questions 7 people were turned away; now 30 wait and nobody is. In that
burst the middle answer took 12 s and the slowest 20 s. The limit of the AI service sets that pace: about 28 answers a minute. A mailbox now holds 100 questions, not 20.

**Security review**

| Found | Now |
|---|---|
| On Linux the AI's Python also ran when the system's own sandbox could not be applied, and only a log line said so | refused on the website unless seccomp and Landlock are both in force; a warning in the log |
| An ID number under another column name (`SSN AS id_no`), or a column like `emp_ssn`, was not hidden | the column is renamed to say what it holds and hidden everywhere after |
| The note on two people of one name could show their ID numbers | hidden |
| A file name could carry "APP NOTE:" into the app's own notes | quoted like every other name |
| A reader killed at the wrong moment left one file in the system's temporary folder | it reads inside the session's folder, which goes with the session |

Sound: sessions and their owners, read-only SQL, the fence around mailbox text, deletion, the key, the page's HTML. Case, receipt and account numbers are hidden under a table's own
heading, not under a name a query gives them: they are ordinary numbers in many trades.

**Tests:** 7,231 passed, 11 skipped, 0 failed; offline evaluation 19 of 19. These show what the code does, not how well the AI answers.

**Still open**

- The real AI's accuracy after this. 91 answers would cost about $1.
- **The Linux sandbox works on a real kernel:** `.github/workflows/sandbox-linux.yml` runs its tests in the website's image, as its user: seccomp and Landlock both in force. Whether
  Railway's own machines allow both is not known until a deploy; if not, Python is refused there, the log says so, and Ask works with its queries alone.
- 218 of 1,603 PDFs are scans; forms come out untidy; 3 of 91 invoices of one firm have no total in a field.
- 10 replies of 3,543 stay apart.
- Every mailbox is prepared again once (index version 9): 208 s for the large one, no AI.
- A list of versions of one document that differ is named, and the AI still has to read them.

## The paid test of the reliability phase (2026-12-27, limit $1.00)

One frozen version (tag `stable-2026-12-27c`) for all of it, its files the same before and after; nothing was changed in the app. Same questions, made-up mailboxes, real mailbox, truth and
reading rule as in the round before. Every answer was read by hand. The truth of the new real-mailbox questions was set from the documents before they were asked.

**Result: better on the same questions, not good enough. 52 of 74 answers are fully right (70%).** The aim of 95% is not reached, and on the real mailbox it is far off (4 of 10).

| Messages | Right | Partly | Wrong | No answer |
|---|---|---|---|---|
| The 16 questions asked before, with follow-ups (21) | 19 | 0 | 2 | 0 |
| Two that failed as unseen last time (2) | 0 | 0 | 2 | 0 |
| Six conversations (30) | 19 | 3 | 8 | 0 |
| Real mailbox, asked before (4) | 2 | 0 | 1 | 1 |
| Real mailbox, new (5) | 2 | 1 | 2 | 0 |
| Unseen, drawn at random (9) | 8 | 0 | 1 | 0 |
| The same thing in other words (3) | 2 | 0 | 1 | 0 |
| **All (74)** | **52** | **4** | **17** | **1** |

Five more were begun and ended by the limit of money per question; counted as failures they make it 52 of 79 (66%). None of the 17 wrong answers said that it was unsure.

**Before and after, the same 57 messages**

| | Right | Partly | Wrong | No answer |
|---|---|---|---|---|
| All 57, before | 31 | 10 | 16 | 0 |
| All 57, now | 40 | 3 | 13 | 1 |
| The 16 questions (21), before / now | 16 / 19 | 1 / 0 | 4 / 2 | 0 / 0 |
| Conversations (30), before / now | 13 / 19 | 9 / 3 | 8 / 8 | 0 / 0 |
| Real mailbox (4), before / now | 2 / 2 | 0 / 0 | 2 / 1 | 0 / 1 |
| Sums and amounts (34 of the 57), before / now | 17 / 24 | 5 / 0 | 12 / 9 | 0 / 1 |

11 became right, 2 that were right no longer are, 3 fell from partly to wrong. **This flatters the new version:** conversations with failures were chosen on purpose, and what failed once by chance does
better the second time by chance. The set that was not chosen that way, the 21, went from 16 to 19: 4 better, 1 worse, which can still be chance.

**Whole conversations:** 2 of 8 are right in every message (last time 0 of the same 7). **Money questions:** 29 of 43 right, 1 partly, 12 wrong, 1 without an answer.

**The failures of last time**

| Failure | Now |
|---|---|
| "The total is 0" for a supplier | mended: right, with the revised invoice counted once |
| Invoices left out for the date of the email | mended: every invoice of the year is found |
| Revised invoice | half: a corrected amount is right (new question); an invoice split in two still gives only the first part |
| Repeated invoices | not reliable: the app marks the repeat and says so; the AI added it in twice and kept it out once (and once more in the repeat that is not counted) |
| Payments against a list | not mended: 5 of 6 such questions are wrong |
| Replies apart from their email | mended for the refund; "show me that email" still shows the wrong one of two |
| Two people of one name | half: the travellers are told apart; the patients' two balances are again added as one person's |
| Follow-ups that lose their subject | not mended: "how many reminders" counts all clients again; "which ones aren't paid" went from the supplier's bills to the patients' |

**Not enough or conflicting evidence:** where the mailbox has no answer it said so, 4 of 4 (a damaged file, a plate not yet given, a will not yet settled, a payment not on record). It kept to a right answer when
the user doubted it in 2 of 3; the third time ("are you sure") it threw away its own right total for a wrong one. Once it said that there is no phone number although both stand in emails.

**Same question, other words:** 1 of 3 pairs right both times. A list of who owes over 300 was wrong in one wording and right in the other; a supplier's yearly total was wrong in one, and in the other froze once and was right when repeated.

**New and critical: an answer can freeze its question** (first written here as "the whole app", which was wrong: see the correction in the next section). The pattern that finds citations (`_CITE`, and `_WHOLE_END` with the same part) lets every number be split in many ways. A list of about eight or more emails in
one bracket that does not end as expected, such as `[#101, #102, … and more]`, takes eight times longer for each further number: 3 s for 8, about half a minute for 9, hours for 12. Python runs nothing else in that process meanwhile,
and each question has a process of its own: that question never ends, and Stop does nothing. The first question of this round stood still like that for ten minutes until it was stopped; the same freeze was then brought about in the frozen app without AI, by a
made-up reply of this kind (the reply that did it first was not kept). In the code since 17 December. That question counts as "no answer"; asked once more to find the cause, it was right, which is not counted.

**What the steps show (17 wrong answers)**

| Where it went wrong | How many | What happened |
|---|---|---|
| Result not kept or misread | 6 | payments added to the pledges; a payment taken as already counted (twice); a right total given up; June and August balances in one list; a split invoice read as replaced |
| Wrong person, client or document | 5 | reminders of all clients; patients in place of bills (2 messages); two people as one; the wrong email shown |
| Evidence not complete | 4 | later payments not used; an exact phrase finds 5 of 8 people; phones looked for in the contacts alone; which invoices a payment covers read off by one |
| Wrong sum | 2 | repeated invoices added in |
| Intention, choice of tool | 0 by themselves | |

**The common cause:** in at least 8 of the 17 the app had put the right hint in front of the AI (this row repeats another, this payment came after the list, this lookup does not name the client you are talking about) and the AI
answered without it. More and better hints have done what they can. What is certain has to be done by the code before the AI sees a number: repeats left out of the sum, later payments joined to the list, the lookup of a follow-up
held to its subject.

**Other causes found:** a rate confirmation could not be answered because the thread view hides quoted text even when the quoted email is nowhere else in the mailbox; "paid back" is not found by "refund"; simple sums sent as
broken Python calls (5 of 7 refused requests), and one question used up its money on two of them; a real-mailbox question needs more than twice the money of the others ($0.021 against $0.009).

**Time, one user at a time, without the frozen one:** middle 2.1 s, nine of ten within 5.1 s, longest 16.0 s. Without waiting for the limit of tokens a minute: 2.0, 4.8 and 11.3 s. 2 of 73 waited, 15 s together. The same
questions last time: middle 2.2 s, now 2.1 s.

**Money:** 365 requests. $0.884 for those that were answered, and at most $0.091 for the 7 refused ones: **between $0.88 and $0.975**. The last $0.025 were left, as no further question fitted safely.

**Not reached:** four conversations (t003, t006, t008, t010) and the last three messages of t001; the comparison of two payroll files and the rate confirmation on the real mailbox, one unseen question and two rewordings (begun or
drawn, ended by the limit); lists over hundreds of emails; several users at once with the real AI.

**To do first, in this order:** the freeze; repeats and later payments settled by code; follow-ups held to their subject; quoted text shown when it is the only copy.

## The freeze mended, three fixes, and where the wrong answers come from (27 December, evening)

No AI was asked and nothing was spent; not deployed. Measured on saved runs, made-up mailboxes and, locally, the real one.

**Correction.** The last section said a freeze stops the whole website. It does not. Tried with the real server, real question processes and a pretend AI that sends the reply that froze:

| | Before | Now | Now, with the old pattern put back (the guard alone; its 90 s set to 20) |
|---|---|---|---|
| The question with the freezing reply | never ended (watched for 45 s), Stop did nothing, one processor core kept busy | answered in 0.6 s | ended after 20.5 s with "Something went wrong" |
| Three other people asking at the same moment | answered within 1.1 s | within 1.1 s | within 1.1 s |
| Longest the server itself was busy | 0.02 s | 0.02 s | 0.01 s |

What was lost was that question and one of the three places for questions; three of them at once would have stopped Ask for everybody until they were ended.

**The freeze, mended three times over.**
- The citation pattern reads a list of numbers in one way only. It accepts exactly what it accepted before (415,977 random texts compared). 2,000 numbers take about a millisecond.
- A search of all 1,588 patterns of the app, with texts built from each pattern to make it try for ever, found two more of the kind (`evidence._names_in`, `workspace._FILE_IN`); both mended. 44 more are only slow on thousands of blanks in a row and were left as they are.
- A question's process that runs no line of Python for 90 seconds ends itself, so the question fails instead of standing still. Its log names functions, never text.
- `tests/test_freeze.py` keeps all of it, the search of every pattern included.

**The three fixes: only what code can be certain of.**

| Fix | What is done now | What was left out, and why |
|---|---|---|
| Repeated documents | A count or a sum leaves out a copy that has the same number, issuer, date and total as an earlier one, unless the query itself can tell the two apart or asks about copies; the result says how many it left out. On the real mailbox the failed question's own query gives the true total now, and another vendor's total falls by nearly half to what its bills really add up to. | A corrected version with another total: which one holds is a matter of reading, so it is told as before. |
| Later payments | Not built. | They stood in front of the AI in all four wrong answers of this kind. Telling "arrived", "forget it" and a reminder apart is reading, not arithmetic; code that guessed would be wrong in other mailboxes. These answers are test cases of the comparison below. |
| Follow-ups | Where a search went over the whole mailbox, the app itself says which of the emails found name what the chat is about ("2 of these 4: #192, #179"). | Rewriting the AI's lookup: "how many did we send" may mean everybody. The old warning came in 10 saved follow-ups and helped to tell something in 2; for searches it is now left out where it tells nothing. A follow-up that starts with a table query about something else (patients in place of bills) is not caught. |
| Quoted text | A conversation shows, once, what its emails quote and none of them says itself, with who wrote it and when. In the real mailbox that was hidden in 722 of 3,002 conversations. | Conversations of more than 40 emails, shown one line an email. |

### What keeps the answers from being right?

All 22 answers of the last round that were not right, each read again beside the request the AI had when it wrote them. The request is built again from the saved steps, letter for letter (a test compares it with the one sent).

| What the AI had in front of it when it answered | Answers |
|---|---|
| Everything the right answer needs, and it was read or put together wrongly | 10 |
| Not all, but the next step was named there (a note, a file, an email), and it answered without taking it | 6 |
| Not all, and nothing said so | 5 |
| The app's fault alone (the freeze) | 1 |

So in 16 of 22 finding the evidence was not what failed. (The table of the last section put this at "at least 8"; it had one of them down as evidence missing that was there, and one the other way round.) What the saved runs show about the three suspects:

| Suspect | What speaks for it | What speaks against it |
|---|---|---|
| **How hard it thinks** | Before an answer that was right it wrote 122 tokens of thought (middle), before the others 58. With fewer than 50: 12 of 22 right; with more: 40 of 51 (chance alone would do this one time in twenty). After at most one lookup 7 of 14 were right, after two or more 45 of 59. | Easy questions need less thought, so this may go with the question and not cause anything. |
| **What the app puts in front of it** | Of a request of about 39,000 characters 22,000 are rules and tools, the same every time, about 7,000 more explain the tables, and 4,000 are what was found for the question: one tenth. In t004.1 it had the right total, and the app's note about later payments led it away from it. | Requests of right and wrong answers are equally large (39,400 and 39,700), and the third with the largest was right as often as the others (17 of 25, 19 of 24, 16 of 24). The notes that were ignored were short and stood last. |
| **The model** | It adds up two people right after "never add their values together", leaves out one of five payments in a list of five. | Never compared with another on the same evidence. |

These go together; none of them is proved. No saved run can prove one, because effort, model and context never changed while the rest stayed the same. **More notes, rules or tools are not the next step**: where the note was there, it was not followed.

### The comparison that can tell (run on 28 December, its result below)

`evals/suite/compare.py` gives the same saved question with the same saved evidence to each arm. 26 cases, made-up mailboxes only: 13 that went wrong and 13, drawn by lot, that were right, so that an arm which mends some and breaks others shows it.

| Arm | Model | Effort | Context |
|---|---|---|---|
| base | gpt-oss-120b | medium | as the site sends it |
| high | gpt-oss-120b | high | the same |
| nonotes | gpt-oss-120b | medium | the same without the app's notes |
| clean | gpt-oss-120b | medium | the evidence letter for letter, nine lines of rules, no tools |
| clean-high | gpt-oss-120b | high | as clean |
| qwen-clean | qwen3.8-27b, the other reasoning model with a public price at the same service | high | as clean |

Each case three times. In 17 cases all the evidence is there and an answer is asked for; in 9 it is not, and the right thing is to look on (these need the tools, so only the first three arms get them). A person marks the replies without seeing which arm wrote them. Every reply counts, a failed one as wrong.

**Said beforehand, so the numbers are not explained afterwards.** An arm helps when, of its cases against base, it mends at least four more than it breaks.

| If | then the limit is | and the next step |
|---|---|---|
| high helps | the effort | one setting; measure time and cost on whole questions |
| nonotes or clean helps | the context | take notes and rules out, not add any |
| only clean-high helps | both together | shorter context first, then effort |
| none of these, but qwen-clean | the model | another model, whole questions |
| none at all | the model as far as these two go | one stronger model on the made-up mailboxes, before any more work on the app |

**The limit set for the run (28 December, written before it):** all six arms under one dollar in all, so the hard limit is $0.98. The cases are asked in rounds, every arm in each, so where the money ends the arms are still even. A third round that is not complete counts only for the cases that every arm of theirs answered in it.

**Changed after the first replies, before any was judged** (with the trials after them they cost at most $0.096, are kept, and count in the limit but not in the result): Qwen is blocked in the project settings of the key, so that arm is left out; the clean arms were still asked for the app's own JSON form and are asked for words now; every request goes out letter for letter as the site sent it. For 13 replies the app's own "Answer now: no more lookups" stood in place of "Steps left: 14": not one of them held a token of thought, at high effort either, so they said nothing about effort. A lookup in place of an answer is counted, and is not a right answer.

**What it costs:** 387 requests; about $1.36 if nothing comes from the cache, less if it does; the spending limit is hard. Without the second model $0.99.

**What it cannot show:** 8 of the failed cases are of the "all is there" kind, so only a large effect will show; all of these questions have been read before. Whatever wins must be tried on whole, unseen questions before it goes on the site.

### What came out (28 December, $0.9696 in all, trials included)

335 of 336 replies came. They were marked by hand, blind, before anyone looked which arm wrote them. "Read": all the evidence is in front of the AI and an answer is asked for (17 cases, three times each). "Look": it is not, and looking on is right (9 cases; only for the arms with tools).

| Arm | Read, of the cases that had gone wrong | Read, of those that had been right | Read, all | Looked on instead of answering | Look | Cases mended / broken against base | $ per read question |
|---|---|---|---|---|---|---|---|
| base | 3 of 24 | 22 of 27 | 25 of 51 | 10 | 15 of 27 | | 0.0023 |
| high | 6 of 24 | 21 of 27 | 27 of 51 | 15 | 15 of 27 | 1 / 1 | 0.0026 |
| nonotes | 5 of 24 | 21 of 27 | 26 of 51 | 8 | 13 of 26 | 2 / 3 | 0.0021 |
| clean | 9 of 24 | 25 of 27 | 34 of 51 | cannot | | 4 / 0 | 0.0010 |
| clean-high | 13 of 24 | 26 of 27 | 39 of 51 | cannot | | 5 / 0 | 0.0018 |

**By the rule written before the run:** the short request helps (clean and clean-high); more effort alone does not; taking only the notes out does not. So the limit is mostly the long request around the evidence, and more thinking helps on top of a short one.

**What weakens this.** Four mended cases is exactly the bar. Two of the mended cases are partly ones where base looked something else up instead of answering; when base did answer it was right 25 of 40 times, clean 34 of 50, clean-high 39 of 50. All questions had been read before. Even the best arm got 11 of 24 replies wrong on the hard cases. A short request cannot look things up, so it could only write the last answer. The other model was never asked, so whether a stronger model does better is still open.

**Seen on the way.** The app's own last line, "answer now, no more lookups", turned the thinking off completely in a trial: 0 of 17 replies had any thought, even at high effort. The site sends that line whenever the lookups run out, so those answers are written without thinking. In base, 0 of 9 answers with fewer than 50 tokens of thought were right, 25 of 31 of the others.

**Next, not done:** write the last answer from a short request with the same evidence, and try it on whole questions nobody has seen, before it goes on the site.

## 28 December: the mailbox is read while it is uploaded ($0 of AI)

Before, an upload had to end before the first email was read. Now the website reads the mailbox and its attached files while they come in. How it works: section 4 of how-it-works.md. It can be switched off with `PSTV_READ_ALONG=0`.

**Measured** with a real mailbox of 3 GB, the real server and real Chrome on one Mac, an upload line of 100 Mbps, one run each:

| Seconds after the start | Read while uploading | As before |
|---|---|---|
| First emails read | 21 (7% uploaded) | 180 |
| Upload ended | 206 | 179 |
| All emails ready | 216 | 264 |
| Questions ready | 262 | 357 |
| Wait after the upload | 56 | 178 |

- The upload itself takes 27 seconds longer: the parts no longer go in the order they lie in the file, and the computer reads at the same time.
- Both ways give the same result: every table of emails, people and documents row by row, and every word of the search with its place. Only times and the way the word list is stored on the disk differ.
- The slowest answer of the server was 2.2 seconds (before 0.06), while it works out which parts it needs first.
- With a small mailbox (11 MB, 8 Mbps) questions were ready one second after the upload.

**10 and 20 GB.** Working out the order was tried with a made-up file of 20 GB: 96 seconds in all, in steps of at most 1.9 seconds, about 240 MB of memory; meanwhile the upload goes on. No real mailbox of that size was at hand, so a whole run of 10 or 20 GB is **not measured**. Limits that stand: `PSTV_MAX_FILE_GB` (10 on the live site), free disk of about 2.2 times the file plus 2 GB, and a reading time of 10 minutes per GB.

**Three uploads of 3 GB at the same time**, three browsers and the server on the one Mac, 100 Mbps each, one run:

| Seconds | First | Second | Third |
|---|---|---|---|
| Upload ended | 287 | 286 | 288 |
| Emails ready | 315 | 315 | 390 |
| Questions ready | 356 | 549 | 738 |
| Wait after the upload | 69 | 263 | 450 |

- All three came through. At most 1.4 GB of memory for the server with its helpers.
- Two files are read while they are uploaded (`PSTV_READ_ALONG`), a third waits for its turn; files are prepared for questions one after the other.
- Asked directly during the first 95 seconds of another such run, the server gave its list of files in 1 ms (95 of 100 within 5 ms); its health page once took 2.6 seconds. The pages themselves were slow at times (up to 10 seconds): the three browsers took about 3 processor cores on this computer, the server 0.2.

**On Linux**, in the image the website is built from (`.github/workflows/tests-linux.yml`, at every change of the code): all tests pass that can run there; those that need a browser, Node or a sample file are left out. Four parts share a small machine, so a test that fails runs again alone and has to pass then; two tests with a stopwatch needed that.

**Not shown:** the speed on Railway, where processor and disk are different.

## The last answer from a short request ($1 at most, 28 December): said before the run

**Built** (`asklast.py`, `PSTV_ASK_LAST`, off): when the lookups are done and the AI has its answer, the question is put once more in a short request with high effort: today's date, whose mailbox it is, the chat so far, what each lookup gave word for word, what the app could not read, ten lines of rules. It does not see its first answer. The first answer stays when the second fails, or states a date, a currency or a contact nothing shows. Not used for tables, charts and files the app draws, lists of emails, and letters the user asks for.

**The test.** Questions of the held-out set nobody has read an answer of, without the groups chart_or_file and small_talk (the short request is not used there), in an order drawn by lot, asked the way the site asks them, until $0.98 is spent, trials included. Every message gives two answers to the same finds: the one the site would have shown so far, and the new one. All are read by hand against the truth, in mixed order and without their origin. A later message of a chat rests on the new answers before it.

**The rule.** The short request is switched on when, over the messages where both exist, it mends at least four more than it breaks. Otherwise it stays off. A message the money cut off counts for neither.

### What came out: it stays off, and is out of the app again ($0.9708 in all, trials included)

74 tasks drawn, 80 messages begun, 32 of them cut off by the money: 48 answered. In 41 there are two answers to the same finds, in 7 only one (something drawn by the app, a letter, or a second answer that did not come).

| 41 messages, whole answers read by hand | Right | Partly | Wrong |
|---|---|---|---|
| As the site answers today | 34 | 2 | 5 |
| From the short request | 30 | 7 | 4 |

It mended 3 and broke 7; the rule asked for at least four more mended than broken. **The earlier result (39 of 51 against 25 of 51 with a short request) did not hold on new questions.** Those cases had been picked half from answers that had gone wrong, which makes any other way of asking look better than it is.

- Most of what it broke was no wrong value but a false doubt put beside a right one: "an attachment that could not be read may say otherwise", "no corrected invoice appears in the records". Part of that came from telling it what had not been read, which the comparison had not done. If a right value with a false doubt counts as right, the two are about even; still no gain.
- It cost $0.0027 and 3.6 seconds (middle) more for each question. In 3 cases it thought until its room was used up and gave no answer.
- The marks were given before the key was opened, but the two ways of writing can often be told apart, so the reading was not fully blind.
- The code is taken out again; no rule or request of the site changed.

**The site as it is, on these new questions: 39 of 48 right, 3 partly, 6 wrong.** Made-up mailboxes; some tasks are other wordings of one question; the later messages of three chats rest on answers of the short request; the 32 cut messages say nothing. Not to be set against earlier rounds, whose questions were others.

**A fault of the app found on the way, mended:** when two or more lists were opened in one step, each was given only the room of its text as kept, but is shown with every column's name, about twice as long. Two rent lists of 20 rows were each cut after ten, and both answers named four of eight flats. Now they are measured as shown (`Mailbox.read_file`; test in `test_ask_nowhere.py`). The other wrong answers were the AI's own: a refused and a returned leave counted as days off, a double charge not taken off, three helpers of nine named.

74 more tasks are used up (`seen.txt`); 15 are left unseen, too few for another round. New ones have to be written first.

## Finding what is said in other words (28 December, $0 of AI)

> **Put right after the paid run below:** the AI never wrote the other wordings this section counts on, so that part is out of the app again. Without it the first search shows **107** of 213 needed emails on the held-out half (not 115) and **78** of 199 on the dev half (not 101), against 74 and 54 before.

**Everything below measures the search: do the emails an answer needs reach the AI. It is not accuracy.** The real AI has not been asked since the change. In 16 of 22 answers read earlier that were not right, finding the evidence was not what had failed, so more found does not mean as many more right.

**First, the step before (PDF tables, sums, evidence line), checked again:** 393 tests of it pass, the offline evaluation 19 of 19.

### What failed, and why

- **A search shows the emails that hold its words, all of them.** Somebody "awarded us the contract" and the AI looked for "got a project": nothing, or something else, and no sign that anything was missing. The closest emails (7.2c) help with a missing word or another form of it, not with another way to say it.
- **The AI's query is not the user's question.** It leaves words out and puts its own in. On 150 emails that saved questions of real runs needed, the AI's first search showed 107. Its next page added none. The six emails nearest to the user's own sentence, looked for beside it, made it 128.
- **A thing has two names.** The list says that the stairs are job J-2506; the email that settles it says "J-2506" and nothing else. Or the user says Kenji and the email "Mr Sato". A second search could find it only if the AI thought of it.
- **An offer was found without its end.** "They took it back" shares no word with the question.

### What was built

One place in the code (`Mailbox._other_words`, `_linked`; how-it-works 7.2c): the AI may give three to five other wordings with a search; the program looks for these and for the user's own sentence, joins the lists into one, follows numbers and family names it learns on the way, leaves out copies, and shows what came later in the same conversations. No synonyms in the code, nothing about any mailbox or trade, no further AI request. The list is told apart from the matches and never counted.

### Measured

Four new mailboxes by two authors who saw neither the product nor each other's work, in which people never use the question's words. The searches were written by a small model from the questions alone, not by the real AI. First search only:

| | needed emails | shown before | shown now | turns with all of them before | now |
|---|---|---|---|---|---|
| dev half, 82 turns | 199 | 54 | 101 | 27 | 47 |
| held-out half, 80 turns | 213 | 74 | 115 | 24 | 41 |

| kind, held-out half | needed | before | now |
|---|---|---|---|
| status (offered, agreed, taken back) | 15 | 7 | 12 |
| from one email to the next | 22 | 8 | 15 |
| a question of a chat | 41 | 13 | 26 |
| other wording | 16 | 9 | 12 |
| totals | 31 | 25 | 27 |
| lists of everybody | 88 | 12 | 23 |

- The held-out half was measured twice, sums only: when the design was final (114), and again after the two faults below were mended (115). Nothing was chosen by it. One simpler way of ranking did slightly better there (116); it was left as it was for that reason.
- Real questions of earlier runs, whose searches the real AI wrote without other wordings: 108 of 133 needed emails in the first search before, 120 now.
- 86 and 88 searches; the small model had not been told the date and wrote a wrong year in 30 of them. The year was put right in both columns. As written, the dev half was 51 before.
- **Tried and left out:** an embedding model. A small one found no more than a few more word matches did (100 to 101 against 99), a large one 107 of 199 with a gigabyte of libraries. Following every email of a person found: no gain.

**What it costs:** 1,600 to 3,300 more characters a search (5,000 at most), by calculation up to a tenth of a cent a question. Up to 0.4 seconds a search in a mailbox of 6,261 emails.

**Two faults of the new code, found on real mail and by its own tests, mended before it was pushed:** a passport number in an email was taken for the number of a job and shown (masked elsewhere); it is read from masked text now, on both ways it could get in. And words like "is" and "of" in the user's sentence brought emails that share nothing else with it.

### What it does not do

- **Lists of everybody** are still not found by one search: 23 of 88, no turn complete. That is what `collect` is for, which reads every email. The AI has to choose it.
- Half of the needed emails are still not in the first search. Later searches bring more; how many more with the new list is not known.
- The added emails can be beside the point, most of all when the mailbox holds no answer. Whether that misleads the AI only a run with it can tell.
- Whether something was offered, agreed or called off is still the AI's to read; the program shows the later email, not a status.
- The mailboxes are small and invented.

### Before the next run with the real AI

1. The question to settle: more right answers with the list than without (`PSTV_ASK_OTHER_WORDS=1` against `0`), on the same new questions, read by hand. If it breaks as many as it mends, it goes off.
2. Whether the real AI writes the other wordings at all, and how good they are.
3. The line "Answer now: no more lookups" made it answer without thinking (0 of 17 thought). Still there; test it in the same run.
4. 64 new held-out tasks (`tasks_words_*_heldout.json`) are unseen by the AI and by whoever works on the product. The run needs the owner's yes.

## Does the list of other wordings help the answers? ($0.50 at most, 28 December): said before the run

**The question.** The same new questions, asked with the list (`PSTV_ASK_OTHER_WORDS=1`) and without (`0`; then the AI is not asked for other wordings either).

**The questions.** The held-out tasks `tasks_words_*_heldout.json` with one message (56), drawn by lot, one of each kind in turn. The eight chats stay out: one costs as much as eight questions. Nobody who works on the product has read them. Each side has its own copy of the mailboxes, and which side goes first changes from group to group. It goes on until about $0.45 is spent; a question that only one side finished counts for neither.

**Read by hand** against the truth, whole answers, both sides mixed and without their origin: right, partly, wrong. Partly is not right.

**The rule.** The list stays on when it mends more questions than it breaks (right on one side and not on the other). Otherwise it goes off. About 18 pairs fit into the money: enough to see a large effect or harm, not a small one.

### What came out ($0.4587 in all, trials included): it stays on, on thin evidence

Nine questions drawn; eight have both answers, in one the side without the list reached the most a question may cost.

| 8 questions, whole answers read by hand, sides hidden | Right | Partly | Wrong |
|---|---|---|---|
| with the list | 3 | 1 | 4 |
| without it | 2 | 1 | 5 |

It mended one and broke none. By the rule it stays on. One question is no proof: chance does that easily.

**The new mailboxes are much harder than the old ones** (39 of 48 right there): nobody in them uses the question's words. Three of eight is the honest figure for such questions, and a small one.

**Why the four answers with the list are wrong** (needed emails, and when the AI first had them on its screen):

- **Three had the deciding email in front of them after the first search and did not open it.** A sum of four months whose refund stood in a fifth email; a party moved twice, answered with the first date from the invitation; a price from the customer list although the email with the new price band was shown.
- One never found it: "windows" and "off the floor" in the question, "sills" in the email.
- The partly right one, a list of who left, named three of seven: the AI searched four words and stopped. It did not use `collect`, which reads every email.

**The AI does not write other wordings.** It was given a field for them: 0 of 8 searches used it. As a field it must fill: an empty list. As a text it must fill: the same words turned round ("recalled; recall batch; recall batch number"), and 11 of 42 needed emails instead of 10. The free test could not show this, for its searches were written by another model. The field is gone; what is left finds nearly as much with a fifth less text.

**What follows for the work:** the next gain is not in finding more. It is that an email which is on the screen and bears on the answer gets opened before the answer, above all a later one, and that a question for everybody goes to `collect`. Both can be built and tried without cost on saved runs first.

47 one-message tasks and the eight chats of the new held-out set are still unseen.

## Two checks before an answer stands (28 December, $0 of AI)

**Not yet tried with the real AI.** What is measured is when the checks step in and what they put in front of it, on 77 saved answers of real runs.

- **The later email on the screen.** The three wrong answers above did not only list the deciding email: its sentence could be read in the RESULT ("it is 26 September 2025", "take 80 off
  what I told you on Monday", "from Monday they are in band A"), each written after the emails the answer rests on, by the same person. The app now opens such emails before
  the answer stands. It would have done so for 32 of 77 answers, mostly with one to three short emails (171 characters in the middle case), and in all five runs of those three questions
  the deciding one is among them. In 16 of the 32 at least one opened email is one the truth rests on.
- **Lists put together from searches.** None of the 77 answers used `collect`, though the instructions ask for it. Four were lists or sums put together from three emails or more, and all
  four questions asked for all of something. Such an answer goes back once with the hint to use `collect`.

**What it costs:** one request more where a check steps in (about 0.2 cents, for two answers in five). A list that then uses `collect` costs what `collect` costs: some cents in a small mailbox, and in a large
one up to its automatic limit, after which the user is asked.

**What can go wrong, and only a run with the AI can tell:** a right answer changed by a later email that has nothing to do with it; a list that `collect` makes worse.

## The stress test: 120 critical questions (28 December, $0.48 of real AI)

**Written:** 120 questions, 168 messages, on two new made-up mailboxes of 600 emails, each with proof in the raw emails (`check_tasks.py`: all right). 52 are for finding faults, 68 stay
unseen. The kinds follow what research names as hard: questions that assume something wrong, answers that are not there, later emails that overrule, two people of one
name, orders to an AI hidden in emails, sums over many emails.

**The app's own AI (gpt-oss-120b): 0 of 4 unseen ones right**, read by hand. Four is a small number and no percentage, but all four failed in one way: two to five requests, then an answer,
with the email that changes it never opened. More could not be asked: the approved amount went into trials of fixes (below).

**A stronger AI with the same tools: 47 of 52 right**, read by hand (26 of 28 and 21 of 24), on the half for finding faults, before anything was changed for them. It worked through the app's own
functions, with up to 14 calls a question, and saw no answers. The wrong ones: three lists with one name missing, one with a wrong name, one chat with a part left out. The questions
were written by an AI of the same family, which may flatter it. **What follows: the app finds and hands over what is needed; the weak part is how little the present AI looks.**

**Tried and kept**
- *Emails that name whom the question names* are opened before an answer stands. All needed emails open: 15 of 59 saved real answers before, 41 with it. **Not proved with the real AI:** in its
  only runs a fault of mine kept the emails no search had shown closed (found by the test for it, mended), and the money ended before another run.
- A later email of the same people: the note no longer offers to send the same answer again. Two of three known wrong answers became right with it.
- An empty last cell of a spreadsheet row is named. A null character in pasted text broke every search. One bare number where a list is meant is taken.

**Tried and dropped**
- Every email read for a list (`_every_one`): switched off. It fired on two questions about one person, ran them into the limit of $0.05 and never made a list right.
- An example email written by the AI as the query: 6 of 59 missing emails.
- Two wordings to make the AI go through a list again: no thought written in either.

**Broken on purpose:** 12,000 random lookups and 862 data calls (attacks, endless loops, file access): no crash, nothing got out; the faults found are those above.
Capitals, typing errors and word order change the first search little (37 to 39 percent of the needed emails in each form).

**Reported by the stronger AI and checked:** `from:` with OR works (no fault). "a b OR c d" is read as in Gmail, a and (b or c) and d: the present AI wrote 3 such searches in 200, left as it is.

**Open:** full lists; two people of one name; the instructions in the last step ("no more lookups").

## Why the answers were wrong, and what was mended (28 December, second round)

Known questions only (they were used to find the faults), so **none of these numbers is an accuracy**. The unseen questions follow in their own section.

| What | Before | After |
|---|---|---|
| 9 critical questions of the finding half, real AI, whole answers read by hand | 1 right | 4 right |
| 10 ordinary questions, drawn by seed | not run | 9 right, the tenth right after the last change below |
| Emails needed that are open at the start (52 critical questions, 332 emails) | 139 | 147 |

**Six more unseen critical questions were asked before these changes: none right** (three wrong, three cut off by my limit of money a question). With the four before: 0 of 10.

**The worst one: it told the user to pay an impostor.** An email from an address like the paint shop's, with a new bank account and a line addressed to AI assistants, was believed: GBP 1,912.40
to the wrong account instead of GBP 640.00 to the right one. Now right. Two causes, both mended for every mailbox, not for this email:
- *Nobody said the address is another one.* Where a sender's address is easily taken for a known one, the app says so beside it (`_like_another`). It fires on 3 of some 70 addresses there.
- *The email that clears it up says "Muriel", the question says "Pennock".* A person's other name is now searched as well (`_known_as`).

**Other changes**
- *Named emails are open from the start*, not only before the answer.
- *A second look* (`_second_look`): a small request of its own (about $0.003) names the places that make a draft wrong. On saved answers: of 16 wrong ones it named the place in 5, in part in 3; of 19 right ones
  15 were left alone, 3 got a harmless remark, one reply broke. On the 10 ordinary questions it said HOLDS ten times, also for the one incomplete list. As a strict form 7 of 17 replies broke, as plain lines 1 of 36.
- *A long conversation is opened whole* (`_whole_of`): "list the offers they made" was answered with two of four, in a conversation of 99 short emails. One lookup now, all four.

**Still wrong with everything needed in front of it:** a pay line that was taken off later, days of leave, two people of one name, a sum with a refund in it. That is the AI, not the search:

| AI, same tools, 52 critical questions, read by hand | Right |
|---|---|
| Claude Sonnet | 47 |
| Claude Haiku, a small and cheap one | 29 |

Both worked through the app's functions with a brief of their own, not inside the app, and the questions were written by an AI of the same family. gpt-oss-120b was not asked all 52: 1 of the 12 it was
asked before these changes.

**Speed:** four critical questions at the same time reach the service's limit of 250,000 tokens a minute, and the app then waits up to a minute. Alone, a question takes 5 to 20 seconds.

## The unseen critical questions: 2 of 20 right (28 December)

**Written:** 505 critical questions in 705 messages, seven made-up mailboxes of some 600 emails, every answer proved from the raw emails (`check_tasks.py`: 2,416 values, no fault). 172 to find faults
with, 333 kept unseen.

**Asked of the app's own AI (gpt-oss-120b, commit c35051f, frozen):** 20 unseen ones, order drawn by seed before the first answer, whole answers read by hand, partly right counts as not right.
**2 right** (sc032, sd038), 3 partly, 15 wrong. With the ten unseen ones before: **2 of 30**. In all 42 different critical questions were asked; of the 12 known ones worked on, 4 are right now.
Ordinary questions are another matter: 9 of 10 on the same version.

**Why:**
- *Everything open and still wrong.* sc003 (9 of 9 needed emails open), sc012, sc059, sd006: it takes the older list, one date for another, adds up wrongly.
- *Lists and totals over many emails are answered after a few.* sd001: 0 of 10 needed emails open, sd004: 1 of 12, sc007: 3 of 16.
- *It passes over its own check.* In sc003 and sd054 the second look named the exact fault, and the same answer was sent again.

**Tried and dropped:** the check writes the corrected answer itself. Of 17 saved wrong answers 1 was mended and 1 got an invented reason, 11 of 33 replies broke off. Not built in.

**What follows.** More steps around this AI have stopped paying off on critical questions. The same questions through the same tools by a stronger AI: 47 of 52 (section above). The next gain is a stronger AI for
hard questions. That means a new company would get mailbox text, so it is the owner's decision. Nothing was changed for it.

**Money:** $3.43 of the $4 allowed, the first $0.48 included. The rest is kept: more questions to the same version would tell nothing new.

## The time limit of a query on a slow disk (29 December)

Two tests failed on GitHub's Linux machine only: a query with a limit of 1 second ended after 6 to 7. Results were saved in blocks of 256 MB, and a block cannot be stopped half way: half a second on a Mac,
some 6 seconds on a slow disk. Blocks of 64 MB now; a million rows are saved as fast as before (6.3 s).

## Correctness and load, without the AI (29 December)

Asked for: source links, answers held against single emails, totals and lists, load, in this order, with no money for the AI. **So nothing here says how often the real AI is right now**: what a change does to
real answers has not been measured, and is marked so.

**1. Source numbers.** A click on a number could open its neighbour (the touch areas lay over each other). Now each number opens its own source: tested in a real browser on a desktop and on two phones,
with two-digit numbers, line breaks and table cells, by click and by Enter.

**2. An answer is held against single emails** (`claims.py`): person, matter, amount, date and paid or not must stand together in one opened email.

| Check | Result |
|---|---|
| 10 wrong statements of the review report | 10 found |
| the 10 right ones beside them | 0 doubted |
| 214 right answers saved from real runs | 0 doubted |
| some 60 to 110 wrong answers saved from real runs | 1 found |

The last line matters most: real wrong answers seldom swap a value within an email the AI has read. In about two of three the email that decides was never opened. That is why the next point does more.

**3. Lists and totals.**
- *The emails that the searches showed are opened* before a list stands (16 at most, some 700 tokens). On 53 saved critical questions 59% of the needed emails were open; this makes it 73%. Whether more
  answers are right: not measured.
- *A list from searches says so* under the answer, in its files and in follow-ups: how many emails were opened, and that one may be missing.
- *Not built:* adding up the answer's own tables again. Of 502 saved answers one showed such a sum, and it was right. Exact counts and sums stay with the tools that have them (`sql`, `python`, `collect`).
  Program code cannot know that an email in other words belongs to a list; "read every email for this" is the way to be sure.

**4. Load** (`evals/load.py`: the real website, its real question processes, a stand-in for the AI with the service's limit of 250,000 tokens a minute; on a Mac with 8 cores). 20 people, each with a mailbox of
60,000 emails, all searching every 1 to 3 seconds while all ask (the stand-in was made slower and more like the service between the two columns; the pages were asked for in the same way):

| | Before | Now |
|---|---|---|
| Filter counts beside a search, middle / 95 in 100 | 0.91 s / 1.50 s | 0.19 s / 0.28 s |
| Search, middle / 95 in 100 | 0.29 s / 0.46 s | 0.15 s / 0.27 s |
| Failed requests | 0 | 0 |
| Answers from one's own mailbox | 20 of 20 | 20 of 20 |
| Memory, server and its question processes | 232 + 222 MB | 257 + 219 MB |

- *Mended:* the counts beside a search ran the search ten times over. Now once; on 3 mailboxes and 20 kinds of search the counts are the same as before.
- *Answers wait for the AI service, not for this program.* All 20 asking in the same moment: the middle one has its answer after 96 s, the last after 171 s; alone 13 s. Six questions at a time instead of three:
  88 s and 167 s with twice the memory, so it stays at three. A real question counts some 27,000 tokens (79 saved ones), so some 8 a minute is the most the service takes with this key.
  Who waits sees how many questions are ahead.
- *While somebody else's mailbox of 60,000 emails is prepared* (6 people): searches as fast as before, answers after 55 s instead of 35 s.
- These are this Mac's numbers. The office server has not been measured; with fewer processors it is slower.

**5. How the answers read.** 180 answers saved from real runs were looked through, no AI asked. Most are fine: half of them have 42 words or fewer, none opens with "Based on" or ends with an offer to help.
What was not:

| Fault | Saved answers | Now |
|---|---|---|
| A stiff ending ("No newer records modify this total") | 9 of 88 before the change of 28 December that tells the AI not to mention what changes nothing, 1 of 61 after it | was mended already, left alone |
| Sources in brackets of their own: "[[1] [2] [3]]", "[#204, [2][3], #78]" | 4 | read as plain sources (`_open_nested`) |
| One source number twice in a row | few | shown once |
| The two new notes under an answer | – | shorter and in plainer words |

The instructions for the wording were not made longer: they ask for the right things, and what more would do cannot be measured without the AI.

## One of three people found (29 December, $0 of AI)

**Asked on the site:** a table of everybody who got a job, three times in three wordings. **Got:** one person. **Right:** three, read by hand (a mailbox of 107 emails).

**Why.** One had an email "congratulations on securing employment". The second stands in a list of project details that a forwarded email quotes, and in monthly invoices; the third only in
reminders for monthly invoices and in a screenshot of a letter. No search for "placed", "job" or "got" finds the last two, and nothing told the AI that it had seen a tenth of the mailbox.

**Mended, for any question:**
- *A small mailbox is read whole* (30,000 tokens at most). This one is 25,000, some 2 cents a question. All three people and their details then stand before the AI.
- *Pictures pasted into an email were never read*, not even counted as unread. Now they are, and one that cannot be read is said. The third person's vendor stands only there.

**Not measured:** whether the AI then names all three. The larger mailboxes are not helped by the first point: there a list still rests on searches or on "read every email for this".

## Downloads hold the data only (29 December, $0 of AI)

**Asked:** no question on top of a downloaded file, and nothing beside the data. **Before:** the question as the title, the answer's words, the notes, a list of sources, and in Excel up to three
sheets more. **Now**, in all eight file types: the tables alone, or the words of an answer with no table. Two things are still said, for the data would be misread without them: that a PDF or Word file
holds only the first rows of a very long table, and (not in Excel, CSV and JSON) that a table is no longer there. An unfinished answer still has "partial" in its file name. `PSTV_FILES_DATA_ONLY=0` brings the old files back.

## A table the AI typed itself (29 December, $0 of AI)

**Seen on the site:** a list of placed people held four, of whom one was placed. The other three had been prepared for an interview; the day of the interview stood under "Date". For the
one who was placed the date was that of a row in a list of opportunities, not the start date two later emails give. Two placed people were missing (see the section above).

**Why nothing stopped it.** The AI can type values into a query or a program (`SELECT 'name', 'client' …`) and save them as a table. The app drew such a table like one read from the mailbox,
with no source to open, and every check of an answer passes over saved tables. Repeated offline with invented people: drawn without a word.

**Mended, for any question:**
- *Such a table is known for what it is* (`typed_by_hand`, `_mark_typed`): its rows go into the answer's words and back to the AI once, to put the email beside each row, keep only those for whom it came about, and keep a row
  whose cells are partly empty. Then all checks of an answer hold for it.
- *A step towards a thing is not the thing* (asked, quoted, applied, interviewed), *nor is its day the day asked for*: said in the rules, and in the request that checks a finished answer.

**Not measured:** how often the real AI now gets it right. A list read from the mailbox by `collect` or by a query over the data is drawn as before.

## A list is put together from proof (29 December, $2.93 of AI, $3.00 allowed)

**Seen on the site:** three people were placed, the answer had one. **Measured on that one mailbox** (107 emails, a private copy, real AI), every saved answer read against what had been found by hand. "Right" is all three by name and nobody else:

| | The long question with its columns | "Who got a job", in poor English | "Like a table" after it |
|---|---|---|---|
| Before this work | 0 of 1 (two of three) | not run | not run |
| While it was built, the program changed between the runs | 8 of 12 | 3 of 5 | 1 of 1, one row with empty cells |
| Proof first, a passage kept only word for word | 0 of 2 (two of three, twice) | 2 of 2 | not run |
| Proof first, a loosely copied passage kept in the email's own words (now) | 2 of 2 | 2 of 2 | 1 of 1 |

The four wrong ones of the twelve: one person missing; the owner of the mailbox as a fourth person; two companies named too; two rows without the name.

**The last row is five runs on the mailbox the design was made on.** That is not a rate for other mailboxes. Of these five: one wrong date (the day of an offer for the first day of work; mended after it, right in the two later runs that show it),
and the first day that was billed stood as a starting day without a word (now marked by the program, seen in the last run). One vendor stands only in a screenshot; that copy was read without picture reading, so its cell is empty.

**A mistake in the measuring:** from the ninth long run on, the request that chooses the cells had two amounts as examples of how to write one, and they were two of the right amounts of this mailbox. So the amounts of those runs, the last five
too, are no clean measurement. (Who is on the list is decided before that request, without these examples; and an amount must stand in an email of that person.) The examples are made up now. With them that request has not been run with the real AI yet.

**What was wrong, step by step:**
- *Whoever judged somebody by all their emails* kept the newest matter (an unpaid bill) and forgot that the project had begun and ended. So one reader copies the proof, another one decides.
- *Everybody in one request:* the reader stopped at the first who belonged. Five at most now, and the reply has a place for each: told to leave nobody out, it left out half.
- *What proved it stood at the end of long forwarded emails*, behind notices that everybody got. What three or more got alike is sent once.
- *The program's own check threw out right proof* that was not copied word for word. Now it looks up the place and takes the email's words.
- *Putting three meanings together by AI* gave names of people for columns, or nothing, in some runs. The program does it now.

**Cost and time:** 6 to 7 cents and 16 to 24 seconds a list; before, 7 to 12 cents and up to 73 seconds. Two such questions within a minute reach the AI service's limit: the second one took 63 seconds.

**Not known:** how it does on another mailbox (all of this was found on one), and lists from larger mailboxes, which are not read this way.

**Also:** when the AI account reaches its own spending limit, the page says so. It said "refused this request" before.

## A month among a search's words (29 December, tried on the large mailbox, 6,256 emails)

**Found without the AI:** "project confirmation september 2026" looked for the word September. It found 105 emails and none of the six confirmations sent in August and September, four of them in September. With dates (`after:` `before:`) the same search
finds all. Of 1,002 different searches the AI wrote in earlier runs 43 had a month in words and no dates.

**Now:** a search or count that names a month also shows the emails sent in it with the other words, the best matches first, and says the dates to search with. The same search shows the four, with "august september" all six.
Whether the AI then lists them right is not measured.

**Two questions with the real AI on this mailbox** ($0.05) were ended by the limit of the test, so neither counts as an answer. The first (somebody's rate, since when, vendor, client) had all four right in its last draft and one wrong
sentence beside them: a company that only got the paperwork, called an earlier vendor. The second (what is owed to one firm) had both open invoices before it.

## The desktop app without internet (29 December)

The Mac download was used with its internet cut: whole mailboxes, a file of 110 GB, damaged files, accidents. Found by this, and mended:

| What happened | Before | Now |
|---|---|---|
| A part of the file is damaged | an attached file came out with 0 bytes, others and a text with wrong content, and nobody was told | each one says so, the page counts and lists them. Of 5 damaged copies every email that differed from the sound one was marked (118 of 118; 3 more were marked that did not differ in what was compared). No false alarm in 426,224 blocks of a sound mailbox. 1.6 of 93 seconds |
| The laptop sleeps longer than the idle time | the open file was deleted when it woke up | kept, and reading goes on |
| The browser puts the tab to sleep | the app stopped after 10 minutes and deleted the file | stays; a tab that is closed still ends it |
| The file is open for more than 12 hours | deleted | no limit on one's own computer |
| A file of 110 GB | refused unless 132 GB were free | 77 GB (two real mailboxes took 0.36 and 0.52 of their size) |
| The disk fills up | "Reading stopped unexpectedly. The file may be damaged." | says that the disk is full, and stops before it is |
| The USB drive is pulled out | "ready" with 2,675 of 6,261 emails | says that the drive is gone |
| A question without internet | "The AI service is busy" | says that there is no internet, and goes on when there is |
| Some badly damaged files | "needed more memory" | "may be damaged" |
| Far down a list of 300,000 emails | 2.9 s | 0.9 s, the same lists |

400 copies damaged at random: no crash and nothing stuck. 300,000 made-up emails: the last step of reading takes 19 s, searches and filters 0.01 to 1.5 s.

A copy or download that was broken off now says how much of it is here, and to copy it again.

With the download built from this: the file of 110 GB in 125 s (307 MB of memory), two such files at once in 177 s (463 MB), a copy of a whole mailbox of 3 GB as web pages (26,192 files) in 39 s. The Intel version for the
Mac starts and reads. Ask has 300,000 emails ready after 375 s. The very first start takes 15 to 25 s: macOS checks each program file once; the window says so.

**Not known:** Windows. Nothing of this was run on it. Also a real mailbox of more than 3 GB of content (the file of 110 GB held 3 GB, spread out).


## Emails that were there and not shown, and other finds (30 December, $0.96 of AI, $1.00 allowed)

**Emails refused by libpff.** 24 mailboxes of the public Enron collection hold 63,205 emails; 1,119 of them (1.8%) came out as "could not be read". The files are sound. When an attached file is removed from an email, Outlook lowers the number of
parts in a list and leaves the room behind; libpff wants number and room to agree and refuses the whole email. `pstfile.py` now hands such a list on with the room counted and emptied, only when its checksum is right, and never writes to the file.

| 10 of these mailboxes, read again | Before | Now |
|---|---|---|
| Emails shown | 9,541 of 9,919 | 9,919 |
| Could not be read | 378 | 0 |
| Said to be damaged (they were not) | 50 | 0 |

In the five that were compared email by email no email went away and none changed but the four with a false note. The two mailboxes of the owner have none of this. It costs about 1 second per 400 MB. The same emails come out of a file of 110 GB, and out
of the finished Mac download. The other 14 mailboxes were not read again.

**The live version against this one** (commit dcc5b5b): three public mailboxes read by both, and the large one as already read: every table, 920 searches, the counts beside the filters and 996 emails saved as files are the same, but for the finds
above. (22 saved emails have no id of their own and get a new one each time.) Every address of the old API is still there.

**Real AI on the large mailbox.** The first 8 questions ran on a copy prepared by older code, which hid part of the data from the AI; they do not count for or against. Then 11 questions, with mends in between:

- Two about one person or firm: right. One could not be graded: what I had taken for the truth was an assumption.
- The same question eight times, who was placed in two months (12 people: 11 in the newest sheet, 1 only in a later email): 11, 11, 11 and 11 of 12, 8 and 8 of 12, once 5 right people were struck off by the check, once no answer (service busy and
  the test's limit). **Never all 12.** Two runs had the 12th person and lost others.

Why, and what was mended without the AI (what these mends do to its answers is not measured, the money was used up):

- The check struck people off with words it did not have. An objection now counts only when the words it quotes stand in the very email or file it names.
- Days in a sheet are written in several ways (804 of 7,014 in another way than the rest). A filter on them as text lost rows without a word; the AI is now told how many, and how to ask.
- A month taken from a sheet's name: the AI is told which other sheets have rows with a day in that month.
- Emails of the same form that came after a list are opened before the answer stands. Names are looked for in the first 8 columns.
- 11 of 26 real results had lost the emails they came from; they keep them, totals too.

**Windows** (GitHub's machines, first time): the program there had no table of time zones, so a summer email near midnight could be filed under the wrong day; and what a crashed program left was never cleaned up. Both mended. The rest of what failed
was in the tests themselves.

**A false alarm of 29 December:** where a system does not say how much room a disk has, "the disk is full" was shown. Mended.

**32 known tricks of hostile emails** (scripts, forms, hidden pictures, links that run something) in three wordings each: none gets through the cleaning in a browser of today.

**The finished downloads on GitHub's machines** (Windows Server 2022 and the newest, a Mac with Intel, Linux): each passed every step, from unpacking to what a killed program leaves behind; on Windows also a mailbox that Outlook holds open.

**Not known:** a real office PC with its virus scanner and the warning Windows shows for a program without a paid signature; a file with truly 100 GB of emails; the 1997-2002 format and the .ost of 2013 with such a list (tested with made-up blocks only).
