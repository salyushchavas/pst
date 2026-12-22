# Ask engine directive (owner-approved 2026-12-21)

The product owner's final directive for the Ask engine, condensed. It supersedes earlier Ask rules where they conflict.

**Later the same day the owner widened the scope (see `ask-requirements.md`, the master copy):** Ask is a general-purpose
AI assistant over the whole dataset; exhaustive extraction is one capability of it. Model-written SQL and Python are now
allowed, but only read-only (SQL) or inside a sandbox (Python). Where this file says otherwise, `ask-requirements.md` wins.

## Objective
A general-purpose, completeness-oriented extraction and query engine over the user's files (first: PST/OST mailboxes;
later PDF, Word, Excel, CSV, HTML, scanned documents, mixed sets, very large datasets). Every correctly identified
matching record is returned, with no silent omission, no artificial result limit and no AI output truncation. No
business domain, expected count or specific question is hard-coded.

## Response architecture (approved change)
- The AI understands the question, decides what information and which fields are needed, and how to present them.
- The backend retrieves and extracts; a session-scoped database keeps every extracted record with field-level evidence.
- A validation step checks completeness and accuracy.
- The chat table and every download are drawn from the saved records (S.No, a row click opens its own source email).
- The AI writes the explanation and summary in its own words; it does not retype the rows.

## Mandatory mechanisms
- Exhaustive source discovery: track the whole source universe in scope (included, excluded, uncertain, unprocessed);
  re-examine uncertain or rejected sources; never finish an exhaustive answer because a step limit was reached.
- Deterministic spreadsheet extraction: every relevant sheet and row read by code, with headers, row numbers and
  sources kept; the AI only maps unfamiliar schemas. Cumulative workbook versions: overlapping rows merged with all
  provenance kept, corrections reconciled, separate events kept apart, conflicts kept, never deduplicated by name alone.
- Persistent, independent extraction batches: each batch saved at once; failed batches retried alone; idempotent writes;
  the running answer is never re-sent to the AI.
- Cross-document enrichment: missing fields filled from other documents with evidence; ambiguous or conflicting values
  shown as such; records never dropped for a missing field; no identity assumed from a matching name alone.
- Independent validation of source coverage, extraction recall, field accuracy, entity resolution and output
  completeness. Source coverage is never presented as proof of semantic recall.
- Unlimited logical results: disk-backed results, pagination and exports; formats with physical limits are split.
- Honest reporting: never claim 100% semantic extraction; report unreadable sources and incomplete processing.
- Token economy: global de-duplication, structured row processing, local filtering, selective AI use, adaptive batches.
- Automatic routing: staff do not choose Moderate or In depth; expensive work shows an estimate and follows the cost
  policy; scope is never silently reduced.
- Security: session isolation, read-only originals, minimal data to the AI provider, document text treated as untrusted
  data, model-written SQL read-only and Python only in the sandbox, no confidential content in logs.

## Constraints
Keep the stack (Python, FastAPI, vanilla JS, SQLite/FTS5, pypff, Groq gpt-oss-120b, Railway, desktop app). No large
frameworks (LOTUS, DocETL, Elasticsearch …) without a measured benefit; their ideas are references only. No paid
services, no production deploy and no Groq spend above an approved limit without the owner's OK.

## Order of work
1 audit and baseline; 2 spreadsheet extraction and persistent results; 3 exhaustive enumeration, batches and complete
delivery; 4 field evidence, enrichment and reconciliation; 5 validation and batch recovery; 6 token optimisation;
7 automatic routing; 8 real benchmarks; 9 semantic search and model cascading where justified; 10 more formats and
larger datasets.

## Acceptance checklist
No readable source silently skipped; every known structured record recovered; relevant information found inside email
text; no top-K limit on exhaustive queries; missing contact fields never remove a record; different people never merged;
every record keeps its evidence; failed batches recover without loss; every verified record in the chat table; Excel and
CSV hold the complete set; no invented values; time and API cost measured.
