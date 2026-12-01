"""Minimal supplied interface for the Northstar internal assistant project."""

import streamlit as st

from company_assistant.api import EMPLOYEES
from company_assistant.connectors import load_github_source
from company_assistant.indexing import load_manifest
from company_assistant.models import Answer
from company_assistant.service import DEFAULT_RETRIEVAL_MODE, answer_with_baseline


def render_answer(answer: Answer) -> None:
    """Render the complete answer so citations survive Streamlit reruns."""

    st.caption(f"Status: `{answer.status}` | Retrieval: `{answer.retrieval_mode}`")
    st.markdown(answer.text)
    if answer.citations:
        with st.expander("Sources"):
            for citation in answer.citations:
                date = (
                    citation.occurred_at.date().isoformat()
                    if citation.occurred_at
                    else "No date"
                )
                title = (
                    f"[{citation.title}]({citation.url})"
                    if citation.url
                    else citation.title
                )
                st.markdown(
                    f"- **{citation.source_id}** - {title} "
                    f"(`{citation.source_type}`, {date})"
                )
    with st.expander("Execution trace"):
        for step in answer.trace:
            st.markdown(f"- {step}")
    if answer.action_proposal:
        st.warning("Action awaiting separate approval")
        st.markdown(f"**Action:** {answer.action_proposal.action_type}")
        st.markdown(f"**Destination:** {answer.action_proposal.destination}")
        st.json(answer.action_proposal.payload)


st.set_page_config(page_title="Northstar Assistant", page_icon="N", layout="centered")
st.title("Northstar Internal Assistant")
st.caption("Permission-aware company knowledge prototype")

employee_id = st.selectbox(
    "Fictional employee profile",
    options=list(EMPLOYEES),
    format_func=lambda key: f"{EMPLOYEES[key].display_name} - {EMPLOYEES[key].role}",
)

with st.sidebar:
    st.header("Prototype status")
    modes = ["hybrid", "semantic", "lexical"]
    retrieval_mode = st.radio(
        "Retrieval mode",
        modes,
        index=modes.index(DEFAULT_RETRIEVAL_MODE),
        help="Hybrid is the evaluated default (Phase 5). The others are for comparison.",
    )
    st.info("Evidence-only mode: no language model is called yet (agent: Phase 6).")
    manifest = load_manifest()
    if manifest and manifest.last_indexed_at:
        st.caption(
            f"Index: {len(manifest.sources)} sources, {manifest.chunking} chunks, "
            f"last indexed {manifest.last_indexed_at:%Y-%m-%d %H:%M} UTC"
        )
    else:
        st.caption("Index: not built yet (built on the first semantic/hybrid question)")
    _, github_status = load_github_source()
    github_message = (
        f"**GitHub: {github_status.mode}**  \n{github_status.detail}  \n"
        f"Checked {github_status.checked_at:%H:%M:%S} UTC"
    )
    if github_status.mode == "live":
        st.success(github_message)
    else:
        st.warning(github_message)

if "messages" not in st.session_state:
    st.session_state.messages = []

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        if message["role"] == "user":
            st.markdown(message["content"])
        else:
            render_answer(Answer.model_validate(message["answer"]))

if question := st.chat_input("Ask about projects, customers, policies, or work items"):
    st.session_state.messages.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)

    with st.spinner("Searching permitted sources..."):
        answer = answer_with_baseline(
            question, EMPLOYEES[employee_id], retrieval_mode=retrieval_mode
        )
    with st.chat_message("assistant"):
        render_answer(answer)
    st.session_state.messages.append(
        {"role": "assistant", "answer": answer.model_dump(mode="json")}
    )
