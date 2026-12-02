"""Persistent owner-scoped memory plugin backed by StorageService."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from harness.seams.memory import MEMORY_SERVICE, MemoryQuery, MemoryService
from harness.seams.prompt import PROMPT_SERVICE, PromptSection, PromptService
from harness.seams.storage import STORAGE_SERVICE, StorageService
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext, ToolService
from harness.seams.types import ChatMessage, MemoryEntry

if TYPE_CHECKING:
    from harness.kernel.context import Context


class MemoryConfig(BaseModel):
    """Strict configuration schema for MemoryPlugin."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    default_namespace: str = Field(default='default', min_length=1)
    max_prompt_entries: int = Field(default=8, ge=1, le=50)
    max_prompt_chars: int = Field(default=2000, ge=128, le=16_000)
    inject_into_prompt: bool = True
    prompt_priority: int = 40
    pre_step_priority: int = -120
    prompt_section_id: str = 'memory_summary'

    @model_validator(mode='before')
    @classmethod
    def _coerce_none(cls, data: Any) -> Any:
        return {} if data is None else data


def _resolve_config(config: Any) -> MemoryConfig:
    if config is None:
        return MemoryConfig()
    if isinstance(config, MemoryConfig):
        return config
    if isinstance(config, Mapping):
        return MemoryConfig.model_validate(dict(config))
    raise TypeError(f'Unsupported MemoryPlugin config: {type(config).__name__}')


def _deterministic_memory_id(owner_id: str, namespace: str, key: str) -> str:
    digest = hashlib.sha256(f'{owner_id}\0{namespace}\0{key}'.encode()).hexdigest()[:24]
    return f'mem_{digest}'


def _serialize_entry(entry: MemoryEntry) -> dict[str, Any]:
    return {
        'memory_id': entry.memory_id,
        'owner_id': entry.owner_id,
        'namespace': entry.namespace,
        'key': entry.key,
        'content': entry.content,
        'tags': list(entry.tags),
        'metadata': dict(entry.metadata),
        'created_at': entry.created_at.isoformat(),
        'updated_at': entry.updated_at.isoformat(),
    }


def _extract_latest_user_hint(messages: Sequence[Any]) -> str | None:
    for msg in reversed(messages):
        if not isinstance(msg, ChatMessage):
            continue
        if msg.role != 'user' or msg.metadata.get('compaction_summary'):
            continue
        if isinstance(msg.content, str):
            text = msg.content.strip()
            if text:
                return text[:200]
    return None


def _format_bounded_summary(entries: Sequence[MemoryEntry], max_chars: int) -> str:
    if not entries:
        return ''
    lines: list[str] = []
    used = 0
    for entry in entries:
        tag_part = f" [{', '.join(entry.tags)}]" if entry.tags else ''
        snippet = entry.content.strip().replace('\n', ' ')
        if len(snippet) > 240:
            snippet = f'{snippet[:237]}...'
        line = f'- ({entry.namespace}) {entry.key}{tag_part}: {snippet}'
        needed = len(line) + (1 if lines else 0)
        if used + needed > max_chars:
            if not lines:
                lines.append(line[:max_chars])
            break
        lines.append(line)
        used += needed
    return '\n'.join(lines)


class DefaultMemoryService:
    """Owner-isolated persistent MemoryService backed by StorageService."""

    def __init__(self, ctx: Context, storage: StorageService, config: MemoryConfig) -> None:
        self._ctx = ctx
        self._storage = storage
        self._config = config

    async def remember(
        self,
        owner_id: str,
        *,
        namespace: str,
        key: str,
        content: str,
        tags: Sequence[str] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> MemoryEntry:
        """Persist or update a memory entry for ``owner_id``."""
        if not owner_id:
            raise ValueError('owner_id is required')
        ns = namespace.strip() or self._config.default_namespace
        clean_key = key.strip()
        if not clean_key:
            raise ValueError('Memory key must be non-empty')
        memory_id = _deterministic_memory_id(owner_id, ns, clean_key)
        entry = MemoryEntry(
            memory_id=memory_id,
            owner_id=owner_id,
            namespace=ns,
            key=clean_key,
            content=content,
            tags=tuple(str(t) for t in tags),
            metadata=dict(metadata) if metadata else {},
        )
        return await self._storage.save_memory(entry)

    async def recall(self, query: MemoryQuery) -> tuple[MemoryEntry, ...]:
        """Recall matching memory entries strictly within ``query.owner_id``."""
        if not query.owner_id:
            raise ValueError('MemoryQuery.owner_id is required')
        return await self._storage.search_memory(
            query.owner_id,
            namespace=query.namespace,
            query=query.query,
            tags=query.tags,
            limit=query.limit,
        )

    async def forget(self, memory_id: str, *, owner_id: str) -> bool:
        """Delete a memory entry owned by ``owner_id``."""
        if not owner_id:
            raise ValueError('owner_id is required')
        if not memory_id:
            raise ValueError('memory_id is required')
        return await self._storage.delete_memory(memory_id, owner_id=owner_id)

    async def on_pre_step(self, payload: Any, nxt: Callable[[Any], Any]) -> Any:
        """Inject bounded owner-scoped memory summary into PromptService before assembly."""
        if not isinstance(payload, dict) or not self._config.inject_into_prompt:
            return await nxt(payload)
        prompt: PromptService | None = self._ctx.try_get(PROMPT_SERVICE)
        if prompt is None:
            return await nxt(payload)

        owner_id = str(payload.get('owner_id') or '')
        if not owner_id:
            prompt.remove_section(self._config.prompt_section_id)
            return await nxt(payload)

        hint = _extract_latest_user_hint(payload.get('messages') or ())
        entries: tuple[MemoryEntry, ...] = ()
        if hint:
            entries = await self.recall(
                MemoryQuery(
                    owner_id=owner_id,
                    query=hint,
                    limit=self._config.max_prompt_entries,
                )
            )
        if not entries:
            entries = await self.recall(
                MemoryQuery(
                    owner_id=owner_id,
                    limit=self._config.max_prompt_entries,
                )
            )

        summary = _format_bounded_summary(entries, self._config.max_prompt_chars)
        if summary:
            prompt.register_section(
                PromptSection(
                    section_id=self._config.prompt_section_id,
                    title='Relevant Memory',
                    content=summary,
                    priority=self._config.prompt_priority,
                    required=False,
                )
            )
        else:
            prompt.remove_section(self._config.prompt_section_id)
        return await nxt(payload)


def _coerce_tags(raw_tags: Any) -> tuple[str, ...]:
    if isinstance(raw_tags, Sequence) and not isinstance(raw_tags, (str, bytes)):
        return tuple(str(t) for t in raw_tags)
    return ()


def _build_memory_tool_specs(
    service: DefaultMemoryService,
    config: MemoryConfig,
) -> tuple[tuple[ToolDefinition, Callable[[Mapping[str, Any], ToolExecutionContext], Any]], ...]:
    async def _remember(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        namespace = str(args.get('namespace') or config.default_namespace)
        key = str(args['key'])
        content = str(args['content'])
        tags = _coerce_tags(args.get('tags'))
        entry = await service.remember(
            ctx.principal.user_id,
            namespace=namespace,
            key=key,
            content=content,
            tags=tags,
        )
        return json.dumps(_serialize_entry(entry), ensure_ascii=False)

    async def _search_memory(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        namespace = str(args['namespace']) if args.get('namespace') is not None else None
        query = str(args['query']) if args.get('query') is not None else None
        tags = _coerce_tags(args.get('tags'))
        limit = int(args.get('limit', 10))
        entries = await service.recall(
            MemoryQuery(
                owner_id=ctx.principal.user_id,
                namespace=namespace,
                query=query,
                tags=tags,
                limit=limit,
            )
        )
        return json.dumps([_serialize_entry(e) for e in entries], ensure_ascii=False)

    async def _forget(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        raw_id = args.get('memory_id')
        if raw_id:
            memory_id = str(raw_id)
        elif args.get('key'):
            ns = str(args.get('namespace') or config.default_namespace)
            memory_id = _deterministic_memory_id(ctx.principal.user_id, ns, str(args['key']))
        else:
            raise ValueError('Either memory_id or key must be provided to forget')
        deleted = await service.forget(memory_id, owner_id=ctx.principal.user_id)
        return json.dumps({'memory_id': memory_id, 'deleted': deleted}, ensure_ascii=False)

    return (
        (
            ToolDefinition(
                name='remember',
                description='Persist an owner-scoped memory entry for future runs.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'namespace': {'type': 'string'},
                        'key': {'type': 'string'},
                        'content': {'type': 'string'},
                        'tags': {'type': 'array', 'items': {'type': 'string'}},
                    },
                    'required': ['key', 'content'],
                },
                read_only=False,
                idempotent=True,
            ),
            _remember,
        ),
        (
            ToolDefinition(
                name='search_memory',
                description='Search owner-scoped persistent memory entries.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'namespace': {'type': 'string'},
                        'query': {'type': 'string'},
                        'tags': {'type': 'array', 'items': {'type': 'string'}},
                        'limit': {'type': 'integer', 'minimum': 1},
                    },
                },
                read_only=True,
                idempotent=True,
            ),
            _search_memory,
        ),
        (
            ToolDefinition(
                name='forget',
                description='Delete an owner-scoped persistent memory entry by memory_id or key.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'memory_id': {'type': 'string'},
                        'namespace': {'type': 'string'},
                        'key': {'type': 'string'},
                    },
                },
                read_only=False,
                idempotent=True,
            ),
            _forget,
        ),
    )


class MemoryPlugin:
    """Plugin providing MEMORY_SERVICE, memory tools, and bounded prompt injection."""

    name: str = 'memory'
    inject: Sequence[Any] = (STORAGE_SERVICE,)
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = MemoryConfig

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount DefaultMemoryService, hook agent/pre-step, and register memory tools."""
        resolved = _resolve_config(config)
        storage = ctx.get(STORAGE_SERVICE)
        service = DefaultMemoryService(ctx, storage, resolved)
        ctx.provide(MEMORY_SERVICE, service)
        ctx.events.on('agent/pre-step', service.on_pre_step, priority=resolved.pre_step_priority)

        def _mount_tools(tool_ctx: Context) -> None:
            tools: ToolService = tool_ctx.get(TOOL_SERVICE)
            for definition, handler in _build_memory_tool_specs(service, resolved):
                tool_ctx.scope.effect(tools.register(definition, handler))

        ctx.inject((TOOL_SERVICE,), _mount_tools, name='memory-tools')


assert isinstance(DefaultMemoryService(None, None, MemoryConfig()), MemoryService)  # type: ignore[arg-type]
