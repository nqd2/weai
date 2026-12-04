from typing import Any, Literal
from uuid import uuid4

from fastapi import HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from weai.constants import ERROR_MESSAGES
from weai.models.chats.repository import Chats
from weai.models.config import Config
from weai.models.users import Users
from weai.socket.emitter import get_event_emitter
from weai.utils.ask_user import normalize_ask_user_request
from weai.utils.json_codec import JSONCodec


class ResolveToolCallForm(BaseModel):
    call_id: str
    action: Literal['approve', 'reject', 'answer']
    answers: Any | None = None
    reason: str | None = None
    timed_out: bool = False


def _validated_user_answers(raw_arguments: Any, answers: Any) -> dict:
    if not isinstance(answers, dict):
        raise HTTPException(status_code=400, detail='Answers must be keyed by question id.')
    try:
        arguments = raw_arguments
        for _ in range(2):
            if isinstance(arguments, str):
                arguments = JSONCodec.loads(arguments)
        request = normalize_ask_user_request(arguments)
    except (TypeError, ValueError, JSONCodec.JSONDecodeError) as exc:
        raise HTTPException(status_code=409, detail='Saved user question is invalid.') from exc
    questions = request['questions']
    if set(answers) != {question['id'] for question in questions}:
        raise HTTPException(status_code=400, detail='Answer every question exactly once.')
    validated = {}
    for question in questions:
        answer = answers[question['id']]
        if not isinstance(answer, dict):
            raise HTTPException(status_code=400, detail='Invalid user answer.')
        if answer.get('type') == 'option':
            index = answer.get('option_index')
            options = question['options']
            if (
                type(index) is not int or not 0 <= index < len(options)
                or answer.get('label') != options[index]['label']
                or answer.get('description') != options[index]['description']
            ):
                raise HTTPException(status_code=400, detail='Selected option does not match the question.')
            validated[question['id']] = {
                'type': 'option', 'option_index': index, **options[index],
            }
        elif answer.get('type') == 'other' and question['allow_other']:
            text = answer.get('text')
            if not isinstance(text, str) or not text.strip() or len(text) > 2000:
                raise HTTPException(status_code=400, detail='Free-form answer must be 1–2000 characters.')
            validated[question['id']] = {'type': 'other', 'text': text.strip()}
        else:
            raise HTTPException(status_code=400, detail='Invalid user answer type.')
    return validated


def pending_tool_calls(output):
    result_ids = {item.get('call_id') for item in output if item.get('type') == 'function_call_output'}
    return [
        item
        for item in output
        if item.get('type') == 'function_call'
        and (item.get('call_id') or item.get('id')) not in result_ids
        and item.get('status') in {'pending', 'queued', 'requires_approval', 'in_progress'}
    ]


def tool_continuation():
    return {
        'type': 'message',
        'id': f'msg_{uuid4().hex}',
        'status': 'in_progress',
        'role': 'assistant',
        'content': [{'type': 'output_text', 'text': ''}],
    }


async def complete_tool_call(chat_id, message_id, call, result, *, output_filter=None):
    async with Chats.edit_message_output(chat_id, message_id) as message:
        if not message:
            raise HTTPException(status_code=404, detail=ERROR_MESSAGES.NOT_FOUND)
        output = message.get('output') or []
        saved = next((item for item in pending_tool_calls(output) if item.get('call_id') == call['call_id']), None)
        if saved is None or saved.get('status') != 'in_progress':
            raise HTTPException(status_code=409, detail='Tool call is no longer running.')
        saved.update(call)
        output.append(result)
        if output_filter:
            output = output_filter(output)
            message['output'] = output
        pending = pending_tool_calls(output)
        if result.get('status') == 'incomplete':
            message['done'] = True
        elif not pending:
            # Only the transaction completing the last call may start the model again.
            output.append(tool_continuation())
        else:
            next_approval = next((item for item in pending if not item.get('approved')), None)
            if next_approval is not None:
                next_approval['status'] = 'pending'
        return output


async def _build_gworkspace_batch_preview(
    tool: dict,
    item: dict,
    metadata: dict,
    chat_id: str,
    *,
    cli_risk_assessment,
) -> dict | None:
    """Build a bounded preview of pending Google Workspace mutations and batch files."""
    import hashlib
    from pathlib import PurePosixPath

    raw_args = item.get('arguments')
    if isinstance(raw_args, str):
        try:
            parsed = JSONCodec.loads(raw_args)
        except Exception:
            return None
    elif isinstance(raw_args, dict):
        parsed = raw_args
    else:
        return None
    if not isinstance(parsed, dict):
        return None

    cli = str(tool.get('google_workspace_cli') or '')
    namespace = str(tool.get('google_workspace_namespace') or 'mutate')
    command = str(parsed.get('command') or '').strip()
    args_list = [str(x) for x in (parsed.get('args') or [])] if isinstance(parsed.get('args'), list) else []
    risk_level, risk_warning = cli_risk_assessment(cli, namespace, command, args_list)

    batch_file = None
    for idx, tok in enumerate(args_list):
        if tok in {'-f', '--file', '--body-file'} and idx + 1 < len(args_list):
            batch_file = args_list[idx + 1]
            break
        if tok.startswith(('--file=', '--body-file=')):
            batch_file = tok.split('=', 1)[1]
            break

    preview: dict[str, Any] = {
        'cli': cli,
        'command': command,
        'risk_level': risk_level,
        'destructive': risk_level == 'high',
    }
    if risk_warning:
        preview['warning'] = risk_warning

    user_id = metadata.get('user_id')
    if batch_file and user_id and chat_id:
        rel = PurePosixPath(batch_file)
        if not rel.is_absolute() and '..' not in rel.parts and '\\' not in batch_file and rel.parts[:1] == ('work',):
            preview['file'] = batch_file
            try:
                from weai.agent_runtime.sandbox import SandboxClient

                workspace_id = hashlib.sha256(f'{user_id}:{chat_id}'.encode()).hexdigest()
                read_res = await SandboxClient().fs_read(workspace_id, batch_file, raw_text=True, max_chars=4_000)
                content = read_res.get('content')
                if isinstance(content, str):
                    preview['raw_preview'] = content[:4_000]
                    try:
                        ops = JSONCodec.loads(content)
                    except Exception:
                        ops = None
                    if isinstance(ops, list):
                        preview['operation_count'] = len(ops)
                        ranges = [
                            str(op.get('range'))
                            for op in ops
                            if isinstance(op, dict) and op.get('range')
                        ]
                        if ranges:
                            preview['ranges'] = ranges[:20]
                        if any(
                            isinstance(op, dict) and op.get('op') == 'clear'
                            for op in ops
                        ):
                            preview['destructive'] = True
            except Exception:
                preview['read_error'] = 'Preview file unavailable from sandbox'

    return preview if (batch_file or risk_level == 'high') else None


async def pause_for_tool_approval(
    chat_id: str, message_id: str, output: list[dict], form_data: dict, metadata: dict
) -> None:
    """Persist the ordered approval queue and notify the active chat session."""
    from weai.utils.chat_runtime.resource_execution import ResourceAnswerGate, resource_task_state_metadata
    from weai.utils.chat_runtime.tool_execution import requires_mcp_tool_confirmation

    result_call_ids = {
        item.get('call_id') for item in output if item.get('type') == 'function_call_output' and item.get('call_id')
    }
    from weai.utils.mcp.google_workspace_policy import cli_risk_assessment, issue_proposal, valid_proposal
    from weai.integrations.google_workspace import get_google_workspace_service
    workspace_binding = None
    for item in output:
        tool = (metadata.get('tools') or {}).get(item.get('name'), {})
        if (item.get('type') != 'function_call' or not tool.get('google_workspace_service')
                or (item.get('call_id') or item.get('id')) in result_call_ids
                or item.get('status') == 'rejected'):
            continue
        if valid_proposal(metadata.get('user_id'), chat_id, message_id, item):
            continue
        if item.get('workspace_proposal'):
            raise HTTPException(status_code=409, detail='Workspace request changed or expired; regenerate it')
        if workspace_binding is None:
            workspace_binding = await get_google_workspace_service().get_access_token(metadata.get('user_id'))
        item['workspace_target'] = {
            'url': tool.get('mcp_url'), 'service': tool['google_workspace_service'],
            'connection_id': workspace_binding['connection_id'], 'generation': workspace_binding['generation'],
        }
        if tool.get('type') == 'gworkspace' and tool.get('google_workspace_namespace') == 'mutate':
            batch_preview = await _build_gworkspace_batch_preview(
                tool, item, metadata, chat_id, cli_risk_assessment=cli_risk_assessment
            )
            if batch_preview is not None:
                item['workspace_batch_preview'] = batch_preview
        item['workspace_proposal'] = issue_proposal(metadata.get('user_id'), chat_id, message_id, item)
    has_pending_approval = False
    for item in output:
        if item.get('type') == 'function_call' and not item.get('call_id') and item.get('id'):
            item['call_id'] = item['id']

        if (
            item.get('type') == 'function_call'
            and item.get('call_id')
            and item.get('call_id') not in result_call_ids
            and item.get('status') != 'rejected'
        ):
            tool = (metadata.get('tools') or {}).get(item.get('name'), {})
            if requires_mcp_tool_confirmation(item.get('name', ''), tool):
                item['requires_approval'] = True
            if not has_pending_approval:
                item['status'] = 'pending'
                has_pending_approval = True
            elif item.get('status') in {'in_progress', 'completed'}:
                item['status'] = 'queued'

    persisted_output = ResourceAnswerGate(metadata).present(output)
    await Chats.upsert_message_to_chat_by_id_and_message_id(
        chat_id,
        message_id,
        {
            'done': False,
            'output': persisted_output,
            'meta': {
                **(metadata.get('tool_approval') or {}),
                **resource_task_state_metadata(metadata),
                'session_id': metadata.get('session_id'),
                'tool_ids': metadata.get('tool_ids') or [],
                'skill_ids': metadata.get('skill_ids') or [],
                'terminal_id': metadata.get('terminal_id'),
                'tool_servers': metadata.get('tool_servers'),
                'filter_ids': metadata.get('filter_ids') or [],
                'features': metadata.get('features') or {},
                'variables': metadata.get('variables') or {},
                'files': metadata.get('files') or [],
                'params': metadata.get('params') or {},
            },
        },
        touch=False,
    )
    event_emitter = await get_event_emitter(metadata, update_db=False)
    if event_emitter:
        await event_emitter({'type': 'chat:active', 'data': {'active': True}})


async def resolve_tool_call_output(
    chat_id: str,
    message_id: str,
    form_data: ResolveToolCallForm,
    user,
    db: AsyncSession | None = None,
) -> dict:
    chat = await Chats.get_accessible_chat_by_id(chat_id, user, db=db, permission='write')
    if not chat:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    from weai.integrations.google_workspace import official_google_service, get_google_workspace_service
    workspace_targets = []
    for connection in (await Config.get('tool_server.connections', []) or []) if form_data.action == 'approve' else []:
        if service := official_google_service(connection):
            workspace_targets.append((str((connection.get('info') or {}).get('id', '')), connection['url'], service))
    workspace_binding = None
    if form_data.action == 'approve' and workspace_targets:
        # Resolve before acquiring the message lock; the credential authority
        # owns its own transaction and current-principal checks.
        try:
            workspace_binding = await get_google_workspace_service().get_access_token(user.id)
        except Exception:
            pass

    async with Chats.edit_message_output(chat_id, message_id) as message:
        if not message:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

        if (message.get('user_id') or chat.user_id) != user.id:
            raise HTTPException(status_code=403, detail=ERROR_MESSAGES.ACCESS_PROHIBITED)

        output = message.get('output') or []
        if not isinstance(output, list):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Message has no resolvable output.')

        function_call = next(
            (
                item
                for item in output
                if item.get('type') == 'function_call' and (item.get('call_id') or item.get('id')) == form_data.call_id
            ),
            None,
        )
        if not function_call:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Tool call not found.')
        function_call.setdefault('call_id', form_data.call_id)
        tool_name = function_call.get('name')
        if tool_name == 'ask_user' and form_data.timed_out:
            raise HTTPException(status_code=400, detail='Saved user questions do not expire automatically.')
        validated_answers = (
            _validated_user_answers(function_call.get('arguments'), form_data.answers)
            if tool_name == 'ask_user' and form_data.action == 'answer'
            else None
        )

        resolved_output = next(
            (
                item for item in output
                if item.get('type') == 'function_call_output' and item.get('call_id') == form_data.call_id
            ),
            None,
        )
        if resolved_output and tool_name == 'ask_user' and form_data.action == 'answer':
            try:
                previous = JSONCodec.loads(resolved_output['output'][0]['text'])
            except (KeyError, IndexError, TypeError, JSONCodec.JSONDecodeError):
                previous = None
            if previous == {'status': 'answered', 'answers': validated_answers}:
                return {'chat': chat, 'output': output, 'resume': None}
            raise HTTPException(status_code=409, detail='User question was answered differently.')
        if resolved_output and tool_name == 'ask_user' and form_data.action == 'reject':
            if function_call.get('status') == 'rejected' and resolved_output.get('status') == 'rejected':
                return {'chat': chat, 'output': output, 'resume': None}
            raise HTTPException(status_code=409, detail='User question was already answered.')

        if (
            resolved_output is not None
            or function_call.get('status') not in {'pending', 'queued', 'requires_approval'}
            or function_call.get('approved') is True
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='Tool call has already been resolved.')

        active = any(
            item.get('approved') is True or item.get('status') == 'in_progress' for item in pending_tool_calls(output)
        )

        if form_data.action == 'approve':
            if tool_name == 'ask_user':
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail='ask_user requires an answer or deny.'
                )
            function_call['status'] = 'queued'
            function_call['approved'] = True
            # Only this authenticated endpoint can mint a receipt accepted by
            # official Workspace tools; a model/browser supplied boolean cannot.
            from weai.utils.mcp.google_workspace_policy import issue_approval
            if function_call.get('workspace_target'):
                from weai.utils.mcp.google_workspace_policy import valid_proposal
                target = function_call['workspace_target']
                if not valid_proposal(user.id, chat_id, message_id, function_call):
                    raise HTTPException(status_code=409, detail='Workspace request changed or expired; regenerate it')
                if not workspace_binding or any(target.get(key) != workspace_binding[key] for key in ('connection_id', 'generation')):
                    raise HTTPException(status_code=409, detail='Workspace connection changed; regenerate the request')
                if not any(url == target.get('url') and service == target.get('service') for _, url, service in workspace_targets):
                    raise HTTPException(status_code=409, detail='Workspace destination changed; regenerate the request')
            function_call['workspace_approval'] = issue_approval(user.id, chat_id, message_id, function_call)
        elif form_data.action == 'reject':
            function_call['status'] = 'rejected'
            clean_reason = (form_data.reason or '').strip()[:500]
            rejection_text = (
                f'Error: tool call rejected by user. User instruction: {clean_reason}'
                if clean_reason
                else 'Error: tool call rejected by user.'
            )
            output.append(
                {
                    'type': 'function_call_output',
                    'id': f'fco_{form_data.call_id}',
                    'call_id': form_data.call_id,
                    'output': [{'type': 'input_text', 'text': rejection_text}],
                    'status': 'rejected',
                }
            )
        else:
            if tool_name != 'ask_user':
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail='Tool call does not accept answers.'
                )
            if validated_answers is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail='Answers are required for ask_user.'
                )
            function_call['status'] = 'completed'
            answer_payload = {'status': 'answered', 'answers': validated_answers}
            output.append(
                {
                    'type': 'function_call_output',
                    'id': f'fco_{form_data.call_id}',
                    'call_id': form_data.call_id,
                    'output': [{'type': 'input_text', 'text': JSONCodec.dumps(answer_payload)}],
                    'status': 'completed',
                }
            )

        message['done'] = False
        pending = pending_tool_calls(output)
        resume = None
        if not active:
            if form_data.action == 'approve':
                resume = 'tools'
            elif not pending:
                output.append(tool_continuation())
                resume = 'model'
            else:
                pending[0]['status'] = 'pending'

    event_emitter = await get_event_emitter(
        {
            'user_id': user.id,
            'chat_id': chat_id,
            'message_id': message_id,
        },
        update_db=False,
    )
    if event_emitter:
        await event_emitter({'type': 'chat:completion', 'data': {'output': output}})

    return {'chat': chat, 'output': output, 'resume': resume}


async def build_tool_approval_resume_payload(chat_id: str, message_id: str, chat=None) -> dict:
    chat = chat or await Chats.get_chat_by_id(chat_id)
    if not chat:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    assistant_message = await Chats.get_message_by_id_and_message_id(chat_id, message_id)
    if not assistant_message:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)

    user_message_id = assistant_message.get('parentId')
    user_message = await Chats.get_message_by_id_and_message_id(chat_id, user_message_id) if user_message_id else None
    if not user_message:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='Tool call parent message is missing.')

    chat_data = chat.chat or {}
    message_meta = assistant_message.get('meta') if isinstance(assistant_message.get('meta'), dict) else {}
    chat_params = chat_data.get('params') if isinstance(chat_data.get('params'), dict) else {}
    if (assistant_message.get('user_id') or chat.user_id) != chat.user_id:
        chat_params = {}
    params = {
        **chat_params,
        **(message_meta.get('params') if isinstance(message_meta.get('params'), dict) else {}),
    }
    current_approval_mode = chat_params.get('tool_approval_mode')
    if current_approval_mode in {'ask', 'full'}:
        params['tool_approval_mode'] = current_approval_mode
    if 'tool_approval_mode' not in params:
        params['tool_approval_mode'] = 'ask'

    model_id = assistant_message.get('model') or next(iter(chat_data.get('models') or []), None)
    if not model_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='Tool call message model is missing.')

    messages = []
    system_prompt = params.get('system')
    if not system_prompt:
        # Mirror the chat UI's system prompt fallback
        user = await Users.get_user_by_id(assistant_message.get('user_id') or chat.user_id)
        ui_settings = (user.settings.ui if user and user.settings else None) or {}
        system_prompt = ui_settings.get('system')
        if system_prompt is None:
            default_interface_settings = await Config.get('ui.default_interface_settings') or {}
            system_prompt = default_interface_settings.get('system')
    if system_prompt:
        messages.append({'role': 'system', 'content': system_prompt})

    return {
        'stream': params.get('stream_response', True),
        'model': model_id,
        'messages': messages,
        'params': params,
        'files': message_meta.get('files') if 'files' in message_meta else chat_data.get('files'),
        'filter_ids': message_meta.get('filter_ids') or None,
        'tool_ids': message_meta.get('tool_ids') or None,
        'skill_ids': message_meta.get('skill_ids') or None,
        'terminal_id': message_meta.get('terminal_id') or None,
        'tool_servers': message_meta.get('tool_servers') or None,
        'features': message_meta.get('features') or {},
        'variables': message_meta.get('variables') or {},
        'chat_variables': chat.variables if (assistant_message.get('user_id') or chat.user_id) == chat.user_id else {},
        'session_id': message_meta.get('session_id'),
        'chat_id': chat_id,
        'id': message_id,
        'parent_id': user_message.get('parentId'),
        'user_message': user_message,
        'assistant_message_id': message_id,
    }
