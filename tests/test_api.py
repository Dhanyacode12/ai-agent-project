"""FastAPI contract checks with a fake agent and temporary stores (no model)."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from company_assistant import actions, feedback
from company_assistant.api import EMPLOYEES, app
from company_assistant.models import Answer


def fake_agent(question, employee, conversation_id, retrieval_mode, **kwargs):
    return Answer(status="answered", text=f"fake for {employee.employee_id}",
                  retrieval_mode=retrieval_mode, conversation_id=conversation_id)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        root = Path(self.folder.name)
        self.patches = [
            patch.object(actions, "DEFAULT_STORE_DIR", root / "actions"),
            patch.object(feedback, "FEEDBACK_DB", root / "feedback.db"),
            patch("company_assistant.service.answer_with_agent", fake_agent),
        ]
        for p in self.patches:
            p.start()
        self.client = TestClient(app)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.folder.cleanup()

    def test_health_needs_no_model(self):
        self.assertEqual(self.client.get("/health").json()["status"], "ok")

    def test_ask_uses_agent_and_returns_answer_id(self):
        body = self.client.post("/ask", json={"question": "q", "employee_id": "maya"}).json()
        self.assertEqual(body["text"], "fake for maya")
        self.assertEqual(body["retrieval_mode"], "hybrid")
        self.assertTrue(body["answer_id"].startswith("ANS-"))

    def test_unknown_employee_is_forbidden(self):
        response = self.client.post("/ask", json={"question": "q", "employee_id": "eve"})
        self.assertEqual(response.status_code, 403)

    def test_approval_only_by_requester_and_only_once(self):
        proposal = actions.create_proposal(EMPLOYEES["maya"], "T", "B", ["GH-142"])
        url = f"/actions/{proposal.proposal_id}"
        self.assertEqual(self.client.get(url, params={"employee_id": "omar"}).status_code, 404)
        self.assertEqual(
            self.client.post(f"{url}/approve", json={"employee_id": "omar"}).status_code, 409
        )
        approved = self.client.post(f"{url}/approve", json={"employee_id": "maya"})
        self.assertEqual(approved.json()["status"], "executed")
        again = self.client.post(f"{url}/approve", json={"employee_id": "maya"})
        self.assertEqual(again.status_code, 409)

    def test_reject_and_edit(self):
        p1 = actions.create_proposal(EMPLOYEES["maya"], "T", "B", [])
        rejected = self.client.post(f"/actions/{p1.proposal_id}/reject", json={"employee_id": "maya"})
        self.assertEqual(rejected.json()["status"], "rejected")
        p2 = actions.create_proposal(EMPLOYEES["maya"], "T", "B", [])
        edited = self.client.post(f"/actions/{p2.proposal_id}/edit",
                                  json={"employee_id": "maya", "title": "New", "body": "Body"})
        self.assertEqual(edited.json()["payload"]["title"], "New")
        self.assertEqual(edited.json()["status"], "pending_approval")

    def test_feedback_stores_only_minimal_fields(self):
        response = self.client.post("/feedback", json={
            "answer_id": "ANS-1", "rating": "not_useful", "reason": "outdated_info",
            "retrieval_mode": "hybrid", "answer_status": "answered"})
        self.assertEqual(response.status_code, 201)
        [record] = feedback.list_feedback()
        self.assertEqual((record.rating, record.reason), ("not_useful", "outdated_info"))
        self.assertEqual(set(record.model_dump()), {
            "answer_id", "rating", "reason", "retrieval_mode", "answer_status", "created_at"})

    def test_feedback_rejects_unknown_reason_and_free_text(self):
        bad = self.client.post("/feedback", json={
            "answer_id": "ANS-1", "rating": "not_useful", "reason": "my customer Bob said...",
            "retrieval_mode": "hybrid", "answer_status": "answered"})
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(feedback.list_feedback(), [])

    def test_useful_feedback_drops_reason(self):
        self.client.post("/feedback", json={
            "answer_id": "ANS-2", "rating": "useful", "reason": "other",
            "retrieval_mode": "lexical", "answer_status": "answered"})
        self.assertIsNone(feedback.list_feedback()[0].reason)


if __name__ == "__main__":
    unittest.main()
