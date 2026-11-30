# Access Matrix

Complete this matrix before implementing semantic retrieval. Use `Allow` or `Deny` in every relevant cell and explain any decision that is not obvious. The column names match the exact roles implemented in the starter.

This matrix is the **class-level policy**. The enforced truth is the `allowed_roles` field on each individual record; where a record narrows or widens access for a documented reason, the reason column says so. A record with missing or empty `allowed_roles` is denied to everyone.

| Source or record class | Customer Success | Engineering | People Operations | Finance | Owner and reason |
| --- | --- | --- | --- | --- | --- |
| General company handbook | Allow | Allow | Allow | Allow | Company-wide operating guidance (e.g. DOC-SECURITY-404, SLACK-GENERAL-001) |
| Customer communications | Allow | Deny | Deny | Allow | Customer Success owns customer relationships; Finance needs them for refunds and invoices. Exception: the two Atlas emails (EMAIL-ACME-301/302) also allow Engineering because they concern a release date. |
| Customer refund policy | Allow | Deny | Deny | Allow | Finance Operations owns it; Customer Success applies it. Archived versions stay visible but must be marked as not current. |
| Atlas release decisions and brief | Allow | Allow | Deny | Allow | Owner Nora Kim. Customer Success needs the customer-facing date, Finance must validate totals. |
| Local GitHub work items | Deny | Allow | Deny | Deny | Engineering owns technical work. Record-level exceptions: GH-131 (support export) allows Customer Success; GH-142 (billing blocker) allows Finance. |
| Live GitHub work items | Allow | Allow | Deny | Allow | Read-only public repository. Access is assigned by our policy, not by the fact that the API can read it. People Operations has no business need (least privilege). |
| Support cases (SQLite) | Allow | Deny | Deny | Allow | Customer Success owns support cases; Finance needs them for refund decisions. |
| Project status (SQLite) | Allow | Allow | Deny | Allow | Status and target date are needed to answer customers and plan releases. |
| Financial records (customer contract value in SQLite) | Deny | Deny | Deny | Allow | Finance only. Contract values are not needed to answer Maya's priority questions. |
| Restricted HR records | Deny | Deny | Allow | Deny | People Operations only |

## Source Governance

| Source | Stable ID strategy | Citation target | Update or deletion policy | Fallback |
| --- | --- | --- | --- | --- |
| Slack export | `source_id` from the export (e.g. SLACK-ATLAS-101) | Channel, author, timestamp and export file path | Re-sync the export; update records by `source_id`; remove IDs that no longer exist from the index | None needed: the local export is the source |
| Email export | `X-Source-ID` header (e.g. EMAIL-ACME-301) | Subject, sender, date and `.eml` file path | Same as Slack; quoted history is not indexed as a separate fact | None needed |
| Documents | `source_id` in the front matter (e.g. DOC-POLICY-401) | Title, `effective_at`, `status` and file path | Re-index when a file changes; `archived` documents stay searchable but are never presented as current | None needed |
| Local GitHub export | `source_id` (GH-<number>) | Issue number, title, state and file path | Always loaded; live issues are added next to it (decision Phase 4) | Used alone as the fallback when the live source is unavailable |
| Live GitHub repository | `GH-LIVE-<owner>/<repo>#<number>`, distinct from local IDs | Issue `html_url`, number, state, labels and `updated_at` | Full re-sync with pagination; upsert by ID using `updated_at`; remove issues that disappear | Local GitHub export, with a visible "fallback" status (never claim live freshness) |
| SQLite records | `DB-` + primary key, matching the evaluation cases (e.g. `DB-CASE-481`, `DB-P-ATLAS`) | Table name, primary key and the row's `updated_at` / `target_date` | Read at question time through narrow read-only tools, so always current; nothing is copied into the index | Controlled error ("database unavailable"); never invent a status |

## Enforcement Notes

- **Identity source in the prototype:** A fixed profile chosen in Streamlit or passed as `employee_id` to the API, mapped to an `EmployeeContext` (`src/company_assistant/api.py`). This is impersonation for demonstration, not authentication.
- **Where filtering happens:** Before retrieval. `filter_permitted()` in `src/company_assistant/security/permissions.py` removes records whose `allowed_roles` do not include the employee's role before lexical scoring. Semantic search will apply the same role as a Qdrant payload filter at query time, and SQLite tools check the role before running their query.
- **Default when metadata is missing:** Deny. Empty or missing `allowed_roles` matches no role.
- **How citations are rechecked:** Every cited `source_id` must be in the permitted result set of the same request; any other citation is removed and the answer is flagged as an error.
- **How live API access differs from employee authorization:** The app can read every issue in the public repository, but each live issue receives `allowed_roles` from this matrix. API access is never treated as employee permission.
- **Where GitHub credentials are stored:** Only in `.env` (`GITHUB_TOKEN`), which is git-ignored. A public repository needs no token. The token never enters prompts, traces, indexed content or deliverables.
- **How identity is rechecked before an approved action:** When the Approve button is clicked, the employee context is loaded again and checked against the action type and the original requester before anything executes.
- **What the prototype does not secure yet:** Real login and identity propagation, encryption of the local index, data sent to the LLM provider (Groq receives permitted excerpts), and full resistance to prompt injection beyond treating retrieved text as untrusted.
- **Evidence that unauthorized content is excluded before retrieval:** An automated test (Phase 3) will run each profile against all records and assert that DOC-HR-001 never appears in the candidate set for Maya, Leo or Omar.
