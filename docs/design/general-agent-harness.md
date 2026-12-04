# General Agent Harness Design (`packages/harness` & WeAI Adapter)

**Related:** [ADR-002](../adr/ADR-002-agent-runtime-contract-domain-boundaries.md) | [ADR-003](../adr/ADR-003-general-agent-harness-plugin-architecture.md) | [Package README](../../packages/harness/README.md)

---

## 1. Layered Architecture

```mermaid
flowchart TB
    subgraph Surfaces["User Surface & Transport Plugins"]
        CLI["Interactive / Headless CLI<br/>(ANSI REPL + -p JSON)"]
        HTTP["Local HTTP/SSE Daemon<br/>(FastAPI + Last-Event-ID Replay)"]
        WEAI_UI["WeAI Engine Adapter<br/>(weai.harness:v1 + Socket.IO)"]
    end

    subgraph Kernel["packages/harness/harness/kernel"]
        CTX["Hierarchical Context<br/>App -> User -> Session -> Run"]
        SCOPE["EffectScope Tree<br/>(LIFO Reversible Disposers)"]
        BUS["Typed EventBus<br/>(emit / parallel / serial / bail / waterfall)"]
        CFG["4-Layer Config Resolver<br/>(Bundle -> Profile -> User -> Runtime Patch)"]
    end

    subgraph Loop["Concrete Driver"]
        ALOOP["AgentLoopPlugin<br/>start / stream(after_seq) / cancel / resume / get_status"]
    end

    subgraph Seams["Capability Seams (Protocols -> Swappable Providers)"]
        S_MODEL["MODEL_SERVICE<br/>(OpenAI / Anthropic / WeAI Gateway)"]
        S_STORE["STORAGE_SERVICE<br/>(SQLite WAL / WeAI Postgres)"]
        S_EXEC["FILESYSTEM_SERVICE & SHELL_SERVICE<br/>(LocalHost / DockerSandbox)"]
        S_APPROVAL["APPROVAL_SERVICE<br/>(CLI Prompt / Fail-Closed / WeAI Pause-Resume)"]
        S_ARTIFACT["ARTIFACT_SERVICE<br/>(Local SHA-256 CAS / WeAI ObjectStore)"]
    end

    subgraph Plugins["Agentic & WeAI Consumer Plugins"]
        P_BUDGET["Budget & Compaction<br/>(95k prep / 100k wire JSON / SurfaceOp)"]
        P_AGENTIC["Plan Mode / Subagents / Skills / MCP / Memory / Hooks / 2-Tier Creator"]
        P_WEAI["WeAI Domain Plugins<br/>(Documents read-propose / GWorkspace / RBAC)"]
    end

    Surfaces --> ALOOP
    ALOOP --> Kernel
    Kernel --> Seams
    Kernel --> Plugins
    Plugins --> Seams
```

---

## 2. Concrete Agent Loop & Typed Hooks

`AgentLoopPlugin` (`packages/harness/harness/plugins/agent_loop.py`) drives the `Session -> Turn -> Step` lifecycle while delegating cross-cutting behavior to 9 typed hooks:

| Hook | Dispatch Mode | Primary Subscribers & Responsibility |
| --- | --- | --- |
| `agent/turn-starting` | `serial` | Session/run setup, `HookProtocolPlugin` (`SessionStart`). |
| `agent/pre-step` | `waterfall` | `PromptAssemblerPlugin` (`priority=-100`), `BudgetCompactionPlugin` (`priority=100`, 95k prep + 75% compaction via `SurfaceOp`), `HookProtocolPlugin` (`UserPromptSubmit`). |
| `model/pre-send` | `waterfall` | `BudgetCompactionPlugin` exact wire JSON verification (`<=100,000` chars, `<=380,000` UTF-8 bytes, token ceiling) before HTTP send. |
| `agent/request-error` | `bail` | `ModelRetryPlugin` (bounded backoff on 429/5xx) & `BudgetCompactionPlugin` (overflow compact-and-retry). |
| `tool/guard` | `bail` | `PlanModePlugin` (`priority=-100` blocks mutations in `plan` mode), `CreatorModePlugin`, `ToolGuardLedgerPlugin`, `HookProtocolPlugin` (`PreToolUse`). Fail-closed on `None`/`ask` without approver. |
| `tool/execute` | `waterfall` | `ToolGuardLedgerPlugin` (durable invocation claim, `outcome_unknown` quarantine, dynamic artifact offload) & `HookProtocolPlugin` (`PostToolUse`). |
| `agent/post-step` | `serial` | Checkpoint persistence and telemetry. |
| `agent/turn-stopping` | `serial` | `SubagentsPlugin` reactive wakeup injection, `HookProtocolPlugin` (`Stop`). |
| `agent/turn-aborting` | `serial` | `SubagentsPlugin` cascading child cancellation & cleanup before cancel completion. |

---

## 3. WeAI Integration Mapping (`packages/backend/weai/agent_runtime/harness_adapter/`)

| Harness Seam | WeAI Adapter Plugin | Underlying WeAI Component & Boundary |
| --- | --- | --- |
| Engine Lifecycle | `WeAIHarnessEngine` (`engine.py`) | Composes `App -> User -> Session -> Run` over `weai_enterprise` (`allow_code_plugins=False`). |
| `STORAGE_SERVICE` & `ARTIFACT_SERVICE` | `WeAIPostgresStoragePlugin` (`storage_plugin.py`) | Wraps `AgentRepository` & `AgentArtifactStore` (`ar_agent_*` tables). |
| `MODEL_SERVICE` | `WeAIProviderGatewayPlugin` (`provider_plugin.py`) | Wraps `ProviderGateway`, `ContextManager`, `RequestBudgetManager`, `validate_context_budget`. |
| Event Transport | `WeAISocketIOTransportPlugin` (`transport_plugin.py`) | Forwards durable `session/event` via `get_event_emitter` **after** persistence. |
| `FILESYSTEM_SERVICE` & `SHELL_SERVICE` | `WeAISandboxPlugin` (`plugins/sandbox_plugin.py`) | Configures `DockerSandboxExecutionPlugin` with `SandboxClient` URL & token. |
| `TOOL_SERVICE` (Documents) | `WeAIDocumentPlugin` (`plugins/document_plugin.py`) | Exposes read/inspect/search/propose_edit/export + `ResourceRequestPipeline` **only**; `_FORBIDDEN_REVISION_ACTIONS` blocks commit/rollback. |
| `TOOL_SERVICE` (Google Workspace) | `WeAIGoogleWorkspacePlugin` (`plugins/google_workspace_plugin.py`) | Wraps `google_workspace_cli_tools` with per-call RBAC & `valid_proposal` check. |
| `APPROVAL_SERVICE` | `WeAIApprovalPlugin` (`plugins/approval_plugin.py`) | Bridges tool/user pause-resume (`waiting_approval` / `waiting_user_input`), decoupled from `RevisionService`. |

Engine selection in `packages/backend/weai/agent_runtime/contracts.py` and `runtime.py` defines `HARNESS_ENGINE_TYPE = 'weai.harness'`, `HARNESS_ENGINE_VERSION = 'v1'` as an opt-in engine for new conversations (`WEAI_AGENT_ENGINE=weai.harness`), keeping `weai.agent_runtime:v1` as default and rejecting cross-engine checkpoint/resume with HTTP `409` (`runtime_binding_mismatch`).

---

## 4. Verification Status

- **Standalone Harness Suite**: `packages/backend/.venv/Scripts/python.exe -m pytest packages/harness/tests -v` — 81/81 tests passing (kernel, config, SQLite/CAS storage, loop, models, 95k/100k budgets, LocalHost/DockerSandbox providers, guard/ledger/SSRF tools, plan mode, subagents, memory/hooks, skills, MCP, 2-tier creator mode, CLI/REPL, FastAPI/SSE).
- **WeAI Adapter & Runtime Suites**: `tests/test_harness_adapter.py` (7/7) + core agent runtime tests (57 passed + 36 runner tests passed under `ENABLE_DB_MIGRATIONS=false`).
- **Pending Staging Gates**: Disposable PostgreSQL integration (`AGENT_RUNTIME_TEST_POSTGRES_URL`), live LLM + Docker Sandbox + Socket.IO UI end-to-end verification, and staging load/recovery/backup-restore gates.
