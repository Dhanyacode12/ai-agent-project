"""Interface-independent baseline assistant service."""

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
        trace=[*trace, "No language model or agent was used"],
    )
