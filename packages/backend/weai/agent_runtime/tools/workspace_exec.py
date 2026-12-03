"""Workspace command, code execution, and skill tools for Agent Runtime."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from . import sandbox_sync


async def run_workspace_command(
    command: str,
    timeout_seconds: int = 30,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
) -> dict:
    """Run a terminal command in the private chat workspace. Inspect inputs/, edit project files and scripts
    in work/, run tests, then save deliverables in outputs/. Returns exit code, stdout, stderr and output paths.
    """
    if not command.strip() or '\x00' in command or len(command) > 100_000:
        return {'error': 'command must be between 1 and 100000 characters'}
    if not 1 <= timeout_seconds <= 300:
        return {'error': 'timeout_seconds must be between 1 and 300'}
    result = await sandbox_sync._execute_document(
        {'language': 'shell', 'code': command, 'timeout_seconds': timeout_seconds},
        __user__, __files__, __chat_id__, __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )
    # Preserve the exit code and the end of a traceback in a bounded model observation.
    budget = int((__metadata__ or {}).get('resource_file_context_char_budget') or 16_000)
    stream_limit = max(100, min(4_000, budget // 5))
    for stream in ('stdout', 'stderr'):
        output = result.get(stream, '')
        if len(output) > stream_limit:
            half = stream_limit // 2
            result[stream] = output[:half] + '\n... output truncated ...\n' + output[-half:]
            result[f'{stream}_truncated'] = True
    return result


async def run_document_code(
    language: str,
    code: str,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
) -> dict:
    """Run Python or JavaScript in the document sandbox. Current working directory is the workspace root. Read files using relative paths under inputs/ (e.g. 'inputs/...', do NOT use root '/inputs/...'); write deliverables under outputs/."""
    if language not in {'python', 'javascript', 'node'}:
        return {'error': 'language must be python or javascript'}
    if not code or len(code) > 100_000:
        return {'error': 'code must be between 1 and 100000 characters'}
    return await sandbox_sync._execute_document(
        {'language': language, 'code': code}, __user__, __files__, __chat_id__, __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )


async def run_skill_script(
    skill: str,
    script: str,
    args: list[str] | None = None,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
) -> dict:
    """Run a bundled document skill script in the sandbox using conversation files."""
    if skill not in {'docx', 'xlsx', 'pptx', 'pdf'}:
        return {'error': 'Unknown document skill'}
    return await sandbox_sync._execute_document(
        {'skill': skill, 'script': script, 'args': args or []}, __user__, __files__, __chat_id__, __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )


async def read_document_skill(
    skill: str,
    path: str = 'SKILL.md',
    offset: int = 0,
    limit: int = 4000,
    __user__: dict = None,
) -> dict:
    """Read bundled skill instructions or referenced Markdown files in bounded sections."""
    if not __user__ or not __user__.get('id'):
        return {'error': 'User context unavailable'}
    if skill not in {'docx', 'xlsx', 'pptx', 'pdf'} or offset < 0 or not 1 <= limit <= 20000:
        return {'error': 'Invalid skill or range'}
    relative = PurePosixPath(path)
    if relative.is_absolute() or '..' in relative.parts or '\\' in path or relative.suffix.lower() != '.md':
        return {'error': 'Only skill Markdown files may be read'}
    root = Path(__file__).resolve().parent.parent / 'skills' / skill
    target = root.joinpath(*relative.parts)
    if not target.is_file() or not target.resolve().is_relative_to(root.resolve()):
        return {'error': 'Skill file not found'}
    content = target.read_text(encoding='utf-8')
    end = min(offset + limit, len(content))
    return {
        'skill': skill,
        'path': path,
        'offset': offset,
        'next_offset': end if end < len(content) else None,
        'total_characters': len(content),
        'text': content[offset:end],
    }
