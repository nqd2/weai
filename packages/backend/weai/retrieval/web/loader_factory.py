from __future__ import annotations

import logging
from typing import Sequence, Union

from weai.config.defaults import DEFAULT_CONFIG
from weai.constants import ERROR_MESSAGES
from weai.retrieval.loaders.external_web import ExternalWebLoader
from weai.retrieval.web.base_loader import SafeWebBaseLoader
from weai.retrieval.web.playwright_loader import SafePlaywrightURLLoader
from weai.retrieval.web.provider_loaders import (
    SafeExaLoader,
    SafeFireCrawlLoader,
    SafeMicrosoftWebIQLoader,
    SafeTavilyLoader,
)
from weai.utils.ssrf_http import safe_validate_urls

log = logging.getLogger(__name__)


def get_web_loader(
    urls: Union[str, Sequence[str]],
    config: dict,
):
    safe_urls = safe_validate_urls([urls] if isinstance(urls, str) else urls)

    if not safe_urls:
        log.warning('All provided URLs were blocked or invalid: %s', urls)
        raise ValueError(ERROR_MESSAGES.INVALID_URL)

    def cfg(key):
        # Preserve the web loaders' fallback for legacy null settings.
        value = config.get(key)
        return DEFAULT_CONFIG[key] if value is None else value

    engine = cfg('web.loader.engine')
    web_loader_timeout = cfg('web.loader.timeout')

    web_loader_args = {
        'web_paths': safe_urls,
        'verify_ssl': config['web.loader.ssl_verification'],
        'requests_per_second': config['web.loader.concurrent_requests'],
        'continue_on_failure': True,
        'trust_env': config['web.search.trust_env'],
    }

    WebLoaderClass = None

    if engine == '' or engine == 'safe_web':
        WebLoaderClass = SafeWebBaseLoader

        request_kwargs = {}
        if web_loader_timeout:
            try:
                timeout_value = float(web_loader_timeout)
            except ValueError:
                timeout_value = None

            if timeout_value:
                request_kwargs['timeout'] = timeout_value

        if request_kwargs:
            web_loader_args['requests_kwargs'] = request_kwargs

    if engine == 'playwright':
        WebLoaderClass = SafePlaywrightURLLoader
        web_loader_args['playwright_timeout'] = cfg('web.loader.playwright_timeout')
        playwright_ws_url = cfg('web.loader.playwright_ws_url')
        if playwright_ws_url:
            web_loader_args['playwright_ws_url'] = playwright_ws_url

    if engine == 'firecrawl':
        WebLoaderClass = SafeFireCrawlLoader
        web_loader_args['api_key'] = cfg('web.loader.firecrawl_api_key')
        web_loader_args['api_url'] = cfg('web.loader.firecrawl_api_url')
        firecrawl_timeout = cfg('web.loader.firecrawl_timeout')
        if firecrawl_timeout:
            try:
                web_loader_args['timeout'] = int(firecrawl_timeout)
            except ValueError:
                pass

    if engine == 'tavily':
        WebLoaderClass = SafeTavilyLoader
        web_loader_args['api_key'] = cfg('web.search.tavily_api_key')
        web_loader_args['extract_depth'] = cfg('web.search.tavily_extract_depth')

    if engine == 'exa':
        WebLoaderClass = SafeExaLoader
        web_loader_args['api_key'] = cfg('web.search.exa_api_key')
        web_loader_args['timeout'] = web_loader_timeout

    if engine == 'microsoft_web_iq':
        WebLoaderClass = SafeMicrosoftWebIQLoader
        web_loader_args['api_base_url'] = cfg('web.search.microsoft_web_iq_api_base_url')
        web_loader_args['api_key'] = cfg('web.search.microsoft_web_iq_api_key')
        web_loader_args['language'] = cfg('web.search.microsoft_web_iq_language')
        if web_loader_timeout:
            try:
                web_loader_args['timeout'] = int(web_loader_timeout)
            except ValueError:
                pass

    if engine == 'external':
        WebLoaderClass = ExternalWebLoader
        web_loader_args['external_url'] = cfg('web.loader.external_web_loader_url')
        web_loader_args['external_api_key'] = cfg('web.loader.external_web_loader_api_key')

    if WebLoaderClass:
        web_loader = WebLoaderClass(**web_loader_args)

        log.debug(
            'Using WEB_LOADER_ENGINE %s for %s URLs',
            web_loader.__class__.__name__,
            len(safe_urls),
        )

        return web_loader
    else:
        raise ValueError(
            f'Invalid WEB_LOADER_ENGINE: {engine}. '
            "Please set it to 'safe_web', 'playwright', 'firecrawl', 'tavily', 'exa', 'external', or 'microsoft_web_iq'."
        )
