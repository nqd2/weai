"""Workspace output publishing tool for Agent Runtime."""

from __future__ import annotations

import base64
from pathlib import PurePosixPath

from fastapi import HTTPException

from weai.documents.library import chat_attachment_file_ids, set_chat_document_access
from weai.documents.service import create_artifact_preview, publish_generated_document
from weai.documents.storage import ObjectStore
from weai.internal.db import get_async_db
from weai.utils.chat_id import is_saved_chat_id

from ..sandbox import SandboxClient
from ..workspace_files import project_upload_ids, publish_workspace_file, raw_inputs
from . import document_read, sandbox_sync


async def publish_document_output(
    path: str,
    source_document_id: str | None = None,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
    __metadata__: dict | None = None,
) -> dict:
    """Save a new output, or stage an update to an existing document for user approval."""
    if not __user__ or not __user__.get('id'):
        return {'error': 'User context unavailable'}
    relative = PurePosixPath(path)
    if (
        not relative.parts
        or relative.is_absolute()
        or '..' in relative.parts
        or '\\' in path
        or relative.parts[0] != 'outputs'
        or len(relative.parts) < 2
    ):
        return {'error': 'path must be under outputs/'}
    workspace_id = sandbox_sync._workspace_id(__user__, __chat_id__)
    async with get_async_db() as db:
        if is_saved_chat_id(__chat_id__):
            from weai.models.chats.repository import Chats

            chat = await Chats.get_chat_by_id_and_user_id(__chat_id__, __user__['id'], db=db)
            if not chat:
                raise HTTPException(404, 'Chat not found')
        source_document = None
        if source_document_id:
            source_document = await document_read._scoped_document(
                db, source_document_id, __user__, __chat_id__, __files__, 'write', __resource_scope_ids__
            )
            if PurePosixPath(source_document.filename).suffix.lower() != relative.suffix.lower():
                raise HTTPException(400, 'Output format must match source document')
        output = await SandboxClient().read(workspace_id, path)
        input_paths = output.get('input_paths')
        input_revisions = output.get('input_revisions')
        if not isinstance(input_paths, list) or not isinstance(input_revisions, dict):
            raise HTTPException(503, 'Sandbox output provenance is unavailable')
        if set(input_paths) != set(input_revisions):
            raise HTTPException(503, 'Sandbox output provenance is invalid')
        raw_paths = {p for p in input_paths if isinstance(p, str) and len(PurePosixPath(p).parts) == 4}
        if not all(PurePosixPath(p).parts[:2] in {('inputs', 'project'), ('inputs', 'uploads')}
                   and isinstance(input_revisions[p], str) for p in raw_paths):
            raise HTTPException(503, 'Sandbox output provenance is invalid')
        if raw_paths:
            folder_id = chat.folder_id if is_saved_chat_id(__chat_id__) else (__metadata__ or {}).get('folder_id')
            requested_ids = {PurePosixPath(p).parts[2] for p in raw_paths}
            if __resource_scope_ids__ is not None:
                requested_ids.intersection_update(__resource_scope_ids__)
            attached = document_read._file_ids(__files__)
            if is_saved_chat_id(__chat_id__):
                attached.update(await chat_attachment_file_ids(db, __chat_id__, __user__['id']))
            project = await project_upload_ids(db, folder_id, __user__)
            _, current = await raw_inputs(
                db, __user__, requested_ids & attached, requested_ids & project,
                remaining_bytes=40 * 1024 * 1024, remaining_files=30,
            )
            if any(p not in current or current[p] != input_revisions[p] for p in raw_paths):
                raise HTTPException(409, 'Workspace inputs changed or are no longer available')
        for input_path in set(input_paths) - raw_paths:
            parts = PurePosixPath(input_path).parts if isinstance(input_path, str) else ()
            if len(parts) != 3 or parts[0] != 'inputs' or type(input_revisions[input_path]) is not int:
                raise HTTPException(503, 'Sandbox output provenance is invalid')
            input_document = await document_read._scoped_document(
                db, parts[1], __user__, __chat_id__, __files__, 'read', __resource_scope_ids__
            )
            if input_document.current_revision != input_revisions[input_path]:
                raise HTTPException(409, 'Document changed since the sandbox input was prepared')
        if source_document_id and source_document_id not in {
            PurePosixPath(input_path).parts[1] for input_path in input_paths
        }:
            raise HTTPException(409, 'Source document was not included in the sandbox run')
        content = base64.b64decode(output['content_b64'], validate=True)
        if source_document:
            preview = await create_artifact_preview(db, ObjectStore(), source_document, __user__['id'], content)
            if preview.status != 'ready':
                return {'error': preview.error or 'Document preview failed', 'preview_id': preview.id}
            return {
                'preview_id': preview.id,
                'status': 'ready',
                'document_id': source_document.id,
                'base_revision': preview.base_revision,
                'base_sha256': preview.base_sha256,
                'artifact_sha256': preview.artifact_sha256,
                'patch_hash': preview.patch_hash,
                'diff': preview.diff,
                'preview_url': f'/api/v1/agent-runtime/previews/{preview.id}/content',
                'approval_endpoint': f'/api/v1/agent-runtime/previews/{preview.id}/commit',
                'approval_required': True,
            }
        from weai.documents.library import SUPPORTED_RESOURCE_SUFFIXES

        if relative.suffix.lower() not in SUPPORTED_RESOURCE_SUFFIXES:
            if not content:
                raise HTTPException(422, 'Workspace output is empty')
            return await publish_workspace_file(db, __user__['id'], workspace_id, path, content)
        doc, revision, job = await publish_generated_document(
            db,
            ObjectStore(),
            __user__['id'],
            path,
            content,
            f'{workspace_id}:{path}',
        )
        if is_saved_chat_id(__chat_id__) and not source_document_id:
            await set_chat_document_access(db, __chat_id__, __user__['id'], doc.id, True)
    url = f'/api/v1/agent-runtime/documents/{doc.id}/content?revision={revision.number}'
    return {
        'document_id': doc.id,
        'filename': doc.filename,
        'revision': revision.number,
        'viewer_url': url,
        'download_url': url,
        'markdown_link': f'[{doc.filename}]({url})',
        'sync_status': job.status if job else 'local_only',
    }
