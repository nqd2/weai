from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any, Optional

from langchain_classic.retrievers import (
    ContextualCompressionRetriever,
    EnsembleRetriever,
)
from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever

from weai.models.config import Config
from weai.models.users import UserModel
from weai.retrieval.reranking import RerankCompressor
from weai.retrieval.vector.async_client import ASYNC_VECTOR_DB_CLIENT
from weai.retrieval.vector.factory import get_vector_db_client
from weai.retrieval.vector.main import GetResult, SearchResult

log = logging.getLogger(__name__)

CHUNK_HASH_KEY = '_chunk_hash'


def _content_hash(text: str) -> str:
    """SHA-256 hash of text, used as a stable chunk identifier for RRF dedup."""
    return hashlib.sha256(text.encode()).hexdigest()


class BM25Retriever(BaseRetriever):
    docs: list[Document]
    vectorizer: Any
    k: int

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun) -> list[Document]:
        return self.vectorizer.get_top_n(query.split(), self.docs, n=self.k)


class VectorSearchRetriever(BaseRetriever):
    collection_name: Any
    embedding_function: Any
    top_k: int

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun) -> list[Document]:
        return []

    async def _aget_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun,
    ) -> list[Document]:
        embedding = await self.embedding_function(query, await Config.get('rag.embedding_query_prefix'))
        result = await ASYNC_VECTOR_DB_CLIENT.search(
            collection_name=self.collection_name,
            vectors=[embedding],
            limit=self.top_k,
        )

        return _search_result_to_documents(result)


def query_doc(collection_name: str, query_embedding: list[float], k: int, user: UserModel | None = None):
    log.debug('query_doc:doc %s', collection_name)
    result = get_vector_db_client().search(
        collection_name=collection_name,
        vectors=[query_embedding],
        limit=k,
    )

    if result:
        log.info('query_doc:result %s %s', result.ids, result.metadatas)

    return result


def get_doc(collection_name: str, user: UserModel | None = None):
    try:
        log.debug('get_doc:doc %s', collection_name)
        result = get_vector_db_client().get(collection_name=collection_name)

        if result:
            log.info('query_doc:result %s %s', result.ids, result.metadatas)

        return result
    except Exception as e:
        log.exception('Error getting doc %s: %s', collection_name, e)
        raise e


def get_enriched_texts(collection_result: GetResult) -> list[str]:
    enriched_texts = []
    for idx, text in enumerate(collection_result.documents[0]):
        metadata = collection_result.metadatas[0][idx]
        metadata_parts = [text]

        # Add filename (repeat twice for extra weight in BM25 scoring)
        if metadata.get('name'):
            filename = metadata['name']
            filename_tokens = filename.replace('_', ' ').replace('-', ' ').replace('.', ' ')
            metadata_parts.append(f'Filename: {filename} {filename_tokens} {filename_tokens}')

        if metadata.get('title'):
            metadata_parts.append(f'Title: {metadata["title"]}')

        if metadata.get('headings') and isinstance(metadata['headings'], list):
            headings = ' > '.join(str(h) for h in metadata['headings'])
            metadata_parts.append(f'Section: {headings}')

        if metadata.get('source'):
            metadata_parts.append(f'Source: {metadata["source"]}')

        if metadata.get('snippet'):
            metadata_parts.append(f'Snippet: {metadata["snippet"]}')

        enriched_texts.append(' '.join(metadata_parts))

    return enriched_texts


def _search_result_to_documents(result: SearchResult | None) -> list[Document]:
    ids = result.ids[0] if result and result.ids else []
    metadatas = result.metadatas[0] if result and result.metadatas else []
    documents = result.documents[0] if result and result.documents else []
    distances = result.distances[0] if result and result.distances else []

    docs = []
    for idx in range(len(ids)):
        document = documents[idx]
        metadata = dict(metadatas[idx] or {})
        metadata[CHUNK_HASH_KEY] = _content_hash(document)
        if idx < len(distances):
            metadata.setdefault('score', distances[idx])
        docs.append(Document(metadata=metadata, page_content=document))
    return docs


def _supports_native_hybrid_search() -> bool:
    supports_hybrid_search = getattr(ASYNC_VECTOR_DB_CLIENT, 'supports_hybrid_search', None)
    if supports_hybrid_search is not None:
        return bool(supports_hybrid_search)
    return callable(getattr(ASYNC_VECTOR_DB_CLIENT, 'hybrid_search', None))


async def query_doc_with_native_hybrid_search(
    collection_name: str,
    query: str,
    embedding_function,
    k: int,
    reranking_function,
    k_reranker: int,
    r: float,
    hybrid_bm25_weight: float,
) -> Optional[dict]:
    try:
        if not _supports_native_hybrid_search():
            return None

        query_vectors = []
        if hybrid_bm25_weight < 1:
            query_vectors = [await embedding_function(query, await Config.get('rag.embedding_query_prefix'))]

        result = await ASYNC_VECTOR_DB_CLIENT.hybrid_search(
            collection_name=collection_name,
            query=query,
            vectors=query_vectors,
            limit=k,
            hybrid_bm25_weight=hybrid_bm25_weight,
        )
        if result is None:
            return None

        documents = _search_result_to_documents(result)
        if not documents:
            return {'distances': [[]], 'documents': [[]], 'metadatas': [[]]}

        compressor = RerankCompressor(
            embedding_function=embedding_function,
            top_n=k_reranker,
            reranking_function=reranking_function,
            r_score=r,
        )
        compressed = await compressor.acompress_documents(documents, query)

        distances = [d.metadata.get('score') for d in compressed]
        documents = [d.page_content for d in compressed]
        metadatas = [d.metadata for d in compressed]

        if k < k_reranker:
            sorted_items = sorted(zip(distances, documents, metadatas), key=lambda x: x[0], reverse=True)
            sorted_items = sorted_items[:k]

            if sorted_items:
                distances, documents, metadatas = map(list, zip(*sorted_items))
            else:
                distances, documents, metadatas = [], [], []

        return {
            'distances': [distances],
            'documents': [documents],
            'metadatas': [metadatas],
        }
    except Exception as e:
        log.debug('Native hybrid search failed for %s, falling back to legacy hybrid search: %s', collection_name, e)
        return None


async def query_doc_with_hybrid_search(
    collection_name: str,
    collection_result: Optional[GetResult],
    query: str,
    embedding_function,
    k: int,
    reranking_function,
    k_reranker: int,
    r: float,
    hybrid_bm25_weight: float,
    enable_enriched_texts: bool = False,
    native_hybrid_search: bool = True,
) -> dict:
    if native_hybrid_search and not enable_enriched_texts:
        native_result = await query_doc_with_native_hybrid_search(
            collection_name=collection_name,
            query=query,
            embedding_function=embedding_function,
            k=k,
            reranking_function=reranking_function,
            k_reranker=k_reranker,
            r=r,
            hybrid_bm25_weight=hybrid_bm25_weight,
        )
        if native_result is not None:
            return native_result

    if collection_result is None:
        collection_result = await ASYNC_VECTOR_DB_CLIENT.get(collection_name=collection_name)

    if (
        not collection_result
        or not hasattr(collection_result, 'documents')
        or not hasattr(collection_result, 'metadatas')
    ):
        log.warning('query_doc_with_hybrid_search:no_docs %s', collection_name)
        return {'documents': [], 'metadatas': [], 'distances': []}

    if not collection_result.documents or len(collection_result.documents) == 0 or not collection_result.documents[0]:
        log.warning('query_doc_with_hybrid_search:no_docs %s', collection_name)
        return {'documents': [], 'metadatas': [], 'distances': []}

    log.debug('query_doc_with_hybrid_search:doc %s', collection_name)

    original_texts = collection_result.documents[0]
    bm25_metadatas = [
        {**meta, CHUNK_HASH_KEY: _content_hash(original_texts[idx])}
        for idx, meta in enumerate(collection_result.metadatas[0])
    ]

    bm25_texts = get_enriched_texts(collection_result) if enable_enriched_texts else original_texts

    from rank_bm25 import BM25Okapi

    bm25_retriever = BM25Retriever(
        docs=[Document(page_content=text, metadata=meta) for text, meta in zip(bm25_texts, bm25_metadatas)],
        vectorizer=BM25Okapi([text.split() for text in bm25_texts]),
        k=k,
    )

    vector_search_retriever = VectorSearchRetriever(
        collection_name=collection_name,
        embedding_function=embedding_function,
        top_k=k,
    )

    # Use CHUNK_HASH_KEY for dedup so enriched BM25 texts don't defeat RRF
    if hybrid_bm25_weight <= 0:
        ensemble_retriever = EnsembleRetriever(
            retrievers=[vector_search_retriever],
            weights=[1.0],
            id_key=CHUNK_HASH_KEY,
        )
    elif hybrid_bm25_weight >= 1:
        ensemble_retriever = EnsembleRetriever(
            retrievers=[bm25_retriever],
            weights=[1.0],
            id_key=CHUNK_HASH_KEY,
        )
    else:
        ensemble_retriever = EnsembleRetriever(
            retrievers=[bm25_retriever, vector_search_retriever],
            weights=[hybrid_bm25_weight, 1.0 - hybrid_bm25_weight],
            id_key=CHUNK_HASH_KEY,
        )

    compressor = RerankCompressor(
        embedding_function=embedding_function,
        top_n=k_reranker,
        reranking_function=reranking_function,
        r_score=r,
    )

    compression_retriever = ContextualCompressionRetriever(
        base_compressor=compressor, base_retriever=ensemble_retriever
    )

    result = await compression_retriever.ainvoke(query)

    distances = [d.metadata.get('score') for d in result]
    documents = [d.page_content for d in result]
    metadatas = [d.metadata for d in result]

    if k < k_reranker:
        sorted_items = sorted(zip(distances, documents, metadatas), key=lambda x: x[0], reverse=True)
        sorted_items = sorted_items[:k]

        if sorted_items:
            distances, documents, metadatas = map(list, zip(*sorted_items))
        else:
            distances, documents, metadatas = [], [], []

    result = {
        'distances': [distances],
        'documents': [documents],
        'metadatas': [metadatas],
    }

    log.info('query_doc_with_hybrid_search:result %s %s', result['metadatas'], result['distances'])
    return result


def merge_get_results(get_results: list[dict]) -> dict:
    combined_documents = []
    combined_metadatas = []
    combined_ids = []

    for data in get_results:
        combined_documents.extend(data['documents'][0])
        combined_metadatas.extend(data['metadatas'][0])
        combined_ids.extend(data['ids'][0])

    return {
        'documents': [combined_documents],
        'metadatas': [combined_metadatas],
        'ids': [combined_ids],
    }


def merge_and_sort_query_results(query_results: list[dict], k: int) -> dict:
    combined = {}

    for data in query_results:
        if (
            len(data.get('distances', [])) == 0
            or len(data.get('documents', [])) == 0
            or len(data.get('metadatas', [])) == 0
        ):
            continue

        distances = data['distances'][0]
        documents = data['documents'][0]
        metadatas = data['metadatas'][0]

        for distance, document, metadata in zip(distances, documents, metadatas):
            if isinstance(document, str):
                doc_hash = (metadata or {}).get(CHUNK_HASH_KEY) or _content_hash(document)

                if doc_hash not in combined:
                    combined[doc_hash] = (distance, document, metadata)
                    continue

                if distance > combined[doc_hash][0]:
                    combined[doc_hash] = (distance, document, metadata)

    combined_values = list(combined.values())
    combined_values.sort(key=lambda x: x[0], reverse=True)

    sorted_distances, sorted_documents, sorted_metadatas = (
        zip(*combined_values[:k]) if combined_values else ([], [], [])
    )

    return {
        'distances': [list(sorted_distances)],
        'documents': [list(sorted_documents)],
        'metadatas': [list(sorted_metadatas)],
    }


def get_all_items_from_collections(collection_names: list[str]) -> dict:
    results = []

    for collection_name in collection_names:
        if collection_name:
            try:
                result = get_doc(collection_name=collection_name)
                if result is not None:
                    results.append(result.model_dump())
            except Exception as e:
                log.exception('Error when querying the collection: %s', e)

    return merge_get_results(results)


async def query_collection(
    request,
    collection_names: list[str],
    queries: list[str],
    embedding_function,
    k: int,
    user: UserModel | None = None,
) -> dict:
    config = await Config.get_many(
        'rag.enable_hybrid_search',
        'rag.embedding_query_prefix',
        'rag.top_k_reranker',
        'rag.relevance_threshold',
        'rag.hybrid_bm25_weight',
        'rag.enable_hybrid_search_enriched_texts',
    )
    if request and config.get('rag.enable_hybrid_search'):
        try:
            reranking_function = (
                (lambda query, documents: request.app.state.RERANKING_FUNCTION(query, documents, user=user))
                if request.app.state.RERANKING_FUNCTION
                else None
            )
            return await query_collection_with_hybrid_search(
                collection_names=collection_names,
                queries=queries,
                embedding_function=embedding_function,
                k=k,
                reranking_function=reranking_function,
                k_reranker=config.get('rag.top_k_reranker'),
                r=config.get('rag.relevance_threshold'),
                hybrid_bm25_weight=config.get('rag.hybrid_bm25_weight'),
                enable_enriched_texts=config.get('rag.enable_hybrid_search_enriched_texts'),
            )
        except Exception as e:
            log.debug('Hybrid search failed, falling back to vector search: %s', e)

    results = []
    last_error = None
    failed_collection_names = set()

    def process_query_collection(collection_name, query_embedding):
        try:
            if collection_name:
                result = query_doc(
                    collection_name=collection_name,
                    k=k,
                    query_embedding=query_embedding,
                )
                if result is not None:
                    return result.model_dump(), None, collection_name
            return None, None, collection_name
        except Exception as e:
            return None, e, collection_name

    queries = [q for q in queries if q]
    if not queries:
        log.warning('query_collection: all queries were None or empty, returning empty results')
        return {'distances': [[]], 'documents': [[]], 'metadatas': [[]]}

    query_embeddings = await embedding_function(queries, prefix=config['rag.embedding_query_prefix'])
    log.debug('query_collection: processing %s queries across %s collections', len(queries), len(collection_names))

    task_results = await asyncio.gather(
        *[
            asyncio.to_thread(process_query_collection, collection_name, query_embedding)
            for query_embedding in query_embeddings
            for collection_name in collection_names
        ]
    )

    for result, err, collection_name in task_results:
        if err is not None:
            last_error = err
            failed_collection_names.add(collection_name)
        elif result is not None:
            results.append(result)

    if failed_collection_names:
        log.error(
            'query_collection: %s collection(s) had failing queries: %s',
            len(failed_collection_names),
            ', '.join(sorted(failed_collection_names)),
            exc_info=last_error,
        )

    return merge_and_sort_query_results(results, k=k)


async def query_collection_with_hybrid_search(
    collection_names: list[str],
    queries: list[str],
    embedding_function,
    k: int,
    reranking_function,
    k_reranker: int,
    r: float,
    hybrid_bm25_weight: float,
    enable_enriched_texts: bool = False,
) -> dict:
    results = []
    last_error = None
    failed_collection_names = set()

    if not enable_enriched_texts:

        async def process_native_query(collection_name, query):
            return await query_doc_with_native_hybrid_search(
                collection_name=collection_name,
                query=query,
                embedding_function=embedding_function,
                k=k,
                reranking_function=reranking_function,
                k_reranker=k_reranker,
                r=r,
                hybrid_bm25_weight=hybrid_bm25_weight,
            )

        native_task_results = await asyncio.gather(
            *[process_native_query(collection_name, query) for collection_name in collection_names for query in queries]
        )
        if native_task_results and all(result is not None for result in native_task_results):
            return merge_and_sort_query_results(native_task_results, k=k)

    log.debug(
        'query_collection_with_hybrid_search: prefetching %d collections',
        len(collection_names),
    )

    async def _fetch_collection(name: str):
        try:
            return name, await ASYNC_VECTOR_DB_CLIENT.get(collection_name=name)
        except Exception as e:
            log.exception('Failed to fetch collection %s: %s', name, e)
            failed_collection_names.add(name)
            return name, None

    collection_results = dict(await asyncio.gather(*(_fetch_collection(name) for name in collection_names)))

    log.info('Starting hybrid search for %s queries in %s collections...', len(queries), len(collection_names))

    async def process_query(collection_name, query):
        try:
            result = await query_doc_with_hybrid_search(
                collection_name=collection_name,
                collection_result=collection_results[collection_name],
                query=query,
                embedding_function=embedding_function,
                k=k,
                reranking_function=reranking_function,
                k_reranker=k_reranker,
                r=r,
                hybrid_bm25_weight=hybrid_bm25_weight,
                enable_enriched_texts=enable_enriched_texts,
                native_hybrid_search=False,
            )
            return result, None, collection_name
        except Exception as e:
            return None, e, collection_name

    tasks = [
        (collection_name, query)
        for collection_name in collection_names
        if collection_results[collection_name] is not None
        for query in queries
    ]

    task_results = await asyncio.gather(*[process_query(collection_name, query) for collection_name, query in tasks])

    for result, err, collection_name in task_results:
        if err is not None:
            last_error = err
            failed_collection_names.add(collection_name)
        elif result is not None:
            results.append(result)

    if failed_collection_names:
        log.error(
            'query_collection_with_hybrid_search: %s collection(s) had failing queries: %s',
            len(failed_collection_names),
            ', '.join(sorted(failed_collection_names)),
            exc_info=last_error,
        )

    if failed_collection_names and not results:
        raise Exception('Hybrid search failed for all collections. Using Non-hybrid search as fallback.')

    return merge_and_sort_query_results(results, k=k)
