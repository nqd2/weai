"""Tests for BudgetCompactionPlugin 95k/100k/380kB/token guards and SurfaceOp compaction."""

from __future__ import annotations

import json

import pytest

from harness.kernel import Context
from harness.plugins.budget_compaction import (
    HARD_MAX_PREP_CHARS,
    HARD_MAX_WIRE_BYTES,
    HARD_MAX_WIRE_CHARS,
    BudgetCompactionConfig,
    BudgetCompactionPlugin,
    RequestBudgetExceeded,
)
from harness.plugins.models import ModelProviderError, OpenAIModelConfig, OpenAIModelService
from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
from harness.seams.model import MODEL_SERVICE, ModelRequest
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.types import ChatMessage, ConversationEngineBinding, RunBinding, ToolCallBlock, ToolResultBlock


def test_budget_config_clamps_to_hard_ceilings() -> None:
    cfg = BudgetCompactionConfig(max_prep_chars=250_000, max_wire_chars=500_000, max_wire_bytes=999_999)
    assert cfg.max_prep_chars == HARD_MAX_PREP_CHARS
    assert cfg.max_wire_chars == HARD_MAX_WIRE_CHARS
    assert cfg.max_wire_bytes == HARD_MAX_WIRE_BYTES


async def test_pre_step_proactive_compaction_persists_surface_op_and_preserves_active_turn(
    app_ctx: Context,
) -> None:
    await app_ctx.plugin(SqliteStoragePlugin(), {'db_path': ':memory:'})
    model_svc = OpenAIModelService(OpenAIModelConfig(api_key='sk-test'))
    app_ctx.provide(MODEL_SERVICE, model_svc)
    await app_ctx.plugin(
        BudgetCompactionPlugin(),
        {'max_prep_chars': 2_000, 'max_wire_chars': 2_500, 'proactive_ratio': 0.75},
    )

    storage = app_ctx.get(STORAGE_SERVICE)
    binding = ConversationEngineBinding(engine_type='harness', engine_version='v1')
    await storage.create_or_get_session('s1', owner_id='u1', binding=binding)
    run_binding = RunBinding(
        engine_type='harness',
        engine_version='v1',
        engine_run_id='er1',
        engine_thread_id='s1',
        tool_contract_version='t1',
        skill_snapshot_version='k1',
    )
    await storage.create_or_get_run(
        'r1', session_id='s1', owner_id='u1', binding=run_binding, idempotency_key='idem-1', request_hash='h1'
    )
    ev1 = await storage.append_event('r1', session_id='s1', kind='user/turn', payload={'text': 'old 1'})
    ev2 = await storage.append_event('r1', session_id='s1', kind='assistant/turn', payload={'text': 'ans 1'})
    ev3 = await storage.append_event('r1', session_id='s1', kind='user/turn', payload={'text': 'active'})

    messages = [
        ChatMessage(role='system', content='REQUIRED_SYSTEM_PROMPT', metadata={'required': True}),
        ChatMessage(role='user', content='A' * 700, metadata={'event_seq': ev1.sequence}),
        ChatMessage(
            role='assistant',
            content=(ToolCallBlock(call_id='c1', name='read', arguments={'x': 'B' * 500}),),
            metadata={'event_seq': ev2.sequence},
        ),
        ChatMessage(
            role='tool',
            content=(ToolResultBlock(call_id='c1', name='read', content='C' * 500),),
            metadata={'event_seq': ev2.sequence},
        ),
        ChatMessage(role='user', content='ACTIVE_USER_QUESTION', metadata={'event_seq': ev3.sequence}),
    ]

    order: list[str] = []

    async def early_prompt_hook(payload: dict, next_fn):
        order.append('prompt_assembler')
        return await next_fn(payload)

    app_ctx.events.on('agent/pre-step', early_prompt_hook, priority=-100)

    payload = {
        'run_id': 'r1',
        'session_id': 's1',
        'owner_id': 'u1',
        'step': 1,
        'model': 'gpt-4o-mini',
        'messages': messages,
        'tools': [],
        'budget_chars': 2_000,
        'max_wire_bytes': 380_000,
        'metadata': {},
    }

    async def terminal(prepared: dict) -> list[ChatMessage]:
        order.append('terminal')
        return list(prepared['messages'])

    result_msgs = await app_ctx.events.waterfall('agent/pre-step', payload, terminal)
    assert order == ['prompt_assembler', 'terminal']
    assert result_msgs[0].content == 'REQUIRED_SYSTEM_PROMPT'
    assert result_msgs[1].metadata.get('compaction_summary') is True
    assert result_msgs[-1].content == 'ACTIVE_USER_QUESTION'

    surface = await storage.project_surface('r1')
    assert len(surface.replaced_ranges) == 1
    assert surface.replaced_ranges[0].op == 'replace'
    assert surface.replaced_ranges[0].start_seq == ev1.sequence
    assert surface.replaced_ranges[0].end_seq == ev2.sequence
    visible_seqs = [e.sequence for e in surface.events]
    assert ev1.sequence not in visible_seqs
    assert ev2.sequence not in visible_seqs
    assert ev3.sequence in visible_seqs


async def test_pre_step_rejects_oversized_active_turn_over_95k(app_ctx: Context) -> None:
    model_svc = OpenAIModelService(OpenAIModelConfig(api_key='sk-test'))
    app_ctx.provide(MODEL_SERVICE, model_svc)
    await app_ctx.plugin(BudgetCompactionPlugin())

    oversized = 'X' * 95_500
    payload = {
        'run_id': 'r-big',
        'session_id': 's-big',
        'owner_id': 'u1',
        'step': 1,
        'model': 'gpt-4o-mini',
        'messages': [
            ChatMessage(role='system', content='System instruction'),
            ChatMessage(role='user', content=oversized),
        ],
        'tools': [],
        'budget_chars': HARD_MAX_PREP_CHARS,
        'max_wire_bytes': HARD_MAX_WIRE_BYTES,
        'metadata': {},
    }
    called = False

    async def terminal(prepared: dict) -> None:
        nonlocal called
        called = True

    with pytest.raises(RequestBudgetExceeded) as exc_info:
        await app_ctx.events.waterfall('agent/pre-step', payload, terminal)
    assert exc_info.value.code == 'request_char_limit_exceeded'
    assert called is False


async def test_pre_send_enforces_100k_wire_chars_380kb_bytes_and_tokens(app_ctx: Context) -> None:
    model_svc = OpenAIModelService(OpenAIModelConfig(api_key='sk-test'))
    app_ctx.provide(MODEL_SERVICE, model_svc)
    await app_ctx.plugin(
        BudgetCompactionPlugin(),
        {'max_model_tokens': 50_000, 'reserved_output_tokens': 4_000},
    )

    provider_dispatched = False

    async def send_terminal(payload: dict) -> str:
        nonlocal provider_dispatched
        provider_dispatched = True
        return 'sent'

    # 1) Wire JSON > 100,000 chars rejected before dispatch
    req_chars = ModelRequest(model='gpt-4o-mini', messages=(ChatMessage(role='user', content='a' * 100_000),))
    with pytest.raises(RequestBudgetExceeded) as exc_chars:
        await app_ctx.events.waterfall('model/pre-send', {'request': req_chars}, send_terminal)
    assert exc_chars.value.code == 'request_char_limit_exceeded'
    assert provider_dispatched is False

    # 2) Multi-byte UTF-8 < 100,000 chars but > 380,000 bytes rejected before dispatch
    # Note: '😀' is 4 UTF-8 bytes in unescaped JSON (ensure_ascii=False).
    # Keep chars ~96,000 so char_count <= 100,000 while byte_count > 380,000!
    emoji_msg = '😀' * 96_000
    req_bytes = ModelRequest(model='gpt-4o-mini', messages=(ChatMessage(role='user', content=emoji_msg),))
    serialized_bytes = model_svc.serialize_request(req_bytes)
    assert serialized_bytes.char_count < HARD_MAX_WIRE_CHARS
    assert serialized_bytes.byte_count > HARD_MAX_WIRE_BYTES
    with pytest.raises(RequestBudgetExceeded) as exc_bytes:
        await app_ctx.events.waterfall('model/pre-send', {'request': req_bytes}, send_terminal)
    assert exc_bytes.value.code == 'request_byte_limit_exceeded'
    assert provider_dispatched is False

    # 3) Token limit exceeded independently from char/byte limits
    # Random-ish short words pack ~1 token per 2-3 chars, exceeding 46,000 input tokens below 100k chars
    dense_tokens = 'a ' * 47_500  # 95,000 chars, ~47,500 tokens > 46,000 available_input_tokens
    req_tokens = ModelRequest(model='gpt-4o-mini', messages=(ChatMessage(role='user', content=dense_tokens),))
    ser_tokens = model_svc.serialize_request(req_tokens)
    assert ser_tokens.char_count < HARD_MAX_WIRE_CHARS
    assert ser_tokens.byte_count < HARD_MAX_WIRE_BYTES
    with pytest.raises(RequestBudgetExceeded) as exc_tokens:
        await app_ctx.events.waterfall('model/pre-send', {'request': req_tokens}, send_terminal)
    assert exc_tokens.value.code == 'model_context_budget_exceeded'
    assert provider_dispatched is False

    # 4) Valid request passes cleanly
    valid_req = ModelRequest(model='gpt-4o-mini', messages=(ChatMessage(role='user', content='hello'),))
    assert json.loads(model_svc.serialize_request(valid_req).body_json)['model'] == 'gpt-4o-mini'
    assert await app_ctx.events.waterfall('model/pre-send', {'request': valid_req}, send_terminal) == 'sent'
    assert provider_dispatched is True


async def test_request_error_compacts_older_turns_and_requests_clean_retry(app_ctx: Context) -> None:
    model_svc = OpenAIModelService(OpenAIModelConfig(api_key='sk-test'))
    app_ctx.provide(MODEL_SERVICE, model_svc)
    await app_ctx.plugin(BudgetCompactionPlugin(), {'max_overflow_retries': 1})

    error_ctx = {
        'error': ModelProviderError('maximum context length exceeded', status_code=400, is_context_overflow=True),
        'overflow_retries': 0,
        'model': 'gpt-4o-mini',
        'messages': [
            ChatMessage(role='system', content='Sys'),
            ChatMessage(role='user', content='Turn 1'),
            ChatMessage(role='assistant', content='Reply 1'),
            ChatMessage(role='user', content='Turn 2 active'),
        ],
        'tools': [],
    }
    decision = await app_ctx.events.bail('agent/request-error', error_ctx)
    assert decision is not None
    assert decision.action == 'retry'
    assert decision.compacted is True
    assert len(error_ctx['messages']) == 3
    assert error_ctx['messages'][-1].content == 'Turn 2 active'

    # Bounded by max_overflow_retries
    error_ctx['overflow_retries'] = 1
    assert await app_ctx.events.bail('agent/request-error', error_ctx) is None
