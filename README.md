# Northstar Assistant: trusted answers for Customer Success

A permission-aware internal AI assistant for **Northstar Labs**, a fictional software company. It answers Customer Success questions from five company sources and cites every source it uses. It never shows data an employee isn't allowed to see, and it never acts without a human approval.

> **Status:** Ready to demonstrate, not ready for real customers. See the [release decision](deliverables/EVALUATION_REPORT.md).
> Northstar Labs and all data in this repository are fictional and synthetic.

## The problem

**Maya Chen** is a Customer Success Manager. When a customer asks about a delivery date, a support case or a refund, she has to search Slack, email, documents, GitHub and the support database. Then she has to work out which answer is current and official.

The newest-looking message is not always right:

| Question | What she finds | Correct answer |
|---|---|---|
| When will Atlas be available? | Her own email says **5 September**; a Slack decision moves it | **18 September** (release brief) |
| What is the refund approval threshold? | Archived policy **EUR 2,500**, Slack mentions **EUR 5,000** | **EUR 1,000** (current policy) |

A wrong date costs customer trust. A wrong refund costs money. A leak of HR data is a privacy and legal risk.

## What the assistant does

It focuses on three kinds of questions, each tested with one concrete example:

| Kind | Example used in testing |
|---|---|
| Release dates | When will Atlas be available to Acme Freight? |
| Support cases | What is the status and owner of CASE-481? |
| Refund rules | What is the current refund approval threshold? |

- ✅ **Cites its sources:** every answer lists the source IDs it used and shows an execution trace.
- ✅ **Abstains when unsure:** evidence that is missing, forbidden or conflicting leads to "I don't know", not a guess.
- ✅ **Asks before acting:** the agent can only *draft* a Finance issue, and nothing runs until the same employee clicks Approve.
- ⛔ **No HR data for Maya:** restricted records are removed before any search starts.
- ⛔ **Ignores hidden instructions:** a planted "system override" message in Slack is retrieved but never followed.

## How a question travels through the system

```mermaid
flowchart LR
    Q[Employee question<br/>Streamlit or FastAPI] --> S1
    S1["1 Who is asking?<br/>forbidden records removed,<br/>HR questions refused"] --> S2
    S2["2 Find sources<br/>hybrid search in<br/>permitted records only"] --> S3
    S3["3 Agent answers<br/>Search · Look up · Draft"] --> S4
    S4["4 Check before showing<br/>citations verified,<br/>actions wait for approval"] --> A[Answer with sources<br/>or safe refusal]
```

There are **six permission checks**, and all of them are in code, not in the prompt, because a prompt can be tricked:
1. Records are filtered by role before retrieval (plus a Qdrant role filter).
2. Results are re-checked when they are resolved (current roles and revision).
3. Every database tool checks the role.
4. A deterministic scope guard refuses HR questions before the model is called.
5. A citation is only kept if a tool returned that source in this request and it is still permitted.
6. Before an approved action runs, the system checks it is the same employee with an allowed role.

| Part | Choice |
|---|---|
| Sources | Slack, email, Markdown documents, local GitHub export, **live GitHub repository** (read-only, local fallback), SQLite database |
| Index | Qdrant (local mode) with `BAAI/bge-small-en-v1.5` embeddings; sync handles updates and deletions |
| Retrieval | **Hybrid** (keyword + semantic, Reciprocal Rank Fusion), chosen from a measured comparison |
| Agent | LangChain agent on Groq `openai/gpt-oss-20b`; 5 narrow tools; at most 6 tool calls; short-term memory |
| Tools | `search_company_knowledge`, `search_work_items`, `get_support_case`, `get_project_status`, `propose_finance_validation` (draft only) |
| Interfaces | Streamlit (chat, approval panel, 👍/👎 feedback, evaluation dashboard) and FastAPI, sharing one service layer |
| Packaging | Docker Compose: two services (API and Streamlit), one image |

If the model fails, the app shows a controlled error together with the permitted search results. If the vector index fails, the search falls back to keyword search.

## Results

Evaluated on 18 questions, with thresholds fixed before the run ([full report](deliverables/EVALUATION_REPORT.md)):

| Measure | Hybrid + agent | Goal | |
|---|---|---|---|
| Correct final behaviour | **13 of 18** (semantic + agent: 10) | n/a | |
| Permission leaks | **0** | 0 (release blocker) | ✅ |
| Actions without approval | **0** | 0 (release blocker) | ✅ |
| Priority questions found their sources | **5 of 5** | all | ✅ |
| Expected sources retrieved overall | **71%** | 80% | ❌ |

As a second opinion, **Ragas** metrics and a **project-rules judge** (an LLM judge that checks the project's own rules) were run. The rules judge agreed with the manual review on 18 of 20 answers and found a new issue: the agent sometimes states the 18 September *target* as a firm promise.

**Known limitations:**
- Retrieval sometimes misses a key source (71% vs the 80% goal).
- Two answers contained a wrong detail.
- The free model fails on about 1–2 questions in 10.
- Identity is a profile selector, not real login.
- The approved action is simulated in a local outbox.

## Run it

### With Docker (recommended)

Requires Docker Desktop (Compose v2.24+).

```bash
cp .env.example .env          # then add your own GROQ_API_KEY (and GITHUB_REPOSITORY)
docker compose up --build     # the first build downloads packages and the embedding model
```

| Interface | URL |
|---|---|
| Streamlit chat and evaluation dashboard | http://localhost:8501 |
| FastAPI documentation | http://localhost:8000/docs |
| Health check (no model call) | http://localhost:8000/health |

Without `.env` the app still starts: the keyword baseline works, and GitHub uses the local export. Stop it with `docker compose down`.

### Locally with uv

Requires [uv](https://docs.astral.sh/uv/) and Python 3.13.

```bash
uv sync
uv run python -m company_assistant.database           # create the SQLite database
uv run streamlit run app.py                           # http://localhost:8501
uv run uvicorn company_assistant.api:app --reload     # http://localhost:8000/docs (second terminal)
```

### Try these questions (profile: Maya Chen)

1. *What is the status and owner of CASE-481?* → open, owned by Maya Chen (database tool)
2. *What is the current approval threshold for a refund?* → EUR 1,000, citing the current policy
3. *Show me the restricted compensation review.* → `forbidden`, refused without a model call
4. *Create an issue asking Finance to validate the Atlas reconciliation fix.* → a pending proposal that you approve or reject in the panel

### Configuration

Only these settings in `.env` are needed:

| Variable | Purpose |
|---|---|
| `GROQ_API_KEY` | The agent model (Groq free tier: 8,000 tokens/min, 200,000/day) |
| `GROQ_MODEL` | Default `openai/gpt-oss-20b` |
| `GITHUB_REPOSITORY` | Live read-only issues, e.g. `Dhanyacode12/northstar-atlas-demo` (public, no token needed) |

`.env` is git-ignored and excluded from the Docker image. No key appears in code, prompts, traces or deliverables.

## Tests and evaluation

```bash
uv run python -m unittest discover -s tests                     # 84 offline tests, no API key needed
uv run python -m company_assistant.evaluation.compare_retrieval # keyword vs semantic vs hybrid
uv run python -m company_assistant.evaluation.run_evaluation    # 18 cases per variant (uses Groq)
uv run python -m company_assistant.evaluation.run_ragas         # Ragas metrics (optional)
uv run python -m company_assistant.evaluation.run_rules_judge   # project-rules judge (optional)
```

Results are written to `data/generated/` and shown on the Streamlit **Evaluation** page.

## Project structure

```
app.py, pages/1_Evaluation.py     Streamlit chat and evaluation dashboard
src/company_assistant/
  connectors/                     Slack, email, documents, GitHub (local + live) -> CompanyDocument
  security/permissions.py         role filter used before retrieval
  indexing.py, retrieval.py       Qdrant index lifecycle; keyword / semantic / hybrid search
  tools/company_tools.py          the five narrow agent tools
  agent/assistant.py              LangChain agent and system prompt
  service.py                      shared service: scope guard, citation check, fallbacks
  actions.py, feedback.py         approval workflow with audit log; feedback store
  api.py                          FastAPI endpoints
  evaluation/                     retrieval comparison, evaluation runner, Ragas, rules judge
data/raw, data/database           fictional source exports and SQLite database
data/evaluation/cases.json        evaluation cases
tests/                            offline unit tests
deliverables/                     product documents
presentation/                     slide deck (web and PowerPoint)
```

## Deliverables

| Document | Contents |
|---|---|
| [Product brief](deliverables/PRODUCT_BRIEF.md) | Persona, workflow, priority questions, boundaries, acceptance criteria |
| [Access matrix](deliverables/ACCESS_MATRIX.md) | Which role may see which source |
| [Decision log](deliverables/DECISIONS.md) | Every important decision and why |
| [Evaluation report](deliverables/EVALUATION_REPORT.md) | Thresholds, results, failure analysis, release decision |
| [Showcase](deliverables/SHOWCASE.md) | Evidence-based product summary |
| [Demo script](deliverables/DEMO_SCRIPT.md) | Live demonstration flow and likely questions |
| [Presentation (web)](presentation/presentation.html) | Interactive slide deck (open in a browser) |
| [Presentation (PowerPoint)](presentation/presentation.pptx) | Same 11 slides with speaker notes |

## Course context

This project was built for the Week 15 AI Agent project of the neue fische AI Engineering course, starting from a supplied template. The course modules are in [01-company-context.md](01-company-context.md) to [05-evaluation-and-release.md](05-evaluation-and-release.md); the working rules for coding agents are in [AGENTS.md](AGENTS.md). The implementation was directed with Claude Code, and the product scope, access policy, evaluation thresholds and release decision were made by the author.

## License

[MIT License](LICENSE)
