from __future__ import annotations

import logging
from typing import Optional

from fastapi import Request

from weai.documents.provenance import content_version, evidence_id
from weai.env import VIEW_FILE_DEFAULT_MAX_CHARS, VIEW_FILE_MAX_CHARS
from weai.models.groups import Groups
from weai.models.users import UserModel
from weai.tools.document_resources import _get_accessible_chat_files, _has_read_access_to_file
from weai.utils.json_codec import JSONCodec

log = logging.getLogger(__name__)


async def view_file(
    file_id: str,
    offset: int = 0,
    max_chars: int = VIEW_FILE_DEFAULT_MAX_CHARS,
    line_numbers: bool = False,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    __request__: Request = None,
    __user__: dict = None,
    __model_knowledge__: Optional[list[dict]] = None,
    __files__: list[dict] = None,
    __resource_scope_ids__: list[str] = None,
) -> str:
    """
    Get the content of a file by its ID. Supports pagination for large files.

    :param file_id: The ID of the file to retrieve
    :param offset: Character offset to start reading from (default: 0)
    :param max_chars: Maximum characters to return (a server-side hard cap applies)
    :param line_numbers: If true, prefix each line with its 1-indexed line number
    :param start_line: Optional 1-indexed start line (overrides offset/max_chars when set)
    :param end_line: Optional 1-indexed end line (inclusive; reads from line 1 if no start line is given)
    :return: JSON with the file's id, filename, content, and pagination metadata if truncated
    """
    if __request__ is None:
        return JSONCodec.dumps({'error': 'Request context not available'})

    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available'})

    # Coerce parameters from LLM tool calls (may come as strings)
    if isinstance(offset, str):
        try:
            offset = int(offset)
        except ValueError:
            offset = 0
    if isinstance(max_chars, str):
        try:
            max_chars = int(max_chars)
        except ValueError:
            max_chars = VIEW_FILE_DEFAULT_MAX_CHARS

    # Enforce hard cap
    max_chars = min(max(max_chars, 1), VIEW_FILE_MAX_CHARS)
    offset = max(offset, 0)

    try:
        from weai.agent_runtime.files import AgentFileContentStore
        from weai.models.files import Files

        file = await Files.get_file_by_id_without_content(file_id)
        if not file:
            return JSONCodec.dumps({'error': 'File not found'})

        if __resource_scope_ids__ is not None and str(file.id) not in {
            str(resource_id) for resource_id in __resource_scope_ids__
        }:
            return JSONCodec.dumps({'error': 'File is outside the scope of this task'})

        if not await _has_read_access_to_file(file, __user__, __model_knowledge__):
            return JSONCodec.dumps({'error': 'File not found'})

        file_content_store = AgentFileContentStore.configured()
        reference = await file_content_store.get_reference(file.id, owner_id=file.user_id)
        content = ''
        if reference is None:
            legacy_file = await Files.get_file_by_id(file_id)
            content = (legacy_file.data or {}).get('content', '') if legacy_file else ''
            if isinstance(content, str) and len(content.encode('utf-8')) > file_content_store.inline_threshold_bytes:
                reference = await file_content_store.migrate_file(file.id, owner_id=file.user_id)
        total_chars = reference.char_count if reference else len(content)
        revision = reference.sha256 if reference else content_version(content)

        # Line-based addressing (overrides char-based offset/max_chars)
        if start_line is not None or end_line is not None:
            total_lines = reference.line_count if reference else len(content.split('\n'))
            s = max(1, int(start_line or 1))
            e = min(total_lines, int(end_line) if end_line else s + 99)
            if s > total_lines:
                selected_rows = []
            elif reference:
                selected_rows = await file_content_store.read_lines(reference, s, e, max_chars=max_chars)
            else:
                all_lines = content.split('\n')
                source_start = sum(len(line) + 1 for line in all_lines[: s - 1])
                selected_rows = []
                source_cursor = source_start
                for line_number, line in enumerate(all_lines[s - 1 : e], start=s):
                    selected_rows.append((line_number, line, source_cursor, source_cursor + len(line)))
                    source_cursor += len(line) + 1

            rendered_lines = []
            bounded_rows = []
            remaining_chars = max_chars
            output_truncated = False
            for line_number, line, line_start, line_end in selected_rows:
                prefix = f'{line_number}: '
                rendered = prefix + line
                if len(rendered) > remaining_chars:
                    visible_line = line[: max(0, remaining_chars - len(prefix))]
                    rendered = (prefix + visible_line)[:remaining_chars]
                    bounded_rows.append((line_number, visible_line, line_start, line_start + len(visible_line)))
                    rendered_lines.append(rendered)
                    output_truncated = True
                    break
                bounded_rows.append((line_number, line, line_start, line_end))
                rendered_lines.append(rendered)
                remaining_chars -= len(rendered) + 1
                if remaining_chars <= 0:
                    output_truncated = line_number < e
                    break
            source_start = bounded_rows[0][2] if bounded_rows else 0
            source_end = bounded_rows[-1][3] if bounded_rows else source_start
            source_text = '\n'.join(item[1] for item in bounded_rows)
            sliced = '\n'.join(rendered_lines)
            is_truncated = e < total_lines or output_truncated or len(bounded_rows) < len(selected_rows)
            result = {
                'id': file.id,
                'filename': file.filename,
                'content': sliced,
                'revision': revision,
                'evidence_id': evidence_id(file.id, revision, source_start, source_end, source_text),
                'start_offset': source_start,
                'end_offset': source_end,
                'updated_at': file.updated_at,
                'created_at': file.created_at,
                'total_lines': total_lines,
                'showing_lines': (
                    f'{bounded_rows[0][0]}-{bounded_rows[-1][0]}' if bounded_rows else f'{s}-{e}'
                ),
            }
            if is_truncated:
                result['truncated'] = True
                result['next_start_line'] = (bounded_rows[-1][0] + 1) if bounded_rows else s
            return JSONCodec.dumps(result, ensure_ascii=False)

        if reference:
            sliced, _, start_ln = await file_content_store.read_chars(reference, offset, max_chars)
        else:
            sliced = content[offset : offset + max_chars]
            start_ln = content[:offset].count('\n') + 1
        returned_chars = len(sliced)
        is_truncated = (offset + returned_chars) < total_chars
        source_slice = sliced

        if line_numbers:
            lines = sliced.split('\n')
            sliced = '\n'.join(f'{start_ln + i}: {line}' for i, line in enumerate(lines))

        result = {
            'id': file.id,
            'filename': file.filename,
            'content': sliced,
            'revision': revision,
            'evidence_id': evidence_id(file.id, revision, offset, offset + returned_chars, source_slice),
            'start_offset': offset,
            'end_offset': offset + returned_chars,
            'updated_at': file.updated_at,
            'created_at': file.created_at,
        }

        if is_truncated or offset > 0:
            result['truncated'] = is_truncated
            result['total_chars'] = total_chars
            result['returned_chars'] = returned_chars
            result['offset'] = offset
            if is_truncated:
                result['next_offset'] = offset + returned_chars

        return JSONCodec.dumps(result, ensure_ascii=False)
    except Exception as e:
        log.exception(f'view_file error: {e}')
        return JSONCodec.dumps({'error': str(e)})


async def view_knowledge_file(
    file_id: str,
    offset: int = 0,
    max_chars: int = VIEW_FILE_DEFAULT_MAX_CHARS,
    line_numbers: bool = False,
    start_line: Optional[int] = None,
    end_line: Optional[int] = None,
    __request__: Request = None,
    __user__: dict = None,
) -> str:
    """
    Get the content of a file from a knowledge base. Supports pagination for large files.

    :param file_id: The ID of the file to retrieve
    :param offset: Character offset to start reading from (default: 0)
    :param max_chars: Maximum characters to return (a server-side hard cap applies)
    :param line_numbers: If true, prefix each line with its 1-indexed line number
    :param start_line: Optional 1-indexed start line (overrides offset/max_chars when set)
    :param end_line: Optional 1-indexed end line (inclusive; reads from line 1 if no start line is given)
    :return: JSON with the file's id, filename, content, and pagination metadata if truncated
    """
    if __request__ is None:
        return JSONCodec.dumps({'error': 'Request context not available'})

    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available'})

    # Coerce parameters from LLM tool calls (may come as strings)
    if isinstance(offset, str):
        try:
            offset = int(offset)
        except ValueError:
            offset = 0
    if isinstance(max_chars, str):
        try:
            max_chars = int(max_chars)
        except ValueError:
            max_chars = VIEW_FILE_DEFAULT_MAX_CHARS

    # Enforce hard cap
    max_chars = min(max(max_chars, 1), VIEW_FILE_MAX_CHARS)
    offset = max(offset, 0)

    try:
        from weai.models.access_grants import AccessGrants
        from weai.models.files import Files
        from weai.models.knowledge import Knowledges

        user_id = __user__.get('id')
        user_role = __user__.get('role', 'user')
        user_group_ids = [group.id for group in await Groups.get_groups_by_member_id(user_id, include_inherited=True)]

        file = await Files.get_file_by_id(file_id)
        if not file:
            return JSONCodec.dumps({'error': 'File not found'})

        # Check access via any KB containing this file
        knowledges = await Knowledges.get_knowledges_by_file_id(file_id)
        has_knowledge_access = False
        knowledge_info = None

        for knowledge_base in knowledges:
            if (
                user_role == 'admin'
                or knowledge_base.user_id == user_id
                or await AccessGrants.has_access(
                    user_id=user_id,
                    resource_type='knowledge',
                    resource_id=knowledge_base.id,
                    permission='read',
                    user_group_ids=set(user_group_ids),
                )
            ):
                has_knowledge_access = True
                knowledge_info = {'id': knowledge_base.id, 'name': knowledge_base.name}
                break

        if not has_knowledge_access:
            if file.user_id != user_id and user_role != 'admin':
                return JSONCodec.dumps({'error': 'Access denied'})

        content = ''
        if file.data:
            content = file.data.get('content', '')

        total_chars = len(content)

        # Line-based addressing (overrides char-based offset/max_chars)
        if start_line is not None or end_line is not None:
            all_lines = content.split('\n')
            total_lines = len(all_lines)
            s = max(1, int(start_line or 1)) - 1
            e = min(total_lines, int(end_line) if end_line else s + 100)
            selected = all_lines[s:e]
            sliced = '\n'.join(f'{s + i + 1}: {line}' for i, line in enumerate(selected))
            source_text = '\n'.join(selected)
            source_start = sum(len(line) + 1 for line in all_lines[:s])
            source_end = source_start + len(source_text)
            version = content_version(content)
            is_truncated = e < total_lines
            result = {
                'id': file.id,
                'filename': file.filename,
                'content': sliced,
                'revision': version,
                'evidence_id': evidence_id(file.id, version, source_start, source_end, source_text),
                'start_offset': source_start,
                'end_offset': source_end,
                'updated_at': file.updated_at,
                'created_at': file.created_at,
                'total_lines': total_lines,
                'showing_lines': f'{s + 1}-{e}',
            }
            if knowledge_info:
                result['knowledge_id'] = knowledge_info['id']
                result['knowledge_name'] = knowledge_info['name']
            if is_truncated:
                result['truncated'] = True
                result['next_start_line'] = e + 1
            return JSONCodec.dumps(result, ensure_ascii=False)

        sliced = content[offset : offset + max_chars]
        returned_chars = len(sliced)
        is_truncated = (offset + returned_chars) < total_chars
        source_slice = sliced
        version = content_version(content)

        if line_numbers:
            start_ln = content[:offset].count('\n') + 1
            lines = sliced.split('\n')
            sliced = '\n'.join(f'{start_ln + i}: {line}' for i, line in enumerate(lines))

        result = {
            'id': file.id,
            'filename': file.filename,
            'content': sliced,
            'revision': version,
            'evidence_id': evidence_id(file.id, version, offset, offset + returned_chars, source_slice),
            'start_offset': offset,
            'end_offset': offset + returned_chars,
            'updated_at': file.updated_at,
            'created_at': file.created_at,
        }
        if knowledge_info:
            result['knowledge_id'] = knowledge_info['id']
            result['knowledge_name'] = knowledge_info['name']

        if is_truncated or offset > 0:
            result['truncated'] = is_truncated
            result['total_chars'] = total_chars
            result['returned_chars'] = returned_chars
            result['offset'] = offset
            if is_truncated:
                result['next_offset'] = offset + returned_chars

        return JSONCodec.dumps(result, ensure_ascii=False)
    except Exception as e:
        log.exception(f'view_knowledge_file error: {e}')
        return JSONCodec.dumps({'error': str(e)})


async def render_a2ui(
    surface_id: str,
    components: list[dict] | None = None,
    data_model: dict | None = None,
    title: str | None = None,
    root_id: str | None = None,
    operation: str = 'create_or_update',
    send_data_model: bool = False,
    messages: list[dict] | None = None,
    __request__: Request = None,
    __user__: dict = None,
) -> dict:
    """
    Render an interactive A2UI v1.0 surface (dashboards, KPIs, charts, sortable tables, or forms) inside the chat response.

    :param surface_id: Stable identifier for this UI surface (reuse across turns to update in-place)
    :param components: List of A2UI component objects; must include id="root" for create_or_update
    :param data_model: Optional initial or updated JSON data model bound via {"@path": "/..."} pointers
    :param title: Optional short title displayed in the surface card header
    :param root_id: Optional component id to alias as "root" when not literally named "root"
    :param operation: Surface operation: create_or_update, update_components, update_data_model, or delete
    :param send_data_model: Include current data_model snapshot in outbound user action dispatches
    :param messages: Optional raw A2UI v0.9/v1.0 envelope messages instead of single-surface fields
    :return: Compact summary of the rendered surface
    """
    from weai.utils.a2ui import (
        A2UI_EMBED_KEY,
        A2UI_SUMMARY_KEY,
        A2UIValidationError,
        compile_and_validate_a2ui,
    )

    try:
        compiled = compile_and_validate_a2ui(
            surface_id=surface_id,
            components=components,
            data_model=data_model,
            title=title,
            root_id=root_id,
            operation=operation,
            send_data_model=send_data_model,
            messages=messages,
        )
    except A2UIValidationError as exc:
        return {
            'status': 'validation_error',
            'message': str(exc),
            'errors': exc.errors,
        }

    return {
        A2UI_SUMMARY_KEY: compiled.model_summary,
        A2UI_EMBED_KEY: compiled.embed_payload,
    }


async def display_file(
    path: str,
    page: int | None = None,
    inline: bool = False,
    __request__: Request = None,
    __user__: dict = None,
    __model_knowledge__: list[dict] | None = None,
    __resource_scope_ids__: list[str] = None,
) -> str:
    """
    Show a terminal, chat, or knowledge base file to the user.
    After display_file succeeds, do not display the same file again or emit Markdown for it.

    :param path: Terminal file path, or file_id or /api/v1/files/<file_id>/content for a chat or knowledge base file
    :param page: For PDF, DOCX, and PPTX files, open the preview at this 1-based page or slide number
    :param inline: Show terminal files inline instead of opening the file viewer; uploaded files always display inline
    :return: JSON with the file's path, name, content type, and display state
    """
    if __request__ is None:
        return JSONCodec.dumps({'error': 'Request context not available', 'exists': False})

    if not __user__:
        return JSONCodec.dumps({'error': 'User context not available', 'exists': False})

    try:
        from weai.models.files import Files

        if '/' not in path:
            path = f'/api/v1/files/{path}/content'
        parts = path.split('/')
        if len(parts) != 6 or parts[:4] != ['', 'api', 'v1', 'files'] or parts[-1] != 'content':
            return JSONCodec.dumps(
                {'error': 'Use file_id or /api/v1/files/<file_id>/content for an uploaded file.', 'exists': False}
            )

        file = await Files.get_file_by_id(parts[4])
        if not file:
            return JSONCodec.dumps({'error': 'File not found', 'exists': False})

        if __resource_scope_ids__ is not None and str(file.id) not in {
            str(resource_id) for resource_id in __resource_scope_ids__
        }:
            return JSONCodec.dumps({'error': 'File is outside the scope of this task', 'exists': False})

        if not await _has_read_access_to_file(file, __user__, __model_knowledge__):
            return JSONCodec.dumps({'error': 'File not found', 'exists': False})

        file_meta = file.meta or {}
        result = {
            'type': 'file',
            'source': 'weai',
            'exists': True,
            'displayed': True,
            'path': path,
            'full_path': path,
            'name': file_meta.get('name') or file.filename,
            'content_type': file_meta.get('content_type') or 'application/octet-stream',
            'mime_type': file_meta.get('content_type') or 'application/octet-stream',
        }
        if page:
            result['page'] = page
        return JSONCodec.dumps(result, ensure_ascii=False)
    except Exception as e:
        log.exception(f'display_file error: {e}')
        return JSONCodec.dumps({'error': str(e), 'exists': False})
