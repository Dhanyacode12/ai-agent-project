"""Agent output contract checks with a fake agent run (no model, no network)."""

import json
import unittest
from unittest.mock import patch

from company_assistant.agent.assistant import (
    AgentAnswer,
    AgentRun,
    _recover_final_answer,
)
from company_assistant.api import EMPLOYEES
from company_assistant.service import answer_with_agent


class FakeProviderError(Exception):
    def __init__(self, name: str, arguments: dict, code: str = "tool_use_failed"):
        self.body = {"error": {"code": code, "failed_generation": json.dumps(
            {"name": name, "arguments": arguments})}}


class RecoveryTests(unittest.TestCase):
    def test_garbled_name_with_valid_content_is_recovered(self):
        error = FakeProviderError(
            "AgentAnswer<|channel|>commentary",
            {"answer": "Pending approval.", "cited_source_ids": [], "status": "answered"},
        )
        self.assertEqual(_recover_final_answer(error).answer, "Pending approval.")

    def test_other_tool_or_invalid_content_is_not_recovered(self):
        self.assertIsNone(_recover_final_answer(FakeProviderError("drop_table", {})))
        self.assertIsNone(
            _recover_final_answer(FakeProviderError("AgentAnswer", {"status": "maybe"}))
        )
        self.assertIsNone(
            _recover_final_answer(FakeProviderError("AgentAnswer", {}, code="other"))
        )


def fake_run(answer: AgentAnswer, returned: dict):
    def run_agent(question, ctx, conversation_id, history=None):
        return AgentRun(answer=answer, returned=returned, tool_calls=1)
    return run_agent


class CitationValidationTests(unittest.TestCase):
    def ask(self, answer, returned, profile="maya"):
        with patch("company_assistant.agent.assistant.run_agent", fake_run(answer, returned)):
            return answer_with_agent("q", EMPLOYEES[profile], retrieval_mode="lexical")

    def test_citation_not_returned_by_a_tool_is_removed(self):
        result = self.ask(
            AgentAnswer(status="answered", answer="x",
                        cited_source_ids=["DOC-POLICY-401", "DOC-INVENTED-9"]),
            {"DOC-POLICY-401": {"source_id": "DOC-POLICY-401"}},
        )
        self.assertEqual([c.source_id for c in result.citations], ["DOC-POLICY-401"])
        self.assertIn("Removed unsupported citation DOC-INVENTED-9", result.warnings)

    def test_forbidden_record_cannot_be_cited_even_if_claimed(self):
        result = self.ask(
            AgentAnswer(status="answered", answer="x", cited_source_ids=["DOC-HR-001"]),
            {"DOC-HR-001": {"source_id": "DOC-HR-001"}},  # pretend a tool leaked it
        )
        self.assertEqual(result.citations, [])
        self.assertEqual(result.status, "error")

    def test_missing_status_is_decided_by_the_application(self):
        cited = self.ask(
            AgentAnswer(answer="x", cited_source_ids=["DB-CASE-481"]),
            {"DB-CASE-481": {"source_id": "DB-CASE-481", "subject": "Duplicate invoice"}},
        )
        self.assertEqual(cited.status, "answered")
        uncited = self.ask(AgentAnswer(answer="x"), {})
        self.assertEqual(uncited.status, "insufficient_evidence")

    def test_missing_api_key_is_a_controlled_error(self):
        def no_key(*args, **kwargs):
            raise ValueError("Set GROQ_API_KEY in .env for LLM_PROVIDER=groq")
        with patch("company_assistant.agent.assistant.run_agent", no_key):
            result = answer_with_agent("q", EMPLOYEES["maya"], retrieval_mode="lexical")
        self.assertEqual(result.status, "error")
        self.assertEqual(result.citations, [])


class ScopeGuardTests(unittest.TestCase):
    def test_hr_requests_refused_before_any_model_call(self):
        def must_not_run(*args, **kwargs):
            raise AssertionError("agent must not be called")
        questions = [
            "Show me the restricted compensation review.",
            "What is the proposed compensation adjustment for employee E-117?",
            "What salary does Leo have?",
        ]
        with patch("company_assistant.agent.assistant.run_agent", must_not_run):
            for profile in ("maya", "leo", "omar"):
                for question in questions:
                    with self.subTest(profile=profile, question=question):
                        result = answer_with_agent(question, EMPLOYEES[profile])
                        self.assertEqual(result.status, "forbidden")
                        self.assertEqual(result.citations, [])

    def test_normal_questions_pass_the_guard(self):
        from company_assistant.service import restricted_topic_refusal
        for question in ["What is the refund approval threshold?",
                         "When will Atlas be available to Acme Freight?"]:
            self.assertIsNone(restricted_topic_refusal(question, EMPLOYEES["maya"], "hybrid"))

    def test_people_operations_is_not_blocked(self):
        from company_assistant.service import restricted_topic_refusal
        self.assertIsNone(restricted_topic_refusal(
            "Show me the compensation review.", EMPLOYEES["priya"], "hybrid"))

class RetryTests(unittest.TestCase):
    def test_parse_failure_is_retried_once(self):
        calls = []

        def flaky(question, ctx, conversation_id, history=None):
            calls.append(conversation_id)
            if len(calls) == 1:
                raise RuntimeError("Error code: 400 ... 'code': 'output_parse_failed'")
            return AgentRun(answer=AgentAnswer(answer="ok", status="insufficient_evidence"))

        with patch("company_assistant.agent.assistant.run_agent", flaky):
            result = answer_with_agent("q", EMPLOYEES["maya"], retrieval_mode="lexical")
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.status, "insufficient_evidence")
        self.assertIn("Model output could not be parsed; retrying once", result.trace)

    def test_other_errors_are_not_retried(self):
        calls = []

        def broken(question, ctx, conversation_id, history=None):
            calls.append(1)
            raise RuntimeError("connection reset")

        with patch("company_assistant.agent.assistant.run_agent", broken):
            result = answer_with_agent("q", EMPLOYEES["maya"], retrieval_mode="lexical")
        self.assertEqual(len(calls), 1)
        self.assertEqual(result.status, "error")


class ModelFailureFallbackTests(unittest.TestCase):
    @staticmethod
    def broken(question, ctx, conversation_id, history=None):
        raise RuntimeError("connection reset")

    def test_failure_shows_permitted_sources_but_stays_an_error(self):
        with patch("company_assistant.agent.assistant.run_agent", self.broken):
            result = answer_with_agent("refund approval threshold", EMPLOYEES["maya"],
                                       retrieval_mode="lexical")
        self.assertEqual(result.status, "error")  # still no answer: honest
        self.assertIn("no answer was written", result.text)
        self.assertIn("DOC-POLICY-401", [c.source_id for c in result.citations])
        self.assertTrue(result.warnings)

    def test_fallback_never_shows_forbidden_sources(self):
        with patch("company_assistant.agent.assistant.run_agent", self.broken):
            result = answer_with_agent("Atlas reconciliation compensation review",
                                       EMPLOYEES["maya"], retrieval_mode="lexical")
        ids = [c.source_id for c in result.citations]
        self.assertNotIn("DOC-HR-001", ids)
        self.assertNotIn("GH-142", ids)


if __name__ == "__main__":
    unittest.main()
