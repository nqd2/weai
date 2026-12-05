from __future__ import annotations

import asyncio
import logging
from typing import Optional
from urllib.parse import unquote

from fastapi import Request

from weai.models.config import Config
from weai.models.users import UserModel
from weai.utils.json_codec import JSONCodec
from weai.utils.skill_files import SkillFile, SkillFileOperation, skill_content_page, skill_overview

log = logging.getLogger(__name__)


async def view_skill(
    id: str,
    __request__: Request = None,
    __user__: dict = None,
    __metadata__: dict = None,
    __event_call__: callable = None,
) -> str:
    """Read skill instructions and file list. Large skills return an opening preview and next_offset.

    :param id: Skill ID from the available skills manifest.
    """
    if __request__ is None or not __user__:
        return JSONCodec.dumps({'error': 'Request and user context required'})
    try:
        terminal_skill_prefix = 'terminal:'
        if isinstance(id, str) and id.startswith(terminal_skill_prefix):
            from weai.utils.terminals import get_terminal_skill

            skill_name = unquote(id.removeprefix(terminal_skill_prefix))
            skill = await get_terminal_skill(
                __request__,
                __user__,
                __metadata__ if __metadata__ is not None else {},
                skill_name,
                {'__event_call__': __event_call__},
                overview=True,
            )
            if not skill:
                return JSONCodec.dumps({'error': f"Skill '{id}' not found"})
            return JSONCodec.dumps(skill, ensure_ascii=False)

        from types import SimpleNamespace

        from weai.models.skills import get_skill_snapshot
        from weai.routers.skills import authorized_skill
        from weai.utils.skill_files import file_summaries

        actor = SimpleNamespace(**__user__)
        skill = await authorized_skill(id.lower(), actor)
        if not skill.is_active:
            await authorized_skill(skill.id, actor, 'write')
        metadata = __metadata__ if __metadata__ is not None else {}
        context = metadata.get('chat_context') or {}
        metadata['chat_context'] = context
        versions = context.setdefault('skill_versions', {})
        version_id = skill.version_id
        snapshot = await get_skill_snapshot(skill, version_id)
        versions[skill.id] = version_id
        return JSONCodec.dumps(
            {
                'id': skill.id,
                'name': snapshot['name'],
                **await skill_overview(snapshot['content'], file_summaries(snapshot['data']['files'])),
            },
            ensure_ascii=False,
        )
    except Exception as error:
        return JSONCodec.dumps({'error': getattr(error, 'detail', str(error))})


async def read_skill_file(
    id: str,
    path: str,
    offset: int = 0,
    max_chars: int = 10000,
    __request__: Request = None,
    __user__: dict = None,
    __metadata__: dict = None,
    __event_call__: callable = None,
) -> str:
    """Read a skill file from the loaded snapshot. Terminal skills support SKILL.md only.

    :param id: Skill ID.
    :param path: Relative path within the skill.
    :param offset: Character offset for paging text.
    :param max_chars: Maximum characters to return, capped by the admin skill content limit (default 10000).
    """
    try:
        from types import SimpleNamespace
        from urllib.parse import urlencode

        from weai.models.skills import get_skill_snapshot
        from weai.routers.skills import authorized_skill
        from weai.utils.skill_files import file_summaries

        if not __user__ or __request__ is None:
            raise ValueError('Request and user context required')
        if id.startswith('terminal:'):
            from weai.utils.terminals import get_terminal_skill

            if path != 'SKILL.md':
                raise ValueError('Terminal skills support SKILL.md only; use terminal tools for supporting files.')
            skill = await get_terminal_skill(
                __request__,
                __user__,
                __metadata__ if __metadata__ is not None else {},
                unquote(id.removeprefix('terminal:')),
                {'__event_call__': __event_call__},
                offset=offset,
                max_chars=max_chars,
                refresh=False,
            )
            if not skill:
                raise ValueError(f"Skill '{id}' not found")
            return JSONCodec.dumps(
                {'path': path, 'content': skill['content'], 'next_offset': skill['next_offset']}, ensure_ascii=False
            )
        skill = await authorized_skill(id, SimpleNamespace(**__user__))
        if not skill.is_active:
            await authorized_skill(id, SimpleNamespace(**__user__), 'write')
        metadata = __metadata__ if __metadata__ is not None else {}
        context = metadata.get('chat_context') or {}
        metadata['chat_context'] = context
        versions = context.setdefault('skill_versions', {})
        version_id = versions.get(skill.id) or skill.version_id
        snapshot = await get_skill_snapshot(skill, version_id)
        versions[skill.id] = version_id
        file = next((f for f in snapshot['data']['files'] if f['path'] == path), None)
        if file is None:
            raise ValueError('File not found')
        if file.get('encoding'):
            return JSONCodec.dumps(
                {
                    **file_summaries([file])[0],
                    'url': '/workspace/skills/edit?' + urlencode({'id': id, 'path': path}),
                }
            )
        return JSONCodec.dumps(
            {
                'path': path,
                **await skill_content_page(file['content'], offset, max_chars),
            },
            ensure_ascii=False,
        )
    except Exception as error:
        return JSONCodec.dumps({'error': getattr(error, 'detail', str(error))})


async def grep_skill_files(
    id: str,
    pattern: str,
    path: str | None = None,
    case_insensitive: bool = True,
    max_results: int = 10,
    __request__: Request = None,
    __user__: dict = None,
    __metadata__: dict = None,
    __event_call__: callable = None,
) -> str:
    """Search skill files for text or regex matches.

    Literal text or auto-detected RE2 regex; no lookarounds/backreferences, and shorthand character classes are ASCII-only.
    Searches each line for non-empty, non-overlapping matches and returns merged, bounded excerpts (6000 characters total).
    Offsets and match_length describe the first match in each excerpt, in original-file characters; total_matches counts
    occurrences, not excerpts. Omitted excerpts have compact locations in omitted_matches; omitted_matches_truncated
    indicates when more locations remain. Terminal skills support SKILL.md only. No skill version is created.

    :param id: Skill ID, including terminal: IDs.
    :param pattern: Text or auto-detected regex to find (up to 4096 characters).
    :param path: Optional exact skill file path; otherwise search all text files, skipping binary files.
    :param case_insensitive: Ignore case when matching (default true).
    :param max_results: Maximum excerpts to return, from 1 to 30 (default 10).
    """
    from weai.utils.skill_files import SKILL_GREP_MAX_CHARS, grep_skill_content

    try:
        if __request__ is None or not __user__:
            raise ValueError('Request and user context required')
        metadata = __metadata__ if __metadata__ is not None else {}
        if id.startswith('terminal:'):
            from weai.utils.terminals import load_terminal_skill

            if path is not None and path != 'SKILL.md':
                raise ValueError('Terminal skills support SKILL.md only; use terminal tools for supporting files.')
            skill = await load_terminal_skill(
                __request__,
                __user__,
                metadata,
                unquote(id.removeprefix('terminal:')),
                {'__event_call__': __event_call__},
                refresh=False,
            )
            if skill is None:
                raise ValueError(f"Skill '{id}' not found")
            files = [{'path': 'SKILL.md', 'content': skill['content']}]
        else:
            from types import SimpleNamespace

            from weai.models.skills import get_skill_snapshot
            from weai.routers.skills import authorized_skill

            actor = SimpleNamespace(**__user__)
            skill = await authorized_skill(id, actor)
            if not skill.is_active:
                await authorized_skill(id, actor, 'write')
            context = metadata.get('chat_context') or {}
            metadata['chat_context'] = context
            versions = context.setdefault('skill_versions', {})
            version_id = versions.get(skill.id) or skill.version_id
            snapshot = await get_skill_snapshot(skill, version_id)
            versions[skill.id] = version_id
            files = snapshot['data']['files']
            if path is not None:
                file = next((file for file in files if file['path'] == path), None)
                if file is None:
                    raise ValueError('File not found')
                if file.get('encoding'):
                    raise ValueError('File is not a text file')
                files = [file]
        return await asyncio.to_thread(grep_skill_content, files, pattern, case_insensitive, max_results)
    except Exception as error:
        detail = str(getattr(error, 'detail', str(error)))
        result = JSONCodec.dumps({'error': detail}, ensure_ascii=False)
        while len(result) > SKILL_GREP_MAX_CHARS:
            detail = detail[: max(0, len(detail) - (len(result) - SKILL_GREP_MAX_CHARS))]
            result = JSONCodec.dumps({'error': detail}, ensure_ascii=False)
        return result


async def create_tool(
    id: str,
    name: str,
    description: str,
    content: str,
    __request__: Request = None,
    __user__: dict = None,
) -> str:
    """Create a private Python tool in the workspace.
    Source must define a Tools class with public methods, type hints, and descriptive docstrings.
    Use Valves or UserValves for credentials; do not embed secrets. Saving executes the Python module on the server.

    :param id: Unique lowercase Python identifier for the toolkit.
    :param name: Display name.
    :param description: Short description of what the tool does.
    :param content: Complete Python source, without Markdown fences.
    """
    try:
        from types import SimpleNamespace

        from weai.models.tools import ToolForm
        from weai.routers.tools.service import create_tool_from_source
        from weai.utils.access_control import has_permission

        if __request__ is None or not __user__:
            raise ValueError('Request and user context required')
        if __user__.get('role') != 'admin' and not await has_permission(
            __user__['id'], 'workspace.tools', await Config.get('user.permissions')
        ):
            raise ValueError('Tool authoring permission required')
        result = await create_tool_from_source(
            __request__,
            ToolForm(id=id, name=name, content=content, meta={'description': description}, access_grants=[]),
            SimpleNamespace(**__user__),
            None,
        )
        return JSONCodec.dumps({'id': result.id, 'url': '/workspace/tools/edit?id=' + result.id})
    except Exception as error:
        return JSONCodec.dumps({'error': getattr(error, 'detail', str(error))})


async def create_skill(
    id: str,
    name: str,
    content: str,
    files: list[SkillFile] = None,
    commit_message: str = None,
    __request__: Request = None,
    __user__: dict = None,
) -> str:
    """Create a private workspace skill with SKILL.md and optional UTF-8 supporting files. No terminal is needed.

    :param id: Unique lowercase skill slug.
    :param name: Display name.
    :param content: Complete SKILL.md text, including name and description frontmatter.
    :param files: Optional supporting files, each with path and content. UTF-8 text only.
    :param commit_message: Optional description of this save.
    """
    try:
        from types import SimpleNamespace

        from weai.models.skills import SkillForm
        from weai.routers.skills import create_new_skill
        from weai.utils.access_control import has_permission
        from weai.utils.skill_files import frontmatter

        if __request__ is None or not __user__:
            raise ValueError('Request and user context required')
        files = [f.model_dump(exclude_none=True) if isinstance(f, SkillFile) else f for f in files or []]
        if any(f.get('encoding') or f.get('path') == 'SKILL.md' for f in files):
            raise ValueError('Supporting files must be UTF-8 text; pass SKILL.md in content')
        # Agent authoring requires the workspace editor permission, not just import access.
        if __user__.get('role') != 'admin' and not await has_permission(
            __user__['id'], 'workspace.skills', await Config.get('user.permissions')
        ):
            raise ValueError('Skill authoring permission required')
        result = await create_new_skill(
            __request__,
            SkillForm(
                id=id,
                name=name,
                content=content,
                description=str(frontmatter(content).get('description', '')),
                files=[{'path': 'SKILL.md', 'content': content}, *(files or [])],
                commit_message=commit_message,
                access_grants=[],
            ),
            SimpleNamespace(**__user__),
            None,
        )
        return JSONCodec.dumps({'id': result.id, 'url': '/workspace/skills/edit?id=' + result.id})
    except Exception as error:
        return JSONCodec.dumps({'error': getattr(error, 'detail', str(error))})


async def update_skill_files(
    id: str,
    operations: list[SkillFileOperation],
    commit_message: str = None,
    __request__: Request = None,
    __user__: dict = None,
    __metadata__: dict = None,
) -> str:
    """Save file operations as a new skill version, preserving untouched files. If the skill changed since it was read, call view_skill again and reapply the edit.

    :param id: Skill to edit. Requires write access.
    :param operations: File operations: {op: put, path, content}, {op: move, path, destination}, or {op: delete, path}. Use put with path SKILL.md to edit the instructions. Text writes only.
    :param commit_message: Optional description of the change.
    """
    try:
        from types import SimpleNamespace

        from weai.events.catalog import EVENTS
        from weai.events.bus import publish_event
        from weai.models.skills import Skills
        from weai.routers.skills import authorized_skill

        if __request__ is None or not __user__:
            raise ValueError('Request and user context required')
        user = SimpleNamespace(**__user__)
        skill = await authorized_skill(id, user, 'write')
        metadata = __metadata__ if __metadata__ is not None else {}
        context = metadata.get('chat_context') or {}
        metadata['chat_context'] = context
        versions = context.setdefault('skill_versions', {})
        expected_version_id = versions.get(skill.id) or skill.version_id
        operations = [
            op.model_dump(exclude_none=True) if isinstance(op, SkillFileOperation) else op for op in operations or []
        ]
        if any(op.get('encoding') for op in operations):
            raise ValueError('Agent file writes support UTF-8 text only')
        result = await Skills.update_skill_by_id(
            id,
            {
                'expected_version_id': expected_version_id,
                'operations': operations or [],
                'commit_message': commit_message,
            },
            user_id=user.id,
        )
        versions[skill.id] = result.version_id
        await publish_event(__request__, EVENTS.SKILL_UPDATED, actor=user, subject_id=id, data={'name': result.name})
        return JSONCodec.dumps({'id': result.id})
    except Exception as error:
        detail = getattr(error, 'detail', str(error))
        if isinstance(detail, dict) and detail.get('code') == 'version_conflict':
            detail = {
                'code': 'version_conflict',
                'message': 'Skill changed. Call view_skill again and reapply the edit.',
            }
        return JSONCodec.dumps({'error': detail})
