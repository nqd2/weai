"""Legacy `<code_interpreter>` sandbox/Jupyter execution loop."""

from __future__ import annotations

import logging
import re
import textwrap
from uuid import uuid4

from starlette.responses import StreamingResponse

from weai.config.webui_chat import CODE_INTERPRETER_BLOCKED_MODULES
from weai.models.config import Config
from weai.utils.audit import log_model_usage
from weai.utils.chat import generate_chat_completion
from weai.utils.chat_runtime.messages import (
    get_reasoning_format,
    normalize_messages_for_model,
    strip_tool_images,
)
from weai.utils.chat_runtime.stream_state import (
    StreamExecutionState,
    get_stream_message_error_content,
    output_id,
)
from weai.utils.code_interpreter import execute_code_jupyter
from weai.utils.files import get_image_url_from_base64
from weai.utils.message_tree import convert_output_to_messages
from weai.utils.text_utils import get_response_error_detail
from weai.utils.sanitize import sanitize_code

log = logging.getLogger(__name__)


def build_restricted_import_prelude(blocked_modules: list[str] | tuple[str, ...] | set[str]) -> str:
    """Build the Python import-restriction prelude injected into legacy sandbox code."""
    return textwrap.dedent(f"""
        import builtins

        BLOCKED_MODULES = {blocked_modules}

        _real_import = builtins.__import__
        def restricted_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name.split('.')[0] in BLOCKED_MODULES:
                importer_name = globals.get('__name__') if globals else None
                if importer_name == '__main__':
                    raise ImportError(
                        f"Direct import of module {{name}} is restricted."
                    )
            return _real_import(name, globals, locals, fromlist, level)

        builtins.__import__ = restricted_import
    """)


async def _replace_inline_base64_images(
    text: str,
    request,
    metadata: dict,
    user,
    *,
    skip_empty_url: bool = False,
) -> str:
    lines = text.split('\n')
    for idx, line in enumerate(lines):
        if re.match(r'data:image/\w+;base64', line):
            image_url = await get_image_url_from_base64(request, line, metadata, user)
            if not skip_empty_url or image_url:
                lines[idx] = f'![Output Image]({image_url})'
    return '\n'.join(lines)


async def run_code_interpreter_loop(
    state: StreamExecutionState,
    messages: list[dict],
    stream_body_handler,
) -> None:
    """Execute legacy `<code_interpreter>` blocks via Pyodide or Jupyter and continue streaming."""
    max_retries = 5
    retries = 0

    while state.output and state.output[-1].get('type') == 'weai:code_interpreter' and retries < max_retries:
        await state.event_emitter({'type': 'chat:completion', 'data': {'output': state.full_output()}})

        retries += 1
        log.debug('Attempt count: %s', retries)

        ci_item = state.output[-1]
        ci_output: object = ''
        try:
            if ci_item.get('attributes', {}).get('type') == 'code':
                code = sanitize_code(ci_item.get('code', ''))

                if CODE_INTERPRETER_BLOCKED_MODULES:
                    code = build_restricted_import_prelude(CODE_INTERPRETER_BLOCKED_MODULES) + '\n' + code

                ci_engine = await Config.get('code_interpreter.engine')
                if ci_engine == 'pyodide':
                    ci_output = await state.event_caller(
                        {
                            'type': 'execute:python',
                            'data': {
                                'id': str(uuid4()),
                                'code': code,
                                'session_id': state.metadata.get('session_id', None),
                                'files': state.metadata.get('files', []),
                            },
                        }
                    )
                elif ci_engine == 'jupyter':
                    auth_mode = await Config.get('code_interpreter.jupyter.auth')
                    ci_output = await execute_code_jupyter(
                        await Config.get('code_interpreter.jupyter.url'),
                        code,
                        await Config.get('code_interpreter.jupyter.auth_token') if auth_mode == 'token' else None,
                        await Config.get('code_interpreter.jupyter.auth_password') if auth_mode == 'password' else None,
                        await Config.get('code_interpreter.jupyter.timeout'),
                    )
                else:
                    ci_output = {'stdout': 'Code interpreter engine not configured.'}

                log.debug('Code interpreter output: %s', ci_output)

                if isinstance(ci_output, dict) and ci_output.get('error'):
                    ci_output = {'stderr': ci_output['error']}

                if isinstance(ci_output, dict):
                    stdout = ci_output.get('stdout', '')
                    if isinstance(stdout, str):
                        ci_output['stdout'] = await _replace_inline_base64_images(
                            stdout, state.request, state.metadata, state.user, skip_empty_url=True
                        )

                    result = ci_output.get('result', '')
                    if isinstance(result, str):
                        ci_output['result'] = await _replace_inline_base64_images(
                            result, state.request, state.metadata, state.user, skip_empty_url=False
                        )
        except Exception as e:
            ci_output = str(e)

        ci_item['output'] = ci_output
        ci_item['status'] = 'completed'

        state.output.append(
            {
                'type': 'message',
                'id': output_id('msg'),
                'status': 'in_progress',
                'role': 'assistant',
                'content': [{'type': 'output_text', 'text': ''}],
            }
        )

        await state.event_emitter({'type': 'chat:completion', 'data': {'output': state.full_output()}})

        try:
            new_form_data = {
                **state.form_data,
                'stream': True,
                'metadata': state.metadata,
                'messages': [
                    *messages,
                    *convert_output_to_messages(
                        strip_tool_images(state.output, state.model),
                        raw=True,
                        reasoning_format=get_reasoning_format(state.model),
                        flatten_tool_images=True,
                    ),
                ],
            }
            new_form_data = normalize_messages_for_model(new_form_data)

            if state.metadata.get('resource_execution_requested'):
                from weai.agent_runtime.execution.pipeline import ResourceRequestPipeline

                if not ResourceRequestPipeline.consume_model_call(state.metadata):
                    await state.emit_message_error(
                        'Resource task model-call budget is exhausted; the answer is incomplete.'
                    )
                    break

            res = await generate_chat_completion(
                state.request,
                new_form_data,
                state.user,
                bypass_system_prompt=True,
            )

            if isinstance(res, StreamingResponse):
                try:
                    await stream_body_handler(state, res, new_form_data)
                finally:
                    log_model_usage(state.request, state.user, state.form_data['model'], state.current_usage)
            elif getattr(res, 'status_code', 200) >= 400:
                await state.emit_message_error(get_stream_message_error_content(get_response_error_detail(res)))
                break
            else:
                break
        except Exception as e:
            error_content = get_stream_message_error_content(e)
            log.exception('Code interpreter continuation failed: %s', error_content)
            await state.emit_message_error(error_content)
            break
