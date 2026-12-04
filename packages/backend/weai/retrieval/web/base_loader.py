from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator, Dict, Iterator

import aiohttp
from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document

from weai.env import AIOHTTP_CLIENT_ALLOW_REDIRECTS, AIOHTTP_CLIENT_SESSION_SSL
from weai.retrieval.web.loader_base import WEB_LOADER_HEADERS, extract_metadata
from weai.utils.ssrf_http import (
    _SSRFSafeConnector,
    assert_identity_encoding,
    get_ssrf_safe_requests_session,
)

log = logging.getLogger(__name__)


class SafeWebBaseLoader(BaseLoader):
    """Fetch pages with connect-time address checks and bounded concurrency."""

    def __init__(
        self,
        web_paths,
        verify_ssl=True,
        trust_env=False,
        requests_per_second=2,
        continue_on_failure=False,
        requests_kwargs=None,
        raise_for_status=False,
        default_parser='lxml',
        bs_kwargs=None,
        bs_get_text_kwargs=None,
    ):
        self.web_paths = list(web_paths)
        self.trust_env = trust_env
        self.requests_per_second = requests_per_second
        self.continue_on_failure = continue_on_failure
        self.requests_kwargs = {**(requests_kwargs or {}), 'allow_redirects': AIOHTTP_CLIENT_ALLOW_REDIRECTS}
        self.raise_for_status = raise_for_status
        self.default_parser = default_parser
        self.bs_kwargs = bs_kwargs or {}
        self.bs_get_text_kwargs = bs_get_text_kwargs or {}
        # Preserve the synchronous loader's environment-proxy behavior.
        self.session = get_ssrf_safe_requests_session()
        self.session.verify = verify_ssl
        self.session.headers = WEB_LOADER_HEADERS

    async def fetch_all(self, urls):
        semaphore = asyncio.Semaphore(self.requests_per_second)

        async def fetch(url):
            async with semaphore:
                try:
                    return await self._fetch(url)
                except Exception as e:
                    if not self.continue_on_failure:
                        raise
                    log.warning('Error fetching %s: %s', url, e)
                    return ''

        return await asyncio.gather(*(fetch(url) for url in urls))

    async def _fetch(self, url: str, retries: int = 3, cooldown: int = 2, backoff: float = 1.5) -> str:
        connector = _SSRFSafeConnector()
        async with aiohttp.ClientSession(trust_env=self.trust_env, connector=connector) as session:
            for i in range(retries):
                try:
                    kwargs: Dict = dict(
                        headers=self.session.headers,
                        cookies=self.session.cookies.get_dict(),
                    )
                    if not self.session.verify:
                        kwargs['ssl'] = False
                    else:
                        kwargs['ssl'] = AIOHTTP_CLIENT_SESSION_SSL

                    options = self.requests_kwargs | kwargs
                    if isinstance(options.get('timeout'), (int, float)):
                        options['timeout'] = aiohttp.ClientTimeout(total=options['timeout'])
                    async with session.get(url, **options) as response:
                        if self.raise_for_status:
                            response.raise_for_status()
                        assert_identity_encoding(response.headers.getall('Content-Encoding', ()))
                        return await response.text()
                except aiohttp.ClientConnectionError as e:
                    if i == retries - 1:
                        raise
                    log.warning('Error fetching %s with attempt %s/%s: %s. Retrying...', url, i + 1, retries, e)
                    await asyncio.sleep(cooldown * backoff**i)
        raise ValueError('retry count exceeded')

    def lazy_load(self) -> Iterator[Document]:
        """Lazy load text from the url(s) in web_path with error handling."""
        for path in self.web_paths:
            try:
                with self.session.get(path, **self.requests_kwargs) as response:
                    if self.raise_for_status:
                        response.raise_for_status()
                    response.encoding = response.apparent_encoding
                    yield self._document_from_html(response.text, path)
            except Exception as e:
                log.exception('Error loading %s: %s', path, e)

    def _document_from_html(self, html: str, url: str) -> Document:
        """Build one Document."""
        from bs4 import BeautifulSoup

        parser = 'xml' if url.endswith('.xml') else self.default_parser
        soup = BeautifulSoup(html, parser, **self.bs_kwargs)
        return Document(
            page_content=soup.get_text(**self.bs_get_text_kwargs),
            metadata=extract_metadata(soup, url),
        )

    async def alazy_load(self) -> AsyncIterator[Document]:
        """Async lazy load text from the url(s) in web_path."""
        results = await self.fetch_all(self.web_paths)
        for path, html in zip(self.web_paths, results):
            # parsing a large page costs hundreds of ms, keep it off the event loop
            yield await asyncio.to_thread(self._document_from_html, html, path)

    async def aload(self) -> list[Document]:
        """Load data into Document objects."""
        return [document async for document in self.alazy_load()]
