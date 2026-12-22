# External memory frameworks for Ask: evaluation and recommendation

*Checked 2026-12-21/22 against primary sources. "Verified" means I opened the cited source in this pass. "Vendor claim" means the vendor says it and nobody independent has reproduced it.*

## 1. Bottom line

- **No external memory framework meets both of the owner's conditions.** The owner asked for a measurable advantage over our local design and for confidentiality. Every candidate fails one or both.
  - **Confidentiality.** Some candidates are cloud services: Supermemory platform, Zep, Mem0 Platform. Others are closed binaries we cannot audit: Supermemory local. Memori sends conversation content to its own servers even in "bring your own database" mode. Mem0, Graphiti and Cognee send telemetry by default.
  - **Measurable advantage.** Every published gain is on chat-memory benchmarks (LoCoMo, LongMemEval, BEAM). None is on mailbox retrieval, counting or aggregation. The few controlled independent studies find these systems roughly equal to, or worse than, plain retrieval.
- **Extraction-based frameworks add paid Groq calls on every write.** That covers Mem0, Graphiti, Cognee and Hindsight. They also push the whole corpus through the LLM, which fights our rule of sending only masked text and as little of it as possible.
- **Recommendation: keep the planned SQLite L0–L7 design as the system of record and borrow specific ideas.**
  - Four-timestamp facts.
  - Typed fact relations.
  - Facts and notes indexed as extra FTS5 keys.
  - Exact-ID forgetting.
  - An ingestion queue.
- **A local semantic layer is optional.** Ship one only if the measurement plan in section 6 shows a pre-registered gain. If it does, the only stack that fits our size and offline rules is model2vec-rs + numpy + an int8 static model, with vectors kept in SQLite.

## 2. Corrections to the research notes

I re-opened the cited sources. Most decisive claims held. These did not, or needed tightening:

| Claim in the notes | What the source actually says |
|---|---|
| ONNX Runtime sends telemetry through 1DS on Linux, macOS **and Windows** | 1DS is used on "supported Linux architectures, macOS, Android, and iOS". Windows uses ETW instead. "Telemetry is turned ON by default in the official builds"; `ORT_DISABLE_TELEMETRY=1` turns it off ([Privacy.md](https://raw.githubusercontent.com/microsoft/onnxruntime/main/docs/Privacy.md)). The conclusion is unchanged: set the env var before import. |
| Memori posts "messages, summary **and system prompt**" | The payload carries `messages`, `summary` and a `meta` block. `system_prompt` is accepted by the builder but **not sent** ([_augmentation.py](https://raw.githubusercontent.com/MemoriLabs/Memori/main/memori/memory/augmentation/augmentations/memori/_augmentation.py)). The endpoint is `https://api.memorilabs.ai/v1/sdk/augmentation`, and an API key is hard-coded ([_network.py](https://github.com/MemoriLabs/Memori/blob/main/memori/_network.py)). The verdict is unchanged: conversation content leaves the machine. |
| Supermemory local: telemetry and update check "ON by default" | The docs say "Supermemory collects telemetry. You can disable it with `SUPERMEMORY_DISABLE_TELEMETRY=1`" ([configuration.mdx](https://raw.githubusercontent.com/supermemoryai/supermemory/main/apps/docs/self-hosting/configuration.mdx)), so it is on unless disabled. No default is documented for the update check; only the Docker image sets `SUPERMEMORY_NO_UPDATE_CHECK`. The telemetry payload is not documented. |
| Hindsight licence: MIT | The repo [LICENSE](https://raw.githubusercontent.com/vectorize-io/hindsight/main/LICENSE) is MIT ("Copyright (c) 2025 Vectorize AI, Inc."), and so is the PyPI `license_expression`. However, the PyPI long description says "Apache 2.0" ([PyPI](https://pypi.org/pypi/hindsight-api/json)). Treat the LICENSE file as authoritative. Both licences are permissive. |
| Graphiti: a separate per-edge "dedupe" LLM step | In current `add_episode`, edge dedupe and invalidation sit inside `resolve_extracted_edges`. There are also an entity-subtype classification step and an attribute/summary step ([graphiti.py](https://raw.githubusercontent.com/getzep/graphiti/main/graphiti_core/graphiti.py)). The cost conclusion (several LLM calls per episode) still holds. The "6–10 calls" figure is a third-party estimate. |
| Groq has no embeddings endpoint | Confirmed: the [API reference](https://console.groq.com/docs/api-reference) lists chat, responses, audio, models, batches, files and fine-tuning (closed beta), with no `/embeddings`. Caveat: the page was truncated at the very end. |
| Letta "Cloud is the default" | That line is in the [letta-code README](https://raw.githubusercontent.com/letta-ai/letta-code/main/README.md), not in the letta README. The [letta README](https://raw.githubusercontent.com/letta-ai/letta/main/README.md) only says the archive branch "contains the retired Letta V1 API server". |
| Zep CE deprecation notice | The [help.getzep.com notice](https://help.getzep.com/ce-deprecation-notice) returned 404 when fetched directly. Search results quote it ("deprecated and no longer supported"). [getzep/zep](https://github.com/getzep/zep) now describes itself as examples and integrations for Zep Cloud. |

Confirmed as stated:

- **Supermemory**
  - The repo is MIT ([LICENSE](https://raw.githubusercontent.com/supermemoryai/supermemory/main/LICENSE)).
  - The local server binary "is built from a separate, non-public codebase" and is free within a "lite license limit of 10,000 stored documents" ([overview](https://raw.githubusercontent.com/supermemoryai/supermemory/main/apps/docs/self-hosting/overview.mdx)). The [pricing page](https://supermemory.ai/pricing) says it "is not open source".
  - PDFs need `GEMINI_API_KEY`, and URLs go to Firecrawl.
  - Snapshots are "a full dump, taken every 10 seconds… not configurable".
  - "Native Windows remains on 0.0.8" ([release](https://github.com/supermemoryai/supermemory/releases/tag/server-v0.0.9)).
  - Issue [#1787](https://github.com/supermemoryai/supermemory/issues/1787) was closed by the Linear bot on 2026-11-09 as "not planned", with no human reply.
- **Mem0**
  - Telemetry: `MEM0_TELEMETRY` defaults to `"True"`, sends to `https://us.i.posthog.com`, with a default sample rate of 0.1 ([telemetry.py](https://raw.githubusercontent.com/mem0ai/mem0/main/mem0/memory/telemetry.py)).
  - Writes: one LLM call per `add()` (`# Phase 2: LLM extraction (single call)`). Writes are ADD-only. `infer=False` makes no LLM call ([main.py](https://raw.githubusercontent.com/mem0ai/mem0/main/mem0/memory/main.py)).
  - Required dependencies are httpx, openai, posthog, protobuf, pydantic, pytz, qdrant-client and sqlalchemy. Licence Apache-2.0 ([PyPI](https://pypi.org/pypi/mem0ai/json)).
  - README benchmark scores "reflect Mem0's managed platform, which includes proprietary optimizations not available in the open-source SDK" ([README](https://raw.githubusercontent.com/mem0ai/mem0/main/README.md)).
- **Graphiti**
  - Defaults: `OpenAIClient()`, `OpenAIEmbedder()` and `OpenAIRerankerClient()` when none are passed ([graphiti.py](https://raw.githubusercontent.com/getzep/graphiti/main/graphiti_core/graphiti.py)).
  - Telemetry is opt-out: `GRAPHITI_TELEMETRY_ENABLED=false` turns it off. For Groq, use `OpenAIGenericClient` with Groq's base URL ([README](https://raw.githubusercontent.com/getzep/graphiti/main/README.md)).
  - Version 1.0.1, Apache-2.0; required dependencies include `neo4j` and `posthog` ([PyPI](https://pypi.org/pypi/graphiti-core/json)).
- **Cognee**
  - Telemetry: `send_telemetry` exits early only if `TELEMETRY_DISABLED` is set or `ENV` is test or dev. The proxy is `https://test.prometh.ai` ([utils.py](https://raw.githubusercontent.com/topoteretes/cognee/main/cognee/shared/utils.py)). The template sets `ENV="local"` and leaves `TELEMETRY_DISABLED` commented out ([.env.template](https://raw.githubusercontent.com/topoteretes/cognee/main/.env.template)).
  - 54 required dependencies, including lancedb, pylance, litellm, onnxruntime and pandas ([PyPI](https://pypi.org/pypi/cognee/json)).
  - One LLM call per chunk by default ([cognify docs](https://docs.cognee.ai/core-concepts/main-operations/cognify)).
- **LangMem:** last release 0.0.30, uploaded 2025-10-27; MIT; pulls in langchain, langgraph and langsmith ([PyPI](https://pypi.org/pypi/langmem/json)).
- **Basic Memory:** AGPL-3.0-or-later, Python ≥3.12; pyright and pytest plugins are runtime dependencies ([PyPI](https://pypi.org/pypi/basic-memory/json)).
- **Hindsight**
  - Embedded `pg0` Postgres is the default database ([configuration](https://hindsight.ai/oss/developer/configuration)).
  - Default models are local: `BAAI/bge-small-en-v1.5` (downloaded from Hugging Face on first start) and `hindsight-ai/hs-rerank-1` ([models](https://hindsight.ai/oss/developer/models)).
- **sqlite-vec:** latest stable is v0.1.9; v0.1.10 is alpha only ([releases](https://github.com/asg017/sqlite-vec/releases)). MIT or Apache-2.0, no declared dependencies ([PyPI](https://pypi.org/pypi/sqlite-vec/json)).
- **fastembed:** `os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")` ([\_\_init\_\_.py](https://raw.githubusercontent.com/qdrant/fastembed/main/fastembed/__init__.py)).
- **Benchmark provenance**
  - Supermemory's LongMemEval-S 94.0% used Claude Sonnet 5.5 answering and a gpt-4o judge. Prompts were tuned on 31 questions (94.2% without them). Sessions went "through the public API", meaning the hosted platform ([run page](https://supermemory.ai/research/runs/longmemeval.md)).
  - The MemOS paper v4 ran every system on GPT-4o-mini ([Tables 3–4](https://arxiv.org/html/2507.03724v4)). LoCoMo LLM-judge: Supermemory 55.34, Mem0 64.57, Zep 59.22, Memobase 72.01, MemOS 75.80. LongMemEval: 58.4, 66.4, 63.8, 72.4, 77.8. MemOS is MemTensor's own system ([repo](https://github.com/MemTensor/MemOS)), so these are competitor-run numbers.
  - MemDelta: "Mem0 beats MiniLM-RAG by +11pp but loses to cloud-RAG by 1.2pp", and swapping only the embedder moves accuracy +6.2pp ([arXiv 2606.29914](https://arxiv.org/abs/2606.29914); single author, no affiliation listed).
  - MemDerive: "On derived state, every memory system falls behind simple BM25 retrieval" ([arXiv 2610.25373](https://arxiv.org/abs/2610.25373)).
- **Local pilot:** I reran the FTS5 part of the EnronQA pilot and got R@5 **0.951** on 1,254 original questions and **0.939** on 1,254 rephrased ones, over 1,257 emails. That matches the reported figures. I did not rerun the dense or sparse rows.

Not re-verified in this pass (taken from the researchers and labelled as theirs):

- Wheel and installed sizes.
- Relate maturity.
- The LoCoMo audit.
- Model2Vec and shimmer vendor tables.
- The sqlite-vec latency measurements, which were taken on a heavily loaded machine.
- The Letta LoCoMo figure, which comes from a summary because letta.com was blocked.

## 3. Comparison table

"Extra LLM calls" means paid Groq calls added per write or ingest, beyond answering.

| Framework | What it is | Licence | Fully offline? | Dependencies / size | Extra LLM calls | Lossy / exact | Fit |
|---|---|---|---|---|---|---|---|
| Supermemory platform | Hosted memory/RAG API | Repo MIT, SDKs Apache-2.0, engine proprietary | No (cloud) | Thin client | Done by vendor models on vendor servers | Chunks exact; memories lossy | **Reject** |
| Supermemory local | Closed self-hosted server binary | Proprietary; free up to 10,000 documents | Partly: telemetry on unless disabled; Gemini for PDFs; Firecrawl for URLs; cannot be audited | 270–312 MB binary (researcher), separate process, ~1.6 GB RAM baseline (docs example) | Per document (extraction) | Chunks exact; memories lossy; contradictions resolved to latest | **Reject** |
| Mem0 OSS | Library: LLM fact extraction into a vector store | Apache-2.0 | Possible with config; PostHog telemetry on by default | qdrant-client, posthog, openai, sqlalchemy; second store outside our SQLite | 1 per `add()` (0 with `infer=False`) | Lossy (rewritten facts); ADD-only | **Reject; borrow ideas** |
| Graphiti | Temporal knowledge-graph framework | Apache-2.0 | Possible; OpenAI defaults for all three models; telemetry opt-out | Needs a graph DB (Neo4j, FalkorDB, Neptune, or embedded Relate); torch for local models | Several per episode, growing with facts | Episodes exact; entities and edges lossy; bi-temporal | **Reject; borrow temporal model** |
| Zep | Managed service built on Graphiti | Proprietary; CE deprecated | No | Client only | Vendor-side | As Graphiti | **Reject** |
| Letta / Letta Code | Stateful agent runtime (Node/TS) | Apache-2.0 | Partly; Cloud is the default | Node runtime; old server needed Postgres + pgvector | Agent memory-edit steps plus background "dreaming" | Lossy curated memory | **Reject; borrow ideas** |
| LangMem | LangChain memory tools | MIT | Possible | Full LangChain/LangGraph stack; no release since 2025-10 | ≥1 per manager run | Lossy; LLM overwrites and deletes | **Reject** |
| Cognee | Graph + vector memory SDK | Apache-2.0 | Possible; telemetry on by default; search history logged by default | 54 required dependencies (lancedb, pylance, litellm, onnxruntime…), several hundred MB | 1 per chunk (2 with LLM summaries) | Chunks exact; graph lossy | **Reject; borrow ideas** |
| Hindsight | Memory server (retain, recall, reflect) | MIT | Possible (local embedder and reranker); telemetry not audited | ~57 dependencies; embedded Postgres; separate server | 1 per retained item plus consolidation | Lossy facts (README mentions "exact quotes" as evidence) | **Reject; borrow retrieval design** |
| Memori | LLM-client wrapper with a "bring your own DB" mode | Apache-2.0 | **No**: messages go to api.memorilabs.ai | faiss, grpcio, botocore… | Vendor-side | Lossy | **Reject** |
| MemOS | "Memory OS" server and Node plugins | Apache-2.0 | Server needs Neo4j and Qdrant | Heavy | Per write | Lossy | **Reject** |
| MemMachine | Memory server, keeps verbatim episodes | Apache-2.0 | Needs Neo4j | Heavy server | Profile extraction | Episodes exact | **Reject; borrow ideas** |
| Basic Memory | Markdown-notes MCP server | AGPL-3.0+ | Local-first | ~40 dependencies, Python ≥3.12 | None (it is a tool server) | Exact notes | **Reject** (AGPL, wrong shape) |
| FTS5 BM25 (built in) | Lexical index we already use | Public domain | Yes | 0 MB | 0 | Exact | **Keep as primary** |
| sqlite-vec | SQLite vector extension | MIT or Apache-2.0 | Yes | ~0.2 MB, no dependencies | 0 | Vectors lossy; records untouched | **Optional, if the test passes** |
| model2vec-rs + int8 static model | Static embeddings, no transformer at runtime | MIT | Yes (bundled model folder) | ~32 MB env incl. numpy; ~8 MB int8 model | 0 | Vectors lossy | **Optional, if the test passes** |
| fastembed / ONNX transformer embedders | ONNX Runtime embedders | Apache-2.0 / MIT | Yes after download; ONNX Runtime telemetry on by default | ~126–148 MB env plus 23–133 MB model | 0 | Vectors lossy | **Eval harness only** |
| sentence-transformers | Reference embedding library | Apache-2.0 | Yes | torch (hundreds of MB to GBs) | 0 | Lossy | **Reject** |
| Groq embeddings / any external embedding API | — | — | No | — | — | — | **Reject** (no endpoint; would send unmasked text) |

## 4. Framework by framework

### Supermemory (platform and local server)

**Verified**
- The public repo is MIT ([LICENSE](https://raw.githubusercontent.com/supermemoryai/supermemory/main/LICENSE)). It holds docs, the web app, SDKs and wrappers, an MCP proxy and a graph widget. The memory engine is not in it.
- The local server "is built from a separate, non-public codebase". It is free up to "10,000 stored documents" ([overview](https://raw.githubusercontent.com/supermemoryai/supermemory/main/apps/docs/self-hosting/overview.mdx)), and the [pricing page](https://supermemory.ai/pricing) says it "is not open source". Air-gapped deployment is Enterprise-only.
- Data that leaves, or needs an outside service:
  - The LLM is ours to supply (Groq is supported). Document text goes to it unmasked unless we mask before ingesting.
  - Telemetry is on until `SUPERMEMORY_DISABLE_TELEMETRY=1`.
  - PDFs need `GEMINI_API_KEY`.
  - URLs go to Firecrawl.
- Local embeddings default to `Xenova/bge-base-en-v1.5`.
- Storage is an opaque snapshot, fully rewritten "every 10 seconds while writes continue" ([configuration](https://raw.githubusercontent.com/supermemoryai/supermemory/main/apps/docs/self-hosting/configuration.mdx)).
- v0.0.9 notes: "Localhost requests now require the key", and "Native Windows remains on 0.0.8" ([release](https://github.com/supermemoryai/supermemory/releases/tag/server-v0.0.9)).

**Vendor claims**
- "#1 on LongMemEval, LoCoMo, ConvoMem" ([README](https://raw.githubusercontent.com/supermemoryai/supermemory/main/README.md)).
- LongMemEval-S 94.0% on the hosted platform with Claude Sonnet 5.5 answering, prompts tuned on 31 test questions ([run](https://supermemory.ai/research/runs/longmemeval.md)).
- The 95%/97% headline figures are retrieval Recall@k, not answer accuracy.
- No numbers are published for the self-hosted binary.

**Independent or competitor**
- The MemOS paper (GPT-4o-mini): LoCoMo 55.34, LongMemEval 58.4. Both are below Mem0, Zep and Memobase in the same run ([arXiv 2507.03724v4](https://arxiv.org/html/2507.03724v4)).
- A user reported a local crash after about 3 hours on 6 questions; the issue was closed by a bot with no reply ([#1787](https://github.com/supermemoryai/supermemory/issues/1787)).

**Fit:** fails confidentiality (closed and unauditable; telemetry; Gemini; Firecrawl). The 10,000-document cap is far below a mailbox. It is single-org, its store is opaque, and it resolves contradictions toward the latest fact. Reject.

### Mem0 (OSS library)

**Verified**
- Apache-2.0, version 2.2.1 ([PyPI](https://pypi.org/pypi/mem0ai/json)).
- `add()` makes one LLM extraction call with `response_format=json_object`. Writes are ADD-only, with no LLM UPDATE or DELETE. `infer=False` stores messages verbatim with no LLM call ([main.py](https://raw.githubusercontent.com/mem0ai/mem0/main/mem0/memory/main.py)).
- Telemetry defaults to on and goes to PostHog ([telemetry.py](https://raw.githubusercontent.com/mem0ai/mem0/main/mem0/memory/telemetry.py)).
- `posthog` and `qdrant-client` are hard dependencies.
- No sqlite-vec backend (researcher, from [vector_stores](https://github.com/mem0ai/mem0/tree/main/mem0/vector_stores)), so vectors would sit in a second store.

**Vendor claims**
- LoCoMo 92.5 and LongMemEval 94.4, for the managed platform only ([README](https://raw.githubusercontent.com/mem0ai/mem0/main/README.md)).
- The 2025 paper (GPT-4o-mini) has full-context at 72.90, above Mem0's 66.88 ([arXiv 2504.19413](https://arxiv.org/abs/2504.19413)).

**Independent**
- MemDelta: about equal to verbatim RAG with a good embedder, at higher cost ([arXiv 2606.29914](https://arxiv.org/abs/2606.29914)).

**Fit:** one paid call per write over a 1 MB–100 GB corpus, lossy rewritten facts, telemetry, a second store, and no measured edge on our task. Reject; borrow ideas.

### Graphiti (and Zep)

**Verified**
- Apache-2.0, version 1.0.1 ([PyPI](https://pypi.org/pypi/graphiti-core/json)).
- OpenAI is used for the LLM, embedder and reranker unless all three are replaced ([graphiti.py](https://raw.githubusercontent.com/getzep/graphiti/main/graphiti_core/graphiti.py)).
- The write path runs node extraction, subtype classification, node resolution, edge extraction, edge resolution and invalidation, then attributes and summaries.
- Telemetry is opt-out. Supported graph DBs are Neo4j, FalkorDB, Neptune and embedded Relate. Groq works through `OpenAIGenericClient`. The README warns that non-structured-output providers "may result in incorrect output schemas and ingestion failures" ([README](https://raw.githubusercontent.com/getzep/graphiti/main/README.md)).
- Zep CE is deprecated (per search results quoting [help.getzep.com](https://help.getzep.com/ce-deprecation-notice)). [getzep/zep](https://github.com/getzep/zep) now holds examples and integrations.

**Vendor claims**
- Zep paper: LongMemEval 71.2 vs 60.2 full-context with gpt-4o, including regressions on some categories ([arXiv 2501.13956](https://arxiv.org/abs/2501.13956)).
- Zep's LoCoMo score was corrected after a denominator dispute ([zep-papers#5](https://github.com/getzep/zep-papers/issues/5)).

**Fit:** several Groq calls per email, a graph DB to run, and torch for local models. Its useful part, the bi-temporal fact model, is four columns in SQLite. Reject; borrow.

### Letta / Letta Code

**Verified**
- Apache-2.0. The Python V1 server is retired to the archive branch ([letta README](https://raw.githubusercontent.com/letta-ai/letta/main/README.md)).
- Development continues in letta-code, a Node-based harness where "Letta Cloud is the default" ([letta-code README](https://raw.githubusercontent.com/letta-ai/letta-code/main/README.md)).

**Vendor claims**
- A filesystem-only agent scored 74.0% on LoCoMo. This comes via a [summary](https://signals.aktagon.com/articles/2026/02/benchmarking-ai-agent-memory-is-a-filesystem-all-you-need/); the primary page was blocked for us.

**Fit:** it would replace our agent loop, it is Node, and it is cloud-first. Reject. Its own result supports our approach of exact records plus a recall tool.

### LangMem

**Verified**
- MIT, last release 0.0.30 on 2025-10-27.
- Requires langchain, langgraph and langsmith ([PyPI](https://pypi.org/pypi/langmem/json)).
- An LLM memory manager extracts, updates and removes memories ([docs](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/)).

**Competitor-measured:** LoCoMo 58.10 in Mem0's paper ([arXiv 2504.19413](https://arxiv.org/html/2504.19413)).

**Fit:** stale, heavy stack, lossy overwrites. Reject.

### Cognee

**Verified**
- Apache-2.0, version 1.6.17, 54 required dependencies ([PyPI](https://pypi.org/pypi/cognee/json)).
- One LLM call per chunk for graph extraction; summaries make no LLM call by default ([cognify](https://docs.cognee.ai/core-concepts/main-operations/cognify)).
- Telemetry is on unless `TELEMETRY_DISABLED` is set ([utils.py](https://raw.githubusercontent.com/topoteretes/cognee/main/cognee/shared/utils.py)). It logs search history by default ([.env.template](https://raw.githubusercontent.com/topoteretes/cognee/main/.env.template)).

**Vendor claims:** BEAM figures from small samples ([REPORT](https://github.com/topoteretes/cognee/blob/main/cognee/eval_framework/beam/REPORT.md)).

**Fit:** largest install, telemetry, per-chunk LLM cost. Reject; borrow ideas.

### Hindsight

**Verified**
- MIT ([LICENSE](https://raw.githubusercontent.com/vectorize-io/hindsight/main/LICENSE)).
- Embedded `pg0` Postgres by default ([configuration](https://hindsight.ai/oss/developer/configuration)).
- Local bge-small embedder and hs-rerank-1 reranker ([models](https://hindsight.ai/oss/developer/models)).
- Groq is a listed provider. Retain "uses an LLM to extract key facts…" ([README](https://raw.githubusercontent.com/vectorize-io/hindsight/main/README.md)).

**Vendor claims:** LongMemEval 91.4% and LoCoMo 89.61% ([arXiv 2512.12818](https://arxiv.org/abs/2512.12818)), "reproduced by research collaborators" (not arm's-length).

**Fit:** a heavy server with per-item LLM cost. Reject; borrow the retrieval fusion design.

### Memori

**Verified:** conversation messages and summary are POSTed to `https://api.memorilabs.ai/v1/sdk/augmentation` with a built-in key, even in "bring your own DB" mode ([_network.py](https://github.com/MemoriLabs/Memori/blob/main/memori/_network.py), [_augmentation.py](https://raw.githubusercontent.com/MemoriLabs/Memori/main/memori/memory/augmentation/augmentations/memori/_augmentation.py)).

**Fit:** disqualified on confidentiality.

### MemOS, MemMachine, Basic Memory

- **MemOS:** the server needs Neo4j and Qdrant; the local version is a Node plugin ([README](https://raw.githubusercontent.com/MemTensor/MemOS/main/README.md)). Its own paper is the competitor-run source of the comparison numbers above. Reject.
- **MemMachine:** keeps verbatim episodes, and its vendor ablation says retrieval changes beat ingestion changes ([arXiv 2604.04853](https://arxiv.org/abs/2604.04853)). It needs Neo4j. Reject; borrow ideas.
- **Basic Memory:** AGPL-3.0-or-later, with test tooling among its runtime dependencies ([PyPI](https://pypi.org/pypi/basic-memory/json)). Reject. It does confirm that FTS5 + sqlite-vec + FastEmbed is a workable local stack.

### Semantic-layer components (not frameworks)

- **FTS5:** no extra size. Our pilot (reproduced, see section 2) has FTS5 R@5 at 0.951 and 0.939. That was the best single system tested; per the researcher, fusing with any dense model at equal weight lowered R@5 by 6–13 points.
  - EnronQA: BM25 R@5 88.5 vs ColBERTv2 59.3 ([arXiv 2505.00263](https://arxiv.org/html/2505.00263v1)).
  - LongMemEval: dense beats BM25 on chat turns, and adding facts as extra keys lifts BM25 ([arXiv 2410.10813](https://arxiv.org/html/2410.10813)).
- **sqlite-vec:** MIT or Apache-2.0, no dependencies, stable at 0.1.9 with 0.1.10 alpha only, pre-v1 with a single maintainer ([releases](https://github.com/asg017/sqlite-vec/releases)). Acceptable as a rebuildable index if a semantic layer is adopted.
- **model2vec-rs + blink-8M int8 or shimmer:** MIT, offline from a bundled folder; the researcher measured the env at about 32 MB.
  - Vendor tables put dense blink-8M below BM25 and sparse shimmer slightly above it ([shimmer card](https://huggingface.co/minishlab/shimmer)).
  - In the pilot (researcher, not rerun): shimmer was close to FTS5, and RRF(FTS5 + shimmer) was within noise of FTS5.
- **ONNX Runtime embedders, fastembed:** about 126–148 MB of environment plus the model. Telemetry is on by default in official ONNX Runtime builds unless `ORT_DISABLE_TELEMETRY=1` is set before import ([Privacy.md](https://raw.githubusercontent.com/microsoft/onnxruntime/main/docs/Privacy.md)). Use only in the eval harness.
- **External embedding APIs:** Groq has none ([API reference](https://console.groq.com/docs/api-reference)). Any other would send unmasked text out. Embeddings can also be inverted back to text ([vec2text, arXiv 2310.06816](https://arxiv.org/abs/2310.06816)), so local vectors are confidential data too.

## 5. Ideas to borrow into our SQLite design

| Layer | Mechanism | Source of idea |
|---|---|---|
| L0/L1 | **Content-addressed ids** (hash of normalized text or row) for sources, chunks, attachment text and sheet rows; re-ingest skips unchanged items. | Cognee, Supermemory |
| L0/L1 | **Ingestion queue with backpressure**: uploads return "queued" and are processed at bounded concurrency under a RAM ceiling; searches never wait behind ingestion. | Supermemory local |
| L1 | **Deterministic entity resolution first**: resolve a person by email address (identity key) and collapse exact normalized-name duplicates; the LLM sees only ambiguous cases, if at all. | Graphiti |
| L2 | **Verified result sets rank above everything** in the brief and in recall: L2 sets and L5 calculations first, then L3 facts, then L4 notes. | Supermemory "buckets" |
| L3 | **Four timestamps per fact**: `valid_at`, `invalid_at` (event time), `created_at`, `expired_at` (ingestion time). Never delete; answer "as of" queries; keep contradicting facts side by side. | Graphiti; Mem0's ADD-only writes |
| L3 | **Typed relations**: `relation ∈ {updates, extends, derives}`, `supersedes_id`, `is_latest`, `inferred` flag. Rows marked `derives`/`inferred` are never shown as evidence, only as reasoning. | Supermemory |
| L3 | **Evidence links**: every fact carries source ids (L0/L1 row and character span) plus a resolution trace of what each write changed. | Graphiti, MemMachine |
| L3/L4 | **Fact-augmented FTS5 keys**: index fact and note text in FTS5 with pointers to the source email, so BM25 finds an email through its extracted facts. Costs no embeddings. | LongMemEval (arXiv 2410.10813) |
| L3 extraction (when used) | **Small-integer ids in prompts**: show existing facts as 1..N instead of UUIDs and map back afterwards. Send the last turns plus the top related existing facts so known facts are not re-extracted. Masked text only. | Mem0 |
| L3 extraction | **"Index only" switch**: bulk reference material is indexed (L0/L1 + FTS5) with no per-item LLM extraction; facts are extracted only from what an ask actually touches. Keeps Groq spend proportional to questions. | Supermemory "superrag" |
| L4 | **Forget by exact id** (soft delete); "forget anything about X" is a dry-run preview that then deletes the listed ids. | Supermemory |
| L4/L6 | **Lifecycles by type**: notes and working memory may decay or consolidate; L0–L2 and L5 never do. | Supermemory, Letta |
| L4/L6 | **Background consolidation** after an ask (merge notes, link facts), with an immediate path when the next step needs the fact. Optional contradiction review as a separate stage, not in the write path. | Letta sleep-time, Cognee, Supermemory |
| L5 | **Calculation log with recorded dependencies**: store each calculation's inputs (row ids and hashes) and formula version; reuse when inputs are unchanged, recompute when they change. | MemDerive (arXiv 2610.25373) |
| L7 / brief | **Two-part brief**: "static" (owner, date range, main correspondents, verified sets) and "dynamic" (recent asks, results, notes), trimmed to a token budget rather than a fixed k. | Supermemory profiles, Hindsight |
| Recall tool | **Time-aware recall**: parse "last week" / "in June" into hard date filters on `valid_at` and turn time before ranking. **Neighbour expansion**: return adjacent thread messages or surrounding sheet rows with each hit. | Hindsight, MemMachine |
| Recall tool | **Multi-signal fusion, BM25 dominant**: FTS5 first; entity-match boost; any semantic signal only by tuned convex weight or as a fallback when FTS5 returns fewer than k hits. | Hindsight; Bruch et al. ([arXiv 2210.11934](https://arxiv.org/abs/2210.11934)) |
| Optional vectors | **Canonical vectors in an ordinary table** (`chunk_hash, model_id, dim, dtype, blob`); any vec0 index is disposable. Store the model id and dimension, and refuse mismatched vectors. Embed only L3/L4/L7 (small) first, not L0 mail. Delete vectors with the session. | sqlite-vec, Supermemory embedding lock |

## 6. Recommendation

| Option | Decision | Reason |
|---|---|---|
| Supermemory (platform and local) | **Reject** | Cloud or closed binary that cannot be audited; telemetry; Gemini/Firecrawl paths; 10,000-document cap; opaque store; no numbers for self-hosted. |
| Zep, Memori | **Reject** | Cloud, or content sent to the vendor's servers. |
| Mem0, Graphiti, Cognee, Hindsight, MemOS, MemMachine | **Reject as dependencies, borrow ideas** | A paid LLM call or more per write over the whole corpus; second stores or servers; telemetry by default (Mem0, Graphiti, Cognee); gains measured only on chat benchmarks, and the independent studies favour plain retrieval. |
| Letta, LangMem, Basic Memory | **Reject** | Wrong runtime or shape (Node, LangChain); stale; AGPL. |
| FTS5 + exact SQLite L0–L7 | **Adopt (already planned)** | Exact, provenance-bearing, zero size, zero cost, best in our pilot. |
| sqlite-vec + model2vec-rs int8 | **Optional; only if section 7 passes** | Fits licence, offline rules and size (~17–25 MB compressed, researcher estimate); no measured gain yet. |
| ONNX/fastembed transformer embedders | **Eval harness only** | +100–200 MB, slow to index large mailboxes on CPU, telemetry default to suppress. |

## 7. Measurement plan for the optional semantic layer

**Cost:** no API spend. Everything runs locally. The only exception is an optional small tier that sends masked questions once through our real query-writing step.

1. **Corpora**
   - A seeded synthetic mailbox of about 20,000 emails:
     - about 60 people with aliases and 15 projects with code names;
     - quoted replies and forwards, near-duplicates and noise;
     - attachment text and spreadsheet rows.
   - Each planted fact uses one form from a synonym family (invoice / bill / statement of charges).
   - Add 2–3 public EnronQA inboxes as a real-text check.
2. **Question tiers, with gold source ids**
   - T1 exact wording.
   - T2 synonym paraphrase.
   - T3 conceptual, with no names or ids.
   - T4 set questions, scored by R@50 coverage.
   - T5 (optional) about 100 T2/T3 questions after our agent writes the FTS query (masked).
3. **Systems**
   - S0: current FTS5 with our column weights.
   - S1: S0 plus L3/L4 fact and note keys.
   - S2: shimmer.
   - S3: blink-8M int8.
   - S4: arctic-embed-xs int8, as a quality ceiling only.
   - Fusions: RRF k=60 at equal weight and at 0.3; convex combination tuned on a 50-question dev split; FTS5 with a fallback only when it returns fewer than k hits.
4. **Metrics**
   - R@5, R@10, R@50 and MRR@10 per tier.
   - Rescues vs losses against S0.
   - p50 and p95 query latency at 10,000 and 200,000 chunks.
   - Indexing throughput on a Railway vCPU and on a low-end laptop.
   - Database growth and compressed bundle delta.
   - One full run with networking disabled, proving zero egress.
   - Paired bootstrap 95% CI (2,000 resamples) and McNemar's test on hit@10.
5. **Pass threshold (pre-registered; all must hold)**
   - ΔR@10 ≥ +5 points on T2 and T3 versus the better of S0/S1, with the CI lower bound above 0.
   - No drop greater than 1 point on T1 or EnronQA.
   - Added p95 latency ≤ 50 ms.
   - Bundle delta ≤ about 25 MB compressed.
   - Zero network calls.
6. **Otherwise** ship S1 (fact-augmented FTS5 keys) plus agent-side synonym/OR expansion. Neither costs anything to ship.
7. **For the owner**, report accuracy, latency and context tokens sent to Groq separately (not one score). Tag any questions used to tune prompts and report results with and without them, as MemoryBench and Supermemory's run pages do ([memorybench](https://github.com/supermemoryai/memorybench)).

Pilot scripts and data, which may be cleared:
- /private/tmp/claude-502/s/723179630072/scratchpad/bench/eval_enron.py
- /private/tmp/claude-502/s/723179630072/scratchpad/enronqa/germany-c.json
- My FTS5 reproduction: /private/tmp/claude-502/s/723179630072/scratchpad/verify/fts_only.py