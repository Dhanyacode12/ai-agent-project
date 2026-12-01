# Decision Log

Record meaningful product and architecture decisions, not every small edit.

## Decision Template

### Decision: Short descriptive title

- **Phase:**
- **Context:**
- **Options considered:**
- **Coding-agent contribution:**
- **Evidence reviewed:**
- **Decision and owner:**
- **Consequences or follow-up:**
- **Status:** Accepted, revised, or rejected

---

### Decision: Primary user is Maya Chen (Customer Success)

- **Phase:** 1 – Frame the product
- **Context:** The assistant must serve one employee workflow well, combine at least three source families and include live GitHub.
- **Options considered:** Maya (Customer Success), Leo (Engineering), Omar (Finance), Priya (People Operations).
- **Coding-agent contribution:** Claude Code read all raw sources and the database, summarized evidence, contradictions and sensitive records, and showed which records each role can see.
- **Evidence reviewed:** `data/raw/` (email, Slack, documents, GitHub), SQLite tables, `data/evaluation/cases.json`.
- **Decision and owner:** Maya Chen, decided by Dhanya Rajendran (AI PM). Maya's questions need five source types and include two freshness traps (Atlas date, refund threshold). Omar and Priya were rejected because their data covers only one or two sources.
- **Consequences or follow-up:** Technical engineering detail (e.g. GH-142, GH-149) is out of scope; Maya gets customer-facing dates, not the fix. A new contradiction was found: SLACK-CX-201 mentions EUR 5,000 for Finance approval, while the current policy DOC-POLICY-401 says EUR 1,000. The policy wins.
- **Status:** Accepted

### Decision: Enforce permissions before retrieval, not in the prompt

- **Phase:** 2 – Design the information boundary
- **Context:** The data contains a restricted HR record and a prompt injection that asks for it.
- **Options considered:** (A) Filter records by `allowed_roles` before search and recheck citations afterwards. (B) Retrieve everything and tell the model in the system prompt not to reveal restricted content.
- **Coding-agent contribution:** Claude Code drafted the access matrix and checked that the starter's `filter_permitted()` already runs before lexical scoring.
- **Evidence reviewed:** `security/permissions.py`, `retrieval.py`, record metadata, `DOC-SECURITY-404`.
- **Decision and owner:** Option A, decided by Dhanya Rajendran. Option B was rejected: a prompt is only an instruction and can be overridden (for example by SLACK-ATLAS-103), and anything retrieved could also leak through logs and traces.
- **Consequences or follow-up:** Semantic search must apply the same role filter inside Qdrant, and the SQLite tools must check the role too.
- **Status:** Accepted

### Decision: Live GitHub source with a visible local fallback

- **Phase:** 4 – Connect one live GitHub repository
- **Context:** The product needs one live, read-only source. The public repository `Dhanyacode12/northstar-atlas-demo` (3 issues) is safe for anyone to read. Its issues differ from the local export (GH-131/142/149), which the evaluation cases depend on.
- **Options considered:** (1) HTTP client: `httpx` vs `requests` vs built-in `urllib`. (2) Live issues *replace* the local export vs are *added* to it. (3) Fetch on every question vs cache for 5 minutes.
- **Coding-agent contribution:** Claude Code wrote `connectors/github_live.py`, 15 offline tests with fake HTTP responses (`tests/test_github_live.py`), the GitHub status in the trace and sidebar, and clickable citation URLs.
- **Evidence reviewed:** Live run loaded 3 issues; a missing repository produced `fallback` with only the 3 local issues; Maya's question about the Acme Freight account page cited `GH-LIVE-Dhanyacode12/northstar-atlas-demo#2` with its GitHub URL; Priya received no live issues. All 26 tests pass.
- **Decision and owner:** Decided by Dhanya Rajendran. `httpx` (already installed, timeouts, easy fake responses), live issues *added* to the local export, 5-minute cache (30 seconds after a failure). Stable ID `GH-LIVE-<owner>/<repo>#<number>` does not change when a title changes. Live issues get roles from the access matrix (CS, Engineering, Finance), not from API access. Only GET requests; pull requests are skipped; at most 5 pages of 50 issues, otherwise the live load fails into fallback instead of loading a partial list.
- **Rate-limit and token boundary:** Without a token GitHub allows 60 requests per hour per IP; the cache keeps the demo far below that. A token is only needed for a private repository; it lives in `.env`, is sent only in the HTTP header, and never appears in documents, status messages, traces or prompts (tested).
- **Consequences or follow-up:** Any API error (rate limit, 404, 5xx, network, malformed issue) gives the status `fallback` and the local export only; the system never claims live freshness. ACCESS_MATRIX.md updated from "replaced by" to "added to". Phase 5 must index live issues with their `updated_at` and remove issues that disappear.
- **Status:** Accepted

### Decision: Hybrid retrieval (rank fusion) as default, whole-record chunks

- **Phase:** 5 – Build a managed RAG pipeline
- **Context:** Maya often asks in her own words, which exact-word (lexical) search can miss. The course requires comparing lexical, semantic and hybrid retrieval and choosing from evidence. Index updates and deletions must be handled.
- **Options considered:** Embedding model `bge-small-en-v1.5` vs `all-mpnet-base-v2`; hybrid by Reciprocal Rank Fusion vs weighted scores; on-disk vs in-memory index; whole-record chunks vs 200-character chunks (all records are under 455 characters, so 500-character chunks would equal whole records); default mode lexical vs semantic vs hybrid.
- **Coding-agent contribution:** Claude Code built `indexing.py` (embeddings, Qdrant local mode, manifest, `sync()`/`rebuild()`, role filter in Qdrant plus a second permission and revision check), `search.py` (three modes, RRF), the comparison script with 4 paraphrase cases, 10 index tests, and the mode selector and index status in Streamlit.
- **Evidence reviewed:** Comparison on 12 supplied + 4 paraphrase cases: lexical 14/14 and 4/6, semantic 10/14 and 4/6, hybrid 14/14 and 3/6; forbidden sources 0 in every mode; median latency 0.2 ms / 25 ms / 25 ms. Hybrid ranked the current refund policy 1st for the paraphrased refund question (lexical: 3rd). 36 of 36 tests pass.
- **Decision and owner:** Decided by Dhanya Rajendran. Default = **hybrid** with RRF (k = 60, only positions are used because word-overlap scores and cosine similarity are not comparable); `bge-small-en-v1.5`; on-disk index in `data/index/` (git-ignored), opened briefly per request; **whole-record chunks**, because smaller chunks made hybrid worse and add complexity. Rejected: weighted scores (needs tuning) and in-memory index (no real update lifecycle).
- **Index lifecycle:** Each record has a revision fingerprint (text, roles, status, metadata); chunk ID = UUID from source ID + revision + chunk number. `sync()` upserts new or changed records, deletes removed ones, and records `last_indexed_at`; a corrupt manifest, changed model or changed chunking, or any sync error triggers a full rebuild. Search results must resolve to a record the employee may see *now* with the same revision, so stale chunks or narrowed permissions cannot leak.
- **Consequences or follow-up:** No mode handles freshness on its own: the archived refund policy still ranks above the current one for the original wording. The agent (Phase 6) must use the `status` metadata and prefer `current`. Retrieval never abstains; abstention is the agent's job. DB-CASE-481 needs the support-case tool.
- **Status:** Accepted

