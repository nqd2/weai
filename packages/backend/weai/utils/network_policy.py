"""Network policy configuration and operations."""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from typing import Sequence, Union



def _strip_filter_entry(entry):
    # Compose list-form env syntax passes surrounding quotes through verbatim
    return (entry or '').strip().strip('"\'').strip()


def get_allow_block_lists(filter_list):
    allow_list = []
    block_list = []

    for raw_entry in filter_list or []:
        entry = _strip_filter_entry(raw_entry)
        is_blocked = entry.startswith('!')
        if is_blocked:
            entry = _strip_filter_entry(entry[1:])
        if not entry:
            continue
        if is_blocked:
            block_list.append(entry)
        else:
            allow_list.append(entry)

    return allow_list, block_list


def is_string_allowed(string: Union[str, Sequence[str]], filter_list: list[str] | None = None) -> bool:
    """
    Checks if a string is allowed based on the provided filter list.
    :param string: The string or sequence of strings to check (e.g., domain or hostname).
    :param filter_list: List of allowed/blocked strings. Strings starting with "!" are blocked.
    :return: True if the string or sequence of strings is allowed, False otherwise.
    """
    if not filter_list:
        return True

    allow_list, block_list = get_allow_block_lists(filter_list)
    strings = [string] if isinstance(string, str) else list(string)

    # If allow list is non-empty, require domain to match one of them
    if allow_list:
        if not any(s.endswith(allowed) for s in strings for allowed in allow_list):
            return False

    # Block list always removes matches
    if any(s.endswith(blocked) for s in strings for blocked in block_list):
        return False

    return True


@lru_cache(maxsize=512)
def as_network(pattern: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    """A filter entry read as an address range, or None when the entry names a host instead.

    Surrounding whitespace and a trailing dot are stripped here rather than by each caller,
    since ip_network rejects both and the callers do not normalise the same way.
    """
    try:
        return ipaddress.ip_network((pattern or '').strip().lower().rstrip('.'), strict=False)
    except ValueError:
        return None


def _host_matches_pattern(host: str, pattern: str) -> bool:
    """Match a hostname against a filter entry on DNS label boundaries.

    `pattern` matches `host` when equal or a parent domain of it, so `corp.com`
    matches `api.corp.com` but not `evilcorp.com`. Avoids the raw-suffix confusion
    of a plain endswith.

    An entry that names an address or a CIDR range is matched by containment instead, so
    `10.0.0.0/8` covers `10.1.2.3` and an address matches any spelling of itself in its own family.
    """
    host = (host or '').strip().lower().rstrip('.')
    pattern = (pattern or '').strip().lower().rstrip('.')
    if not host or not pattern:
        return False
    network = as_network(pattern)
    if network is not None:
        try:
            return ipaddress.ip_address(host) in network
        except ValueError:
            return False  # a hostname is never inside an address range
    return host == pattern or host.endswith('.' + pattern)


def is_host_allowed(host: Union[str, Sequence[str]], filter_list: list[str] | None = None) -> bool:
    """Allow/block a hostname (or list of hostnames / resolved IPs) against a
    WEB_FETCH_FILTER_LIST-style filter, matching on label boundaries.

    Pass a parsed hostname, never a full URL: matching against a URL lets a path
    component defeat the filter (e.g. ``https://blocked.example/x`` ends with ``/x``,
    not the blocked host). Entries prefixed with ``!`` are blocked; the rest form an allowlist.
    An entry naming an address or a CIDR range is matched by containment instead.
    """
    if not filter_list:
        return True

    allow_list, _ = get_allow_block_lists(filter_list)
    hosts = [host] if isinstance(host, str) else list(host or [])

    if allow_list:
        if not any(_host_matches_pattern(h, allowed) for h in hosts for allowed in allow_list):
            return False

    return not is_host_blocked(hosts, filter_list)


def is_host_blocked(host: Union[str, Sequence[str]], filter_list: list[str] | None = None) -> bool:
    """Whether a host or resolved address matches a block entry, ignoring any allow entries."""
    _, block_list = get_allow_block_lists(filter_list)
    hosts = [host] if isinstance(host, str) else list(host or [])
    return any(_host_matches_pattern(h, blocked) for h in hosts for blocked in block_list)
