"""Workspace filesystem and subtask delegation tools for Agent Runtime."""

from __future__ import annotations

from pathlib import PurePosixPath

from ..sandbox import SandboxClient
from . import sandbox_sync


async def list_workspace_files(
    path: str = '.',
    max_depth: int = 3,
    limit: int = 200,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
) -> dict:
    """List files and directories inside the private chat workspace (inputs/, work/, outputs/)."""
    if not __user__ or not __user__.get('id'):
        return {'error': 'User context unavailable'}
    client = SandboxClient()
    workspace_id, input_revisions, _ = await sandbox_sync._sync_workspace_context(
        client, __user__, __files__, __chat_id__, __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )
    result = await client.fs_list(
        workspace_id, path=path, max_depth=max(1, min(max_depth, 10)), limit=max(1, min(limit, 500))
    )
    result['input_paths'] = sorted(input_revisions)
    return result


async def read_workspace_file(
    path: str,
    start_line: int = 1,
    end_line: int = 200,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
) -> dict:
    """Read a bounded text slice (with line numbers) or inspect a rendered image (PNG/JPG/WEBP) in the workspace."""
    if not __user__ or not __user__.get('id'):
        return {'error': 'User context unavailable'}
    client = SandboxClient()
    workspace_id, input_revisions, _ = await sandbox_sync._sync_workspace_context(
        client, __user__, __files__, __chat_id__, __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )
    suffix = PurePosixPath(path).suffix.lower() if isinstance(path, str) else ''
    if suffix in {'.png', '.jpg', '.jpeg', '.webp'}:
        image = await client.fs_read(workspace_id, path, as_image=True)
        mime_type = image.get('mime_type', 'image/png')
        content_b64 = image.get('content_b64', '')
        return {
            'path': image.get('path', path),
            'mime_type': mime_type,
            'size': image.get('size', 0),
            'image_url': f'data:{mime_type};base64,{content_b64}',
        }
    budget = int((__metadata__ or {}).get('resource_file_context_char_budget') or 16_000)
    max_chars = max(1_000, min(16_000, budget // 2))
    result = await client.fs_read(
        workspace_id,
        path,
        start_line=max(1, int(start_line)),
        end_line=max(1, int(end_line)),
        max_chars=max_chars,
    )
    input_evidence = sandbox_sync._build_input_evidence(input_revisions)
    result['evidence_ids'] = [item['evidence_id'] for item in input_evidence]
    return result


async def write_workspace_file(
    path: str,
    content: str,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
) -> dict:
    """Create or overwrite a UTF-8 text file inside work/ or outputs/ (inputs/ is read-only)."""
    if not __user__ or not __user__.get('id'):
        return {'error': 'User context unavailable'}
    if not isinstance(content, str):
        return {'error': 'content must be a UTF-8 string'}
    client = SandboxClient()
    workspace_id, _, _ = await sandbox_sync._sync_workspace_context(
        client, __user__, __files__, __chat_id__, __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )
    return await client.fs_write(workspace_id, path, content)


async def edit_workspace_file(
    path: str,
    target: str,
    replacement: str,
    replace_all: bool = False,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
) -> dict:
    """Replace an exact text block inside an existing file under work/ or outputs/."""
    if not __user__ or not __user__.get('id'):
        return {'error': 'User context unavailable'}
    client = SandboxClient()
    workspace_id, _, _ = await sandbox_sync._sync_workspace_context(
        client, __user__, __files__, __chat_id__, __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )
    return await client.fs_edit(workspace_id, path, target, replacement, replace_all=bool(replace_all))


async def search_workspace_files(
    pattern: str,
    path: str = 'work',
    glob: str | None = None,
    case_insensitive: bool = False,
    max_matches: int = 50,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
) -> dict:
    """Search text files inside inputs/, work/, or outputs/ using a regex or literal pattern."""
    if not __user__ or not __user__.get('id'):
        return {'error': 'User context unavailable'}
    client = SandboxClient()
    workspace_id, input_revisions, _ = await sandbox_sync._sync_workspace_context(
        client, __user__, __files__, __chat_id__, __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )
    result = await client.fs_search(
        workspace_id,
        pattern,
        path=path,
        glob=glob,
        case_insensitive=bool(case_insensitive),
        max_matches=max(1, min(int(max_matches), 200)),
    )
    input_evidence = sandbox_sync._build_input_evidence(input_revisions)
    result['evidence_ids'] = [item['evidence_id'] for item in input_evidence]
    result['search_complete'] = not bool(result.get('truncated'))
    return result


async def run_workspace_subtasks(
    instructions: str,
    tasks: list[dict] | None = None,
    input_glob: str | None = None,
    output_dir: str | None = None,
    manifest_path: str | None = None,
    report_path: str = 'work/subtasks_report.json',
    context_paths: list[str] | None = None,
    max_concurrency: int = 3,
    max_output_tokens: int = 8192,
    overwrite: bool = False,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
    __request__=None,
    __model__: dict | None = None,
    __event_emitter__=None,
) -> dict:
    """Delegate bounded LLM subtasks over chunk files in work/ (e.g., translating or transforming large documents/many files).
    Prefer passing input_glob (e.g. "work/ooxml/chunks/chunk_*.json") + output_dir (e.g. "work/ooxml/translated"),
    or manifest_path ("work/subtasks.json"), rather than listing dozens of items inline in tasks.
    Skips already-written outputs unless overwrite=True. Writes full details to report_path and returns a compact summary."""
    if not __user__ or not __user__.get('id'):
        return {'error': 'User context unavailable'}
    client = SandboxClient()
    workspace_id, input_revisions, _ = await sandbox_sync._sync_workspace_context(
        client, __user__, __files__, __chat_id__, __resource_scope_ids__,
        folder_id=(__metadata__ or {}).get('folder_id'),
    )
    from ..workspace_subtasks import execute_workspace_subtasks

    result = await execute_workspace_subtasks(
        client=client,
        workspace_id=workspace_id,
        user=__user__,
        instructions=instructions,
        tasks=tasks,
        input_glob=input_glob,
        output_dir=output_dir,
        manifest_path=manifest_path,
        report_path=report_path,
        context_paths=context_paths,
        max_concurrency=max_concurrency,
        max_output_tokens=max_output_tokens,
        overwrite=bool(overwrite),
        request=__request__,
        model=__model__,
        event_emitter=__event_emitter__,
    )
    if isinstance(result, dict) and not result.get('error'):
        input_evidence = sandbox_sync._build_input_evidence(input_revisions)
        result['evidence_ids'] = [item['evidence_id'] for item in input_evidence]
    return result
