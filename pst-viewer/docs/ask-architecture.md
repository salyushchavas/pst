# Ask: architecture and build plan

This document explains how Ask meets `ask-requirements.md`. The live status of the work is in
`ask-progress.md`.

## The shape

```
user message
   │
   ▼
AI agent (gpt-oss-120b)   understands, plans, picks tools, writes the reply in its own words
   │  tools (it may use several, in any order, over several steps)
   ├─ search / count / read / thread / files / read_file / show_emails     look things up (exist today)
   ├─ sql        read-only SQL over the whole dataset and the chat's saved results      → a saved result
   ├─ python     sandboxed Python over saved results (statistics, maths, transformations) → results, text, charts
   ├─ collect    every record of a kind, exhaustively, with evidence and coverage        → a saved result
   ├─ read_all   map-reduce over everything in scope (summaries, timelines, reasoning)    → saved notes
   ├─ chart      a chart over a saved result                                              → a chart in the chat
   └─ make_file  Excel/CSV/PDF/Word built by code from saved results and the AI's words  → a file in the chat
   │
   ▼
chat workspace (SQLite, one per chat, inside the session folder)
   every result set (rows + provenance per row and per cell + flags), charts, files, collect coverage
   │
   ▼
answer = the AI's words, with markers that place tables, charts and files
   tables, charts and files are drawn from the workspace, so nothing depends on the AI re-typing data
```

## Principles

- **The AI decides.** Nothing is routed by keywords. There are no fixed question types, schemas, sheet layouts or
  report formats. The tools are generic building blocks.
- **Code computes.** Counts, sums, statistics, joins, grouping, sorting, formulas and file layout are done by SQL
  or Python. The AI never does arithmetic over more than a handful of values by hand.
- **Data stays out of the context window.** Tool results show the AI a preview plus the result's name, size and
  columns. The full data lives in the workspace. The AI gets more through sql or python, never by having rows
  pasted back to it.
- **Evidence travels with data.** Each row of a result set keeps its source references (email ids, or file,
  sheet and row), and so does each cell where they are known. SQL and Python carry references through when the
  query keeps the `_src` column. Derived rows say what they were derived from.
- **Nothing is dropped silently.** Every limit hit (time, size, budget) is recorded and reported, and work can
  continue. Exports split at format limits.
- **The user sees real counts.** Progress shows sources read, records found and work left. "Complete" is never
  claimed without proof. Source coverage and extraction recall are reported separately.
- **Security.**
  - Original files are read-only. SQL runs read-only with an authorizer.
  - Python runs in a separate sandboxed process. It has no network and no credentials, cannot see files outside
    its own folder, and is limited in time and size.
  - Everything sent to the AI is masked (ID numbers) and fenced as untrusted data.
  - Logs carry counts and ids only, never content.

## Memory layers (owner requirement, section 8)

The LLM is stateless. Every request is assembled from these stores, and each store keeps exact data, so no
layer depends on another being a lossless summary. Everything lives in the session folder and is removed with
the session.

| Layer | What it keeps | Where | Exact? |
|---|---|---|---|
| L0 Raw sources | Emails, recipients, attachments (FTS) and files | `mail.db`, `blobs/` (read-only) | Yes |
| L1 Derived data | Attachment text, spreadsheet tables and rows, people and contacts | `index/index.db` (rebuildable) | Yes |
| L2 Verified result sets | Every table any tool produced, with per-row and per-cell provenance and flags, plus lineage | Workspace | Yes |
| L3 Extracted facts | Entities (kind, canonical name, aliases, identifiers) and facts (entity, attribute, value, as-of date, evidence, extractor, verification state). Contradictions are kept side by side, never overwritten | Session memory DB | Yes, with evidence |
| L4 Notes | Summaries written by AI batches (read_all map notes, compacted turns), each linked to the sources it covers. Keyed by content hash and instruction hash for reuse | Session memory DB | No: always backed by L0–L3 |
| L5 Calculations | Every sql or python run: code, input names and content hashes, the output result, stdout and timing. The same code on the same inputs reuses the output | Workspace | Yes |
| L6 Working memory | Per ask: the plan, every tool call with its full result (the AI sees a preview) and step state, so an ask resumes after a crash or "continue" | Workspace | Yes |
| L7 Conversation | Every turn verbatim: question, reply and blocks. The context gets recent turns verbatim and older turns compacted with links; the verbatim text stays retrievable | Workspace | Yes |
| Semantic index | Today: FTS5/BM25 over L0, L1, L3, L4 and L7. Embeddings only if measured to help, with a local model and no external embedding API unless the owner approves | Session | Index only |

**Writes:**
- Every AI batch (collect email batches, read_all map batches, agent reads) writes its findings, with evidence, to
  L2/L3/L4 as soon as it returns.
- Writes are idempotent and keyed by batch, so a retry never duplicates. WAL is on.

**Reads for each turn:**
- A compact memory brief: the workspace catalog, entities named in the message with what is known about them,
  earlier answers and notes that match, and calculations that can be reused.
- A `recall` tool, so the AI can search memory itself.

**Reuse:**
- A collect run with the same spec resumes.
- A note with the same content and instruction hash is reused.
- A calculation with the same code and inputs is reused.
- Facts are shared by every chat of the session.

**Frameworks:** Mem0, Supermemory, Zep/Graphiti, Letta and others are evaluated against this local design for
confidentiality, dependencies and measured benefit (see `ask-progress.md`). They are adopted only with
evidence.

The build stages carry this as follows:
- **Stage 2:** L2, the result sets, with their API (built).
- **Stage 2b (memory stores):** L3, L4, L5, L6 and L7 with their APIs, recall and the memory brief. L5–L7 go in
  the chat's workspace file; L3 and L4 in one session memory file. Stage 2b must be done before stage 4.
- **Stage 4:** collect writes L2/L3 per batch.
- **Stage 6:** wire memory into every turn (brief, recall, immediate writes, reuse).
- **Later stage:** the semantic layer, if measured useful.

## Components

### Data layer (no AI)

- `mail.db`: emails, recipients, attachments and FTS (exists).
- `index/index.db`, VERSION 4: extracted attachment text, people, contacts, and **sheet_tabs / sheet_tables /
  sheet_rows**. Spreadsheets are read row by row, hidden sheets included, by `sheets.py`. Supported: xlsx, xlsm,
  xltx, xltm, xlsb, xls, xlt, ods, ots, fods, csv and tsv; a file is read as what its bytes are, whatever its name.
  One worksheet may hold several tables, changing headers and mixed content. It is split into segments
  (`sheet_tables`): each table with its own header, title and row range, and text blocks for rows outside every
  table. Every non-empty row is in `sheet_rows` with its segment and a role (header, data, summary, note, text).
- **Workspace** (`workspace.py`, stage 2): one SQLite file per chat in the session folder,
  `<session>/chats/<chat id>/workspace.db`. The chat id is the id of the chat's first ask, kept in every ask.
  - `results(id, name, title, columns, n_rows, made_by, parents, created)`, with one table per result set.
    Reserved columns: `_src` (row evidence), `_cells` (per-cell evidence and flags) and `_row`.
  - Catalog views over the dataset for SQL: emails, recipients, attachments, files (extracted text), sheet tables
    (rows with header-named access), people and contacts.

### Tools

- **sql** (stage 2): one SELECT or WITH statement. An authorizer denies every write, ATTACH and PRAGMA, a progress
  handler sets the time limit, and helper functions cover dates, money, names and regex. The full output is saved
  as a result set. The AI gets a masked preview plus column summaries.
- **python** (stage 3): code runs in a child process with:
  - a cleared environment;
  - a fresh working folder holding only the input result sets;
  - resource limits;
  - an audit hook that blocks network, subprocesses, ctypes, and file access outside the folder and the Python
    install;
  - an OS sandbox where available (macOS sandbox-exec; Linux seccomp and Landlock when the kernel allows), with
    the OS layer that was in force recorded on every run.
  It has the standard library (math, statistics, decimal, datetime, collections, csv, json, re, sqlite3 …) and
  helpers `table(name)`, `save_table(name, rows)` and `chart(spec)`. Its output is text (capped for the AI, kept
  whole), new result sets and charts.
- **collect** (stage 4): exhaustive extraction of every record of a kind, used inside Ask whenever the user wants
  a complete set.
  1. Scan the universe.
  2. Map spreadsheet schemas, with the AI looking at headers and samples. Unsure mappings are asked again.
  3. Extract every sheet row by code.
  4. Extract from emails in stateless batches that are persisted and idempotent.
  5. **Adaptive expansion**: the AI's extra queries; related emails (same conversations, same attachments, the
     identity values of records already found); new terms learned from the emails that held records. Repeat
     until a round adds little.
  6. **Re-check rejected sources**: send a random sample of unmatched emails and unused tabs to the extractor and
     estimate the miss rate from it.
  7. **Exhaustive fallback**: when the sample finds misses, process the rest, behind a cost gate with an estimate.
  8. Verify each value against its source.
  9. Resolve duplicates with match keys. Separate events stay apart, conflicts are flagged, and records are never
     merged by name alone.
  10. Fill missing contact details by exact name, with evidence and a flag.
  11. Validate identities and values, and compute coverage.
  The coverage report separates source coverage from estimated recall.
- **read_all** (stage 6): for questions that need everything read, such as "summarize 2025" or "a timeline of
  this project". It maps over batches into persisted notes, never re-sending the running answer, then reduces in
  a hierarchy before the AI writes the final answer. Each attachment is sent once per ask. A cost gate with an
  estimate applies past the automatic budget.
- **chart** (stage 5): a spec (type, x, y, series, title) over a result set. It is drawn in the chat as an
  accessible SVG and embedded in files.
- **make_file** (stage 5): a declarative file spec.
  - Formats: xlsx, csv, pdf, docx.
  - Content: sheets and sections built from result sets, the AI's words, group-by-split into sheets, column
    choice and order, sort and filter, computed columns, validated Excel formulas, totals and summary sheets,
    highlight rules (duplicates, conditions), and charts.
  - Built on the repo's own writers (`xlsx.py`, `pdfdoc.py`, `docxdoc.py`). Text from the dataset is never a
    formula, and sheets split past Excel's row limit.

### Agent and answer (stage 6)

- The SYSTEM prompt describes the assistant and the tools in general terms:
  - use code for numbers;
  - never invent inputs;
  - keep revenue, invoiced, paid, profit and projected apart;
  - cite evidence;
  - report coverage honestly;
  - reuse results already in the workspace;
  - place tables, charts and files with markers.
- Routing: the agent always decides. The Moderate/In depth toggle is gone. Expensive steps return an estimate,
  the AI tells the user, and "continue" resumes.
- Follow-ups: every turn sees the workspace catalog (names, titles, columns, sizes, the question that made each
  one). Asks like "add five columns", "split by company", "compare with the previous result" or "calculate the
  total" work on saved results instead of starting over.
- Answer storage: the AI's words, plus blocks (tables, charts, files) referenced by markers. Every table loads in
  full, page by page. A row click opens that row's own source email. Downloads of the whole answer hold every
  block.

### Front end (stage 7)

- Renders the blocks: full tables with S.No and row click, SVG charts with a table view, and file cards.
- Shows a coverage line and quiet flags on cells (by name / conflict / unverified).
- Shows real-count progress. There is no depth toggle.

### Formats (stage 8)

Measure what remains unreadable in the test mailbox (by type and status). Add readers where a small reader
exists. Optional OCR applies when a `tesseract` binary is present, so the Docker image can add it. Whatever
remains unreadable is reported by count.

## Build order and verification

| Stage | Work | Verified by |
|---|---|---|
| 1 | Spreadsheets: xls/xlsb/ods; segments for several tables, changing headers and mixed content; doctext fixes from the audit; every failing test resolved | Independent verifier: tests and adversarial probes against requirements 1, 5, 7 |
| 2 | Workspace, result sets (L2), catalog views, SQL tool | Verifier: read-only, authorizer escapes, huge results, provenance carried |
| 2b | Session memory stores L3–L7 and their APIs, recall, memory brief | Verifier: persistence per batch, idempotent retry, crash and resume, reuse hits, contradictions kept, isolation, bounded brief |
| 3 | Python sandbox | Verifier: escape attempts (network, files, environment, subprocess, ctypes, bombs) |
| 4 | Collect engine: expansion, rejected-source audit, fallback, recall vs coverage, identity and value checks | Verifier: synthetic ground truth with 170, 1,000 and 10,000 records; no-keyword cases; exact identities and values |
| 5 | Charts and make_file | Verifier: multi-sheet workbooks, formulas, splits, no row loss, injection-safe cells |
| 6 | Agent tools, SYSTEM, answer blocks, workspace reuse, routing, read_all, token fixes | Verifier: scripted AI conversations covering every example kind and follow-up |
| 7 | Front end | Verifier: Playwright on synthetic answers, 10,000 rows, row click, charts |
| 8 | Format coverage | Verifier: real-index measurement (aggregates only) |
| Final | Four or more independent reviews (data loss, security and sandbox, requirements and general-purpose vision, tests), fixes, full suite, offline benchmark on the real index, cost estimate for the one real test | Owner |

Each stage records its result in `ask-progress.md` before the next stage starts.
