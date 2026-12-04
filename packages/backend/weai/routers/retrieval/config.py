from __future__ import annotations

import logging
from typing import Union

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from weai.models.config import Config
from weai.constants import ERROR_MESSAGES
from weai.env import DEVICE_TYPE, USE_SLIM
from weai.retrieval.model_factory import (
    RETRIEVAL_CONFIG_KEYS,
    get_ef,
    get_rf,
    unload_embedding_model,
)
from weai.retrieval.embeddings import get_embedding_function
from weai.retrieval.reranking import get_reranking_function
from weai.utils.auth import get_admin_user

log = logging.getLogger(__name__)

router = APIRouter()


@router.get('/embedding')
async def get_embedding_config(request: Request, user=Depends(get_admin_user)):
    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    return {
        'status': True,
        'RAG_EMBEDDING_ENGINE': config['rag.embedding_engine'],
        'RAG_EMBEDDING_QUERY_PREFIX': config['rag.embedding_query_prefix'],
        'RAG_EMBEDDING_CONTENT_PREFIX': config['rag.embedding_content_prefix'],
        'RAG_EMBEDDING_MODEL': config['rag.embedding_model'],
        'RAG_EMBEDDING_BATCH_SIZE': config['rag.embedding_batch_size'],
        'ENABLE_ASYNC_EMBEDDING': config['rag.enable_async_embedding'],
        'RAG_EMBEDDING_CONCURRENT_REQUESTS': config['rag.embedding_concurrent_requests'],
        'openai_config': {
            'url': config['rag.openai.api_base_url'],
            'key': config['rag.openai.api_key'],
        },
        'azure_openai_config': {
            'url': config['rag.azure_openai.base_url'],
            'key': config['rag.azure_openai.api_key'],
            'version': config['rag.azure_openai.api_version'],
        },
    }


class OpenAIConfigForm(BaseModel):
    url: str | None = None
    key: str | None = None


class AzureOpenAIConfigForm(BaseModel):
    url: str | None = None
    key: str | None = None
    version: str | None = None


class EmbeddingModelUpdateForm(BaseModel):
    openai_config: OpenAIConfigForm | None = None
    azure_openai_config: AzureOpenAIConfigForm | None = None
    RAG_EMBEDDING_ENGINE: str
    RAG_EMBEDDING_QUERY_PREFIX: str | None = None
    RAG_EMBEDDING_CONTENT_PREFIX: str | None = None
    RAG_EMBEDDING_MODEL: str
    RAG_EMBEDDING_BATCH_SIZE: int | None = 1
    ENABLE_ASYNC_EMBEDDING: bool | None = True
    RAG_EMBEDDING_CONCURRENT_REQUESTS: int | None = 0


@router.post('/embedding/update')
async def update_embedding_config(request: Request, form_data: EmbeddingModelUpdateForm, user=Depends(get_admin_user)):
    if form_data.RAG_EMBEDDING_ENGINE not in {'', 'openai', 'azure_openai'}:
        raise HTTPException(400, 'Unsupported embedding engine. Use SentenceTransformers, OpenAI, or Azure OpenAI.')
    if USE_SLIM and form_data.RAG_EMBEDDING_ENGINE == '':
        raise HTTPException(400, 'Slim requires an external embedding engine (openai or azure_openai).')
    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    log.info('Updating embedding model: %s to %s', config['rag.embedding_model'], form_data.RAG_EMBEDDING_MODEL)
    await unload_embedding_model(request)
    try:
        updates = {
            'rag.embedding_engine': form_data.RAG_EMBEDDING_ENGINE,
            'rag.embedding_model': form_data.RAG_EMBEDDING_MODEL.strip(),
            'rag.embedding_batch_size': form_data.RAG_EMBEDDING_BATCH_SIZE or 1,
            'rag.enable_async_embedding': form_data.ENABLE_ASYNC_EMBEDDING,
            'rag.embedding_concurrent_requests': form_data.RAG_EMBEDDING_CONCURRENT_REQUESTS,
        }
        if 'RAG_EMBEDDING_QUERY_PREFIX' in form_data.model_fields_set:
            updates['rag.embedding_query_prefix'] = form_data.RAG_EMBEDDING_QUERY_PREFIX or None
        if 'RAG_EMBEDDING_CONTENT_PREFIX' in form_data.model_fields_set:
            updates['rag.embedding_content_prefix'] = form_data.RAG_EMBEDDING_CONTENT_PREFIX or None
        if form_data.RAG_EMBEDDING_ENGINE == 'openai' and form_data.openai_config is not None:
            updates['rag.openai.api_base_url'] = form_data.openai_config.url or ''
            updates['rag.openai.api_key'] = form_data.openai_config.key or ''
        if form_data.RAG_EMBEDDING_ENGINE == 'azure_openai' and form_data.azure_openai_config is not None:
            updates['rag.azure_openai.base_url'] = form_data.azure_openai_config.url or ''
            updates['rag.azure_openai.api_key'] = form_data.azure_openai_config.key or ''
            updates['rag.azure_openai.api_version'] = form_data.azure_openai_config.version or ''
        config.update(updates)

        request.app.state.ef = get_ef(
            config['rag.embedding_engine'],
            config['rag.embedding_model'],
        )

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
        request.app.state.EMBEDDING_FUNCTION = get_embedding_function(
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

        await Config.upsert(updates)
        return {
            'status': True,
            'RAG_EMBEDDING_ENGINE': config['rag.embedding_engine'],
            'RAG_EMBEDDING_QUERY_PREFIX': config['rag.embedding_query_prefix'],
            'RAG_EMBEDDING_CONTENT_PREFIX': config['rag.embedding_content_prefix'],
            'RAG_EMBEDDING_MODEL': config['rag.embedding_model'],
            'RAG_EMBEDDING_BATCH_SIZE': config['rag.embedding_batch_size'],
            'ENABLE_ASYNC_EMBEDDING': config['rag.enable_async_embedding'],
            'RAG_EMBEDDING_CONCURRENT_REQUESTS': config['rag.embedding_concurrent_requests'],
            'openai_config': {
                'url': config['rag.openai.api_base_url'],
                'key': config['rag.openai.api_key'],
            },
            'azure_openai_config': {
                'url': config['rag.azure_openai.base_url'],
                'key': config['rag.azure_openai.api_key'],
                'version': config['rag.azure_openai.api_version'],
            },
        }
    except Exception as e:
        log.exception(f'Problem updating embedding model: {e}')
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=ERROR_MESSAGES.DEFAULT(e, 'Error updating embedding configuration'),
        )


@router.get('/config')
async def get_rag_config(request: Request, user=Depends(get_admin_user)):
    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    return {
        'status': True,
        # RAG settings
        'RAG_TEMPLATE': config['rag.template'],
        'TOP_K': config['rag.top_k'],
        'BYPASS_EMBEDDING_AND_RETRIEVAL': config['rag.bypass_embedding_and_retrieval'],
        'RAG_FULL_CONTEXT': config['rag.full_context'],
        # Hybrid search settings
        'ENABLE_RAG_HYBRID_SEARCH': config['rag.enable_hybrid_search'],
        'ENABLE_RAG_HYBRID_SEARCH_ENRICHED_TEXTS': config['rag.enable_hybrid_search_enriched_texts'],
        'TOP_K_RERANKER': config['rag.top_k_reranker'],
        'RELEVANCE_THRESHOLD': config['rag.relevance_threshold'],
        'HYBRID_BM25_WEIGHT': config['rag.hybrid_bm25_weight'],
        # Content extraction settings
        'CONTENT_EXTRACTION_ENGINE': config['rag.content_extraction_engine'],
        'CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES': config['rag.content_extraction.supported_media_mime_types'],
        'PDF_EXTRACT_IMAGES': config['rag.pdf_extract_images'],
        'PDF_LOADER_MODE': config['rag.pdf_loader_mode'],
        'DATALAB_MARKER_API_KEY': config['rag.datalab_marker_api_key'],
        'DATALAB_MARKER_API_BASE_URL': config['rag.datalab_marker_api_base_url'],
        'DATALAB_MARKER_ADDITIONAL_CONFIG': config['rag.datalab_marker_additional_config'],
        'DATALAB_MARKER_SKIP_CACHE': config['rag.datalab_marker_skip_cache'],
        'DATALAB_MARKER_FORCE_OCR': config['rag.datalab_marker_force_ocr'],
        'DATALAB_MARKER_PAGINATE': config['rag.datalab_marker_paginate'],
        'DATALAB_MARKER_STRIP_EXISTING_OCR': config['rag.datalab_marker_strip_existing_ocr'],
        'DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION': config['rag.datalab_marker_disable_image_extraction'],
        'DATALAB_MARKER_FORMAT_LINES': config['rag.datalab_marker_format_lines'],
        'DATALAB_MARKER_USE_LLM': config['rag.datalab_marker_use_llm'],
        'DATALAB_MARKER_OUTPUT_FORMAT': config['rag.datalab_marker_output_format'],
        'EXTERNAL_DOCUMENT_LOADER_URL': config['rag.external_document_loader_url'],
        'EXTERNAL_DOCUMENT_LOADER_API_KEY': config['rag.external_document_loader_api_key'],
        'EXTERNAL_DOCUMENT_LOADER_HEADERS': config['rag.external_document_loader_headers'],
        'TIKA_SERVER_URL': config['rag.tika_server_url'],
        'TIKA_SERVER_VERSION': config['rag.tika_server_version'],
        'DOCLING_SERVER_URL': config['rag.docling_server_url'],
        'DOCLING_API_KEY': config['rag.docling_api_key'],
        'DOCLING_PARAMS': config['rag.docling_params'],
        'DOCUMENT_INTELLIGENCE_ENDPOINT': config['rag.document_intelligence_endpoint'],
        'DOCUMENT_INTELLIGENCE_KEY': config['rag.document_intelligence_key'],
        'DOCUMENT_INTELLIGENCE_MODEL': config['rag.document_intelligence_model'],
        'MISTRAL_OCR_API_BASE_URL': config['rag.mistral_ocr_api_base_url'],
        'MISTRAL_OCR_API_KEY': config['rag.mistral_ocr_api_key'],
        'MISTRAL_OCR_USE_BASE64': config['rag.mistral_ocr_use_base64'],
        'MISTRAL_OCR_PARAMS': config['rag.mistral_ocr_params'],
        'PADDLEOCR_VL_BASE_URL': config['rag.paddleocr_vl_base_url'],
        'PADDLEOCR_VL_TOKEN': config['rag.paddleocr_vl_token'],
        # MinerU settings
        'MINERU_API_MODE': config['rag.mineru_api_mode'],
        'MINERU_API_URL': config['rag.mineru_api_url'],
        'MINERU_API_KEY': config['rag.mineru_api_key'],
        'MINERU_API_TIMEOUT': config['rag.mineru_api_timeout'],
        'MINERU_PARAMS': config['rag.mineru_params'],
        'MINERU_FILE_EXTENSIONS': config['rag.mineru_file_extensions'],
        # Reranking settings
        'RAG_RERANKING_MODEL': config['rag.reranking_model'],
        'RAG_RERANKING_ENGINE': config['rag.reranking_engine'],
        'RAG_RERANKING_BATCH_SIZE': config['rag.reranking_batch_size'],
        'RAG_EXTERNAL_RERANKER_URL': config['rag.external_reranker_url'],
        'RAG_EXTERNAL_RERANKER_API_KEY': config['rag.external_reranker_api_key'],
        'RAG_EXTERNAL_RERANKER_TIMEOUT': config['rag.external_reranker_timeout'],
        # Chunking settings
        'TEXT_SPLITTER': config['rag.text_splitter'],
        'RAG_TOKENIZER_MODEL': config['rag.tokenizer_model'],
        'ENABLE_MARKDOWN_HEADER_TEXT_SPLITTER': config['rag.enable_markdown_header_text_splitter'],
        'CHUNK_SIZE': config['rag.chunk_size'],
        'CHUNK_MIN_SIZE_TARGET': config['rag.chunk_min_size_target'],
        'CHUNK_OVERLAP': config['rag.chunk_overlap'],
        # File upload settings
        'FILE_MAX_SIZE': config['rag.file.max_size'],
        'FILE_MAX_COUNT': config['rag.file.max_count'],
        'KNOWLEDGE_MAX_UPLOAD_COUNT': config['knowledge.max_upload_count'],
        'KNOWLEDGE_MAX_FILE_COUNT': config['knowledge.max_file_count'],
        'KNOWLEDGE_MAX_FILE_SIZE': config['knowledge.max_file_size'],
        'FILE_IMAGE_COMPRESSION_WIDTH': config['file.image_compression_width'],
        'FILE_IMAGE_COMPRESSION_HEIGHT': config['file.image_compression_height'],
        'ALLOWED_FILE_EXTENSIONS': config['rag.file.allowed_extensions'],
        # Integration settings
        'ENABLE_GOOGLE_DRIVE_INTEGRATION': config['google_drive.enable'],
        # Web search settings
        'web': {
            'ENABLE_WEB_SEARCH': config['web.search.enable'],
            'ENABLE_WEB_SEARCH_CONFIRMATION': config['web.search.confirmation.enable'],
            'WEB_SEARCH_CONFIRMATION_CONTENT': config['web.search.confirmation.content'],
            'WEB_SEARCH_ENGINE': config['web.search.engine'],
            'WEB_SEARCH_TRUST_ENV': config['web.search.trust_env'],
            'WEB_SEARCH_RESULT_COUNT': config['web.search.result_count'],
            'WEB_SEARCH_CONCURRENT_REQUESTS': config['web.search.concurrent_requests'],
            'WEB_FETCH_MAX_CONTENT_LENGTH': config['web.fetch.max_content_length'],
            'WEB_LOADER_CONCURRENT_REQUESTS': config['web.loader.concurrent_requests'],
            'WEB_SEARCH_DOMAIN_FILTER_LIST': config['web.search.domain.filter_list'],
            'BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL': config['web.search.bypass_embedding_and_retrieval'],
            'BYPASS_WEB_SEARCH_WEB_LOADER': config['web.search.bypass_web_loader'],
            'SEARXNG_QUERY_URL': config['web.search.searxng_query_url'],
            'SEARXNG_LANGUAGE': config['web.search.searxng_language'],
            'OPENSERP_BASE_URL': config['web.search.openserp_base_url'],
            'YACY_QUERY_URL': config['web.search.yacy_query_url'],
            'YACY_USERNAME': config['web.search.yacy_username'],
            'YACY_PASSWORD': config['web.search.yacy_password'],
            'GOOGLE_PSE_API_KEY': config['web.search.google_pse_api_key'],
            'GOOGLE_PSE_ENGINE_ID': config['web.search.google_pse_engine_id'],
            'BRAVE_SEARCH_API_KEY': config['web.search.brave_search_api_key'],
            'BRAVE_SEARCH_CONTEXT_TOKENS': config['web.search.brave_search_context_tokens'],
            'KAGI_SEARCH_API_KEY': config['web.search.kagi_search_api_key'],
            'MOJEEK_SEARCH_API_KEY': config['web.search.mojeek_search_api_key'],
            'BOCHA_SEARCH_API_KEY': config['web.search.bocha_search_api_key'],
            'SERPSTACK_API_KEY': config['web.search.serpstack_api_key'],
            'SERPSTACK_HTTPS': config['web.search.serpstack_https'],
            'SERPER_API_KEY': config['web.search.serper_api_key'],
            'SERPHOUSE_API_KEY': config['web.search.serphouse_api_key'],
            'SERPHOUSE_DOMAIN': config['web.search.serphouse_domain'],
            'SERPLY_API_KEY': config['web.search.serply_api_key'],
            'DDGS_BACKEND': config['web.search.ddgs_backend'],
            'TAVILY_API_KEY': config['web.search.tavily_api_key'],
            'STAAN_API_KEY': config['web.search.staan_api_key'],
            'STAAN_MARKET': config['web.search.staan_market'],
            'STAAN_MAX_SNIPPETS': config['web.search.staan_max_snippets'],
            'SEARCHAPI_API_KEY': config['web.search.searchapi_api_key'],
            'SEARCHAPI_ENGINE': config['web.search.searchapi_engine'],
            'SERPAPI_API_KEY': config['web.search.serpapi_api_key'],
            'SERPAPI_ENGINE': config['web.search.serpapi_engine'],
            'JINA_API_KEY': config['web.search.jina_api_key'],
            'JINA_API_BASE_URL': config['web.search.jina_api_base_url'],
            'BING_SEARCH_V7_ENDPOINT': config['web.search.bing_search_v7_endpoint'],
            'BING_SEARCH_V7_SUBSCRIPTION_KEY': config['web.search.bing_search_v7_subscription_key'],
            'EXA_API_KEY': config['web.search.exa_api_key'],
            'EXA_MAX_CONTENT_LENGTH': config['web.search.exa_max_content_length'],
            'PERPLEXITY_API_KEY': config['web.search.perplexity_api_key'],
            'PERPLEXITY_MODEL': config['web.search.perplexity_model'],
            'PERPLEXITY_SEARCH_CONTEXT_USAGE': config['web.search.perplexity_search_context_usage'],
            'PERPLEXITY_SEARCH_API_URL': config['web.search.perplexity_search_api_url'],
            'MICROSOFT_WEB_IQ_API_BASE_URL': config['web.search.microsoft_web_iq_api_base_url'],
            'MICROSOFT_WEB_IQ_API_KEY': config['web.search.microsoft_web_iq_api_key'],
            'MICROSOFT_WEB_IQ_LANGUAGE': config['web.search.microsoft_web_iq_language'],
            'SOUGOU_API_SID': config['web.search.sougou_api_sid'],
            'SOUGOU_API_SK': config['web.search.sougou_api_sk'],
            'WEB_LOADER_ENGINE': config['web.loader.engine'],
            'WEB_LOADER_TIMEOUT': config['web.loader.timeout'],
            'ENABLE_WEB_LOADER_SSL_VERIFICATION': config['web.loader.ssl_verification'],
            'PLAYWRIGHT_WS_URL': config['web.loader.playwright_ws_url'],
            'PLAYWRIGHT_TIMEOUT': config['web.loader.playwright_timeout'],
            'FIRECRAWL_API_KEY': config['web.loader.firecrawl_api_key'],
            'FIRECRAWL_API_BASE_URL': config['web.loader.firecrawl_api_url'],
            'FIRECRAWL_TIMEOUT': config['web.loader.firecrawl_timeout'],
            'TAVILY_EXTRACT_DEPTH': config['web.search.tavily_extract_depth'],
            'TAVILY_SEARCH_DEPTH': config['web.search.tavily_search_depth'],
            'EXTERNAL_WEB_SEARCH_URL': config['web.search.external_web_search_url'],
            'EXTERNAL_WEB_SEARCH_API_KEY': config['web.search.external_web_search_api_key'],
            'EXTERNAL_WEB_LOADER_URL': config['web.loader.external_web_loader_url'],
            'EXTERNAL_WEB_LOADER_API_KEY': config['web.loader.external_web_loader_api_key'],
            'YOUTUBE_LOADER_LANGUAGE': config['rag.youtube_loader_language'],
            'YOUTUBE_LOADER_PROXY_URL': config['rag.youtube_loader_proxy_url'],
            'YOUTUBE_LOADER_TRANSLATION': request.app.state.YOUTUBE_LOADER_TRANSLATION,
            'YANDEX_WEB_SEARCH_URL': config['web.search.yandex_web_search_url'],
            'YANDEX_WEB_SEARCH_API_KEY': config['web.search.yandex_web_search_api_key'],
            'YANDEX_WEB_SEARCH_CONFIG': config['web.search.yandex_web_search_config'],
            'YOUCOM_API_KEY': config['web.search.youcom_api_key'],
            'LINKUP_API_KEY': config['web.search.linkup_api_key'],
            'LINKUP_SEARCH_PARAMS': config['web.search.linkup_search_params'],
        },
    }


class WebConfig(BaseModel):
    ENABLE_WEB_SEARCH: bool | None = None
    ENABLE_WEB_SEARCH_CONFIRMATION: bool | None = None
    WEB_SEARCH_CONFIRMATION_CONTENT: str | None = None
    WEB_SEARCH_ENGINE: str | None = None
    WEB_SEARCH_TRUST_ENV: bool | None = None
    WEB_SEARCH_RESULT_COUNT: int | None = None
    WEB_SEARCH_CONCURRENT_REQUESTS: int | None = None
    WEB_SEARCH_DOMAIN_FILTER_LIST: list[str] | None = []
    WEB_FETCH_MAX_CONTENT_LENGTH: int | None = None
    WEB_LOADER_CONCURRENT_REQUESTS: int | None = None
    BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL: bool | None = None
    BYPASS_WEB_SEARCH_WEB_LOADER: bool | None = None
    SEARXNG_QUERY_URL: str | None = None
    SEARXNG_LANGUAGE: str | None = None
    OPENSERP_BASE_URL: str | None = None
    YACY_QUERY_URL: str | None = None
    YACY_USERNAME: str | None = None
    YACY_PASSWORD: str | None = None
    GOOGLE_PSE_API_KEY: str | None = None
    GOOGLE_PSE_ENGINE_ID: str | None = None
    BRAVE_SEARCH_API_KEY: str | None = None
    BRAVE_SEARCH_CONTEXT_TOKENS: int | None = None
    KAGI_SEARCH_API_KEY: str | None = None
    MOJEEK_SEARCH_API_KEY: str | None = None
    BOCHA_SEARCH_API_KEY: str | None = None
    SERPSTACK_API_KEY: str | None = None
    SERPSTACK_HTTPS: bool | None = None
    SERPER_API_KEY: str | None = None
    SERPHOUSE_API_KEY: str | None = None
    SERPHOUSE_DOMAIN: str | None = None
    SERPLY_API_KEY: str | None = None
    DDGS_BACKEND: str | None = None
    TAVILY_API_KEY: str | None = None
    STAAN_API_KEY: str | None = None
    STAAN_MARKET: str | None = None
    STAAN_MAX_SNIPPETS: int | None = None
    SEARCHAPI_API_KEY: str | None = None
    SEARCHAPI_ENGINE: str | None = None
    SERPAPI_API_KEY: str | None = None
    SERPAPI_ENGINE: str | None = None
    JINA_API_KEY: str | None = None
    JINA_API_BASE_URL: str | None = None
    BING_SEARCH_V7_ENDPOINT: str | None = None
    BING_SEARCH_V7_SUBSCRIPTION_KEY: str | None = None
    EXA_API_KEY: str | None = None
    EXA_MAX_CONTENT_LENGTH: int | None = Field(default=None, gt=0, strict=True)
    PERPLEXITY_API_KEY: str | None = None
    PERPLEXITY_MODEL: str | None = None
    PERPLEXITY_SEARCH_CONTEXT_USAGE: str | None = None
    PERPLEXITY_SEARCH_API_URL: str | None = None
    MICROSOFT_WEB_IQ_API_BASE_URL: str | None = None
    MICROSOFT_WEB_IQ_API_KEY: str | None = None
    MICROSOFT_WEB_IQ_LANGUAGE: str | None = None
    SOUGOU_API_SID: str | None = None
    SOUGOU_API_SK: str | None = None
    WEB_LOADER_ENGINE: str | None = None
    WEB_LOADER_TIMEOUT: str | None = None
    ENABLE_WEB_LOADER_SSL_VERIFICATION: bool | None = None
    PLAYWRIGHT_WS_URL: str | None = None
    PLAYWRIGHT_TIMEOUT: int | None = None
    FIRECRAWL_API_KEY: str | None = None
    FIRECRAWL_API_BASE_URL: str | None = None
    FIRECRAWL_TIMEOUT: str | None = None
    TAVILY_EXTRACT_DEPTH: str | None = None
    TAVILY_SEARCH_DEPTH: str | None = None
    EXTERNAL_WEB_SEARCH_URL: str | None = None
    EXTERNAL_WEB_SEARCH_API_KEY: str | None = None
    EXTERNAL_WEB_LOADER_URL: str | None = None
    EXTERNAL_WEB_LOADER_API_KEY: str | None = None
    YOUTUBE_LOADER_LANGUAGE: list[str] | None = None
    YOUTUBE_LOADER_PROXY_URL: str | None = None
    YOUTUBE_LOADER_TRANSLATION: str | None = None
    YANDEX_WEB_SEARCH_URL: str | None = None
    YANDEX_WEB_SEARCH_API_KEY: str | None = None
    YANDEX_WEB_SEARCH_CONFIG: str | None = None
    YOUCOM_API_KEY: str | None = None
    LINKUP_API_KEY: str | None = None
    LINKUP_SEARCH_PARAMS: dict | None = None


class ConfigForm(BaseModel):
    # RAG settings
    RAG_TEMPLATE: str | None = None
    TOP_K: int | None = None
    BYPASS_EMBEDDING_AND_RETRIEVAL: bool | None = None
    RAG_FULL_CONTEXT: bool | None = None

    # Hybrid search settings
    ENABLE_RAG_HYBRID_SEARCH: bool | None = None
    ENABLE_RAG_HYBRID_SEARCH_ENRICHED_TEXTS: bool | None = None
    TOP_K_RERANKER: int | None = None
    RELEVANCE_THRESHOLD: float | None = None
    HYBRID_BM25_WEIGHT: float | None = None

    # Content extraction settings
    CONTENT_EXTRACTION_ENGINE: str | None = None
    CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES: list[str] | None = None
    PDF_EXTRACT_IMAGES: bool | None = None
    PDF_LOADER_MODE: str | None = None

    DATALAB_MARKER_API_KEY: str | None = None
    DATALAB_MARKER_API_BASE_URL: str | None = None
    DATALAB_MARKER_ADDITIONAL_CONFIG: str | None = None
    DATALAB_MARKER_SKIP_CACHE: bool | None = None
    DATALAB_MARKER_FORCE_OCR: bool | None = None
    DATALAB_MARKER_PAGINATE: bool | None = None
    DATALAB_MARKER_STRIP_EXISTING_OCR: bool | None = None
    DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION: bool | None = None
    DATALAB_MARKER_FORMAT_LINES: bool | None = None
    DATALAB_MARKER_USE_LLM: bool | None = None
    DATALAB_MARKER_OUTPUT_FORMAT: str | None = None

    EXTERNAL_DOCUMENT_LOADER_URL: str | None = None
    EXTERNAL_DOCUMENT_LOADER_API_KEY: str | None = None
    EXTERNAL_DOCUMENT_LOADER_HEADERS: dict | None = None

    TIKA_SERVER_URL: str | None = None
    TIKA_SERVER_VERSION: str | None = None
    DOCLING_SERVER_URL: str | None = None
    DOCLING_API_KEY: str | None = None
    DOCLING_PARAMS: dict | None = None
    DOCUMENT_INTELLIGENCE_ENDPOINT: str | None = None
    DOCUMENT_INTELLIGENCE_KEY: str | None = None
    DOCUMENT_INTELLIGENCE_MODEL: str | None = None
    MISTRAL_OCR_API_BASE_URL: str | None = None
    MISTRAL_OCR_API_KEY: str | None = None
    MISTRAL_OCR_USE_BASE64: bool | None = None
    MISTRAL_OCR_PARAMS: dict | None = None
    PADDLEOCR_VL_BASE_URL: str | None = None
    PADDLEOCR_VL_TOKEN: str | None = None

    # MinerU settings
    MINERU_API_MODE: str | None = None
    MINERU_API_URL: str | None = None
    MINERU_API_KEY: str | None = None
    MINERU_API_TIMEOUT: int | None = None
    MINERU_PARAMS: dict | None = None
    MINERU_FILE_EXTENSIONS: list[str] | None = None

    # Reranking settings
    RAG_RERANKING_MODEL: str | None = None
    RAG_RERANKING_ENGINE: str | None = None
    RAG_RERANKING_BATCH_SIZE: int | None = None
    RAG_EXTERNAL_RERANKER_URL: str | None = None
    RAG_EXTERNAL_RERANKER_API_KEY: str | None = None
    RAG_EXTERNAL_RERANKER_TIMEOUT: str | None = None

    # Chunking settings
    TEXT_SPLITTER: str | None = None
    RAG_TOKENIZER_MODEL: str | None = None
    ENABLE_MARKDOWN_HEADER_TEXT_SPLITTER: bool | None = None
    CHUNK_SIZE: int | None = None
    CHUNK_MIN_SIZE_TARGET: int | None = None
    CHUNK_OVERLAP: int | None = None

    # File upload settings
    FILE_MAX_SIZE: Union[int, str | None] = None
    FILE_MAX_COUNT: Union[int, str | None] = None
    KNOWLEDGE_MAX_UPLOAD_COUNT: Union[int, str | None] = None
    KNOWLEDGE_MAX_FILE_COUNT: Union[int, str | None] = None
    KNOWLEDGE_MAX_FILE_SIZE: Union[int, str | None] = None
    FILE_IMAGE_COMPRESSION_WIDTH: Union[int, str | None] = None
    FILE_IMAGE_COMPRESSION_HEIGHT: Union[int, str | None] = None
    ALLOWED_FILE_EXTENSIONS: list[str] | None = None

    # Integration settings
    ENABLE_GOOGLE_DRIVE_INTEGRATION: bool | None = None

    # Web search settings
    web: WebConfig | None = None


@router.post('/config/update')
async def update_rag_config(request: Request, form_data: ConfigForm, user=Depends(get_admin_user)):
    # RAG settings
    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    if USE_SLIM:
        if (
            form_data.web
            and form_data.web.WEB_SEARCH_ENGINE == 'duckduckgo'
            and config['web.search.engine'] != 'duckduckgo'
        ):
            raise HTTPException(
                400,
                'DDGS is unavailable in slim. Configure another web search provider in Admin Settings > Web Search.',
            )
        if (
            form_data.web
            and form_data.web.WEB_LOADER_ENGINE == 'playwright'
            and config['web.loader.engine'] != 'playwright'
        ):
            raise HTTPException(
                400, 'Playwright is unavailable in slim. Use basic HTTP fetching or an external web loader.'
            )
        if form_data.TEXT_SPLITTER == 'token_transformers' and config['rag.text_splitter'] != 'token_transformers':
            raise HTTPException(
                400, 'Transformers tokenization is unavailable in slim. Use character or token splitting.'
            )
        reranker_engine = (
            form_data.RAG_RERANKING_ENGINE
            if form_data.RAG_RERANKING_ENGINE is not None
            else config['rag.reranking_engine']
        )
        reranker_model = (
            form_data.RAG_RERANKING_MODEL
            if form_data.RAG_RERANKING_MODEL is not None
            else config['rag.reranking_model']
        )
        if (
            reranker_engine != 'external'
            and reranker_model
            and (reranker_engine != config['rag.reranking_engine'] or reranker_model != config['rag.reranking_model'])
        ):
            raise HTTPException(
                400, 'Slim requires an external reranker, or an empty reranking model for cosine scoring.'
            )
    # Only write submitted values; unrelated settings may have changed since this read.
    updates = {
        RETRIEVAL_CONFIG_KEYS[field]: value
        for field, value in form_data.model_dump(exclude={'web'}, exclude_none=True).items()
    }
    if form_data.RAG_TOKENIZER_MODEL is not None:
        updates['rag.tokenizer_model'] = form_data.RAG_TOKENIZER_MODEL.strip()
    for field in (
        'FILE_MAX_SIZE',
        'FILE_MAX_COUNT',
        'KNOWLEDGE_MAX_UPLOAD_COUNT',
        'KNOWLEDGE_MAX_FILE_COUNT',
        'KNOWLEDGE_MAX_FILE_SIZE',
        'FILE_IMAGE_COMPRESSION_WIDTH',
        'FILE_IMAGE_COMPRESSION_HEIGHT',
    ):
        if getattr(form_data, field) == '':
            updates[RETRIEVAL_CONFIG_KEYS[field]] = None

    for field, label in (
        ('KNOWLEDGE_MAX_UPLOAD_COUNT', 'Knowledge batch upload limit'),
        ('KNOWLEDGE_MAX_FILE_COUNT', 'Knowledge file count limit'),
        ('KNOWLEDGE_MAX_FILE_SIZE', 'Knowledge file size limit'),
    ):
        value = getattr(form_data, field)
        if field in form_data.model_fields_set and value is None:
            updates[RETRIEVAL_CONFIG_KEYS[field]] = None
        if value not in (None, ''):
            try:
                value = int(value)
                if value <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise HTTPException(400, f'{label} must be a positive integer.')
            updates[RETRIEVAL_CONFIG_KEYS[field]] = value

    # Unload the previous internal reranker before applying its new settings.
    if config['rag.reranking_engine'] == '':
        request.app.state.rf = None
        request.app.state.RERANKING_FUNCTION = None
        import gc

        gc.collect()
        if DEVICE_TYPE == 'cuda':
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()

    if form_data.RAG_RERANKING_MODEL is not None:
        log.info('Updating reranking model: %s to %s', config['rag.reranking_model'], form_data.RAG_RERANKING_MODEL)
    config.update(updates)
    try:
        if config['rag.enable_hybrid_search'] and not config['rag.bypass_embedding_and_retrieval']:
            request.app.state.rf = get_rf(
                config['rag.reranking_engine'],
                config['rag.reranking_model'],
                config['rag.external_reranker_url'],
                config['rag.external_reranker_api_key'],
                config['rag.external_reranker_timeout'],
            )
            request.app.state.RERANKING_FUNCTION = get_reranking_function(
                config['rag.reranking_engine'],
                config['rag.reranking_model'],
                request.app.state.rf,
                reranking_batch_size=config['rag.reranking_batch_size'],
            )
    except Exception as e:
        log.error(f'Error loading reranking model: {e}')
        updates['rag.enable_hybrid_search'] = False
        config['rag.enable_hybrid_search'] = False

    if form_data.web is not None:
        for field, value in form_data.web.model_dump(exclude_unset=True).items():
            if field == 'YOUTUBE_LOADER_TRANSLATION':
                request.app.state.YOUTUBE_LOADER_TRANSLATION = value
            elif field == 'BRAVE_SEARCH_CONTEXT_TOKENS' and value is None:
                continue
            else:
                updates[RETRIEVAL_CONFIG_KEYS[field]] = value
        config.update(updates)

    await Config.upsert(updates)

    return {
        'status': True,
        # RAG settings
        'RAG_TEMPLATE': config['rag.template'],
        'TOP_K': config['rag.top_k'],
        'BYPASS_EMBEDDING_AND_RETRIEVAL': config['rag.bypass_embedding_and_retrieval'],
        'RAG_FULL_CONTEXT': config['rag.full_context'],
        # Hybrid search settings
        'ENABLE_RAG_HYBRID_SEARCH': config['rag.enable_hybrid_search'],
        'TOP_K_RERANKER': config['rag.top_k_reranker'],
        'RELEVANCE_THRESHOLD': config['rag.relevance_threshold'],
        'HYBRID_BM25_WEIGHT': config['rag.hybrid_bm25_weight'],
        # Content extraction settings
        'CONTENT_EXTRACTION_ENGINE': config['rag.content_extraction_engine'],
        'CONTENT_EXTRACTION_SUPPORTED_MEDIA_MIME_TYPES': config['rag.content_extraction.supported_media_mime_types'],
        'PDF_EXTRACT_IMAGES': config['rag.pdf_extract_images'],
        'PDF_LOADER_MODE': config['rag.pdf_loader_mode'],
        'DATALAB_MARKER_API_KEY': config['rag.datalab_marker_api_key'],
        'DATALAB_MARKER_API_BASE_URL': config['rag.datalab_marker_api_base_url'],
        'DATALAB_MARKER_ADDITIONAL_CONFIG': config['rag.datalab_marker_additional_config'],
        'DATALAB_MARKER_SKIP_CACHE': config['rag.datalab_marker_skip_cache'],
        'DATALAB_MARKER_FORCE_OCR': config['rag.datalab_marker_force_ocr'],
        'DATALAB_MARKER_PAGINATE': config['rag.datalab_marker_paginate'],
        'DATALAB_MARKER_STRIP_EXISTING_OCR': config['rag.datalab_marker_strip_existing_ocr'],
        'DATALAB_MARKER_DISABLE_IMAGE_EXTRACTION': config['rag.datalab_marker_disable_image_extraction'],
        'DATALAB_MARKER_USE_LLM': config['rag.datalab_marker_use_llm'],
        'DATALAB_MARKER_OUTPUT_FORMAT': config['rag.datalab_marker_output_format'],
        'EXTERNAL_DOCUMENT_LOADER_URL': config['rag.external_document_loader_url'],
        'EXTERNAL_DOCUMENT_LOADER_API_KEY': config['rag.external_document_loader_api_key'],
        'EXTERNAL_DOCUMENT_LOADER_HEADERS': config['rag.external_document_loader_headers'],
        'TIKA_SERVER_URL': config['rag.tika_server_url'],
        'TIKA_SERVER_VERSION': config['rag.tika_server_version'],
        'DOCLING_SERVER_URL': config['rag.docling_server_url'],
        'DOCLING_API_KEY': config['rag.docling_api_key'],
        'DOCLING_PARAMS': config['rag.docling_params'],
        'DOCUMENT_INTELLIGENCE_ENDPOINT': config['rag.document_intelligence_endpoint'],
        'DOCUMENT_INTELLIGENCE_KEY': config['rag.document_intelligence_key'],
        'DOCUMENT_INTELLIGENCE_MODEL': config['rag.document_intelligence_model'],
        'MISTRAL_OCR_API_BASE_URL': config['rag.mistral_ocr_api_base_url'],
        'MISTRAL_OCR_API_KEY': config['rag.mistral_ocr_api_key'],
        'MISTRAL_OCR_USE_BASE64': config['rag.mistral_ocr_use_base64'],
        'MISTRAL_OCR_PARAMS': config['rag.mistral_ocr_params'],
        'PADDLEOCR_VL_BASE_URL': config['rag.paddleocr_vl_base_url'],
        'PADDLEOCR_VL_TOKEN': config['rag.paddleocr_vl_token'],
        # MinerU settings
        'MINERU_API_MODE': config['rag.mineru_api_mode'],
        'MINERU_API_URL': config['rag.mineru_api_url'],
        'MINERU_API_KEY': config['rag.mineru_api_key'],
        'MINERU_API_TIMEOUT': config['rag.mineru_api_timeout'],
        'MINERU_PARAMS': config['rag.mineru_params'],
        # Reranking settings
        'RAG_RERANKING_MODEL': config['rag.reranking_model'],
        'RAG_RERANKING_ENGINE': config['rag.reranking_engine'],
        'RAG_EXTERNAL_RERANKER_URL': config['rag.external_reranker_url'],
        'RAG_EXTERNAL_RERANKER_API_KEY': config['rag.external_reranker_api_key'],
        'RAG_EXTERNAL_RERANKER_TIMEOUT': config['rag.external_reranker_timeout'],
        # Chunking settings
        'TEXT_SPLITTER': config['rag.text_splitter'],
        'RAG_TOKENIZER_MODEL': config['rag.tokenizer_model'],
        'CHUNK_SIZE': config['rag.chunk_size'],
        'CHUNK_MIN_SIZE_TARGET': config['rag.chunk_min_size_target'],
        'ENABLE_MARKDOWN_HEADER_TEXT_SPLITTER': config['rag.enable_markdown_header_text_splitter'],
        'CHUNK_OVERLAP': config['rag.chunk_overlap'],
        # File upload settings
        'FILE_MAX_SIZE': config['rag.file.max_size'],
        'FILE_MAX_COUNT': config['rag.file.max_count'],
        'KNOWLEDGE_MAX_UPLOAD_COUNT': config['knowledge.max_upload_count'],
        'KNOWLEDGE_MAX_FILE_COUNT': config['knowledge.max_file_count'],
        'KNOWLEDGE_MAX_FILE_SIZE': config['knowledge.max_file_size'],
        'FILE_IMAGE_COMPRESSION_WIDTH': config['file.image_compression_width'],
        'FILE_IMAGE_COMPRESSION_HEIGHT': config['file.image_compression_height'],
        'ALLOWED_FILE_EXTENSIONS': config['rag.file.allowed_extensions'],
        # Integration settings
        'ENABLE_GOOGLE_DRIVE_INTEGRATION': config['google_drive.enable'],
        # Web search settings
        'web': {
            'ENABLE_WEB_SEARCH': config['web.search.enable'],
            'ENABLE_WEB_SEARCH_CONFIRMATION': config['web.search.confirmation.enable'],
            'WEB_SEARCH_CONFIRMATION_CONTENT': config['web.search.confirmation.content'],
            'WEB_SEARCH_ENGINE': config['web.search.engine'],
            'WEB_SEARCH_TRUST_ENV': config['web.search.trust_env'],
            'WEB_SEARCH_RESULT_COUNT': config['web.search.result_count'],
            'WEB_SEARCH_CONCURRENT_REQUESTS': config['web.search.concurrent_requests'],
            'WEB_FETCH_MAX_CONTENT_LENGTH': config['web.fetch.max_content_length'],
            'WEB_LOADER_CONCURRENT_REQUESTS': config['web.loader.concurrent_requests'],
            'WEB_SEARCH_DOMAIN_FILTER_LIST': config['web.search.domain.filter_list'],
            'BYPASS_WEB_SEARCH_EMBEDDING_AND_RETRIEVAL': config['web.search.bypass_embedding_and_retrieval'],
            'BYPASS_WEB_SEARCH_WEB_LOADER': config['web.search.bypass_web_loader'],
            'SEARXNG_QUERY_URL': config['web.search.searxng_query_url'],
            'SEARXNG_LANGUAGE': config['web.search.searxng_language'],
            'OPENSERP_BASE_URL': config['web.search.openserp_base_url'],
            'YACY_QUERY_URL': config['web.search.yacy_query_url'],
            'YACY_USERNAME': config['web.search.yacy_username'],
            'YACY_PASSWORD': config['web.search.yacy_password'],
            'GOOGLE_PSE_API_KEY': config['web.search.google_pse_api_key'],
            'GOOGLE_PSE_ENGINE_ID': config['web.search.google_pse_engine_id'],
            'BRAVE_SEARCH_API_KEY': config['web.search.brave_search_api_key'],
            'BRAVE_SEARCH_CONTEXT_TOKENS': config['web.search.brave_search_context_tokens'],
            'KAGI_SEARCH_API_KEY': config['web.search.kagi_search_api_key'],
            'MOJEEK_SEARCH_API_KEY': config['web.search.mojeek_search_api_key'],
            'BOCHA_SEARCH_API_KEY': config['web.search.bocha_search_api_key'],
            'SERPSTACK_API_KEY': config['web.search.serpstack_api_key'],
            'SERPSTACK_HTTPS': config['web.search.serpstack_https'],
            'SERPER_API_KEY': config['web.search.serper_api_key'],
            'SERPHOUSE_API_KEY': config['web.search.serphouse_api_key'],
            'SERPHOUSE_DOMAIN': config['web.search.serphouse_domain'],
            'SERPLY_API_KEY': config['web.search.serply_api_key'],
            'TAVILY_API_KEY': config['web.search.tavily_api_key'],
            'STAAN_API_KEY': config['web.search.staan_api_key'],
            'STAAN_MARKET': config['web.search.staan_market'],
            'STAAN_MAX_SNIPPETS': config['web.search.staan_max_snippets'],
            'SEARCHAPI_API_KEY': config['web.search.searchapi_api_key'],
            'SEARCHAPI_ENGINE': config['web.search.searchapi_engine'],
            'SERPAPI_API_KEY': config['web.search.serpapi_api_key'],
            'SERPAPI_ENGINE': config['web.search.serpapi_engine'],
            'JINA_API_KEY': config['web.search.jina_api_key'],
            'JINA_API_BASE_URL': config['web.search.jina_api_base_url'],
            'BING_SEARCH_V7_ENDPOINT': config['web.search.bing_search_v7_endpoint'],
            'BING_SEARCH_V7_SUBSCRIPTION_KEY': config['web.search.bing_search_v7_subscription_key'],
            'EXA_API_KEY': config['web.search.exa_api_key'],
            'EXA_MAX_CONTENT_LENGTH': config['web.search.exa_max_content_length'],
            'PERPLEXITY_API_KEY': config['web.search.perplexity_api_key'],
            'PERPLEXITY_MODEL': config['web.search.perplexity_model'],
            'PERPLEXITY_SEARCH_CONTEXT_USAGE': config['web.search.perplexity_search_context_usage'],
            'PERPLEXITY_SEARCH_API_URL': config['web.search.perplexity_search_api_url'],
            'MICROSOFT_WEB_IQ_API_BASE_URL': config['web.search.microsoft_web_iq_api_base_url'],
            'MICROSOFT_WEB_IQ_API_KEY': config['web.search.microsoft_web_iq_api_key'],
            'MICROSOFT_WEB_IQ_LANGUAGE': config['web.search.microsoft_web_iq_language'],
            'SOUGOU_API_SID': config['web.search.sougou_api_sid'],
            'SOUGOU_API_SK': config['web.search.sougou_api_sk'],
            'WEB_LOADER_ENGINE': config['web.loader.engine'],
            'WEB_LOADER_TIMEOUT': config['web.loader.timeout'],
            'ENABLE_WEB_LOADER_SSL_VERIFICATION': config['web.loader.ssl_verification'],
            'PLAYWRIGHT_WS_URL': config['web.loader.playwright_ws_url'],
            'PLAYWRIGHT_TIMEOUT': config['web.loader.playwright_timeout'],
            'FIRECRAWL_API_KEY': config['web.loader.firecrawl_api_key'],
            'FIRECRAWL_API_BASE_URL': config['web.loader.firecrawl_api_url'],
            'FIRECRAWL_TIMEOUT': config['web.loader.firecrawl_timeout'],
            'TAVILY_EXTRACT_DEPTH': config['web.search.tavily_extract_depth'],
            'TAVILY_SEARCH_DEPTH': config['web.search.tavily_search_depth'],
            'EXTERNAL_WEB_SEARCH_URL': config['web.search.external_web_search_url'],
            'EXTERNAL_WEB_SEARCH_API_KEY': config['web.search.external_web_search_api_key'],
            'EXTERNAL_WEB_LOADER_URL': config['web.loader.external_web_loader_url'],
            'EXTERNAL_WEB_LOADER_API_KEY': config['web.loader.external_web_loader_api_key'],
            'YOUTUBE_LOADER_LANGUAGE': config['rag.youtube_loader_language'],
            'YOUTUBE_LOADER_PROXY_URL': config['rag.youtube_loader_proxy_url'],
            'YOUTUBE_LOADER_TRANSLATION': request.app.state.YOUTUBE_LOADER_TRANSLATION,
            'YANDEX_WEB_SEARCH_URL': config['web.search.yandex_web_search_url'],
            'YANDEX_WEB_SEARCH_API_KEY': config['web.search.yandex_web_search_api_key'],
            'YANDEX_WEB_SEARCH_CONFIG': config['web.search.yandex_web_search_config'],
            'YOUCOM_API_KEY': config['web.search.youcom_api_key'],
            'LINKUP_API_KEY': config['web.search.linkup_api_key'],
            'LINKUP_SEARCH_PARAMS': config['web.search.linkup_search_params'],
        },
    }
