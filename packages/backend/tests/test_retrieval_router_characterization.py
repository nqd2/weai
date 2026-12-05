"""Characterization tests for retrieval router endpoints and ingestion/search workflows."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from langchain_core.documents import Document

from weai.retrieval import ingestion, model_factory, web_search_service
from weai.retrieval.web.main import SearchResult
from weai.routers.retrieval import config as retrieval_config
from weai.routers.retrieval import query as retrieval_query


def _base_config(**overrides):
    cfg = {k: '' for k in model_factory.RETRIEVAL_CONFIG_KEYS.values()}
    cfg.update(
        {
            'rag.embedding_engine': 'openai',
            'rag.embedding_model': 'text-embedding-3-small',
            'rag.embedding_batch_size': 2,
            'rag.enable_async_embedding': True,
            'rag.embedding_concurrent_requests': 1,
            'rag.embedding_query_prefix': 'q:',
            'rag.embedding_content_prefix': 'd:',
            'rag.openai.api_base_url': 'https://api.openai.com/v1',
            'rag.openai.api_key': 'sk-test',
            'rag.azure_openai.base_url': '',
            'rag.azure_openai.api_key': '',
            'rag.azure_openai.api_version': '',
            'rag.template': 'Context:\n{{CONTEXT}}',
            'rag.top_k': 4,
            'rag.top_k_reranker': 2,
            'rag.relevance_threshold': 0.5,
            'rag.hybrid_bm25_weight': 0.5,
            'rag.enable_hybrid_search': False,
            'rag.enable_hybrid_search_enriched_texts': False,
            'rag.bypass_embedding_and_retrieval': False,
            'rag.full_context': False,
            'rag.text_splitter': 'character',
            'rag.chunk_size': 50,
            'rag.chunk_overlap': 0,
            'rag.enable_markdown_header_text_splitter': False,
            'rag.chunk_min_size_target': 0,
            'web.search.enable': True,
            'web.search.engine': 'brave',
            'web.search.brave_search_api_key': 'brave-key',
            'web.search.result_count': 3,
            'web.search.domain.filter_list': [],
            'web.search.concurrent_requests': 1,
            'web.search.bypass_web_loader': True,
            'web.search.bypass_embedding_and_retrieval': True,
            'user.permissions': {},
        }
    )
    cfg.update(overrides)
    return cfg


def _make_request(*, ef=None, embedding_fn=None, reranking_fn=None):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                ef=ef,
                EMBEDDING_FUNCTION=embedding_fn,
                RERANKING_FUNCTION=reranking_fn,
                YOUTUBE_LOADER_TRANSLATION=None,
                main_loop=asyncio.get_running_loop(),
            )
        ),
        state=SimpleNamespace(),
    )


@pytest.mark.asyncio
async def test_get_and_update_embedding_config_characterization(monkeypatch):
    cfg = _base_config()
    monkeypatch.setattr(retrieval_config.Config, 'get_many', AsyncMock(return_value=dict(cfg)))
    upsert_mock = AsyncMock()
    monkeypatch.setattr(retrieval_config.Config, 'upsert', upsert_mock)
    monkeypatch.setattr(retrieval_config, 'get_ef', lambda engine, model: f'ef:{engine}:{model}')
    monkeypatch.setattr(
        retrieval_config,
        'get_embedding_function',
        lambda engine, model, ef, url, key, batch_size, **kwargs: f'fn:{engine}:{model}:{url}:{batch_size}',
    )

    request = _make_request()
    admin = SimpleNamespace(id='admin-1', role='admin')

    current = await retrieval_config.get_embedding_config(request, user=admin)
    assert current['status'] is True
    assert current['RAG_EMBEDDING_ENGINE'] == 'openai'
    assert current['openai_config'] == {'url': 'https://api.openai.com/v1', 'key': 'sk-test'}

    with pytest.raises(HTTPException) as bad_engine:
        await retrieval_config.update_embedding_config(
            request,
            retrieval_config.EmbeddingModelUpdateForm(RAG_EMBEDDING_ENGINE='invalid', RAG_EMBEDDING_MODEL='m'),
            user=admin,
        )
    assert bad_engine.value.status_code == 400

    updated = await retrieval_config.update_embedding_config(
        request,
        retrieval_config.EmbeddingModelUpdateForm(
            RAG_EMBEDDING_ENGINE='openai',
            RAG_EMBEDDING_MODEL=' text-embedding-3-large ',
            RAG_EMBEDDING_BATCH_SIZE=8,
            openai_config=retrieval_config.OpenAIConfigForm(url='https://proxy.example/v1', key='sk-new'),
        ),
        user=admin,
    )
    assert updated['RAG_EMBEDDING_MODEL'] == 'text-embedding-3-large'
    assert updated['RAG_EMBEDDING_BATCH_SIZE'] == 8
    assert request.app.state.ef == 'ef:openai:text-embedding-3-large'
    assert request.app.state.EMBEDDING_FUNCTION == 'fn:openai:text-embedding-3-large:https://proxy.example/v1:8'
    upsert_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_rag_config_characterization(monkeypatch):
    cfg = _base_config(**{'rag.top_k': 7, 'web.search.engine': 'searxng'})
    monkeypatch.setattr(retrieval_config.Config, 'get_many', AsyncMock(return_value=cfg))
    res = await retrieval_config.get_rag_config(_make_request(), user=SimpleNamespace(id='admin-1', role='admin'))
    assert res['status'] is True
    assert res['TOP_K'] == 7
    assert res['web']['WEB_SEARCH_ENGINE'] == 'searxng'


def test_save_docs_to_vector_db_inserts_split_chunks_and_rejects_duplicates(monkeypatch):
    cfg = _base_config(**{'rag.chunk_size': 20, 'rag.chunk_overlap': 0})
    inserted = []

    class FakeVectorClient:
        def has_collection(self, collection_name):
            return False

        def insert(self, collection_name, items):
            inserted.append((collection_name, items))

    monkeypatch.setattr(ingestion, 'get_vector_db_client', lambda: FakeVectorClient())
    monkeypatch.setattr(ingestion, 'has_duplicate_content', lambda *args, **kwargs: False)

    async def fake_embed(texts, prefix=None, user=None):
        return [[0.1, 0.2] for _ in texts]

    monkeypatch.setattr(ingestion, 'get_embedding_function', lambda *args, **kwargs: fake_embed)

    loop = asyncio.new_event_loop()
    try:
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(ef=None, main_loop=loop)))
        import threading

        t = threading.Thread(target=loop.run_forever, daemon=True)
        t.start()
        try:
            ok = ingestion.save_docs_to_vector_db(
                request,
                [Document(page_content='Alpha beta gamma delta epsilon', metadata={'source': 'doc.txt'})],
                'file-1',
                cfg,
                metadata={'file_id': 'f1', 'hash': 'h1'},
            )
            assert ok is True
            assert len(inserted) == 1
            col, items = inserted[0]
            assert col == 'file-1'
            assert len(items) >= 2
            assert items[0]['metadata']['embedding_config'] == {'engine': 'openai', 'model': 'text-embedding-3-small'}
        finally:
            loop.call_soon_threadsafe(loop.stop)
            t.join(timeout=2)
    finally:
        loop.close()

    monkeypatch.setattr(ingestion, 'has_duplicate_content', lambda *args, **kwargs: True)
    with pytest.raises(ValueError):
        ingestion.save_docs_to_vector_db(
            SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())),
            [Document(page_content='dup', metadata={})],
            'file-1',
            cfg,
            metadata={'file_id': 'f1', 'hash': 'h1'},
        )


@pytest.mark.asyncio
async def test_index_file_characterization_bypass_and_vector_paths(monkeypatch):
    file_obj = SimpleNamespace(
        id='file-1',
        user_id='user-1',
        filename='notes.md',
        path=None,
        meta={'content_type': 'text/markdown'},
        data={'content': 'hello'},
    )
    monkeypatch.setattr(ingestion.Files, 'get_file_by_id', AsyncMock(return_value=file_obj))
    monkeypatch.setattr(ingestion.Files, 'update_file_data_by_id', AsyncMock())
    monkeypatch.setattr(ingestion.Files, 'update_file_hash_by_id', AsyncMock())
    monkeypatch.setattr(ingestion.Files, 'update_file_metadata_by_id', AsyncMock())
    monkeypatch.setattr(ingestion, 'publish_event', AsyncMock())
    monkeypatch.setattr(ingestion.ASYNC_VECTOR_DB_CLIENT, 'delete_collection', AsyncMock())

    db = SimpleNamespace(commit=AsyncMock())
    user = SimpleNamespace(id='user-1', role='user')
    request = _make_request()

    # 1) Bypass vector indexing path
    monkeypatch.setattr(
        ingestion.Config,
        'get_many',
        AsyncMock(return_value=_base_config(**{'rag.bypass_embedding_and_retrieval': True})),
    )
    res_bypass = await ingestion.index_file(
        request,
        ingestion.ProcessFileForm(file_id='file-1', content='Line 1<br/>Line 2'),
        user,
        db,
    )
    assert res_bypass == {
        'status': True,
        'collection_name': None,
        'filename': 'notes.md',
        'content': 'Line 1<br/>Line 2',
    }

    # 2) Vector indexing path
    monkeypatch.setattr(ingestion.Config, 'get_many', AsyncMock(return_value=_base_config()))
    save_mock = MagicMock(return_value=True)
    monkeypatch.setattr(ingestion, 'save_docs_to_vector_db', save_mock)

    @asynccontextmanager
    async def fake_async_db():
        yield db

    monkeypatch.setattr(ingestion, 'get_async_db', fake_async_db)

    res_vec = await ingestion.index_file(
        request,
        ingestion.ProcessFileForm(file_id='file-1', content='Indexed body'),
        user,
        db,
    )
    assert res_vec == {
        'status': True,
        'collection_name': 'file-file-1',
        'filename': 'notes.md',
        'content': 'Indexed body',
    }
    assert save_mock.call_count == 1

    # 3) Missing file raises 404
    monkeypatch.setattr(ingestion.Files, 'get_file_by_id', AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as not_found:
        await ingestion.index_file(request, ingestion.ProcessFileForm(file_id='missing'), user, db)
    assert not_found.value.status_code == 404


@pytest.mark.asyncio
async def test_search_web_and_process_web_search_characterization(monkeypatch):
    cfg = _base_config()
    monkeypatch.setattr(web_search_service.Config, 'get_many', AsyncMock(return_value=cfg))
    monkeypatch.setattr(web_search_service, 'has_permission', AsyncMock(return_value=True))
    monkeypatch.setattr(
        web_search_service,
        'search_brave',
        AsyncMock(return_value=[SearchResult(link='https://example.test/a', title='Example A', snippet='Snippet A')]),
    )

    request = _make_request()
    user = SimpleNamespace(id='user-1', role='user')

    items = await web_search_service.search_web(request, 'brave', 'python', user, config=cfg)
    assert len(items) == 1 and items[0].link == 'https://example.test/a'

    out = await web_search_service.process_web_search(
        request,
        web_search_service.SearchForm(queries=['python']),
        user=user,
    )
    assert out['status'] is True
    assert out['collection_name'] is None
    assert out['filenames'] == ['https://example.test/a']
    assert out['docs'] == [
        {
            'content': 'Snippet A',
            'metadata': {
                'source': 'https://example.test/a',
                'title': 'Example A',
                'snippet': 'Snippet A',
                'link': 'https://example.test/a',
            },
        }
    ]

    # Disabled web search raises 403
    monkeypatch.setattr(
        web_search_service.Config,
        'get_many',
        AsyncMock(return_value=_base_config(**{'web.search.enable': False})),
    )
    with pytest.raises(HTTPException) as denied:
        await web_search_service.process_web_search(
            request,
            web_search_service.SearchForm(queries=['python']),
            user=user,
        )
    assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_query_doc_and_collection_handlers_characterization(monkeypatch):
    cfg = _base_config(**{'rag.enable_hybrid_search': False})
    monkeypatch.setattr(retrieval_query.Config, 'get_many', AsyncMock(return_value=cfg))
    monkeypatch.setattr(
        ingestion,
        'filter_accessible_collections',
        AsyncMock(side_effect=lambda requested, user, access_type='read': set(requested) - {'forbidden'}),
    )

    embed_fn = AsyncMock(return_value=[0.5, 0.5])
    request = _make_request(embedding_fn=embed_fn)
    monkeypatch.setattr(
        retrieval_query,
        'query_doc',
        lambda **kwargs: {'documents': [['hit']], 'collection': kwargs['collection_name']},
    )
    monkeypatch.setattr(retrieval_query, 'query_collection', AsyncMock(return_value={'documents': [['multi-hit']]}))

    user = SimpleNamespace(id='user-1', role='user')
    doc_res = await retrieval_query.query_doc_handler(
        request,
        retrieval_query.QueryDocForm(collection_name='file-1', query='hello'),
        user=user,
    )
    assert doc_res == {'documents': [['hit']], 'collection': 'file-1'}

    col_res = await retrieval_query.query_collection_handler(
        request,
        retrieval_query.QueryCollectionsForm(collection_names=['file-1'], query='hello'),
        user=user,
    )
    assert col_res == {'documents': [['multi-hit']]}

    with pytest.raises(HTTPException) as denied:
        await retrieval_query.query_collection_handler(
            request,
            retrieval_query.QueryCollectionsForm(collection_names=['forbidden'], query='hello'),
            user=user,
        )
    assert denied.value.status_code == 403
