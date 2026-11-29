# Google Workspace connection

Google login identifies the WeAI user with `openid email profile`. New users keep
the existing pending/admin approval flow. Connecting Workspace is a separate
action in chat Integrations or Workspace → Documents. It must authorize the same
Google subject as the login; matching an email string alone is insufficient.

One encrypted per-user grant supplies Picker, official Drive/Docs/Sheets/Slides
MCP tools, imports and document sync. Its only data scope is
`https://www.googleapis.com/auth/drive.file`. The user must choose existing files
with Picker before WeAI can access them. A pasted URL does not grant access.
Never expand the scope to resolve an inaccessible file; select it again in Picker.

## Configuration

Set Google login with `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`,
`GOOGLE_REDIRECT_URI`, and an explicit frontend CORS origin. Enable the Picker
entry point with `ENABLE_GOOGLE_DRIVE_INTEGRATION=true`.

Current Google MCP clients must have **Use this client for an AI-powered agent**
selected. Google recommends a separate agent client when the existing client
also supports non-agent features. Set the optional pair
`GOOGLE_WORKSPACE_CLIENT_ID` and `GOOGLE_WORKSPACE_CLIENT_SECRET` for this client;
both values must be supplied together. Otherwise WeAI uses the login client.
Changing the effective Workspace client requires reconnecting.
See [Google's client setup](https://developers.google.com/workspace/docs/api/guides/configure-mcp-server).

Register these callbacks for each deployed backend origin:

- Login client: `/oauth/google/login/callback`.
- Workspace client: `/oauth/clients/mcp:google-drive/callback`.

For separate local development, the origin is `http://127.0.0.1:8080`. Use
`http://localhost:8080` consistently instead when that is the frontend host.
The initiating chat or documents path is stored server-side and restored only
when its frontend origin is allowlisted.

Set `GOOGLE_DRIVE_API_KEY` to a browser API key restricted to **Google Picker
API** and your exact website referrers, for example
`http://127.0.0.1:5173/*`. Set `GOOGLE_DRIVE_APP_ID` to the numeric Cloud project
number of that key and the Workspace client. For the development project `weai`
this is `990347055283`. The browser obtains only a short-lived access token;
refresh tokens and client secrets stay on the backend.

In Google Cloud, enable Google Drive, Docs, Sheets, Slides and Picker APIs, plus
Drive MCP, Docs MCP, Sheets MCP and Slides MCP APIs. Declare identity scopes and
`drive.file` only. Keep External/Testing and the intended test users until a
separate production rollout is approved. Testing refresh grants can expire after
seven days; reconnect when required.

## Official MCP profiles

Configure four enabled MCP connections in Admin → Tools, with OAuth authentication
and these exact stable IDs and URLs. Shared authorization ignores stored scope,
static bearer keys and custom Authorization headers on these destinations.

| ID | URL |
| --- | --- |
| google-drive | `https://drivemcp.googleapis.com/mcp/v1` |
| google-docs | `https://docsmcp.googleapis.com/mcp/v1` |
| google-sheets | `https://sheetsmcp.googleapis.com/mcp/v1` |
| google-slides | `https://slidesmcp.googleapis.com/mcp/v1` |

Give intended users explicit read grants on each connection. Missing grants keep
a connection private to admins. The same user grant authenticates all four
services; tools still recheck current principal and connection access on use.
The [official tool reference](https://developers.google.com/workspace/guides/mcp-server-tools)
documents the provider capabilities. WeAI deliberately exposes a smaller mutation
surface with its own policy.

## Approval and recovery

Safe reads use an explicit tool allowlist. Creates, copies, metadata changes,
trash and access requests require user confirmation. Full tool mode, model
approval flags and provider read-only annotations cannot bypass that gate.
Unknown tools and direct app RPC calls fail closed.

Native content edits create a document preview. Revision Service validates the
exact hash, actor, resource, current permission, base revision and fixed
15-minute approval window. Local commit creates the revision and sync job
atomically; remote sync is a separate visible state. Workers use the approving
actor's connection and generation. A missing remote revision token blocks native
writes. An uncertain provider write is quarantined for reconciliation.

## Upgrade and verification

Back up the deployment before applying versioned migrations through the existing
V2 migration runner. No legacy token backfill is performed. Previous broad or
identity-unverified grants require reconnecting; old document-only credentials
are retired. Existing jobs without an actor binding must not adopt owner/admin
credentials. Do not downgrade across retired credentials to recover old grants.

Verify in a disposable environment: pending user approval; same-account connect;
wrong-account rejection; Picker file ID preservation; unpicked-file denial;
read access across all four tools; exact preview approval/rejection; stale
permissions; expiry; concurrent edits; commit retry; unknown write outcomes;
restart and compensating rollback where supported. Local unit tests do not
establish live provider capability or production readiness.
