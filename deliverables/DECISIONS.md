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

