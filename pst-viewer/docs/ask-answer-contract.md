# Ask answer contract (version 2)

This is the shape that stage 6 (backend) produces and stage 7 (front end) draws. Both build against it at the same time. A change made by
one side must be added here.

## The answer (GET /api/sessions/{sid}/asks/{aid} → `answer`)

```json
{
  "agent": true,
  "v": 2,
  "text": "AI's markdown, whole, as it wrote it. Blocks are placed by marker lines:\n[[table:rs_3]]\n[[chart:c1]]\n[[file:f1]]",
  "blocks": {
    "tables": { "rs_3": { "title": "…", "columns": ["…"], "total": 172, "flags": {"by_name": 4, "conflict": 1, "unverified": 0},
                          "coverage": "Read 1,640 rows in 21 spreadsheet versions and 185 of 185 matching emails" } },
    "charts": { "c1": { "...": "charts.Chart.as_dict(): type, title, labels, series, formats, note" } },
    "files":  { "f1": { "name": "Report.xlsx", "media_type": "…", "size": 12345, "summary": "…" } }
  },
  "estimate": null,
  "failed": false
}
```

### Markers
- A marker is a line of its own in `text`. Anything else in the text is the AI's own words, drawn as markdown.
- A marker that names an id missing from `blocks` is drawn as nothing.
- A block that has no marker is drawn after the text, in this order: tables, charts, files.

### estimate
- When a step would cost more than the automatic budget, `estimate` is `{"what": "…", "tokens": 1234567, "cost_usd": 0.42, "seconds": 900}` and `text` explains it.
- The front end shows a **Continue** button. It posts to the existing `/continue` route.
- There is no depth toggle anywhere.

### brief ("Do you want this?", 2026-12-24)
- POST `/asks` takes `ask_first: true`: the AI may ask back, before reading, when it cannot tell what list is wanted.
- Such a reply is ordinary `text`, plus `answer.brief` `{"request", "ask": [text], "seconds"}`. It has no blocks, and the page offers no files
  of it. The user's next message (asked with `from`, as any message under an answer) is read as a yes or as a change.

### rules (what the user told the Ask to go by, 2026-12-24)
- POST `/asks` takes `rules: [text]`, the newest last: what the browser kept from earlier chats.
- `answer.rules` is `{"add": [text], "drop": [text]}` when this answer kept or took back a rule. The page applies it to what it keeps, once
  for each answer.

### Old answers
- An answer without `"v": 2` is drawn the old way: today's single table, `/table`, and so on.

## Table rows (new): GET /api/sessions/{sid}/asks/{aid}/results/{rs}?offset=0&limit=500

```json
{ "columns": ["…"], "total": 172, "offset": 0,
  "rows": [ { "cells": ["…"], "flags": ["ok|missing|by_name|conflict|unverified", "…"],
              "items": [[12, 15], []], "item": 12 } ] }
```

- `items` holds the source email ids for each cell. `item` is the email the row opens: a click opens that one email in a new tab, as today.
- `limit` is at most 2,000. The front end loads the next pages as the table scrolls into view or when "Show all" is pressed. All rows end up inline in the chat, never on another page.
- The S.No column is added by the front end.
- Optional (stage 7): `"also": [[], ["$68/hr"]]` per row, the other values of a `conflict` cell, listed in its tooltip.
  Leave it out when there are none.
- A row with no `item` opens the first email in its `items`; a row with neither does not open anything.

### How the front end draws markers (stage 7)
- A marker is `[[kind:id]]` alone on a line (spaces around it allowed), with kind of lowercase letters and id of
  letters, digits, `_`, `.` or `-`. A marker of a kind other than table, chart or file is drawn as nothing too.
- A marker line inside a ``` or ~~~ code block is code, shown as written.
- A block named by two markers is drawn once, at the first.

### Downloads of the whole answer
- The Excel, PDF and "More formats" buttons stay under a v2 answer and call the existing
  `/download?format=…&v=…&tab=answer` route. Stage 6 makes that route give the whole v2 answer (words and every block).

## Chart data

A chart is drawn as SVG from the `charts` block. The same data appears behind a "Table" switch, so there is a table view of every chart.

## Files: GET /api/sessions/{sid}/asks/{aid}/files/{f}

Returns the file bytes, with the file's name and media type set as a download.

## Progress (status while working)

- Job state keeps today's `state` and `label`.
- It adds `counts`: `{"rows": 1640, "emails_done": 120, "emails_total": 185, "step": "Reading emails"}`. These are real numbers, never invented.
- `counts` may be missing. When it is, the front end shows only `label`.
- The front end reads `counts` from the job state of `/events` (`state.counts`) or from the ask's `progress`; either
  place works. It shows `step` (or `label`), "Emails read: 120 of 185" with a bar when `emails_total` > 0, and
  "Rows read so far: 1,640" when `rows` > 0.

## As built by stage 6 (2026-12-22)

Additions and exact meanings; nothing above changed.
- **Block ids.** A table's id is the saved result's name (`[[table:by_month]]`; a name is lower case `[a-z0-9_]`). A
  marker `[[table:rs_<n>]]` naming a result by its number also works: its block then carries `"name"` (the result's
  name). Chart ids are `c1`, `c2` …, file ids `f1`, `f2` … (per ask). A marker is a whole line: `[[` … `]]` alone on
  it, spaces around allowed.
- **Which blocks an answer has.** `tables`: the saved results its markers name (any result of the chat, so a follow-up
  can show an earlier one again) and every result collect made in this ask (shown even without a marker). `charts`
  and `files`: every chart and file made in this ask. A chart block may carry `"source"` (the result it was drawn
  from) and `"in_file"` (a chart made inside a file); a table block may carry `"note"` when the result was cut at a
  safety cap. `coverage` is null when the table did not come from collect.
- **estimate** is `{"what", "tokens", "cost_usd", "seconds"}` exactly; `seconds` assumes the calls one after
  another. While it is set, POST `/continue` runs the held step (the ask need not be stopped) and the AI answers again
  with its result: the same ask's `answer` is replaced (its `estimate` then null).
- **Progress** `counts` is a top-level field of GET `/asks/{aid}` (beside `progress`), null when not known. Keys used:
  `rows`, `emails_done`, `emails_total`, `step` (collect may add its own real counts).
- **Rows.** `cells` are text (numbers as written, no thousands separators; blank for none); `flags` per cell:
  `ok`, `missing` (a blank cell with no flag), `by_name`, `conflict`, `unverified`; `items` per cell: the newest-first
  email ids of that cell's evidence (`e:` refs, and every email carrying an `f:`/`s:` file); `item`: the newest
  email of the row's own sources (null when it has none). `limit` above 2,000 is taken as 2,000.
- **Files** route: 404 for an id the answer does not hold.
- The answer also keeps the old fields (`sources`, `table`, `own_text` …) so an old front end still shows its words.

- **Markers in code.** A marker line inside a ``` or ~~~ code block is code (as the front end draws it): it names no
  block, so a table it names is not added to the answer.
- **Whole-answer downloads** (`/download?format=…&tab=answer`, every format): the AI's words with each marker line
  replaced by the block it names (once, at its first marker; a marker naming no block, or of another kind, is
  nothing; a marker inside a code block stays code), then every block no marker placed (tables, charts, files). A
  table holds EVERY row of its saved result (read page by page from the chat's workspace), with S.No, and its
  `coverage` (and `note`) under it; a chart is its data table under its title; a file is a line with its name,
  size and summary (the file itself downloads from `/files/{f}`). CSV holds the primary table and names the others
  under it (see "Final review fixes" below). A table block's rows count toward their own download limit (413
  `too_many_rows` past `MAX_V2_DOWNLOAD_ROWS`, 500,000 by default; a PDF and a Word file hold the first rows and
  are never refused for it). The per-row `"also"` and `"notes"` fields are built (see below).
- **Marker ids** as above: letters, digits, `_`, `.` or `-` (backend and front end alike; `/results/{rs}` takes the
  same). The backend's own ids never hold `.` or `-`, so such a marker only finds a block when one has that id.
- **read_all coverage** (what the AI is told): a read that did not read everything says how many of the emails,
  attachments and batches in scope it read and which it did not ("NOT READ: …"); it is never reported as whole. An
  email too big for one request is read in parts (its text in pieces, each attachment whole or in pieces), every
  request within the room; it counts as read only when every part was ("read only in part" otherwise).

## Final review fixes (2026-12-22)

Changes to the shapes above; each has a regression test (tests/test_final_review_fixes.py,
tests/test_ask_export_final_fixes.py, tests/test_mask_columns.py, tests/test_sandbox_private_hook.py).
- **Rows: `also` and `notes`.** `/results` rows carry `"also"` (per cell: the other values of a `conflict` cell, `[]`
  for none) and `"notes"` (per cell: what its evidence says, `""` for none: for example "this row is equal in every
  cell to row 2 of the same table: kept as a record of its own"), each only when some cell of the row has one. A
  conflict cell's `items` list the shown value's emails first, then the other values' (`also_src`). The front end
  shows both in the cell's tooltip.
- **Block `note`.** A collect table's `note` adds what recall checks ran ("Recall: search widened 2 times; 14
  set-aside emails re-checked; 3 records held out for checking (in people_held)") and a failed record check ("a
  record check failed: …"). The front end shows it under the table, after `coverage`.
- **A failed record check** no longer hides the saved set: the table is shown, the AI is told with a WARNING line.
- **Continue of collect:** the sets it replaces (`superseded`) are taken out of `blocks.tables`, so no record shows
  twice.
- **Progress** of collect uses `emails_done` / `emails_total` for its email phase (and `step`), as above.
- **Identical rows** of one spreadsheet table are two records (two events, or a copy), never merged; the second
  carries a cell note naming the first. collect's coverage counts them (`tables.identical_rows_kept`) and its text
  says "possible copy".
- **Sheets cut at a safety cap** (rows past `MAX_ROWS_PER_SHEET` 1,048,576, cells past 16,384 a row or 40,000,000 a
  sheet) are counted exactly (for 20 s) and said: the tab's note `rows:N` / `rows:N+` / `cells:N` / `columns:N`;
  collect's coverage `tables.cut` and a WARNING line; the coverage label names them.
- **Sheet values as written:** cell text keeps its spaces and line breaks; numbers are read as their number format
  shows them (`00042`, `25%`, `$1,250.50`, `4.50`, `123-45-6789`); a format that would round or scale keeps the stored
  digits.
- **Dataset views:** `sheet_rows` adds `file_name` and `row_hash`; new `sheet_records` holds each data row once
  across the files that repeat it (newest file kept, `copies`, `file_date`); a count or sum over `sheet_rows` when
  rows repeat across files gets a WARNING line.
- **read_all** says how many attachments it read were indexed only in part, and its scope ("Scope: the N emails the
  query finds; M more emails in K of the same conversations are not in it …").
- **Automatic budget** is per question: read_all and collect steps spend one running total (`agent_auto_tokens` in
  the ask); past it the next one waits for Continue.
- **Follow-up markers** `[[chart:c1]]` / `[[file:f1]]` naming a chart or file an earlier ask of the chat made draw it
  again (the block is copied with `"from_ask"`, a file's bytes too).
- **`checks`** (optional, v2): `{"numbers", "numbers_not_in_results", "examples"}`, the quiet prose check: how many
  numbers in the words appear in no RESULT the ask was shown (a number the AI worked out counts). For review; the
  words are never changed and the front end shows nothing for it.
- **Downloads:** under each table, a count of its marked cells (by flag) and a "Cells to check" table (row, column,
  value, mark, other values, note; a sheet of its own in Excel; at most 5,000 listed). Slash days that could be
  either order (`05/03/2024`) stay as written; a column that shows month first is still days. CSV and JSON keep a
  number's digits as written (`4.50`; CSV drops thousands commas); a decimal of more than 15 digits stays text in
  Excel. A signed number (`-5`) is no formula in a CSV. A CSV of an answer with several tables names the ones it
  leaves out on its last line; the PDF and Word note says "the Excel file has every row".
- **Masking:** ID values (SSN, DOB, passport, A-number, I-94, bank, ITIN, visa, licence) are masked by their column
  name in SQL previews, python output, collect's samples and sheet text (`Masker.mask_row`, tabular text, label|value
  pairs), and a sandbox run's whole text is masked once more at the end.
