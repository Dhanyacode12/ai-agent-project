"""Live GitHub connector checks with fake HTTP responses (no network, no token)."""

import unittest
from pathlib import Path

import httpx

from company_assistant.api import EMPLOYEES
from company_assistant.connectors.github_live import (
    LiveGitHubError,
    fetch_live_issues,
    load_github_source,
)
from company_assistant.security import filter_permitted

DATA_ROOT = Path("data/raw")
REPO = "example-org/atlas-demo"
FAKE_TOKEN = "ghp_test_only_never_real"


def issue(number: int, **extra) -> dict:
    record = {
        "number": number,
        "title": f"Issue title {number}",
        "body": "Customer-facing Atlas status.",
        "state": "open",
        "html_url": f"https://github.com/{REPO}/issues/{number}",
        "updated_at": "2026-11-30T10:00:00Z",
        "user": {"login": "nora-kim"},
        "labels": [{"name": "atlas"}],
        "assignees": [{"login": "leo-martins"}],
    }
    record.update(extra)
    return record


def client_for(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class NormalizesLiveIssues(unittest.TestCase):
    def test_issue_keeps_required_metadata_and_stable_id(self):
        client = client_for(lambda request: httpx.Response(200, json=[issue(7)]))
        [document] = fetch_live_issues(REPO, client=client)
        self.assertEqual(document.source_id, f"GH-LIVE-{REPO}#7")
        self.assertEqual(document.source_type, "github")
        self.assertEqual(document.source_path, f"https://github.com/{REPO}/issues/7")
        self.assertEqual(document.author, "nora-kim")
        self.assertEqual(document.metadata["state"], "open")
        self.assertEqual(document.metadata["labels"], "atlas")
        self.assertEqual(document.metadata["assignees"], "leo-martins")
        self.assertEqual(document.metadata["origin"], "live")
        self.assertIsNotNone(document.occurred_at)

    def test_source_id_does_not_change_when_title_changes(self):
        before = fetch_live_issues(
            REPO, client=client_for(lambda r: httpx.Response(200, json=[issue(7)]))
        )
        after = fetch_live_issues(
            REPO,
            client=client_for(
                lambda r: httpx.Response(200, json=[issue(7, title="Renamed")])
            ),
        )
        self.assertEqual(before[0].source_id, after[0].source_id)

    def test_pull_requests_are_skipped(self):
        items = [issue(1), issue(2, pull_request={"url": "x"})]
        documents = fetch_live_issues(
            REPO, client=client_for(lambda r: httpx.Response(200, json=items))
        )
        self.assertEqual([d.metadata["number"] for d in documents], [1])

    def test_follows_pagination_links(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.params.get("page") == "2":
                return httpx.Response(200, json=[issue(2)])
            next_link = f'<https://api.github.com/repos/{REPO}/issues?page=2>; rel="next"'
            return httpx.Response(200, json=[issue(1)], headers={"Link": next_link})

        documents = fetch_live_issues(REPO, client=client_for(handler))
        self.assertEqual([d.metadata["number"] for d in documents], [1, 2])


class AccessIsAssignedByPolicy(unittest.TestCase):
    def test_people_operations_cannot_see_live_issues(self):
        documents = fetch_live_issues(
            REPO, client=client_for(lambda r: httpx.Response(200, json=[issue(1)]))
        )
        self.assertEqual(filter_permitted(documents, EMPLOYEES["priya"]), [])
        for profile in ("maya", "leo", "omar"):
            with self.subTest(profile=profile):
                self.assertEqual(
                    len(filter_permitted(documents, EMPLOYEES[profile])), 1
                )


class FailuresAreControlled(unittest.TestCase):
    def assert_fallback(self, handler, expected_text: str):
        documents, status = load_github_source(
            DATA_ROOT, repository=REPO, token="", client=client_for(handler),
            use_cache=False,
        )
        self.assertEqual(status.mode, "fallback")
        self.assertIn(expected_text, status.detail)
        # Only the three local export issues remain; nothing is invented.
        self.assertEqual(
            sorted(d.source_id for d in documents), ["GH-131", "GH-142", "GH-149"]
        )

    def test_rate_limit_falls_back(self):
        self.assert_fallback(
            lambda r: httpx.Response(403, headers={"X-RateLimit-Remaining": "0"}),
            "rate limit",
        )

    def test_missing_repository_falls_back(self):
        self.assert_fallback(lambda r: httpx.Response(404), "not found")

    def test_server_error_falls_back(self):
        self.assert_fallback(lambda r: httpx.Response(502), "HTTP 502")

    def test_network_error_falls_back(self):
        def handler(request):
            raise httpx.ConnectError("offline", request=request)

        self.assert_fallback(handler, "Network error")

    def test_malformed_issue_fails_visibly(self):
        broken = issue(1)
        del broken["html_url"]
        self.assert_fallback(lambda r: httpx.Response(200, json=[broken]), "malformed")

    def test_invalid_repository_name_is_rejected_before_any_request(self):
        with self.assertRaises(LiveGitHubError):
            fetch_live_issues("not a repo", client=client_for(lambda r: 1 / 0))

    def test_no_repository_configured_means_local_only(self):
        documents, status = load_github_source(DATA_ROOT, repository="", use_cache=False)
        self.assertEqual(status.mode, "local_only")
        self.assertEqual(len(documents), 3)

    def test_live_success_adds_issues_to_local_export(self):
        documents, status = load_github_source(
            DATA_ROOT, repository=REPO, token="",
            client=client_for(lambda r: httpx.Response(200, json=[issue(1)])),
            use_cache=False,
        )
        self.assertEqual(status.mode, "live")
        self.assertEqual(status.live_issue_count, 1)
        self.assertEqual(len(documents), 4)


class TokenStaysInTheHeader(unittest.TestCase):
    def test_token_is_sent_but_never_stored(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers.get("Authorization")
            return httpx.Response(200, json=[issue(1)])

        documents = fetch_live_issues(REPO, token=FAKE_TOKEN, client=client_for(handler))
        self.assertEqual(seen["auth"], f"Bearer {FAKE_TOKEN}")
        self.assertNotIn(FAKE_TOKEN, documents[0].model_dump_json())

    def test_token_never_appears_in_error_status(self):
        _, status = load_github_source(
            DATA_ROOT, repository=REPO, token=FAKE_TOKEN,
            client=client_for(lambda r: httpx.Response(401)), use_cache=False,
        )
        self.assertNotIn(FAKE_TOKEN, status.model_dump_json())


if __name__ == "__main__":
    unittest.main()
