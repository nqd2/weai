"""Shared knowledge-base service helpers (upload limits, metadata embeddings, access checks)."""

from __future__ import annotations

import asyncio
import logging

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from weai.constants import ERROR_MESSAGES
from weai.models.access_grants import AccessGrants
from weai.models.config import Config
from weai.models.files import FileModel, Files
from weai.models.knowledge import Knowledges
from weai.retrieval.vector.async_client import ASYNC_VECTOR_DB_CLIENT
from weai.storage.provider import Storage

log = logging.getLogger(__name__)

# Knowledge that sits unread serves no one. Let what is
# stored here find the ones who need it.
KNOWLEDGE_BASES_COLLECTION = 'knowledge-bases'


async def delete_file_resource(file: FileModel, db: AsyncSession) -> bool:
    try:
        file_collection = f'file-{file.id}'
        if await ASYNC_VECTOR_DB_CLIENT.has_collection(collection_name=file_collection):
            await ASYNC_VECTOR_DB_CLIENT.delete_collection(collection_name=file_collection)
    except Exception as e:
        log.debug('This was most likely caused by bypassing embedding processing')
        log.debug(e)

    result = await Files.delete_file_by_id(file.id, db=db)
    if result and file.path:
        try:
            await asyncio.to_thread(Storage.delete_file, file.path)
        except Exception as e:
            log.debug(e)

    return result


async def embed_knowledge_base_metadata(
    request: Request,
    knowledge_base_id: str,
    name: str,
    description: str,
) -> bool:
    """Generate and store embedding for knowledge base."""
    try:
        content = f'{name}\n\n{description}' if description else name
        embedding = await request.app.state.EMBEDDING_FUNCTION(
            content, prefix=await Config.get('rag.embedding_content_prefix')
        )
        await ASYNC_VECTOR_DB_CLIENT.upsert(
            collection_name=KNOWLEDGE_BASES_COLLECTION,
            items=[
                {
                    'id': knowledge_base_id,
                    'text': content,
                    'vector': embedding,
                    'metadata': {
                        'knowledge_base_id': knowledge_base_id,
                    },
                }
            ],
        )
        return True
    except Exception as e:
        log.error(f'Failed to embed knowledge base {knowledge_base_id}: {e}')
        return False


async def remove_knowledge_base_metadata_embedding(knowledge_base_id: str) -> bool:
    """Remove knowledge base embedding."""
    try:
        await ASYNC_VECTOR_DB_CLIENT.delete(
            collection_name=KNOWLEDGE_BASES_COLLECTION,
            ids=[knowledge_base_id],
        )
        return True
    except Exception as e:
        log.debug('Failed to remove embedding for %s: %s', knowledge_base_id, e)
        return False


def is_external_knowledge(knowledge) -> bool:
    return (knowledge.meta or {}).get('source') == 'external'


def external_knowledge_error():
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail='External knowledge bases are read-only.',
    )


async def _verify_directory_in_knowledge(
    id: str,
    directory_id: str | None,
    db: AsyncSession,
    detail: str = ERROR_MESSAGES.NOT_FOUND,
):
    """Verify a caller-supplied directory belongs to the knowledge base in the URL. Unset means the root level."""
    if not directory_id:
        return None

    directory = await Knowledges.get_directory_by_id(directory_id, db=db)
    if not directory or directory.knowledge_id != id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=detail,
        )


async def check_knowledge_upload_limits(
    knowledge_id: str,
    count: int,
    *,
    batch: bool = False,
    file_size: int | None = None,
    exclude_file_ids: list[str] | None = None,
    db=None,
) -> None:
    if batch:
        batch_limit = await Config.get('knowledge.max_upload_count')
        if batch_limit is not None and count > int(batch_limit):
            raise HTTPException(400, f'You can only upload a maximum of {batch_limit} file(s) per batch.')

    knowledge = await Knowledges.get_knowledge_by_id(knowledge_id, db=db)
    if not knowledge:
        raise HTTPException(404, ERROR_MESSAGES.NOT_FOUND)
    limits = await Knowledges.get_file_limits(knowledge.meta)

    if file_size is not None:
        for max_size in (await Config.get('rag.file.max_size'), limits['max_file_size']):
            if max_size and file_size > int(max_size) * 1024 * 1024:
                raise HTTPException(413, ERROR_MESSAGES.FILE_TOO_LARGE(size=f'{max_size} MB'))

    limit = limits['max_file_count']
    if limit is not None and count > 0:
        current_count = await Knowledges.get_file_count_by_id(
            knowledge_id, include_pending=True, exclude_file_ids=exclude_file_ids, db=db
        )
        if current_count + count > int(limit):
            raise HTTPException(400, f'Knowledge base file limit exceeded ({limit} files maximum).')


async def _verify_knowledge_write_access(id: str, user, db: AsyncSession):
    """Verify the user has write access to the knowledge base. Returns the knowledge model."""
    knowledge = await Knowledges.get_knowledge_by_id(id=id, db=db)
    if not knowledge:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )
    if is_external_knowledge(knowledge):
        external_knowledge_error()
    if (
        knowledge.user_id != user.id
        and not await AccessGrants.has_access(
            user_id=user.id,
            resource_type='knowledge',
            resource_id=knowledge.id,
            permission='write',
            db=db,
        )
        and user.role != 'admin'
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )
    return knowledge
