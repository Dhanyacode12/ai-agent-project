"""Read-only connector for one live GitHub repository, with a local fallback.

Design (see deliverables/DECISIONS.md, Phase 4):
- Only GET requests to the GitHub Issues REST API; nothing is ever written.
- Live issues are *added* to the local export; if the API fails, the local
  export is used alone and the status says "fallback" (never fake freshness).
- Access comes from our access matrix, not from the fact that the API can read
  the repository.
- The token (optional, only for private repositories) is sent in the HTTP
  header only. It never enters a document, status message, trace, or prompt.
"""

import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError

from company_assistant.connectors.github import load_github_issues
from company_assistant.models import CompanyDocument, EmployeeRole

load_dotenv(Path(__file__).resolve().parents[3] / ".env")

API_ROOT = "https://api.github.com"
PER_PAGE = 50
MAX_PAGES = 5  # 250 issues at most; more than that is treated as an error
TIMEOUT_SECONDS = 10.0
CACHE_SECONDS = 300  # successful live fetches are reused for 5 minutes
FAILURE_CACHE_SECONDS = 30  # failures are retried sooner
REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

# Access matrix row "Live GitHub work items": CS, Engineering, Finance allowed.
LIVE_ALLOWED_ROLES: frozenset[EmployeeRole] = frozenset(
    {"customer_success", "engineering", "finance"}
)


class LiveGitHubError(RuntimeError):
    """Controlled failure that triggers the local fallback."""


class GitHubSourceStatus(BaseModel):
    """Visible state of the GitHub source, shown in the UI and the trace."""

    mode: Literal["live", "fallback", "local_only"]
    repository: str | None = None
    live_issue_count: int = 0
    local_issue_count: int = 0
    detail: str
    checked_at: datetime


class _User(BaseModel):
    login: str


class _Label(BaseModel):
    name: str


class LiveIssue(BaseModel):
    """Only the fields the product needs from the GitHub API response."""

    number: int
    title: str
    body: str | None = None
    state: str
    html_url: str
    updated_at: datetime
    user: _User
    labels: list[_Label] = Field(default_factory=list)
    assignees: list[_User] = Field(default_factory=list)
    pull_request: dict | None = None  # present only for pull requests


def live_source_id(repository: str, number: int) -> str:
    """Stable ID: does not change when the issue title changes."""

    return f"GH-LIVE-{repository}#{number}"


def normalize_live_issue(issue: LiveIssue, repository: str) -> CompanyDocument:
    """Turn one API issue into the same contract as the local issues."""

    labels = ", ".join(label.name for label in issue.labels)
    assignees = ", ".join(user.login for user in issue.assignees)
    content = (
        f"State: {issue.state}\nLabels: {labels}\n"
        f"Assignees: {assignees or 'Unassigned'}\n\n{issue.body or ''}"
    ).strip()
    return CompanyDocument(
        source_id=live_source_id(repository, issue.number),
        source_type="github",
        title=f"Issue #{issue.number}: {issue.title}",
        content=content,
        source_path=issue.html_url,
        allowed_roles=LIVE_ALLOWED_ROLES,
        author=issue.user.login,
        occurred_at=issue.updated_at,
        metadata={
            "origin": "live",
            "repository": repository,
            "number": issue.number,
            "state": issue.state,
            "labels": labels,
            "assignees": assignees,
            "url": issue.html_url,
        },
    )


def _error_for(response: httpx.Response) -> LiveGitHubError:
    """Explain an API error without echoing headers or credentials."""

    code = response.status_code
    if code in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
        return LiveGitHubError("GitHub rate limit reached")
    if code == 401:
        return LiveGitHubError("GitHub rejected the configured token")
    if code == 404:
        return LiveGitHubError("Repository not found or not accessible")
    return LiveGitHubError(f"GitHub API returned HTTP {code}")


def fetch_live_issues(
    repository: str,
    token: str | None = None,
    client: httpx.Client | None = None,
) -> list[CompanyDocument]:
    """Fetch every issue (open and closed) page by page. Raises LiveGitHubError."""

    if not REPOSITORY_PATTERN.match(repository):
        raise LiveGitHubError("GITHUB_REPOSITORY must look like owner/repository")

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    owns_client = client is None
    client = client or httpx.Client(timeout=TIMEOUT_SECONDS)
    url: str | None = f"{API_ROOT}/repos/{repository}/issues"
    params: dict | None = {"state": "all", "per_page": PER_PAGE}
    documents: list[CompanyDocument] = []
    try:
        for _ in range(MAX_PAGES):
            try:
                response = client.get(url, params=params, headers=headers)
            except httpx.HTTPError as error:
                raise LiveGitHubError(
                    f"Network error: {type(error).__name__}"
                ) from None
            if response.status_code >= 400:
                raise _error_for(response)
            try:
                items = response.json()
            except ValueError:
                raise LiveGitHubError("GitHub returned invalid JSON") from None
            if not isinstance(items, list):
                raise LiveGitHubError("GitHub returned an unexpected response shape")
            for item in items:
                try:
                    issue = LiveIssue.model_validate(item)
                except ValidationError:
                    raise LiveGitHubError(
                        "GitHub returned a malformed issue record"
                    ) from None
                if issue.pull_request is not None:
                    continue  # the Issues API also lists pull requests
                documents.append(normalize_live_issue(issue, repository))
            url = response.links.get("next", {}).get("url")
            params = None  # the "next" link already contains the query
            if not url:
                return documents
        raise LiveGitHubError(f"More than {MAX_PAGES} pages of issues; not loaded")
    finally:
        if owns_client:
            client.close()


_cache: dict[str, tuple[float, list[CompanyDocument], GitHubSourceStatus]] = {}


def clear_cache() -> None:
    """Forget cached live results (used by tests and a future refresh button)."""

    _cache.clear()


def load_github_source(
    data_root: Path = Path("data/raw"),
    repository: str | None = None,
    token: str | None = None,
    client: httpx.Client | None = None,
    use_cache: bool = True,
) -> tuple[list[CompanyDocument], GitHubSourceStatus]:
    """Return local issues plus live issues when available, and a visible status."""

    if repository is None:
        repository = os.getenv("GITHUB_REPOSITORY", "")
    repository = repository.strip()
    if token is None:
        token = os.getenv("GITHUB_TOKEN", "").strip() or None
    local = load_github_issues(data_root / "github")
    now = datetime.now(UTC)

    if not repository:
        return local, GitHubSourceStatus(
            mode="local_only",
            local_issue_count=len(local),
            detail="GITHUB_REPOSITORY is not set; using the local export only",
            checked_at=now,
        )

    cached = _cache.get(repository) if use_cache else None
    if cached and time.monotonic() < cached[0]:
        return cached[1], cached[2]

    try:
        live = fetch_live_issues(repository, token=token, client=client)
    except LiveGitHubError as error:
        result = local, GitHubSourceStatus(
            mode="fallback",
            repository=repository,
            local_issue_count=len(local),
            detail=f"Live GitHub unavailable ({error}); using the local export only",
            checked_at=now,
        )
        ttl = FAILURE_CACHE_SECONDS
    else:
        result = local + live, GitHubSourceStatus(
            mode="live",
            repository=repository,
            live_issue_count=len(live),
            local_issue_count=len(local),
            detail=f"Loaded {len(live)} live issues from {repository}",
            checked_at=now,
        )
        ttl = CACHE_SECONDS

    if use_cache:
        _cache[repository] = (time.monotonic() + ttl, *result)
    return result
