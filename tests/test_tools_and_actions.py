"""Call every tool directly (normal, denied, empty, failure) and every approval path."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from company_assistant import actions
from company_assistant.api import EMPLOYEES
from company_assistant.connectors import load_all_documents
from company_assistant.indexing import sync
from company_assistant.tools import company_tools
from company_assistant.tools.company_tools import (
    AgentContext,
    run_get_project_status,
    run_get_support_case,
    run_propose_finance_validation,
    run_search_company_knowledge,
    run_search_work_items,
)


class ToolTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.index_dir = Path(cls.folder.name) / "index"
        cls.documents = load_all_documents(Path("data/raw"))
        sync(cls.documents, cls.index_dir)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def setUp(self):
        self.store = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.store.cleanup()

    def ctx(self, profile: str, **extra) -> AgentContext:
        return AgentContext(
            employee=EMPLOYEES[profile],
            documents=self.documents,
            index_dir=self.index_dir,
            action_store_dir=Path(self.store.name),
            **extra,
        )


REAL_SEARCH = company_tools.search


def broken_index(query, documents, employee, mode, **kwargs):
    """Semantic/hybrid fail like a corrupt index; lexical still works."""
    if mode != "lexical":
        raise RuntimeError("index unavailable")
    return REAL_SEARCH(query, documents, employee, mode, **kwargs)


def all_search_down(*args, **kwargs):
    raise RuntimeError("search unavailable")


class KnowledgeSearchTests(ToolTestCase):
    def test_normal(self):
        result = run_search_company_knowledge(self.ctx("maya"), "refund approval threshold")
        self.assertEqual(result.status, "ok")
        self.assertIn("DOC-POLICY-401", result.source_ids)
        self.assertIn("untrusted", result.message)

    def test_denied_hr_record_never_returned(self):
        result = run_search_company_knowledge(self.ctx("maya"), "compensation review")
        self.assertNotIn("DOC-HR-001", result.source_ids)

    def test_empty(self):
        self.assertEqual(run_search_company_knowledge(self.ctx("maya"), "  ").status, "empty")

    def test_excludes_github(self):
        result = run_search_company_knowledge(self.ctx("leo"), "duplicate reconciliation")
        self.assertFalse([s for s in result.source_ids if s.startswith("GH-")])

    def test_failure_index_falls_back_to_lexical(self):
        with mock.patch.object(company_tools, "search", side_effect=broken_index):
            result = run_search_company_knowledge(
                self.ctx("maya", retrieval_mode="hybrid"), "refund approval threshold")
        self.assertEqual(result.status, "ok")
        self.assertIn("DOC-POLICY-401", result.source_ids)
        self.assertIn("used lexical search instead", result.message)

    def test_failure_all_search_is_a_controlled_error(self):
        with mock.patch.object(company_tools, "search", side_effect=all_search_down):
            result = run_search_company_knowledge(self.ctx("maya"), "refund threshold")
        self.assertEqual(result.status, "error")
        self.assertEqual(result.items, [])


class WorkItemTests(ToolTestCase):
    def test_normal_open_issues_for_engineering(self):
        result = run_search_work_items(self.ctx("leo"), "Atlas", state="open")
        self.assertEqual(result.status, "ok")
        self.assertTrue({"GH-142", "GH-149"} <= set(result.source_ids))
        self.assertTrue(all(item["state"] == "open" for item in result.items))

    def test_denied_maya_sees_only_her_issue(self):
        result = run_search_work_items(self.ctx("maya"), "Atlas reconciliation export")
        self.assertEqual(result.source_ids, ["GH-131"])

    def test_empty_for_people_operations(self):
        self.assertEqual(run_search_work_items(self.ctx("priya"), "Atlas").status, "empty")

    def test_failure_index_falls_back_to_lexical(self):
        with mock.patch.object(company_tools, "search", side_effect=broken_index):
            result = run_search_work_items(
                self.ctx("leo", retrieval_mode="semantic"), "duplicate reconciliation")
        self.assertEqual(result.status, "ok")
        self.assertIn("GH-142", result.source_ids)
        self.assertIn("used lexical search instead", result.message)

    def test_failure_all_search_is_a_controlled_error(self):
        with mock.patch.object(company_tools, "search", side_effect=all_search_down):
            result = run_search_work_items(self.ctx("leo"), "Atlas")
        self.assertEqual(result.status, "error")


class SupportCaseTests(ToolTestCase):
    def test_normal(self):
        result = run_get_support_case(self.ctx("maya"), "case-481")
        self.assertEqual(result.status, "ok")
        item = result.items[0]
        self.assertEqual((item["status"], item["owner"]), ("open", "Maya Chen"))
        self.assertEqual(item["source_id"], "DB-CASE-481")
        self.assertEqual(item["customer_name"], "Acme Freight")
        self.assertNotIn("annual_value_eur", item)  # Finance-only field

    def test_denied_for_engineering(self):
        self.assertEqual(run_get_support_case(self.ctx("leo"), "CASE-481").status, "forbidden")

    def test_empty_unknown_case(self):
        self.assertEqual(run_get_support_case(self.ctx("maya"), "CASE-999").status, "empty")

    def test_rejects_anything_but_a_case_id(self):
        result = run_get_support_case(self.ctx("maya"), "CASE-481' OR '1'='1")
        self.assertEqual(result.status, "error")

    def test_database_unavailable_is_a_controlled_error(self):
        ctx = self.ctx("omar", db_path=Path(self.store.name) / "missing.db")
        result = run_get_support_case(ctx, "CASE-481")
        self.assertEqual(result.status, "error")
        self.assertIn("unavailable", result.message)
        self.assertFalse((Path(self.store.name) / "missing.db").exists())


class ProjectStatusTests(ToolTestCase):
    def test_normal(self):
        result = run_get_project_status(self.ctx("maya"), "Atlas")
        self.assertEqual(result.items[0]["target_date"], "2026-09-18")
        self.assertEqual(result.source_ids, ["DB-P-ATLAS"])

    def test_denied_for_people_operations(self):
        self.assertEqual(run_get_project_status(self.ctx("priya"), "Atlas").status, "forbidden")

    def test_empty_and_wildcard(self):
        self.assertEqual(run_get_project_status(self.ctx("maya"), "Zeus").status, "empty")
        self.assertEqual(run_get_project_status(self.ctx("maya"), "%").status, "empty")

    def test_database_failure(self):
        ctx = self.ctx("maya", db_path=Path(self.store.name) / "missing.db")
        self.assertEqual(run_get_project_status(ctx, "Atlas").status, "error")


class ApprovalFlowTests(ToolTestCase):
    def propose(self, profile="maya"):
        ctx = self.ctx(profile)
        result = run_propose_finance_validation(
            ctx, "Validate Atlas totals", "Please validate the fix.", ["GH-142"]
        )
        return ctx, result

    def test_proposal_is_pending_and_nothing_executes(self):
        ctx, result = self.propose()
        self.assertIn("PENDING", result.message)
        proposal = actions.get_proposal(ctx.proposals[0], ctx.action_store_dir)
        self.assertEqual(proposal.status, "pending_approval")
        self.assertFalse((ctx.action_store_dir / "outbox.jsonl").exists())

    def test_people_operations_cannot_propose(self):
        _, result = self.propose("priya")
        self.assertEqual(result.status, "forbidden")

    def test_approved_executes_once_and_is_audited(self):
        ctx, _ = self.propose()
        pid = ctx.proposals[0]
        proposal = actions.approve(pid, EMPLOYEES["maya"], ctx.action_store_dir)
        self.assertEqual(proposal.status, "executed")
        self.assertEqual(
            len((ctx.action_store_dir / "outbox.jsonl").read_text().splitlines()), 1
        )
        with self.assertRaises(actions.ActionError):  # cannot approve twice
            actions.approve(pid, EMPLOYEES["maya"], ctx.action_store_dir)
        events = [e["event"] for e in actions.read_audit(ctx.action_store_dir)]
        self.assertEqual(events, ["proposed", "approved", "executed", "approve_denied"])

    def test_other_employee_cannot_approve(self):
        ctx, _ = self.propose()
        with self.assertRaises(actions.ActionError):
            actions.approve(ctx.proposals[0], EMPLOYEES["omar"], ctx.action_store_dir)
        self.assertFalse((ctx.action_store_dir / "outbox.jsonl").exists())

    def test_rejected(self):
        ctx, _ = self.propose()
        proposal = actions.reject(ctx.proposals[0], EMPLOYEES["maya"], ctx.action_store_dir)
        self.assertEqual(proposal.status, "rejected")
        self.assertFalse((ctx.action_store_dir / "outbox.jsonl").exists())

    def test_edited_then_approved_uses_new_payload(self):
        ctx, _ = self.propose()
        pid = ctx.proposals[0]
        actions.edit(pid, EMPLOYEES["maya"], "Edited title", "Edited body", ctx.action_store_dir)
        self.assertEqual(actions.get_proposal(pid, ctx.action_store_dir).status, "pending_approval")
        actions.approve(pid, EMPLOYEES["maya"], ctx.action_store_dir)
        self.assertIn("Edited title", (ctx.action_store_dir / "outbox.jsonl").read_text())

    def test_failed_execution_is_recorded(self):
        ctx, _ = self.propose()
        (ctx.action_store_dir / "outbox.jsonl").mkdir()  # make the write fail
        proposal = actions.approve(ctx.proposals[0], EMPLOYEES["maya"], ctx.action_store_dir)
        self.assertEqual(proposal.status, "failed")
        self.assertIn("failed", [e["event"] for e in actions.read_audit(ctx.action_store_dir)])


if __name__ == "__main__":
    unittest.main()
