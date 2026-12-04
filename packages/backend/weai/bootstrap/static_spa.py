"""Static assets, SPA fallback with OG metadata injection, PWA manifest, OpenSearch, and cache serving."""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import re

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, applications
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from weai.config import paths_storage
from weai.config.paths_storage import CACHE_DIR, STATIC_DIR
from weai.env import FRONTEND_BUILD_DIR
from weai.env import AIOHTTP_CLIENT_SESSION_SSL
from weai.models.config import Config
from weai.utils.auth import get_verified_user
from weai.utils.session_pool import get_session

log = logging.getLogger(__name__)

router = APIRouter()

_VALID_HOST_RE = re.compile(r'^[A-Za-z0-9.\-:\[\]]+$')


def _resolve_request_origin(scope: dict) -> str | None:
    """Resolve a sanitized ``scheme://host`` origin from request scope headers."""
    headers = Headers(scope=scope)
    host = (headers.get('x-forwarded-host') or headers.get('host') or '').split(',')[0].strip()
    if not host or host.startswith('.') or not _VALID_HOST_RE.match(host):
        return None

    scheme = headers.get('x-forwarded-proto', '').split(',')[0].strip().lower()
    if scheme not in ('http', 'https'):
        cf_visitor = headers.get('cf-visitor', '')
        if cf_visitor:
            try:
                cf_scheme = str(json.loads(cf_visitor).get('scheme', '')).lower()
                if cf_scheme in ('http', 'https'):
                    scheme = cf_scheme
            except (ValueError, TypeError, AttributeError):
                pass
    if scheme not in ('http', 'https'):
        scheme = str(scope.get('scheme', 'http')).lower()
    if scheme not in ('http', 'https'):
        return None
    return f'{scheme}://{host}'


def _inject_absolute_og_urls(html: str, origin: str) -> str:
    """Rewrite relative Open Graph and Twitter image/url tags to absolute URLs."""
    html = html.replace(
        '<meta property="og:url" content="/" />',
        f'<meta property="og:url" content="{origin}/" />',
    )
    html = html.replace(
        'content="/static/og-image.jpeg"',
        f'content="{origin}/static/og-image.jpeg"',
    )
    return html


class SPAStaticFiles(StaticFiles):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._html_cache: dict[tuple[str, int, int], str] = {}

    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except (HTTPException, StarletteHTTPException) as ex:
            if ex.status_code == 404:
                if path.endswith('.js'):
                    raise ex
                return await super().get_response('index.html', scope)
            raise ex

    def _read_html_cached(self, full_path: str, stat_result: os.stat_result) -> str:
        cache_key = (full_path, stat_result.st_mtime_ns, stat_result.st_size)
        cached = self._html_cache.get(cache_key)
        if cached is not None:
            return cached
        with open(full_path, encoding='utf-8') as f:
            html = f.read()
        self._html_cache.clear()
        self._html_cache[cache_key] = html
        return html

    def file_response(
        self, full_path: str, stat_result: os.stat_result, scope: dict, status_code: int = 200
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        if full_path.endswith('.html'):
            # Stale cached HTML references chunks from an older build
            response.headers['Cache-Control'] = 'no-cache'
            if response.status_code != 304:
                origin = _resolve_request_origin(scope)
                if origin:
                    html = _inject_absolute_og_urls(
                        self._read_html_cached(full_path, stat_result),
                        origin,
                    )
                    encoded = html.encode('utf-8')
                    headers = dict(response.headers)
                    headers['content-length'] = str(len(encoded))
                    headers.pop('content-type', None)
                    body = b'' if scope.get('method') == 'HEAD' else encoded
                    return Response(
                        content=body,
                        status_code=status_code,
                        headers=headers,
                        media_type='text/html',
                    )
        return response


class CORSStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers['Access-Control-Allow-Origin'] = '*'
        return response


@router.get('/manifest.json')
async def get_manifest_json(request: Request):
    external_pwa_manifest_url = getattr(request.app.state, 'EXTERNAL_PWA_MANIFEST_URL', None)
    if external_pwa_manifest_url:
        session = await get_session()
        async with session.get(
            external_pwa_manifest_url,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
        ) as r:
            r.raise_for_status()
            return await r.json()
    weai_name = getattr(request.app.state, 'WEAI_NAME', paths_storage.WEAI_NAME)
    return {
        'name': weai_name,
        'short_name': weai_name,
        'description': f'{weai_name} is an open, extensible, user-friendly interface for AI that adapts to your workflow.',
        'start_url': '/',
        'display': 'standalone',
        'background_color': '#343541',
        'icons': [
            {
                'src': '/static/android-chrome-192x192.png',
                'type': 'image/png',
                'sizes': '192x192',
                'purpose': 'any',
            },
            {
                'src': '/static/logo.png',
                'type': 'image/png',
                'sizes': '512x512',
                'purpose': 'any',
            },
            {
                'src': '/static/logo.png',
                'type': 'image/png',
                'sizes': '512x512',
                'purpose': 'maskable',
            },
        ],
        'share_target': {
            'action': '/',
            'method': 'GET',
            'params': {'text': 'shared'},
        },
    }


@router.get('/opensearch.xml')
async def get_opensearch_xml(request: Request):
    weai_url = await Config.get('weai.url')
    weai_name = getattr(request.app.state, 'WEAI_NAME', paths_storage.WEAI_NAME)
    xml_content = rf"""
    <OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/" xmlns:moz="http://www.mozilla.org/2006/browser/search/">
    <ShortName>{weai_name}</ShortName>
    <Description>Search {weai_name}</Description>
    <InputEncoding>UTF-8</InputEncoding>
    <Image width="16" height="16" type="image/x-icon">{weai_url}/static/favicon.png</Image>
    <Url type="text/html" method="get" template="{weai_url}/?q={'{searchTerms}'}"/>
    <moz:SearchForm>{weai_url}</moz:SearchForm>
    </OpenSearchDescription>
    """
    return Response(content=xml_content, media_type='application/xml')


@router.get('/cache/{path:path}')
async def serve_cache_file(
    path: str,
    user=Depends(get_verified_user),
):
    """Serve cached files (e.g. tool outputs) with path-traversal protection."""
    file_path = os.path.abspath(os.path.join(CACHE_DIR, path))
    cache_root = os.path.abspath(CACHE_DIR) + os.sep
    if not file_path.startswith(cache_root):
        raise HTTPException(status_code=404, detail='File not found')
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail='File not found')

    mime, _ = mimetypes.guess_type(file_path)
    inline_safe = mime and mime.split('/', 1)[0] in {'image', 'audio', 'video'}
    headers = {'X-Content-Type-Options': 'nosniff'}
    if not inline_safe:
        headers['Content-Disposition'] = f'attachment; filename="{os.path.basename(file_path)}"'
    return FileResponse(file_path, headers=headers)


def swagger_ui_html(*args, **kwargs):
    return get_swagger_ui_html(
        *args,
        **kwargs,
        swagger_js_url='/static/swagger-ui/swagger-ui-bundle.js',
        swagger_css_url='/static/swagger-ui/swagger-ui.css',
        swagger_favicon_url='/static/swagger-ui/favicon.png',
    )


def mount_static_and_spa(app: FastAPI) -> None:
    """Register MIME types, Swagger UI assets, `/static`, `/pyodide`, and SPA `/` mount."""
    # Windows registry entries can override these with text/plain, which breaks module and wasm loading
    mimetypes.add_type('text/javascript', '.js')
    mimetypes.add_type('text/javascript', '.mjs')
    mimetypes.add_type('application/wasm', '.wasm')
    # Python before 3.13 only knows .webp from /etc/mime.types, which the Docker image does not ship
    mimetypes.add_type('image/webp', '.webp')

    app.mount('/static', StaticFiles(directory=STATIC_DIR, check_dir=False), name='static')
    applications.get_swagger_ui_html = swagger_ui_html

    if os.path.exists(FRONTEND_BUILD_DIR):
        pyodide_dir = FRONTEND_BUILD_DIR / 'pyodide'
        if os.path.exists(pyodide_dir):
            app.mount('/pyodide', CORSStaticFiles(directory=pyodide_dir), name='pyodide')

        app.mount(
            '/',
            SPAStaticFiles(directory=FRONTEND_BUILD_DIR, html=True),
            name='spa-static-files',
        )
    else:
        log.warning(f"Frontend build directory not found at '{FRONTEND_BUILD_DIR}'. Serving API only.")
