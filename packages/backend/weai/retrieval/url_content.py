from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import re
import tempfile
import urllib.parse

import requests

from weai.constants import ERROR_MESSAGES
from weai.env import AIOHTTP_CLIENT_ALLOW_REDIRECTS
from weai.models.config import Config
from weai.retrieval.loaders.youtube import YoutubeLoader
from weai.retrieval.web.loader_base import WEB_LOADER_HEADERS
from weai.retrieval.web.loader_factory import get_web_loader
from weai.utils.ssrf_http import get_ssrf_safe_requests_session, validate_url

log = logging.getLogger(__name__)

TEXT_APPLICATION_CONTENT_TYPES = {
    'application/javascript',
    'application/json',
    'application/xml',
    'application/x-javascript',
}


def is_youtube_url(url: str) -> bool:
    youtube_regex = r'^(https?://)?(www\.)?(youtube\.com|youtu\.be)/.+$'
    return re.match(youtube_regex, url) is not None


def get_loader(request, url: str, config: dict):
    if is_youtube_url(url):
        return YoutubeLoader(
            url,
            language=config['rag.youtube_loader_language'],
            proxy_url=config['rag.youtube_loader_proxy_url'],
        )
    return get_web_loader(url, config)


def build_loader_from_config(config: dict):
    """Build a document loader with the shared retrieval settings."""
    from weai.retrieval.loaders.main import Loader

    return Loader(config)


def _extract_text_from_binary_response(
    request, response: requests.Response, url: str, config: dict
) -> tuple[str, list]:
    """Download response body to a temp file and extract text using the Loader pipeline."""
    content_type = response.headers.get('Content-Type', '').split(';')[0].strip()

    # Derive filename from URL path, falling back to Content-Disposition or mime guess
    url_path = urllib.parse.urlparse(url).path
    filename = os.path.basename(url_path) if url_path else ''

    if not filename or '.' not in filename:
        cd = response.headers.get('Content-Disposition', '')
        if 'filename=' in cd:
            filename = cd.split('filename=')[-1].strip('"\'')

    if not filename or '.' not in filename:
        ext = mimetypes.guess_extension(content_type) or ''
        filename = f'download{ext}'
    elif not mimetypes.guess_type(filename)[0] and content_type != 'application/octet-stream':
        # The dot in names like arXiv's 1706.03762 is not an extension.
        filename += mimetypes.guess_extension(content_type) or ''

    suffix = '.' + filename.split('.')[-1].lower() if '.' in filename else ''

    max_size = config['rag.file.max_size']
    max_bytes = int(max_size) * 1024 * 1024 if max_size else 0

    tmp_fd, tmp_path = tempfile.mkstemp(suffix=suffix)
    try:
        downloaded = 0
        # Stream to disk; response.content buffers the whole body in memory first.
        with os.fdopen(tmp_fd, 'wb') as tmp:
            for chunk in response.iter_content(64 * 1024):
                downloaded += len(chunk)
                if max_bytes and downloaded > max_bytes:
                    raise ValueError(ERROR_MESSAGES.FILE_TOO_LARGE(size=f'{max_size} MB'))
                tmp.write(chunk)

        loader = build_loader_from_config(config)
        docs = loader.load(filename, content_type, tmp_path)
        for doc in docs:
            doc.metadata['source'] = url
        content = ' '.join([doc.page_content for doc in docs])
        return content, docs
    finally:
        os.remove(tmp_path)


def _is_text_content_type(content_type: str) -> bool:
    """Return True if the content type should be handled by the web loader."""
    ct = content_type.split(';')[0].strip().lower()
    if not ct:
        return True
    if ct.startswith('text/'):
        return True
    if ct in TEXT_APPLICATION_CONTENT_TYPES:
        return True
    return ct.endswith(('+xml', '+json'))


async def get_content_from_url(request, url: str, *, config: dict | None = None) -> tuple[str, list]:
    if config is None:
        config = await Config.get_many(
            'rag.content_extraction_engine',
            'rag.datalab_marker_additional_config',
            'rag.datalab_marker_api_base_url',
            'rag.datalab_marker_api_key',
            'rag.datalab_marker_disable_image_extraction',
            'rag.datalab_marker_force_ocr',
            'rag.datalab_marker_format_lines',
            'rag.datalab_marker_output_format',
            'rag.datalab_marker_paginate',
            'rag.datalab_marker_skip_cache',
            'rag.datalab_marker_strip_existing_ocr',
            'rag.datalab_marker_use_llm',
            'rag.docling_api_key',
            'rag.docling_params',
            'rag.docling_server_url',
            'rag.document_intelligence_endpoint',
            'rag.document_intelligence_key',
            'rag.document_intelligence_model',
            'web.loader.ssl_verification',
            'web.search.exa_api_key',
            'rag.external_document_loader_api_key',
            'rag.external_document_loader_headers',
            'rag.external_document_loader_url',
            'web.loader.external_web_loader_api_key',
            'web.loader.external_web_loader_url',
            'rag.file.max_size',
            'web.loader.firecrawl_api_url',
            'web.loader.firecrawl_api_key',
            'web.loader.firecrawl_timeout',
            'web.search.microsoft_web_iq_api_base_url',
            'web.search.microsoft_web_iq_api_key',
            'web.search.microsoft_web_iq_language',
            'rag.mineru_api_key',
            'rag.mineru_api_mode',
            'rag.mineru_api_timeout',
            'rag.mineru_api_url',
            'rag.mineru_file_extensions',
            'rag.mineru_params',
            'rag.mistral_ocr_api_base_url',
            'rag.mistral_ocr_api_key',
            'rag.mistral_ocr_params',
            'rag.mistral_ocr_use_base64',
            'rag.paddleocr_vl_base_url',
            'rag.paddleocr_vl_token',
            'rag.pdf_extract_images',
            'rag.pdf_loader_mode',
            'web.loader.playwright_timeout',
            'web.loader.playwright_ws_url',
            'web.search.tavily_api_key',
            'web.search.tavily_extract_depth',
            'rag.tika_server_url',
            'rag.tika_server_version',
            'web.loader.concurrent_requests',
            'web.loader.engine',
            'web.loader.timeout',
            'web.search.trust_env',
            'rag.youtube_loader_language',
            'rag.youtube_loader_proxy_url',
        )

    # Offload synchronous SSRF-guarded probe + document loader so the event loop stays free.
    return await asyncio.to_thread(_get_content_from_url_sync, request, url, config)


def _get_content_from_url_sync(request, url: str, config: dict):
    # Validate URL before making any request (blocks private IPs, non-HTTP, filter list)
    validate_url(url)

    # Send YouTube URLs directly to YoutubeLoader; probing youtu.be can misclassify its 303 as binary.
    if is_youtube_url(url):
        loader = get_loader(request, url, config)
        docs = loader.load()
        content = ' '.join([doc.page_content for doc in docs])
        return content, docs

    try:
        # Probe through the connect-time SSRF guard; bare requests.get re-resolves (DNS-rebinding gap).
        session = get_ssrf_safe_requests_session()
        session.headers = WEB_LOADER_HEADERS
        session.verify = config['web.loader.ssl_verification']
        response = session.get(url, stream=True, timeout=30, allow_redirects=AIOHTTP_CLIENT_ALLOW_REDIRECTS)
        response.raise_for_status()
        content_type = response.headers.get('Content-Type', '')
    except Exception:
        content_type = ''
        response = None

    # Text / HTML / unknown — use the configured web loader
    if response is None or _is_text_content_type(content_type):
        if response is not None:
            response.close()
        loader = get_loader(request, url, config)
        docs = loader.load()
        content = ' '.join([doc.page_content for doc in docs])
        return content, docs

    # Binary content (PDF, DOCX, XLSX, PPTX, etc.) — download and extract
    try:
        return _extract_text_from_binary_response(request, response, url, config)
    finally:
        response.close()
