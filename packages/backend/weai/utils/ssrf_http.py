from __future__ import annotations

import http.cookiejar
import ipaddress
import logging
import socket
import urllib.parse
from typing import Sequence, Union

import aiohttp
import requests
import urllib3.connection
import urllib3.connectionpool
import validators
from requests.adapters import HTTPAdapter

from weai.config.retrieval import ENABLE_LOCAL_WEB_FETCH, WEB_FETCH_FILTER_LIST
from weai.constants import ERROR_MESSAGES
from weai.env import AIOHTTP_CLIENT_TIMEOUT
from weai.utils.network_policy import is_host_allowed, is_host_blocked

log = logging.getLogger(__name__)


def resolve_hostname(hostname: str) -> tuple[list[str], list[str]]:
    """Resolve hostname into lists of IPv4 and IPv6 address strings."""
    addr_info = socket.getaddrinfo(hostname, None)

    ipv4_addresses = [info[4][0] for info in addr_info if info[0] == socket.AF_INET]
    ipv6_addresses = [info[4][0] for info in addr_info if info[0] == socket.AF_INET6]

    return ipv4_addresses, ipv6_addresses


def _embedded_ipv4(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    """The IPv4 addresses an IPv6 address carries: mapped, compatible, 6to4, teredo and NAT64."""
    if not isinstance(addr, ipaddress.IPv6Address):
        return []

    embedded = []
    if addr.ipv4_mapped:
        embedded.append(addr.ipv4_mapped)
    if addr.sixtofour:
        embedded.append(addr.sixtofour)
    if addr.teredo:
        embedded.extend(addr.teredo)

    b = addr.packed
    # Prefixes that put the address in the last four bytes: v4-compatible and NAT64 /96.
    if b[:12] in (b'\x00' * 12, b'\x00\x64\xff\x9b' + b'\x00' * 8):
        embedded.append(ipaddress.IPv4Address(b[12:]))
    elif b[:6] == b'\x00\x64\xff\x9b\x00\x01':
        embedded.append(ipaddress.IPv4Address(bytes((b[6], b[7], b[9], b[10]))))

    return embedded


def _assert_host_allowed(host: str | None) -> None:
    if WEB_FETCH_FILTER_LIST and not is_host_allowed(host, WEB_FETCH_FILTER_LIST):
        log.warning('Blocked by filter list: %s', host)
        raise ValueError(ERROR_MESSAGES.INVALID_URL)


def _assert_addresses_allowed(addresses: Sequence[str]) -> None:
    # An IPv6 address can carry a blocked IPv4 address inside it, so judge both spellings.
    parsed = [ipaddress.ip_address(address) for address in addresses]
    candidates = [*parsed, *(ipv4 for address in parsed for ipv4 in _embedded_ipv4(address))]

    # Block entries only: an allow entry names a host, so judging a resolved address against one
    # would reject every allow-listed host.
    if is_host_blocked([str(address) for address in candidates], WEB_FETCH_FILTER_LIST):
        log.warning('Blocked by filter list: %s', ', '.join(str(address) for address in candidates))
        raise ValueError(ERROR_MESSAGES.INVALID_URL)

    if not ENABLE_LOCAL_WEB_FETCH:
        for address in candidates:
            if not address.is_global:
                log.warning('Blocked non-global address: %s', address)
                raise ValueError(ERROR_MESSAGES.INVALID_URL)


def is_identity_encoding(content_encodings: Sequence[str]) -> bool:
    """True when no content coding was applied, so the body costs what the sender transmitted."""
    return all(content_encoding.lower() in ('', 'identity') for content_encoding in content_encodings)


def assert_identity_encoding(content_encodings: Sequence[str]) -> None:
    """Reject a compressed body, whose decoded size the sender would choose for us."""
    if not is_identity_encoding(content_encodings):
        log.warning('Blocked compressed response body: %s', ', '.join(content_encodings))
        raise ValueError(ERROR_MESSAGES.COMPRESSED_RESPONSE)


def validate_url(url: Union[str, Sequence[str]]) -> bool:
    if isinstance(url, str):
        if isinstance(validators.url(url, simple_host=ENABLE_LOCAL_WEB_FETCH), validators.ValidationError):
            raise ValueError(ERROR_MESSAGES.INVALID_URL)

        # Reject parser-confusing chars: urlparse and requests/aiohttp split
        # on these differently, e.g. http://127.0.0.1\@1.1.1.1 -> urlparse
        # extracts 1.1.1.1 (public, passes filter) while requests connects
        # to 127.0.0.1 (internal). Same shape with tab/CR/LF.
        if any(ch in url for ch in ('\\', '\t', '\n', '\r')):
            log.warning('Blocked URL with parser-confusing char: %r', url)
            raise ValueError(ERROR_MESSAGES.INVALID_URL)

        parsed_url = urllib.parse.urlparse(url)

        # Protocol validation - only allow http/https
        if parsed_url.scheme not in ['http', 'https']:
            log.warning('Blocked non-HTTP(S) protocol: %s in URL: %s', parsed_url.scheme, url)
            raise ValueError(ERROR_MESSAGES.INVALID_URL)

        # Match on the parsed hostname, not the full URL: a path component would
        # otherwise let any URL slip past a hostname-based block/allow entry.
        _assert_host_allowed(parsed_url.hostname)

        try:
            ipv4_addresses, ipv6_addresses = resolve_hostname(parsed_url.hostname)
        except (socket.gaierror, UnicodeError) as e:
            # With local fetch on, a proxied deployment can carry names only the proxy resolves.
            if not ENABLE_LOCAL_WEB_FETCH:
                log.warning('Could not resolve host %s: %s', parsed_url.hostname, e)
                raise ValueError(ERROR_MESSAGES.INVALID_URL) from None
            ipv4_addresses, ipv6_addresses = [], []

        # A hostname match alone lets a DNS record point at a blocked address.
        # DNS rebinding is mitigated at the connection layer; see _SSRFSafeConnector / _SSRFSafeAdapter
        _assert_addresses_allowed(ipv4_addresses + ipv6_addresses)
        return True
    elif isinstance(url, Sequence):
        return all(validate_url(u) for u in url)
    else:
        return False


def safe_validate_urls(url: Sequence[str]) -> list[str]:
    valid_urls = []
    for u in url:
        try:
            if validate_url(u):
                valid_urls.append(u)
        except Exception as e:
            log.debug('Invalid URL %s: %s', u, e)
            continue
    return valid_urls


def _ssrf_safe_new_conn(self):
    """Resolve DNS, screen every resolved address, connect to one of them.

    Replaces urllib3's _new_conn so the DNS lookup that feeds the actual TCP
    connect is the same one we validate — no second resolution, no rebinding
    window.
    """
    host = getattr(self, '_dns_host', self.host)
    port = self.port
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError(f'getaddrinfo for {host!r} returned empty list')
    _assert_addresses_allowed([sa[0] for _, _, _, _, sa in infos])
    err = None
    for fam, typ, proto, _, sa in infos:
        sock = None
        try:
            sock = socket.socket(fam, typ, proto)
            if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(self.timeout)
            if getattr(self, 'source_address', None):
                sock.bind(self.source_address)
            for opt in getattr(self, 'socket_options', None) or ():
                if len(opt) == 4 and isinstance(opt[3], str):
                    # urllib3-future per-protocol form: (level, optname, value, "tcp"/"udp")
                    if opt[3].lower() == 'tcp':
                        sock.setsockopt(*opt[:3])
                    continue
                sock.setsockopt(*opt)
            sock.connect(sa)
            return sock
        except OSError as exc:
            err = exc
            if sock is not None:
                sock.close()
    raise err or OSError(f'connect to {host!r}:{port} failed')


class _SafeHTTPConn(urllib3.connection.HTTPConnection):
    _new_conn = _ssrf_safe_new_conn


class _SafeHTTPSConn(urllib3.connection.HTTPSConnection):
    _new_conn = _ssrf_safe_new_conn


class _SafeHTTPPool(urllib3.connectionpool.HTTPConnectionPool):
    ConnectionCls = _SafeHTTPConn


class _SafeHTTPSPool(urllib3.connectionpool.HTTPSConnectionPool):
    ConnectionCls = _SafeHTTPSConn


class _SSRFSafeAdapter(HTTPAdapter):
    """requests adapter that rejects filter-listed request targets and non-global IPs at connect time."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            'http': _SafeHTTPPool,
            'https': _SafeHTTPSPool,
        }

    def send(self, request, *args, **kwargs):
        # Per request, not per connection: the connection layer sees the proxy.
        _assert_host_allowed(urllib.parse.urlparse(request.url).hostname)
        response = super().send(request, *args, **kwargs)
        assert_identity_encoding(response.raw.headers.getlist('Content-Encoding'))
        return response


class _SSRFSafeConnector(aiohttp.TCPConnector):
    """Rejects filter-listed request targets, and non-global IPs on each new connection."""

    async def connect(self, req, traces, timeout):
        # Per request, not per connection: _resolve_host sees the proxy and pooled reuse skips it.
        _assert_host_allowed(req.url.host)
        return await super().connect(req, traces, timeout)

    async def _resolve_host(self, host, port, traces=None):
        # aiohttp answers IP-literal hosts itself without consulting a resolver.
        results = await super()._resolve_host(host, port, traces=traces)
        _assert_addresses_allowed([entry['host'] for entry in results])
        return results


def get_ssrf_safe_session(trust_env: bool = True, store_cookies: bool = True) -> aiohttp.ClientSession:
    """A one-off aiohttp session that re-validates every connection via _SSRFSafeConnector,
    defeating DNS rebinding. Use for validate_url-gated fetches of user-supplied URLs that must
    not use the shared (rebinding-vulnerable) pool. Use as a context manager so it is closed:
    ``async with get_ssrf_safe_session() as session: ...``.

    trust_env also enables environment proxies, and proxied traffic bypasses the connect-time
    IP check, because the proxy resolves the hostname instead.
    """
    return aiohttp.ClientSession(
        connector=_SSRFSafeConnector(),
        timeout=aiohttp.ClientTimeout(total=AIOHTTP_CLIENT_TIMEOUT),
        trust_env=trust_env,
        cookie_jar=None if store_cookies else aiohttp.DummyCookieJar(),
    )


def get_ssrf_safe_requests_session(trust_env: bool = True, store_cookies: bool = True) -> requests.Session:
    """The requests counterpart of get_ssrf_safe_session, with the same proxy caveat."""
    session = requests.Session()
    session.trust_env = trust_env
    if not store_cookies:
        session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
    session.mount('http://', _SSRFSafeAdapter())
    session.mount('https://', _SSRFSafeAdapter())
    return session
