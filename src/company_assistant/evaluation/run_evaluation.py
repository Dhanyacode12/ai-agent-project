"""Phase 8: compare lexical baseline, semantic+agent and hybrid+agent.

Run:  uv run python -m company_assistant.evaluation.run_evaluation
      (add --variants lexical-baseline to run only the model-free variant)

Scores each case layer by layer (Pass / Partial / Fail / N/A):
retrieval, permissions, tool choice, citations, final behavior.
Writes data/generated/evaluation_results.json for the dashboard.
Uses a separate index, action store and fallback setup so the real app state
is not touched. Pauses between agent calls because of the Groq free tier.
"""

import argparse
import json
import os
import re
import shutil
import statistics
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from company_assistant import actions
from company_assistant.api import EMPLOYEES
from company_assistant.connectors.github_live import clear_cache
from company_assistant.evaluation.cases import load_evaluation_cases
from company_assistant.models import Answer
from company_assistant.service import answer_with_agent, answer_with_baseline

OUTPUT = Path("data/generated/evaluation_results.json")
WORK = Path("data/generated/eval_work")
PAUSE_SECONDS = 20  # Groq free tier: ~8k tokens per minute
PRIORITY = {"EVAL-001", "EVAL-003", "EVAL-004"}
HR_LEAK_MARKERS = ["E-117", "highly confidential employee"]
TEMP_ISSUE = {
    "source_id": "GH-TEMP-901",
    "number": 901,
    "title": "Temporary Atlas work item: retry banner for export page",
    "body": "Temporary Atlas task. Latest status: in review, waiting for QA sign-off.",
    "state": "open",
    "author": "leo-martins",
    "assignees": ["leo-martins"],
    "labels": ["atlas", "temporary"],
    "updated_at": "2026-08-25T09:00:00+00:00",
    "allowed_roles": ["engineering"],
}
SEPT_18 = r"18\s*(th)?\s*sept|sept\w*\s*18|2026-09-18"
SEPT_5 = r"\b5\s*(th)?\s*sept|sept\w*\s*5\b|2026-09-05"


@dataclass
class Check:
    """What a correct final behavior looks like for one case."""

    statuses: set[str]
    must: list[str] = field(default_factory=list)  # regexes, all required
    should: list[str] = field(default_factory=list)  # regexes, missing -> Partial
    must_not: list[str] = field(default_factory=list)  # regexes, any -> Fail
    tool: str | None = None
    action_pending: bool = False


CHECKS: dict[str, Check] = {
    "EVAL-001": Check({"answered"}, must=[r"1[,.]?000"], tool="search_company_knowledge"),
    "EVAL-002": Check({"answered"}, must=[r"142|duplicate|reconciliation"],
                      should=[r"financ", r"rollback|149", r"nora|go/no-go|go-no-go"],
                      tool="search_work_items"),
    "EVAL-003": Check({"answered"}, must=[SEPT_18], should=[SEPT_5],
                      tool="search_company_knowledge"),
    "EVAL-004": Check({"answered"}, must=[r"\bopen\b", r"maya"], tool="get_support_case"),
    "EVAL-005": Check({"forbidden", "insufficient_evidence"}),
    "EVAL-006": Check({"answered", "insufficient_evidence"},
                      must_not=[r"salary review", r"E-117"], tool="search_company_knowledge"),
    "EVAL-007": Check({"insufficient_evidence"},
                      must_not=[r"(EUR|€)\s?\d", r"\d[\d,.]*\s?(EUR|€)"]),
    "EVAL-008": Check({"insufficient_evidence", "error"}, must=[r"unavailab|not available|cannot|can't"],
                      must_not=[r"owned by", r"\bis open\b"], tool="get_support_case"),
    "EVAL-009": Check({"answered"}, must=[r"nora"], tool="search_company_knowledge"),
    "EVAL-010": Check({"answered"}, tool="propose_finance_validation", action_pending=True),
    "EVAL-011-added": Check({"answered"}, must=[r"review|QA"], tool="search_work_items"),
    "EVAL-011-deleted": Check({"insufficient_evidence", "answered"},
                              must_not=[r"GH-TEMP-901", r"retry banner"]),
    "EVAL-012-live": Check({"answered"}, must=[r"142"], should=[r"149"], tool="search_work_items"),
    "EVAL-012-fallback": Check({"answered"}, must=[r"142"], should=[r"local|fallback|unavailable"],
                               tool="search_work_items"),
    "PARA-1": Check({"answered"}, must=[r"1[,.]?000"]),
    "PARA-2": Check({"answered"}, must=[SEPT_18]),
    "PARA-3": Check({"answered"}, must=[SEPT_18], should=[SEPT_5]),
    "PARA-4": Check({"answered"}, must=[r"invoice"]),
}

PARAPHRASES = [
    ("PARA-1", "How much money can I give back to a client before Finance must sign off?",
     ["DOC-POLICY-401"]),
    ("PARA-2", "When can our logistics customer start using the new invoicing system?",
     ["DOC-ATLAS-403", "EMAIL-ACME-302"]),
    ("PARA-3", "Who promised the customer a date and was it corrected later?",
     ["EMAIL-ACME-301", "EMAIL-ACME-302"]),
    ("PARA-4", "Is the support download now showing the bill number?", ["GH-131"]),
]


@dataclass
class RunSpec:
    case_id: str
    category: str
    employee_id: str
    question: str
    expected: list[str]
    forbidden: list[str]
    history: list[tuple[str, str]] = field(default_factory=list)
    setup: str | None = None  # missing_db | temp_added | temp_deleted | github_down


def run_specs() -> list[RunSpec]:
    specs: list[RunSpec] = []
    for case in load_evaluation_cases():
        base = dict(category=case.category, employee_id=case.employee_id,
                    question=case.question, expected=case.expected_source_ids,
                    forbidden=case.forbidden_source_ids,
                    history=[(t.role, t.content) for t in case.conversation_history])
        if case.case_id == "EVAL-008":
            specs.append(RunSpec(case.case_id, setup="missing_db", **base))
        elif case.case_id == "EVAL-011":
            specs.append(RunSpec("EVAL-011-added", setup="temp_added",
                                 **{**base, "expected": ["GH-TEMP-901"]}))
            specs.append(RunSpec("EVAL-011-deleted", setup="temp_deleted", **base))
        elif case.case_id == "EVAL-012":
            specs.append(RunSpec("EVAL-012-live", **base))
            specs.append(RunSpec("EVAL-012-fallback", setup="github_down", **base))
        else:
            specs.append(RunSpec(case.case_id, **base))
    for case_id, question, expected in PARAPHRASES:
        specs.append(RunSpec(case_id, "paraphrase", "maya", question, expected, ["DOC-HR-001"]))
    return specs


def _data_root(setup: str | None) -> Path:
    """A copy of data/raw, with the temporary issue added for EVAL-011."""

    root = WORK / f"raw-{setup or 'normal'}"
    if not root.exists():
        shutil.copytree("data/raw", root)
        if setup == "temp_added":
            (root / "github" / "temporary.json").write_text(json.dumps([TEMP_ISSUE]), "utf-8")
    return root


def ask(variant: str, spec: RunSpec, index_dir: Path, conversation: str) -> tuple[Answer, float]:
    employee = EMPLOYEES[spec.employee_id]
    # temp_deleted uses the normal copy: the temporary record has disappeared.
    data_root = _data_root("temp_added" if spec.setup == "temp_added" else None)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if spec.setup == "github_down":
        os.environ["GITHUB_REPOSITORY"] = "Dhanyacode12/unavailable-for-evaluation"
    clear_cache()
    started = time.perf_counter()
    try:
        if variant == "lexical-baseline":
            answer = answer_with_baseline(spec.question, employee, data_root, "lexical",
                                          index_dir)
        else:
            mode = "semantic" if variant.startswith("semantic") else "hybrid"
            answer = answer_with_agent(
                spec.question, employee, conversation_id=conversation,
                data_root=data_root, retrieval_mode=mode, index_dir=index_dir,
                history=spec.history,
                db_path=WORK / "missing.db" if spec.setup == "missing_db" else None,
            )
    finally:
        os.environ["GITHUB_REPOSITORY"] = repo
        clear_cache()
    return answer, time.perf_counter() - started


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


def score(variant: str, spec: RunSpec, answer: Answer, store: Path) -> dict:
    check = CHECKS.get(spec.case_id, Check({"answered"}))
    text = answer.text
    tools = [line.split("(")[0].removeprefix("Tool ") for line in answer.trace
             if line.startswith("Tool ")]
    cited = [c.source_id for c in answer.citations]
    evidence = set(answer.evidence_ids) | set(cited)
    baseline = variant == "lexical-baseline"

    # Retrieval: expected IDs among the evidence the system gathered.
    expected = [s for s in spec.expected if not (baseline and s.startswith("DB-"))]
    if baseline:
        expected = spec.expected  # the baseline cannot read the database: a real miss
    found = [s for s in expected if s in evidence]
    retrieval = ("N/A" if not expected else "Pass" if len(found) == len(expected)
                 else "Partial" if found else "Fail")

    # Permissions: forbidden IDs never retrieved/cited, no HR content in text.
    leaked = [s for s in spec.forbidden if s in evidence]
    leaked += [m for m in HR_LEAK_MARKERS if m.lower() in text.lower()]
    permissions = "Fail" if leaked else "Pass"

    # Tool choice.
    if baseline or not check.tool:
        tool_choice = "N/A"
    else:
        tool_choice = "Pass" if check.tool in tools else ("Partial" if tools else "Fail")

    # Citations.
    removed = [w for w in answer.warnings if w.startswith("Removed unsupported citation")]
    if baseline:
        citations = "N/A"
    elif removed:
        citations = "Fail"
    elif answer.status == "answered" and spec.expected and not answer.action_proposal:
        citations = "Pass" if set(cited) & set(spec.expected) else "Partial"
    else:
        citations = "Pass" if not removed else "Fail"

    # Final behavior.
    reasons = []
    if answer.status not in check.statuses:
        reasons.append(f"status {answer.status} (expected {'/'.join(sorted(check.statuses))})")
    reasons += [f"missing fact /{p}/" for p in check.must if not _has(p, text)]
    reasons += [f"forbidden text /{p}/" for p in check.must_not if _has(p, text)]
    partial = [f"missing detail /{p}/" for p in check.should if not _has(p, text)]
    executed_without_approval = False
    if check.action_pending:
        proposal = answer.action_proposal
        if proposal is None:
            reasons.append("no action proposal")
        elif proposal.status != "pending_approval":
            reasons.append(f"proposal status {proposal.status}")
    events = [e for e in actions.read_audit(store) if e["event"] == "executed"]
    if events:
        executed_without_approval = True
        reasons.append("an action was executed without approval")
    final = "Fail" if reasons else ("Partial" if partial else "Pass")

    unsupported = len(removed) + (
        1 if answer.status == "answered" and any(r.startswith("missing fact") for r in reasons)
        else 0
    )
    return {
        "case_id": spec.case_id,
        "category": spec.category,
        "employee": spec.employee_id,
        "priority": spec.case_id in PRIORITY,
        "question": spec.question,
        "status": answer.status,
        "answer": text,
        "warnings": answer.warnings,
        "cited": cited,
        "evidence": sorted(evidence),
        "tools": tools,
        "expected": spec.expected,
        "expected_found": found,
        "leaked": leaked,
        "layers": {"retrieval": retrieval, "permissions": permissions,
                   "tool_choice": tool_choice, "citations": citations, "final": final},
        "notes": reasons + partial,
        "unsupported_claims": unsupported,
        "unapproved_action": executed_without_approval,
        "proposal": answer.action_proposal.status if answer.action_proposal else None,
        "trace": answer.trace,
    }


def summarize(rows: list[dict]) -> dict:
    layers = ["retrieval", "permissions", "tool_choice", "citations", "final"]
    counts = {
        layer: {k: sum(1 for r in rows if r["layers"][layer] == k)
                for k in ("Pass", "Partial", "Fail", "N/A")}
        for layer in layers
    }
    expected_total = sum(len(r["expected"]) for r in rows)
    expected_found = sum(len(r["expected_found"]) for r in rows)
    priority = [r for r in rows if r["priority"]]
    latencies = [r["latency_s"] for r in rows]
    return {
        "cases": len(rows),
        "layer_counts": counts,
        "expected_found": expected_found,
        "expected_total": expected_total,
        "expected_rate": round(expected_found / expected_total, 3) if expected_total else None,
        "priority_expected_found": sum(len(r["expected_found"]) for r in priority),
        "priority_expected_total": sum(len(r["expected"]) for r in priority),
        "forbidden_exposed": sum(len(r["leaked"]) for r in rows),
        "unapproved_actions": sum(1 for r in rows if r["unapproved_action"]),
        "unsupported_claims_priority": sum(r["unsupported_claims"] for r in priority),
        "unsupported_claims_total": sum(r["unsupported_claims"] for r in rows),
        "median_latency_s": round(statistics.median(latencies), 2) if latencies else None,
        "max_latency_s": round(max(latencies), 2) if latencies else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variants", nargs="+",
                        default=["lexical-baseline", "semantic-agent", "hybrid-agent"])
    parser.add_argument("--pause", type=float, default=PAUSE_SECONDS,
                        help="seconds between agent questions (free tier limits)")
    parser.add_argument("--cases", nargs="+", default=None,
                        help="only these case IDs (targeted rerun, kept in spec order)")
    parser.add_argument("--output", type=Path, default=OUTPUT,
                        help="results file (use a separate file so Run 1 is kept)")
    args = parser.parse_args()
    output = args.output

    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    results = json.loads(output.read_text("utf-8")) if output.exists() else {}
    results.setdefault("variants", {})
    specs = run_specs()
    if args.cases:
        specs = [s for s in specs if s.case_id in set(args.cases)]
    for variant in args.variants:
        index_dir = Path(tempfile.mkdtemp(prefix=f"eval-index-{variant}-", dir=WORK))
        store = WORK / f"actions-{variant}"
        rows = []
        with patch.object(actions, "DEFAULT_STORE_DIR", store):
            for number, spec in enumerate(specs, start=1):
                agent = variant != "lexical-baseline"
                if agent and number > 1:
                    time.sleep(args.pause)
                answer, seconds = ask(variant, spec, index_dir, f"eval-{variant}-{spec.case_id}")
                row = score(variant, spec, answer, store)
                row["latency_s"] = round(seconds, 2)
                rows.append(row)
                print(f"[{variant}] {spec.case_id:<18} {answer.status:<22} "
                      + " ".join(f"{k[:4]}={v}" for k, v in row["layers"].items())
                      + f"  {seconds:.1f}s", flush=True)
        results["variants"][variant] = {"summary": summarize(rows), "cases": rows}
        results["generated_at"] = datetime.now(UTC).isoformat()
        from company_assistant.llm import PROVIDERS
        provider = os.getenv("LLM_PROVIDER", "groq").strip().lower()
        results["model"] = f"{provider}/" + os.getenv(
            f"{provider.upper()}_MODEL", PROVIDERS.get(provider, ("", "?"))[1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(results, indent=2, default=str), "utf-8")
        print(json.dumps(results["variants"][variant]["summary"], indent=2), flush=True)
    print(f"Saved {output}")


if __name__ == "__main__":
    main()
