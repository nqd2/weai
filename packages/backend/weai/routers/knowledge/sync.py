from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from weai.config.retrieval import ENABLE_KNOWLEDGE_FILE_RETENTION
from weai.internal.db import get_async_session
from weai.models.files import Files
from weai.models.knowledge import Knowledges
from weai.retrieval.knowledge_service import (
    _verify_knowledge_write_access,
    check_knowledge_upload_limits,
    delete_file_resource,
)
from weai.retrieval.vector.async_client import ASYNC_VECTOR_DB_CLIENT
from weai.utils.auth import get_verified_user

log = logging.getLogger(__name__)

router = APIRouter()


class FileManifestEntry(BaseModel):
    filename: str  # basename: "readme.md"
    path: str  # relative dir: "docs/api" or "" for root
    checksum: str  # SHA-256 of raw bytes
    size: int


class SyncDiffForm(BaseModel):
    manifest: list[FileManifestEntry]


class SyncDiffResponse(BaseModel):
    added: list[dict]  # [{filename, path}] — new files
    modified: list[dict]  # [{filename, path, stale_file_id}] — changed files
    deleted: list[dict]  # [{file_id, filename}] — files to remove
    mkdir: list[str]  # directory paths to create
    rmdir: list[str]  # directory IDs to remove
    unmodified_count: int
    directory_map: dict[str, str]  # existing path → directory ID


@router.post('/{id}/sync/diff', response_model=SyncDiffResponse)
async def sync_knowledge_diff(
    id: str,
    form_data: SyncDiffForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """
    Compare a local file manifest against the knowledge base to determine
    which files need uploading, removing, and which directories to create/remove.
    """
    await _verify_knowledge_write_access(id, user, db)

    # Index existing state
    existing_directories = await Knowledges.get_all_directories(id, db=db)

    # Build directory path lookups
    directory_path_by_id: dict[str, str] = {}
    directory_id_by_path: dict[str, str] = {}
    for directory in existing_directories:
        segments = [directory.name]
        parent_id = directory.parent_id
        while parent_id:
            parent = next((d for d in existing_directories if d.id == parent_id), None)
            if not parent:
                break
            segments.insert(0, parent.name)
            parent_id = parent.parent_id
        full_path = '/'.join(segments)
        directory_path_by_id[directory.id] = full_path
        directory_id_by_path[full_path] = directory.id

    # Retry uploads left pending by a restart after an hour.
    pending_files = {
        (
            directory_path_by_id.get(file.meta.data.get('directory_id'), ''),
            file.filename,
            file.meta.model_dump().get('file_hash'),
        )
        for file in await Files.get_pending_files_for_knowledge(id, db=db)
        if file.created_at >= int(time.time()) - 3600
    }
    knowledge_files = await Knowledges.get_files_with_directory_ids(id, db=db)

    # Index existing files by (path, filename) → {file_id, checksum}
    indexed_files: dict[tuple[str, str], dict] = {}
    for file_model, directory_id in knowledge_files:
        file_path = directory_path_by_id.get(directory_id, '') if directory_id else ''
        stored_checksum = (file_model.meta or {}).get('file_hash')
        indexed_files[(file_path, file_model.filename)] = {
            'file_id': file_model.id,
            'checksum': stored_checksum,
        }

    # Diff files
    added: list[dict] = []
    modified: list[dict] = []
    deleted: list[dict] = []
    unmodified_count = 0
    manifest_keys: set[tuple[str, str]] = set()

    for entry in form_data.manifest:
        key = (entry.path, entry.filename)
        manifest_keys.add(key)

        if key not in indexed_files and (*key, entry.checksum) in pending_files:
            unmodified_count += 1
            continue

        if key not in indexed_files:
            added.append({'filename': entry.filename, 'path': entry.path})
        elif indexed_files[key]['checksum'] != entry.checksum:
            modified.append(
                {
                    'filename': entry.filename,
                    'path': entry.path,
                    'stale_file_id': indexed_files[key]['file_id'],
                }
            )
        else:
            unmodified_count += 1

    for key, file_info in indexed_files.items():
        if key not in manifest_keys:
            deleted.append({'file_id': file_info['file_id'], 'filename': key[1]})

    changed_keys = {(entry['path'], entry['filename']) for entry in added + modified}
    await check_knowledge_upload_limits(
        id,
        len(added) + len(modified),
        file_size=max(
            (entry.size for entry in form_data.manifest if (entry.path, entry.filename) in changed_keys), default=0
        ),
        batch=True,
        exclude_file_ids=[entry['file_id'] for entry in deleted] + [entry['stale_file_id'] for entry in modified],
        db=db,
    )

    # Diff directories
    required_directory_paths: set[str] = set()
    for entry in form_data.manifest:
        if entry.path:
            segments = entry.path.split('/')
            for depth in range(len(segments)):
                required_directory_paths.add('/'.join(segments[: depth + 1]))

    mkdir = sorted([p for p in required_directory_paths if p not in directory_id_by_path], key=lambda p: p.count('/'))

    orphaned_directory_paths = set(directory_id_by_path) - required_directory_paths
    rmdir = [directory_id_by_path[p] for p in orphaned_directory_paths]

    return SyncDiffResponse(
        added=added,
        modified=modified,
        deleted=deleted,
        mkdir=mkdir,
        rmdir=rmdir,
        unmodified_count=unmodified_count,
        directory_map=directory_id_by_path,
    )


# Sync Knowledge Cleanup


class SyncCleanupForm(BaseModel):
    file_ids: list[str]  # file IDs to delete
    dir_ids: list[str] = []  # directory IDs to rmdir


@router.post('/{id}/sync/cleanup')
async def sync_knowledge_cleanup(
    id: str,
    form_data: SyncCleanupForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """
    Remove stale files and orphaned directories from a knowledge base
    after an incremental sync.
    """
    await _verify_knowledge_write_access(id, user, db)

    # Remove deleted files
    for file_id in form_data.file_ids:
        file = await Files.get_file_by_id(file_id, db=db)
        if not file:
            continue

        # Only clean up files that belong to this knowledge base.
        if not await Knowledges.has_file(id, file_id, db=db):
            continue

        await Knowledges.remove_file_from_knowledge_by_id(id, file_id, db=db)

        try:
            await ASYNC_VECTOR_DB_CLIENT.delete(collection_name=id, filter={'file_id': file_id})
            if file.hash:
                await ASYNC_VECTOR_DB_CLIENT.delete(collection_name=id, filter={'hash': file.hash})
        except Exception:
            pass

        linked_knowledges = await Knowledges.get_knowledges_by_file_id(file_id, db=db)
        if (
            not ENABLE_KNOWLEDGE_FILE_RETENTION
            and not linked_knowledges
            and (file.user_id == user.id or user.role == 'admin')
        ):
            await delete_file_resource(file, db)

    # Remove orphaned directories (children before parents)
    for dir_id in reversed(form_data.dir_ids):
        # Only delete directories that belong to this knowledge base.
        directory = await Knowledges.get_directory_by_id(dir_id, db=db)
        if not directory or directory.knowledge_id != id:
            continue
        await Knowledges.delete_directory(dir_id, move_files_to_parent=False, db=db)

    return {'status': True}
