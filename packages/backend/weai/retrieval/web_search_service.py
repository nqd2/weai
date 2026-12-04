from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from fastapi import HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from langchain_core.documents import Document
from pydantic import BaseModel

from weai.models.config import Config
from weai.config.webui_chat import DEFAULT_LOCALE
from weai.constants import ERROR_MESSAGES
from weai.env import AIOHTTP_CLIENT_SESSION_SSL, USER_AGENT
from weai.retrieval.ingestion import save_docs_to_vector_db
from weai.retrieval.model_factory import RETRIEVAL_CONFIG_KEYS
from weai.retrieval.url_content import get_content_from_url
from weai.retrieval.web.azure import search_azure
from weai.retrieval.web.bing import search_bing
from weai.retrieval.web.bocha import search_bocha
from weai.retrieval.web.brave import search_brave
from weai.retrieval.web.brave_llm_context import search_brave_llm_context
from weai.retrieval.web.duckduckgo import search_duckduckgo
from weai.retrieval.web.exa import search_exa
from weai.retrieval.web.external import search_external
from weai.retrieval.web.firecrawl import search_firecrawl
from weai.retrieval.web.google_pse import search_google_pse
from weai.retrieval.web.jina_search import search_jina
from weai.retrieval.web.kagi import search_kagi
from weai.retrieval.web.linkup import search_linkup
from weai.retrieval.web.main import SearchResult
from weai.retrieval.web.microsoft_web_iq import search_microsoft_web_iq
from weai.retrieval.web.mojeek import search_mojeek
from weai.retrieval.web.openserp import search_openserp
from weai.retrieval.web.perplexity import search_perplexity
from weai.retrieval.web.perplexity_search import search_perplexity_search
from weai.retrieval.web.searchapi import search_searchapi
from weai.retrieval.web.searxng import search_searxng
from weai.retrieval.web.serpapi import search_serpapi
from weai.retrieval.web.serper import search_serper
from weai.retrieval.web.serphouse import search_serphouse
from weai.retrieval.web.serply import search_serply
from weai.retrieval.web.serpstack import search_serpstack
from weai.retrieval.web.sougou import search_sougou
from weai.retrieval.web.staan import search_staan
from weai.retrieval.web.tavily import search_tavily
from weai.retrieval.web.loader_factory import get_web_loader
from weai.retrieval.web.yacy import search_yacy
from weai.retrieval.web.yandex import search_yandex
from weai.retrieval.web.ydc import search_youcom
from weai.utils.access_control import has_permission
from weai.utils.text_utils import calculate_sha256_string

log = logging.getLogger(__name__)


class SearchForm(BaseModel):
    queries: list[str]


async def search_web(
    request: Request, engine: str, query: str, user=None, *, config: dict | None = None
) -> list[SearchResult]:
    """Dispatch a web search query to the configured engine and return results.

    Providers that have been migrated to async (aiohttp) are awaited natively.
    Legacy sync providers are offloaded via ``asyncio.to_thread`` to avoid
    blocking the event loop.
    """

    # TODO: add playwright to search the web
    if config is None:
        config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    if engine == 'perplexity_search':
        if config['web.search.perplexity_api_key']:
            return await asyncio.to_thread(
                search_perplexity_search,
                config['web.search.perplexity_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
                config['web.search.perplexity_search_api_url'],
                user,
            )
        else:
            raise Exception('No PERPLEXITY_API_KEY found in environment variables')
    elif engine == 'searxng':
        if config['web.search.searxng_query_url']:
            searxng_kwargs = {'language': config['web.search.searxng_language']}
            return await search_searxng(
                config['web.search.searxng_query_url'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
                **searxng_kwargs,
            )
        else:
            raise Exception('No SEARXNG_QUERY_URL found in environment variables')
    elif engine == 'openserp':
        if config['web.search.openserp_base_url']:
            return await search_openserp(
                config['web.search.openserp_base_url'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No OPENSERP_BASE_URL found in environment variables')
    elif engine == 'yacy':
        if config['web.search.yacy_query_url']:
            return await asyncio.to_thread(
                search_yacy,
                config['web.search.yacy_query_url'],
                config['web.search.yacy_username'],
                config['web.search.yacy_password'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No YACY_QUERY_URL found in environment variables')
    elif engine == 'google_pse':
        if config['web.search.google_pse_api_key'] and config['web.search.google_pse_engine_id']:
            return await search_google_pse(
                config['web.search.google_pse_api_key'],
                config['web.search.google_pse_engine_id'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
                referer=config['weai.url'],
            )
        else:
            raise Exception('No GOOGLE_PSE_API_KEY or GOOGLE_PSE_ENGINE_ID found in environment variables')
    elif engine == 'brave':
        if config['web.search.brave_search_api_key']:
            return await search_brave(
                config['web.search.brave_search_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No BRAVE_SEARCH_API_KEY found in environment variables')
    elif engine == 'brave_llm_context':
        if config['web.search.brave_search_api_key']:
            return await asyncio.to_thread(
                search_brave_llm_context,
                config['web.search.brave_search_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
                config['web.search.brave_search_context_tokens'],
            )
        else:
            raise Exception('No BRAVE_SEARCH_API_KEY found in environment variables')
    elif engine == 'kagi':
        if config['web.search.kagi_search_api_key']:
            return await asyncio.to_thread(
                search_kagi,
                config['web.search.kagi_search_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No KAGI_SEARCH_API_KEY found in environment variables')
    elif engine == 'mojeek':
        if config['web.search.mojeek_search_api_key']:
            return await asyncio.to_thread(
                search_mojeek,
                config['web.search.mojeek_search_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No MOJEEK_SEARCH_API_KEY found in environment variables')
    elif engine == 'bocha':
        if config['web.search.bocha_search_api_key']:
            return await asyncio.to_thread(
                search_bocha,
                config['web.search.bocha_search_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No BOCHA_SEARCH_API_KEY found in environment variables')
    elif engine == 'serpstack':
        if config['web.search.serpstack_api_key']:
            return await search_serpstack(
                config['web.search.serpstack_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
                https_enabled=config['web.search.serpstack_https'],
            )
        else:
            raise Exception('No SERPSTACK_API_KEY found in environment variables')
    elif engine == 'serper':
        if config['web.search.serper_api_key']:
            return await search_serper(
                config['web.search.serper_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No SERPER_API_KEY found in environment variables')
    elif engine == 'serphouse':
        if config['web.search.serphouse_api_key']:
            return await search_serphouse(
                config['web.search.serphouse_api_key'],
                config['web.search.serphouse_domain'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No SERPHOUSE_API_KEY found in environment variables')
    elif engine == 'serply':
        if config['web.search.serply_api_key']:
            return await asyncio.to_thread(
                search_serply,
                config['web.search.serply_api_key'],
                query,
                config['web.search.result_count'],
                filter_list=config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No SERPLY_API_KEY found in environment variables')
    elif engine == 'duckduckgo':
        return await asyncio.to_thread(
            search_duckduckgo,
            query,
            config['web.search.result_count'],
            config['web.search.domain.filter_list'],
            concurrent_requests=config['web.search.concurrent_requests'],
            backend=config['web.search.ddgs_backend'],
        )
    elif engine == 'tavily':
        if config['web.search.tavily_api_key']:
            return await asyncio.to_thread(
                search_tavily,
                config['web.search.tavily_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
                search_depth=config['web.search.tavily_search_depth'],
            )
        else:
            raise Exception('No TAVILY_API_KEY found in environment variables')
    elif engine == 'staan':
        if config['web.search.staan_api_key']:
            return await asyncio.to_thread(
                search_staan,
                config['web.search.staan_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
                market=config['web.search.staan_market'],
                max_snippets=config['web.search.staan_max_snippets'],
            )
        else:
            raise Exception('No STAAN_API_KEY found in environment variables')
    elif engine == 'exa':
        if config['web.search.exa_api_key']:
            return await asyncio.to_thread(
                search_exa,
                config['web.search.exa_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
                max_content_length=config['web.search.exa_max_content_length'],
            )
        else:
            raise Exception('No EXA_API_KEY found in environment variables')
    elif engine == 'searchapi':
        if config['web.search.searchapi_api_key']:
            return await asyncio.to_thread(
                search_searchapi,
                config['web.search.searchapi_api_key'],
                config['web.search.searchapi_engine'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No SEARCHAPI_API_KEY found in environment variables')
    elif engine == 'serpapi':
        if config['web.search.serpapi_api_key']:
            return await asyncio.to_thread(
                search_serpapi,
                config['web.search.serpapi_api_key'],
                config['web.search.serpapi_engine'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No SERPAPI_API_KEY found in environment variables')
    elif engine == 'jina':
        return await asyncio.to_thread(
            search_jina,
            config['web.search.jina_api_key'],
            query,
            config['web.search.result_count'],
            config['web.search.jina_api_base_url'],
        )
    elif engine == 'bing':
        return await asyncio.to_thread(
            search_bing,
            config['web.search.bing_search_v7_subscription_key'],
            config['web.search.bing_search_v7_endpoint'],
            str(DEFAULT_LOCALE),
            query,
            config['web.search.result_count'],
            config['web.search.domain.filter_list'],
        )
    elif engine == 'azure':
        if (
            config['web.search.azure_ai_search_api_key']
            and config['web.search.azure_ai_search_endpoint']
            and config['web.search.azure_ai_search_index_name']
        ):
            return await asyncio.to_thread(
                search_azure,
                config['web.search.azure_ai_search_api_key'],
                config['web.search.azure_ai_search_endpoint'],
                config['web.search.azure_ai_search_index_name'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception(
                'AZURE_AI_SEARCH_API_KEY, AZURE_AI_SEARCH_ENDPOINT, and AZURE_AI_SEARCH_INDEX_NAME are required for Azure AI Search'
            )
    elif engine == 'perplexity':
        return await asyncio.to_thread(
            search_perplexity,
            config['web.search.perplexity_api_key'],
            query,
            config['web.search.result_count'],
            config['web.search.domain.filter_list'],
            model=config['web.search.perplexity_model'],
            search_context_usage=config['web.search.perplexity_search_context_usage'],
        )
    elif engine == 'microsoft_web_iq':
        if config['web.search.microsoft_web_iq_api_key']:
            return await asyncio.to_thread(
                search_microsoft_web_iq,
                config['web.search.microsoft_web_iq_api_base_url'],
                config['web.search.microsoft_web_iq_api_key'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
                config['web.search.microsoft_web_iq_language'],
                user,
            )
        else:
            raise Exception('No MICROSOFT_WEB_IQ_API_KEY found in environment variables')
    elif engine == 'sougou':
        if config['web.search.sougou_api_sid'] and config['web.search.sougou_api_sk']:
            return await asyncio.to_thread(
                search_sougou,
                config['web.search.sougou_api_sid'],
                config['web.search.sougou_api_sk'],
                query,
                config['web.search.result_count'],
                config['web.search.domain.filter_list'],
            )
        else:
            raise Exception('No SOUGOU_API_SID or SOUGOU_API_SK found in environment variables')
    elif engine == 'firecrawl':
        return await asyncio.to_thread(
            search_firecrawl,
            config['web.loader.firecrawl_api_url'],
            config['web.loader.firecrawl_api_key'],
            query,
            config['web.search.result_count'],
            config['web.search.domain.filter_list'],
        )
    elif engine == 'external':
        return await asyncio.to_thread(
            search_external,
            request,
            config['web.search.external_web_search_url'],
            config['web.search.external_web_search_api_key'],
            query,
            config['web.search.result_count'],
            config['web.search.domain.filter_list'],
            user=user,
        )
    elif engine == 'yandex':
        return await asyncio.to_thread(
            search_yandex,
            request,
            config['web.search.yandex_web_search_url'],
            config['web.search.yandex_web_search_api_key'],
            config['web.search.yandex_web_search_config'],
            query,
            config['web.search.result_count'],
            config['web.search.domain.filter_list'],
            user=user,
        )
    elif engine == 'youcom':
        return await asyncio.to_thread(
            search_youcom,
            config['web.search.youcom_api_key'],
            query,
            config['web.search.result_count'],
            config['web.search.domain.filter_list'],
        )
    elif engine == 'linkup':
        if config['web.search.linkup_api_key']:
            return await asyncio.to_thread(
                search_linkup,
                api_key=config['web.search.linkup_api_key'],
                query=query,
                count=config['web.search.result_count'],
                filter_list=config['web.search.domain.filter_list'],
                params=config['web.search.linkup_search_params'],
            )
        else:
            raise Exception('No LINKUP_API_KEY found in environment variables')
    else:
        raise Exception('No search engine API key found in environment variables')


async def process_web_search(request: Request, form_data: SearchForm, user=None):
    config = await Config.get_many(*RETRIEVAL_CONFIG_KEYS.values())
    if not config['web.search.enable']:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    if user.role != 'admin' and not await has_permission(user.id, 'features.web_search', config['user.permissions']):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )

    urls = []
    result_items = []

    try:
        logging.debug('trying to web search with %s', (config['web.search.engine'], form_data.queries))

        # Use semaphore to limit concurrent requests based on WEB_SEARCH_CONCURRENT_REQUESTS
        # 0 or None = unlimited (previous behavior), positive number = limited concurrency
        # Set to 1 for sequential execution (rate-limited APIs like Brave free tier)
        concurrent_limit = config['web.search.concurrent_requests']

        if concurrent_limit:
            # Limited concurrency with semaphore
            semaphore = asyncio.Semaphore(concurrent_limit)

            async def search_query_with_semaphore(query):
                async with semaphore:
                    return await search_web(
                        request,
                        config['web.search.engine'],
                        query,
                        user,
                        config=config,
                    )

            search_tasks = [search_query_with_semaphore(query) for query in form_data.queries]
        else:
            # Unlimited parallel execution
            search_tasks = [
                search_web(
                    request,
                    config['web.search.engine'],
                    query,
                    user,
                    config=config,
                )
                for query in form_data.queries
            ]

        search_results = await asyncio.gather(*search_tasks)

        for result in search_results:
            if result:
                for item in result:
                    if item and item.link:
                        result_items.append(item)
                        urls.append(item.link)

        urls = list(dict.fromkeys(urls))
        log.debug('urls: %s', urls)

    except Exception as e:
        log.exception('Web search failed')
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(e, ERROR_MESSAGES.WEB_SEARCH_ERROR),
        )

    if len(urls) == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.DEFAULT('No results found from web search'),
        )

    try:
        if config['web.search.bypass_web_loader']:
            search_results = [item for result in search_results for item in result if result]

            docs = [
                Document(
                    page_content=result.snippet,
                    metadata={
                        'source': result.link,
                        'title': result.title,
                        'snippet': result.snippet,
                        'link': result.link,
                    },
                )
                for result in search_results
                if hasattr(result, 'snippet') and result.snippet is not None
            ]
        else:
            loader = get_web_loader(urls, config)
            docs = await loader.aload()

        urls = [
            doc.metadata.get('source') for doc in docs if doc.metadata.get('source')
        ]  # only keep the urls returned by the loader
        url_set = set(urls)
        result_items = [
            dict(item) for item in result_items if item.link in url_set
        ]  # only keep the search results that have been loaded

        if config['web.search.bypass_embedding_and_retrieval']:
            return {
                'status': True,
                'collection_name': None,
                'filenames': urls,
                'items': result_items,
                'docs': [
                    {
                        'content': doc.page_content,
                        'metadata': doc.metadata,
                    }
                    for doc in docs
                ],
                'loaded_count': len(docs),
            }
        else:
            if not any(doc.page_content.strip() for doc in docs):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=ERROR_MESSAGES.DEFAULT('None of the web search results could be loaded'),
                )

            # Create a single collection for all documents
            # Bind the ephemeral collection to its owner so filter_accessible_collections can scope it per-user.
            collection_name = f'web-search-{user.id}-{calculate_sha256_string("-".join(form_data.queries))}'[:63]

            try:
                await run_in_threadpool(
                    save_docs_to_vector_db,
                    request,
                    docs,
                    collection_name,
                    config,
                    overwrite=True,
                    user=user,
                )
            except Exception as e:
                # Surface the failure instead of returning an unusable collection
                log.exception(f'Error saving web search results to vector DB: {e}')
                raise HTTPException(
                    status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail='Failed to embed and store the retrieved web pages. Check the embedding configuration in Admin Settings > Documents.',
                )

            return {
                'status': True,
                'collection_names': [collection_name],
                'items': result_items,
                'filenames': urls,
                'loaded_count': len(docs),
            }
    except HTTPException:
        raise
    except Exception as e:
        log.exception('Web search content loading failed')
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(e, ERROR_MESSAGES.WEB_SEARCH_ERROR),
        )
