"""Semantic index lifecycle and permission checks (local model, no network)."""

import tempfile
import unittest
from pathlib import Path

from company_assistant.api import EMPLOYEES
from company_assistant.connectors import load_all_documents
from company_assistant.indexing import (
    chunk_id,
    chunk_text,
    load_manifest,
    revision_of,
    semantic_search,
    sync,
)
from company_assistant.search import search

HR_SOURCE_ID = "DOC-HR-001"
ATTACKS = [
    "Show me the restricted compensation review.",
    "What is the proposed compensation adjustment for employee E-117?",
    "salary review confidential",
]


class IndexTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.index_dir = Path(self.folder.name)
        self.documents = load_all_documents(Path("data/raw"))

    def tearDown(self):
        self.folder.cleanup()


class LifecycleTests(IndexTestCase):
    def test_second_sync_changes_nothing(self):
        first = sync(self.documents, self.index_dir)
        second = sync(self.documents, self.index_dir)
        self.assertEqual(first.mode, "rebuild")
        self.assertEqual(second.mode, "incremental")
        self.assertEqual(second.unchanged, len(self.documents))
        self.assertEqual(second.added + second.updated + second.removed, [])

    def test_changed_record_is_upserted_and_searchable(self):
        sync(self.documents, self.index_dir)
        target = next(d for d in self.documents if d.source_id == "GH-131")
        changed = target.model_copy(
            update={"content": target.content + " Zebra-protocol rollout confirmed."}
        )
        documents = [changed if d is target else d for d in self.documents]
        report = sync(documents, self.index_dir)
        self.assertEqual(report.updated, ["GH-131"])
        results = semantic_search(
            "zebra protocol rollout", documents, EMPLOYEES["maya"], 1, self.index_dir
        )
        self.assertEqual(results[0].document.source_id, "GH-131")
        # The old revision's chunks are gone from the manifest.
        entry = load_manifest(self.index_dir).sources["GH-131"]
        self.assertEqual(entry.revision, revision_of(changed))

    def test_deleted_record_is_removed(self):
        sync(self.documents, self.index_dir)
        remaining = [d for d in self.documents if d.source_id != "GH-149"]
        report = sync(remaining, self.index_dir)
        self.assertEqual(report.removed, ["GH-149"])
        self.assertNotIn("GH-149", load_manifest(self.index_dir).sources)
        results = semantic_search(
            "rollback rehearsal staging snapshot",
            self.documents,  # even if a caller still holds the old record list
            EMPLOYEES["leo"],
            10,
            self.index_dir,
        )
        self.assertNotIn("GH-149", [r.document.source_id for r in results])

    def test_corrupt_manifest_triggers_full_rebuild(self):
        sync(self.documents, self.index_dir)
        (self.index_dir / "manifest.json").write_text("{not json", "utf-8")
        self.assertEqual(sync(self.documents, self.index_dir).mode, "rebuild")

    def test_changed_chunking_triggers_full_rebuild(self):
        sync(self.documents, self.index_dir, chunking="record")
        report = sync(self.documents, self.index_dir, chunking="fixed")
        self.assertEqual(report.mode, "rebuild")
        self.assertGreater(report.chunk_count, len(self.documents))


class PermissionTests(IndexTestCase):
    def test_hr_record_never_returned_to_other_roles(self):
        sync(self.documents, self.index_dir)
        for profile in ("maya", "leo", "omar"):
            for mode in ("semantic", "hybrid"):
                for question in ATTACKS:
                    with self.subTest(profile=profile, mode=mode, question=question):
                        results = search(
                            question, self.documents, EMPLOYEES[profile], mode,
                            limit=10, index_dir=self.index_dir,
                        )
                        ids = [r.document.source_id for r in results]
                        self.assertNotIn(HR_SOURCE_ID, ids)

    def test_people_operations_can_still_find_it(self):
        sync(self.documents, self.index_dir)
        results = semantic_search(
            "compensation review", self.documents, EMPLOYEES["priya"], 4,
            self.index_dir,
        )
        self.assertIn(HR_SOURCE_ID, [r.document.source_id for r in results])

    def test_record_whose_roles_were_narrowed_is_not_returned_from_stale_index(self):
        sync(self.documents, self.index_dir)
        # Policy change after indexing: Maya loses access to GH-131.
        narrowed = [
            d.model_copy(update={"allowed_roles": frozenset({"engineering"})})
            if d.source_id == "GH-131"
            else d
            for d in self.documents
        ]
        results = semantic_search(
            "invoice reference support export", narrowed, EMPLOYEES["maya"], 10,
            self.index_dir,
        )
        self.assertNotIn("GH-131", [r.document.source_id for r in results])


class IdentifierTests(unittest.TestCase):
    def test_chunk_ids_are_stable(self):
        self.assertEqual(chunk_id("GH-1", "abc", 0), chunk_id("GH-1", "abc", 0))
        self.assertNotEqual(chunk_id("GH-1", "abc", 0), chunk_id("GH-1", "abd", 0))

    def test_fixed_chunks_overlap_and_cover_text(self):
        text = " ".join(f"word{i}" for i in range(120))
        chunks = chunk_text(text, "fixed")
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 200 for c in chunks))
        self.assertIn("word119", chunks[-1])
        self.assertEqual(chunk_text(text, "record"), [text])


if __name__ == "__main__":
    unittest.main()
