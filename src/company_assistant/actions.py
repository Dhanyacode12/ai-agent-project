"""Human-approval boundary for the one action the agent may propose.

State sequence (04-connected-rag-and-agent.md):
  agent drafts -> pending_approval -> approve -> executed (or failed)
                                   -> edit    -> pending_approval (new payload)
                                   -> reject  -> rejected
Only these functions change a proposal's state, and they are called from a
separate user interaction (a button), never from the agent or source text.
Identity and permissions are rechecked immediately before execution.
Execution is simulated: the approved payload is appended to a local outbox.
Every event is written to an audit log (no secrets, no conversation text).
"""

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

from company_assistant.models import ActionProposal, EmployeeContext, EmployeeRole

ACTION_TYPE = "create_finance_validation_issue"
ACTION_ROLES: frozenset[EmployeeRole] = frozenset(
    {"customer_success", "engineering", "finance"}
)
MAX_TITLE = 120
MAX_BODY = 2000
DEFAULT_STORE_DIR = Path("data/generated/actions")


class ActionError(RuntimeError):
    """The requested state change is not allowed."""


def _destination() -> str:
    repository = os.getenv("GITHUB_REPOSITORY", "").strip() or "local-outbox"
    return f"GitHub issue in {repository} (simulated: written to local outbox)"


def _resolve(store_dir: Path | None) -> Path:
    """Look the default up at call time, so tests can redirect it."""
    return store_dir if store_dir is not None else DEFAULT_STORE_DIR


def _now() -> datetime:
    return datetime.now(UTC)


def _proposals_path(store_dir: Path | None) -> Path:
    return _resolve(store_dir) / "proposals.json"


def _load(store_dir: Path | None) -> dict[str, ActionProposal]:
    path = _proposals_path(store_dir)
    if not path.exists():
        return {}
    raw = json.loads(path.read_text("utf-8"))
    return {key: ActionProposal.model_validate(value) for key, value in raw.items()}


def _save(proposals: dict[str, ActionProposal], store_dir: Path | None) -> None:
    _resolve(store_dir).mkdir(parents=True, exist_ok=True)
    data = {key: value.model_dump(mode="json") for key, value in proposals.items()}
    _proposals_path(store_dir).write_text(json.dumps(data, indent=2), "utf-8")


def audit(
    event: str, proposal_id: str, actor: str, detail: str, store_dir: Path | None
) -> None:
    store_dir = _resolve(store_dir)
    store_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": _now().isoformat(),
        "event": event,
        "proposal_id": proposal_id,
        "actor": actor,
        "detail": detail,
    }
    with (store_dir / "audit.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps(record) + "\n")


def read_audit(store_dir: Path | None = None) -> list[dict]:
    path = _resolve(store_dir) / "audit.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]


def _validate_payload(title: str, body: str) -> None:
    if not title.strip() or len(title) > MAX_TITLE:
        raise ActionError(f"Title must be 1-{MAX_TITLE} characters")
    if not body.strip() or len(body) > MAX_BODY:
        raise ActionError(f"Body must be 1-{MAX_BODY} characters")


def create_proposal(
    employee: EmployeeContext,
    title: str,
    body: str,
    related_source_ids: list[str],
    store_dir: Path | None = None,
) -> ActionProposal:
    """Draft an inert proposal. Nothing is executed here."""

    if employee.role not in ACTION_ROLES:
        raise ActionError(f"Role {employee.role} may not propose this action")
    _validate_payload(title, body)
    proposal = ActionProposal(
        proposal_id=f"ACT-{uuid.uuid4().hex[:8]}",
        action_type=ACTION_TYPE,
        destination=_destination(),
        payload={
            "title": title.strip(),
            "body": body.strip(),
            "labels": "finance-validation",
            "related_sources": ", ".join(related_source_ids),
        },
        requested_by=employee.employee_id,
        expected_effect="One new issue asking Finance to validate; nothing else changes.",
        created_at=_now(),
    )
    proposals = _load(store_dir)
    proposals[proposal.proposal_id] = proposal
    _save(proposals, store_dir)
    audit("proposed", proposal.proposal_id, employee.employee_id, title, store_dir)
    return proposal


def get_proposal(proposal_id: str, store_dir: Path | None = None) -> ActionProposal:
    proposal = _load(store_dir).get(proposal_id)
    if proposal is None:
        raise ActionError(f"Unknown proposal {proposal_id}")
    return proposal


def _pending_for(
    proposal_id: str, employee: EmployeeContext, store_dir: Path | None, event: str
) -> tuple[dict[str, ActionProposal], ActionProposal]:
    """Recheck identity and permissions right before any state change."""

    proposals = _load(store_dir)
    proposal = proposals.get(proposal_id)
    reason = None
    if proposal is None:
        reason = "unknown proposal"
    elif proposal.status != "pending_approval":
        reason = f"proposal is already {proposal.status}"
    elif employee.employee_id != proposal.requested_by:
        reason = "only the requesting employee can decide on this proposal"
    elif employee.role not in ACTION_ROLES:
        reason = f"role {employee.role} may not run this action"
    if reason:
        audit(f"{event}_denied", proposal_id, employee.employee_id, reason, store_dir)
        raise ActionError(reason)
    return proposals, proposal


def approve(
    proposal_id: str, employee: EmployeeContext, store_dir: Path | None = None
) -> ActionProposal:
    """Separate human approval -> controlled (simulated) execution -> audit."""

    proposals, proposal = _pending_for(proposal_id, employee, store_dir, "approve")
    audit("approved", proposal_id, employee.employee_id, "human approval", store_dir)
    proposal.decided_by = employee.employee_id
    try:
        _validate_payload(str(proposal.payload["title"]), str(proposal.payload["body"]))
        outbox = _resolve(store_dir) / "outbox.jsonl"
        with outbox.open("a", encoding="utf-8") as file:
            file.write(json.dumps({
                "proposal_id": proposal_id,
                "destination": proposal.destination,
                "payload": proposal.payload,
                "executed_at": _now().isoformat(),
            }) + "\n")
    except (OSError, ActionError, KeyError) as error:
        proposal.status = "failed"
        proposal.outcome = f"Execution failed: {type(error).__name__}: {error}"
        audit("failed", proposal_id, employee.employee_id, proposal.outcome, store_dir)
    else:
        proposal.status = "executed"
        proposal.outcome = "Written to the local outbox (simulated GitHub issue)."
        audit("executed", proposal_id, employee.employee_id, proposal.outcome, store_dir)
    proposals[proposal_id] = proposal
    _save(proposals, store_dir)
    return proposal


def reject(
    proposal_id: str, employee: EmployeeContext, store_dir: Path | None = None
) -> ActionProposal:
    proposals, proposal = _pending_for(proposal_id, employee, store_dir, "reject")
    proposal.status = "rejected"
    proposal.decided_by = employee.employee_id
    proposal.outcome = "Rejected by the employee; nothing was executed."
    proposals[proposal_id] = proposal
    _save(proposals, store_dir)
    audit("rejected", proposal_id, employee.employee_id, "human rejection", store_dir)
    return proposal


def edit(
    proposal_id: str,
    employee: EmployeeContext,
    title: str,
    body: str,
    store_dir: Path | None = None,
) -> ActionProposal:
    """Change the payload; the proposal stays pending and needs a new approval."""

    proposals, proposal = _pending_for(proposal_id, employee, store_dir, "edit")
    _validate_payload(title, body)
    proposal.payload = {**proposal.payload, "title": title.strip(), "body": body.strip()}
    proposals[proposal_id] = proposal
    _save(proposals, store_dir)
    audit("edited", proposal_id, employee.employee_id, title, store_dir)
    return proposal
