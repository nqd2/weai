"""Document summary task and edit proposal tools for Agent Runtime."""

from __future__ import annotations

from sqlalchemy import select

from weai.documents.edits import normalize_operations
from weai.documents.models import ResourceTask
from weai.documents.service import build_preview, create_preview
from weai.documents.storage import ObjectStore
from weai.internal.db import get_async_db

from . import document_read


async def start_document_summary_task(
    document_id: str,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __event_emitter__=None,
    __resource_scope_ids__: list[str] = None,
    __model__: dict | None = None,
) -> dict:
    """Start a resumable hierarchical summary for a scoped document version."""
    if not __user__:
        return {'error': 'User context unavailable'}
    async with get_async_db() as db:
        doc = await document_read._scoped_document(
            db, document_id, __user__, __chat_id__, __files__, 'read', __resource_scope_ids__
        )
        from ..execution.contracts import ResourceIndexFailed, ResourceIndexPending
        from weai.documents.resource_tasks import create_summary_task

        try:
            task = await create_summary_task(
                db, doc, __user__['id'], __chat_id__, logical_model_id=(__model__ or {}).get('id'),
            )
        except ResourceIndexPending as exc:
            return {
                'status': 'pending',
                'document_id': doc.id,
                'filename': doc.filename,
                'revision': doc.current_revision,
                'index_job_ids': list(exc.job_ids),
            }
        except ResourceIndexFailed as exc:
            return {
                'status': 'failed',
                'code': 'resource_index_failed',
                'document_id': doc.id,
                'filename': doc.filename,
                'revision': doc.current_revision,
                'index_job_ids': list(exc.job_ids),
            }
        if __event_emitter__:
            await __event_emitter__(
                {
                    'type': 'status',
                    'data': {
                        'description': f'Document summary task queued ({task.id})',
                        'done': False,
                    },
                }
            )
        return {
            'task_id': task.id,
            'status': task.status,
            'revision': task.revision,
            'status_endpoint': f'/api/v1/agent-runtime/tasks/{task.id}',
            'cancel_endpoint': f'/api/v1/agent-runtime/tasks/{task.id}/cancel',
            'resume_endpoint': f'/api/v1/agent-runtime/tasks/{task.id}/resume',
        }


async def get_document_task(
    task_id: str,
    evidence_offset: int = 0,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __event_emitter__=None,
    __resource_scope_ids__: list[str] = None,
) -> dict:
    """Read progress and a bounded evidence page for a document task."""
    if not __user__:
        return {'error': 'User context unavailable'}
    async with get_async_db() as db:
        from weai.documents.resource_tasks import get_summary_task

        result = await get_summary_task(db, task_id, __user__['id'], evidence_offset=evidence_offset)
        doc = await document_read._scoped_document(
            db, result['document_id'], __user__, __chat_id__, __files__, 'read', __resource_scope_ids__
        )
        result['filename'] = doc.filename
        result['resource_id'] = str(doc.source_file_id or doc.id)
        is_current_revision = result['revision'] == doc.current_revision
        result['coverage_complete'] = bool(
            is_current_revision
            and result['status'] == 'completed'
            and result.get('result')
            and result.get('evidence_ids')
        )
        if not is_current_revision:
            result.update(
                {
                    'status': 'failed',
                    'coverage_complete': False,
                    'evidence_ids': [],
                    'result': None,
                    'error': 'Document revision changed; this task is not evidence for the current version.',
                }
            )
        if __event_emitter__:
            progress = result['progress']
            await __event_emitter__(
                {
                    'type': 'status',
                    'data': {
                        'description': f'Document task {task_id}: {result["status"]} ({progress["completed_units"]}/{progress["total_units"]})',
                        'done': result['status'] in {'completed', 'failed', 'cancelled'},
                    },
                }
            )
        return result


async def cancel_document_task(
    task_id: str,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
) -> dict:
    if not __user__:
        return {'error': 'User context unavailable'}
    async with get_async_db() as db:
        task = (
            await db.execute(
                select(ResourceTask).where(ResourceTask.id == task_id, ResourceTask.owner_id == __user__['id'])
            )
        ).scalar_one_or_none()
        if not task:
            return {'error': 'Task not found'}
        await document_read._scoped_document(
            db, task.document_id, __user__, __chat_id__, __files__, 'read', __resource_scope_ids__
        )
        from weai.documents.resource_tasks import request_task_cancel

        task = await request_task_cancel(db, task_id, __user__['id'])
        return {'task_id': task.id, 'status': task.status, 'cancel_requested': task.cancel_requested}


async def resume_document_task(
    task_id: str,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
) -> dict:
    if not __user__:
        return {'error': 'User context unavailable'}
    async with get_async_db() as db:
        task = (
            await db.execute(
                select(ResourceTask).where(ResourceTask.id == task_id, ResourceTask.owner_id == __user__['id'])
            )
        ).scalar_one_or_none()
        if not task:
            return {'error': 'Task not found'}
        doc = await document_read._scoped_document(
            db, task.document_id, __user__, __chat_id__, __files__, 'read', __resource_scope_ids__
        )
        from weai.documents.resource_tasks import resume_summary_task

        task = await resume_summary_task(db, task_id, __user__['id'], doc)
        return {
            'task_id': task.id,
            'status': task.status,
            'completed_units': task.completed_units,
            'total_units': task.total_units,
        }


async def propose_document_edit(
    document_id: str,
    operations: list[dict],
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
) -> dict:
    """Create a staged edit preview; a user must review and approve its exact hashes before commit."""
    if not __user__:
        return {'error': 'User context unavailable'}
    async with get_async_db() as db:
        doc = await document_read._scoped_document(
            db, document_id, __user__, __chat_id__, __files__, 'write', __resource_scope_ids__
        )
        try:
            operations = normalize_operations(operations)
        except ValueError as exc:
            return {'error': str(exc)}
        preview = await create_preview(db, doc, __user__['id'], operations)
        store = ObjectStore()
        await build_preview(db, store, preview)
        if preview.status != 'ready':
            return {'error': preview.error or 'Document edit failed', 'preview_id': preview.id}
        return {
            'preview_id': preview.id,
            'status': 'ready',
            'document_id': doc.id,
            'base_revision': preview.base_revision,
            'base_sha256': preview.base_sha256,
            'artifact_sha256': preview.artifact_sha256,
            'patch_hash': preview.patch_hash,
            'diff': preview.diff,
            'approval_endpoint': f'/api/v1/agent-runtime/previews/{preview.id}/commit',
            'approval_required': True,
        }
