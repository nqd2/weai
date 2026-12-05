from __future__ import annotations

import logging
import re
import time
from urllib.parse import quote, urlparse

from fastapi import HTTPException

from weai.utils.json_codec import JSONCodec
from weai.utils.message_tree import get_provider_function
from weai.utils.response import convert_responses_usage_to_chat_completions, get_responses_finish_reason

log = logging.getLogger(__name__)


def openai_reasoning_model_handler(payload):
    """
    Handle reasoning model specific parameters
    """
    if 'max_tokens' in payload:
        # Convert "max_tokens" to "max_completion_tokens" for all reasoning models
        payload['max_completion_tokens'] = payload['max_tokens']
        del payload['max_tokens']

    # Handle system role conversion based on model type
    if payload['messages'][0]['role'] == 'system':
        model_lower = payload['model'].lower()
        # Legacy models use "user" role instead of "system"
        if model_lower.startswith('o1-mini') or model_lower.startswith('o1-preview'):
            payload['messages'][0]['role'] = 'user'
        else:
            payload['messages'][0]['role'] = 'developer'

    return payload


def apply_1min_tool_constraints(payload: dict, base_url: str) -> dict:
    """Apply 1min's Chat Completions requirements for function tools."""
    parsed = urlparse(base_url)
    if parsed.hostname != 'api.1min.ai' or parsed.path.rstrip('/') != '/openai/v1':
        return payload

    model = str(payload.get('model', '')).lower()
    tools = payload.get('tools') or []
    if model.startswith('gpt-') and isinstance(tools, list) and any(
        isinstance(tool, dict)
        and isinstance(tool.get('function'), dict)
        and tool['function'].get('strict') is True
        for tool in tools
    ):
        payload['parallel_tool_calls'] = False

    messages = payload.get('messages') or []
    has_tool_history = any(
        isinstance(message, dict) and (message.get('role') == 'tool' or message.get('tool_calls'))
        for message in messages
    )
    if (model.startswith('gpt-5.6') or model in {'gpt-6-sol', 'gpt-6-luna'}) and (
        tools or has_tool_history
    ):
        payload['reasoning_effort'] = 'none'
    return payload


def get_azure_allowed_params(api_version: str) -> set[str]:
    allowed_params = {
        'messages',
        'temperature',
        'role',
        'content',
        'contentPart',
        'contentPartImage',
        'enhancements',
        'dataSources',
        'n',
        'stream',
        'stop',
        'max_tokens',
        'presence_penalty',
        'frequency_penalty',
        'logit_bias',
        'user',
        'function_call',
        'functions',
        'tools',
        'tool_choice',
        'top_p',
        'log_probs',
        'top_logprobs',
        'response_format',
        'seed',
        'max_completion_tokens',
        'reasoning_effort',
    }

    try:
        if api_version >= '2024-09-01-preview':
            allowed_params.add('stream_options')
    except ValueError:
        log.debug('Invalid API version %s for Azure OpenAI. Defaulting to allowed parameters.', api_version)

    return allowed_params


def is_openai_new_model(model: str) -> bool:
    # Amazon Bedrock ids carry a provider prefix, e.g. us.openai.gpt-6-sol
    model_lower = re.sub(r'^(?:[a-z-]+\.)?openai\.', '', model.lower())
    # o-series models (o1, o3, o4, o5, ...)
    if re.match(r'^o\d+', model_lower):
        return True
    # gpt-N where N >= 5 (gpt-5, gpt-5.2, gpt-6, ...)
    m = re.match(r'^gpt-(\d+)', model_lower)
    if m and int(m.group(1)) >= 5:
        return True
    return False


def _sanitize_model_for_url(model: str) -> str:
    """Sanitize a model name before interpolating it into a URL path.

    Rejects path traversal attempts (../, /, \\) and percent-encodes
    the name so it is safe to use as a single URL path segment
    (e.g. Azure deployment name).
    """
    if not model or '..' in model or '/' in model or '\\' in model:
        raise HTTPException(
            status_code=400,
            detail='Invalid model name: must not be empty or contain path separators or traversal sequences',
        )
    return quote(model, safe='')


def convert_to_azure_payload(url, payload: dict, api_version: str):
    model = payload.get('model', '')

    # Filter allowed parameters based on Azure OpenAI API
    allowed_params = get_azure_allowed_params(api_version)

    # Special handling for o-series models
    if is_openai_new_model(model):
        # Convert max_tokens to max_completion_tokens for o-series models
        if 'max_tokens' in payload:
            payload['max_completion_tokens'] = payload['max_tokens']
            del payload['max_tokens']

        # Remove temperature if not 1 for o-series models
        if 'temperature' in payload and payload['temperature'] != 1:
            log.debug(
                'Removing temperature parameter for o-series model %s as only default value (1) is supported', model
            )
            del payload['temperature']

    # Filter out unsupported parameters
    payload = {k: v for k, v in payload.items() if k in allowed_params}

    # Sanitize model name to prevent path traversal in the deployment URL
    model = _sanitize_model_for_url(model)

    url = f'{url}/openai/deployments/{model}'
    return url, payload


# Fields accepted by the Responses API for each input item type.
RESPONSES_ALLOWED_FIELDS: dict[str, set[str]] = {
    'message': {'type', 'role', 'content'},
    'function_call': {'type', 'call_id', 'name', 'arguments', 'id'},
    'function_call_output': {'type', 'call_id', 'output'},
    'reasoning': {'type', 'id', 'summary', 'encrypted_content', 'content'},
}


def _normalize_stored_item(item: dict) -> dict:
    """Keep replayable fields for known output item types.

    Stored items also contain UI bookkeeping and output-only metadata.
    In particular, Azure rejects ``status`` on reasoning input items.
    """
    item_type = item.get('type', '')
    allowed = RESPONSES_ALLOWED_FIELDS.get(item_type)
    if allowed is None:
        # Unknown type — pass through as-is for provider extensions.
        return item
    if item_type == 'function_call':
        item = {**item, **get_provider_function(item)}
    return {k: v for k, v in item.items() if k in allowed}


def convert_to_responses_payload(payload: dict) -> dict:
    """
    Convert Chat Completions payload to Responses API format.

    Chat Completions: { messages: [{role, content}], ... }
    Responses API: { input: [{type: "message", role, content: [...]}], instructions: "system" }
    """
    messages = payload.pop('messages', [])

    system_content = ''
    input_items = []

    for msg in messages:
        role = msg.get('role', 'user')
        content = msg.get('content', '')

        # Check for stored output items (from previous Responses API turn)
        stored_output = msg.get('output')
        if stored_output and isinstance(stored_output, list):
            input_items.extend(_normalize_stored_item(item) for item in stored_output)
            continue

        if role == 'system':
            if isinstance(content, str):
                system_content = content
            elif isinstance(content, list):
                system_content = '\n'.join(p.get('text', '') for p in content if p.get('type') == 'text')
            continue

        # Handle assistant messages with tool_calls (from convert_output_to_messages)
        if role == 'assistant' and msg.get('tool_calls'):
            # Add text content as message if present
            if content:
                text = (
                    content
                    if isinstance(content, str)
                    else '\n'.join(p.get('text', '') for p in content if p.get('type') == 'text')
                )
                if text.strip():
                    input_items.append(
                        {
                            'type': 'message',
                            'role': 'assistant',
                            'content': [{'type': 'output_text', 'text': text}],
                        }
                    )
            # Convert each tool_call to a function_call input item
            for tool_call in msg['tool_calls']:
                func = tool_call.get('function', {})
                input_items.append(
                    {
                        'type': 'function_call',
                        'call_id': tool_call.get('id', ''),
                        'name': func.get('name', ''),
                        'arguments': func.get('arguments', '{}'),
                    }
                )
            continue

        # Handle tool result messages
        if role == 'tool':
            input_items.append(
                {
                    'type': 'function_call_output',
                    'call_id': msg.get('tool_call_id', ''),
                    'output': msg.get('content', ''),
                }
            )
            continue

        # Convert content format
        text_type = 'output_text' if role == 'assistant' else 'input_text'

        if isinstance(content, str):
            content_parts = [{'type': text_type, 'text': content}]
        elif isinstance(content, list):
            content_parts = []
            for part in content:
                if part.get('type') == 'text':
                    content_parts.append({'type': text_type, 'text': part.get('text', '')})
                elif part.get('type') == 'image_url':
                    url_data = part.get('image_url', {})
                    if isinstance(url_data, dict):
                        url = url_data.get('url', '')
                        detail = url_data.get('detail') or 'auto'
                    else:
                        url = url_data if isinstance(url_data, str) else ''
                        detail = 'auto'
                    content_parts.append({'type': 'input_image', 'image_url': url, 'detail': detail})
                elif part.get('type') == 'file':
                    # OpenAI-compatible proxy path only. WeAI attachments are handled
                    # separately via metadata.files/RAG and must not be converted here.
                    file = part.get('file')
                    if isinstance(file, dict):
                        file_part = {k: file[k] for k in ('file_id', 'file_data', 'filename') if k in file}
                        if 'file_id' in file_part or 'file_data' in file_part:
                            content_parts.append({'type': 'input_file', **file_part})
        else:
            content_parts = [{'type': text_type, 'text': str(content)}]

        input_items.append({'type': 'message', 'role': role, 'content': content_parts})

    responses_payload = {**payload, 'input': input_items}

    # Forward previous_response_id when the middleware has set it
    # (only used when ENABLE_RESPONSES_API_STATEFUL is enabled).
    previous_response_id = responses_payload.pop('previous_response_id', None)
    if previous_response_id:
        responses_payload['previous_response_id'] = previous_response_id

    if system_content:
        responses_payload['instructions'] = system_content

    if 'max_tokens' in responses_payload:
        responses_payload['max_output_tokens'] = responses_payload.pop('max_tokens')

    if 'max_completion_tokens' in responses_payload:
        responses_payload['max_output_tokens'] = responses_payload.pop('max_completion_tokens')

    # Remove Chat Completions-only parameters not supported by the Responses API
    for unsupported_key in (
        'stream_options',
        'logit_bias',
        'frequency_penalty',
        'presence_penalty',
        'stop',
    ):
        responses_payload.pop(unsupported_key, None)

    # Convert Chat Completions tools format to Responses API format
    # Chat Completions: {"type": "function", "function": {"name": ..., "description": ..., "parameters": ...}}
    # Responses API:    {"type": "function", "name": ..., "description": ..., "parameters": ...}
    if 'tools' in responses_payload and isinstance(responses_payload['tools'], list):
        converted_tools = []
        for tool in responses_payload['tools']:
            if isinstance(tool, dict) and 'function' in tool:
                func = tool['function']
                converted_tool = {'type': tool.get('type', 'function')}
                if isinstance(func, dict):
                    converted_tool['name'] = func.get('name', '')
                    if 'description' in func:
                        converted_tool['description'] = func['description']
                    if 'parameters' in func:
                        converted_tool['parameters'] = func['parameters']
                    # Responses defaults strict to true, Chat Completions to false
                    converted_tool['strict'] = func.get('strict', False)
                converted_tools.append(converted_tool)
            else:
                # Already in correct format or unknown format, pass through
                converted_tools.append(tool)
        responses_payload['tools'] = converted_tools

    # Responses API expects a forced function choice as {"type": "function", "name": ...}
    tool_choice = responses_payload.get('tool_choice')
    if isinstance(tool_choice, dict) and isinstance(tool_choice.get('function'), dict):
        responses_payload['tool_choice'] = {'type': 'function', 'name': tool_choice['function'].get('name', '')}

    return responses_payload


def convert_responses_result(response: dict) -> dict:
    """
    Convert non-streaming Responses API result to Chat Completions format.

    Extracts text and function calls from output items so all downstream consumers
    (frontend tasks, get_content_from_response) work without modification.
    """
    output_items = response.get('output', [])

    content = ''
    refusal = ''
    tool_calls = []
    for item in output_items:
        if item.get('type') == 'message':
            for part in item.get('content', []):
                if part.get('type') == 'output_text':
                    content += part.get('text', '')
                elif part.get('type') == 'refusal':
                    refusal += part.get('refusal', '')
        elif item.get('type') == 'function_call':
            arguments = item.get('arguments', '{}')
            if not isinstance(arguments, str):
                arguments = JSONCodec.dumps(arguments)
            tool_calls.append(
                {
                    'id': item.get('call_id', ''),
                    'type': 'function',
                    'function': {
                        'name': item.get('name', ''),
                        'arguments': arguments,
                    },
                }
            )

    return {
        'id': response.get('id', ''),
        'object': 'chat.completion',
        'created': response.get('created_at') or int(time.time()),
        'model': response.get('model', ''),
        'choices': [
            {
                'index': 0,
                'message': {
                    'role': 'assistant',
                    'content': content,
                    **({'refusal': refusal} if refusal else {}),
                    **({'tool_calls': tool_calls} if tool_calls else {}),
                },
                'finish_reason': get_responses_finish_reason(response, bool(tool_calls)),
            }
        ],
        'usage': convert_responses_usage_to_chat_completions(response.get('usage')) or None,
    }
