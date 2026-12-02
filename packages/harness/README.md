# Mini-Hermes General Agent Harness (`packages/harness`)

Standalone, **"Everything is a plugin"** Python General Agent Harness modeled on Cordis spatiotemporal composability (`deepseek-harness` pattern). Runs independently via CLI or HTTP/SSE daemon, and mounts WeAI enterprise subsystems as external plugins under a strict one-way dependency (`weai -> harness`, zero `weai` imports inside `packages/harness`).

- **Architecture Decision**: [ADR-003](../../docs/adr/ADR-003-general-agent-harness-plugin-architecture.md)
- **Technical Design**: [General Agent Harness Design](../../docs/design/general-agent-harness.md)

---

## Core Architecture

1. **Cordis-in-Python Microkernel (`harness/kernel/`)**
   - `ServiceKey[T]` & `Plugin` protocol (`service.py`): typed service lookup and declarative dependency injection (`inject`, `optional`, `config_schema`, `apply(ctx, config)`).
   - `EffectScope` & `ForkScope` (`scope.py`): deterministic LIFO async `dispose()` and partial-setup cleanup (`teardown == setup`).
   - `EventBus` (`events.py`): `emit` (sync), `parallel` (concurrent async), `serial` (ordered async), `bail` (first non-`None` short-circuits), and `waterfall` (onion middleware chain).
   - Hierarchical `Context` (`context.py`): `App -> User -> Session -> Run` scope isolation, reactive `inject`, live `plugin(..., entry_id).update(...)` with rollback on failure, and `fork_user` / `fork_session` / `fork_run`.
2. **Capability Seams (`harness/seams/`)**
   - Pure `Protocol` + immutable frozen dataclass contracts for `MODEL_SERVICE`, `STORAGE_SERVICE`, `FILESYSTEM_SERVICE`, `SHELL_SERVICE`, `TOOL_SERVICE`, `PROMPT_SERVICE`, `APPROVAL_SERVICE`, `ARTIFACT_SERVICE`, `AGENT_LOOP_SERVICE`, `SUBAGENT_SERVICE`, `SKILL_SERVICE`, `MEMORY_SERVICE`, `MCP_SERVICE`, and `PLAN_SERVICE`.
3. **4-Layer Config Engine (`harness/config/`)**
   - Stdlib `tomllib`/`json` resolver stacking `base_bundle -> profile -> user_patch -> runtime_overlay` with **full-block replacement per `entry_id`** and strict Pydantic v2 validation before mount.
   - Built-in profiles: [`local_coding.toml`](harness/config/profiles/local_coding.toml), [`local_readonly.toml`](harness/config/profiles/local_readonly.toml), [`weai_enterprise.toml`](harness/config/profiles/weai_enterprise.toml) (`allow_code_plugins = false`).
4. **Built-in Plugins (`harness/plugins/` & `harness/bootstrap.py`)**
   - **Durability & Storage**: `SqliteStoragePlugin` (`aiosqlite` WAL mode, monotonic `(run_id, sequence)`, `snapshot_required` gap detection, lossless `SurfaceOp` projection, lease fencing, `outcome_unknown` quarantine) & `LocalArtifactPlugin` (SHA-256 CAS).
   - **Concrete Agent Loop & Models**: `AgentLoopPlugin` (`start`, `stream(after_sequence)`, `cancel`, `resume`, `get_status`, persist-before-publish, 9 typed hooks), `OpenAIModelPlugin`, `AnthropicModelPlugin`, `ModelRetryPlugin` (zero Ollama).
   - **Dual Request Budgets**: `BudgetCompactionPlugin` enforces **95,000-character** prep compaction (complete older turns only via `SurfaceOp`) and **100,000-character** serialized wire JSON / 380,000-byte UTF-8 / token ceiling on `model/pre-send` before HTTP send.
   - **Dual Execution Providers**: `LocalHostExecutionPlugin` (path/symlink confinement, unified-diff edit, glob/grep, Windows/POSIX async shell) and `DockerSandboxExecutionPlugin` (HTTP broker client for `/run`, `/fs/*`).
   - **Guardrails & Core Tools**: `ToolGuardLedgerPlugin` (fail-closed `tool/guard`, idempotency ledger, dynamic artifact offloading), `CoreToolsPlugin` (including SSRF-guarded `web_fetch`), `PromptAssemblerPlugin`.
   - **Agentic & Extensibility Plugins**: `PlanModePlugin`, `SubagentsPlugin` (depth cap, semaphore, stripped mutating memory tools, fg/bg wakeup, cascading cancel), `MemoryPlugin`, `HookProtocolPlugin`, `SkillsPlugin` (`SKILL.md` + SHA-256 pinning), `McpBridgePlugin` (1 `ForkScope` = 1 MCP server), and 2-tier `CreatorModePlugin` (`allow_code_plugins=False` blocks Tier 2 Python plugins on `weai_enterprise`).

---

## Installation & Quick Start

`packages/harness` uses only Python `>=3.11, <3.13` stdlib and dependencies already present in `packages/backend/pyproject.toml`.

```powershell
# Editable install into the workspace venv
uv pip install --python packages\backend\.venv\Scripts\python.exe --no-deps -e packages/harness
```

### Interactive & Headless CLI

```powershell
# Interactive ANSI REPL (slash commands: /plan, /execute, /compact, /plugins, /resume, /model, /status, /cancel)
packages\backend\.venv\Scripts\python.exe -m harness.cli.main --profile local_coding

# Headless single-shot JSON run
packages\backend\.venv\Scripts\python.exe -m harness.cli.main -p "Inspect the workspace" --json

# Inspect plugins or persisted sessions
packages\backend\.venv\Scripts\python.exe -m harness.cli.main plugins list
packages\backend\.venv\Scripts\python.exe -m harness.cli.main sessions list
```

### Local HTTP/SSE Daemon

```powershell
packages\backend\.venv\Scripts\python.exe -m harness.cli.main serve --host 127.0.0.1 --port 8765 --profile local_coding
```

Exposes Swagger UI at `/docs` and runtime routes `/v1/sessions`, `/v1/sessions/{session_id}/runs`, `/v1/runs/{run_id}`, `/v1/runs/{run_id}/events` (SSE with `?after_sequence=` / `Last-Event-ID` & `snapshot_required` recovery), `/v1/runs/{run_id}/cancel`, `/v1/runs/{run_id}/resume`, `/v1/plugins`, and `/v1/plugins/reload`.

---

## Testing & Lint

```powershell
packages\backend\.venv\Scripts\python.exe -m pytest packages\harness\tests -v
packages\backend\.venv\Scripts\python.exe -m ruff check packages\harness
```
