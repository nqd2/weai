"""Unit tests for SSRF-safe URL validation and HTTP/aiohttp socket connectors."""

from __future__ import annotations

import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
import requests

from weai.utils import ssrf_http


def _fake_getaddrinfo_factory(mapping: dict[str, list[tuple]]):
    def _fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if host in mapping:
            return mapping[host]
        raise socket.gaierror(socket.EAI_NONAME, f'Name not resolved: {host}')

    return _fake_getaddrinfo


@pytest.fixture(autouse=True)
def _strict_ssrf_defaults(monkeypatch):
    monkeypatch.setattr(ssrf_http, 'ENABLE_LOCAL_WEB_FETCH', False)
    monkeypatch.setattr(ssrf_http, 'WEB_FETCH_FILTER_LIST', [])


@pytest.mark.parametrize(
    'address',
    [
        # RFC1918 private IPv4
        '10.0.0.1',
        '172.16.0.1',
        '192.168.1.1',
        # Loopback IPv4 & IPv6
        '127.0.0.1',
        '127.0.0.2',
        '::1',
        # Link-local & cloud metadata endpoints
        '169.254.169.254',
        '169.254.170.2',
        'fe80::1',
        # Private / ULA IPv6
        'fc00::1',
        'fd12:3456:789a::1',
        # IPv6 carrying embedded private/loopback/metadata IPv4
        '::ffff:127.0.0.1',
        '::ffff:169.254.169.254',
        '::ffff:10.0.0.5',
        '::127.0.0.1',
        '64:ff9b::169.254.169.254',
        '64:ff9b:1::10.0.0.1',
        '2002:0a00:0001::1',
    ],
)
def test_assert_addresses_allowed_blocks_non_global_and_embedded_addresses(address):
    with pytest.raises(ValueError):
        ssrf_http._assert_addresses_allowed([address])


@pytest.mark.parametrize('address', ['1.1.1.1', '8.8.8.8', '93.184.216.34', '2606:2800:220:1:248:1893:25c8:1946'])
def test_assert_addresses_allowed_permits_global_addresses(address):
    ssrf_http._assert_addresses_allowed([address])


def test_assert_addresses_allowed_blocks_if_any_resolved_ip_is_private():
    with pytest.raises(ValueError):
        ssrf_http._assert_addresses_allowed(['93.184.216.34', '169.254.169.254'])


@pytest.mark.parametrize(
    'url',
    [
        'file:///etc/passwd',
        'ftp://example.com/resource',
        'gopher://127.0.0.1:6379/_INFO',
        'javascript:alert(1)',
        'http://127.0.0.1\\@1.1.1.1/',
        'http://example.com\t/evil',
        'http://example.com\r\nX-Injected: 1',
    ],
)
def test_validate_url_blocks_non_http_schemes_and_parser_confusing_chars(url):
    with pytest.raises(ValueError):
        ssrf_http.validate_url(url)


@pytest.mark.parametrize(
    'url,ip',
    [
        ('http://127.0.0.1/admin', '127.0.0.1'),
        ('http://169.254.169.254/latest/meta-data/', '169.254.169.254'),
        ('http://10.0.0.10:8080/internal', '10.0.0.10'),
        ('http://192.168.1.1/', '192.168.1.1'),
        ('http://[::1]/secret', '::1'),
        ('http://[::ffff:169.254.169.254]/latest/meta-data/', '::ffff:169.254.169.254'),
    ],
)
def test_validate_url_blocks_private_loopback_and_metadata_targets(monkeypatch, url, ip):
    family = socket.AF_INET6 if ':' in ip else socket.AF_INET
    sockaddr = (ip, 0, 0, 0) if family == socket.AF_INET6 else (ip, 0)
    monkeypatch.setattr(
        ssrf_http.socket,
        'getaddrinfo',
        _fake_getaddrinfo_factory({ip: [(family, socket.SOCK_STREAM, 6, '', sockaddr)]}),
    )
    with pytest.raises(ValueError):
        ssrf_http.validate_url(url)


def test_validate_url_blocks_dns_pointing_to_metadata_endpoint(monkeypatch):
    monkeypatch.setattr(
        ssrf_http.socket,
        'getaddrinfo',
        _fake_getaddrinfo_factory(
            {'metadata.evil.example': [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('169.254.169.254', 0))]}
        ),
    )
    with pytest.raises(ValueError):
        ssrf_http.validate_url('https://metadata.evil.example/latest/meta-data/')


def test_validate_url_blocks_unresolvable_host_when_local_fetch_disabled(monkeypatch):
    monkeypatch.setattr(ssrf_http.socket, 'getaddrinfo', _fake_getaddrinfo_factory({}))
    with pytest.raises(ValueError):
        ssrf_http.validate_url('https://nonexistent.invalid.example/')


def test_validate_url_allows_public_hostname_and_safe_validate_urls_filters_bad(monkeypatch):
    monkeypatch.setattr(
        ssrf_http.socket,
        'getaddrinfo',
        _fake_getaddrinfo_factory(
            {
                'public.example.com': [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 0))],
                'rebind.example.com': [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.1', 0))],
            }
        ),
    )
    assert ssrf_http.validate_url('https://public.example.com/docs') is True
    assert ssrf_http.safe_validate_urls(
        [
            'https://public.example.com/docs',
            'https://rebind.example.com/secret',
            'file:///etc/passwd',
        ]
    ) == ['https://public.example.com/docs']


def test_validate_url_enforces_filter_list_allow_and_block(monkeypatch):
    monkeypatch.setattr(ssrf_http, 'WEB_FETCH_FILTER_LIST', ['allowed.example.com', '!blocked.allowed.example.com'])
    monkeypatch.setattr(
        ssrf_http.socket,
        'getaddrinfo',
        _fake_getaddrinfo_factory(
            {
                'allowed.example.com': [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 0))],
                'blocked.allowed.example.com': [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 0))],
                'other.example.com': [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 0))],
            }
        ),
    )
    assert ssrf_http.validate_url('https://allowed.example.com/page') is True
    with pytest.raises(ValueError):
        ssrf_http.validate_url('https://blocked.allowed.example.com/page')
    with pytest.raises(ValueError):
        ssrf_http.validate_url('https://other.example.com/page')


def test_ssrf_safe_new_conn_blocks_dns_rebinding_before_socket_connect(monkeypatch):
    connect_called = False

    class _FailIfConnectedSocket:
        def __init__(self, *args, **kwargs):
            nonlocal connect_called
            connect_called = True

    monkeypatch.setattr(ssrf_http.socket, 'socket', _FailIfConnectedSocket)
    monkeypatch.setattr(
        ssrf_http.socket,
        'getaddrinfo',
        _fake_getaddrinfo_factory(
            {'rebind.example.com': [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('169.254.169.254', 80))]}
        ),
    )

    conn = SimpleNamespace(
        host='rebind.example.com',
        port=80,
        timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
        source_address=None,
        socket_options=(),
    )
    with pytest.raises(ValueError):
        ssrf_http._ssrf_safe_new_conn(conn)
    assert connect_called is False


def test_ssrf_safe_adapter_blocks_filter_listed_redirect_target(monkeypatch):
    monkeypatch.setattr(ssrf_http, 'WEB_FETCH_FILTER_LIST', ['!internal.example.com'])
    adapter = ssrf_http._SSRFSafeAdapter()
    req = requests.Request('GET', 'https://internal.example.com/admin').prepare()
    with pytest.raises(ValueError):
        adapter.send(req)


def test_identity_encoding_rejects_compressed_responses():
    assert ssrf_http.is_identity_encoding([]) is True
    assert ssrf_http.is_identity_encoding(['', 'identity', 'IDENTITY']) is True
    assert ssrf_http.is_identity_encoding(['gzip']) is False
    ssrf_http.assert_identity_encoding(['identity'])
    with pytest.raises(ValueError):
        ssrf_http.assert_identity_encoding(['br'])


@pytest.mark.asyncio
async def test_ssrf_safe_connector_blocks_private_ip_at_resolve_and_filter_host_at_connect(monkeypatch):
    connector = ssrf_http._SSRFSafeConnector()
    try:
        monkeypatch.setattr(
            aiohttp.TCPConnector,
            '_resolve_host',
            AsyncMock(return_value=[{'host': '127.0.0.1', 'port': 80, 'family': socket.AF_INET}]),
        )
        with pytest.raises(ValueError):
            await connector._resolve_host('rebind.example.com', 80)

        monkeypatch.setattr(ssrf_http, 'WEB_FETCH_FILTER_LIST', ['!blocked.example.com'])
        fake_req = SimpleNamespace(url=SimpleNamespace(host='blocked.example.com'))
        with pytest.raises(ValueError):
            await connector.connect(fake_req, [], None)
    finally:
        await connector.close()


@pytest.mark.asyncio
async def test_session_factories_wire_ssrf_guards():
    req_session = ssrf_http.get_ssrf_safe_requests_session(trust_env=False, store_cookies=False)
    try:
        assert req_session.trust_env is False
        assert isinstance(req_session.get_adapter('http://example.com'), ssrf_http._SSRFSafeAdapter)
        assert isinstance(req_session.get_adapter('https://example.com'), ssrf_http._SSRFSafeAdapter)
    finally:
        req_session.close()

    async with ssrf_http.get_ssrf_safe_session(trust_env=False, store_cookies=False) as aio_session:
        assert aio_session.trust_env is False
        assert isinstance(aio_session.connector, ssrf_http._SSRFSafeConnector)
        assert isinstance(aio_session.cookie_jar, aiohttp.DummyCookieJar)
