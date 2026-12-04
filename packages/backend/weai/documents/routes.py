"""Authenticated document API for WeAI."""

from __future__ import annotations

import base64
import hashlib
import os
import re
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from weai.internal.db import get_async_session
from weai.models.access_grants import AccessGrants
from weai.models.chats.repository import Chats
from weai.utils.auth import get_verified_user

from .drive import DriveError, Gateway, NATIVE_TO_OFFICE
from .edits import normalize_operations
from .models import ChatResource, Document, Folder, Preview, ResourceTask, Revision, SyncJob, now
from .oauth import access_token_for
from weai.integrations.google_workspace import get_google_workspace_service, GoogleWorkspaceConnectionError
from .service import (
    MAX_BYTES,
    create_document,
    create_preview,
    ensure_preview_hashes,
    get_verified_revision_content,
    owned_document,
    revision_for,
)
from .revision_service import commit_preview as publish_revision
from .revision_service import prepare_rollback_preview
from .storage import ObjectStore
from .library import (
    accessible_document,
    accessible_folder,
    expand_folder_documents,
    has_folder_access,
    has_document_access,
    list_personal_documents,
    list_chat_documents,
    chat_attachment_file_ids,
    move_document,
    set_chat_document_access,
    ensure_personal_folder,
    document_in_chat_scope,
)
from .resource_uploads import register_chat_upload
from .resource_tasks import create_summary_task, get_summary_task, request_task_cancel, resume_summary_task


router = APIRouter()


class LinkRequest(BaseModel):
    url: str


class PreviewRequest(BaseModel):
    operations: list[dict]


class RollbackPreviewRequest(BaseModel):
    target_revision: int = Field(ge=1)
    expected_current_revision: int = Field(ge=1)


class PreviewApprovalRequest(BaseModel):
    base_revision: int
    base_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    artifact_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    patch_hash: str = Field(pattern=r'^[a-f0-9]{64}$')


class ResourceTaskRequest(BaseModel):
    kind: str = Field(default='summary', pattern='^summary$')
    chat_id: str | None = None


class FolderRequest(BaseModel):
    name: str
    parent_id: str | None = None


class ChatFilesRequest(BaseModel):
    document_ids: list[str] = Field(default_factory=list)
    folder_ids: list[str] = Field(default_factory=list)


class ChatAttachmentsRequest(BaseModel):
    file_ids: list[str] = Field(default_factory=list)


class AccessRequest(BaseModel):
    access_grants: list[dict] = Field(default_factory=list)


class MoveDocumentRequest(BaseModel):
    folder_id: str | None = None


def _user_id(user) -> str:
    return user.id


def _file_id(url_or_id: str) -> str:
    candidate = (url_or_id or '').strip()
    if re.fullmatch(r'[A-Za-z0-9_-]{10,}', candidate):
        return candidate
    pattern = r'https://(?:docs|drive)\.google\.com/(?:document/d/|spreadsheets/d/|presentation/d/|file/d/|open\?id=)([A-Za-z0-9_-]+)'
    match = re.match(pattern, candidate)
    if not match:
        raise HTTPException(400, 'Use a Google Docs, Sheets, Slides or Drive file link')
    return match.group(1)


def _document_json(doc: Document, job: SyncJob | None = None):
    public_status = 'pending' if job and job.status == 'processing' else job.status if job else None
    return {'id': doc.id, 'filename': doc.filename, 'mime_type': doc.mime_type,
            'revision': doc.current_revision, 'drive_file_id': doc.drive_file_id,
            'drive_mime_type': doc.drive_mime_type,
            'office_companion_id': doc.office_companion_id,
            'folder_id': doc.folder_id, 'description': doc.description,
            'description_status': doc.description_status, 'description_error': doc.description_error,
            'sync': None if job is None else {'status': public_status, 'attempts': job.attempts, 'error': job.error}}


async def _visible_sync_job(db, document_id: str) -> SyncJob | None:
    job = (await db.execute(select(SyncJob).where(
        SyncJob.document_id == document_id, SyncJob.status != 'synced')
        .order_by(SyncJob.created_at).limit(1))).scalar_one_or_none()
    if job:
        return job
    return (await db.execute(select(SyncJob).where(SyncJob.document_id == document_id)
                             .order_by(SyncJob.created_at.desc()).limit(1))).scalar_one_or_none()


@router.get('/documents')
async def list_documents(user=Depends(get_verified_user), db=Depends(get_async_session)):
    docs = await list_personal_documents(db, user.id, user.role == 'admin')
    result = []
    for doc in docs:
        job = await _visible_sync_job(db, doc.id)
        result.append(_document_json(doc, job))
    return result


@router.get('/personal/files')
async def personal_files(chat_id: str | None = None, user=Depends(get_verified_user), db=Depends(get_async_session)):
    root = await ensure_personal_folder(db, user.id)
    if chat_id and not await Chats.get_chat_by_id_and_user_id(chat_id, user.id, db=db):
        raise HTTPException(404, 'Chat not found')
    if chat_id:
        for file_id in await chat_attachment_file_ids(db, chat_id, user.id):
            document = await register_chat_upload(db, user.id, file_id, ObjectStore())
            if document:
                await set_chat_document_access(db, chat_id, user.id, document.id, True)
    folders = (await db.execute(select(Folder).order_by(Folder.name))).scalars().all()
    visible_folders = [folder for folder in folders if await has_folder_access(
        db, folder, user.id, 'read', is_admin=user.role == 'admin'
    )]
    docs = await list_personal_documents(db, user.id, user.role == 'admin')
    linked = set()
    if chat_id:
        linked = set((await db.execute(select(ChatResource.document_id).where(
            ChatResource.chat_id == chat_id
        ))).scalars().all())
    return {
        'root_folder_id': root.id,
        'folders': [{'id': folder.id, 'parent_id': folder.parent_id, 'name': folder.name,
                     'is_personal_root': folder.is_personal_root,
                     'can_write': await has_folder_access(
                         db, folder, user.id, 'write', is_admin=user.role == 'admin'
                     )} for folder in visible_folders],
        'documents': [{**_document_json(doc), 'in_chat': doc.id in linked,
                       'can_write': await has_document_access(
                           db, doc, user.id, 'write', is_admin=user.role == 'admin'
                       )} for doc in docs],
    }


@router.post('/folders')
async def create_folder(request: FolderRequest, user=Depends(get_verified_user), db=Depends(get_async_session)):
    parent_id = request.parent_id or (await ensure_personal_folder(db, user.id)).id
    parent = await accessible_folder(db, parent_id, user.id, 'write', is_admin=user.role == 'admin')
    folder = Folder(id=str(uuid4()), owner_id=user.id, parent_id=parent.id,
                    name=request.name.strip(), is_personal_root=False)
    if not folder.name or folder.name in {'.', '..'}:
        raise HTTPException(400, 'Folder name is required')
    db.add(folder)
    await db.commit()
    return {'id': folder.id, 'parent_id': folder.parent_id, 'name': folder.name}


@router.put('/documents/{document_id}/folder')
async def move_document_to_folder(document_id: str, request: MoveDocumentRequest,
                                  user=Depends(get_verified_user), db=Depends(get_async_session)):
    document = await move_document(db, document_id, user.id, request.folder_id, user.role == 'admin')
    return {'document_id': document.id, 'folder_id': document.folder_id}


@router.post('/folders/{folder_id}/access')
async def update_folder_access(folder_id: str, request: AccessRequest,
                               user=Depends(get_verified_user), db=Depends(get_async_session)):
    folder = await db.get(Folder, folder_id)
    if not folder or (folder.owner_id != user.id and user.role != 'admin'):
        raise HTTPException(404, 'Folder not found')
    _validate_grants(request.access_grants)
    grants = await AccessGrants.set_access_grants('ar_folder', folder.id, request.access_grants, db=db)
    return {'access_grants': [grant.model_dump() for grant in grants]}


@router.post('/documents/{document_id}/access')
async def update_document_access(document_id: str, request: AccessRequest,
                                 user=Depends(get_verified_user), db=Depends(get_async_session)):
    document = await db.get(Document, document_id)
    if not document or (document.owner_id != user.id and user.role != 'admin'):
        raise HTTPException(404, 'Document not found')
    _validate_grants(request.access_grants)
    grants = await AccessGrants.set_access_grants('ar_document', document.id, request.access_grants, db=db)
    return {'access_grants': [grant.model_dump() for grant in grants]}


def _validate_grants(grants: list[dict]) -> None:
    for grant in grants:
        if (grant.get('principal_type') not in {'user', 'group'} or not grant.get('principal_id')
                or grant.get('principal_id') == '*' or grant.get('permission') not in {'read', 'write'}):
            raise HTTPException(400, 'Use a user or group principal and read/write permission')


@router.put('/chats/{chat_id}/files')
async def update_chat_files(chat_id: str, request: ChatFilesRequest,
                            user=Depends(get_verified_user), db=Depends(get_async_session)):
    if not await Chats.get_chat_by_id_and_user_id(chat_id, user.id, db=db):
        raise HTTPException(404, 'Chat not found')
    selected = {doc_id for doc_id in request.document_ids}
    for folder_id in set(request.folder_ids):
        await accessible_folder(db, folder_id, user.id, 'read', is_admin=user.role == 'admin')
        selected.update(doc.id for doc in await expand_folder_documents(db, folder_id))
    docs = []
    for document_id in selected:
        docs.append(await accessible_document(db, document_id, user.id, 'read', is_admin=user.role == 'admin'))
    await db.execute(delete(ChatResource).where(ChatResource.chat_id == chat_id))
    db.add_all([ChatResource(id=str(uuid4()), chat_id=chat_id, document_id=doc.id, granted_by=user.id) for doc in docs])
    await db.commit()
    return {'document_ids': sorted(selected)}


@router.put('/chats/{chat_id}/files/attachments')
async def register_chat_attachments(chat_id: str, request: ChatAttachmentsRequest,
                                    user=Depends(get_verified_user), db=Depends(get_async_session)):
    if not await Chats.get_chat_by_id_and_user_id(chat_id, user.id, db=db):
        raise HTTPException(404, 'Chat not found')
    documents = []
    file_ids = dict.fromkeys([*request.file_ids, *await chat_attachment_file_ids(db, chat_id, user.id)])
    for file_id in file_ids:
        document = await register_chat_upload(db, user.id, file_id, ObjectStore())
        if document:
            await set_chat_document_access(db, chat_id, user.id, document.id, True)
            documents.append(document.id)
    return {'document_ids': documents}


@router.delete('/chats/{chat_id}/files/{document_id}')
async def remove_chat_file(chat_id: str, document_id: str,
                           user=Depends(get_verified_user), db=Depends(get_async_session)):
    if not await Chats.get_chat_by_id_and_user_id(chat_id, user.id, db=db):
        raise HTTPException(404, 'Chat not found')
    row = (await db.execute(select(ChatResource).where(
        ChatResource.chat_id == chat_id, ChatResource.document_id == document_id
    ))).scalar_one_or_none()
    if row:
        await db.delete(row)
        await db.commit()
    return {'removed': True}


@router.get('/chats/{chat_id}/previews')
async def list_chat_previews(chat_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    if not await Chats.get_chat_by_id_and_user_id(chat_id, user.id, db=db):
        raise HTTPException(404, 'Chat not found')
    accessible_documents = await list_chat_documents(db, chat_id, user.id, user.role == 'admin')
    if not accessible_documents:
        return []
    rows = (await db.execute(
        select(Preview, Document)
        .join(Document, Document.id == Preview.document_id)
        .join(ChatResource, ChatResource.document_id == Document.id)
        .where(
            ChatResource.chat_id == chat_id,
            Preview.owner_id == user.id,
            Preview.document_id.in_([document.id for document in accessible_documents]),
        )
        .order_by(Preview.created_at.desc())
        .limit(10)
    )).all()
    result = []
    for preview, document in rows:
        if not await has_document_access(db, document, user.id, 'read', is_admin=user.role == 'admin'):
            continue
        committed = (await db.execute(select(Revision).where(Revision.preview_id == preview.id))).scalar_one_or_none()
        job = (await db.execute(select(SyncJob).where(SyncJob.revision_id == committed.id))).scalar_one_or_none() if committed else None
        url = (f'/api/v1/agent-runtime/documents/{document.id}/content?revision={committed.number}'
               if committed else None)
        result.append({'id': preview.id, 'document_id': document.id, 'filename': document.filename,
                       'status': preview.status, 'diff': preview.diff, 'error': preview.error,
                       'base_revision': preview.base_revision,
                       'base_sha256': preview.base_sha256,
                       'artifact_sha256': preview.artifact_sha256,
                       'patch_hash': preview.patch_hash,
                       'revision': committed.number if committed else None,
                       'viewer_url': url, 'download_url': url,
                       'sync_status': job.status if job else 'local_only' if committed else None})
    return result


@router.get('/chats/{chat_id}/artifacts')
async def list_chat_artifacts(chat_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    """Return committed agent deliverables in this user's chat."""
    if not await Chats.get_chat_by_id_and_user_id(chat_id, user.id, db=db):
        raise HTTPException(404, 'Chat not found')
    result = []
    for document in await list_chat_documents(db, chat_id, user.id, user.role == 'admin'):
        revision = await revision_for(db, document.id, document.current_revision)
        generated = bool(document.source_file_id and document.source_file_id.startswith('sandbox:'))
        edited = bool(revision.preview_id or any(
            isinstance(op, dict) and op.get('op') == 'sandbox_publish'
            for op in revision.operations or []))
        if not generated and not edited:
            continue
        url = f'/api/v1/agent-runtime/documents/{document.id}/content?revision={revision.number}'
        result.append({'document_id': document.id, 'filename': document.filename,
                       'revision': revision.number, 'status': 'committed',
                       'viewer_url': url, 'download_url': url, 'sync_status': 'local_only'})
    return result


@router.post('/documents/upload')
async def upload_document(file: UploadFile = File(...), user=Depends(get_verified_user), db=Depends(get_async_session)):
    content = await file.read(MAX_BYTES + 1)
    doc = await create_document(db, ObjectStore(), user.id, Path(file.filename or '').name, content)
    return _document_json(doc)


@router.post('/documents/import-drive')
async def import_drive(request: LinkRequest, user=Depends(get_verified_user), db=Depends(get_async_session)):
    try:
        token = await access_token_for(db, user.id)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc
    gateway = Gateway()
    file_id = _file_id(request.url)
    try:
        metadata = await gateway.call('metadata', access_token=token, file_id=file_id)
    except DriveError as exc:
        raise HTTPException(502, str(exc)) from exc
    if not metadata.get('capabilities', {}).get('canEdit'):
        raise HTTPException(403, 'Drive file is not editable by this user')
    if int(metadata.get('size') or 0) > MAX_BYTES:
        raise HTTPException(413, 'Drive file exceeds 20 MB limit')
    mime_type = metadata['mimeType']
    if mime_type in NATIVE_TO_OFFICE:
        _, extension = NATIVE_TO_OFFICE[mime_type]
        filename = metadata['name'] + extension
    else:
        filename = metadata['name']
    try:
        content = base64.b64decode((await gateway.call('download', access_token=token, file_id=file_id,
                                                      mime_type=mime_type, max_bytes=MAX_BYTES))['content_b64'])
    except DriveError as exc:
        raise HTTPException(502, str(exc)) from exc
    doc = await create_document(db, ObjectStore(), user.id, filename, content,
                                drive_file_id=file_id, drive_mime_type=mime_type,
                                drive_version=str(metadata.get('version') or '1'))
    return _document_json(doc)


@router.get('/documents/{document_id}')
async def get_document(document_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    doc = await accessible_document(db, document_id, user.id, 'read', is_admin=user.role == 'admin')
    job = await _visible_sync_job(db, doc.id)
    return _document_json(doc, job)


@router.get('/source-files/{file_id}/document')
async def resolve_source_file(file_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    doc = (await db.execute(select(Document).where(Document.source_file_id == file_id))).scalar_one_or_none()
    if doc is None:
        raise HTTPException(404, 'Document not found')
    doc = await accessible_document(db, doc.id, user.id, 'read', is_admin=user.role == 'admin')
    return _document_json(doc)


@router.get('/documents/{document_id}/revisions')
async def list_document_revisions(document_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    doc = await accessible_document(db, document_id, user.id, 'read', is_admin=user.role == 'admin')
    records = (await db.execute(select(Revision).where(Revision.document_id == doc.id)
                                .order_by(Revision.number.desc()))).scalars().all()
    return [{'number': item.number, 'created_at': item.created_at.isoformat(),
             'size': item.size, 'current': item.number == doc.current_revision}
            for item in records]


@router.post('/documents/{document_id}/description/retry')
async def retry_description(document_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    doc = await accessible_document(db, document_id, user.id, 'write', is_admin=user.role == 'admin')
    doc.description = None
    doc.description_status = 'pending'
    doc.description_error = None
    doc.description_attempts = 0
    doc.description_next_attempt_at = now()
    await db.commit()
    return {'document_id': doc.id, 'description_status': doc.description_status}


@router.get('/documents/{document_id}/content')
async def get_content(document_id: str, revision: int | None = None,
                      user=Depends(get_verified_user), db=Depends(get_async_session)):
    doc = await accessible_document(db, document_id, user.id, 'read', is_admin=user.role == 'admin')
    record = await revision_for(db, doc.id, revision or doc.current_revision)
    return Response(await get_verified_revision_content(ObjectStore(), record), media_type=doc.mime_type,
                    headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote(doc.filename)}"})


@router.post('/documents/{document_id}/previews')
async def request_preview(document_id: str, request: PreviewRequest,
                          user=Depends(get_verified_user), db=Depends(get_async_session)):
    doc = await accessible_document(db, document_id, user.id, 'write', is_admin=user.role == 'admin')
    preview = await create_preview(db, doc, user.id, request.operations)
    return {'id': preview.id, 'status': preview.status}


@router.post('/documents/{document_id}/rollback-preview')
async def request_rollback_preview(
    document_id: str,
    request: RollbackPreviewRequest,
    user=Depends(get_verified_user),
    db=Depends(get_async_session),
):
    preview = await prepare_rollback_preview(
        db,
        ObjectStore(),
        user.id,
        document_id,
        target_revision=request.target_revision,
        expected_current_revision=request.expected_current_revision,
        is_admin=user.role == 'admin',
    )
    return {
        'id': preview.id,
        'document_id': preview.document_id,
        'status': preview.status,
        'diff': preview.diff,
        'error': preview.error,
        'base_revision': preview.base_revision,
        'base_sha256': preview.base_sha256,
        'artifact_sha256': preview.artifact_sha256,
        'patch_hash': preview.patch_hash,
        'approval_endpoint': f'/api/v1/agent-runtime/previews/{preview.id}/commit',
        'approval_required': True,
    }


@router.post('/documents/{document_id}/tasks')
async def start_resource_task(document_id: str, request: ResourceTaskRequest,
                              user=Depends(get_verified_user), db=Depends(get_async_session)):
    doc = await accessible_document(db, document_id, user.id, 'read', is_admin=user.role == 'admin')
    if request.chat_id and not await document_in_chat_scope(db, doc, request.chat_id, set()):
        raise HTTPException(404, 'Document is not available in this conversation')
    task = await create_summary_task(db, doc, user.id, request.chat_id)
    return {'task_id': task.id, 'status': task.status, 'kind': task.kind,
            'status_endpoint': f'/api/v1/agent-runtime/tasks/{task.id}',
            'cancel_endpoint': f'/api/v1/agent-runtime/tasks/{task.id}/cancel',
            'resume_endpoint': f'/api/v1/agent-runtime/tasks/{task.id}/resume'}


@router.get('/tasks/{task_id}')
async def resource_task_status(task_id: str, evidence_offset: int = 0, evidence_limit: int = 100,
                               include_analysis: bool = True,
                               trace_after: int | None = None,
                               user=Depends(get_verified_user), db=Depends(get_async_session)):
    result = await get_summary_task(
        db, task_id, user.id, evidence_offset=evidence_offset, evidence_limit=evidence_limit
    )
    doc = await accessible_document(db, result['document_id'], user.id, 'read', is_admin=user.role == 'admin')
    task = (await db.execute(select(ResourceTask).where(ResourceTask.id == task_id))).scalar_one()
    if task.chat_id and not await document_in_chat_scope(db, doc, task.chat_id, set()):
        raise HTTPException(404, 'Task not found')
    if task.kind == 'analysis':
        from .document_analysis_tasks import paginate_analysis, verify_analysis_scope

        await verify_analysis_scope(db, task)
        if include_analysis:
            result['analysis'] = await paginate_analysis(db, task_id, evidence_offset, evidence_limit)
        if trace_after is not None:
            from .document_analysis_trace import read_analysis_trace

            if trace_after < 0:
                raise HTTPException(400, 'trace_after must be non-negative')
            result['trace'] = await read_analysis_trace(db, task_id, trace_after)
    return result


@router.post('/tasks/{task_id}/cancel')
async def cancel_resource_task(task_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    task = (await db.execute(select(ResourceTask).where(
        ResourceTask.id == task_id, ResourceTask.owner_id == user.id
    ))).scalar_one_or_none()
    if not task:
        raise HTTPException(404, 'Task not found')
    await accessible_document(db, task.document_id, user.id, 'read', is_admin=user.role == 'admin')
    if task.kind == 'analysis':
        from .document_analysis_tasks import verify_analysis_scope

        await verify_analysis_scope(db, task)
    task = await request_task_cancel(db, task_id, user.id)
    return {'task_id': task.id, 'status': task.status, 'cancel_requested': task.cancel_requested}


@router.post('/tasks/{task_id}/resume')
async def resume_resource_task(task_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    task = (await db.execute(select(ResourceTask).where(
        ResourceTask.id == task_id, ResourceTask.owner_id == user.id
    ))).scalar_one_or_none()
    if not task:
        raise HTTPException(404, 'Task not found')
    doc = await accessible_document(db, task.document_id, user.id, 'read', is_admin=user.role == 'admin')
    if task.kind == 'analysis':
        from .document_analysis_tasks import verify_analysis_scope

        await verify_analysis_scope(db, task)
    resumed = await resume_summary_task(db, task_id, user.id, doc)
    return {'task_id': resumed.id, 'status': resumed.status,
            'completed_units': resumed.completed_units, 'total_units': resumed.total_units}


@router.get('/index-jobs/{job_id}')
async def get_index_job(job_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    from .models import ResourceIndexJob

    job = (await db.execute(select(ResourceIndexJob).where(ResourceIndexJob.id == job_id))).scalar_one_or_none()
    if not job:
        raise HTTPException(404, 'Index job not found')
    doc = await accessible_document(db, job.document_id, user.id, 'read', is_admin=user.role == 'admin')
    return {
        'job_id': job.id,
        'document_id': job.document_id,
        'filename': doc.filename,
        'revision': job.revision,
        'status': 'completed' if job.status == 'ready' else job.status,
        'error': job.error,
    }


@router.post('/chats/{chat_id}/messages/{message_id}/resume-resource')
async def resume_chat_resource_wait(
    chat_id: str,
    message_id: str,
    request: Request,
    user=Depends(get_verified_user),
    db=Depends(get_async_session),
):
    from weai.models.chats.repository import Chats
    from .resource_wait_watcher import fetch_resource_progress, schedule_resource_wait_watcher

    chat = await Chats.get_accessible_chat_by_id(chat_id, user, db=db, permission='write')
    if not chat:
        raise HTTPException(404, 'Chat not found')
    message = await Chats.get_message_by_id_and_message_id(chat_id, message_id)
    if not message:
        raise HTTPException(404, 'Message not found')

    meta = message.get('meta') or {}
    progress = meta.get('resource_task_progress') or {}
    task_id = progress.get('task_id')
    index_job_id = progress.get('index_job_id')
    if task_id:
        task = (
            await db.execute(select(ResourceTask).where(ResourceTask.id == task_id, ResourceTask.owner_id == user.id))
        ).scalar_one_or_none()
        if not task:
            raise HTTPException(404, 'Task not found')
        doc = await accessible_document(db, task.document_id, user.id, 'read', is_admin=user.role == 'admin')
        if task.status in {'failed', 'cancelled'}:
            await resume_summary_task(db, task_id, user.id, doc)
        pending_wait = {'reason': 'resource_summary_task_pending', 'task_ids': [task_id], 'index_job_ids': []}
    elif index_job_id:
        pending_wait = {'reason': 'resource_index_pending', 'task_ids': [], 'index_job_ids': [index_job_id]}
    else:
        raise HTTPException(409, 'No resumable resource wait on this message.')

    updated = await fetch_resource_progress(pending_wait, user.id)
    await Chats.upsert_message_to_chat_by_id_and_message_id(
        chat_id,
        message_id,
        {'done': False, 'meta': {'resource_task_progress': updated}},
        touch=False,
    )
    schedule_resource_wait_watcher(
        request.app,
        chat_id=chat_id,
        message_id=message_id,
        owner_id=user.id,
        session_id=meta.get('session_id'),
        pending_wait=pending_wait,
    )
    return {'status': True, 'resource_task_progress': updated}


@router.get('/documents/{document_id}/previews')
async def list_previews(document_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    await accessible_document(db, document_id, user.id, 'read', is_admin=user.role == 'admin')
    previews = (await db.execute(select(Preview).where(Preview.document_id == document_id,
                                                       Preview.owner_id == user.id)
                                 .order_by(Preview.created_at.desc()).limit(10))).scalars().all()
    return [{'id': item.id, 'status': item.status, 'diff': item.diff, 'error': item.error,
             'operations': item.operations, 'base_revision': item.base_revision,
             'base_sha256': item.base_sha256, 'artifact_sha256': item.artifact_sha256,
             'patch_hash': item.patch_hash} for item in previews]


@router.get('/previews/{preview_id}')
async def get_preview(preview_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    preview = (await db.execute(select(Preview).where(Preview.id == preview_id, Preview.owner_id == user.id))).scalar_one_or_none()
    if not preview:
        raise HTTPException(404, 'Preview not found')
    document = await accessible_document(db, preview.document_id, user.id, 'read', is_admin=user.role == 'admin')
    await ensure_preview_hashes(db, ObjectStore(), preview)
    return {'id': preview.id, 'document_id': preview.document_id, 'status': preview.status,
            'diff': preview.diff, 'operations': preview.operations, 'error': preview.error,
            'base_revision': preview.base_revision, 'base_sha256': preview.base_sha256,
            'artifact_sha256': preview.artifact_sha256, 'patch_hash': preview.patch_hash,
            'filename': document.filename}


@router.get('/previews/{preview_id}/content')
async def get_preview_content(preview_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    preview = (await db.execute(select(Preview).where(Preview.id == preview_id, Preview.owner_id == user.id))).scalar_one_or_none()
    if not preview or not preview.preview_key or preview.status not in {'ready', 'committed'}:
        raise HTTPException(404, 'Preview file not found')
    doc = await accessible_document(db, preview.document_id, user.id, 'read', is_admin=user.role == 'admin')
    content = await ObjectStore().get(preview.preview_key)
    if preview.artifact_sha256 and hashlib.sha256(content).hexdigest() != preview.artifact_sha256:
        raise HTTPException(503, {'code': 'preview_integrity_failure', 'message': 'Preview failed its checksum check.'})
    return Response(content, media_type=doc.mime_type,
                    headers={'Content-Disposition': f"attachment; filename*=UTF-8''{quote('preview-' + doc.filename)}"})


@router.post('/previews/{preview_id}/retry')
async def retry_preview(preview_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    preview = (await db.execute(select(Preview).where(
        Preview.id == preview_id, Preview.owner_id == user.id
    ).with_for_update())).scalar_one_or_none()
    if not preview:
        raise HTTPException(404, 'Preview not found')
    if preview.status != 'failed':
        raise HTTPException(409, 'Only failed previews can be retried')
    if preview.operations == [{'op': 'sandbox_publish'}]:
        raise HTTPException(409, 'Rerun the sandbox and create a new preview for this generated artifact')
    doc = await accessible_document(db, preview.document_id, user.id, 'write', is_admin=user.role == 'admin')
    if doc.current_revision != preview.base_revision:
        raise HTTPException(409, 'Document changed since this preview was created; ask the agent to create a new preview')
    try:
        preview.operations = normalize_operations(preview.operations)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    preview.status = 'pending'
    preview.error = None
    preview.diff = None
    preview.preview_key = None
    preview.artifact_sha256 = None
    preview.patch_hash = None
    preview.lease_until = None
    await db.commit()
    return {'id': preview.id, 'status': preview.status}


@router.post('/previews/{preview_id}/commit')
async def commit(preview_id: str, approval: PreviewApprovalRequest,
                 request: Request,
                 idempotency_key: str | None = Header(default=None, alias='Idempotency-Key'),
                 user=Depends(get_verified_user), db=Depends(get_async_session)):
    revision, job = await publish_revision(
        db, ObjectStore(), user.id, preview_id, user.role == 'admin', approval=approval.model_dump(),
        idempotency_key=idempotency_key,
    )
    from .revision_service import dispatch_pending_outbox

    await dispatch_pending_outbox(db, request, revision.id)
    return {'revision': revision.number, 'sync_job_id': job.id if job else None,
            'sync_status': job.status if job else 'local_only'}


@router.post('/documents/{document_id}/sync/retry')
async def retry_sync(document_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    doc = await accessible_document(db, document_id, user.id, 'write', is_admin=user.role == 'admin')
    job = (await db.execute(select(SyncJob).where(SyncJob.document_id == doc.id, SyncJob.status == 'failed')
                            .order_by(SyncJob.created_at).limit(1))).scalar_one_or_none()
    if not job or job.status != 'failed':
        raise HTTPException(409, 'No failed sync job to retry')
    if job.error and ('Drive conflict:' in job.error or 'no longer has edit access' in job.error):
        raise HTTPException(409, 'Reimport the Drive file or restore access before creating a new revision')
    job.status = 'pending'
    job.attempts = 0
    job.error = None
    await db.commit()
    return {'sync_job_id': job.id, 'status': job.status}



@router.get('/drive/status')
async def drive_status(user=Depends(get_verified_user), db=Depends(get_async_session)):
    return await get_google_workspace_service().get_status(user.id)


@router.get('/drive/picker-token')
async def drive_picker_token(request: Request = None, user=Depends(get_verified_user), db=Depends(get_async_session)):
    from weai.integrations.google_workspace.registry import active_scope_profile
    from weai.models.config import Config
    try:
        grant = await get_google_workspace_service().get_access_token(user.id)
        content = {key: grant[key] for key in ('access_token', 'expires_at', 'account_email')}
        app_id = await Config.get('google_drive.app_id') or os.getenv('GOOGLE_DRIVE_APP_ID', '')
        scope_profile = await active_scope_profile(db=db)
        content.update(connected=True, app_id=app_id, scope_profile=scope_profile)
        return JSONResponse(content, headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'})
    except GoogleWorkspaceConnectionError as exc:
        return JSONResponse({'connected': False, 'access_token': None, 'reason': exc.code},
                            status_code=exc.status_code, headers={'Cache-Control': 'no-store'})


_DRIVE_FOLDER_MIME = 'application/vnd.google-apps.folder'
_DRIVE_FILE_TYPE_MIMES: dict[str, tuple[str, ...]] = {
    'sheets': (
        'application/vnd.google-apps.spreadsheet',
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        'application/vnd.ms-excel',
        'text/csv',
    ),
    'docs': (
        'application/vnd.google-apps.document',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'application/msword',
        'text/plain',
        'text/markdown',
    ),
    'slides': (
        'application/vnd.google-apps.presentation',
        'application/vnd.openxmlformats-officedocument.presentationml.presentation',
        'application/vnd.ms-powerpoint',
    ),
    'pdf': ('application/pdf',),
}
_DRIVE_ORDER_MAP: dict[str, str] = {
    'modified': 'modifiedTime desc',
    'viewed': 'viewedByMeTime desc,modifiedTime desc',
    'name': 'name',
}


def _escape_drive_query(value: str) -> str:
    return value.replace('\\', '\\\\').replace("'", "\\'")


def _build_drive_files_query(
    *,
    view: str = 'recent',
    folder_id: str | None = None,
    q: str | None = None,
    file_type: str = 'all',
) -> str:
    clauses = ['trashed = false']
    search = (q or '').strip()
    fid = (folder_id or '').strip()

    if search:
        escaped = _escape_drive_query(search)
        clauses.append(f"name contains '{escaped}'")
    elif fid:
        clauses.append(f"'{_escape_drive_query(fid)}' in parents")
    elif view == 'my_drive':
        clauses.append("'root' in parents")
    elif view == 'shared':
        clauses.append('sharedWithMe = true')
    elif view == 'starred':
        clauses.append('starred = true')
    elif view == 'recent':
        clauses.append(f"mimeType != '{_DRIVE_FOLDER_MIME}'")

    mimes = _DRIVE_FILE_TYPE_MIMES.get(file_type)
    if mimes:
        allow_folders = not search and (bool(fid) or view in ('my_drive', 'shared', 'shared_drives'))
        mime_list = [*mimes, _DRIVE_FOLDER_MIME] if allow_folders else list(mimes)
        mime_expr = ' or '.join(f"mimeType = '{m}'" for m in mime_list)
        clauses.append(f'({mime_expr})')

    return ' and '.join(clauses)


def _normalize_drive_file(item: dict) -> dict:
    owners = item.get('owners') or []
    owner = owners[0] if owners and isinstance(owners[0], dict) else {}
    mime = item.get('mimeType') or ''
    size_raw = item.get('size')
    try:
        size_bytes = int(size_raw) if size_raw is not None else None
    except (TypeError, ValueError):
        size_bytes = None
    return {
        'id': item.get('id') or '',
        'name': item.get('name') or '',
        'mime_type': mime,
        'is_folder': mime == _DRIVE_FOLDER_MIME,
        'is_shared_drive': False,
        'modified_time': item.get('modifiedTime') or '',
        'viewed_time': item.get('viewedByMeTime') or '',
        'size': size_bytes,
        'url': item.get('webViewLink') or '',
        'owner': owner.get('displayName') or owner.get('emailAddress') or '',
        'starred': bool(item.get('starred')),
        'shared': bool(item.get('shared')),
        'drive_id': item.get('driveId') or None,
    }


@router.get('/drive/files')
async def list_drive_files(
    view: str = 'recent',
    folder_id: str | None = None,
    drive_id: str | None = None,
    q: str | None = None,
    file_type: str = 'all',
    order_by: str = 'modified',
    page_token: str | None = None,
    page_size: int = 40,
    user=Depends(get_verified_user),
    db=Depends(get_async_session),
):
    import httpx
    from weai.integrations.google_workspace.registry import active_scope_profile

    try:
        grant = await get_google_workspace_service().get_access_token(user.id)
    except GoogleWorkspaceConnectionError as exc:
        return JSONResponse(
            {'connected': False, 'reason': exc.code, 'detail': exc.message},
            status_code=exc.status_code,
            headers={'Cache-Control': 'no-store'},
        )

    scope_profile = await active_scope_profile(db=db)
    headers = {'Authorization': f"Bearer {grant['access_token']}"}
    clamped_size = max(1, min(int(page_size or 40), 100))
    search = (q or '').strip()

    async with httpx.AsyncClient(timeout=15.0) as client:
        if view == 'shared_drives' and not drive_id and not search:
            params: dict[str, object] = {'pageSize': clamped_size}
            if page_token:
                params['pageToken'] = page_token
            resp = await client.get(
                'https://www.googleapis.com/drive/v3/drives',
                headers=headers,
                params=params,
            )
            if resp.status_code >= 400:
                detail = resp.text[:300]
                raise HTTPException(
                    status_code=502 if resp.status_code >= 500 else resp.status_code,
                    detail=f'Google Drive API error: {detail}',
                )
            payload = resp.json()
            items = [
                {
                    'id': d.get('id') or '',
                    'name': d.get('name') or '',
                    'mime_type': _DRIVE_FOLDER_MIME,
                    'is_folder': True,
                    'is_shared_drive': True,
                    'modified_time': '',
                    'viewed_time': '',
                    'size': None,
                    'url': f"https://drive.google.com/drive/folders/{d.get('id') or ''}",
                    'owner': 'Shared Drive',
                    'starred': False,
                    'shared': True,
                    'drive_id': d.get('id') or '',
                }
                for d in (payload.get('drives') or [])
                if d.get('id')
            ]
            return JSONResponse(
                {
                    'items': items,
                    'next_page_token': payload.get('nextPageToken'),
                    'account_email': grant.get('account_email') or '',
                    'scope_profile': scope_profile,
                },
                headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'},
            )

        effective_folder = (folder_id or '').strip() or (drive_id.strip() if drive_id and not search else None)
        query = _build_drive_files_query(
            view=view,
            folder_id=effective_folder,
            q=search,
            file_type=file_type,
        )
        base_order = _DRIVE_ORDER_MAP.get(order_by, 'modifiedTime desc')
        if view == 'recent' and order_by == 'modified' and not search and not effective_folder:
            order_clause = 'viewedByMeTime desc,modifiedTime desc'
        elif not search and (bool(effective_folder) or view in ('my_drive', 'shared', 'shared_drives')):
            order_clause = f'folder,{base_order}'
        else:
            order_clause = base_order

        params = {
            'q': query,
            'pageSize': clamped_size,
            'orderBy': order_clause,
            'supportsAllDrives': 'true',
            'includeItemsFromAllDrives': 'true',
            'fields': (
                'nextPageToken,'
                'files(id,name,mimeType,modifiedTime,viewedByMeTime,size,'
                'webViewLink,owners(displayName,emailAddress),starred,shared,driveId)'
            ),
        }
        if drive_id:
            params['corpora'] = 'drive'
            params['driveId'] = drive_id
        else:
            params['corpora'] = 'allDrives'
        if page_token:
            params['pageToken'] = page_token

        resp = await client.get(
            'https://www.googleapis.com/drive/v3/files',
            headers=headers,
            params=params,
        )
        if resp.status_code >= 400:
            detail = resp.text[:300]
            raise HTTPException(
                status_code=502 if resp.status_code >= 500 else resp.status_code,
                detail=f'Google Drive API error: {detail}',
            )
        payload = resp.json()
        items = [_normalize_drive_file(item) for item in (payload.get('files') or []) if item.get('id')]
        return JSONResponse(
            {
                'items': items,
                'next_page_token': payload.get('nextPageToken'),
                'account_email': grant.get('account_email') or '',
                'scope_profile': scope_profile,
            },
            headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'},
        )


@router.get('/drive/connect')
async def connect_drive(request: Request, user=Depends(get_verified_user)):
    redirect = await get_google_workspace_service().begin_authorization(
        request, user, return_to=request.query_params.get('return_to'))
    response = JSONResponse({'authorization_url': redirect.headers['location']}, headers={'Cache-Control': 'no-store'})
    for key, value in redirect.raw_headers:
        if key.lower() == b'set-cookie':
            response.raw_headers.append((key, value))
    return response


@router.delete('/drive/connection')
async def disconnect_drive(user=Depends(get_verified_user)):
    await get_google_workspace_service().disconnect(user.id)
    return {'connected': False}


@router.get('/drive/callback')
async def drive_callback(request: Request):
    raise HTTPException(410, 'Reconnect Google Workspace using /drive/connect; this callback is retired.')
