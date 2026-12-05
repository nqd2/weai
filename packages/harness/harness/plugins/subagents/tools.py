from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from harness.plugins.subagents.config import SubagentsConfig
from harness.plugins.subagents.service import DefaultSubagentService
from harness.seams.subagents import SubagentSpec
from harness.seams.tools import ToolDefinition, ToolExecutionContext, ToolHandler


def _build_subagent_tool_specs(
    service: DefaultSubagentService,
    config: SubagentsConfig,
) -> tuple[tuple[ToolDefinition, ToolHandler], ...]:
    async def _spawn_subagent(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        background = bool(args.get('background', False))
        metadata: dict[str, Any] = {}
        if args.get('max_steps') is not None:
            metadata['max_steps'] = int(args['max_steps'])
        if args.get('max_tokens') is not None:
            metadata['max_tokens'] = int(args['max_tokens'])
        spec = SubagentSpec(
            task=str(args['task']),
            context=str(args.get('context') or ''),
            model=str(args['model']) if args.get('model') is not None else None,
            max_depth=int(args.get('max_depth', config.max_depth)),
            timeout_s=float(args.get('timeout_s', config.default_timeout_s)),
            background=background,
            metadata=metadata,
        )
        depth = service.current_depth_for_run(ctx.run_id)
        handle = await service.spawn(
            spec,
            parent_run_id=ctx.run_id,
            parent_session_id=ctx.session_id,
            owner_id=ctx.principal.user_id,
            current_depth=depth,
        )
        if background:
            return json.dumps(
                {
                    'subagent_run_id': handle.subagent_run_id,
                    'parent_run_id': handle.parent_run_id,
                    'session_id': handle.session_id,
                    'depth': handle.depth,
                    'status': handle.status,
                    'background': True,
                },
                ensure_ascii=False,
            )
        result = await service.await_result(handle.subagent_run_id, owner_id=ctx.principal.user_id)
        return json.dumps(
            {
                'subagent_run_id': result.subagent_run_id,
                'session_id': handle.session_id,
                'depth': handle.depth,
                'status': result.status,
                'output_text': result.output_text,
                'error': result.error,
                'background': False,
            },
            ensure_ascii=False,
        )

    async def _message_subagent(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        result = await service.send_message(
            str(args['subagent_run_id']),
            owner_id=ctx.principal.user_id,
            message=str(args['message']),
        )
        return json.dumps(
            {
                'subagent_run_id': result.subagent_run_id,
                'status': result.status,
                'output_text': result.output_text,
                'error': result.error,
            },
            ensure_ascii=False,
        )

    async def _list_subagents(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        items = service.list_subagents(
            owner_id=ctx.principal.user_id,
            parent_run_id=str(args['parent_run_id']) if args.get('parent_run_id') else None,
            session_id=str(args['session_id']) if args.get('session_id') else None,
        )
        return json.dumps(list(items), ensure_ascii=False)

    async def _kill_subagent(args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        sub_id = str(args['subagent_run_id'])
        cancelled = await service.cancel(sub_id, owner_id=ctx.principal.user_id)
        return json.dumps({'subagent_run_id': sub_id, 'cancelled': cancelled}, ensure_ascii=False)

    return (
        (
            ToolDefinition(
                name='spawn_subagent',
                description='Spawn an isolated child subagent with bounded depth, budget, and stripped memory writes.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'task': {'type': 'string'},
                        'context': {'type': 'string'},
                        'model': {'type': 'string'},
                        'max_depth': {'type': 'integer', 'minimum': 0},
                        'timeout_s': {'type': 'number', 'exclusiveMinimum': 0},
                        'background': {'type': 'boolean'},
                        'max_steps': {'type': 'integer', 'minimum': 1},
                        'max_tokens': {'type': 'integer', 'minimum': 100},
                    },
                    'required': ['task'],
                },
                read_only=False,
                idempotent=False,
            ),
            _spawn_subagent,
        ),
        (
            ToolDefinition(
                name='message_subagent',
                description='Send a follow-up message to an existing subagent session.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'subagent_run_id': {'type': 'string'},
                        'message': {'type': 'string'},
                    },
                    'required': ['subagent_run_id', 'message'],
                },
                read_only=False,
                idempotent=False,
            ),
            _message_subagent,
        ),
        (
            ToolDefinition(
                name='list_subagents',
                description='List active and completed child subagents owned by the current principal.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'parent_run_id': {'type': 'string'},
                        'session_id': {'type': 'string'},
                    },
                },
                read_only=True,
                idempotent=True,
            ),
            _list_subagents,
        ),
        (
            ToolDefinition(
                name='kill_subagent',
                description='Cancel a running child subagent and dispose its isolated session.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'subagent_run_id': {'type': 'string'}},
                    'required': ['subagent_run_id'],
                },
                read_only=False,
                idempotent=True,
            ),
            _kill_subagent,
        ),
    )
