"""Tests for OpenAI/Anthropic model adapters, token counting, zero-Ollama, and retry plugin."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from harness.kernel import Context
from harness.plugins.models import (
    AnthropicModelConfig,
    AnthropicModelPlugin,
    AnthropicModelService,
    ModelProviderError,
    ModelRetryConfig,
    ModelRetryPlugin,
    OpenAIModelConfig,
    OpenAIModelPlugin,
    OpenAIModelService,
    RequestErrorDecision,
    assert_not_ollama,
    estimate_tokens,
)
from harness.seams.model import MODEL_SERVICE, ModelRequest
from harness.seams.types import ChatMessage, TextBlock, ThinkingBlock, ToolCallBlock, ToolResultBlock


async def _async_iter(items: list[Any]) -> AsyncIterator[Any]:
    for item in items:
        yield item


class _FakeOpenAIClient:
    def __init__(self, chat_events: list[Any] | None = None, responses_events: list[Any] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create_chat))
        self.responses = SimpleNamespace(create=self._create_responses)
        self._chat_events = chat_events or []
        self._responses_events = responses_events or []

    async def _create_chat(self, **kwargs: Any) -> AsyncIterator[Any]:
        self.calls.append(kwargs)
        return _async_iter(self._chat_events)

    async def _create_responses(self, **kwargs: Any) -> AsyncIterator[Any]:
        self.calls.append(kwargs)
        return _async_iter(self._responses_events)


class _FakeAnthropicClient:
    def __init__(self, events: list[Any]) -> None:
        self.calls: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create)
        self._events = events

    async def _create(self, **kwargs: Any) -> AsyncIterator[Any]:
        self.calls.append(kwargs)
        return _async_iter(self._events)


def test_zero_ollama_rejected_everywhere(app_ctx: Context) -> None:
    with pytest.raises(ValueError, match='Ollama'):
        assert_not_ollama(model='ollama/llama3')
    with pytest.raises(ValueError, match='Ollama'):
        assert_not_ollama(base_url='http://localhost:11434/v1')
    with pytest.raises(ValueError, match='Ollama'):
        OpenAIModelService(OpenAIModelConfig(base_url='http://127.0.0.1:11434/v1'))
    with pytest.raises(ValueError, match='Ollama'):
        AnthropicModelService(AnthropicModelConfig(default_model='ollama:qwen'))

    svc = OpenAIModelService(OpenAIModelConfig(api_key='k'))
    with pytest.raises(ValueError, match='Ollama'):
        svc.serialize_request(ModelRequest(model='ollama/mistral', messages=(ChatMessage(role='user', content='hi'),)))


async def test_openai_plugin_mount_serialize_and_stream(app_ctx: Context) -> None:
    events = [
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content='Hello ', reasoning_content='Plan.', tool_calls=None),
                    finish_reason=None,
                )
            ],
            usage=None,
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        content='world',
                        tool_calls=[
                            SimpleNamespace(
                                index=0,
                                id='call_1',
                                function=SimpleNamespace(name='read_file', arguments='{"path":'),
                            )
                        ],
                    ),
                    finish_reason=None,
                )
            ],
            usage=None,
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(
                        content=None,
                        tool_calls=[
                            SimpleNamespace(
                                index=0,
                                id=None,
                                function=SimpleNamespace(name=None, arguments='"a.txt"}'),
                            )
                        ],
                    ),
                    finish_reason='tool_calls',
                )
            ],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8, total_tokens=20),
        ),
    ]
    fake_client = _FakeOpenAIClient(chat_events=events)
    svc = OpenAIModelService(OpenAIModelConfig(api_key='sk-test'), client=fake_client)

    req = ModelRequest(
        model='gpt-4o-mini',
        messages=(
            ChatMessage(role='system', content='Be concise.'),
            ChatMessage(role='user', content='Read a.txt'),
            ChatMessage(
                role='assistant',
                content=(ToolCallBlock(call_id='c0', name='glob_files', arguments={'pattern': '*.py'}),),
            ),
            ChatMessage(
                role='tool',
                content=(ToolResultBlock(call_id='c0', name='glob_files', content='a.py'),),
            ),
        ),
        tools=({'name': 'read_file', 'description': 'Read file', 'parameters_schema': {'type': 'object'}},),
    )
    ser = svc.serialize_request(req)
    parsed = json.loads(ser.body_json)
    assert parsed['model'] == 'gpt-4o-mini'
    assert ser.char_count == len(ser.body_json)
    assert ser.byte_count == len(ser.body_json.encode('utf-8'))
    assert ser.estimated_tokens > 0
    assert ser.body_json == svc.serialize_request(req).body_json

    chunks = [chunk async for chunk in svc.stream(req)]
    assert ''.join(c.delta_text for c in chunks) == 'Hello world'
    assert ''.join(c.delta_thinking for c in chunks) == 'Plan.'
    tool_calls = [c.tool_call for c in chunks if c.tool_call is not None]
    assert len(tool_calls) == 1
    assert tool_calls[0].call_id == 'call_1'
    assert tool_calls[0].name == 'read_file'
    assert tool_calls[0].arguments == {'path': 'a.txt'}
    usages = [c.usage for c in chunks if c.usage is not None]
    assert usages[-1].total_tokens == 20

    await app_ctx.plugin(OpenAIModelPlugin(), {'api_key': 'sk-test', 'default_model': 'gpt-4o-mini'})
    assert isinstance(app_ctx.get(MODEL_SERVICE), OpenAIModelService)


async def test_openai_responses_wire_format_and_stream() -> None:
    events = [
        SimpleNamespace(type='response.output_text.delta', delta='OK '),
        SimpleNamespace(
            type='response.output_item.added',
            item=SimpleNamespace(type='function_call', id='item_1', call_id='call_r1', name='grep', arguments=''),
        ),
        SimpleNamespace(type='response.function_call_arguments.delta', item_id='item_1', delta='{"pattern":"x"}'),
        SimpleNamespace(
            type='response.output_item.done',
            item=SimpleNamespace(type='function_call', id='item_1', call_id='call_r1', name='grep', arguments=''),
        ),
        SimpleNamespace(
            type='response.completed',
            response=SimpleNamespace(usage=SimpleNamespace(input_tokens=5, output_tokens=3, total_tokens=8)),
        ),
    ]
    fake_client = _FakeOpenAIClient(responses_events=events)
    svc = OpenAIModelService(OpenAIModelConfig(api_key='sk-test', wire_format='responses'), client=fake_client)
    req = ModelRequest(
        model='gpt-4o',
        messages=(
            ChatMessage(role='system', content='Sys'),
            ChatMessage(role='user', content='Hi'),
        ),
    )
    wire = json.loads(svc.serialize_request(req).body_json)
    assert wire['instructions'] == 'Sys'
    assert wire['input'] == [{'role': 'user', 'content': 'Hi'}]

    chunks = [chunk async for chunk in svc.stream(req)]
    assert chunks[0].delta_text == 'OK '
    assert chunks[1].tool_call == ToolCallBlock(call_id='call_r1', name='grep', arguments={'pattern': 'x'})
    assert chunks[2].finish_reason == 'stop'
    assert chunks[2].usage.total_tokens == 8


async def test_anthropic_serialize_thinking_and_tool_use_stream(app_ctx: Context) -> None:
    events = [
        SimpleNamespace(type='message_start', message=SimpleNamespace(usage=SimpleNamespace(input_tokens=15))),
        SimpleNamespace(type='content_block_start', index=0, content_block=SimpleNamespace(type='thinking')),
        SimpleNamespace(
            type='content_block_delta', index=0, delta=SimpleNamespace(type='thinking_delta', thinking='step 1')
        ),
        SimpleNamespace(type='content_block_stop', index=0),
        SimpleNamespace(type='content_block_start', index=1, content_block=SimpleNamespace(type='text')),
        SimpleNamespace(type='content_block_delta', index=1, delta=SimpleNamespace(type='text_delta', text='Checking')),
        SimpleNamespace(type='content_block_stop', index=1),
        SimpleNamespace(
            type='content_block_start',
            index=2,
            content_block=SimpleNamespace(type='tool_use', id='toolu_1', name='read_file', input={}),
        ),
        SimpleNamespace(
            type='content_block_delta',
            index=2,
            delta=SimpleNamespace(type='input_json_delta', partial_json='{"path":"README.md"}'),
        ),
        SimpleNamespace(type='content_block_stop', index=2),
        SimpleNamespace(
            type='message_delta',
            delta=SimpleNamespace(stop_reason='tool_use'),
            usage=SimpleNamespace(output_tokens=11),
        ),
    ]
    fake_client = _FakeAnthropicClient(events)
    svc = AnthropicModelService(AnthropicModelConfig(api_key='ant-key'), client=fake_client)

    req = ModelRequest(
        model='claude-sonnet-4-20250514',
        messages=(
            ChatMessage(role='system', content='Sys rule'),
            ChatMessage(role='user', content='Check readme'),
            ChatMessage(
                role='assistant',
                content=(
                    ThinkingBlock(thinking='ok', signature='sig'),
                    TextBlock(text='Calling'),
                    ToolCallBlock(call_id='t0', name='glob_files', arguments={'pattern': '*'}),
                ),
            ),
            ChatMessage(
                role='tool',
                content=(ToolResultBlock(call_id='t0', name='glob_files', content='README.md'),),
            ),
        ),
        tools=({'name': 'read_file', 'description': 'Read', 'parameters_schema': {'type': 'object'}},),
    )
    ser = svc.serialize_request(req)
    wire = json.loads(ser.body_json)
    assert wire['system'] == 'Sys rule'
    assert wire['tools'][0]['input_schema'] == {'type': 'object'}
    assert wire['messages'][-1]['role'] == 'user'
    assert wire['messages'][-1]['content'][0]['type'] == 'tool_result'

    chunks = [chunk async for chunk in svc.stream(req)]
    assert ''.join(c.delta_thinking for c in chunks) == 'step 1'
    assert ''.join(c.delta_text for c in chunks) == 'Checking'
    tool_calls = [c.tool_call for c in chunks if c.tool_call is not None]
    assert tool_calls == [ToolCallBlock(call_id='toolu_1', name='read_file', arguments={'path': 'README.md'})]
    assert chunks[-1].finish_reason == 'tool_use'
    assert chunks[-1].usage.total_tokens == 26

    await app_ctx.plugin(AnthropicModelPlugin(), {'api_key': 'ant-key'})
    assert isinstance(app_ctx.get(MODEL_SERVICE), AnthropicModelService)


def test_cjk_safe_token_counting_with_and_without_tiktoken(monkeypatch: pytest.MonkeyPatch) -> None:
    cjk_text = '你好世界，这是一个测试。Hello world!'
    assert estimate_tokens(cjk_text, model='gpt-4o') >= 6

    import builtins

    real_import = builtins.__import__

    def _block_tiktoken(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == 'tiktoken':
            raise ImportError('simulated offline environment')
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', _block_tiktoken)
    fallback_count = estimate_tokens(cjk_text, model='unknown-model')
    assert fallback_count >= 10


async def test_retry_plugin_bounded_exponential_backoff(app_ctx: Context) -> None:
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    await app_ctx.plugin(
        ModelRetryPlugin(sleep_fn=fake_sleep),
        ModelRetryConfig(max_retries=2, base_delay_s=0.5, max_delay_s=2.0, backoff_factor=2.0),
    )

    transient = ModelProviderError('rate limited', status_code=429, is_transient=True)
    res0 = await app_ctx.events.bail('agent/request-error', {'error': transient, 'attempt': 0})
    res1 = await app_ctx.events.bail('agent/request-error', {'error': transient, 'attempt': 1})
    res2 = await app_ctx.events.bail('agent/request-error', {'error': transient, 'attempt': 2})
    assert res0 == RequestErrorDecision(
        action='retry', delay_s=0.5, compacted=False, reason='transient_error:ModelProviderError'
    )
    assert res1 == RequestErrorDecision(
        action='retry', delay_s=1.0, compacted=False, reason='transient_error:ModelProviderError'
    )
    assert res2 is None
    assert sleeps == [0.5, 1.0]

    overflow = ModelProviderError('too long', status_code=413, is_context_overflow=True)
    assert await app_ctx.events.bail('agent/request-error', {'error': overflow, 'attempt': 0}) is None

    cancelled = await app_ctx.events.bail(
        'agent/request-error', {'error': transient, 'attempt': 0, 'is_cancelled': lambda: True}
    )
    assert cancelled is None
