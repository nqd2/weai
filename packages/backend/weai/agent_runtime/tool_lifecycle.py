"""Tool ledger, approval tracking, and output budget helpers for AgentRuntime."""

from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import HTTPException

from .payload_utils import _json_safe
from .request_budget import RequestBudgetManager

log = logging.getLogger(__name__)

_SAFE_BUILTINS = {
    'calculate_timestamp',
    'display_file',
    'get_current_timestamp',
    'get_document_task',
    'grep_chat_files',
    'grep_knowledge_files',
    'grep_skill_files',
    'inspect_document',
    'list_chat_files',
    'list_editable_documents',
    'list_knowledge',
    'list_knowledge_bases',
    'list_memory_paths',
    'list_memories',
    'list_workspace_files',
    'outline_brain_list',
    'outline_brain_read',
    'outline_brain_search',
    'query_chat_files',
    'query_knowledge_bases',
    'query_knowledge_files',
    'read_agent_artifact',
    'read_document_range',
    'read_document_skill',
    'read_editable_document',
    'read_memory_path',
    'read_skill_file',
    'read_spreadsheet_range',
    'read_workspace_file',
    'render_a2ui',
    'search_chats',
    'search_document',
    'search_editable_document',
    'search_knowledge_bases',
    'search_knowledge_files',
    'search_memories',
    'search_tools',
    'search_workspace_files',
    'view_chat',
    'view_file',
    'view_knowledge_file',
    'view_skill',
}


def _configured_tool_output_limit() -> int:
    raw = os.getenv('AGENT_TOOL_OUTPUT_MAX_TOKENS', '10000')
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError('AGENT_TOOL_OUTPUT_MAX_TOKENS must be a positive integer') from error
    if value < 1:
        raise ValueError('AGENT_TOOL_OUTPUT_MAX_TOKENS must be a positive integer')
    return value


def _is_retry_safe_builtin(name: str, tool: dict) -> bool:
    if tool.get('type') != 'builtin' or tool.get('direct'):
        return False
    return name in _SAFE_BUILTINS


class ToolLifecycleMixin:
    """Tool invocation ledger, approval recording, and output budget methods."""

    async def begin_tool_call(
        self,
        turn_id: str,
        *,
        call_id: str,
        tool_name: str,
        arguments: dict,
        tool: dict,
        run_attempt: int,
    ) -> tuple[Any, bool]:
        retry_safe = _is_retry_safe_builtin(tool_name, tool)
        invocation, acquired = await self.repository.begin_tool_call(
            turn_id,
            call_id=call_id,
            tool_name=tool_name,
            arguments=_json_safe(arguments),
            retry_safe=retry_safe,
            run_attempt=run_attempt,
            idempotency_key=f'{turn_id}:{call_id}',
        )
        if not acquired:
            if invocation.status == 'succeeded':
                return invocation, False
            raise HTTPException(
                status_code=409,
                detail=(
                    'Tool invocation is already running or its external outcome is unknown; '
                    'it was not executed a second time.'
                ),
            )
        return invocation, True

    async def record_tool_approval(
        self,
        turn_id: str,
        *,
        owner_id: str,
        call_id: str,
        tool_name: str,
        arguments: dict,
        decision: str,
        approved_by: str,
        tool: dict | None = None,
        execution_attempt: int | None = None,
    ) -> Any:
        return await self.repository.record_tool_approval(
            turn_id,
            owner_id=owner_id,
            call_id=call_id,
            tool_name=tool_name,
            arguments=_json_safe(arguments),
            decision=decision,
            approved_by=approved_by,
            retry_safe=_is_retry_safe_builtin(tool_name, tool or {}),
            idempotency_key=f'{turn_id}:{call_id}',
            execution_attempt=execution_attempt,
        )

    async def complete_tool_call(
        self,
        turn_id: str,
        call_id: str,
        result: Any,
        *,
        owner_id: str,
        attempt: int,
    ) -> Any:
        turn = await self.repository.get_turn(turn_id)
        if turn is None:
            raise HTTPException(status_code=404, detail='Agent turn not found.')
        invocation = await self.repository.get_tool_call(turn_id, call_id)
        if invocation is None:
            raise HTTPException(status_code=404, detail='Tool invocation not found.')
        if invocation.attempt_count != attempt or invocation.status != 'running':
            raise HTTPException(status_code=409, detail='Tool invocation attempt is stale or not running.')
        output_limits = await self._remaining_tool_output_budget(turn_id)
        try:
            bounded = await self.output_manager.process(
                _json_safe(result),
                model=turn.model_id or '',
                artifacts=self.artifact_store,
                owner_id=owner_id,
                session_id=turn.session_id,
                turn_id=turn.id,
                **output_limits,
            )
        except BaseException as error:
            if invocation and invocation.retry_safe:
                await self.repository.release_tool_call_for_retry(
                    turn_id,
                    call_id,
                    {'code': 'tool_output_persistence_failed', 'message': type(error).__name__},
                    attempt=attempt,
                )
            elif invocation:
                await self.repository.fail_tool_call(
                    turn_id,
                    call_id,
                    {'code': 'tool_output_persistence_failed', 'message': type(error).__name__},
                    attempt=attempt,
                    uncertain=True,
                )
            raise
        await self.repository.complete_tool_call(
            turn_id,
            call_id,
            _json_safe(bounded.value),
            attempt=attempt,
            result_artifact_id=bounded.artifact_id,
        )
        return bounded.value

    async def _remaining_tool_output_budget(self, turn_id: str) -> dict[str, int]:
        checkpoint = await self.repository.latest_checkpoint(turn_id, kind='context')
        if checkpoint is None or not isinstance(checkpoint.data, dict):
            return {}
        metrics = checkpoint.data.get('metrics')
        if not isinstance(metrics, dict):
            return {}

        limits = RequestBudgetManager().limits
        output_limits: dict[str, int] = {}
        try:
            context_window = int(metrics['context_window_tokens'])
            input_tokens = int(metrics['estimated_input_tokens'])
            reserved_output = int(metrics['reserved_output_tokens'])
        except (KeyError, TypeError, ValueError):
            pass
        else:
            remaining_tokens = max(0, context_window - input_tokens - reserved_output)
            # The next request also adds the assistant's tool call and result envelopes.
            remaining_tokens = max(16, remaining_tokens - min(512, remaining_tokens // 4))
            output_limits['max_tokens'] = min(self.output_manager.max_tokens, remaining_tokens)

        try:
            request_chars = int(metrics['serialized_chars'])
        except (KeyError, TypeError, ValueError):
            pass
        else:
            # Leave room for the tool-result envelope, IDs, and truncation metadata.
            remaining_chars = max(256, limits.preparation_limit_chars - request_chars - 512)
            output_limits['max_chars'] = min(self.output_manager.max_chars, remaining_chars)
        return output_limits

    async def fail_tool_call(
        self,
        turn_id: str,
        call_id: str,
        error: dict,
        *,
        uncertain: bool,
        attempt: int,
    ) -> Any:
        return await self.repository.fail_tool_call(
            turn_id,
            call_id,
            _json_safe(error),
            attempt=attempt,
            uncertain=uncertain,
        )

    async def recover_expired_turns(self) -> int:
        recovered = await self.repository.recover_expired_turns()
        if recovered:
            log.warning('Recovered expired agent turns: count=%d', recovered)
        return recovered
