from __future__ import annotations

import asyncio
import io
import logging
import mimetypes
import os
import re
import time
import uuid
from datetime import datetime
from typing import Iterator, Sequence
from urllib.parse import unquote, urlparse

import tiktoken
from fastapi import HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from langchain_core.documents import Document
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
    TokenTextSplitter,
)
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from weai.models.config import Config
from weai.constants import ERROR_MESSAGES
from weai.documents.retrieval import should_bypass_vector_indexing
from weai.env import (
    AIOHTTP_CLIENT_ALLOW_REDIRECTS,
    AIOHTTP_CLIENT_SESSION_SSL,
    RAG_EMBEDDING_BUFFER_SIZE,
    RAG_EMBEDDING_TIMEOUT,
    USE_SLIM,
    USER_AGENT,
)
from weai.events.catalog import EVENTS
from weai.events.bus import publish_event
from weai.internal.db import get_async_db
from weai.models.files import FileModel, Files, FileUpdateForm
from weai.models.knowledge import Knowledges
from weai.retrieval.model_factory import (
    RETRIEVAL_CONFIG_KEYS,
    TIKTOKEN_DISALLOWED_SPECIAL,
    get_splitter_length_function,
    get_transformers_tokenizer,
)
from weai.retrieval.access import filter_accessible_collections
from weai.retrieval.embeddings import get_embedding_function
from weai.retrieval.url_content import build_loader_from_config
from weai.retrieval.vector.async_client import ASYNC_VECTOR_DB_CLIENT
from weai.retrieval.vector.factory import get_vector_db_client
from weai.retrieval.vector.utils import filter_metadata
from weai.utils.ssrf_http import assert_identity_encoding, get_ssrf_safe_session, validate_url
from weai.storage.provider import Storage
from weai.utils.access_control import has_permission
from weai.utils.access_control.files import has_access_to_file
from weai.utils.text_utils import calculate_sha256_string, sanitize_text_for_db

log = logging.getLogger(__name__)


class CollectionNameForm(BaseModel):
    collection_name: str | None = None


class ProcessUrlForm(CollectionNameForm):
    url: str


class ProcessUrlResponse(BaseModel):
    status: bool
    type: str
    name: str
    url: str
    collection_name: str | None = None
    content: str | None = None
    file: dict | None = None


def can_merge_chunks(a: Document, b: Document) -> bool:
    if a.metadata.get('source') != b.metadata.get('source'):
        return False

    a_file_id = a.metadata.get('file_id')
    b_file_id = b.metadata.get('file_id')

    if a_file_id is not None and b_file_id is not None:
        return a_file_id == b_file_id

    return True


def merge_docs_to_target_size(
    request: Request,
    chunks: list[Document],
    config: dict,
) -> list[Document]:
    """
    Best-effort normalization of chunk sizes.

    Attempts to grow small chunks up to a desired minimum size,
    without exceeding the maximum size or crossing source/file
    boundaries.

    Uses forward merging first (absorb the next chunk), then
    backward merging (append into the previous emitted chunk)
    for undersized chunks that can't grow forward.
    """
    min_size = config['rag.chunk_min_size_target']
    max_size = config['rag.chunk_size']

    if min_size <= 0:
        return chunks

    measure = get_splitter_length_function(request, config)

    def _merge_backward(result: list[Document], content: str, chunk: Document) -> bool:
        """Try to append content into the last emitted chunk. Returns True on success."""
        if not result:
            return False
        prev = result[-1]
        if not can_merge_chunks(prev, chunk):
            return False
        merged = f'{prev.page_content}\n\n{content}'
        if measure(merged) > max_size:
            return False
        result[-1] = Document(page_content=merged, metadata={**prev.metadata})
        return True

    def _emit(result: list[Document], content: str, chunk: Document) -> None:
        """Emit a chunk, trying backward merge first if it's undersized."""
        is_undersized = measure(content) < min_size
        if is_undersized and _merge_backward(result, content, chunk):
            return
        result.append(Document(page_content=content, metadata={**chunk.metadata}))

    result: list[Document] = []
    current_chunk: Document | None = None
    current_content: str = ''

    for next_chunk in chunks:
        if current_chunk is None:
            current_chunk = next_chunk
            current_content = next_chunk.page_content
            continue

        # Forward merge: absorb next chunk into current if undersized and fits
        merged_content = f'{current_content}\n\n{next_chunk.page_content}'
        can_merge_forward = (
            can_merge_chunks(current_chunk, next_chunk)
            and measure(current_content) < min_size
            and measure(merged_content) <= max_size
        )

        if can_merge_forward:
            current_content = merged_content
        else:
            _emit(result, current_content, current_chunk)
            current_chunk = next_chunk
            current_content = next_chunk.page_content

    if current_chunk is not None:
        _emit(result, current_content, current_chunk)

    return result


def filter_file_metadata(metadata: dict | None) -> dict:
    metadata = dict(metadata or {})
    data = metadata.pop('data', None)
    if isinstance(data, dict):
        metadata = {**filter_metadata(data), **metadata}
    return filter_metadata(metadata)


def has_duplicate_content(collection_name: str, hash: str, file_id: str | None) -> bool:
    result = get_vector_db_client().query(
        collection_name=collection_name,
        filter={'hash': hash},
    )

    if result is not None and result.ids and len(result.ids) > 0:
        existing_doc_ids = result.ids[0]
        if existing_doc_ids:
            # Check if the existing document belongs to the same file
            # If same file_id, this is a re-add/reindex - allow it
            # If different file_id, this is a duplicate - block it
            existing_file_id = None
            if result.metadatas and result.metadatas[0]:
                existing_file_id = result.metadatas[0][0].get('file_id')

            return existing_file_id != file_id

    return False


def save_docs_to_vector_db(
    request: Request,
    docs,
    collection_name,
    config: dict,
    metadata: dict | None = None,
    overwrite: bool = False,
    split: bool = True,
    add: bool = False,
    user=None,
) -> bool:
    def _get_docs_info(docs: list[Document]) -> str:
        docs_info = set()

        # Trying to select relevant metadata identifying the document.
        for doc in docs:
            metadata = getattr(doc, 'metadata', {})
            doc_name = metadata.get('name', '')
            if not doc_name:
                doc_name = metadata.get('title', '')
            if not doc_name:
                doc_name = metadata.get('source', '')
            if doc_name:
                docs_info.add(doc_name)

        return ', '.join(docs_info)

    log.debug('save_docs_to_vector_db: document %s %s', _get_docs_info(docs), collection_name)

    # Check if entries with the same hash (metadata.hash) already exist
    if metadata and 'hash' in metadata:
        if has_duplicate_content(collection_name, metadata['hash'], metadata.get('file_id')):
            log.info('Document with hash %s already exists', metadata['hash'])
            raise ValueError(ERROR_MESSAGES.DUPLICATE_CONTENT)

    if split:
        if config['rag.enable_markdown_header_text_splitter']:
            log.info('Using markdown header text splitter')
            # Define headers to split on - covering most common markdown header levels
            markdown_splitter = MarkdownHeaderTextSplitter(
                headers_to_split_on=[
                    ('#', 'Header 1'),
                    ('##', 'Header 2'),
                    ('###', 'Header 3'),
                    ('####', 'Header 4'),
                    ('#####', 'Header 5'),
                    ('######', 'Header 6'),
                ],
                strip_headers=False,  # Keep headers in content for context
            )

            split_docs = []
            for doc in docs:
                split_docs.extend(
                    [
                        Document(
                            page_content=split_chunk.page_content,
                            metadata={**doc.metadata},
                        )
                        for split_chunk in markdown_splitter.split_text(doc.page_content)
                    ]
                )

            docs = split_docs
            if config['rag.chunk_min_size_target'] > 0:
                docs = merge_docs_to_target_size(request, docs, config)

        if config['rag.text_splitter'] in ['', 'character']:
            text_splitter = RecursiveCharacterTextSplitter(
                chunk_size=config['rag.chunk_size'],
                chunk_overlap=config['rag.chunk_overlap'],
                add_start_index=True,
            )
            docs = text_splitter.split_documents(docs)
        elif config['rag.text_splitter'] == 'token':
            log.info('Using token text splitter: %s', config['rag.tiktoken_encoding_name'])

            tiktoken.get_encoding(str(config['rag.tiktoken_encoding_name']))
            text_splitter = TokenTextSplitter(
                encoding_name=str(config['rag.tiktoken_encoding_name']),
                chunk_size=config['rag.chunk_size'],
                chunk_overlap=config['rag.chunk_overlap'],
                add_start_index=True,
                disallowed_special=TIKTOKEN_DISALLOWED_SPECIAL,
            )
            docs = text_splitter.split_documents(docs)
        elif config['rag.text_splitter'] == 'token_transformers':
            log.info('Using transformers token text splitter')

            text_splitter = RecursiveCharacterTextSplitter(
                chunk_size=config['rag.chunk_size'],
                chunk_overlap=config['rag.chunk_overlap'],
                length_function=get_splitter_length_function(request, config),
                add_start_index=True,
            )
            docs = text_splitter.split_documents(docs)
        else:
            raise ValueError(ERROR_MESSAGES.DEFAULT('Invalid text splitter'))

    if len(docs) == 0:
        raise ValueError(ERROR_MESSAGES.EMPTY_CONTENT)

    texts = [sanitize_text_for_db(doc.page_content) for doc in docs]
    metadatas = [
        {
            **doc.metadata,
            **(metadata if metadata else {}),
            'embedding_config': {
                'engine': config['rag.embedding_engine'],
                'model': config['rag.embedding_model'],
            },
        }
        for doc in docs
    ]

    try:
        if get_vector_db_client().has_collection(collection_name=collection_name):
            log.info('collection %s already exists', collection_name)

            if overwrite:
                get_vector_db_client().delete_collection(collection_name=collection_name)
                log.info('deleting existing collection %s', collection_name)
            elif add is False:
                log.info('collection %s already exists, overwrite is False and add is False', collection_name)
                return True

        log.info('generating embeddings for %s', collection_name)
        embedding_base_url = (
            config['rag.openai.api_base_url']
            if config['rag.embedding_engine'] == 'openai'
            else config['rag.azure_openai.base_url']
        )
        embedding_api_key = (
            config['rag.openai.api_key']
            if config['rag.embedding_engine'] == 'openai'
            else config['rag.azure_openai.api_key']
        )
        embedding_function = get_embedding_function(
            config['rag.embedding_engine'],
            config['rag.embedding_model'],
            request.app.state.ef,
            embedding_base_url,
            embedding_api_key,
            config['rag.embedding_batch_size'],
            azure_api_version=(
                config['rag.azure_openai.api_version'] if config['rag.embedding_engine'] == 'azure_openai' else None
            ),
            enable_async=config['rag.enable_async_embedding'],
            concurrent_requests=config['rag.embedding_concurrent_requests'],
        )

        batch_size = config['rag.embedding_batch_size']
        buffer_size = RAG_EMBEDDING_BUFFER_SIZE
        if isinstance(batch_size, int) and batch_size > 0:
            # Round up to whole provider batches to preserve request boundaries.
            buffer_size = batch_size * ((buffer_size + batch_size - 1) // batch_size)

        # Run async embedding in sync context using the main event loop
        # This allows the main loop to stay responsive to health checks during long operations
        embedding_timeout = RAG_EMBEDDING_TIMEOUT

        log.info('adding to collection %s', collection_name)
        inserted_ids = []
        try:
            for start in range(0, len(texts), buffer_size):
                buffer_texts = texts[start : start + buffer_size]
                future = asyncio.run_coroutine_threadsafe(
                    embedding_function(
                        [text.replace('\n', ' ') for text in buffer_texts],
                        prefix=config['rag.embedding_content_prefix'],
                        user=user,
                    ),
                    request.app.state.main_loop,
                )
                started_at = time.monotonic()
                try:
                    embeddings = future.result(timeout=embedding_timeout)
                except TimeoutError:
                    future.cancel()
                    raise
                if embedding_timeout is not None:
                    embedding_timeout = max(embedding_timeout - (time.monotonic() - started_at), 0)
                log.info('embeddings generated %s for %s items', len(embeddings), len(buffer_texts))

                items = [
                    {
                        'id': str(uuid.uuid4()),
                        'text': text,
                        'vector': embeddings[idx],
                        'metadata': metadatas[start + idx],
                    }
                    for idx, text in enumerate(buffer_texts)
                ]

                inserted_ids.extend(item['id'] for item in items)
                get_vector_db_client().insert(
                    collection_name=collection_name,
                    items=items,
                )
                del items, embeddings, future
        except Exception:
            if inserted_ids:
                try:
                    if add:
                        get_vector_db_client().delete(collection_name=collection_name, ids=inserted_ids)
                    else:
                        # This call created/replaced the collection; an empty one would make retries skip indexing.
                        get_vector_db_client().delete_collection(collection_name=collection_name)
                except Exception:
                    log.exception('failed to remove partially added items from collection %s', collection_name)
            raise

        log.info('added %s items to collection %s', len(texts), collection_name)
        return True
    except Exception as e:
        log.exception(e)
        raise e


class ProcessFileForm(BaseModel):
    file_id: str
    content: str | None = None
    collection_name: str | None = None


def has_vector_results(result) -> bool:
    return bool(result and result.ids and result.ids[0])


async def process_file(
    request: Request,
    form_data: ProcessFileForm,
    user=None,
    db: AsyncSession | None = None,
):
    """Standalone processing endpoint: index the file, then mark it completed.

    Uploads call index_file directly so they can finish knowledge linking before
    reporting completion.
    """
    result = await index_file(request, form_data, user, db)
    async with get_async_db() as session:
        await Files.update_file_data_by_id(form_data.file_id, {'status': 'completed', 'error': None}, db=session)
    return result


async def index_file(
    request: Request,
    form_data: ProcessFileForm,
    user,
    db: AsyncSession,
):
    """Extract or reuse file content and index it without marking completion.

    The caller marks completion after all its work, including any knowledge linking.
    Note: granular session management is used to prevent connection pool exhaustion.
    The session is committed before external API calls, and updates use a fresh session.
    """
    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    file = await Files.get_file_by_id(form_data.file_id, db=db)
    if file and file.user_id != user.id and user.role != 'admin':
        if not await has_access_to_file(file.id, 'write', user, db=db):
            file = None

    if file:
        try:
            collection_name = form_data.collection_name
            file_collection_name = f'file-{file.id}'

            if collection_name is None:
                collection_name = file_collection_name
            else:
                await _validate_collection_access([collection_name], user, access_type='write')
            collection_names = [collection_name]

            if form_data.content:
                # Update the content in the file
                # Usage: /files/{file_id}/data/content/update, /files/ (audio file upload pipeline)

                try:
                    # /files/{file_id}/data/content/update
                    await ASYNC_VECTOR_DB_CLIENT.delete_collection(collection_name=file_collection_name)
                except Exception:
                    # Audio file upload pipeline
                    pass

                docs = [
                    Document(
                        page_content=form_data.content.replace('<br/>', '\n'),
                        metadata={
                            **filter_file_metadata(file.meta),
                            'name': file.filename,
                            'created_by': file.user_id,
                            'file_id': file.id,
                            'source': file.filename,
                        },
                    )
                ]

                text_content = form_data.content
            elif form_data.collection_name:
                # Add this file to a knowledge collection.
                # Usage: /knowledge/{id}/file/add, /knowledge/{id}/file/update
                # Reuse file-{id} chunks when they exist; otherwise restore file-{id}
                # from stored file content while adding the file to the knowledge collection.

                file_result = await ASYNC_VECTOR_DB_CLIENT.query(
                    collection_name=file_collection_name, filter={'file_id': file.id}
                )
                stored_content = (file.data or {}).get('content')

                if has_vector_results(file_result):
                    # Normal path: reuse the already-processed per-file chunks.
                    docs = [
                        Document(
                            page_content=file_result.documents[0][idx],
                            metadata=file_result.metadatas[0][idx],
                        )
                        for idx, id in enumerate(file_result.ids[0])
                    ]
                elif stored_content is not None:
                    # Repair path: vector chunks are missing, but SQL still has the file text.
                    docs = [
                        Document(
                            page_content=stored_content,
                            metadata={
                                **filter_file_metadata(file.meta),
                                'name': file.filename,
                                'created_by': file.user_id,
                                'file_id': file.id,
                                'source': file.filename,
                            },
                        )
                    ]
                    collection_names.append(file_collection_name)
                else:
                    raise ValueError(ERROR_MESSAGES.EMPTY_CONTENT)

                text_content = stored_content or ''
            else:
                # Process the file and save the content
                # Usage: /files/
                file_path = file.path
                if file_path:
                    file_path = await asyncio.to_thread(Storage.get_file, file_path)
                    loader = build_loader_from_config(config)
                    loader.user = user
                    loader.metadata = {
                        'file_id': file.id,
                        'file_name': file.filename,
                        'file_content_type': file.meta.get('content_type'),
                    }
                    docs = await loader.aload(file.filename, file.meta.get('content_type'), file_path)

                    docs = [
                        Document(
                            page_content=doc.page_content,
                            metadata={
                                **filter_file_metadata(file.meta),
                                **filter_metadata(doc.metadata),
                                'name': file.filename,
                                'created_by': file.user_id,
                                'file_id': file.id,
                                'source': file.filename,
                            },
                        )
                        for doc in docs
                    ]
                else:
                    docs = [
                        Document(
                            page_content=file.data.get('content', ''),
                            metadata={
                                **filter_file_metadata(file.meta),
                                'name': file.filename,
                                'created_by': file.user_id,
                                'file_id': file.id,
                                'source': file.filename,
                            },
                        )
                    ]
                text_content = ' '.join([doc.page_content for doc in docs])

            log.debug('text_content: %s', text_content)
            await Files.update_file_data_by_id(
                file.id,
                {'content': text_content},
                db=db,
            )
            hash = calculate_sha256_string(text_content)

            bypass_vector_indexing = config['rag.bypass_embedding_and_retrieval'] or should_bypass_vector_indexing(
                USE_SLIM,
                config.get('rag.embedding_engine'),
                form_data.collection_name,
            )
            if bypass_vector_indexing:
                await Files.update_file_hash_by_id(file.id, hash, db=db)
                await publish_event(
                    request,
                    EVENTS.RETRIEVAL_CONTENT_PROCESSED,
                    actor=user,
                    subject_id=file.id,
                    subject_type='file',
                    data={'collection_name': None, 'filename': file.filename},
                )
                return {
                    'status': True,
                    'collection_name': None,
                    'filename': file.filename,
                    'content': text_content,
                }
            else:
                try:
                    # Commit any pending changes before the slow embedding step.
                    # Note: file is already a Pydantic model (not ORM), so no expunge needed.
                    await db.commit()

                    # External embedding API takes time (5-60s+).
                    # Subsequent updates use fresh async sessions.
                    # NOTE: save_docs_to_vector_db is a sync function that
                    # calls asyncio.run_coroutine_threadsafe(..., main_loop).result()
                    # which blocks the calling thread.  We MUST run it in a
                    # worker thread to avoid deadlocking the event loop.
                    result = True
                    for name in collection_names:
                        result = await run_in_threadpool(
                            save_docs_to_vector_db,
                            request,
                            docs=docs,
                            collection_name=name,
                            config=config,
                            metadata={
                                'file_id': file.id,
                                'name': file.filename,
                                'hash': hash,
                            },
                            add=(True if form_data.collection_name else False),
                            user=user,
                        )
                    log.info('added %s items to collection %s', len(docs), collection_name)

                    if result:
                        # Fresh session for the final update.
                        async with get_async_db() as session:
                            await Files.update_file_metadata_by_id(
                                file.id,
                                {
                                    'collection_name': collection_name,
                                },
                                db=session,
                            )

                            await Files.update_file_hash_by_id(file.id, hash, db=session)

                            await publish_event(
                                request,
                                EVENTS.RETRIEVAL_CONTENT_PROCESSED,
                                actor=user,
                                subject_id=file.id,
                                subject_type='file',
                                data={'collection_name': collection_name, 'filename': file.filename},
                            )
                            return {
                                'status': True,
                                'collection_name': collection_name,
                                'filename': file.filename,
                                'content': text_content,
                            }
                    else:
                        raise Exception('Error saving document to vector database')
                except Exception as e:
                    raise e

        except Exception as e:
            log.exception(e)
            # Fresh session for error status update.
            async with get_async_db() as session:
                await Files.update_file_data_by_id(
                    file.id,
                    {'status': 'failed', 'error': str(e)},
                    db=session,
                )
                # Clear the hash so the file can be re-uploaded after fixing the issue
                await Files.update_file_hash_by_id(file.id, None, db=session)

            await publish_event(
                request,
                EVENTS.RETRIEVAL_CONTENT_PROCESS_FAILED,
                actor=user,
                subject_id=file.id,
                subject_type='file',
                data={
                    'collection_name': collection_name,
                    'filename': file.filename,
                    'message': f'{file.filename}: {e}',
                },
            )

            if 'No pandoc was found' in str(e):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.PANDOC_NOT_INSTALLED,
                )
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(e),
                )

    else:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND)


class ProcessTextForm(BaseModel):
    name: str
    content: str
    collection_name: str | None = None


async def _fetch_url(url: str, max_size_mb: int | str | None) -> dict:
    await asyncio.to_thread(validate_url, url)
    max_bytes = None
    if max_size_mb:
        try:
            max_bytes = int(max_size_mb) * 1024 * 1024
        except (TypeError, ValueError):
            max_bytes = None

    headers = {'Accept-Encoding': 'identity'} | ({'User-Agent': USER_AGENT} if USER_AGENT else {})

    async with get_ssrf_safe_session() as session:
        async with session.get(
            url, headers=headers, ssl=AIOHTTP_CLIENT_SESSION_SSL, allow_redirects=AIOHTTP_CLIENT_ALLOW_REDIRECTS
        ) as response:
            response.raise_for_status()
            assert_identity_encoding(response.headers.getall('Content-Encoding', ()))

            content_type = response.headers.get('Content-Type', '')
            content_disposition = response.headers.get('Content-Disposition', '')
            content_length = response.headers.get('Content-Length')
            base_content_type = content_type.split(';')[0].strip().lower()
            is_attachment = content_disposition.split(';')[0].strip().lower() == 'attachment'

            chunks = []
            total = 0

            iterator = response.content.iter_chunked(64 * 1024)
            first_chunk = await anext(iterator, b'')

            if not is_attachment and base_content_type in {'text/html', 'application/xhtml+xml'}:
                return {'kind': 'web'}

            if not is_attachment and base_content_type in {'', 'application/octet-stream', 'binary/octet-stream'}:
                sample = first_chunk[:4096].lstrip().lower()
                if (
                    sample.startswith((b'<!doctype html', b'<html', b'<head', b'<body', b'<?xml'))
                    or b'<html' in sample[:1024]
                ):
                    return {'kind': 'web'}

            if max_bytes and content_length:
                try:
                    if int(content_length) > max_bytes:
                        raise HTTPException(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=ERROR_MESSAGES.FILE_TOO_LARGE(size=f'{max_size_mb} MB'),
                        )
                except ValueError:
                    pass

            if first_chunk:
                chunks.append(first_chunk)
                total += len(first_chunk)
                if max_bytes and total > max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=ERROR_MESSAGES.FILE_TOO_LARGE(size=f'{max_size_mb} MB'),
                    )

            async for chunk in iterator:
                if not chunk:
                    continue
                chunks.append(chunk)
                total += len(chunk)
                if max_bytes and total > max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=ERROR_MESSAGES.FILE_TOO_LARGE(size=f'{max_size_mb} MB'),
                    )

            data = b''.join(chunks)

            image_mime = None
            try:
                from PIL import Image

                image = Image.open(io.BytesIO(data))
                image.verify()
                image_mime = Image.MIME.get(image.format) if image.format else None
            except Exception:
                image_mime = None

            if base_content_type.startswith('image/') and image_mime is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=ERROR_MESSAGES.DEFAULT('Invalid image content'),
                )

            filename = ''
            filename_star = re.search(r"filename\*=UTF-8''([^;]+)", content_disposition, re.IGNORECASE)
            filename_plain = re.search(r'filename="?([^";]+)"?', content_disposition, re.IGNORECASE)
            if filename_star:
                filename = unquote(filename_star.group(1))
            elif filename_plain:
                filename = filename_plain.group(1)
            if not filename:
                filename = os.path.basename(urlparse(url).path)
            filename = os.path.basename(filename or 'download')

            resolved_content_type = (
                image_mime or base_content_type or mimetypes.guess_type(filename)[0] or 'application/octet-stream'
            )
            if not os.path.splitext(filename)[1]:
                filename = f'{filename}{mimetypes.guess_extension(resolved_content_type) or ".bin"}'

            return {
                'kind': 'file',
                'data': data,
                'filename': filename,
                'content_type': resolved_content_type,
            }


async def _validate_collection_access(collection_names: list[str], user, access_type: str = 'read') -> None:
    """
    Raise 403 if the user lacks access to any of the requested collections.
    Delegates to the shared filter_accessible_collections utility so the
    access rules stay in one place.
    """
    requested = set(collection_names)
    allowed = await filter_accessible_collections(requested, user, access_type=access_type)
    denied = requested - allowed
    if denied:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )


class BatchProcessFilesForm(BaseModel):
    files: list[FileModel]
    collection_name: str


class BatchProcessFilesResult(BaseModel):
    file_id: str
    status: str
    error: str | None = None


class BatchProcessFilesResponse(BaseModel):
    results: list[BatchProcessFilesResult]
    errors: list[BatchProcessFilesResult]


async def process_files_batch(
    request: Request,
    form_data: BatchProcessFilesForm,
    user=None,
    db=None,
) -> BatchProcessFilesResponse:
    """
    Process a batch of files and save them to the vector database.

    NOTE: We intentionally do NOT use Depends(get_async_session) here.
    The save_docs_to_vector_db() call makes external embedding API calls which
    can take 5-60+ seconds for batch operations. Database operations after
    embedding (Files.update_file_by_id) manage their own short-lived sessions.
    """

    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    collection_name = form_data.collection_name

    if collection_name:
        await _validate_collection_access([collection_name], user, access_type='write')

    file_results: list[BatchProcessFilesResult] = []
    file_errors: list[BatchProcessFilesResult] = []
    file_updates: list[FileUpdateForm] = []
    seen_hashes: set[str] = set()

    # Prepare all documents first
    all_docs: list[Document] = []

    for file in form_data.files:
        try:
            # Ownership check: verify the requesting user owns the file or is an admin
            db_file = await Files.get_file_by_id(file.id, db=db)
            if not db_file:
                file_errors.append(
                    BatchProcessFilesResult(
                        file_id=file.id,
                        status='failed',
                        error='File not found',
                    )
                )
                continue
            if db_file.user_id != user.id and user.role != 'admin':
                file_errors.append(
                    BatchProcessFilesResult(
                        file_id=file.id,
                        status='failed',
                        error='Permission denied: not file owner',
                    )
                )
                continue

            text_content = file.data.get('content', '')
            hash = calculate_sha256_string(text_content)
            if hash in seen_hashes or await run_in_threadpool(has_duplicate_content, collection_name, hash, file.id):
                raise ValueError(ERROR_MESSAGES.DUPLICATE_CONTENT)
            seen_hashes.add(hash)

            docs: list[Document] = [
                Document(
                    page_content=text_content.replace('<br/>', '\n'),
                    metadata={
                        **filter_file_metadata(file.meta),
                        'name': file.filename,
                        'created_by': file.user_id,
                        'file_id': file.id,
                        'source': file.filename,
                        'hash': hash,
                    },
                )
            ]

            all_docs.extend(docs)

            file_updates.append(
                FileUpdateForm(
                    hash=hash,
                    data={'content': text_content},
                )
            )
            file_results.append(BatchProcessFilesResult(file_id=file.id, status='prepared'))

        except Exception as e:
            log.error(f'process_files_batch: Error processing file {file.id}: {str(e)}')
            file_errors.append(BatchProcessFilesResult(file_id=file.id, status='failed', error=str(e)))

    # Save all documents in one batch
    if all_docs:
        try:
            await run_in_threadpool(
                save_docs_to_vector_db,
                request,
                all_docs,
                collection_name,
                config,
                add=True,
                user=user,
            )

            # Update all files with collection name
            for file_update, file_result in zip(file_updates, file_results):
                await Files.update_file_by_id(id=file_result.file_id, form_data=file_update, db=db)
                file_result.status = 'completed'

        except Exception as e:
            log.error(f'process_files_batch: Error saving documents to vector DB: {str(e)}')
            for file_result in file_results:
                file_result.status = 'failed'
                file_errors.append(BatchProcessFilesResult(file_id=file_result.file_id, status='failed', error=str(e)))

    response = BatchProcessFilesResponse(results=file_results, errors=file_errors)
    await publish_event(
        request,
        EVENTS.RETRIEVAL_CONTENT_PROCESSED,
        actor=user,
        subject_id=collection_name,
        subject_type='retrieval.collection',
        data={
            'count': len([item for item in file_results if item.status == 'completed']),
            'errors': len(file_errors),
        },
    )
    return response
