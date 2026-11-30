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
