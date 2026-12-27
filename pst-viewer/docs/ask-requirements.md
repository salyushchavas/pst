# Ask: the owner's requirements (master copy)

This is the single place where every requirement for Ask is kept, so nothing is lost between work sessions.
It combines the owner's approvals and directives of 2026-12-21, in the order they were given. Where they
disagree, the later one wins. The condensed directive in `engine-directive.md` is still valid except where
section 3 changes it. How we build this is in `ask-architecture.md`, and where the work stands is in
`ask-progress.md`.

## 1. What Ask is

**Ask is a general-purpose AI assistant that can see the user's whole dataset. It is not a data-extraction tool
with a chatbot added on.**

The user uploads any supported dataset (PST/OST today, with PDF, Excel, Word, CSV and documents planned) of any
size, from 1 MB to 100 GB. They then ask anything in natural language, as they would ask ChatGPT, and get
whatever output they asked for: an answer, a calculation, a table, a chart, an Excel workbook, a PDF or a Word
document.

- Users can ask any question, give any instruction, request calculations or transformations, change earlier
  results, and ask for new documents. Questions that need no table or structured extraction are just as valid.
- Nothing is pre-defined. There are no question categories, fixed output schemas, hard-coded business logic,
  fixed worksheets or report formats, and no staffing-specific (or other domain-specific) limits. The design
  must handle requests the developer never thought of.
- The AI decides, for each request, which operations to run, the output's structure, the relationships to use
  and the presentation format. A simple question may need one lookup. A maths question may need SQL and Python.
  A full report may need exhaustive extraction, several joins, calculations and a generated file. A
  conversation may combine all of these.
- **Exhaustive record extraction is only one capability of Ask. It is not the whole product.** Placement
  extraction is used only as a benchmark.
- The user never has to know about file formats, databases, query languages, processing methods or AI context
  limits.

### Example requests

These illustrate the range. They are not a list of supported questions.

| Kind | Example |
|---|---|
| Financial analysis | How much money did we generate in 2025? |
| Mathematics | Calculate the average, median, percentage growth and profit margin. |
| Accounting | How much money is outstanding from each client? |
| Data extraction | Give me every person with their contact details. |
| General question | What exactly happened between these two companies? |
| Addresses | Organize all addresses by city, state and country. |
| Comparison | Compare our business performance over the last three years. |
| Relationships | Which vendors worked with which clients? |
| Organization | Organize everything by company, year and category. |
| Excel generation | Create a workbook with separate sheets for every client. |
| Formatting | Rearrange the columns and highlight duplicate values. |
| Modification | Remove these columns and combine these two tables. |
| Summarization | Summarize the entire business activity during 2025. |
| Statistics | Identify trends, patterns, correlations and anomalies. |
| Investigation | Find inconsistencies between invoices and agreed rates. |
| Timeline | Create a chronological history of this project. |
| Charts | Show monthly revenue in a bar chart. |
| Document creation | Prepare a professional business report using this information. |
| Forecasting | Estimate next year's revenue based on historical data. |
| Follow-up | Take the previous result, add five columns and reorganize it. |
| Custom calculation | Apply this formula to every matching record. |
| Data cleaning | Standardize names, dates, phone numbers and addresses. |
| Reasoning | Explain why our revenue declined during a particular period. |
| Anything else | Any combination of the above, including requests nobody anticipated. |

These are also valid follow-ups: "add more columns", "organize this differently", "separate this into several
Excel sheets", "group these by company", "combine information from different documents", "compare this with
the previous result", "find more information about every person", "generate a completely different report from
the same data", "calculate the total from those records", "find the missing information", "explain the results
differently".

## 2. Capabilities the system must combine

1. General-purpose conversational AI.
2. Universal document understanding.
3. Intelligent retrieval.
4. Exhaustive extraction.
5. Dynamic query planning.
6. Semantic query processing.
7. **Sandboxed computation (Python and SQL, with maths and data libraries), similar in principle to ChatGPT's
   data analysis.**
8. Mathematical and statistical processing.
9. Result storage for the whole session.
10. Integration of information across documents.
11. Data transformation and organization.
12. Independent validation.
13. Dynamic artifact generation (Excel with any number of sheets, formulas, summary sheets and charts; PDF;
    Word; CSV; charts in the chat).
14. Complete result delivery.

### Computation

- The AI must not be limited to search, read and extraction tools. It writes and runs validated operations in
  Python and SQL, inside a sandbox.
- The LLM never does large calculations by hand. Deterministic code computes the numbers.
- For a question like "how much money did we generate", the system:
  1. understands what is being asked;
  2. finds the records that matter;
  3. retrieves all of them;
  4. reconciles duplicates and conflicts;
  5. picks the right calculation;
  6. runs it in code;
  7. validates the result;
  8. explains the answer with evidence.
- Missing inputs are never invented. Revenue, invoiced amounts, payments received, profit and projected income
  are kept distinct. Values the data does not support are never calculated.
- The sandbox cannot reach the file system beyond what it is given, the network, credentials, or other users'
  data.

### Generated files

- Files are generated by code from the verified data. The LLM never re-types every cell.
- Structure, layout, calculations and formatting follow the user's instructions. Examples: 20 worksheets, one
  sheet per company, calculated columns, formulas over thousands of rows, a summary sheet, charts, several
  documents combined into one report, a PDF of selected information, a Word document with analysis and tables,
  or an earlier report reorganized.

### Conversation

- Context is kept for the whole session. Users can refer to earlier answers and ask for changes naturally.
- Follow-ups reuse verified data and earlier result sets instead of processing the whole dataset again.
- Source data is never changed. Transformations are derived results unless the user explicitly authorizes a
  change.

## 3. Additional requirements (owner, 2026-12-21, after stage 1)

1. Support the legacy `.xls` files (20 in the test mailbox). Readable business information must never go
   unprocessed only because of its format.
2. The first keyword search will not find every relevant email. Use adaptive search expansion, re-check a
   sample of rejected sources, and fall back to an exhaustive pass when needed.
3. 100% source coverage does not mean 100% extraction recall. Report them separately.
4. Validate actual record identities and field values, not only counts.
5. Spreadsheet schema detection handles several tables in one worksheet, headers that change, and mixed
   content.
6. Every genuine record survives de-duplication, enrichment, pagination and export.
7. A stage is complete only when its failing tests are resolved.
8. The engine is domain-independent.
9. Continue through every stage, test, independent review and fix without asking for routine approvals.
10. Keep the complete requirements and the progress in project documentation (this file, `ask-architecture.md`
    and `ask-progress.md`).

Also: the Groq API key is read only from a secure environment variable, and the $0.10 limit for the one
approved real test applies.

## 8. Memory (owner, 2026-12-21)

Build a persistent memory for each session, the way stateful agent systems such as Supermemory and Mem0 do, but
as our own local implementation.

- **The Groq API is not the application's memory.** Every request is built from our own stores. Nothing that was
  found exists only in the LLM's context window or in repeated summaries.
- Keep separate layers for:
  - raw source data;
  - semantic knowledge;
  - working memory;
  - conversation history;
  - extracted facts;
  - verified result sets;
  - previous calculations.
- **Every batch saves its findings immediately.**
- Later questions reuse information already processed, verified records and earlier calculations wherever they
  apply.
- **A lossy summary is never the only representation of source information.** Exact records stay in SQLite.
  Semantic memory is an extra intelligence layer on top of deterministic storage, never a replacement for it.
- External memory frameworks are evaluated, and adopted only if they give a measurable advantage over the local
  implementation and meet the confidentiality requirements.

## 4. The earlier approval, still in force

- The approved response architecture: the AI understands the question and decides which information, fields and
  presentation it needs. The backend retrieves, extracts and verifies. A database stores every matching record.
  The front end draws the full table from that verified result set. The AI writes the explanation and summary in
  its own words. Every record is in the table and in every download. The AI does not type the rows.
- The 14 points:
  1. Keep all current functionality.
  2. The engine is generic.
  3. No hard-coded expected counts.
  4. No artificial output limits.
  5. No silent omission.
  6. Evidence for every field.
  7. Records are kept when fields are missing.
  8. Separate events are kept separate.
  9. Automatic routing, exhaustive processing, accumulation that persists, and independent completeness
     checks.
  10. Uncertain and rejected sources are re-examined.
  11. Tokens are saved through global de-duplication, independent batches and accumulation in the database.
  12. No unnecessary frameworks.
  13. Future formats are supported.
  14. Complete semantic extraction is never claimed just because every source was processed.
- From the final directive (condensed in `engine-directive.md`):
  - Coverage is tracked for every source as included, excluded, uncertain or unprocessed.
  - Spreadsheet extraction is deterministic. Cumulative versions keep their history, and records are never
    de-duplicated by name alone.
  - Batches are persistent and idempotent, and the running answer is never sent again.
  - Enrichment across documents carries evidence.
  - Validation is independent.
  - Results have no limit, and exports are split where a format has a limit.
  - Reporting is honest.
  - Token economy.
  - Verified facts are reused within the session.
  - Routing is automatic, with no Moderate/In depth choice. Expensive work shows an estimate first.
  - Progress shows real counts and no fake percentages.
- Security:
  - Sessions are isolated.
  - Original files are read-only.
  - As little as possible goes to the AI provider, and ID numbers are masked.
  - Document text is treated as untrusted data.
  - Model-written code and SQL run only in the sandbox and under validation.
  - Logs never hold confidential content.
- Tests use synthetic data with 170, 1,000 and 10,000 records, hard cases with no keywords, and comparison of
  exact identities and values.

## 5. Standing product rules (from earlier decisions)

- The full-screen chat with the crocodile avatar. The AI's reply is shown exactly as it wrote it, and it never
  refuses. Any output format is available, including PDF. The AI-usage bar stays, and history is kept.
- Tables have S.No first. Clicking a row opens only that row's own email, in a new tab. There is no "Sources"
  list under answers and no "Temporary" badge. There is no explainer text.
- Every row of a table stands in the chat, and "Open full table" over it opens the whole table in a window of its own (asked for again on
  2026-12-25, after it had been removed on request).
- An answer reads like a reply from a capable colleague, not like a report from a database (2026-12-25): the answer first, as long and in the shape the
  question needs, no fixed structure, no opening about records or searches, nothing said twice, no recap. Downloads stand back unless a file was asked for.
- When the AI cannot tell what the user wants, and only then ("u should not ask everytime", owner, 2026-12-24), it says the request back as a
  clear prompt and asks "do you want this?" in the chat. A yes sends it; anything else is the correction. A clear request is answered at once. Plain
  chat text like ChatGPT: no cards, forms, tick boxes or lists of ready requests ("i want like gpt styles").

## 6. Limits on the build

- No production deploy, no push, no new paid services and no Groq spend without the owner's OK.
- One controlled real Groq benchmark is approved at an estimated cost of $0.10 or less, with masking and ZDR on.
  Ask the owner before going above that.
- Keep the stack: Python, FastAPI, vanilla JS, SQLite/FTS5, pypff, Groq gpt-oss-120b, Railway and the desktop
  app. Add a dependency only when it is necessary and small, for example a reader for a file format.
- Private test mailboxes never leave the machine. Their names never go into code, tests, docs or logs.

## 7. The objective that cannot be traded away

The user experiences ChatGPT working over their entire dataset, whatever its size. Accuracy and extraction
recall are as high as can be achieved. Source references are kept, and incomplete processing is reported
honestly. Verified records are never omitted silently because of context limits, output limits or application
limits. Perfect interpretation of arbitrary unstructured data is never promised, and nothing is calculated
without supporting data.
