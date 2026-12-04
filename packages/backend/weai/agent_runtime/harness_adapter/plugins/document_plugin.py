"""Document API tools exposed to the harness."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolService

from .common import _FORBIDDEN_REVISION_ACTIONS, _wrap_weai_tool

if TYPE_CHECKING:
    from harness.kernel.context import Context


_DOCUMENT_TOOL_SPECS: tuple[tuple[str, str, dict[str, Any], bool, bool], ...] = (
    (
        'list_editable_documents',
        'List documents attached to or explicitly scoped to this conversation.',
        {'type': 'object', 'properties': {}},
        True,
        True,
    ),
    (
        'inspect_document',
        'Inspect metadata, structure, and current revision for a scoped document.',
        {
            'type': 'object',
            'properties': {'document_id': {'type': 'string'}},
            'required': ['document_id'],
        },
        True,
        True,
    ),
    (
        'read_editable_document',
        'Read a bounded text section of a document allowed in this conversation.',
        {
            'type': 'object',
            'properties': {
                'document_id': {'type': 'string'},
                'offset': {'type': 'integer', 'default': 0},
                'limit': {'type': 'integer', 'default': 20000},
            },
            'required': ['document_id'],
        },
        True,
        True,
    ),
    (
        'search_editable_document',
        'Search indexed document content and return versioned source evidence.',
        {
            'type': 'object',
            'properties': {
                'document_id': {'type': 'string'},
                'query': {'type': 'string'},
                'limit': {'type': 'integer', 'default': 8},
            },
            'required': ['document_id', 'query'],
        },
        True,
        True,
    ),
    (
        'start_document_summary_task',
        'Start a resumable hierarchical summary for a scoped document version.',
        {
            'type': 'object',
            'properties': {'document_id': {'type': 'string'}},
            'required': ['document_id'],
        },
        True,
        False,
    ),
    (
        'get_document_task',
        'Read progress and a bounded evidence page for a document task.',
        {
            'type': 'object',
            'properties': {
                'task_id': {'type': 'string'},
                'evidence_offset': {'type': 'integer', 'default': 0},
            },
            'required': ['task_id'],
        },
        True,
        True,
    ),
    (
        'propose_document_edit',
        'Create a staged edit preview; a human approver must commit via Revision Service.',
        {
            'type': 'object',
            'properties': {
                'document_id': {'type': 'string'},
                'operations': {'type': 'array', 'items': {'type': 'object'}},
            },
            'required': ['document_id', 'operations'],
        },
        False,
        False,
    ),
    (
        'export_document',
        'Export a read-only document view or download reference without mutating revisions.',
        {
            'type': 'object',
            'properties': {
                'document_id': {'type': 'string'},
                'format': {'type': 'string', 'default': 'original'},
            },
            'required': ['document_id'],
        },
        True,
        True,
    ),
)


def _load_document_tool_fn(name: str) -> Callable[..., Awaitable[Any]]:
    from ...tools import document_read, document_tasks

    if name == 'inspect_document':
        async def _inspect(document_id: str, **kwargs: Any) -> Any:
            return await document_read.read_editable_document(document_id=document_id, offset=0, limit=2000, **kwargs)

        return _inspect
    if name == 'export_document':
        async def _export(document_id: str, format: str = 'original', **kwargs: Any) -> Any:  # noqa: A002
            docs = await document_read.list_editable_documents(**kwargs)
            match = next((item for item in docs if item.get('id') == document_id), None)
            if match is None:
                return {'error': 'Document not found in conversation scope', 'document_id': document_id}
            return {
                'document_id': document_id,
                'filename': match.get('filename'),
                'revision': match.get('revision'),
                'format': format,
                'download_url': f'/api/v1/agent-runtime/documents/{document_id}/content',
            }

        return _export
    fn_map = {
        'list_editable_documents': document_read.list_editable_documents,
        'read_editable_document': document_read.read_editable_document,
        'search_editable_document': document_read.search_editable_document,
        'start_document_summary_task': document_tasks.start_document_summary_task,
        'get_document_task': document_tasks.get_document_task,
        'propose_document_edit': document_tasks.propose_document_edit,
    }
    fn = fn_map.get(name)
    if fn is None:
        raise ValueError(f'Unknown document tool: {name!r}')
    return fn


class WeAIDocumentPlugin:
    """Registers ONLY read/inspect/search/propose_edit/export document tools; never commits revisions."""

    name: str = 'weai-document-api'
    inject: Sequence[Any] = (TOOL_SERVICE,)
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    def __init__(self, handlers: Mapping[str, Callable[..., Awaitable[Any]]] | None = None) -> None:
        self._custom_handlers = dict(handlers or {})

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register read/propose/export document tools and ResourceRequestPipeline pre-step hook."""
        cfg = dict(config) if isinstance(config, Mapping) else {}
        if not cfg.get('delegate_commits_to_revision_service', True):
            raise ValueError('WeAIDocumentPlugin requires delegate_commits_to_revision_service=True')

        tool_service: ToolService = ctx.get(TOOL_SERVICE)
        custom = dict(self._custom_handlers)
        if isinstance(cfg.get('handlers'), Mapping):
            custom.update(cfg['handlers'])

        for name, desc, schema, read_only, idempotent in _DOCUMENT_TOOL_SPECS:
            if name in _FORBIDDEN_REVISION_ACTIONS:
                continue
            defn = ToolDefinition(
                name=name,
                description=desc,
                parameters_schema=schema,
                read_only=read_only,
                idempotent=idempotent,
                requires_approval=False,
            )
            handler_override = custom.get(name)
            wrapped = _wrap_weai_tool(
                (lambda fn=handler_override: fn)
                if handler_override is not None
                else (lambda tool_name=name: _load_document_tool_fn(tool_name))
            )
            dispose = tool_service.register(defn, wrapped)
            ctx.scope.effect(dispose)

        async def _resource_pipeline_pre_step(payload: Any, nxt: Callable[[Any], Awaitable[Any]]) -> Any:
            if isinstance(payload, dict):
                meta = payload.get('metadata')
                if isinstance(meta, dict) and meta.get('resource_history_files') is not None:
                    from ...execution.pipeline import ResourceRequestPipeline

                    pipeline = ResourceRequestPipeline()
                    if meta.get('resource_execution_requested'):
                        if not pipeline.consume_model_call(meta):
                            raise HTTPException(
                                status_code=429,
                                detail='Resource task execution budget is exhausted.',
                            )
            return await nxt(payload)

        ctx.events.on('agent/pre-step', _resource_pipeline_pre_step, priority=-20)
