# ADR-003: General Agent Harness plugin architecture and WeAI integration

**Status:** Accepted

**Related:** [ADR-001](ADR-001-agent-runtime-production-path.md), [ADR-002](ADR-002-agent-runtime-contract-domain-boundaries.md), [General Agent Harness Design](../design/general-agent-harness.md)

## Context

WeAI's `AgentRuntime` (`weai.agent_runtime:v1`) enforces durable execution, dual request budgets (95,000 / 100,000 characters), Revision Service separation, and multi-user isolation, but its tool resolution, prompt assembly, compaction, and loop extensions were tightly coupled to WeAI's FastAPI/chat middleware. At the same time, the workspace needed a standalone, CLI-capable, full-fledged General Agent Harness (supporting coding workflows, plan mode, subagents, skills, MCP servers, local/sandbox execution, and HTTP/SSE serving) without duplicating runtime invariants or breaking existing `weai.agent_runtime:v1` conversations.

## Decisions

1. **Standalone Microkernel Package with One-Way Dependency (`weai -> harness`)**
   - Build `packages/harness` (`mini-hermes-harness`) as a pure Python (`>=3.11, <3.13`) package with zero `weai` imports and zero new third-party dependencies beyond the existing workspace stack.
   - All subsystems—storage, models, execution environment, tools, prompt assembly, compaction, permissions, plan mode, subagents, skills, MCP, hooks, creator mode, CLI, and HTTP/SSE server—are implemented as plugins over typed `ServiceKey` capability seams (`packages/harness/harness/seams/`).
   - Mount WeAI capabilities (PostgreSQL `AgentRepository`, `ProviderGateway`, `Socket.IO`, `DockerSandbox`, `Document API`, `Google Workspace CLI`, and `ApprovalService`) strictly on the WeAI side in `packages/backend/weai/agent_runtime/harness_adapter/`.

2. **Cordis-in-Python Spatiotemporal Composability**
   - `Context` (`App -> User -> Session -> Run`) isolates multi-tenant state per principal, conversation session, and run with zero cross-user leakage in global singletons.
   - `EffectScope` / `ForkScope` guarantees deterministic LIFO async teardown (`teardown == setup`), supporting reactive `inject(...)` activation/suspension and live `update(...)` rollback.
   - `EventBus` provides `emit`, `parallel`, `serial`, `bail`, and `waterfall` dispatch around a single concrete `AgentLoopPlugin` driver.

3. **Dual Execution Providers via Abstract Capability Seams**
   - `FILESYSTEM_SERVICE` and `SHELL_SERVICE` decouple consumer tools (`read_file`, `write_file`, `edit_file`, `glob_files`, `grep_files`, `run_shell`) from the underlying execution backend.
   - `LocalHostExecutionPlugin` serves standalone local coding with realpath/symlink confinement and command policy; `DockerSandboxExecutionPlugin` targets WeAI's isolated sandbox HTTP contract. Switching between them is profile-driven (`local_coding.toml` vs `weai_enterprise.toml`).

4. **Unified Durable Contract & Invariants in Harness Core**
   - Every surface runs through `start`, `stream(after_sequence)`, `cancel`, `resume`, and `get_status`, backed by `StorageService` (`SqliteStoragePlugin` standalone; `WeAIPostgresStoragePlugin` in WeAI).
   - Events persist before publishing (`(run_id, sequence)` monotonic deduplication, `snapshot_required` gap recovery); uncertain external tool failures quarantine as `outcome_unknown` and block blind retry/resume until reconciled.
   - `BudgetCompactionPlugin` enforces 95,000-character internal preparation compaction (complete older turns via lossless `SurfaceOp`) and rejects `>100,000` serialized wire JSON characters (or `>380,000` UTF-8 bytes or exceeded tokens) prior to outbound provider calls.
   - Ollama remains strictly outside the product target (`assert_not_ollama` rejects Ollama models and endpoints across model plugins, CLI, server, and WeAI adapter).

5. **Two-Tier Creator Mode & Strict Domain Boundaries**
   - **Tier 1** (read-only introspection + Pydantic-validated declarative patches, `SKILL.md` reload, MCP server mount) is available in both local and enterprise profiles.
   - **Tier 2** (dynamic Python plugin proposal/loading with AST safety checks and approval gating) is permitted **only** when `allow_code_plugins = true` (`local_coding`) and is hard-blocked on `weai_enterprise` (`allow_code_plugins = false`).
   - `WeAIDocumentPlugin` exposes only `read`/`inspect`/`search`/`propose_edit`/`export` tools; commit and rollback remain exclusively with `RevisionService`. `WeAIApprovalPlugin` handles agent tool pause/resume without conflating it with document revision approval.

6. **Opt-In Engine Selection (`weai.harness:v1`)**
   - `HARNESS_ENGINE_TYPE = 'weai.harness'`, `HARNESS_ENGINE_VERSION = 'v1'` is registered alongside `CURRENT_ENGINE_TYPE = 'weai.agent_runtime'`, `CURRENT_ENGINE_VERSION = 'v1'`.
   - `weai.agent_runtime:v1` remains the default production execution path. New conversations opt in via `WEAI_AGENT_ENGINE=weai.harness` (or explicit `engine_type`); cross-engine conversation switching or checkpoint resume raises HTTP `409` (`runtime_binding_mismatch`).

## Consequences

- **Positive**: Standalone CLI and HTTP/SSE surfaces test and uphold the exact same durability, budget, and approval invariants required by WeAI production. Swapping storage, sandbox, or model providers requires profile/plugin changes rather than core loop edits.
- **Constraints**: Live PostgreSQL integration, Docker sandbox end-to-end execution, and staging security/recovery gates remain required before enabling `weai.harness:v1` canary traffic in production (see [ADR-001](ADR-001-agent-runtime-production-path.md) and [ADR-002](ADR-002-agent-runtime-contract-domain-boundaries.md)).
