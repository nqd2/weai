"""Scoped document listing, reading, and search tools for Agent Runtime."""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select

from weai.documents.library import (
    accessible_document,
    chat_attachment_file_ids,
    document_in_chat_scope,
    list_chat_documents,
    set_chat_document_access,
)
from weai.documents.models import Document
from weai.documents.resource_uploads import register_chat_upload
from weai.documents.storage import ObjectStore
from weai.internal.db import get_async_db
from weai.utils.chat_id import is_saved_chat_id


def _file_ids(files: list[dict] | None) -> set[str]:
    return {
        str(item['id'])
        for item in files or []
        if isinstance(item, dict) and item.get('id') and item.get('type', 'file') in {'file', 'image'}
    }


async def list_editable_documents(
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
) -> list[dict]:
    """List documents attached to or explicitly allowed in this chat."""
    if not __user__ or not __user__.get('id'):
        return []
    user_id = __user__['id']
    file_ids = _file_ids(__files__)
    async with get_async_db() as db:
        if is_saved_chat_id(__chat_id__):
            file_ids.update(await chat_attachment_file_ids(db, __chat_id__, user_id))
        attached: list[Document] = []
        store = ObjectStore()
        for file_id in file_ids:
            document = await register_chat_upload(db, user_id, file_id, store)
            if document:
                attached.append(document)
                if is_saved_chat_id(__chat_id__):
                    await set_chat_document_access(db, __chat_id__, user_id, document.id, True)

        docs = {doc.id: doc for doc in attached}
        if is_saved_chat_id(__chat_id__):
            for document in await list_chat_documents(db, __chat_id__, user_id, __user__.get('role') == 'admin'):
                docs[document.id] = document
        scope_ids = {str(file_id) for file_id in __resource_scope_ids__ or []}
        return [
            {
                'id': doc.id,
                'filename': doc.filename,
                'revision': doc.current_revision,
                'folder_id': doc.folder_id,
                'description': doc.description,
            }
            for doc in sorted(docs.values(), key=lambda item: item.filename.casefold())
            if not scope_ids or str(doc.source_file_id or doc.id) in scope_ids or doc.id in scope_ids
        ]


async def _scoped_document(
    db,
    document_id: str,
    user: dict,
    chat_id: str | None,
    files: list[dict] | None,
    permission: str,
    resource_scope_ids: list[str] | None = None,
) -> Document:
    doc = await accessible_document(db, document_id, user['id'], permission, is_admin=user.get('role') == 'admin')
    if not await document_in_chat_scope(db, doc, chat_id if is_saved_chat_id(chat_id) else None, _file_ids(files)):
        raise HTTPException(404, 'Document is not available in this conversation')
    scope_ids = {str(file_id) for file_id in resource_scope_ids or []}
    if scope_ids and str(doc.source_file_id or doc.id) not in scope_ids and doc.id not in scope_ids:
        raise HTTPException(404, 'Document is outside the scope of this task')
    return doc


async def read_editable_document(
    document_id: str,
    offset: int = 0,
    limit: int = 20000,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
) -> dict:
    """Read a bounded text section of a document allowed in this conversation."""
    if not __user__:
        return {'error': 'User context unavailable'}
    if offset < 0 or limit < 1 or limit > 20000:
        return {'error': 'offset must be non-negative and limit must be between 1 and 20000'}
    async with get_async_db() as db:
        doc = await _scoped_document(db, document_id, __user__, __chat_id__, __files__, 'read', __resource_scope_ids__)
        from weai.documents.models import Revision

        revision = (
            await db.execute(
                select(Revision).where(Revision.document_id == doc.id, Revision.number == doc.current_revision)
            )
        ).scalar_one()
        from weai.documents.resource_service import ensure_revision_index

        _count, pending_job_id, failed_job_id = await ensure_revision_index(
            db,
            ObjectStore(),
            doc,
            revision,
        )
        if pending_job_id:
            return {
                'status': 'pending',
                'document_id': doc.id,
                'filename': doc.filename,
                'revision': revision.number,
                'index_job_ids': [pending_job_id],
                'coverage_complete': False,
                'evidence_ids': [],
            }
        if failed_job_id:
            return {
                'status': 'failed',
                'code': 'resource_index_failed',
                'document_id': doc.id,
                'filename': doc.filename,
                'revision': revision.number,
                'index_job_ids': [failed_job_id],
                'coverage_complete': False,
                'evidence_ids': [],
            }
        from weai.documents.chunks import document_range_evidence, read_document_range

        text, total_characters = await read_document_range(
            db,
            doc.id,
            revision.number,
            offset,
            limit,
        )
        return document_range_evidence(
            doc.id,
            doc.filename,
            revision.number,
            offset,
            text,
            total_characters,
        )


async def search_editable_document(
    document_id: str,
    query: str,
    limit: int = 8,
    __user__: dict = None,
    __files__: list[dict] = None,
    __chat_id__: str = None,
    __resource_scope_ids__: list[str] = None,
) -> dict:
    """Search indexed document content and return versioned source evidence."""
    if not __user__:
        return {'error': 'User context unavailable'}
    if not query.strip() or limit < 1 or limit > 20:
        return {'error': 'query must be non-empty and limit must be between 1 and 20'}
    async with get_async_db() as db:
        doc = await _scoped_document(db, document_id, __user__, __chat_id__, __files__, 'read', __resource_scope_ids__)
        from weai.documents.chunks import search_document_chunks
        from weai.documents.models import Revision

        revision = (
            await db.execute(
                select(Revision).where(Revision.document_id == doc.id, Revision.number == doc.current_revision)
            )
        ).scalar_one()
        from weai.documents.resource_service import ensure_revision_index

        _count, pending_job_id, failed_job_id = await ensure_revision_index(
            db,
            ObjectStore(),
            doc,
            revision,
        )
        if pending_job_id:
            return {
                'status': 'pending',
                'document_id': doc.id,
                'filename': doc.filename,
                'revision': revision.number,
                'query': query,
                'index_job_ids': [pending_job_id],
                'coverage_complete': False,
                'search_complete': False,
                'evidence_ids': [],
                'results': [],
            }
        if failed_job_id:
            return {
                'status': 'failed',
                'code': 'resource_index_failed',
                'document_id': doc.id,
                'filename': doc.filename,
                'revision': revision.number,
                'query': query,
                'index_job_ids': [failed_job_id],
                'coverage_complete': False,
                'search_complete': False,
                'evidence_ids': [],
                'results': [],
            }
        matches = await search_document_chunks(db, doc.id, revision.number, query, limit)
        return {
            'status': 'succeeded',
            'document_id': doc.id,
            'filename': doc.filename,
            'revision': revision.number,
            'query': query,
            'coverage_complete': False,
            'search_complete': True,
            'resource_id': str(doc.source_file_id or doc.id),
            'searched_resource_ids': [str(doc.source_file_id or doc.id)],
            'evidence_ids': [chunk.id for chunk in matches],
            'results': [
                {
                    'evidence_id': chunk.id,
                    'section': chunk.section,
                    'page': chunk.page,
                    'start_offset': chunk.start_offset,
                    'end_offset': chunk.end_offset,
                    'metadata': chunk.metadata_json,
                    'text': chunk.content,
                }
                for chunk in matches
            ],
        }
