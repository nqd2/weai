# Per-user Google Workspace implementation plan

Approved specification: the plan in this chat (2026-11-29). Login uses only
openid/email/profile. A verified, approved WeAI user connects the SAME Google
subject using drive.file and PKCE S256. Picker, Drive/Docs/Sheets/Slides MCP,
document import and workers use ONE encrypted, durable per-user grant. Google
Cloud work uses Chrome as tranothuecoltd@gmail.com; product E2E logs in as
quyduc1404@gmail.com. Work in the supplied checkout, preserve pre-existing edits,
use existing dependencies, and do not reset any database or perform production
changes.

## Task 1: shared credential authority

Implement `weai.integrations.google_workspace` with explicit official server
registry (google-drive/docs/sheets/slides), canonical provider
`mcp:google-workspace`, durable connection metadata and single-use OAuth attempts.
Use OAuthSession encryption and PostgreSQL async transactions/FKs/uniqueness.
Connect validates current principal, Google identity subject, granted scopes,
browser binding, expiry, OIDC nonce and PKCE. Canonical callback remains
`/oauth/clients/mcp:google-drive/callback`. Persist safe return context and return
to the originating chat/documents page. Existing generic MCP OAuth remains
functional. Old/unverified/broad-scope Google grants require reconnect.

Shared service contract (headless safe):

- `GoogleWorkspaceConnectionService` accepts optional async session factory and
  injectable Google transport for isolated tests; production uses existing DB.
- `get_status(user_id: str) -> dict`: connected, state, account_email, scopes,
  services, reason; never secrets.
- `get_access_token(user_id: str, *, force_refresh=False) -> dict`: access_token,
  expires_at, account_email, scopes, connection_id, generation. Raises typed
  `GoogleWorkspaceConnectionError(code, message, status_code)` on failure.
- `disconnect(user_id: str)`: invalidate shared grant and caches atomically.
- `begin_authorization(request, user, return_to=None) -> RedirectResponse` and
  `complete_authorization(request) -> RedirectResponse` own durable OAuth state.
- `get_google_workspace_service()` returns the headless production service.
- `official_google_service(connection: dict) -> str | None` recognizes ONLY
  exact official /mcp/v1 URLs for the four services, never name substrings.

Integrate manager/main authorization and token lookup. Configure official MCP
profiles using the shared Google login OAuth client; never infer broad scopes
from metadata. Provide explicit public Picker app_id, api_key and client_id
configuration. Add migration after the current V2 migration head. Add security,
state/replay, account mismatch, refresh, disconnect and database tests first.

## Task 2: frontend and document connection consumers

Keep `/api/v1/agent-runtime/drive/status` backed by shared status. Picker token
response is `{connected, access_token, expires_at, account_email, app_id}` with
no-store. `/drive/connect` delegates to canonical authorization; remove separate
DriveCredential OAuth consumers and GIS fallback. Add DELETE `/drive/connection`.
Update Picker to use backend access tokens only, explicit setAppId, fresh tokens
per operation and no cross-user browser token cache. Preserve drafts, model,
attachments and conversation route across Connect; enable the initiating tool
after return. Attach Picker file IDs unchanged and select the relevant official
MCPs by MIME type. Re-pick is required when a pasted/old file lacks drive.file
access. Follow the existing frontend UI guidelines and MaterialFileIcon.

## Task 3: Google MCP policy and durable approval

All four official servers use the shared credential service for discovery and
invocation, current connection RBAC, immutable Authorization and bounded output.
Explicit safe-read/export policy; all creates/copies/renames/moves/trash/shares
need authoritative approval. No `confirm_mutating_tools=false`, `full` mode or
unverified `approved` bypass for this group. Unknown tools fail closed. Content
mutators return a Revision Service preview instead of directly invoking Google.
Approval binds exact principal, target, tool and canonical arguments. Preserve
durable invocation/recovery and quarantine uncertain external outcomes.

## Task 4: Revision Service / worker bridge

Only current supported operations: replace_text, append_paragraph, set_cell,
append_row, add_sheet, add_slide (existing native restrictions remain). Import
Google-native snapshots via Document API; stage immutable preview and preserve
the 15-minute approval window and atomic local publication. Bind preview to
Google file/account/connection generation/remote revision. Sync jobs carry the
approving actor and connection, never fall back to owner/admin tokens. Workers
translate approved operations to official update_doc/update_spreadsheet/
update_presentation with frozen requiredRevisionId. Missing version capability
blocks writes. Keep local commit vs remote sync status distinct. Preserve
permission checks, retry idempotency, conflicts, compensating rollback and
unknown-outcome quarantine. Add focused native MCP and worker regressions.

## Task 5: rollout, docs and verification

Update architecture/configuration docs and examples. No old token backfill:
require same-account reauthorization; retire DriveCredential model/store through
a versioned migration. Run focused backend tests, document/revision/runtime
regressions, frontend Vitest and git diff --check. PostgreSQL-only tests require
AGENT_RUNTIME_TEST_POSTGRES_URL pointing to a disposable database.

Only after local tests: Chrome/Cloud as tranothue, keep Testing and quyduc test
user, enable product APIs + Picker + four MCP APIs, declare identity + drive.file
only, validate client/redirects/referrers, remove broad test scopes/grants with
appropriate action-time confirmation. Dev backend/worker reload if needed.
Chrome product E2E as quyduc using owned disposable Docs/Sheets/Slides: login,
Connect once, Picker, read/summary, unpicked-file denial, preview approve/deny,
remote edit, conflict, rollback and restart persistence. Record exact evidence;
do not claim production readiness from local tests.
