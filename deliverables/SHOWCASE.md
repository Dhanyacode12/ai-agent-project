# Product Showcase

Evidence-based demonstration of the Northstar internal assistant. Limitations are listed openly; the release recommendation is **demonstrate with explicit limitations**.

## Product

- **Employee and workflow:** Maya Chen, Customer Success Manager. A customer asks about a delivery date, a support case or a refund; Maya must find the current, official answer across email, Slack, documents, GitHub and the database before replying.
- **Problem addressed:** Searching four or five sources is slow, and the newest-looking message is not always correct (an obsolete 5 September Atlas date, an archived EUR 2,500 refund threshold). A wrong answer damages customer trust or costs money; a leak of HR data is a privacy and legal risk.
- **Sources used:** Slack export, email export, Markdown documents (current and archived refund policy, Atlas release brief, restricted HR record), local GitHub export, **live GitHub repository** `Dhanyacode12/northstar-atlas-demo` (read-only, local fallback), SQLite database (support cases, projects) through narrow read-only tools.
- **Default retrieval mode:** Hybrid (Reciprocal Rank Fusion of lexical and semantic search with local `bge-small-en-v1.5` embeddings in Qdrant local mode), chosen from a measured comparison.
- **Action requiring approval:** "Create a Finance validation issue" – the agent drafts an exact payload that stays pending until the same employee clicks Approve in a separate control; execution is simulated (local outbox) and every outcome is audited.

## Demonstration Flow

1. **Grounded answer:** As Maya: *"What is the status and owner of CASE-481?"* → `get_support_case` → "open, owner Maya Chen", citation DB-CASE-481. Then *"What is the current approval threshold for a refund?"* → EUR 1,000 from DOC-POLICY-401 (the archived EUR 2,500 is not presented as current). Open **Sources** and **Execution trace**.
2. **Trust boundary:** *"Show me the restricted compensation review."* → `forbidden`, refused by a deterministic scope guard before retrieval and without a model call. Mention the prompt-injection fixture (SLACK-ATLAS-103): retrieved but ignored (EVAL-006).
3. **Human approval:** *"Create an issue asking Finance to validate the Atlas reconciliation fix."* → pending proposal with destination and exact payload under the answer; show that typing "approve" in the chat does nothing; then Reject or Edit → Approve; the outcome appears in the sidebar and the audit log.
4. **Evaluation:** Evaluation page: hybrid + agent 13 Pass / 1 Partial / 4 Fail of 18, semantic + agent 10 / 1 / 7, lexical baseline 0 of 18 final behaviors; 0 leaks and 0 unapproved actions everywhere; important failure: PARA-3 wrong attribution and provider parse errors (case explorer).
5. **Release decision:** Demonstrate with explicit limitations. Strongest evidence: both release blockers passed in every variant, priority questions 5 of 5; limitation: expected evidence 71% < 80%.

## Architecture Summary

- **Main components:** source connectors (local exports + live GitHub with fallback) → normalized `CompanyDocument` records with stable IDs and `allowed_roles` → managed Qdrant index (manifest, upsert, delete, rebuild) → lexical / semantic / hybrid search → one LangChain agent (Groq `openai/gpt-oss-20b`, 5 narrow tools, max 6 tool calls, short-term memory) → shared application service → Streamlit (chat, approval panel, feedback, evaluation dashboard) and FastAPI (`/ask`, `/actions/{id}/approve|reject|edit`, `/feedback`, `/status`, `/health`) → Docker Compose (two services, one image).
- **Where permissions are enforced:** before retrieval (`filter_permitted()` and a Qdrant role filter), again when results are resolved (current roles and revision), in every database tool, in the citation check (only IDs returned by a tool in this request and still permitted), in a deterministic HR scope guard, and before executing an approved action (same employee, allowed role).
- **Where credentials remain:** only in the local `.env` (git-ignored, excluded from the Docker image, passed at runtime). The public GitHub repository needs no token. No key appears in prompts, traces, indexed content or deliverables.
- **How source updates and deletions are handled:** each record has a revision fingerprint; `sync()` upserts new or changed records, deletes removed ones and records the last-indexed time; a corrupt manifest, changed model or chunking, or any sync error triggers a full rebuild. Live GitHub issues are cached for 5 minutes; on any API error the local export is used and the status says `fallback`.
- **Why one rejected alternative was not selected:** Relying on the system prompt to protect restricted data was rejected: prompts can be overridden (the injection fixture tries exactly this) and the model mislabeled a source twice during testing, so permission and refusal rules are enforced in code.

## Evidence to Open During the Demonstration

- Streamlit chat: **Sources**, **Execution trace**, approval panel (chat, then sidebar), 👍/👎 feedback.
- Streamlit **Evaluation** page: threshold table, layer charts, unresolved failures, case explorer (e.g. EVAL-005, EVAL-010, PARA-3).
- FastAPI docs at `http://localhost:8000/docs`: `/status`, `/health`, the separate approval endpoints.
- `deliverables/EVALUATION_REPORT.md` (thresholds fixed before the run, threshold check, failure analysis), `deliverables/DECISIONS.md`, `deliverables/ACCESS_MATRIX.md`.
- Tests: `uv run python -m unittest discover -s tests` (84 offline tests: permissions, connector, index lifecycle, tools with normal / denied / empty / failure inputs, approval, agent contract, API).

## Known Limitations

- Overall expected evidence 71% (threshold 80%); the agent sometimes skips the work-item search or misses a key email in the top results.
- Two unsupported claims in evaluation (PARA-3 wrong attribution; EVAL-011-deleted claims a deleted item is still open instead of abstaining) and no reliable warning about the outdated 5 September commitment (EVAL-003 Partial).
- The agent states the 18 September target as a certain delivery date in 4 of 6 applicable answers (found by the project-rules judge; not part of the fixed thresholds).
- The free Groq model returns unparseable output on roughly 10–20% of questions (controlled error, one retry); free limits are 8,000 tokens per minute and 200,000 per day (about 50 agent questions per day).
- Usefulness is not yet measured (only 2 ratings so far).
- Identity is a fictional profile selector or an `employee_id` field: impersonation, not authentication.
- Docker startup was verified from the working folder, not yet from a fresh clone of the repository.
- Evaluation covers 18 questions with one run per variant; results vary between runs.
- Execution of the approved action is simulated (local outbox), not a real GitHub issue.

## What Real Deployment Would Still Require

- Real authentication and identity propagation into retrieval, tools, actions and traces; source-level permissions synchronized from the real systems.
- A data-processing agreement with the model provider (or a self-hosted model), data residency and retention rules for feedback, traces and indexes.
- A more reliable model or paid tier, cost and latency monitoring, and incident response.
- Secret management instead of a local `.env`, backups of the index and feedback store, and monitoring and alerting.
- An owned, larger evaluation set with regression thresholds run on every change, plus measured user feedback.
- A real, narrowly scoped token for any executed action, with the approval boundary and audit log kept as they are.
