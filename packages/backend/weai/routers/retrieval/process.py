from __future__ import annotations

import io
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from langchain_core.documents import Document
from sqlalchemy.ext.asyncio import AsyncSession

from weai.models.config import Config
from weai.constants import ERROR_MESSAGES
from weai.events.catalog import EVENTS
from weai.events.bus import publish_event
from weai.internal.db import get_async_session
from weai.models.files import Files
from weai.retrieval.ingestion import (
    BatchProcessFilesForm,
    BatchProcessFilesResponse,
    ProcessFileForm,
    ProcessTextForm,
    ProcessUrlForm,
    ProcessUrlResponse,
    _fetch_url,
    _validate_collection_access,
    process_file,
    process_files_batch,
    save_docs_to_vector_db,
)
from weai.retrieval.loaders.youtube import YoutubeLoader, YoutubeTranscriptError
from weai.retrieval.model_factory import RETRIEVAL_CONFIG_KEYS
from weai.retrieval.url_content import get_content_from_url, is_youtube_url
from weai.retrieval.vector.async_client import ASYNC_VECTOR_DB_CLIENT
from weai.retrieval.web_search_service import SearchForm, process_web_search
from weai.utils.auth import get_verified_user
from weai.utils.text_utils import calculate_sha256_string

log = logging.getLogger(__name__)

router = APIRouter()


@router.post('/process/file')
async def process_file_route(
    request: Request,
    form_data: ProcessFileForm,
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    return await process_file(request, form_data, user=user, db=db)


@router.post('/process/text')
async def process_text(
    request: Request,
    form_data: ProcessTextForm,
    user=Depends(get_verified_user),
):
    collection_name = form_data.collection_name
    if collection_name is None:
        collection_name = calculate_sha256_string(form_data.content)
    else:
        await _validate_collection_access([collection_name], user, access_type='write')

    docs = [
        Document(
            page_content=form_data.content,
            metadata={'name': form_data.name, 'created_by': user.id},
        )
    ]
    text_content = form_data.content
    log.debug('text_content: %s', text_content)

    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    result = await run_in_threadpool(save_docs_to_vector_db, request, docs, collection_name, config, user=user)
    if result:
        await publish_event(
            request,
            EVENTS.RETRIEVAL_CONTENT_PROCESSED,
            actor=user,
            subject_id=collection_name,
            subject_type='retrieval.collection',
            data={'name': form_data.name, 'content_preview': text_content[:300]},
        )
        return {
            'status': True,
            'collection_name': collection_name,
            'content': text_content,
        }
    else:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=ERROR_MESSAGES.DEFAULT(),
        )


@router.post('/process/url', response_model=ProcessUrlResponse)
async def process_url(
    request: Request,
    form_data: ProcessUrlForm,
    process: bool = Query(True, description='Whether to process and save the content'),
    user=Depends(get_verified_user),
):
    try:
        if is_youtube_url(form_data.url):
            result = await process_web(request, form_data, process=process, user=user)
            return {
                'status': True,
                'type': 'youtube',
                'name': form_data.url,
                'url': form_data.url,
                'collection_name': result.get('collection_name'),
                'content': result.get('content'),
            }

        config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
        try:
            url_result = await _fetch_url(form_data.url, config['rag.file.max_size'])
        except HTTPException:
            raise
        except Exception as e:
            log.exception(e)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=ERROR_MESSAGES.DEFAULT(e, f'Could not read content from {form_data.url}'),
            )

        if url_result['kind'] == 'web':
            result = await process_web(request, form_data, process=process, user=user)
            return {
                'status': True,
                'type': 'web',
                'name': form_data.url,
                'url': form_data.url,
                'collection_name': result.get('collection_name'),
                'content': result.get('content'),
            }

        from weai.routers.files import upload_file_handler

        is_image = url_result['content_type'].startswith('image/')
        file = UploadFile(
            file=io.BytesIO(url_result['data']),
            filename=url_result['filename'],
            headers={'content-type': url_result['content_type']},
        )
        uploaded_file = await upload_file_handler(
            request,
            file=file,
            metadata={'source_url': form_data.url},
            process=process and not is_image,
            process_in_background=False,
            user=user,
        )
        file_data = uploaded_file.model_dump() if hasattr(uploaded_file, 'model_dump') else uploaded_file
        file_id = file_data.get('id') if isinstance(file_data, dict) else None
        if file_id:
            refreshed_file = await Files.get_file_by_id(file_id)
            if refreshed_file:
                file_data = refreshed_file.model_dump()
        return {
            'status': True,
            'type': 'image' if is_image else 'file',
            'name': url_result['filename'],
            'url': form_data.url,
            'collection_name': (file_data.get('meta') or {}).get('collection_name'),
            'file': file_data,
        }
    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(e, 'Error processing URL'),
        )


@router.post('/process/youtube')
@router.post('/process/web')
async def process_web(
    request: Request,
    form_data: ProcessUrlForm,
    process: bool = Query(True, description='Whether to process and save the content'),
    overwrite: bool = Query(True, description='Whether to overwrite existing collection'),
    user=Depends(get_verified_user),
):
    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())

    try:
        content, docs = await get_content_from_url(request, form_data.url, config=config)
    except HTTPException:
        raise
    except YoutubeTranscriptError as e:
        log.warning('YouTube transcript unavailable for %s: %s', form_data.url, e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(e, f'Could not read content from {form_data.url}'),
        )

    # web loaders swallow fetch errors and return no documents
    if not docs:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(f'Could not read content from {form_data.url}'),
        )

    try:
        log.debug('text_content: %s', content)

        if process:
            collection_name = form_data.collection_name
            if not collection_name:
                collection_name = calculate_sha256_string(form_data.url)[:63]
            else:
                await _validate_collection_access([collection_name], user, access_type='write')

            if not config['web.search.bypass_embedding_and_retrieval']:
                await run_in_threadpool(
                    save_docs_to_vector_db,
                    request,
                    docs,
                    collection_name,
                    config,
                    overwrite=overwrite,
                    add=(not overwrite),
                    user=user,
                )
            else:
                collection_name = None

            return {
                'status': True,
                'collection_name': collection_name,
                'filename': form_data.url,
                'content': content,
                'file': {
                    'data': {
                        'content': content,
                    },
                    'meta': {
                        'name': form_data.url,
                        'source': form_data.url,
                    },
                },
            }
        else:
            return {
                'status': True,
                'content': content,
            }
    except HTTPException:
        raise
    except Exception as e:
        log.exception(e)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(e, 'Error querying knowledge base'),
        )


@router.post('/process/web/search')
async def process_web_search_route(
    request: Request,
    form_data: SearchForm,
    user=Depends(get_verified_user),
):
    return await process_web_search(request, form_data, user=user)


@router.post('/process/files/batch', response_model=BatchProcessFilesResponse)
async def process_files_batch_route(
    request: Request,
    form_data: BatchProcessFilesForm,
    user=Depends(get_verified_user),
):
    return await process_files_batch(request, form_data, user=user)
