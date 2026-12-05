from __future__ import annotations

import logging
import math
import urllib.request
from typing import AsyncIterator, Dict, Iterator, List, Literal, Optional, Sequence, Union

import requests
from fastapi.concurrency import run_in_threadpool
from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document

from weai.config.retrieval import MICROSOFT_WEB_IQ_API_BASE_URL
from weai.retrieval.loaders.microsoft_web_iq import MicrosoftWebIQLoader
from weai.retrieval.loaders.tavily import TavilyLoader
from weai.retrieval.web.firecrawl import scrape_firecrawl_url
from weai.retrieval.web.loader_base import RateLimitMixin, URLProcessingMixin

log = logging.getLogger(__name__)


class SafeExaLoader(BaseLoader, RateLimitMixin):
    def __init__(
        self,
        web_paths: Union[str, Sequence[str]],
        api_key: str,
        timeout: Optional[str] = None,
        verify_ssl: bool = True,
        trust_env: bool = False,
        requests_per_second: Optional[float] = None,
        continue_on_failure: bool = True,
    ):
        if not api_key or not api_key.strip():
            raise ValueError('Exa web loader requires an EXA_API_KEY')
        self.web_paths = [web_paths] if isinstance(web_paths, str) else list(web_paths)
        self.api_key = api_key
        try:
            request_timeout = float(timeout)
        except (TypeError, ValueError):
            request_timeout = 60
        self.timeout = request_timeout if math.isfinite(request_timeout) and request_timeout > 0 else 60
        self.verify_ssl = verify_ssl
        self.trust_env = trust_env
        self.requests_per_second = requests_per_second
        self.last_request_time = None
        self.continue_on_failure = continue_on_failure

    def lazy_load(self) -> Iterator[Document]:
        from weai.retrieval.web.exa import EXA_API_BASE

        loaded = 0
        with requests.Session() as session:
            session.trust_env = self.trust_env
            session.verify = self.verify_ssl
            session.headers.update({'Authorization': f'Bearer {self.api_key}'})
            for offset in range(0, len(self.web_paths), 100):
                urls = self.web_paths[offset : offset + 100]
                self._sync_wait_for_rate_limit()
                try:
                    response = session.post(
                        f'{EXA_API_BASE}/contents',
                        json={'urls': urls, 'text': True},
                        timeout=self.timeout,
                        allow_redirects=False,
                    )
                    if response.status_code in (401, 402, 403):
                        raise PermissionError(
                            f'Exa web loader authentication or billing failed (HTTP {response.status_code})'
                        )
                    response.raise_for_status()
                    data = response.json()
                    if not isinstance(data, dict) or not isinstance(data.get('results'), list):
                        raise ValueError('Invalid Exa Contents response')
                    if data.get('statuses') is not None and not isinstance(data['statuses'], list):
                        raise ValueError('Invalid Exa Contents statuses')
                except PermissionError:
                    raise
                except (requests.RequestException, ValueError) as e:
                    # Do not log provider bodies or exception messages, which can contain credentials.
                    log.warning('Exa web loader batch failed (%s)', type(e).__name__)
                    if not self.continue_on_failure:
                        raise ValueError('Exa web loader request failed') from None
                    continue

                failed_ids = {
                    status.get('id')
                    for status in (data.get('statuses') or [])
                    if isinstance(status, dict)
                    and isinstance(status.get('id'), str)
                    and status.get('status') != 'success'
                }
                documents = {}
                for result in data['results']:
                    if not isinstance(result, dict):
                        continue
                    source = next((result.get(key) for key in ('id', 'url') if result.get(key) in urls), None)
                    content = result.get('text')
                    if source is None or source in failed_ids or not isinstance(content, str):
                        continue
                    if not content.strip():
                        continue
                    metadata = {'source': source}
                    if isinstance(result.get('title'), str):
                        metadata['title'] = result['title']
                    documents[source] = Document(page_content=content, metadata=metadata)

                missing = len(set(urls) - documents.keys())
                if missing:
                    log.warning('Exa web loader could not load %s URL(s)', missing)
                    if not self.continue_on_failure:
                        raise ValueError(f'Exa web loader could not load {missing} URL(s)')
                for url in urls:
                    if url in documents:
                        loaded += 1
                        yield documents[url]

        if not loaded:
            raise ValueError('Exa web loader could not load any page content')

    async def alazy_load(self) -> AsyncIterator[Document]:
        docs = await run_in_threadpool(lambda: list(self.lazy_load()))
        for doc in docs:
            yield doc


class SafeFireCrawlLoader(BaseLoader, RateLimitMixin, URLProcessingMixin):
    def __init__(
        self,
        web_paths,
        verify_ssl: bool = True,
        trust_env: bool = False,
        requests_per_second: Optional[float] = None,
        continue_on_failure: bool = True,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
        timeout: Optional[int] = None,
        mode: Literal['crawl', 'scrape', 'map'] = 'scrape',
        proxy: Optional[Dict[str, str]] = None,
        params: Optional[Dict] = None,
    ):
        proxy_server = proxy.get('server') if proxy else None
        if trust_env and not proxy_server:
            env_proxies = urllib.request.getproxies()
            env_proxy_server = env_proxies.get('https') or env_proxies.get('http')
            if env_proxy_server:
                if proxy:
                    proxy['server'] = env_proxy_server
                else:
                    proxy = {'server': env_proxy_server}
        self.web_paths = web_paths
        self.verify_ssl = verify_ssl
        self.requests_per_second = requests_per_second
        self.last_request_time = None
        self.trust_env = trust_env
        self.continue_on_failure = continue_on_failure
        self.api_key = api_key
        self.api_url = (api_url or 'https://api.firecrawl.dev').rstrip('/')
        self.timeout = timeout
        self.mode = mode
        self.params = params or {}

    def lazy_load(self) -> Iterator[Document]:
        for url in self.web_paths:
            try:
                self._sync_wait_for_rate_limit()
                doc = scrape_firecrawl_url(
                    self.api_url,
                    self.api_key,
                    url,
                    verify_ssl=self.verify_ssl,
                    timeout=self.timeout,
                    params=self.params,
                )
                if doc is not None:
                    yield doc
            except Exception as e:
                if self.continue_on_failure:
                    log.warning('Error extracting content from %s with Firecrawl: %s', url, e)
                    continue
                raise

    async def alazy_load(self):
        for url in self.web_paths:
            try:
                await self._wait_for_rate_limit()
                doc = await run_in_threadpool(
                    scrape_firecrawl_url,
                    self.api_url,
                    self.api_key,
                    url,
                    verify_ssl=self.verify_ssl,
                    timeout=self.timeout,
                    params=self.params,
                )
                if doc is not None:
                    yield doc
            except Exception as e:
                if self.continue_on_failure:
                    log.warning('Error extracting content from %s with Firecrawl: %s', url, e)
                    continue
                raise


class SafeTavilyLoader(BaseLoader, RateLimitMixin, URLProcessingMixin):
    def __init__(
        self,
        web_paths: Union[str, List[str]],
        api_key: str,
        extract_depth: Literal['basic', 'advanced'] = 'basic',
        continue_on_failure: bool = True,
        requests_per_second: Optional[float] = None,
        verify_ssl: bool = True,
        trust_env: bool = False,
        proxy: Optional[Dict[str, str]] = None,
    ):
        proxy_server = proxy.get('server') if proxy else None
        if trust_env and not proxy_server:
            env_proxies = urllib.request.getproxies()
            env_proxy_server = env_proxies.get('https') or env_proxies.get('http')
            if env_proxy_server:
                if proxy:
                    proxy['server'] = env_proxy_server
                else:
                    proxy = {'server': env_proxy_server}

        self.web_paths = web_paths if isinstance(web_paths, list) else [web_paths]
        self.api_key = api_key
        self.extract_depth = extract_depth
        self.continue_on_failure = continue_on_failure
        self.verify_ssl = verify_ssl
        self.trust_env = trust_env
        self.proxy = proxy
        self.requests_per_second = requests_per_second
        self.last_request_time = None

    def lazy_load(self) -> Iterator[Document]:
        """Load documents with rate limiting support, delegating to TavilyLoader."""
        valid_urls = []
        for url in self.web_paths:
            try:
                self._safe_process_url_sync(url)
                valid_urls.append(url)
            except Exception as e:
                log.warning('SSL verification failed for %s: %s', url, str(e))
                if not self.continue_on_failure:
                    raise e
        if not valid_urls:
            if self.continue_on_failure:
                log.warning('No valid URLs to process after SSL verification')
                return
            raise ValueError('No valid URLs to process after SSL verification')
        try:
            loader = TavilyLoader(
                urls=valid_urls,
                api_key=self.api_key,
                extract_depth=self.extract_depth,
                continue_on_failure=self.continue_on_failure,
            )
            yield from loader.lazy_load()
        except Exception as e:
            if self.continue_on_failure:
                log.exception('Error extracting content from URLs: %s', e)
            else:
                raise e

    async def alazy_load(self) -> AsyncIterator[Document]:
        """Async version with rate limiting and SSL verification."""
        valid_urls = []
        for url in self.web_paths:
            try:
                await self._safe_process_url(url)
                valid_urls.append(url)
            except Exception as e:
                log.warning('SSL verification failed for %s: %s', url, str(e))
                if not self.continue_on_failure:
                    raise e

        if not valid_urls:
            if self.continue_on_failure:
                log.warning('No valid URLs to process after SSL verification')
                return
            raise ValueError('No valid URLs to process after SSL verification')

        try:
            loader = TavilyLoader(
                urls=valid_urls,
                api_key=self.api_key,
                extract_depth=self.extract_depth,
                continue_on_failure=self.continue_on_failure,
            )
            async for document in loader.alazy_load():
                yield document
        except Exception as e:
            if self.continue_on_failure:
                log.exception('Error loading URLs: %s', e)
            else:
                raise e


class SafeMicrosoftWebIQLoader(BaseLoader, RateLimitMixin, URLProcessingMixin):
    def __init__(
        self,
        web_paths: Union[str, List[str]],
        api_key: str,
        api_base_url: str = MICROSOFT_WEB_IQ_API_BASE_URL,
        language: str = 'en',
        verify_ssl: bool = True,
        trust_env: bool = False,
        requests_per_second: Optional[float] = None,
        continue_on_failure: bool = True,
        timeout: Optional[int] = None,
    ):
        self.web_paths = web_paths if isinstance(web_paths, list) else [web_paths]
        self.api_key = api_key
        self.api_base_url = api_base_url
        self.language = language
        self.verify_ssl = verify_ssl
        self.trust_env = trust_env
        self.requests_per_second = requests_per_second
        self.last_request_time = None
        self.continue_on_failure = continue_on_failure
        self.timeout = timeout

    def lazy_load(self) -> Iterator[Document]:
        valid_urls = []
        for url in self.web_paths:
            try:
                self._safe_process_url_sync(url)
                valid_urls.append(url)
            except Exception as e:
                log.warning('SSL verification failed for %s: %s', url, str(e))
                if not self.continue_on_failure:
                    raise e
        if not valid_urls:
            if self.continue_on_failure:
                log.warning('No valid URLs to process after SSL verification')
                return
            raise ValueError('No valid URLs to process after SSL verification')

        loader = MicrosoftWebIQLoader(
            urls=valid_urls,
            api_base_url=self.api_base_url,
            api_key=self.api_key,
            language=self.language,
            verify_ssl=self.verify_ssl,
            timeout=self.timeout,
            continue_on_failure=self.continue_on_failure,
        )
        yield from loader.lazy_load()

    async def alazy_load(self) -> AsyncIterator[Document]:
        try:
            docs = await run_in_threadpool(lambda: list(self.lazy_load()))
            for doc in docs:
                yield doc
        except Exception as e:
            if self.continue_on_failure:
                log.warning('Error browsing URLs with Microsoft Web IQ: %s', e)
            else:
                raise e
