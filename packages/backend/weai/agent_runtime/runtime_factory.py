"""Engine selection and runtime singleton factory helpers."""

from __future__ import annotations

from importlib import import_module
from typing import Any

from fastapi import HTTPException

from .artifacts import AgentArtifactStore
from .contracts import (
    CURRENT_ENGINE_TYPE,
    CURRENT_ENGINE_VERSION,
    HARNESS_ENGINE_TYPE,
    ConversationEngineBinding,
)
from .contracts import (
    resolve_engine_binding as _resolve_engine_binding,
)
from .repository import AgentRepository

_configured_runtime: Any | None = None
_configured_v2_runtime: Any | None = None


def resolve_engine_binding(
    *,
    session: Any | None = None,
    existing_binding: ConversationEngineBinding | None = None,
    engine_type: str | None = None,
    engine_version: str | None = None,
    strict_existing: bool = False,
) -> ConversationEngineBinding:
    """Resolve immutable engine binding; existing conversations stay on their pinned engine."""
    return _resolve_engine_binding(
        session=session,
        existing_binding=existing_binding,
        engine_type=engine_type,
        engine_version=engine_version,
        strict_existing=strict_existing,
    )


def configured_engine(
    runtime_cls: type[Any],
    *,
    engine_type: str | None = None,
    engine_version: str | None = None,
    session: Any | None = None,
    repository: AgentRepository | None = None,
    **kwargs: Any,
) -> Any:
    """Return the runtime instance bound to ``session`` or selected for a new conversation."""
    binding = resolve_engine_binding(
        session=session,
        engine_type=engine_type,
        engine_version=engine_version,
        strict_existing=engine_type is not None or engine_version is not None,
    )
    if binding == ConversationEngineBinding(CURRENT_ENGINE_TYPE, CURRENT_ENGINE_VERSION):
        if repository is None and not kwargs:
            return runtime_cls.configured()
        if repository is None:
            from weai.internal.db import AsyncSessionLocal

            repository = AgentRepository(AsyncSessionLocal)
        return runtime_cls(repository, engine_binding=binding, **kwargs)
    if binding.engine_type == HARNESS_ENGINE_TYPE:
        engine_cls = import_module('.harness_adapter.engine', __package__).WeAIHarnessEngine
        return engine_cls(repository=repository, engine_version=binding.engine_version, **kwargs)
    raise HTTPException(
        status_code=409,
        detail={
            'code': 'runtime_binding_mismatch',
            'message': f'Unsupported execution engine {binding.engine_type}:{binding.engine_version}.',
        },
    )


def configured(runtime_cls: type[Any]) -> Any:
    global _configured_runtime
    if _configured_runtime is not None:
        return _configured_runtime
    from weai.internal.db import AsyncSessionLocal

    repository = AgentRepository(AsyncSessionLocal)
    _configured_runtime = runtime_cls(repository, artifact_store=AgentArtifactStore.configured())
    return _configured_runtime


def v2_configured() -> Any:
    global _configured_v2_runtime
    if _configured_v2_runtime is not None:
        return _configured_v2_runtime
    from weai.internal.db import AsyncSessionLocal
    from weai.persistence.v2.runtime import V2AgentRepository, V2AgentRuntime

    v2_repo = V2AgentRepository(AsyncSessionLocal)
    _configured_v2_runtime = V2AgentRuntime(v2_repo)
    return _configured_v2_runtime
