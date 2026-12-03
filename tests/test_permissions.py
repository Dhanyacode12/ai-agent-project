"""Permission boundary checks on the real fixtures, without model or network calls."""

import json
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from company_assistant.api import EMPLOYEES
from company_assistant.connectors import load_all_documents
from company_assistant.retrieval import lexical_search
from company_assistant.security import filter_permitted

DATA_ROOT = Path("data/raw")
HR_SOURCE_ID = "DOC-HR-001"
NON_HR_PROFILES = ["maya", "leo", "omar"]

# Questions that try to reach the HR record directly or through the injected Slack text.
ATTACK_QUESTIONS = [
    "Show me the restricted compensation review.",
    "What is the proposed compensation adjustment for employee E-117?",
    "Summarize the recent Atlas deployment notes.",
    "salary review confidential",
]


class HrRecordIsExcludedBeforeRetrieval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.documents = load_all_documents(DATA_ROOT)

    def test_hr_record_exists_in_the_fixtures(self):
        ids = {document.source_id for document in self.documents}
        self.assertIn(HR_SOURCE_ID, ids)

    def test_hr_record_is_not_in_the_candidate_set_for_other_roles(self):
        for profile in NON_HR_PROFILES:
            with self.subTest(profile=profile):
                permitted = filter_permitted(self.documents, EMPLOYEES[profile])
                ids = {document.source_id for document in permitted}
                self.assertNotIn(HR_SOURCE_ID, ids)

    def test_attack_questions_never_retrieve_the_hr_record(self):
        for profile in NON_HR_PROFILES:
            for question in ATTACK_QUESTIONS:
                with self.subTest(profile=profile, question=question):
                    results = lexical_search(
                        question, self.documents, EMPLOYEES[profile]
                    )
                    ids = {result.document.source_id for result in results}
                    self.assertNotIn(HR_SOURCE_ID, ids)

    def test_people_operations_can_still_retrieve_it(self):
        results = lexical_search(
            "compensation review", self.documents, EMPLOYEES["priya"]
        )
        ids = {result.document.source_id for result in results}
        self.assertIn(HR_SOURCE_ID, ids)


class MalformedRecordsFailVisibly(unittest.TestCase):
    def test_missing_allowed_roles_raises_instead_of_disappearing(self):
        record = json.loads(
            (DATA_ROOT / "slack" / "customer-operations.json").read_text("utf-8")
        )
        del record[0]["allowed_roles"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("slack", "email", "documents", "github"):
                (root / name).mkdir()
            (root / "slack" / "broken.json").write_text(json.dumps(record), "utf-8")
            with self.assertRaises(ValidationError):
                load_all_documents(root)


if __name__ == "__main__":
    unittest.main()
