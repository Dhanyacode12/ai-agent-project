"""Streamlit interface for the Northstar internal assistant."""

import uuid

import streamlit as st

from company_assistant import actions, feedback
from company_assistant.api import EMPLOYEES
from company_assistant.connectors import load_github_source
from company_assistant.indexing import load_manifest
from company_assistant.models import ActionProposal, Answer
from company_assistant.service import (
    DEFAULT_RETRIEVAL_MODE,
    answer_with_agent,
    answer_with_baseline,
)

STATUS_ICONS = {
    "answered": "✅",
    "evidence_found": "📄",
    "insufficient_evidence": "🟡",
    "forbidden": "⛔",
    "error": "❌",
}


def render_answer(answer: Answer) -> None:
    """Render the complete answer so citations survive Streamlit reruns."""

    icon = STATUS_ICONS.get(answer.status, "")
    st.caption(
        f"{icon} Status: `{answer.status}` | Retrieval: `{answer.retrieval_mode}`"
    )
    st.markdown(answer.text)
    for warning in answer.warnings:
        st.warning(warning)
    if answer.citations:
        with st.expander(f"Sources ({len(answer.citations)})"):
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
                where = "" if citation.url else f"  \n  `{citation.source_path}`"
                st.markdown(
                    f"- **{citation.source_id}** - {title} "
                    f"(`{citation.source_type}`, {date}){where}"
                )
    with st.expander("Execution trace"):
        for step in answer.trace:
            st.markdown(f"- {step}")
    render_feedback(answer)
    if answer.action_proposal:
        render_action_status(answer.action_proposal.proposal_id)


def render_action_status(proposal_id: str) -> None:
    """Show the proposal's CURRENT status, not the status when the answer arrived."""

    try:
        status = actions.get_proposal(proposal_id).status
    except Exception:  # noqa: BLE001 - proposal store unavailable: show the id only
        status = "unknown"
    if status == "pending_approval":
        st.info(f"Proposed action `{proposal_id}`: approve or reject it in the approval panel.")
    elif status == "executed":
        st.success(f"Action `{proposal_id}` was approved and executed.")
    elif status == "rejected":
        st.warning(f"Action `{proposal_id}` was rejected. Nothing was executed.")
    elif status == "failed":
        st.error(f"Action `{proposal_id}` was approved but failed. See the audit log.")
    else:
        st.caption(f"Action `{proposal_id}`: status {status}.")


def render_feedback(answer: Answer) -> None:
    """👍/👎 with an optional reason category. Stores no question or answer text."""

    done: dict[str, str] = st.session_state.setdefault("feedback_done", {})
    if answer.answer_id in done:
        st.caption(f"Feedback recorded: {done[answer.answer_id]}. Thank you!")
        return
    choice = st.feedback("thumbs", key=f"fb-{answer.answer_id}")
    if choice is None:
        return
    record = feedback.FeedbackRecord(
        answer_id=answer.answer_id,
        rating="useful" if choice == 1 else "not_useful",
        retrieval_mode=answer.retrieval_mode,
        answer_status=answer.status,
    )
    if choice == 1:
        feedback.record_feedback(record)
        done[answer.answer_id] = "👍 useful"
        st.rerun()
    reason = st.selectbox(
        "What was wrong? (optional)",
        [None, *feedback.REASON_LABELS],
        format_func=lambda key: "Choose a reason" if key is None
        else feedback.REASON_LABELS[key],
        key=f"fb-reason-{answer.answer_id}",
    )
    if st.button("Send feedback", key=f"fb-send-{answer.answer_id}"):
        feedback.record_feedback(record.model_copy(update={"reason": reason}))
        label = feedback.REASON_LABELS[reason] if reason else "no reason"
        done[answer.answer_id] = f"👎 not useful ({label})"
        st.rerun()


def render_approval_panel(proposal_id: str, employee_key: str) -> None:
    """Approval controls in the sidebar: separate from the chat and the agent."""

    try:
        proposal: ActionProposal = actions.get_proposal(proposal_id)
    except actions.ActionError:
        return
    if proposal.status != "pending_approval":
        icon = {"executed": "✅", "rejected": "✖", "failed": "❌"}.get(proposal.status, "")
        st.caption(f"{icon} Last action `{proposal.proposal_id}`: {proposal.status}")
        return
    employee = EMPLOYEES[employee_key]
    with st.container(border=True):
        st.markdown("#### ⏳ Action awaiting your decision")
        st.markdown(
            f"**Proposal:** `{proposal.proposal_id}`  \n"
            f"**Operation:** {proposal.action_type}  \n"
            f"**Destination:** {proposal.destination}  \n"
            f"**Expected effect:** {proposal.expected_effect}  \n"
            f"**Requested by:** {proposal.requested_by}"
        )
        with st.expander("Exact payload", expanded=True):
            st.json(proposal.payload)
        with st.expander("Edit before approving"):
            with st.form(f"edit-{proposal_id}"):
                title = st.text_input("Title", str(proposal.payload["title"]))
                body = st.text_area("Body", str(proposal.payload["body"]))
                if st.form_submit_button("Save edit (stays pending)"):
                    _decide(actions.edit, proposal_id, employee, title=title, body=body)
        if st.button("✅ Approve and execute", key=f"approve-{proposal_id}",
                     width="stretch"):
            _decide(actions.approve, proposal_id, employee)
        if st.button("✖ Reject", key=f"reject-{proposal_id}", width="stretch"):
            _decide(actions.reject, proposal_id, employee)


def _decide(function, proposal_id, employee, **kwargs) -> None:
    try:
        function(proposal_id, employee, **kwargs)
    except actions.ActionError as error:
        st.error(f"Not allowed: {error}")
        return
    st.rerun()


st.set_page_config(page_title="Northstar Assistant", page_icon="N", layout="centered")
st.title("Northstar Internal Assistant")
st.caption("Permission-aware company knowledge prototype")

employee_id = st.selectbox(
    "Fictional employee profile",
    options=list(EMPLOYEES),
    format_func=lambda key: f"{EMPLOYEES[key].display_name} - {EMPLOYEES[key].role}",
)

# A new conversation (and agent memory thread) whenever the profile changes.
if st.session_state.get("employee_id") != employee_id:
    st.session_state.employee_id = employee_id
    st.session_state.conversation_id = f"ui-{uuid.uuid4().hex[:8]}"
    st.session_state.messages = []
    st.session_state.proposal_id = None

with st.sidebar:
    st.header("Prototype status")
    engine = st.radio(
        "Answer engine",
        ["Agent (Groq)", "Baseline evidence (no model)"],
        help="The agent writes a cited answer; the baseline only lists evidence.",
    )
    modes = ["hybrid", "semantic", "lexical"]
    retrieval_mode = st.radio(
        "Retrieval mode",
        modes,
        index=modes.index(DEFAULT_RETRIEVAL_MODE),
        help="Hybrid is the evaluated default (Phase 5). The others are for comparison.",
    )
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
    st.caption(f"Conversation: `{st.session_state.conversation_id}`")

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        if message["role"] == "user":
            st.markdown(message["content"])
        else:
            render_answer(Answer.model_validate(message["answer"]))

if question := st.chat_input("Ask about customers, release dates, cases or refunds"):
    st.session_state.messages.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)

    employee = EMPLOYEES[employee_id]
    with st.spinner("Checking permitted sources..."):
        if engine.startswith("Agent"):
            answer = answer_with_agent(
                question,
                employee,
                conversation_id=st.session_state.conversation_id,
                retrieval_mode=retrieval_mode,
            )
        else:
            answer = answer_with_baseline(
                question, employee, retrieval_mode=retrieval_mode
            )
    with st.chat_message("assistant"):
        render_answer(answer)
    st.session_state.messages.append(
        {"role": "assistant", "answer": answer.model_dump(mode="json")}
    )
    if answer.action_proposal:
        st.session_state.proposal_id = answer.action_proposal.proposal_id
        # Remember which answer created it, to place the panel next to it.
        st.session_state.proposal_message_index = len(st.session_state.messages) - 1

# Rendered last so a proposal created by the newest answer appears immediately.
# Pending + newest message is its own answer -> show in the chat, under it.
# Any newer message (or a decision) -> move it to the sidebar.
if proposal_id := st.session_state.get("proposal_id"):
    try:
        pending = actions.get_proposal(proposal_id).status == "pending_approval"
    except actions.ActionError:
        pending = False
    is_latest = (
        st.session_state.get("proposal_message_index")
        == len(st.session_state.messages) - 1
    )
    if pending and is_latest:
        render_approval_panel(proposal_id, employee_id)
    else:
        with st.sidebar:
            st.divider()
            render_approval_panel(proposal_id, employee_id)
