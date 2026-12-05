import asyncio
import json
import logging
import random
import sys
import time
import uuid
from typing import Any, Optional

from aiocache import cached
from fastapi import HTTPException, Request, status
from weai.env import BYPASS_MODEL_ACCESS_CONTROL, GLOBAL_LOG_LEVEL, REDIS_KEY_PREFIX
from weai.models.users import UserModel
from weai.routers.openai.completions import (
    generate_chat_completion as generate_openai_chat_completion,
)
import weai.socket.server as _socket_server
from weai.socket.emitter import get_event_call, get_event_emitter
from weai.utils.chat_id import get_temporary_chat_session_id
from weai.utils.json_codec import JSONCodec
from weai.utils.models import check_model_access, get_all_models
from starlette.responses import JSONResponse, Response, StreamingResponse

logging.basicConfig(stream=sys.stdout, level=GLOBAL_LOG_LEVEL)
log = logging.getLogger(__name__)


TEMPORARY_CHAT_TTL = 24 * 60 * 60
_temporary_chat_owners: dict[str, tuple[float, dict]] = {}


def _temporary_chat_key(chat_id):
    return f'{REDIS_KEY_PREFIX}:chat:{chat_id}:session'


async def get_temporary_chat(redis, chat_id):
    if redis is not None:
        value = await redis.get(_temporary_chat_key(chat_id))
        return json.loads(value) if value else None
    expiry, owner = _temporary_chat_owners.get(chat_id, (0, None))
    if expiry <= time.monotonic():
        _temporary_chat_owners.pop(chat_id, None)
        return None
    return owner


async def register_temporary_chat_session(redis, chat_id, user_id, session_id, session_owner, *, create=False):
    """Only an authenticated live socket can create or reattach its user's chat."""
    origin = get_temporary_chat_session_id(chat_id)
    if not origin or not session_id or session_owner != user_id:
        return False
    owner = await get_temporary_chat(redis, chat_id)
    if owner is None:
        if not create or origin != session_id:
            return False
    elif owner['user_id'] != user_id:
        return False

    value = {'user_id': user_id, 'session_id': session_id}
    if redis is not None:
        encoded = json.dumps(value, sort_keys=True)
        if owner is None:
            return bool(
                await redis.set(_temporary_chat_key(chat_id), encoded, nx=True, ex=TEMPORARY_CHAT_TTL)
            ) or await register_temporary_chat_session(redis, chat_id, user_id, session_id, session_owner)
        # An expired/replaced record must not be overwritten after the ownership check.
        return bool(
            await redis.eval(
                "if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end "
                "redis.call('set', KEYS[1], ARGV[2], 'EX', ARGV[3]); return 1",
                1,
                _temporary_chat_key(chat_id),
                json.dumps(owner, sort_keys=True),
                encoded,
                TEMPORARY_CHAT_TTL,
            )
        )
    now = time.monotonic()
    for key, (expiry, _) in list(_temporary_chat_owners.items()):
        if expiry <= now:
            _temporary_chat_owners.pop(key, None)
    _temporary_chat_owners[chat_id] = (now + TEMPORARY_CHAT_TTL, value)
    return True


# When the question has been asked, let silence not be the
# answer. But if the answer must wait, let it come honest.
async def generate_direct_chat_completion(
    request: Request,
    form_data: dict,
    user: Any,
    models: dict,
):
    log.info('generate_direct_chat_completion')

    metadata = form_data.pop('metadata', {})

    user_id = metadata.get('user_id')
    session_id = metadata.get('session_id')
    request_id = str(uuid.uuid4())  # Generate a unique request ID

    event_caller = await get_event_call(metadata)
    if event_caller is None:
        raise Exception(
            'Direct connection requires an active WebSocket session; '
            'cannot generate completion in this context (e.g. background task).'
        )

    channel = f'{user_id}:{session_id}:{request_id}'
    logging.info('WebSocket channel: %s', channel)

    if form_data.get('stream'):
        queue = asyncio.Queue()
        _socket_server.EVENT_QUEUES[channel] = queue

        # Start processing chat completion in background
        try:
            res = await event_caller(
                {
                    'type': 'request:chat:completion',
                    'data': {
                        'form_data': form_data,
                        'model': models[form_data['model']],
                        'channel': channel,
                        'session_id': session_id,
                    },
                }
            )

            log.info('res: %s', res)

            status = res.get('status', False)
        except BaseException:
            _socket_server.EVENT_QUEUES.pop(channel, None)
            raise

        if status:
            # Define a generator to stream responses
            async def event_generator():
                try:
                    while True:
                        data = await queue.get()  # Wait for new messages
                        if isinstance(data, dict):
                            if 'done' in data and data['done']:
                                break  # Stop streaming when 'done' is received

                            yield f'data: {JSONCodec.dumps(data)}\n\n'
                        elif isinstance(data, str):
                            if 'data:' in data:
                                yield f'{data}\n\n'
                            else:
                                yield f'data: {data}\n\n'
                except Exception as e:
                    log.debug('Error in event generator: %s', e)
                    pass
                finally:
                    _socket_server.EVENT_QUEUES.pop(channel, None)

            # Define a background task to run the event generator
            async def background():
                _socket_server.EVENT_QUEUES.pop(channel, None)

            # Return the streaming response
            return StreamingResponse(event_generator(), media_type='text/event-stream', background=background)
        else:
            _socket_server.EVENT_QUEUES.pop(channel, None)
            raise Exception(str(res))
    else:
        res = await event_caller(
            {
                'type': 'request:chat:completion',
                'data': {
                    'form_data': form_data,
                    'model': models[form_data['model']],
                    'channel': channel,
                    'session_id': session_id,
                },
            }
        )

        if 'error' in res and res['error']:
            raise Exception(res['error'])

        return res


async def generate_chat_completion(
    request: Request,
    form_data: dict,
    user: Any,
    bypass_filter: bool = False,
    bypass_system_prompt: bool = False,
):
    log.debug('generate_chat_completion: %s', form_data)
    if BYPASS_MODEL_ACCESS_CONTROL:
        bypass_filter = True

    # Propagate bypass_filter and bypass_system_prompt via request.state so that
    # downstream route handlers can read them without exposing
    # them as query parameters.
    request.state.bypass_filter = bypass_filter
    request.state.bypass_system_prompt = bypass_system_prompt

    if hasattr(request.state, 'metadata'):
        if 'metadata' not in form_data:
            form_data['metadata'] = request.state.metadata
        else:
            form_data['metadata'] = {
                **form_data['metadata'],
                **request.state.metadata,
            }

    from weai.model_routing.tier_service import authorize_model, is_tier_group

    model_id = form_data.get('model')
    if user.role != 'admin' or is_tier_group(model_id):
        await authorize_model(user, model_id)
        return await generate_openai_chat_completion(request, form_data, user=user)

    if getattr(request.state, 'direct', False) and hasattr(request.state, 'model'):
        # Merge the direct connection model into server models so that
        # task functions (title, tags, etc.) can resolve a server-side
        # task model while still having the direct model available.
        # dict(...items()) is one HGETALL on a Redis-backed pool; ``{**pool}``
        # would issue HKEYS plus one HGET per model.
        models = {
            **dict(request.app.state.MODELS.items()),
            request.state.model['id']: request.state.model,
        }
        log.debug('direct connection to model: %s', request.state.model['id'])
    else:
        models = request.app.state.MODELS

    model_id = form_data['model']
    # Single lookup — membership check plus getitem would be two Redis
    # round trips on a Redis-backed model pool.
    model = models.get(model_id)
    if model is None:
        raise Exception('Model not found')
    if model.get('owned_by') == 'ollama':
        raise HTTPException(status_code=400, detail='Ollama models are not supported.')

    if getattr(request.state, 'direct', False) and model_id == getattr(request.state, 'model', {}).get('id'):
        return await generate_direct_chat_completion(request, form_data, user=user, models=models)
    else:
        # Check if user has access to the model
        if not bypass_filter and user.role == 'user':
            try:
                await check_model_access(user, model)
            except Exception as e:
                raise e

        # Arena model — sub-model was already resolved by process_chat_payload.
        # Inject selected_model_id into the response for the frontend.
        metadata = form_data.get('metadata', {})
        selected_model_id = metadata.pop('selected_model_id', None)
        # Also clear from request.state.metadata to prevent the merge at
        # lines 177-179 from re-adding it on the recursive call.
        if hasattr(request.state, 'metadata'):
            request.state.metadata.pop('selected_model_id', None)

        # Fallback: if generate_chat_completion is called with an arena model
        # from a path that did NOT go through process_chat_payload (e.g.,
        # background tasks for title/follow-up/tags generation), resolve now.
        if not selected_model_id and model.get('owned_by') == 'arena':
            model_ids = model.get('info', {}).get('meta', {}).get('model_ids')
            filter_mode = model.get('info', {}).get('meta', {}).get('filter_mode')
            if model_ids and filter_mode == 'exclude':
                model_ids = [
                    available_model['id']
                    for available_model in list(request.app.state.MODELS.values())
                    if available_model.get('owned_by') != 'arena' and available_model['id'] not in model_ids
                ]

            if isinstance(model_ids, list) and model_ids:
                selected_model_id = random.choice(model_ids)
            else:
                model_ids = [
                    available_model['id']
                    for available_model in list(request.app.state.MODELS.values())
                    if available_model.get('owned_by') != 'arena'
                ]
                selected_model_id = random.choice(model_ids)

            form_data['model'] = selected_model_id

            # bypass_filter recursion below skips the line-200 check; gate the resolved model here.
            if not bypass_filter and user.role == 'user':
                selected_model = request.app.state.MODELS.get(selected_model_id)
                if selected_model:
                    await check_model_access(user, selected_model)

        if selected_model_id:
            if form_data.get('stream') == True:

                async def stream_wrapper(stream):
                    yield f'data: {JSONCodec.dumps({"selected_model_id": selected_model_id})}\n\n'
                    async for chunk in stream:
                        yield chunk

                response = await generate_chat_completion(
                    request,
                    form_data,
                    user,
                    bypass_filter=True,
                    bypass_system_prompt=bypass_system_prompt,
                )
                # Upstream errors come back as a response object.
                if not isinstance(response, StreamingResponse):
                    return response
                return StreamingResponse(
                    stream_wrapper(response.body_iterator),
                    media_type='text/event-stream',
                    background=response.background,
                )
            else:
                response = await generate_chat_completion(
                    request,
                    form_data,
                    user,
                    bypass_filter=True,
                    bypass_system_prompt=bypass_system_prompt,
                )
                if not isinstance(response, dict):
                    return response
                return {**response, 'selected_model_id': selected_model_id}

        return await generate_openai_chat_completion(
            request=request,
            form_data=form_data,
            user=user,
        )


chat_completion = generate_chat_completion


async def chat_completed(request: Request, form_data: dict, user: Any):
    from weai.model_routing.tier_service import authorize_model, is_tier_group, normalize_group_id, virtual_model

    model_id = form_data.get('model')
    await authorize_model(user, model_id)
    if is_tier_group(model_id):
        canonical_id = normalize_group_id(model_id)
        models = {model_id: virtual_model(canonical_id), canonical_id: virtual_model(canonical_id)}
    else:
        if not request.app.state.MODELS:
            await get_all_models(request, user=user)

        if getattr(request.state, 'direct', False) and hasattr(request.state, 'model'):
            models = {
                **dict(request.app.state.MODELS.items()),
                request.state.model['id']: request.state.model,
            }
        else:
            models = request.app.state.MODELS

    data = form_data

    if not data.get('id'):
        raise Exception('Missing message id')

    model_id = data['model']
    if model_id not in models:
        raise Exception('Model not found')

    return data
