"""Stream tracking, heartbeats, cancellation, and durable event emission for AgentRuntime."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable
from typing import Any

from starlette.responses import StreamingResponse

from weai.utils.json_codec import JSONCodec

from .payload_utils import _error_payload, _json_safe


def _should_persist_client_event(event_data: Any) -> bool:
    # Every client event produced by a run needs a durable sequence before it
    # can reach the transport. An allowlist leaves status/source/citation events
    # outside replay and lets a stale executor emit them after recovery.
    return isinstance(event_data, dict)


class StreamTrackerMixin:
    """Streaming lifecycle, lease heartbeat, cancellation, and event wrapping."""

    def wrap_event_emitter(
        self,
        turn_id: str,
        emitter: Callable[[dict], Awaitable[Any]] | None,
        *,
        run_attempt: int,
        message_id: str | None = None,
    ) -> Callable[[dict], Awaitable[Any]] | None:
        if emitter is None:
            return None
        if (getattr(emitter, '_agent_runtime_turn_id', None) == turn_id
                and getattr(emitter, '_agent_runtime_turn_attempt', None) == run_attempt):
            return emitter
        if getattr(emitter, '_agent_runtime_turn_id', None) == turn_id:
            emitter = getattr(emitter, '_agent_runtime_original_emitter', emitter)

        async def durable_emitter(event_data: dict) -> Any:
            if not _should_persist_client_event(event_data):
                forwarded = copy.deepcopy(event_data)
                if isinstance(forwarded, dict):
                    forwarded['runtime_turn_id'] = turn_id
                    data = forwarded.get('data')
                    if isinstance(data, dict):
                        data['runtime_turn_id'] = turn_id
                return await emitter(forwarded)

            event_type = str(event_data.get('type') or 'unknown')[:80]
            sanitized = _json_safe(event_data)
            serialized = JSONCodec.dumps(sanitized, ensure_ascii=False)
            payload = {
                'message_id': message_id,
                'event': sanitized,
            }
            serialized_payload = JSONCodec.dumps(payload, ensure_ascii=False)
            if len(serialized_payload) > 32_000 or len(serialized_payload.encode('utf-8')) > 64_000:
                payload = {
                    'message_id': message_id,
                    'event_type': event_type,
                    'snapshot_required': True,
                    'original_chars': len(serialized),
                    'original_bytes': len(serialized.encode('utf-8')),
                }

            record = await self.repository.append_event(
                turn_id, f'client.{event_type}', payload, run_attempt=run_attempt if run_attempt is not None else 0
            )
            forwarded = copy.deepcopy(event_data)
            if isinstance(forwarded, dict):
                forwarded['runtime_turn_id'] = turn_id
                forwarded['runtime_event_id'] = record.id
                forwarded['runtime_event_sequence'] = record.sequence
                data = forwarded.get('data')
                if isinstance(data, dict):
                    data['runtime_turn_id'] = turn_id
                    data['runtime_event_id'] = record.id
                    data['runtime_event_sequence'] = record.sequence
            result = await emitter(forwarded)
            await self.repository.mark_event_published(record.id)
            return result

        durable_emitter._agent_runtime_turn_id = turn_id
        durable_emitter._agent_runtime_turn_attempt = run_attempt
        durable_emitter._agent_runtime_original_emitter = emitter
        return durable_emitter

    async def _heartbeat(self, turn_id: str, run_attempt: int, stop: asyncio.Event) -> None:
        interval = max(5, self.lease_seconds // 3)
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                return
            except TimeoutError:
                alive = await self.repository.heartbeat_turn(
                    turn_id, self.worker_id, run_attempt=run_attempt, lease_seconds=self.lease_seconds
                )
                if not alive:
                    return

    async def _run_handler_until_cancelled(self, handler: Callable[[], Awaitable[Any]], turn_id: str) -> Any:
        task = asyncio.create_task(handler())
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=0.5)
                if done:
                    return task.result()
                if await self.repository.is_cancel_requested(turn_id):
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    raise asyncio.CancelledError
        finally:
            if not task.done():
                task.cancel()

    async def _track_stream(
        self,
        response: StreamingResponse,
        turn_id: str,
        run_attempt: int,
        owner_id: str,
        session_id: str,
        heartbeat_stop: asyncio.Event,
        heartbeat_task: asyncio.Task,
        metadata: dict,
    ) -> StreamingResponse:
        iterator = response.body_iterator

        async def tracked():
            completed = False
            try:
                while True:
                    try:
                        chunk = await self._next_stream_chunk_or_cancel(iterator, turn_id)
                    except StopAsyncIteration:
                        break
                    yield chunk
                completed = True
            except asyncio.CancelledError:
                unknown = await self.repository.interrupt_running_tool_calls(turn_id, run_attempt=run_attempt)
                cancel_requested = await self.repository.is_cancel_requested(turn_id)
                final_status = 'paused' if unknown else 'cancelled' if cancel_requested else 'interrupted'
                await self.repository.set_turn_status(
                    turn_id,
                    final_status,
                    event_type='turn.recovery_required' if unknown else 'turn.cancelled' if cancel_requested else 'turn.interrupted',
                    payload={'turn_id': turn_id, 'reason': 'stream_cancelled'},
                    run_attempt=run_attempt,
                )
                await self._update_task_status(session_id, owner_id, turn_id, final_status, run_attempt=run_attempt)
                raise
            except BaseException as error:
                await self._fail_turn(turn_id, _error_payload(error), run_attempt=run_attempt)
                current = await self.repository.get_turn(turn_id)
                await self._update_task_status(session_id, owner_id, turn_id, current.status if current else 'failed', run_attempt=run_attempt)
                raise
            else:
                if completed:
                    if metadata.get('agent_error'):
                        await self._fail_turn(turn_id, metadata['agent_error'], run_attempt=run_attempt)
                        current = await self.repository.get_turn(turn_id)
                        await self._update_task_status(
                            session_id, owner_id, turn_id, current.status if current else 'failed',
                            run_attempt=run_attempt,
                        )
                    elif metadata.get('agent_waiting_user_input'):
                        waiting_input = metadata['agent_waiting_user_input']
                        await self.repository.set_turn_status(
                            turn_id,
                            'waiting_user_input',
                            event_type='turn.waiting_user_input',
                            payload={'turn_id': turn_id, 'call_id': waiting_input['call_id']},
                            run_attempt=run_attempt,
                        )
                        await self._update_task_status(
                            session_id, owner_id, turn_id, 'waiting_user_input', run_attempt=run_attempt
                        )
                    elif metadata.get('resource_pending_wait'):
                        await self.repository.set_turn_status(
                            turn_id,
                            'paused',
                            event_type='turn.paused',
                            payload={'turn_id': turn_id, 'resource_pending_wait': metadata['resource_pending_wait']},
                            run_attempt=run_attempt,
                        )
                        await self._update_task_status(
                            session_id, owner_id, turn_id, 'paused', run_attempt=run_attempt
                        )
                    elif metadata.get('agent_waiting_approval') or await self.repository.has_unresolved_tool_calls(turn_id):
                        await self.repository.set_turn_status(
                            turn_id,
                            'waiting_approval',
                            event_type='turn.waiting_approval',
                            payload={'turn_id': turn_id},
                            run_attempt=run_attempt,
                        )
                        await self._update_task_status(session_id, owner_id, turn_id, 'waiting_approval', run_attempt=run_attempt)
                    else:
                        await self.repository.complete_turn(turn_id, run_attempt=run_attempt)
                        await self._update_task_status(session_id, owner_id, turn_id, 'completed', run_attempt=run_attempt)
            finally:
                heartbeat_stop.set()
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass

        response.body_iterator = tracked()
        return response

    async def _next_stream_chunk_or_cancel(self, iterator, turn_id: str) -> Any:
        next_chunk = asyncio.create_task(iterator.__anext__())
        try:
            while True:
                done, _ = await asyncio.wait({next_chunk}, timeout=0.5)
                if done:
                    return next_chunk.result()
                if await self.repository.is_cancel_requested(turn_id):
                    next_chunk.cancel()
                    try:
                        await next_chunk
                    except (asyncio.CancelledError, StopAsyncIteration):
                        pass
                    raise asyncio.CancelledError
        finally:
            if not next_chunk.done():
                next_chunk.cancel()
