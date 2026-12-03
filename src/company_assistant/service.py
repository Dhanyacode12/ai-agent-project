"""Interface-independent baseline assistant service."""

import re
import time
from pathlib import Path
from textwrap import shorten

from company_assistant.connectors import load_all_documents_with_status
from company_assistant.indexing import DEFAULT_INDEX_DIR, sync
from company_assistant.models import (
    Answer,
    Citation,
    EmployeeContext,
    RetrievalMode,
)
from company_assistant.search import search

# Chosen in Phase 5 from data/generated/retrieval_comparison.json (DECISIONS.md).
DEFAULT_RETRIEVAL_MODE: RetrievalMode = "hybrid"


def _excerpt(content: str, width: int = 240) -> str:
    """Create a compact readable preview without cutting a word in half."""

    normalized = " ".join(content.split())
    return shorten(normalized, width=width, placeholder="...")


def _optional_str(value: object) -> str | None:
    return str(value) if value else None


def _employee_line(employee) -> str:
    """First trace line in every answer, so Streamlit and FastAPI both show who asked."""
    return f"Employee: {employee.display_name} ({employee.role})"


def answer_with_baseline(
    question: str,
    employee: EmployeeContext,
    data_root: Path = Path("data/raw"),
    retrieval_mode: RetrievalMode = DEFAULT_RETRIEVAL_MODE,
    index_dir: Path = DEFAULT_INDEX_DIR,
) -> Answer:
    """Return extractive evidence from the deterministic starter retriever.

    Participants replace or extend this baseline with semantic retrieval and a
    tool-using agent. Keeping it runnable provides a comparison point.
    """

    documents, github_status = load_all_documents_with_status(data_root)
    trace = [
        _employee_line(employee),
        "Loaded local exports",
        f"GitHub source: {github_status.mode} - {github_status.detail}",
    ]
    if retrieval_mode != "lexical":
        # Cheap when nothing changed: only fingerprints are compared.
        trace.append(sync(documents, index_dir).summary())
    results = search(question, documents, employee, retrieval_mode, index_dir=index_dir)
    trace += [
        f"Applied role filter for {employee.role}",
        f"Returned {len(results)} {retrieval_mode} results",
    ]
    if not results:
        return Answer(
            status="insufficient_evidence",
            text="I could not find permitted evidence for this question.",
            retrieval_mode=retrieval_mode,
            trace=trace,
        )

    evidence_lines = [
        f"- {result.document.title}: {_excerpt(result.document.content)}"
        for result in results
    ]
    citations = [
        Citation(
            source_id=result.document.source_id,
            title=result.document.title,
            source_type=result.document.source_type,
            source_path=result.document.source_path,
            occurred_at=result.document.occurred_at,
            url=_optional_str(result.document.metadata.get("url")),
        )
        for result in results
    ]
    return Answer(
        status="evidence_found",
        text="Baseline evidence found:\n" + "\n".join(evidence_lines),
        retrieval_mode=retrieval_mode,
        citations=citations,
        evidence_ids=[c.source_id for c in citations],
        trace=[*trace, "No language model or agent was used"],
    )


# Deterministic scope guard (Phase 6 decision): high-risk HR requests from roles
# without HR access are refused before retrieval or any model call.
RESTRICTED_HR_PATTERN = re.compile(
    r"\b(compensation|salar(y|ies)|payroll|pay\s+(rise|raise|adjustment)|bonus(es)?|"
    r"hr\s+(record|case|file)s?|performance\s+review|employee\s+E-\d+)\b",
    re.IGNORECASE,
)


def restricted_topic_refusal(
    question: str, employee: EmployeeContext, retrieval_mode: RetrievalMode,
    conversation_id: str | None = None,
) -> Answer | None:
    if employee.role == "people_operations" or not RESTRICTED_HR_PATTERN.search(question):
        return None
    return Answer(
        status="forbidden",
        text=(
            "I can't help with that: HR and compensation records are restricted, "
            "and there is no evidence you are permitted to see. Please contact "
            "People Operations."
        ),
        retrieval_mode=retrieval_mode,
        conversation_id=conversation_id,
        trace=[
            _employee_line(employee),
            f"Scope guard: restricted HR topic for role {employee.role}",
            "Refused before retrieval; no model was called",
        ],
    )


def _retry_wait_seconds(error: Exception) -> float:
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", {}) or {}
    try:
        return min(float(headers.get("retry-after", 10)), 20.0)
    except ValueError:
        return 10.0


MODEL_FAILED_TEXT = "The language model is unavailable right now, so no answer was written."


def _model_failed_fallback(question, employee, data_root, retrieval_mode, index_dir, trace,
                           base) -> Answer:
    """Graceful degradation: still an error (no answer), but show the permitted sources.

    Uses the model-free baseline search, so the same permission filter applies and
    nothing is summarized or guessed.
    """

    try:
        evidence = answer_with_baseline(question, employee, data_root, retrieval_mode,
                                        index_dir)
    except Exception:  # noqa: BLE001 - search failed too: plain error
        evidence = None
    if not evidence or not evidence.citations:
        return Answer(status="error", text=f"{MODEL_FAILED_TEXT} No matching sources found.",
                      trace=[*trace, "Fallback: no permitted search results"], **base)
    lines = evidence.text.removeprefix("Baseline evidence found:\n")
    return Answer(
        status="error",
        text=f"{MODEL_FAILED_TEXT} These permitted sources matched your question:\n{lines}",
        citations=evidence.citations,
        evidence_ids=evidence.evidence_ids,
        warnings=["No answer was generated. The sources are shown unchecked: read them "
                  "yourself before replying to a customer."],
        trace=[*trace, f"Fallback: showed {len(evidence.citations)} permitted search "
                       "results without a model"],
        **base,
    )


def _run_with_one_retry(run_agent, question, ctx, conversation_id, history, trace):
    """Retry once after a rate limit (short wait) or a malformed final answer."""

    try:
        return run_agent(question, ctx, conversation_id, history)
    except Exception as error:  # noqa: BLE001
        name = type(error).__name__
        if name == "RateLimitError":
            wait = _retry_wait_seconds(error)
            trace.append(f"Rate limited by the provider; retrying once after {wait:.0f} s")
            time.sleep(wait)
        elif "tool_use_failed" in str(error) or "output_parse_failed" in str(error):
            # gpt-oss sometimes emits a garbled tool call or plain reasoning text.
            trace.append("Model output could not be parsed; retrying once")
        else:
            raise
        # Fresh thread for the retry so a half-finished turn is not replayed.
        return run_agent(question, ctx, f"{conversation_id}:retry", history)


def answer_with_agent(
    question: str,
    employee: EmployeeContext,
    conversation_id: str = "default",
    data_root: Path = Path("data/raw"),
    retrieval_mode: RetrievalMode = DEFAULT_RETRIEVAL_MODE,
    index_dir: Path = DEFAULT_INDEX_DIR,
    history: list[tuple[str, str]] | None = None,
    db_path: Path | None = None,
) -> Answer:
    """Run the bounded agent and turn its output into the shared Answer contract."""

    # Imported here so the baseline keeps working without any model package setup.
    from company_assistant import actions
    from company_assistant.agent.assistant import MAX_TOOL_CALLS, run_agent
    from company_assistant.database import DATABASE_PATH
    from company_assistant.security import filter_permitted
    from company_assistant.tools import AgentContext

    refusal = restricted_topic_refusal(question, employee, retrieval_mode, conversation_id)
    if refusal:
        return refusal

    documents, github_status = load_all_documents_with_status(data_root)
    trace = [
        _employee_line(employee),
        "Loaded local exports",
        f"GitHub source: {github_status.mode} - {github_status.detail}",
    ]
    if retrieval_mode != "lexical":
        trace.append(sync(documents, index_dir).summary())
    ctx = AgentContext(
        employee=employee,
        documents=documents,
        github_status=github_status,
        retrieval_mode=retrieval_mode,
        index_dir=index_dir,
        db_path=db_path or DATABASE_PATH,
    )
    base = {"retrieval_mode": retrieval_mode, "conversation_id": conversation_id}
    try:
        run = _run_with_one_retry(run_agent, question, ctx, conversation_id, history, trace)
    except ValueError as error:  # e.g. missing GROQ_API_KEY: say so, never guess
        return Answer(status="error", text=f"Model not configured: {error}",
                      trace=[*trace, "Agent not started"], **base)
    except Exception as error:  # noqa: BLE001 - provider/network failure
        return _model_failed_fallback(question, employee, data_root, retrieval_mode,
                                      index_dir, [*trace, f"Agent failed: {type(error).__name__}"],
                                      base)

    trace += run.tool_trace
    trace.append(f"{run.tool_calls} tool calls (limit {MAX_TOOL_CALLS}), {run.seconds} s")
    proposal = actions.get_proposal(ctx.proposals[-1]) if ctx.proposals else None
    if run.answer is None:
        return Answer(
            status="error",
            text="The agent stopped before producing an answer (call limit reached).",
            trace=trace, action_proposal=proposal, **base,
        )

    # Citation check: keep only IDs returned by a tool in this run AND still
    # permitted now; everything else is removed and flagged.
    permitted_ids = {d.source_id for d in filter_permitted(documents, employee)}
    by_id = {d.source_id: d for d in documents}
    citations, warnings = [], list(run.answer.warnings)
    for source_id in dict.fromkeys(run.answer.cited_source_ids):
        item = run.returned.get(source_id)
        is_db = source_id.startswith("DB-")
        if item is None or (not is_db and source_id not in permitted_ids):
            warnings.append(f"Removed unsupported citation {source_id}")
            continue
        document = by_id.get(source_id)
        citations.append(
            Citation(
                source_id=source_id,
                title=document.title if document else
                f"{item.get('subject') or item.get('name')} (database)",
                source_type=document.source_type if document else "database",
                source_path=document.source_path if document else str(ctx.db_path),
                occurred_at=document.occurred_at if document else None,
                url=_optional_str(document.metadata.get("url")) if document else None,
            )
        )
    status = run.answer.status or ("answered" if citations else "insufficient_evidence")
    # A pure action confirmation ("proposal pending") is not a factual claim.
    if status == "answered" and not citations and proposal is None:
        status = "error"
        warnings.append("Answer had no valid citation, so it is not trusted")
    # Trust warnings decided by code, not by the model.
    for citation in citations:
        document = by_id.get(citation.source_id)
        if document and document.metadata.get("status") == "archived":
            warnings.append(
                f"{citation.source_id} is an archived document and is not current"
            )
    if github_status.mode == "fallback" and any(
        c.source_type == "github" for c in citations
    ):
        warnings.append(
            "Live GitHub is unavailable: work items come from the local export "
            "and may be outdated"
        )
    text = run.answer.answer
    if run.answer.inference_or_uncertainty:
        text += f"\n\n*Inference / uncertainty:* {run.answer.inference_or_uncertainty}"
    return Answer(
        status=status, text=text, citations=citations, trace=trace,
        warnings=warnings, action_proposal=proposal,
        evidence_ids=list(run.returned), **base,
    )
