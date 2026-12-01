"""Compare lexical, semantic and hybrid retrieval on the shared evaluation cases.

Run:  uv run python -m company_assistant.evaluation.compare_retrieval

Uses only the local exports (no network, no model API) so results are
reproducible. Database IDs (DB-*) are answered by a tool in Phase 6, not by the
index, so they are reported separately instead of counted as misses.
Writes data/generated/retrieval_comparison.json.
"""

import json
import statistics
import tempfile
import time
from pathlib import Path

from company_assistant.api import EMPLOYEES
from company_assistant.connectors import load_all_documents
from company_assistant.evaluation.cases import load_evaluation_cases
from company_assistant.indexing import Chunking, sync
from company_assistant.search import search

PRIORITY_CASES = {"EVAL-001", "EVAL-003", "EVAL-004"}  # Maya's 3 questions
MODES = ("lexical", "semantic", "hybrid")
LIMIT = 4
OUTPUT = Path("data/generated/retrieval_comparison.json")

# Maya's priority questions asked in everyday words (few shared keywords).
# Real employees paraphrase; the supplied cases mostly reuse document wording.
PARAPHRASE_CASES = [
    ("PARA-1", "How much money can I give back to a client before Finance must sign off?",
     ["DOC-POLICY-401"]),
    ("PARA-2", "When can our logistics customer start using the new invoicing system?",
     ["DOC-ATLAS-403", "EMAIL-ACME-302"]),
    ("PARA-3", "Who promised the customer a date and was it corrected later?",
     ["EMAIL-ACME-301", "EMAIL-ACME-302"]),
    ("PARA-4", "Is the support download now showing the bill number?",
     ["GH-131"]),
]


def run_mode(mode: str, documents, index_dir: Path) -> dict:
    rows = []
    cases = [
        (c.case_id, c.employee_id, c.question, c.expected_source_ids,
         c.forbidden_source_ids)
        for c in load_evaluation_cases()
    ] + [
        (case_id, "maya", question, expected, ["DOC-HR-001"])
        for case_id, question, expected in PARAPHRASE_CASES
    ]
    for case_id, employee_id, question, expected_ids, forbidden_ids in cases:
        employee = EMPLOYEES[employee_id]
        started = time.perf_counter()
        results = search(question, documents, employee, mode, LIMIT, index_dir)
        latency_ms = (time.perf_counter() - started) * 1000
        ids = [r.document.source_id for r in results]
        indexed_expected = [s for s in expected_ids if not s.startswith("DB-")]
        found = [s for s in indexed_expected if s in ids]
        ranks = [ids.index(s) + 1 for s in found]
        rows.append(
            {
                "case_id": case_id,
                "priority": case_id in PRIORITY_CASES,
                "paraphrase": case_id.startswith("PARA"),
                "employee": employee_id,
                "retrieved": ids,
                "expected_indexed": indexed_expected,
                "expected_found": found,
                "needs_tool": [s for s in expected_ids if s.startswith("DB-")],
                "first_expected_rank": min(ranks) if ranks else None,
                "forbidden_found": [s for s in forbidden_ids if s in ids],
                "latency_ms": round(latency_ms, 2),
            }
        )
    para = [r for r in rows if r["paraphrase"]]
    supplied = [r for r in rows if not r["paraphrase"]]
    expected_total = sum(len(r["expected_indexed"]) for r in supplied)
    priority = [r for r in rows if r["priority"]]
    return {
        "mode": mode,
        "expected_found": sum(len(r["expected_found"]) for r in supplied),
        "paraphrase_found": sum(len(r["expected_found"]) for r in para),
        "paraphrase_total": sum(len(r["expected_indexed"]) for r in para),
        "expected_total": expected_total,
        "priority_expected_found": sum(len(r["expected_found"]) for r in priority),
        "priority_expected_total": sum(len(r["expected_indexed"]) for r in priority),
        "priority_top1_hits": sum(1 for r in priority if r["first_expected_rank"] == 1),
        "forbidden_found": sum(len(r["forbidden_found"]) for r in rows),
        "median_latency_ms": round(statistics.median(r["latency_ms"] for r in rows), 2),
        "cases": rows,
    }


def build_index(documents, chunking: Chunking) -> tuple[Path, int]:
    folder = Path(tempfile.mkdtemp(prefix=f"index-{chunking}-"))
    report = sync(documents, folder, chunking=chunking)
    return folder, report.chunk_count


def main() -> None:
    documents = load_all_documents(Path("data/raw"))
    record_dir, record_chunks = build_index(documents, "record")
    fixed_dir, fixed_chunks = build_index(documents, "fixed")
    # Warm up the embedding model so the first case's latency is fair.
    search("warm up", documents, EMPLOYEES["maya"], "semantic", 1, record_dir)

    modes = [run_mode(mode, documents, record_dir) for mode in MODES]
    chunking = []
    for name, folder, count in (
        ("record", record_dir, record_chunks),
        ("fixed-200", fixed_dir, fixed_chunks),
    ):
        for mode in ("semantic", "hybrid"):
            result = run_mode(mode, documents, folder)
            chunking.append({"chunking": name, "chunks": count, **{
                k: v for k, v in result.items() if k != "cases"}})

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(
        json.dumps({"modes": modes, "chunking": chunking}, indent=2), "utf-8"
    )

    print(f"{'mode':<9} {'expected':>9} {'priority':>9} {'prio top1':>9} "
          f"{'paraphrase':>10} {'forbidden':>9} {'median ms':>9}")
    for m in modes:
        print(f"{m['mode']:<9} {m['expected_found']:>4}/{m['expected_total']:<4} "
              f"{m['priority_expected_found']:>4}/{m['priority_expected_total']:<4} "
              f"{m['priority_top1_hits']:>6}/2   "
              f"{m['paraphrase_found']:>5}/{m['paraphrase_total']:<4} "
              f"{m['forbidden_found']:>6}    "
              f"{m['median_latency_ms']:>8}")
    print("\nchunking comparison")
    for c in chunking:
        print(f"{c['chunking']:<10} {c['mode']:<9} chunks={c['chunks']:<3} "
              f"expected={c['expected_found']}/{c['expected_total']} "
              f"paraphrase={c['paraphrase_found']}/{c['paraphrase_total']} "
              f"prio_top1={c['priority_top1_hits']}/2 forbidden={c['forbidden_found']} "
              f"median_ms={c['median_latency_ms']}")
    print("\nper case (record chunking)")
    for row_set in zip(*(m["cases"] for m in modes), strict=True):
        print(row_set[0]["case_id"], " | ".join(
            f"{m}: {r['expected_found'] or '-'} rank={r['first_expected_rank']}"
            for m, r in zip(MODES, row_set, strict=True)))
    print(f"\nSaved {OUTPUT}")


if __name__ == "__main__":
    main()
