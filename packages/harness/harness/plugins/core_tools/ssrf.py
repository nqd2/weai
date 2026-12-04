from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import urlsplit

_BLOCKED_HOSTNAMES = frozenset(
    {
        'localhost',
        'localhost.localdomain',
        'metadata',
        'metadata.google.internal',
        'instance-data',
    }
)
_BLOCKED_HOST_SUFFIXES = ('.localhost', '.local', '.internal', '.arpa')
_CGNAT_NET = ipaddress.ip_network('100.64.0.0/10')
_ULA_NET = ipaddress.ip_network('fc00::/7')


DnsResolver = Callable[[str, int], Awaitable[Sequence[str]]]


class SsrfBlockedError(PermissionError):
    """Raised when web_fetch targets a disallowed scheme, host, or internal/private IP."""


def _assert_public_ip(raw_ip: str) -> None:
    try:
        ip_obj = ipaddress.ip_address(raw_ip.split('%', 1)[0])
    except ValueError as exc:
        raise SsrfBlockedError(f'Invalid IP address {raw_ip!r}') from exc

    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        _assert_public_ip(str(ip_obj.ipv4_mapped))

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        raise SsrfBlockedError(f'Blocked non-public IP address: {ip_obj}')
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        raise SsrfBlockedError(f'Blocked carrier-grade NAT IP address: {ip_obj}')
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj in _ULA_NET:
        raise SsrfBlockedError(f'Blocked IPv6 ULA address: {ip_obj}')


async def _default_dns_resolver(hostname: str, port: int) -> tuple[str, ...]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            ips.append(str(sockaddr[0]))
    return tuple(dict.fromkeys(ips))


def _is_ip_literal(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return True


async def validate_public_url(url: str, *, dns_resolver: DnsResolver | None = None) -> str:
    """Validate URL scheme, hostname, and DNS-resolved IPs against SSRF rules."""
    if not isinstance(url, str) or not url.strip():
        raise SsrfBlockedError('URL must be a non-empty string')
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ('http', 'https'):
        raise SsrfBlockedError(f'Blocked URL scheme {scheme!r}; only http/https allowed')
    if parsed.username or parsed.password:
        raise SsrfBlockedError('URLs with embedded credentials are not allowed')
    hostname = (parsed.hostname or '').strip().rstrip('.').lower()
    if not hostname:
        raise SsrfBlockedError('URL must include a hostname')
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_HOST_SUFFIXES):
        raise SsrfBlockedError(f'Blocked internal/metadata hostname: {hostname!r}')

    if _is_ip_literal(hostname):
        _assert_public_ip(hostname)
        return url.strip()

    port = parsed.port or (443 if scheme == 'https' else 80)
    resolver = dns_resolver or _default_dns_resolver
    try:
        resolved_ips = await resolver(hostname, port)
    except OSError as exc:
        raise SsrfBlockedError(f'DNS resolution failed for {hostname!r}: {exc}') from exc
    if not resolved_ips:
        raise SsrfBlockedError(f'DNS resolution returned no addresses for {hostname!r}')
    for ip_str in resolved_ips:
        _assert_public_ip(ip_str)
    return url.strip()
