from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from copy import deepcopy

import aiofiles
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from weai.config.paths_storage import CACHE_DIR
from weai.constants import ERROR_MESSAGES
from weai.env import AIOHTTP_CLIENT_SESSION_SSL, BYPASS_MODEL_ACCESS_CONTROL
from weai.events.catalog import EVENTS
from weai.events.bus import publish_event, publish_model_provider_request_failed
from weai.model_routing.model_routing import (
    FREE_429_MAX_FALLBACKS,
    FREE_429_MAX_SAME_MODEL_RETRIES,
    FREE_429_MAX_TOTAL_WAIT_SECONDS,
    compute_rate_limit_retry_delay,
    select_model,
    select_rate_limit_fallback,
)
from weai.model_routing.routed_response import (
    logical_result,
    logical_stream,
    prepare_logical_request,
    provider_error,
)
from weai.model_routing.tier_service import GROUPS, authorize_model, is_tier_group, normalize_group_id
from weai.models.config import Config
from weai.models.models import Models
from weai.providers.openai_connections import (
    _clean_proxy_headers,
    _log_provider_error,
    _read_provider_response,
    get_all_models,
    get_openai_connection,
    get_openai_runtime_config,
)
from weai.providers.openai_translators import (
    _sanitize_model_for_url,
    apply_1min_tool_constraints,
    convert_responses_result,
    convert_to_azure_payload,
    convert_to_responses_payload,
    is_openai_new_model,
    openai_reasoning_model_handler,
)
from weai.utils.access_control import check_model_access, has_permission
from weai.utils.auth import get_verified_user
from weai.utils.dev_wire_log import log_llm_json_response
from weai.utils.headers import get_headers_and_cookies, get_json_bearer_headers
from weai.utils.json_codec import JSONCodec
from weai.utils.text_utils import convert_logit_bias_input_to_json
from weai.utils.model_ids import strip_provider_model_prefix
from weai.utils.payload import apply_model_params_to_body_openai, apply_system_prompt_to_body
from weai.utils.platform_prompt import (
    get_platform_system_prompt,
    prepend_platform_prompt_text,
    prepend_platform_system_prompt,
    sanitize_client_system_messages,
)
from weai.utils.session_pool import cleanup_response, get_client_timeout, get_session, stream_wrapper

log = logging.getLogger(__name__)

router = APIRouter()


@router.post('/audio/speech')
async def speech(request: Request, user=Depends(get_verified_user)):
    if user.role != 'admin' and not await has_permission(user.id, 'chat.tts', await Config.get('user.permissions')):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    idx = None
    try:
        _, api_base_urls, _, _ = await get_openai_runtime_config()
        idx = api_base_urls.index('https://api.openai.com/v1')

        body = await request.body()
        name = hashlib.sha256(body).hexdigest()

        SPEECH_CACHE_DIR = CACHE_DIR / 'audio' / 'speech'
        SPEECH_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        file_path = SPEECH_CACHE_DIR.joinpath(f'{name}.mp3')
        file_body_path = SPEECH_CACHE_DIR.joinpath(f'{name}.json')

        # Check if the file already exists in the cache
        if file_path.is_file():
            return FileResponse(file_path)

        url, key, api_config = await get_openai_connection(idx)

        headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)

        r = None
        try:
            session = await get_session()
            r = await session.post(
                url=f'{url}/audio/speech',
                data=body,
                headers=headers,
                cookies=cookies,
                ssl=AIOHTTP_CLIENT_SESSION_SSL,
            )

            r.raise_for_status()

            async with aiofiles.open(file_path, 'wb') as f:
                async for chunk in r.content.iter_chunked(8192):
                    await f.write(chunk)

            async with aiofiles.open(file_body_path, 'w') as f:
                await f.write(JSONCodec.dumps(JSONCodec.loads(body.decode('utf-8'))))

            # Return the saved file
            return FileResponse(file_path)

        except Exception as e:
            log.exception(e)

            detail = None
            if r is not None:
                try:
                    res = await r.json(loads=JSONCodec.loads)
                    if 'error' in res:
                        detail = f'External: {res["error"]}'
                except Exception:
                    detail = f'External: {e}'

            raise HTTPException(
                status_code=r.status if r else 500,
                detail=detail if detail else 'WeAI: Server Connection Error',
            )

    except ValueError:
        raise HTTPException(status_code=401, detail=ERROR_MESSAGES.OPENAI_NOT_FOUND)


class _CandidateRateLimited(HTTPException):
    def __init__(
        self,
        error,
        selection,
        run_attempt,
        retry_after: str | None = None,
        retryable_same_model: bool = True,
    ):
        super().__init__(error.status_code, detail=error.detail, headers=error.headers)
        self.selection = selection
        self.run_attempt = run_attempt
        self.retry_after = retry_after
        self.retryable_same_model = retryable_same_model


@router.post('/chat/completions')
async def generate_chat_completion(
    request: Request,
    form_data: dict,
    user=Depends(get_verified_user),
):
    current_replacement = None
    tried: set[tuple[str, str]] = set()
    fallbacks_used = 0
    same_model_retries = 0
    total_waited = 0.0
    fallback_payload = {k: v for k, v in form_data.items() if k != 'metadata'}

    while True:
        try:
            return await _generate_chat_completion(
                request,
                form_data,
                user,
                replacement=current_replacement,
                allow_rate_limit_retry=True,
            )
        except _CandidateRateLimited as error:
            selection = error.selection
            tried.add((selection.connection.id, selection.candidate.model_id))
            is_free = GROUPS.get(normalize_group_id(selection.group_id)) == 'free'
            max_fallbacks = FREE_429_MAX_FALLBACKS if is_free else 1

            if fallbacks_used < max_fallbacks:
                replacement = await select_rate_limit_fallback(
                    user.id,
                    fallback_payload,
                    selection,
                    error.run_attempt,
                    excluded=tried,
                )
                if replacement is not None:
                    fallbacks_used += 1
                    same_model_retries = 0
                    current_replacement = replacement
                    continue

            if is_free and error.retryable_same_model and same_model_retries < FREE_429_MAX_SAME_MODEL_RETRIES:
                delay = compute_rate_limit_retry_delay(
                    same_model_retries,
                    retry_after_header=error.retry_after,
                    remaining_budget=FREE_429_MAX_TOTAL_WAIT_SECONDS - total_waited,
                )
                if delay is not None:
                    await asyncio.sleep(delay)
                    total_waited += delay
                    same_model_retries += 1
                    current_replacement = selection
                    continue

            raise


async def _generate_chat_completion(
    request,
    form_data,
    user,
    *,
    replacement=None,
    allow_rate_limit_retry: bool = False,
):
    if not await Config.get('openai.enable'):
        raise HTTPException(status_code=503, detail='OpenAI API is disabled')

    # Let DB helpers own short-lived sessions so remote calls and streams do not hold pool connections.

    # bypass_filter and bypass_system_prompt are read from request.state to prevent
    # external clients from setting them via query parameter. Only internal
    # server-side callers (e.g. utils/chat.py) should set
    # request.state.bypass_filter / request.state.bypass_system_prompt = True.
    bypass_filter = getattr(request.state, 'bypass_filter', False)
    if BYPASS_MODEL_ACCESS_CONTROL:
        bypass_filter = True
    bypass_system_prompt = getattr(request.state, 'bypass_system_prompt', False)

    idx = 0

    payload = {**form_data}
    metadata = payload.pop('metadata', None)

    model_id = form_data.get('model')
    # keep the model the client asked for when reached from /api/chat/completions
    if not hasattr(request.state, 'model_id'):
        request.state.model_id = model_id
    await authorize_model(user, model_id)
    if not bypass_system_prompt and not getattr(request.state, 'metadata', None):
        allow_system_prompt = (
            user is None
            or getattr(user, 'role', None) == 'admin'
            or await has_permission(user.id, 'chat.system_prompt', await Config.get('user.permissions'))
        )
        payload['messages'] = sanitize_client_system_messages(
            payload.get('messages', []),
            allow_system_prompt=allow_system_prompt,
        )

    selected = None
    if isinstance(model_id, str) and is_tier_group(model_id):
        group_id = normalize_group_id(model_id)
        server_metadata = getattr(request.state, 'metadata', None) or {}
        # The application builds (and fans out) this metadata after authentication.
        # A direct /openai call has no application metadata in request.state.
        metadata = metadata if server_metadata and isinstance(metadata, dict) else server_metadata
        run_id = None if metadata.get('task') else metadata.get('agent_turn_id') or metadata.get('v2_run_id')
        selected = replacement or await select_model(user.id, group_id, payload, run_id)
        # Provider transforms may edit message parts in place. Retain the
        # caller's original payload if a definite rejection allows a retry.
        payload = deepcopy(payload)
        url, key, api_config = selected.connection.url, selected.connection.key, selected.connection.options
        selected.apply(payload)
    else:
        model_info = await Models.get_model_by_id(model_id)

        # Check model info and override the payload
        if model_info:
            if model_info.base_model_id:
                base_model_id = (
                    request.base_model_id if hasattr(request, 'base_model_id') else model_info.base_model_id
                )  # Use request's base_model_id if available
                payload['model'] = base_model_id
                model_id = base_model_id

            params = model_info.params.model_dump()

            if params:
                system = params.pop('system', None)

                payload = apply_model_params_to_body_openai(params, payload)
                if not bypass_system_prompt:
                    payload = await apply_system_prompt_to_body(system, payload, metadata, user)

            await check_model_access(user, model_info, bypass_filter)
        else:
            await check_model_access(user, None, bypass_filter)

        # Check if model is already in app state cache to avoid expensive get_all_models() call
        models = request.app.state.OPENAI_MODELS
        if not models or model_id not in models:
            await get_all_models(request, user=user)
            models = request.app.state.OPENAI_MODELS
        model = models.get(model_id)

        if model:
            idx = model['urlIdx']
        else:
            raise HTTPException(
                status_code=404,
                detail=ERROR_MESSAGES.MODEL_NOT_FOUND(),
            )

        url, key, api_config = await get_openai_connection(idx)

        prefix_id = api_config.get('prefix_id', None)
        payload['model'] = strip_provider_model_prefix(payload['model'], prefix_id)

        # Add user info to the payload if the model is a pipeline
        if 'pipeline' in model and model.get('pipeline'):
            payload['user'] = {
                'name': user.name,
                'id': user.id,
                'email': user.email,
                'role': user.role,
            }

    if not bypass_system_prompt:
        payload['messages'] = prepend_platform_system_prompt(
            payload.get('messages', []),
            await get_platform_system_prompt(user),
        )

    # Check if model is a reasoning model that needs special handling
    if is_openai_new_model(payload['model']):
        payload = openai_reasoning_model_handler(payload)
    elif 'api.openai.com' not in url:
        # Remove "max_completion_tokens" from the payload for backward compatibility
        if 'max_completion_tokens' in payload:
            payload['max_tokens'] = payload['max_completion_tokens']
            del payload['max_completion_tokens']

    if 'max_tokens' in payload and 'max_completion_tokens' in payload:
        del payload['max_tokens']

    # Convert the modified body back to JSON
    if 'logit_bias' in payload and payload['logit_bias']:
        logit_bias = convert_logit_bias_input_to_json(payload['logit_bias'])

        if logit_bias:
            payload['logit_bias'] = JSONCodec.loads(logit_bias)

    if selected:
        headers, cookies = get_json_bearer_headers(key), {}
    else:
        headers, cookies = await get_headers_and_cookies(request, url, key, api_config, metadata, user=user)

    is_responses = api_config.get('api_type') == 'responses'
    if not is_responses:
        payload = apply_1min_tool_constraints(payload, url)

    # Explicit continuation keeps llama.cpp from echoing the prefill in streamed replies.
    if (
        api_config.get('provider') == 'llama.cpp'
        # These flags apply to Chat Completions, not the Responses API.
        and not is_responses
        # The frontend sends this ID when the user clicks Continue.
        and (metadata or {}).get('assistant_message_id')
        # Tool follow-ups retain the metadata but must start a new assistant turn.
        and payload.get('messages')
        and payload['messages'][-1].get('role') == 'assistant'
    ):
        payload['continue_final_message'] = True
        payload['add_generation_prompt'] = False

    if api_config.get('azure') or api_config.get('provider') == 'azure':
        # Only set api-key header if not using Azure Entra ID authentication
        auth_type = api_config.get('auth_type', 'bearer')
        if auth_type not in ('azure_ad', 'microsoft_entra_id'):
            headers['api-key'] = key

        # Azure v1 format: base URL already ends with /openai/v1,
        # model stays in the payload, no deployment URL rewriting.
        is_azure_v1 = bool(re.search(r'/openai/v1(?:/|$)', url))

        if is_azure_v1:
            if is_responses:
                payload = convert_to_responses_payload(payload)
                request_url = f'{url.rstrip("/")}/responses'
            else:
                request_url = f'{url.rstrip("/")}/chat/completions'
        else:
            api_version = api_config.get('api_version', '2023-03-15-preview')
            request_url, payload = convert_to_azure_payload(url, payload, api_version)
            headers['api-version'] = api_version

            if is_responses:
                payload = convert_to_responses_payload(payload)
                request_url = f'{request_url}/responses?api-version={api_version}'
            else:
                request_url = f'{request_url}/chat/completions?api-version={api_version}'
    else:
        if is_responses:
            payload = convert_to_responses_payload(payload)
            request_url = f'{url}/responses'
        else:
            request_url = f'{url}/chat/completions'
    if selected and is_responses:
        selected.apply(payload)
        payload['store'] = False
    requested_model = payload.get('model')
    # For Chat Completions, strip image parts from multimodal tool messages
    # (Chat Completions doesn't support images in tool content).
    if not is_responses and 'messages' in payload:
        for message in payload['messages']:
            if message.get('role') == 'tool' and isinstance(message.get('content'), list):
                message['content'] = ''.join(
                    part.get('text', '') for part in message['content'] if part.get('type') in ('input_text', 'text')
                )

    is_streaming_request = bool(payload.get('stream', False))
    if not is_streaming_request:
        payload.pop('stream_options', None)

    capability_overrides = getattr(request.state, 'resource_model_capabilities', None)
    from weai.agent_runtime.gateway import ProviderGateway

    provider_gateway = ProviderGateway()
    prepared_request = prepare_logical_request(provider_gateway, payload, url, selected, capability_overrides)
    await provider_gateway.checkpoint(request, prepared_request, metadata=metadata or {})
    payload = prepared_request.payload
    serialized_payload = prepared_request.wire_body
    payload_metrics = prepared_request.metrics
    log.info(
        'Provider chat request size: model=%s messages=%d serialized_chars=%d message_chars=%d tool_chars=%d',
        requested_model,
        payload_metrics['message_count'],
        payload_metrics['serialized_chars'],
        payload_metrics['message_chars'],
        payload_metrics['tool_chars'],
    )
    payload = serialized_payload

    r = None
    streaming = False
    response = None

    try:
        session = await get_session()

        r = await provider_gateway.send(
            session,
            'POST',
            request_url,
            prepared_request,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(stream=is_streaming_request),
            provider_base_url=url,
            capability_overrides=capability_overrides,
            **(
                {
                    'llm_dispatch': selected.dispatch(
                        user.id,
                        is_background_task=bool(isinstance(metadata, dict) and metadata.get('task')),
                    )
                }
                if selected
                else {}
            ),
        )
        log.info(
            'Provider chat response: model=%s status=%s request_id=%s',
            requested_model,
            r.status,
            r.headers.get('x-request-id') or r.headers.get('request-id'),
        )

        if selected:
            if r.status >= 300:
                error = provider_error(r, selected)
                if allow_rate_limit_retry and (
                    (r.status == 429 and error.detail['code'] == 'provider_rate_limit')
                    or (GROUPS.get(normalize_group_id(selected.group_id)) == 'free' and r.status in {404, 502, 503})
                ):
                    raise _CandidateRateLimited(
                        error,
                        selected,
                        metadata.get('agent_turn_attempt') if isinstance(metadata, dict) else None,
                        retry_after=r.headers.get('Retry-After'),
                        retryable_same_model=(r.status == 429),
                    )
                raise error
            if 'text/event-stream' in r.headers.get('Content-Type', ''):
                streaming = True
                return StreamingResponse(logical_stream(r, model_id), media_type='text/event-stream')
            result = await _read_provider_response(r, request_url)
            if not isinstance(result, dict):
                raise HTTPException(502, detail={'code': 'provider_error'})
            if is_responses:
                result = convert_responses_result(result)
            return logical_result(result, model_id)

        # Check if response is SSE
        if 'text/event-stream' in r.headers.get('Content-Type', ''):
            # If the provider returned an error status with SSE content-type,
            # read the body and return a proper error response instead of
            # streaming the error back (which hides the error from logs).
            if r.status >= 400:
                retry_headers = {k: v for k, v in r.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')}
                error_body = await r.text()
                log_llm_json_response(r, request_url, error_body)
                log.error(
                    'Provider returned HTTP %d with SSE content-type',
                    r.status,
                )
                try:
                    error_json = JSONCodec.loads(error_body)
                    await publish_model_provider_request_failed(
                        request,
                        actor=user,
                        provider='openai-compatible',
                        base_url=url,
                        api_key=key,
                        status=r.status,
                        requested_model=requested_model,
                        upstream_error=error_json,
                    )
                    return JSONResponse(status_code=r.status, content=error_json, headers=retry_headers)
                except JSONCodec.JSONDecodeError:
                    await publish_model_provider_request_failed(
                        request,
                        actor=user,
                        provider='openai-compatible',
                        base_url=url,
                        api_key=key,
                        status=r.status,
                        requested_model=requested_model,
                        upstream_error=error_body,
                    )
                    return JSONResponse(
                        status_code=r.status,
                        content={'error': {'message': error_body, 'code': r.status}},
                        headers=retry_headers,
                    )

            streaming = True
            return StreamingResponse(
                stream_wrapper(r),
                status_code=r.status,
                headers=_clean_proxy_headers(r.headers),
            )
        else:
            response = await _read_provider_response(r, request_url)

            if r.status >= 400:
                _log_provider_error(r.status, r.headers, response)
                retry_headers = {k: v for k, v in r.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')}
                await publish_model_provider_request_failed(
                    request,
                    actor=user,
                    provider='openai-compatible',
                    base_url=url,
                    api_key=key,
                    status=r.status,
                    requested_model=requested_model,
                    upstream_error=response,
                )
                if isinstance(response, (dict, list)):
                    return JSONResponse(status_code=r.status, content=response, headers=retry_headers)
                else:
                    return PlainTextResponse(status_code=r.status, content=response, headers=retry_headers)

            # Convert Responses API result to simple format
            if is_responses and isinstance(response, dict):
                response = convert_responses_result(response)

            return response
    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)

        raise HTTPException(
            status_code=r.status if r else 500,
            detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR,
        )
    finally:
        if not streaming:
            await cleanup_response(r)


class ResponsesForm(BaseModel):
    model_config = ConfigDict(extra='allow')

    model: str
    input: list | str | None = None
    instructions: str | None = None
    stream: bool | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None
    top_p: float | None = None
    tools: list | None = None
    tool_choice: str | dict | None = None
    text: dict | None = None
    truncation: str | None = None
    metadata: dict | None = None
    store: bool | None = None
    reasoning: dict | None = None
    previous_response_id: str | None = None


@router.post('/responses')
async def responses(
    request: Request,
    form_data: ResponsesForm,
    user=Depends(get_verified_user),
):
    """
    Forward requests to the OpenAI Responses API endpoint.
    Routes to the correct upstream backend based on the model field.
    """
    payload = form_data.model_dump(exclude_none=True)
    is_streaming_request = bool(payload.get('stream', False))

    idx = 0
    model_id = form_data.model
    request.state.model_id = model_id

    await authorize_model(user, model_id)
    bypass_system_prompt = getattr(request.state, 'bypass_system_prompt', False)
    if not bypass_system_prompt and not getattr(request.state, 'metadata', None):
        allow_system_prompt = (
            user is None
            or getattr(user, 'role', None) == 'admin'
            or await has_permission(user.id, 'chat.system_prompt', await Config.get('user.permissions'))
        )
        payload['messages'] = sanitize_client_system_messages(
            payload.get('messages', []),
            allow_system_prompt=allow_system_prompt,
        )

    if not bypass_system_prompt:
        payload['instructions'] = prepend_platform_prompt_text(
            payload.get('instructions'),
            await get_platform_system_prompt(user),
        )

    selected = None
    if is_tier_group(model_id):
        group_id = normalize_group_id(model_id)
        # Provider-owned continuation state can reference another user's data.
        if payload.get('previous_response_id') or payload.get('conversation'):
            raise HTTPException(400, detail={'code': 'unsupported_continuation'})
        payload['store'] = False
        selected = await select_model(user.id, group_id, payload, responses=True)
        url, key, api_config = selected.connection.url, selected.connection.key, selected.connection.options
        selected.apply(payload)
    else:
        # Enforce per-model access control
        await check_model_access(user, await Models.get_model_by_id(model_id), BYPASS_MODEL_ACCESS_CONTROL)

        if model_id:
            models = request.app.state.OPENAI_MODELS
            if not models or model_id not in models:
                await get_all_models(request, user=user)
                models = request.app.state.OPENAI_MODELS
            if model_id in models:
                idx = models[model_id]['urlIdx']

        url, key, api_config = await get_openai_connection(idx)

        payload['model'] = strip_provider_model_prefix(payload['model'], api_config.get('prefix_id'))
    capability_overrides = getattr(request.state, 'resource_model_capabilities', None)
    from weai.agent_runtime.gateway import ProviderGateway

    provider_gateway = ProviderGateway()
    prepared_request = prepare_logical_request(provider_gateway, payload, url, selected, capability_overrides)
    await provider_gateway.checkpoint(request, prepared_request)
    payload = prepared_request.payload
    body = prepared_request.wire_body
    payload_metrics = prepared_request.metrics
    log.info(
        'Provider responses request size: model=%s messages=%d serialized_chars=%d',
        payload.get('model'), payload_metrics['message_count'], payload_metrics['serialized_chars'],
    )

    r = None
    streaming = False

    try:
        if selected:
            headers, cookies = get_json_bearer_headers(key), {}
        else:
            headers, cookies = await get_headers_and_cookies(request, url, key, api_config, user=user)

        if api_config.get('azure') or api_config.get('provider') == 'azure':
            auth_type = api_config.get('auth_type', 'bearer')
            if auth_type not in ('azure_ad', 'microsoft_entra_id'):
                headers['api-key'] = key

            is_azure_v1 = bool(re.search(r'/openai/v1(?:/|$)', url))

            if is_azure_v1:
                request_url = f'{url.rstrip("/")}/responses'
            else:
                api_version = api_config.get('api_version', '2023-03-15-preview')
                headers['api-version'] = api_version
                model = _sanitize_model_for_url(payload.get('model', ''))
                request_url = f'{url}/openai/deployments/{model}/responses?api-version={api_version}'
        else:
            request_url = f'{url}/responses'

        session = await get_session()
        r = await provider_gateway.send(
            session,
            'POST',
            request_url,
            prepared_request,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(stream=is_streaming_request),
            provider_base_url=url,
            capability_overrides=capability_overrides,
            **(
                {
                    'llm_dispatch': selected.dispatch(
                        user.id,
                        is_background_task=bool(isinstance(form_data.metadata, dict) and form_data.metadata.get('task')),
                    )
                }
                if selected
                else {}
            ),
        )
        log.info(
            'Provider responses response: model=%s status=%s request_id=%s',
            payload.get('model'), r.status,
            r.headers.get('x-request-id') or r.headers.get('request-id'),
        )

        if selected:
            if r.status >= 300:
                raise provider_error(r, selected)
            if 'text/event-stream' in r.headers.get('Content-Type', ''):
                streaming = True
                return StreamingResponse(logical_stream(r, model_id), media_type='text/event-stream')
            result = await _read_provider_response(r, request_url)
            if not isinstance(result, dict):
                raise HTTPException(502, detail={'code': 'provider_error'})
            return logical_result(result, model_id)

        # Check if response is SSE
        if 'text/event-stream' in r.headers.get('Content-Type', ''):
            streaming = True
            return StreamingResponse(
                stream_wrapper(r, passthrough=True),
                status_code=r.status,
                headers=_clean_proxy_headers(r.headers),
            )
        else:
            response_data = await _read_provider_response(r, request_url)

            if r.status >= 400:
                _log_provider_error(r.status, r.headers, response_data)
                retry_headers = {k: v for k, v in r.headers.items() if k.lower() in ('retry-after', 'retry-after-ms')}
                await publish_model_provider_request_failed(
                    request,
                    actor=user,
                    provider='openai-compatible',
                    base_url=url,
                    api_key=key,
                    status=r.status,
                    requested_model=payload.get('model'),
                    upstream_error=response_data,
                )
                if isinstance(response_data, (dict, list)):
                    return JSONResponse(status_code=r.status, content=response_data, headers=retry_headers)
                else:
                    return PlainTextResponse(status_code=r.status, content=response_data, headers=retry_headers)

            return response_data

    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=r.status if r else 500,
            detail=ERROR_MESSAGES.SERVER_CONNECTION_ERROR,
        )
    finally:
        if not streaming:
            await cleanup_response(r)
