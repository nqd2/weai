<div align="center">

![WeAI — Production AI Agent & Document Workspace](docs/assets/weai-hero.png)

# WeAI

**Production AI Agent Runtime & Document Workspace**

[![Version](https://img.shields.io/badge/version-0.4.1-0ea5e9?style=flat-square)](packages/backend/weai/releases/releases.json)
[![Backend](https://img.shields.io/badge/backend-FastAPI%20%7C%20PostgreSQL%20%7C%20SQLAlchemy%20Async-10b981?style=flat-square)](packages/backend)
[![Frontend](https://img.shields.io/badge/frontend-SvelteKit%20%7C%20Tailwind%20CSS-6366f1?style=flat-square)](packages/frontend)

</div>

---

WeAI is a production AI agent and document workspace built for teams that need reliable multi-step execution, format-preserving Office document editing, strict human-in-the-loop revision approvals, and unified Google Workspace integration — backed by PostgreSQL, Redis, SeaweedFS (S3), and an isolated execution sandbox.

---

## Core Capabilities

- **Durable Agent Runtime (`AgentRuntime` & Opt-In `weai.harness:v1`)**
  - Monotonic durable event log with `(run_id, sequence)` deduplication, stream replay, checkpoint recovery, idempotent `start`/`cancel`/`resume`, and automatic reconnection recovery.
  - Strict dual-boundary request budget enforcement: **95,000-character** internal preparation limit and **100,000-character** final serialized JSON body hard limit, with automatic turn-level context compaction.
  - Standalone **"Everything is a plugin"** General Agent Harness (`packages/harness`) with Cordis-style hierarchical scopes (`App -> User -> Session -> Run`), dual execution providers (`LocalHost` + `DockerSandbox`), plan mode, subagents, skills, MCP bridge, interactive/headless CLI, and local HTTP/SSE daemon, mountable into WeAI as opt-in engine `weai.harness:v1`.
  - Tiered model routing with unified Free (`agent-runtime-free`) and Plus plan routing, automatic fallback, and fair message-based usage accounting.
- **Workspace Documents & Atomic Revisions**
  - Upload, inspect, search, preview, and propose format-preserving edits for `.docx`, `.xlsx`, `.pptx`, `.pdf`, and text files.
  - Separation of concerns between **AgentRuntime** (orchestration & pause/resume) and **Revision Service** (patch validation, diff preview, 15-minute approval gate bound to user/resource/base revision/canonical `patch_hash`, atomic DB publication, and compensating rollback).
  - Immutable checksum-addressed staged artifacts in S3/SeaweedFS.
- **Unified Google Workspace Integration (MCP)**
  - Single per-user Google Workspace connection covering **Google Drive, Docs, Sheets, and Slides** directly from chat.
  - Built-in Google Drive picker, inline file cards with recognizable file-type icons, and side-by-side approval previews before any external file is modified or deleted.
- **Isolated Sandbox & MCP Tooling**
  - Dedicated sandbox service for code execution and Office document processing, plus an MCP Gateway and Skill Runtime with tool isolation, timeouts, rate limits, and audit trails.
- **Team Auth, RBAC & Admin Controls**
  - Google OAuth sign-in with workspace approval (`DEFAULT_USER_ROLE=pending`), role-based access control, group permissions, analytics, model/provider configuration, and end-user release notes (`0.4.1`).

---

## Architecture

![WeAI System Architecture](docs/assets/weai-architecture.png)

### Service Boundaries

| Component | Ownership |
| --- | --- |
| **SvelteKit Workspace** (`packages/frontend`) | Chat UI, Document Library, live execution cards, interactive file previews, Workspace tools/skills/prompts/models, Admin & RBAC. |
| **WeAI Core & Auth** (`packages/backend/weai`) | Authentication, principal/RBAC enforcement, chat persistence, OpenAI-compatible provider routing, and WeAI HTTP/Socket APIs. |
| **AgentRuntime & Harness** (`packages/backend/weai/agent_runtime`, `packages/harness`) | Conversation & run orchestration (`weai.agent_runtime:v1` default; `weai.harness:v1` opt-in), Cordis-style plugin kernel, durable event log, checkpoints, cancellation, recovery, context compaction, and agent-approval pause/resume. |
| **Document API & Revision Service** | `read`, `inspect`, `search`, `propose_edit`, `export`, diff preview, 15-minute approval binding, atomic revision commit, and rollback. |
| **MCP Gateway & Skill Runtime** | Tool discovery, isolated invocation, Google Workspace MCP connector, skill versioning, and audit logging. |
| **Infrastructure** | **PostgreSQL + pgvector** (app data, revisions, outbox), **SeaweedFS** (S3 object storage), **Redis** (streams/pub-sub), **Sandbox** (isolated execution). |

---

## Repository Layout

```text
.
├── packages/
│   ├── harness/                  # Standalone plugin-based General Agent Harness (CLI, HTTP/SSE, kernel)
│   ├── backend/
│   │   ├── weai/                 # FastAPI app, routers, auth, RBAC, agent_runtime + harness_adapter, documents
│   │   ├── tests/                # Backend unit, contract, and adapter test suites
│   ├── frontend/
│   │   ├── src/                  # SvelteKit application (chat, workspace, documents, admin)
│   │   └── scripts/              # Build info, Pyodide bundling, i18n checks
│   ├── google-workspace-mcp/     # Google Workspace MCP connector service
│   └── sandbox/                  # Isolated code & document processing sandbox
├── docs/                         # ADRs, design specs, v2 contracts, UI & release guides
├── envs/                         # Environment templates (dev & prod)
├── scripts/                      # Local dev orchestration & release checks
├── compose.yaml                  # Full Docker Compose stack
└── start-dev.ps1                 # One-command local development launcher (Windows)
```

---

## Quick Start (Local Development)

### Prerequisites

- **Python 3.12** & [`uv`](https://docs.astral.sh/uv/)
- **Node.js 22+** & `npm`
- **PostgreSQL 16+** (with `pgvector`) & **SeaweedFS** (auto-started by `start-dev.ps1` unless skipped)

### 1. Environment Setup

Copy the example environment files and configure your secrets and provider keys:

```powershell
Copy-Item packages/backend/.env.example packages/backend/.env
Copy-Item packages/frontend/.env.example packages/frontend/.env
```

See [`envs/`](envs/) for full development and production templates (`backend.dev.env.example`, `backend.prod.env.example`, `frontend.dev.env.example`, `frontend.prod.env.example`).

### 2. Install Dependencies

```powershell
# Backend virtual environment
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -r packages\backend\requirements-agent-runtime.lock

# Frontend dependencies
Push-Location packages/frontend
npm ci --force
Pop-Location
```

### 3. Run the Local Stack

```powershell
.\start-dev.ps1
```

This starts SeaweedFS, PostgreSQL, the Sandbox, Backend (`:8080`), Google Workspace Connector, Background Worker, and SvelteKit Frontend (`:5173`).

> Use `.\start-dev.ps1 -SkipPostgres -SkipSeaweedFS` if you already run PostgreSQL and SeaweedFS externally.

### Docker Compose

For containerized deployment (app, worker, sandbox, google-connector, PostgreSQL, Redis, SeaweedFS):

```bash
cp .env.example .env
docker compose up -d --build
```

### Standalone General Agent Harness (CLI & HTTP/SSE Daemon)

```powershell
# Editable install into the existing venv (zero extra dependencies)
uv pip install --python .venv\Scripts\python.exe --no-deps -e packages/harness

# Interactive coding REPL or local HTTP/SSE runtime daemon
.venv\Scripts\python.exe -m harness.cli.main --profile local_coding
.venv\Scripts\python.exe -m harness.cli.main serve --host 127.0.0.1 --port 8765
```

See [packages/harness/README.md](packages/harness/README.md) for profiles, plugins, and CLI options.

---

## Testing & Verification

### General Agent Harness

```powershell
python -m pytest packages/harness/tests -v
python -m ruff check packages/harness
```

### Backend

```powershell
Set-Location packages/backend
python -m pytest tests/<test_file.py>
```

> PostgreSQL integration tests require `AGENT_RUNTIME_TEST_POSTGRES_URL` pointing to a **disposable** test database.

### Frontend

```powershell
Set-Location packages/frontend
node node_modules/vitest/vitest.mjs run --passWithNoTests
npm run build
```

### Release Manifest Check

```powershell
$env:WEAI_RELEASE_VERSION="0.4.1"
python scripts/check_release_manifest.py --production
```

---

## Documentation

- [Documentation Index](docs/README.md)
- [ADR-001: Production AgentRuntime Path](docs/adr/ADR-001-agent-runtime-production-path.md)
- [ADR-002: Runtime Contract & Domain Boundaries](docs/adr/ADR-002-agent-runtime-contract-domain-boundaries.md)
- [ADR-003: General Agent Harness Plugin Architecture](docs/adr/ADR-003-general-agent-harness-plugin-architecture.md)
- [General Agent Harness Design](docs/design/general-agent-harness.md)
- [General Agent Harness Package README](packages/harness/README.md)
- [Production AgentRuntime Implementation Plan](docs/plans/production-agent-implementation-plan.md)
- [Agent Runtime Use Cases, Design & Tests (VI)](docs/design/agent-runtime-use-cases-design-and-tests.md)
- [Google Workspace Design](docs/design/google-workspace.md)
- [Frontend UI Guidelines](docs/design/frontend-ui-guidelines.md)
- [WeAI Release Notes Guide](docs/release-notes-guide.md)
- [1min.ai OpenAI-Compatible Provider Setup](docs/1min-api/openai-compatible.md)
