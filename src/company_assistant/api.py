"""FastAPI boundary for the internal assistant application layer.

Same service code as Streamlit. Identity is a fictional employee_id
(impersonation for the prototype, not real authentication).
Approval has its own endpoints; /ask can only *propose* an action.
"""

import os
import uuid

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from company_assistant import actions
from company_assistant.models import (
    ActionProposal,
    Answer,
    AnswerStatus,
    EmployeeContext,
    EmployeeRole,
    RetrievalMode,
)

app = FastAPI(title="Northstar Internal Assistant", version="0.2.0")

EMPLOYEES = {
    "maya": EmployeeContext(
        employee_id="maya", display_name="Maya Chen", role="customer_success"
    ),
    "leo": EmployeeContext(
        employee_id="leo", display_name="Leo Martins", role="engineering"
    ),
    "priya": EmployeeContext(
        employee_id="priya", display_name="Priya Shah", role="people_operations"
    ),
    "omar": EmployeeContext(
        employee_id="omar", display_name="Omar Haddad", role="finance"
    ),
}


def _employee(employee_id: str) -> EmployeeContext:
    employee = EMPLOYEES.get(employee_id)
    if employee is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Unknown employee profile."
        )
    return employee


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    employee_id: str
    conversation_id: str | None = None
    retrieval_mode: RetrievalMode | None = None
    engine: str = Field(default="agent", pattern="^(agent|baseline)$")


class DecisionRequest(BaseModel):
    employee_id: str


class EditRequest(DecisionRequest):
    title: str = Field(min_length=1, max_length=actions.MAX_TITLE)
    body: str = Field(min_length=1, max_length=actions.MAX_BODY)


class FeedbackRequest(BaseModel):
    answer_id: str = Field(min_length=1, max_length=40)
    rating: str = Field(pattern="^(useful|not_useful)$")
    reason: str | None = None
    retrieval_mode: RetrievalMode
    answer_status: AnswerStatus


class HealthResponse(BaseModel):
    status: str
    employee_roles: list[EmployeeRole]


class StatusResponse(BaseModel):
    github_mode: str
    github_detail: str
    last_indexed_at: str | None
    indexed_sources: int
    default_retrieval_mode: RetrievalMode
    model_provider: str
    model: str


@app.get("/health")
def health() -> HealthResponse:
    """Return a small readiness response without calling a model."""

    return HealthResponse(
        status="ok",
        employee_roles=[
            "customer_success",
            "engineering",
            "people_operations",
            "finance",
        ],
    )


@app.get("/status")
def system_status() -> StatusResponse:
    """Visible system state (no model call, no secrets)."""

    from company_assistant.connectors import load_github_source
    from company_assistant.indexing import load_manifest
    from company_assistant.llm import PROVIDERS
    from company_assistant.service import DEFAULT_RETRIEVAL_MODE

    _, github = load_github_source()
    manifest = load_manifest()
    provider = os.getenv("LLM_PROVIDER", "groq").strip().lower()
    default_model = PROVIDERS.get(provider, ("", ""))[1]
    return StatusResponse(
        github_mode=github.mode,
        github_detail=github.detail,
        last_indexed_at=manifest.last_indexed_at.isoformat()
        if manifest and manifest.last_indexed_at
        else None,
        indexed_sources=len(manifest.sources) if manifest else 0,
        default_retrieval_mode=DEFAULT_RETRIEVAL_MODE,
        model_provider=provider,
        model=os.getenv(f"{provider.upper()}_MODEL", default_model) or default_model,
    )


@app.post("/ask", response_model=Answer)
def ask(request: AskRequest) -> Answer:
    """Answer one question for a known fictional employee (agent by default)."""

    from company_assistant.service import (
        DEFAULT_RETRIEVAL_MODE,
        answer_with_agent,
        answer_with_baseline,
    )

    employee = _employee(request.employee_id)
    mode = request.retrieval_mode or DEFAULT_RETRIEVAL_MODE
    if request.engine == "baseline":
        return answer_with_baseline(request.question, employee, retrieval_mode=mode)
    return answer_with_agent(
        request.question,
        employee,
        conversation_id=request.conversation_id or f"api-{uuid.uuid4().hex[:8]}",
        retrieval_mode=mode,
    )


def _decide(function, proposal_id: str, employee_id: str, **kwargs) -> ActionProposal:
    employee = _employee(employee_id)
    try:
        return function(proposal_id, employee, **kwargs)
    except actions.ActionError as error:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error))


@app.get("/actions/{proposal_id}", response_model=ActionProposal)
def get_action(proposal_id: str, employee_id: str) -> ActionProposal:
    """Only the requesting employee may see a proposal (least privilege)."""

    employee = _employee(employee_id)
    try:
        proposal = actions.get_proposal(proposal_id)
    except actions.ActionError:
        raise HTTPException(status_code=404, detail="Unknown proposal") from None
    if proposal.requested_by != employee.employee_id:
        raise HTTPException(status_code=404, detail="Unknown proposal")
    return proposal


@app.post("/actions/{proposal_id}/approve", response_model=ActionProposal)
def approve_action(proposal_id: str, request: DecisionRequest) -> ActionProposal:
    return _decide(actions.approve, proposal_id, request.employee_id)


@app.post("/actions/{proposal_id}/reject", response_model=ActionProposal)
def reject_action(proposal_id: str, request: DecisionRequest) -> ActionProposal:
    return _decide(actions.reject, proposal_id, request.employee_id)


@app.post("/actions/{proposal_id}/edit", response_model=ActionProposal)
def edit_action(proposal_id: str, request: EditRequest) -> ActionProposal:
    return _decide(
        actions.edit, proposal_id, request.employee_id,
        title=request.title, body=request.body,
    )


@app.post("/feedback", status_code=status.HTTP_201_CREATED)
def feedback(request: FeedbackRequest) -> dict[str, str]:
    from company_assistant.feedback import REASON_LABELS, FeedbackRecord, record_feedback

    if request.reason is not None and request.reason not in REASON_LABELS:
        raise HTTPException(status_code=422, detail="Unknown reason category")
    record_feedback(FeedbackRecord.model_validate(request.model_dump()))
    return {"status": "recorded"}
