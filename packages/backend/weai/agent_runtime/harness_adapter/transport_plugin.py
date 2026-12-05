"""Socket.IO event transport plugin forwarding persisted harness events to WeAI clients."""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from harness.kernel.service import ServiceKey
from harness.seams.types import TurnEvent

from weai.utils.json_codec import JSONCodec

from ..repository import AgentRepository

if TYPE_CHECKING:
    from harness.kernel.context import Context

log = logging.getLogger(__name__)

EventEmitter = Callable[[dict[str, Any]], Awaitable[Any]]
EmitterResolver = Callable[[dict[str, Any]], Awaitable[EventEmitter | None]]

_MAX_CLIENT_EVENT_CHARS = 32_000
_MAX_CLIENT_EVENT_BYTES = 64_000


@dataclass(frozen=True, slots=True)
class TransportConfig:
    """Configuration for WeAISocketIOTransportPlugin."""

    persist_before_publish: bool = True
    emitter: EventEmitter | None = None
    emitter_resolver: EmitterResolver | None = None
    repository: AgentRepository | None = None
    chat_id: str | None = None
    message_id: str | None = None
    user_id: str | None = None
    session_id: str | None = None
    mark_published: bool = True


async def _default_emitter_resolver(metadata: dict[str, Any]) -> EventEmitter | None:
    if not metadata.get('chat_id') or not metadata.get('message_id'):
        return None
    from weai.socket.emitter import get_event_emitter

    return await get_event_emitter(metadata, update_db=False)


def _format_forwarded_event(event: TurnEvent, run_meta: Mapping[str, Any]) -> dict[str, Any]:
    raw_payload = dict(event.payload) if isinstance(event.payload, Mapping) else {}
    data: dict[str, Any] = {
        **copy.deepcopy(raw_payload),
        'run_id': event.run_id,
        'session_id': event.session_id,
        'runtime_turn_id': event.run_id,
        'runtime_event_id': event.event_id,
        'runtime_event_sequence': event.sequence,
    }
    if run_meta.get('message_id') and 'message_id' not in data:
        data['message_id'] = run_meta['message_id']

    serialized = JSONCodec.dumps(data, ensure_ascii=False, default=str)
    if len(serialized) > _MAX_CLIENT_EVENT_CHARS or len(serialized.encode('utf-8')) > _MAX_CLIENT_EVENT_BYTES:
        data = {
            'event_type': event.kind,
            'snapshot_required': True,
            'original_chars': len(serialized),
            'original_bytes': len(serialized.encode('utf-8')),
            'runtime_turn_id': event.run_id,
            'runtime_event_id': event.event_id,
            'runtime_event_sequence': event.sequence,
        }

    return {
        'type': event.kind,
        'data': data,
        'runtime_turn_id': event.run_id,
        'runtime_event_id': event.event_id,
        'runtime_event_sequence': event.sequence,
    }


class WeAISocketIOTransport:
    """Ordered async Socket.IO forwarder subscribed to persisted harness session/event."""

    def __init__(self, config: TransportConfig) -> None:
        self.config = config
        self._run_metadata: dict[str, dict[str, Any]] = {}
        self._queue: asyncio.Queue[TurnEvent | None] | None = None
        self._worker: asyncio.Task[None] | None = None
        self._idle = asyncio.Event()
        self._idle.set()
        self._closed = False
        self.forwarded_count = 0

    def bind_run(self, run_id: str, metadata: Mapping[str, Any]) -> None:
        """Associate chat/message/user metadata with ``run_id`` for Socket.IO routing."""
        self._run_metadata[run_id] = dict(metadata)

    def unbind_run(self, run_id: str) -> None:
        """Remove run routing metadata after run completion."""
        self._run_metadata.pop(run_id, None)

    def _ensure_worker(self) -> asyncio.Queue[TurnEvent | None]:
        if self._queue is None:
            self._queue = asyncio.Queue()
        if self._worker is None or self._worker.done():
            loop = asyncio.get_running_loop()
            self._worker = loop.create_task(self._drain_loop())
        return self._queue

    def on_session_event(self, event: Any) -> None:
        """Sync EventBus listener for ``session/event``; verifies persistence before queueing."""
        if self._closed or not isinstance(event, TurnEvent):
            return
        if self.config.persist_before_publish and (event.sequence < 1 or not event.event_id):
            raise ValueError('session/event cannot be published before durable persistence')
        try:
            queue = self._ensure_worker()
        except RuntimeError:
            return
        self._idle.clear()
        queue.put_nowait(event)

    async def _drain_loop(self) -> None:
        assert self._queue is not None
        while True:
            item = await self._queue.get()
            try:
                if item is None:
                    return
                await self._forward_event(item)
            except Exception:
                log.exception('Failed to forward harness session/event to Socket.IO')
            finally:
                self._queue.task_done()
                if self._queue.empty():
                    self._idle.set()

    async def _resolve_emitter(self, run_meta: dict[str, Any]) -> EventEmitter | None:
        if self.config.emitter is not None:
            return self.config.emitter
        resolver = self.config.emitter_resolver or _default_emitter_resolver
        return await resolver(run_meta)

    async def _forward_event(self, event: TurnEvent) -> None:
        run_meta = {
            'chat_id': self.config.chat_id,
            'message_id': self.config.message_id,
            'user_id': self.config.user_id,
            'session_id': self.config.session_id or event.session_id,
            **self._run_metadata.get(event.run_id, {}),
        }
        emitter = await self._resolve_emitter(run_meta)
        if emitter is None:
            return
        forwarded = _format_forwarded_event(event, run_meta)
        await emitter(forwarded)
        self.forwarded_count += 1
        if self.config.mark_published and self.config.repository is not None:
            try:
                await self.config.repository.mark_event_published(event.event_id)
            except Exception:
                log.debug('Could not mark harness event %s published', event.event_id, exc_info=True)

    async def flush(self) -> None:
        """Wait until all queued persisted events have been forwarded."""
        if self._queue is not None:
            await self._queue.join()
            await self._idle.wait()

    async def close(self) -> None:
        """Flush queued events and stop the background forwarder worker."""
        self._closed = True
        if self._queue is not None and self._worker is not None and not self._worker.done():
            await self.flush()
            self._queue.put_nowait(None)
            await asyncio.gather(self._worker, return_exceptions=True)
        self._worker = None


WEAI_TRANSPORT_SERVICE: ServiceKey[WeAISocketIOTransport] = ServiceKey('weai.transport')


def _resolve_config(config: Any) -> TransportConfig:
    if config is None:
        return TransportConfig()
    if isinstance(config, TransportConfig):
        return config
    if isinstance(config, Mapping):
        return TransportConfig(
            persist_before_publish=bool(config.get('persist_before_publish', True)),
            emitter=config.get('emitter'),
            emitter_resolver=config.get('emitter_resolver'),
            repository=config.get('repository'),
            chat_id=config.get('chat_id'),
            message_id=config.get('message_id'),
            user_id=config.get('user_id'),
            session_id=config.get('session_id'),
            mark_published=bool(config.get('mark_published', True)),
        )
    raise TypeError(f'Unsupported WeAISocketIOTransportPlugin config: {type(config).__name__}')


def _merge_transport_config(default: TransportConfig | None, override: Any) -> TransportConfig:
    if isinstance(override, TransportConfig):
        return override
    if default is None:
        return _resolve_config(override)
    base: dict[str, Any] = {
        'persist_before_publish': default.persist_before_publish,
        'emitter': default.emitter,
        'emitter_resolver': default.emitter_resolver,
        'repository': default.repository,
        'chat_id': default.chat_id,
        'message_id': default.message_id,
        'user_id': default.user_id,
        'session_id': default.session_id,
        'mark_published': default.mark_published,
    }
    if isinstance(override, Mapping):
        base.update(override)
    elif override is not None:
        return _resolve_config(override)
    return _resolve_config(base)


class WeAISocketIOTransportPlugin:
    """Plugin subscribing to persisted harness ``session/event`` and emitting over Socket.IO."""

    name: str = 'weai-socketio-transport'
    inject: tuple[Any, ...] = ()
    optional: tuple[Any, ...] = ()
    config_schema: type[Any] | None = None

    def __init__(self, config: TransportConfig | None = None) -> None:
        self._default_config = config

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount WeAISocketIOTransport, subscribe to ``session/event``, and provide WEAI_TRANSPORT_SERVICE."""
        resolved = _merge_transport_config(self._default_config, config)
        transport = WeAISocketIOTransport(resolved)
        ctx.provide(WEAI_TRANSPORT_SERVICE, transport)
        ctx.events.on('session/event', transport.on_session_event)
        ctx.scope.effect(transport.close)
