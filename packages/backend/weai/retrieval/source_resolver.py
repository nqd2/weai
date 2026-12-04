from __future__ import annotations

import asyncio
import logging

from weai.env import (
    BYPASS_RETRIEVAL_ACCESS_CONTROL,
    ENABLE_ADMIN_CHAT_ACCESS,
    RAG_SOURCE_METADATA_KEYS,
    USE_SLIM,
)
from weai.models.access_grants import AccessGrants
from weai.models.chats.repository import Chats
from weai.models.config import Config
from weai.models.files import Files
from weai.models.folders import Folders
from weai.models.knowledge import Knowledges
from weai.models.users import UserModel
from weai.retrieval.access import filter_accessible_collections
from weai.retrieval.external import retrieve_external_knowledge
from weai.retrieval.search import get_all_items_from_collections, query_collection
from weai.retrieval.url_content import get_content_from_url
from weai.utils.access_control.files import get_owner_accessible_folder_files, has_access_to_file
from weai.utils.access_control.folders import has_folder_access
from weai.utils.message_tree import get_content_from_message, get_message_list

log = logging.getLogger(__name__)


def filter_source_metadata(metadata: dict) -> dict:
    """Keep allowed metadata; expose uploaded-file pages as 1-based for the model."""
    result = {key: metadata[key] for key in RAG_SOURCE_METADATA_KEYS if metadata.get(key) is not None}
    if metadata.get('file_id') and not metadata.get('external'):
        page = result.get('page')
        if type(page) is float and page.is_integer():
            page = int(page)
        if type(page) is int and page >= 0:
            result['page'] = page + 1
    return result


async def get_sources_from_items(
    request,
    items,
    queries,
    embedding_function,
    k,
    reranking_function,
    k_reranker,
    r,
    hybrid_bm25_weight,
    hybrid_search,
    full_context=False,
    user: UserModel | None = None,
):
    log.debug('items: %s %s %s %s %s', items, queries, embedding_function, reranking_function, full_context)

    bypass_embedding_and_retrieval = await Config.get('rag.bypass_embedding_and_retrieval')
    if USE_SLIM and not await Config.get('rag.embedding_engine'):
        # Chat attachments use the extracted text already stored with the file.
        # Do not initialize pgvector when this slim deployment has no embedding provider.
        bypass_embedding_and_retrieval = True
    extracted_collections = []
    query_results = []
    folder_items = set()
    expanded_folders = set()

    items = list(items)
    for item in items:
        if item.get('type') != 'folder' or not user:
            continue
        folder_id = item.get('id')
        if not folder_id or folder_id in expanded_folders:
            continue
        expanded_folders.add(folder_id)

        folder = await Folders.get_folder_by_id(folder_id)
        if folder and (user.role == 'admin' or await has_folder_access(user.id, folder, 'read', db=None)):
            files = await get_owner_accessible_folder_files(folder)
            folder_items.update((entry.get('type'), entry.get('id')) for entry in files if isinstance(entry, dict))
            items.extend(files)

    for item in items:
        query_result = None
        collection_names = []

        if item.get('type') == 'text':
            if item.get('context') == 'full':
                if item.get('file'):
                    query_result = {
                        'documents': [[item.get('file', {}).get('data', {}).get('content')]],
                        'metadatas': [[item.get('file', {}).get('meta', {})]],
                    }

            if query_result is None:
                if item.get('collection_name'):
                    collection_names.append(item.get('collection_name'))
                elif item.get('file'):
                    query_result = {
                        'documents': [[item.get('file', {}).get('data', {}).get('content')]],
                        'metadatas': [[item.get('file', {}).get('meta', {})]],
                    }
                else:
                    query_result = {
                        'documents': [[item.get('content')]],
                        'metadatas': [[{'name': item.get('name')}]],
                    }

        elif item.get('type') == 'chat':
            chat = await Chats.get_chat_by_id(item.get('id'))
            has_read_access = bool(
                chat and ((user.role == 'admin' and ENABLE_ADMIN_CHAT_ACCESS) or chat.user_id == user.id)
            )

            if chat and not has_read_access and chat.folder_id:
                folder = await Folders.get_folder_by_id(chat.folder_id)
                has_read_access = folder and await has_folder_access(user.id, folder, 'read', db=None)

            if has_read_access:
                messages_map = chat.chat.get('history', {}).get('messages', {})
                message_id = chat.chat.get('history', {}).get('currentId')

                if messages_map and message_id:
                    message_list = get_message_list(messages_map, message_id)
                    message_history = '\n'.join(
                        [
                            f'#### {m.get("role", "user").capitalize()}\n{get_content_from_message(m) or ""}\n'
                            for m in message_list
                        ]
                    )

                    query_result = {
                        'documents': [[message_history]],
                        'metadatas': [[{'file_id': chat.id, 'name': chat.title}]],
                    }

        elif item.get('type') == 'url':
            content, docs = await get_content_from_url(request, item.get('url'))
            if docs:
                query_result = {
                    'documents': [[content]],
                    'metadatas': [[{'url': item.get('url'), 'name': item.get('url')}]],
                }
        elif item.get('type') == 'file':
            if item.get('context') == 'full' or bypass_embedding_and_retrieval:
                if item.get('file', {}).get('data', {}).get('content', ''):
                    query_result = {
                        'documents': [[item.get('file', {}).get('data', {}).get('content', '')]],
                        'metadatas': [
                            [
                                {
                                    'file_id': item.get('id'),
                                    'name': item.get('name'),
                                    **item.get('file').get('data', {}).get('metadata', {}),
                                }
                            ]
                        ],
                    }
                elif item.get('id'):
                    file_object = await Files.get_file_by_id(item.get('id'))
                    if file_object and (
                        user.role == 'admin'
                        or file_object.user_id == user.id
                        or await has_access_to_file(item.get('id'), 'read', user)
                        or ('file', item.get('id')) in folder_items
                    ):
                        query_result = {
                            'documents': [[file_object.data.get('content', '')]],
                            'metadatas': [
                                [
                                    {
                                        'file_id': item.get('id'),
                                        'name': file_object.filename,
                                        'source': file_object.filename,
                                    }
                                ]
                            ],
                        }
            else:
                file_id = item.get('id')
                if file_id:
                    if BYPASS_RETRIEVAL_ACCESS_CONTROL:
                        if item.get('legacy'):
                            collection_names.append(f'{file_id}')
                        else:
                            collection_names.append(f'file-{file_id}')
                    else:
                        file_object = await Files.get_file_by_id(file_id)
                        if file_object and (
                            user.role == 'admin'
                            or file_object.user_id == user.id
                            or await has_access_to_file(file_id, 'read', user)
                            or ('file', file_id) in folder_items
                        ):
                            if item.get('legacy'):
                                collection_names.append(f'{file_id}')
                            else:
                                collection_names.append(f'file-{file_id}')

        elif item.get('type') == 'collection':
            knowledge_base = await Knowledges.get_knowledge_by_id(item.get('id'))

            if knowledge_base and (
                user.role == 'admin'
                or knowledge_base.user_id == user.id
                or await AccessGrants.has_access(
                    user_id=user.id,
                    resource_type='knowledge',
                    resource_id=knowledge_base.id,
                    permission='read',
                )
                or ('collection', item.get('id')) in folder_items
            ):
                if (knowledge_base.meta or {}).get('source') == 'external':
                    query_result = await retrieve_external_knowledge(
                        request,
                        knowledge_base,
                        queries=queries,
                        count=k,
                        user=user,
                    )
                    extracted_collections.append(knowledge_base.id)

                else:
                    if item.get('context') == 'full' or bypass_embedding_and_retrieval:
                        files = await Knowledges.get_files_by_id(knowledge_base.id)

                        documents = []
                        metadatas = []
                        for file in files:
                            documents.append(file.data.get('content', ''))
                            metadatas.append(
                                {
                                    'file_id': file.id,
                                    'name': file.filename,
                                    'source': file.filename,
                                }
                            )

                        query_result = {
                            'documents': [documents],
                            'metadatas': [metadatas],
                        }
                    else:
                        if item.get('legacy'):
                            if BYPASS_RETRIEVAL_ACCESS_CONTROL:
                                collection_names = item.get('collection_names', [])
                            else:
                                files = await Knowledges.get_files_by_id(knowledge_base.id)
                                owned_names = {f'file-{f.id}' for f in files}
                                owned_names.add(knowledge_base.id)
                                valid_names = [n for n in (item.get('collection_names') or []) if n in owned_names]
                                collection_names = valid_names if valid_names else [knowledge_base.id]
                        else:
                            collection_names.append(item['id'])

        elif item.get('docs'):
            query_result = {
                'documents': [[doc.get('content') for doc in item.get('docs')]],
                'metadatas': [[doc.get('metadata') for doc in item.get('docs')]],
            }
        elif item.get('type') == 'web_search' and item.get('collection_name'):
            collection_names.append(item['collection_name'])
        elif item.get('collection_name'):
            if BYPASS_RETRIEVAL_ACCESS_CONTROL:
                collection_names.append(item['collection_name'])
            else:
                log.debug(
                    "get_sources_from_items: ignoring untrusted direct collection_name '%s' on item without type",
                    item.get('collection_name'),
                )
        elif item.get('collection_names'):
            if BYPASS_RETRIEVAL_ACCESS_CONTROL:
                collection_names.extend(item['collection_names'])
            else:
                log.debug(
                    'get_sources_from_items: ignoring untrusted direct collection_names on item without type',
                )

        if query_result is None and collection_names:
            collection_names = set(collection_names).difference(extracted_collections)
            if not collection_names:
                log.debug('skipping %s as it has already been extracted', item)
                continue

            if user and (item.get('type'), item.get('id')) not in folder_items:
                collection_names = await filter_accessible_collections(collection_names, user)
                if not collection_names:
                    log.debug('access denied for all collections in item %s', item)
                    continue

            try:
                if full_context:
                    query_result = await asyncio.to_thread(get_all_items_from_collections, collection_names)
                else:
                    query_result = await query_collection(
                        request,
                        collection_names=collection_names,
                        queries=queries,
                        embedding_function=embedding_function,
                        k=k,
                        user=user,
                    )
            except Exception as e:
                log.exception(e)

            extracted_collections.extend(collection_names)

        if query_result:
            if 'data' in item:
                del item['data']
            query_results.append({**query_result, 'file': item})

    sources = []
    for query_result in query_results:
        try:
            if 'documents' in query_result and 'metadatas' in query_result:
                source = {
                    'source': query_result['file'],
                    'document': query_result['documents'][0],
                    'metadata': query_result['metadatas'][0],
                }
                if 'distances' in query_result and query_result['distances']:
                    source['distances'] = query_result['distances'][0]

                sources.append(source)
        except Exception as e:
            log.exception(e)

    file_ids = {
        metadata['file_id']
        for source in sources
        for metadata in source['metadata']
        if isinstance(metadata, dict) and metadata.get('file_id') and not metadata.get('external')
    }
    if file_ids:
        file_names = {
            file.id: (file.meta or {}).get('name') for file in await Files.get_file_metadatas_by_ids(list(file_ids))
        }
        for source in sources:
            for metadata in source['metadata']:
                if isinstance(metadata, dict) and metadata.get('external'):
                    continue
                file_name = file_names.get(metadata.get('file_id')) if isinstance(metadata, dict) else None
                if file_name:
                    if metadata.get('source') == metadata.get('name'):
                        metadata['source'] = file_name
                    metadata['name'] = file_name
    return sources
