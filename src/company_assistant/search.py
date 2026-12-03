"""One entry point for the three comparable retrieval modes."""

from pathlib import Path

from company_assistant.indexing import DEFAULT_INDEX_DIR, semantic_search
from company_assistant.models import (
    CompanyDocument,
    EmployeeContext,
    RetrievalMode,
    SearchResult,
)
from company_assistant.retrieval import lexical_search

# Reciprocal Rank Fusion constant: the usual value from the original RRF paper.
RRF_K = 60
CANDIDATES_PER_MODE = 10


def hybrid_search(
    query: str,
    documents: list[CompanyDocument],
    employee: EmployeeContext,
    limit: int = 4,
    index_dir: Path = DEFAULT_INDEX_DIR,
) -> list[SearchResult]:
    """Merge lexical and semantic lists by rank: score = sum of 1 / (60 + rank).

    Only positions are used, because a lexical word-overlap score and a cosine
    similarity are not on the same scale. A source found by both lists rises.
    """

    lists = [
        lexical_search(query, documents, employee, limit=CANDIDATES_PER_MODE),
        semantic_search(
            query, documents, employee, limit=CANDIDATES_PER_MODE, index_dir=index_dir
        ),
    ]
    scores: dict[str, float] = {}
    by_id: dict[str, CompanyDocument] = {}
    for results in lists:
        for rank, result in enumerate(results, start=1):
            source_id = result.document.source_id
            scores[source_id] = scores.get(source_id, 0.0) + 1.0 / (RRF_K + rank)
            by_id[source_id] = result.document
    ranked = sorted(scores, key=scores.get, reverse=True)[:limit]
    return [SearchResult(document=by_id[s], score=round(scores[s], 5)) for s in ranked]


def search(
    query: str,
    documents: list[CompanyDocument],
    employee: EmployeeContext,
    mode: RetrievalMode = "lexical",
    limit: int = 4,
    index_dir: Path = DEFAULT_INDEX_DIR,
) -> list[SearchResult]:
    if mode == "lexical":
        return lexical_search(query, documents, employee, limit=limit)
    if mode == "semantic":
        return semantic_search(query, documents, employee, limit, index_dir)
    if mode == "hybrid":
        return hybrid_search(query, documents, employee, limit, index_dir)
    raise ValueError(f"Unknown retrieval mode: {mode}")
