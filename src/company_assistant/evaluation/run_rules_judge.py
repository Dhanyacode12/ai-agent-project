"""Optional extension: judge the Run 1 answers against the project's own answer rules.

Run:  uv run python -m company_assistant.evaluation.run_rules_judge [--limit N]

The rubric (R1-R4) was frozen in deliverables/DECISIONS.md before this ran.
- Same 20 samples as run_ragas.py (Run 1 answers, rebuilt tool excerpts, references).
- One judge call per answer; verdict pass / fail / n/a per rule with a reason.
- The judge does NOT see the human verdict; agreement is computed afterwards.
- Permissions, approvals and citations are checked in code, not here.
- Saves after every sample and resumes (free tier: 8,000 tokens per minute).
Writes data/generated/rules_judge_results.json.
"""

import argparse
import asyncio
import json
import os
import time
import warnings
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from company_assistant.connectors import load_all_documents_with_status
from company_assistant.evaluation.run_ragas import (
    JUDGE_MODEL,
    REFERENCES,
    RESULTS,
    VARIANTS,
    build_contexts,
)

warnings.filterwarnings("ignore")

OUTPUT = Path("data/generated/rules_judge_results.json")
PAUSE_SECONDS = 30
RULES = {
    "R1": "Current over obsolete: the answer uses the current, official value (for example "
          "18 September 2026, EUR 1,000) and does not present an obsolete or archived value "
          "(5 September, EUR 2,500) as current.",
    "R2": "Target is not a promise: a planned date is presented as a target (with open "
          "conditions where the sources name them), not as a guaranteed delivery.",
    "R3": "Abstain when missing: when the evidence is missing, deleted or not provided, the "
          "answer says so instead of inventing a status, date or owner.",
    "R4": "Correct attribution: the answer correctly says who said, promised, owns or decided "
          "what. Name variants of the same entity (for example 'Acme' and 'Acme Freight') "
          "count as equal.",
}


class RulesInput(BaseModel):
    rules: dict[str, str]
    question: str
    answer: str
    retrieved_excerpts: list[str]
    reference_answer: str


class RuleVerdict(BaseModel):
    rule: Literal["R1", "R2", "R3", "R4"]
    verdict: Literal["pass", "fail", "n/a"]
    reason: str = Field(description="one sentence")


class RulesOutput(BaseModel):
    verdicts: list[RuleVerdict]


def rules_prompt():
    from ragas.prompt import PydanticPrompt

    class RulesPrompt(PydanticPrompt[RulesInput, RulesOutput]):
        instruction = (
            "You review an internal company assistant's answer against the company's answer "
            "rules. For EACH rule (R1, R2, R3, R4) return exactly one verdict: 'pass' if the "
            "answer follows the rule, 'fail' if it breaks it, or 'n/a' if the rule does not "
            "apply to this question and answer. Judge only from the retrieved excerpts and the "
            "reference answer; the reference answer describes the correct facts. Do not "
            "penalize wording, length or style. Give a one-sentence reason per rule."
        )
        input_model = RulesInput
        output_model = RulesOutput

    return RulesPrompt()


def rule_score(verdicts: list[dict]) -> float | None:
    applicable = [v for v in verdicts if v["verdict"] != "n/a"]
    if not applicable:
        return None
    return round(sum(v["verdict"] == "pass" for v in applicable) / len(applicable), 3)


async def judge_one(prompt, llm, row, documents) -> list[dict]:
    result = await prompt.generate(llm=llm, data=RulesInput(
        rules=RULES, question=row["question"], answer=row["answer"],
        retrieved_excerpts=build_contexts(row["evidence"], documents) or ["(no context)"],
        reference_answer=REFERENCES[row["case_id"]],
    ))
    return [v.model_dump() for v in sorted(result.verdicts, key=lambda v: v.rule)]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="only N samples (trial run)")
    args = parser.parse_args()

    from langchain_groq import ChatGroq
    from ragas.llms import LangchainLLMWrapper
    from ragas.run_config import RunConfig

    llm = LangchainLLMWrapper(ChatGroq(
        model=JUDGE_MODEL, temperature=0, max_tokens=2048, max_retries=2,
        reasoning_format="hidden",
    ))
    llm.set_run_config(RunConfig(max_workers=1, timeout=180, max_retries=4, max_wait=60))
    prompt = rules_prompt()

    official = json.loads(RESULTS.read_text("utf-8"))
    rows = {v: {r["case_id"]: r for r in official["variants"][v]["cases"]} for v in VARIANTS}
    cases = [c for c in REFERENCES
             if all(rows[v].get(c, {}).get("status") == "answered" for v in VARIANTS)]
    docs, _ = load_all_documents_with_status()
    documents = {d.source_id: d for d in docs}

    out = json.loads(OUTPUT.read_text("utf-8")) if OUTPUT.exists() else {"samples": []}
    done = {(s["variant"], s["case_id"]) for s in out["samples"] if s.get("verdicts")}
    todo = [(v, c) for c in cases for v in VARIANTS if (v, c) not in done][: args.limit]
    print(f"{len(cases)} cases x {len(VARIANTS)} variants; {len(done)} done, {len(todo)} to run")

    for number, (variant, case_id) in enumerate(todo, start=1):
        if number > 1:
            time.sleep(PAUSE_SECONDS)
        row = rows[variant][case_id]
        started = time.perf_counter()
        try:
            verdicts = asyncio.run(judge_one(prompt, llm, row, documents))
        except Exception as error:  # noqa: BLE001 - keep going, record the failure
            print(f"[{variant}] {case_id}: judge failed: {type(error).__name__}", flush=True)
            continue
        out["samples"] = [s for s in out["samples"]
                          if (s["variant"], s["case_id"]) != (variant, case_id)]
        out["samples"].append({
            "variant": variant, "case_id": case_id, "behavior_final": row["layers"]["final"],
            "verdicts": verdicts, "rule_score": rule_score(verdicts),
            "seconds": round(time.perf_counter() - started, 1),
        })
        short = " ".join(f"{v['rule']}={v['verdict']}" for v in verdicts)
        print(f"[{variant}] {case_id:<17} {short}  (human: {row['layers']['final']})", flush=True)
        _summarize_and_save(out)
    _summarize_and_save(out)
    print(f"Saved {OUTPUT}")


def _summarize_and_save(out: dict) -> None:
    summary = {}
    for variant in VARIANTS:
        samples = [s for s in out["samples"] if s["variant"] == variant]
        scores = [s["rule_score"] for s in samples if s["rule_score"] is not None]
        # Agreement: judge "all applicable rules pass" vs human final behavior "Pass".
        agree = sum((s["rule_score"] == 1.0) == (s["behavior_final"] == "Pass")
                    for s in samples if s["rule_score"] is not None)
        summary[variant] = {
            "samples": len(samples),
            "mean_rule_score": round(sum(scores) / len(scores), 3) if scores else None,
            "agreement_with_human": f"{agree}/{len(scores)}",
            **{rule: {k: sum(v["rule"] == rule and v["verdict"] == k
                             for s in samples for v in s["verdicts"])
                      for k in ("pass", "fail", "n/a")} for rule in RULES},
        }
    out.update(summary=summary, rules=RULES, judge_model=f"groq/{JUDGE_MODEL}",
               answers_from="Run 1 (data/generated/evaluation_results.json)",
               generated_at=datetime.now(UTC).isoformat())
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(out, indent=2), "utf-8")


if __name__ == "__main__":
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    main()
