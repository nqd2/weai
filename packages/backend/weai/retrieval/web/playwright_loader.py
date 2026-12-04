from __future__ import annotations

import asyncio
import logging
import urllib.parse
import urllib.request
from importlib import import_module
from typing import AsyncIterator, Dict, Iterable, Iterator, List, Optional, Tuple, Union

import aiohttp
from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document

from weai.env import (
    AIOHTTP_CLIENT_ALLOW_REDIRECTS,
    AIOHTTP_CLIENT_SESSION_SSL,
    AIOHTTP_CLIENT_SSL_CERT_FILE,
    USE_SLIM,
)
from weai.retrieval.web.loader_base import RateLimitMixin, URLProcessingMixin
from weai.utils.ssrf_http import (
    assert_identity_encoding,
    get_ssrf_safe_requests_session,
    get_ssrf_safe_session,
    validate_url,
)

log = logging.getLogger(__name__)

# accept-encoding goes because the client must advertise only codecs it can decode, the rest
# because the client derives them from the URL and body it is actually given. content-encoding
# stays: the browser's body is forwarded byte for byte, so its own labelling still applies.
_DROPPED_REQUEST_HEADERS = {'accept-encoding', 'connection', 'content-length', 'host', 'transfer-encoding'}

# The clients hand us a decoded body, so the sender's framing no longer describes it.
_DROPPED_RESPONSE_HEADERS = {'connection', 'content-encoding', 'content-length', 'transfer-encoding'}

# The Playwright loader only reads the page HTML, which none of these feed.
_DROPPED_RESOURCE_TYPES = {'font', 'image', 'media'}

# unstructured keeps only the first <main>, so text in any others would be dropped.
_UNWRAP_EXTRA_MAINS = (
    '() => { const mains = document.querySelectorAll("main"); '
    'if (mains.length > 1) mains.forEach(main => main.replaceWith(...main.childNodes)); }'
)


def _forwardable_request_headers(headers: Dict[str, str]) -> Dict[str, str]:
    forwardable = {name: value for name, value in headers.items() if name.lower() not in _DROPPED_REQUEST_HEADERS}
    return forwardable | {'Accept-Encoding': 'identity'}


def _fulfillable_response_headers(header_pairs: Iterable[Tuple[str, str]]) -> Dict[str, str]:
    """Collapse repeated headers the way route.fulfill expects: set-cookie by newline, rest by comma.

    Takes pairs rather than a mapping because reading either client's headers as a mapping loses
    duplicate Set-Cookie values, leaving one malformed cookie or one of the two.
    """
    collected: Dict[str, List[str]] = {}
    for name, value in header_pairs:
        name = name.lower()  # grouping by the sender's case would split a repeated header
        if name not in _DROPPED_RESPONSE_HEADERS:
            collected.setdefault(name, []).append(value)
    return {name: ('\n' if name == 'set-cookie' else ', ').join(values) for name, values in collected.items()}


class SafePlaywrightURLLoader(BaseLoader, RateLimitMixin, URLProcessingMixin):
    """Load HTML pages safely with Playwright, supporting SSL verification, rate limiting, and remote browser connection."""

    def __init__(
        self,
        web_paths: List[str],
        verify_ssl: bool = True,
        trust_env: bool = False,
        requests_per_second: Optional[float] = None,
        continue_on_failure: bool = True,
        headless: bool = True,
        remove_selectors: Optional[List[str]] = None,
        proxy: Optional[Dict[str, str]] = None,
        playwright_ws_url: Optional[str] = None,
        playwright_timeout: Optional[int] = 10000,
    ):
        """Initialize with additional safety parameters and remote browser support."""
        if USE_SLIM:
            raise HTTPException(
                503, 'Playwright is unavailable in slim. Use basic HTTP fetching or an external web loader.'
            )

        for package in ('playwright', 'unstructured'):
            import_module(package)

        proxy_server = proxy.get('server') if proxy else None
        if trust_env and not proxy_server:
            env_proxies = urllib.request.getproxies()
            env_proxy_server = env_proxies.get('https') or env_proxies.get('http')
            if env_proxy_server:
                if proxy:
                    proxy['server'] = env_proxy_server
                else:
                    proxy = {'server': env_proxy_server}

        self.urls = web_paths
        self.continue_on_failure = continue_on_failure
        self.headless = headless if playwright_ws_url is None else False
        self.remove_selectors = remove_selectors or []
        self.proxy = proxy
        self.verify_ssl = verify_ssl
        self.requests_per_second = requests_per_second
        self.last_request_time = None
        self.playwright_ws_url = playwright_ws_url
        self.trust_env = trust_env
        self.playwright_timeout = playwright_timeout

    @staticmethod
    def _extract_html(html):
        from unstructured.partition.html import partition_html

        return '\n\n'.join(str(element) for element in partition_html(text=html))

    def _request_timeout(self) -> float:
        # per-hop budget, since page.goto's timeout cannot reach into our own fetch and 0 disables
        # it. aiohttp treats it as a total where requests only caps each read, so sync runs looser.
        return (self.playwright_timeout or 30000) / 1000

    def _requests_verify(self) -> Union[bool, str]:
        """requests takes a CA path where aiohttp takes the parsed SSLContext.

        A bundle named directly in AIOHTTP_CLIENT_SESSION_SSL reaches us already parsed and
        cannot be expressed here, so that form falls back to the global bundle or certifi.
        """
        if not self.verify_ssl or AIOHTTP_CLIENT_SESSION_SSL is False:
            return False
        if AIOHTTP_CLIENT_SESSION_SSL is True:
            return True  # no usable global CA bundle, so both clients land on certifi
        return AIOHTTP_CLIENT_SSL_CERT_FILE or True

    def _intercept_navigation_sync(self, route, session):
        req = route.request
        if req.resource_type in _DROPPED_RESOURCE_TYPES:
            route.abort()
            return

        hop_cookies: List[Tuple[str, str]] = []

        try:
            headers = _forwardable_request_headers(req.all_headers())
            post_data = req.post_data_buffer
            verify, timeout = self._requests_verify(), self._request_timeout()

            # The browser would resolve the hostname again, after the check; fetch it ourselves.
            def fetch(url):
                validate_url(url)
                return session.request(
                    req.method,
                    url,
                    headers=headers,
                    data=post_data,
                    allow_redirects=False,
                    verify=verify,
                    timeout=timeout,
                )

            resp = fetch(req.url)

            if 300 <= resp.status_code < 400:
                for _ in range(20):
                    if not AIOHTTP_CLIENT_ALLOW_REDIRECTS:
                        route.abort()
                        return

                    location = resp.headers.get('location')
                    if not location:
                        break

                    # only the last hop is fulfilled, so carry each hop's cookies to the browser
                    hop_cookies += [('set-cookie', v) for v in resp.raw.headers.getlist('set-cookie')]
                    resp = fetch(urllib.parse.urljoin(resp.url, location))
                    if not 300 <= resp.status_code < 400:
                        break
                else:
                    route.abort()
                    return
        except Exception as e:
            log.debug('Playwright loader could not fetch %s: %s', req.url, e)
            route.abort()
            return

        route.fulfill(
            status=resp.status_code,
            headers=_fulfillable_response_headers(hop_cookies + list(resp.raw.headers.items())),
            body=resp.content,
        )

    async def _intercept_navigation(self, route, session):
        req = route.request
        if req.resource_type in _DROPPED_RESOURCE_TYPES:
            await route.abort()
            return

        hop_cookies: List[Tuple[str, str]] = []

        try:
            headers = _forwardable_request_headers(await req.all_headers())
            post_data = req.post_data_buffer

            # The browser would resolve the hostname again, after the check; fetch it ourselves.
            async def fetch(url):
                await run_in_threadpool(validate_url, url)
                response = await session.request(
                    req.method,
                    url,
                    headers=headers,
                    data=post_data,
                    allow_redirects=False,
                    ssl=AIOHTTP_CLIENT_SESSION_SSL if self.verify_ssl else False,
                    timeout=aiohttp.ClientTimeout(total=self._request_timeout()),
                )
                assert_identity_encoding(response.headers.getall('Content-Encoding', ()))
                # aiohttp only returns the connection to the pool once the body is buffered
                return response, await response.read()

            resp, body = await fetch(req.url)

            if 300 <= resp.status < 400:
                for _ in range(20):
                    if not AIOHTTP_CLIENT_ALLOW_REDIRECTS:
                        await route.abort()
                        return

                    location = resp.headers.get('location')
                    if not location:
                        break

                    # only the last hop is fulfilled, so carry each hop's cookies to the browser
                    hop_cookies += [('set-cookie', v) for v in resp.headers.getall('Set-Cookie', [])]
                    resp, body = await fetch(urllib.parse.urljoin(str(resp.url), location))
                    if not 300 <= resp.status < 400:
                        break
                else:
                    await route.abort()
                    return
        except Exception as e:
            log.debug('Playwright loader could not fetch %s: %s', req.url, e)
            await route.abort()
            return

        await route.fulfill(
            status=resp.status,
            headers=_fulfillable_response_headers(hop_cookies + list(resp.headers.items())),
            body=body,
        )

    def lazy_load(self) -> Iterator[Document]:
        """Safely load URLs synchronously with support for remote browser."""
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            if self.playwright_ws_url:
                browser = p.chromium.connect(self.playwright_ws_url)
            else:
                browser = p.chromium.launch(headless=self.headless, proxy=self.proxy)

            with browser:
                for url in self.urls:
                    try:
                        self._safe_process_url_sync(url)
                        with (
                            get_ssrf_safe_requests_session(self.trust_env, store_cookies=False) as session,
                            browser.new_page(service_workers='block') as page,
                        ):
                            page.route('**/*', lambda route: self._intercept_navigation_sync(route, session))
                            # sync close() hangs the dispatcher; a no-op handler still never connects to the server
                            page.route_web_socket('**/*', lambda ws_route: None)
                            response = page.goto(url, timeout=self.playwright_timeout)
                            if response is None:
                                raise ValueError(f'page.goto() returned None for url {url}')

                            for selector in self.remove_selectors:
                                for element in page.locator(selector).all():
                                    if element.is_visible():
                                        element.evaluate('element => element.remove()')
                            page.evaluate(_UNWRAP_EXTRA_MAINS)
                            text = self._extract_html(page.content())
                            page.unroute_all(behavior='ignoreErrors')
                            metadata = {'source': url}
                            yield Document(page_content=text, metadata=metadata)
                    except Exception as e:
                        if self.continue_on_failure:
                            log.exception('Error loading %s: %s', url, e)
                            continue
                        raise e

    async def alazy_load(self) -> AsyncIterator[Document]:
        """Safely load URLs asynchronously with support for remote browser."""
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            if self.playwright_ws_url:
                browser = await p.chromium.connect(self.playwright_ws_url)
            else:
                browser = await p.chromium.launch(headless=self.headless, proxy=self.proxy)

            async with browser:
                for url in self.urls:
                    try:
                        await self._safe_process_url(url)
                        async with (
                            get_ssrf_safe_session(self.trust_env, store_cookies=False) as session,
                            await browser.new_page(service_workers='block') as page,
                        ):
                            await page.route('**/*', lambda route: self._intercept_navigation(route, session))
                            await page.route_web_socket('**/*', lambda ws_route: ws_route.close())
                            response = await page.goto(url, timeout=self.playwright_timeout)
                            if response is None:
                                raise ValueError(f'page.goto() returned None for url {url}')

                            for selector in self.remove_selectors:
                                for element in await page.locator(selector).all():
                                    if await element.is_visible():
                                        await element.evaluate('element => element.remove()')
                            await page.evaluate(_UNWRAP_EXTRA_MAINS)
                            text = await asyncio.to_thread(self._extract_html, await page.content())
                            await page.unroute_all(behavior='ignoreErrors')
                            metadata = {'source': url}
                            yield Document(page_content=text, metadata=metadata)
                    except Exception as e:
                        if self.continue_on_failure:
                            log.exception('Error loading %s: %s', url, e)
                            continue
                        raise e
