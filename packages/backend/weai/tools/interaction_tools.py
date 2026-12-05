from __future__ import annotations

import logging
from typing import Literal, Optional

from fastapi import Request

from weai.utils.json_codec import JSONCodec
from weai.utils.notifications import notify_target

log = logging.getLogger(__name__)


async def read_agent_artifact(
    artifact_id: str,
    offset: int = 0,
    length: int = 24000,
    __user__: dict | None = None,
) -> str:
    """Read a bounded byte range from a large tool result stored for your account.

    :param artifact_id: Artifact ID shown in a truncated tool result
    :param offset: Zero-based byte offset to continue reading from
    :param length: Number of bytes to read, up to 65536
    :return: The requested text section and the next offset when more content remains
    """
    owner_id = (__user__ or {}).get('id')
    if not owner_id:
        return JSONCodec.dumps({'error': 'User context not available'})
    try:
        from weai.agent_runtime.runtime import AgentRuntime

        artifact_store = AgentRuntime.configured().artifact_store
        if artifact_store is None:
            return JSONCodec.dumps({'error': 'Artifact storage is unavailable'})
        artifact = await artifact_store.repository.get_artifact(artifact_id, owner_id=str(owner_id))
        if artifact is None:
            return JSONCodec.dumps({'error': 'Artifact not found'})
        offset = max(0, int(offset))
        length = min(65_536, max(1, int(length)))
        content, start_offset, end_offset, size_bytes = await artifact_store.read_text_range(
            str(owner_id), artifact_id, offset=offset, length=length
        )
        return JSONCodec.dumps(
            {
                'artifact_id': artifact.id,
                'filename': artifact.filename,
                'sha256': artifact.sha256,
                'size_bytes': size_bytes,
                'start_offset': start_offset,
                'end_offset': end_offset,
                'next_offset': end_offset if end_offset < size_bytes else None,
                'content': content,
            },
            ensure_ascii=False,
        )
    except Exception as error:
        log.exception('Unable to read agent artifact %s', artifact_id)
        return JSONCodec.dumps({'error': type(error).__name__})


async def notify(
    message: str,
    target: str = '',
    title: str = '',
    __request__: Request = None,
    __user__: dict = None,
) -> str:
    """
    Send a notification to the user's configured notification target.

    :param message: Notification body.
    :param target: Optional target id or name. Empty uses the default target.
    :param title: Optional notification title.
    """
    user_id = (__user__ or {}).get('id')
    if not user_id:
        return 'Notification failed: user not found.'

    app_name = getattr(getattr(__request__, 'app', None), 'state', None)
    app_name = getattr(app_name, 'WEAI_NAME', 'WeAI')
    try:
        result = await notify_target(user_id, message, target=target, title=title, app_name=app_name)
        return f'Notification sent to {result.get("target_id")}.'
    except Exception as e:
        return f'Notification failed: {e}'


async def ask_user(
    questions: list[dict],
    allow_other: bool = True,
    timeout_ms: int = 120_000,
    __event_call__: callable = None,
) -> str:
    """
    Ask the user clarifying questions before continuing.
    Use this when the next step depends on user intent, preference, or a tradeoff that cannot be inferred safely.

    :param questions: 1-3 question objects, each with id, header, question, and 2-3 options. Each option needs label and description.
        List the option you recommend first; the UI labels the first option Recommended.
    :param allow_other: Whether users may enter a free-form answer instead of choosing one of the options
    :param timeout_ms: Legacy display hint. Saved questions remain durable until answered or denied.
    :return: JSON with status and answers keyed by question id
    """
    try:
        if not isinstance(questions, list):
            raise ValueError('ask_user questions must be an array of question objects.')
        if not 1 <= len(questions) <= 3:
            raise ValueError('ask_user requires 1-3 questions.')

        normalized_questions = []
        seen_ids = set()
        for index, question in enumerate(questions):
            if not isinstance(question, dict):
                raise ValueError('Each question must be an object.')

            question_id = str(question.get('id') or '').strip()[:64]
            if not question_id:
                raise ValueError('Each question requires a non-empty id.')
            if question_id in seen_ids:
                raise ValueError(f'Duplicate question id: {question_id}')
            seen_ids.add(question_id)

            options = question.get('options')
            if not isinstance(options, list) or not 2 <= len(options) <= 3:
                raise ValueError('Each question requires 2-3 options.')

            normalized_options = []
            for option in options:
                if not isinstance(option, dict):
                    raise ValueError('Each option must be an object.')

                label = str(option.get('label') or '').strip()[:80]
                description = str(option.get('description') or '').strip()[:240]
                if not label or not description:
                    raise ValueError('Each option requires a label and description.')

                normalized_options.append(
                    {
                        'label': label,
                        'description': description,
                    }
                )

            question_text = str(question.get('question') or '').strip()[:500]
            if not question_text:
                raise ValueError('Each question requires question text.')

            normalized_questions.append(
                {
                    'id': question_id,
                    'header': str(question.get('header') or '').strip()[:48] or f'Question {index + 1}',
                    'question': question_text,
                    'options': normalized_options,
                    'allow_other': bool(question.get('allow_other', allow_other)),
                }
            )

        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not 60_000 <= timeout_ms <= 240_000:
            timeout_ms = 120_000

        if __event_call__ is None:
            return JSONCodec.dumps(
                {
                    'status': 'error',
                    'error': 'User input requires an active browser session with WebSocket connection.',
                },
                ensure_ascii=False,
            )

        output = await __event_call__(
            {
                'type': 'request:user_input',
                'data': {
                    'questions': normalized_questions,
                    'allow_other': allow_other,
                    'timeout_ms': timeout_ms,
                },
            }
        )

        if not isinstance(output, dict):
            return JSONCodec.dumps({'status': 'error', 'error': 'Invalid user input response.'}, ensure_ascii=False)
        if output.get('error'):
            return JSONCodec.dumps({'status': 'error', 'error': output.get('error')}, ensure_ascii=False)
        if output.get('status') == 'cancelled':
            return JSONCodec.dumps({'status': 'cancelled', 'answers': {}}, ensure_ascii=False)

        return JSONCodec.dumps(
            {
                'status': 'answered',
                'answers': output.get('answers', {}),
            },
            ensure_ascii=False,
        )
    except Exception as e:
        log.exception(f'ask_user error: {e}')
        return JSONCodec.dumps({'status': 'error', 'error': str(e)}, ensure_ascii=False)
