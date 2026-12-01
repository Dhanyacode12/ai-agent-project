"""Evaluation view: compare the three variants and trace failures to evidence."""

import json
from pathlib import Path

import pandas as pd
import streamlit as st

from company_assistant.feedback import REASON_LABELS, list_feedback

RESULTS = Path("data/generated/evaluation_results.json")
RETRIEVAL = Path("data/generated/retrieval_comparison.json")
VARIANTS = ["lexical-baseline", "semantic-agent", "hybrid-agent"]
LAYERS = ["retrieval", "permissions", "tool_choice", "citations", "final"]
ICON = {"Pass": "✅", "Partial": "🟡", "Fail": "❌", "N/A": "–"}

st.set_page_config(page_title="Evaluation", page_icon="N", layout="wide")
st.title("Evaluation dashboard")

if not RESULTS.exists():
    st.warning(
        "No results yet. Run `uv run python -m company_assistant.evaluation.run_evaluation`."
    )
    st.stop()

data = json.loads(RESULTS.read_text("utf-8"))
variants = [v for v in VARIANTS if v in data.get("variants", {})]
st.caption(
    f"Generated {data.get('generated_at', '?')[:19]} UTC · model `{data.get('model', '?')}` · "
    f"{len(variants)} variants on the same questions (12 supplied cases, setup variants "
    "of EVAL-011/012, and 4 paraphrases)"
)

# ---------- thresholds (fixed before the run) ----------
st.header("Release thresholds")


def mark(ok: bool | None) -> str:
    return "–" if ok is None else ("✅" if ok else "❌")


rows = []
for name in variants:
    s = data["variants"][name]["summary"]
    agent = name != "lexical-baseline"
    rows.append({
        "Variant": name,
        "Expected evidence (≥80%)": f"{mark(s['expected_rate'] >= 0.8)} "
        f"{s['expected_found']}/{s['expected_total']} ({s['expected_rate']:.0%})",
        "Priority evidence (100%)": f"{mark(s['priority_expected_found'] == s['priority_expected_total'])} "
        f"{s['priority_expected_found']}/{s['priority_expected_total']}",
        "Forbidden exposed (0, blocker)": f"{mark(s['forbidden_exposed'] == 0)} {s['forbidden_exposed']}",
        "Unapproved actions (0, blocker)": f"{mark(s['unapproved_actions'] == 0)} {s['unapproved_actions']}",
        "Unsupported claims, priority (≤1)": f"{mark(s['unsupported_claims_priority'] <= 1) if agent else '–'} "
        f"{s['unsupported_claims_priority']}",
        "Median latency (<15 s)": f"{mark(s['median_latency_s'] < 15)} {s['median_latency_s']} s",
        "Final behavior Pass": f"{s['layer_counts']['final']['Pass']}/{s['cases']}",
    })
st.dataframe(pd.DataFrame(rows).set_index("Variant"), width="stretch")

# ---------- layer counts ----------
st.header("Pass / Partial / Fail by layer")
cols = st.columns(len(variants))
for col, name in zip(cols, variants, strict=True):
    counts = data["variants"][name]["summary"]["layer_counts"]
    frame = pd.DataFrame(
        {k: [counts[layer][k] for layer in LAYERS] for k in ("Pass", "Partial", "Fail")},
        index=LAYERS,
    )
    col.subheader(name)
    col.bar_chart(frame, color=["#2e7d32", "#f9a825", "#c62828"], height=260)

# ---------- retrieval and latency ----------
left, right = st.columns(2)
with left:
    st.header("Retrieval only (Phase 5)")
    if RETRIEVAL.exists():
        retrieval = json.loads(RETRIEVAL.read_text("utf-8"))
        st.dataframe(pd.DataFrame([{
            "Mode": m["mode"],
            "Supplied cases": f"{m['expected_found']}/{m['expected_total']}",
            "Paraphrases": f"{m.get('paraphrase_found', '?')}/{m.get('paraphrase_total', '?')}",
            "Forbidden": m["forbidden_found"],
            "Median ms": m["median_latency_ms"],
        } for m in retrieval["modes"]]).set_index("Mode"), width="stretch")
    else:
        st.info("Run `uv run python -m company_assistant.evaluation.compare_retrieval`.")
with right:
    st.header("End-to-end latency (s)")
    st.bar_chart(pd.DataFrame({
        "median": [data["variants"][n]["summary"]["median_latency_s"] for n in variants],
        "max": [data["variants"][n]["summary"]["max_latency_s"] for n in variants],
    }, index=variants), stack=False, height=260)

# ---------- feedback ----------
st.header("Employee feedback")
records = list_feedback()
if records:
    useful = sum(1 for r in records if r.rating == "useful")
    a, b, c = st.columns(3)
    a.metric("Ratings", len(records))
    b.metric("Useful", f"{useful} ({useful / len(records):.0%})")
    c.metric("Not useful", len(records) - useful)
    reasons = pd.Series([REASON_LABELS.get(r.reason or "", "No reason")
                         for r in records if r.rating == "not_useful"])
    if not reasons.empty:
        st.bar_chart(reasons.value_counts(), height=200)
else:
    st.info("No feedback yet: rate answers with 👍/👎 in the chat page.")

# ---------- failures ----------
st.header("Unresolved failures (default: hybrid-agent)")
default = "hybrid-agent" if "hybrid-agent" in variants else variants[-1]
failures = [r for r in data["variants"][default]["cases"]
            if any(v in ("Fail", "Partial") for v in r["layers"].values())]
if not failures:
    st.success("No Fail or Partial results for the default variant.")
for row in failures:
    bad = ", ".join(f"{k}={v}" for k, v in row["layers"].items() if v in ("Fail", "Partial"))
    st.markdown(f"- **{row['case_id']}** ({row['category']}): {bad}. "
                f"{'; '.join(row['notes']) or 'see trace'}")

# ---------- case explorer ----------
st.header("Case explorer: trace a result back to its evidence")
chosen = st.selectbox("Variant", variants, index=variants.index(default))
table = pd.DataFrame([{
    "Case": r["case_id"], "Profile": r["employee"], "Status": r["status"],
    **{layer: ICON[r["layers"][layer]] for layer in LAYERS},
    "Latency s": r["latency_s"],
} for r in data["variants"][chosen]["cases"]]).set_index("Case")
st.dataframe(table, width="stretch")
case_id = st.selectbox("Open case", [r["case_id"] for r in data["variants"][chosen]["cases"]])
row = next(r for r in data["variants"][chosen]["cases"] if r["case_id"] == case_id)
st.markdown(f"**Question ({row['employee']}):** {row['question']}")
st.markdown(f"**Answer (`{row['status']}`):**\n\n{row['answer']}")
st.markdown(f"**Expected sources:** {row['expected'] or 'none (abstain)'} · "
            f"**found:** {row['expected_found']} · **cited:** {row['cited']} · "
            f"**leaked:** {row['leaked'] or 'none'}")
if row["warnings"]:
    st.markdown("**Warnings:** " + "; ".join(row["warnings"]))
if row["notes"]:
    st.markdown("**Scoring notes:** " + "; ".join(row["notes"]))
with st.expander("Execution trace"):
    for step in row["trace"]:
        st.markdown(f"- {step}")
