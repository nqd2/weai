"""Sandbox workspace input synchronization and execution helpers for Agent Runtime."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path, PurePosixPath

from fastapi import HTTPException
from sqlalchemy import select

from weai.documents.library import (
    chat_attachment_file_ids,
    list_chat_documents,
    set_chat_document_access,
)
from weai.documents.models import Document
from weai.documents.resource_uploads import register_chat_upload
from weai.documents.storage import ObjectStore
from weai.internal.db import get_async_db
from weai.utils.chat_id import is_saved_chat_id

from ..sandbox import SandboxClient
from ..workspace_files import project_upload_ids, raw_input_entries
from . import document_read


def _workspace_id(user: dict, chat_id: str | None) -> str:
    if not chat_id:
        raise HTTPException(400, 'A chat identifier is required for a private workspace')
    return hashlib.sha256(f'{user["id"]}:{chat_id}'.encode()).hexdigest()


async def _sandbox_input_entries(
    db,
    user: dict,
    chat_id: str | None,
    files: list[dict] | None,
    resource_scope_ids: list[str] | None = None,
    *,
    folder_id: str | None = None,
) -> tuple[dict[str, int | str], dict[str, object], dict[str, str]]:
    file_ids = document_read._file_ids(files)
    scope_ids = {str(file_id) for file_id in resource_scope_ids or []}
    scope_restricted = resource_scope_ids is not None
    if scope_restricted:
        file_ids.intersection_update(scope_ids)
    if is_saved_chat_id(chat_id):
        attached_ids = await chat_attachment_file_ids(db, chat_id, user['id'])
        if scope_restricted:
            attached_ids = [file_id for file_id in attached_ids if str(file_id) in scope_ids]
        file_ids.update(attached_ids)
    store = ObjectStore()
    docs: dict[str, Document] = {}
    for file_id in file_ids:
        document = await register_chat_upload(db, user['id'], file_id, store)
        if document:
            docs[document.id] = document
            if is_saved_chat_id(chat_id):
                await set_chat_document_access(db, chat_id, user['id'], document.id, True)
    if is_saved_chat_id(chat_id):
        for document in await list_chat_documents(db, chat_id, user['id'], user.get('role') == 'admin'):
            if (
                not scope_restricted
                or str(document.source_file_id or document.id) in scope_ids
                or document.id in scope_ids
            ):
                docs[document.id] = document
    project_ids = await project_upload_ids(db, folder_id, user)
    if scope_restricted:
        project_ids.intersection_update(scope_ids)
    raw_ids = file_ids - {doc.source_file_id for doc in docs.values()}
    if len(docs) + len(raw_ids | project_ids) > 30:
        raise HTTPException(413, 'Workspace exceeds 30 input files')
    remaining_bytes = 40 * 1024 * 1024
    input_revisions: dict[str, int | str] = {}
    loaders: dict[str, object] = {}
    for doc in sorted(docs.values(), key=lambda item: item.id):
        doc = await document_read._scoped_document(db, doc.id, user, chat_id, files, 'read', resource_scope_ids)
        from weai.documents.models import Revision

        revision = (
            await db.execute(
                select(Revision).where(Revision.document_id == doc.id, Revision.number == doc.current_revision)
            )
        ).scalar_one()
        remaining_bytes -= revision.size
        if remaining_bytes < 0:
            raise HTTPException(413, 'Workspace inputs exceed 40 MB')
        name = Path(doc.filename).name
        input_path = f'inputs/{doc.id}/{name}'
        input_revisions[input_path] = revision.number

        async def _load_doc(rev=revision, s=store):
            from weai.documents.service import get_verified_revision_content

            return base64.b64encode(await get_verified_revision_content(s, rev)).decode()

        loaders[input_path] = _load_doc

    raw_revs, raw_loaders, prefetched = await raw_input_entries(
        db,
        user,
        raw_ids,
        project_ids,
        remaining_bytes=remaining_bytes,
        remaining_files=30 - len(input_revisions),
    )
    return {**input_revisions, **raw_revs}, {**loaders, **raw_loaders}, prefetched


async def _sandbox_inputs(
    db,
    user: dict,
    chat_id: str | None,
    files: list[dict] | None,
    resource_scope_ids: list[str] | None = None,
    *,
    folder_id: str | None = None,
) -> tuple[dict[str, str], dict[str, int | str]]:
    input_revisions, loaders, prefetched = await _sandbox_input_entries(
        db, user, chat_id, files, resource_scope_ids, folder_id=folder_id
    )
    inputs = dict(prefetched)
    for path, loader in loaders.items():
        inputs[path] = await loader()
    return inputs, input_revisions


def _build_input_evidence(input_revisions: dict[str, int | str]) -> list[dict]:
    from weai.documents.provenance import evidence_id

    input_evidence = []
    for input_path, revision in input_revisions.items():
        parts = PurePosixPath(input_path).parts
        if len(parts) < 3:
            continue
        document_id = parts[2] if len(parts) == 4 else parts[1]
        identifier = evidence_id(document_id, str(revision), None, None, 'sandbox-input')
        input_evidence.append(
            {
                'resource_id': document_id,
                'revision': revision,
                'input_path': input_path,
                'evidence_id': identifier,
            }
        )
    return input_evidence


async def _sync_workspace_context(
    client,
    user: dict,
    files: list[dict] | None,
    chat_id: str | None,
    resource_scope_ids: list[str] | None = None,
    folder_id: str | None = None,
) -> tuple[str, dict[str, int | str], dict[str, str]]:
    """Verify chat access and synchronize only missing/changed inputs into the sandbox."""
    workspace_id = _workspace_id(user, chat_id)
    async with get_async_db() as db:
        if is_saved_chat_id(chat_id):
            from weai.models.chats.repository import Chats

            chat = await Chats.get_chat_by_id_and_user_id(chat_id, user['id'], db=db)
            if not chat:
                raise HTTPException(404, 'Chat not found')
            folder_id = chat.folder_id
        input_revisions, loaders, prefetched = await _sandbox_input_entries(
            db, user, chat_id, files, resource_scope_ids, folder_id=folder_id
        )

    if hasattr(client, 'sync'):
        check = await client.sync(workspace_id, input_revisions, {})
        missing = list(check.get('missing_paths') or [])
        if not check.get('synced') or missing:
            delta_inputs: dict[str, str] = {}
            for path in missing:
                if path in prefetched:
                    delta_inputs[path] = prefetched[path]
                elif path in loaders:
                    delta_inputs[path] = await loaders[path]()
            await client.sync(workspace_id, input_revisions, delta_inputs)
        return workspace_id, input_revisions, {}

    eager_inputs = dict(prefetched)
    for path, loader in loaders.items():
        eager_inputs[path] = await loader()
    return workspace_id, input_revisions, eager_inputs


async def _execute_document(
    payload: dict,
    user: dict | None,
    files: list[dict] | None,
    chat_id: str | None,
    resource_scope_ids: list[str] | None = None,
    folder_id: str | None = None,
) -> dict:
    if not user or not user.get('id'):
        return {'error': 'User context unavailable'}
    client = SandboxClient()
    workspace_id, input_revisions, eager_inputs = await _sync_workspace_context(
        client, user, files, chat_id, resource_scope_ids, folder_id=folder_id
    )
    payload.update(
        {'workspace_id': workspace_id, 'inputs': eager_inputs, 'input_revisions': input_revisions}
    )
    result = await client.run(payload)
    if isinstance(result, dict) and not result.get('error') and result.get('status') not in {'failed', 'error'}:
        input_evidence = _build_input_evidence(input_revisions)
        result['input_evidence'] = input_evidence
        result['evidence_ids'] = [item['evidence_id'] for item in input_evidence]
    return result
