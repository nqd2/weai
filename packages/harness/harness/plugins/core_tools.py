"""Core built-in tools plugin consuming FilesystemService, ShellService, ArtifactService, and ToolService."""

from __future__ import annotations

import asyncio
import difflib
import ipaddress
import json
import socket
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from harness.seams.artifacts import ARTIFACT_SERVICE, ArtifactService
from harness.seams.execution import FILESYSTEM_SERVICE, SHELL_SERVICE, FilesystemService, ShellService
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext

if TYPE_CHECKING:
    from harness.kernel.context import Context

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
_MAX_FETCH_BYTES = 2 * 1024 * 1024
_MAX_REDIRECTS = 5

SearchFn = Callable[[str, int], Awaitable[list[dict[str, Any]]] | list[dict[str, Any]]]
DnsResolver = Callable[[str, int], Awaitable[Sequence[str]]]


class SsrfBlockedError(PermissionError):
    """Raised when web_fetch targets a disallowed scheme, host, or internal/private IP."""


class UserInputRequiredError(RuntimeError):
    """Raised by ask_user to pause the run in waiting_user_input state."""

    pause_state: str = 'waiting_user_input'

    def __init__(
        self,
        question: str,
        *,
        options: tuple[str, ...] = (),
        call_id: str = '',
    ) -> None:
        super().__init__(question)
        self.question = question
        self.options = options
        self.call_id = call_id


@dataclass(frozen=True, slots=True)
class CoreToolsConfig:
    """Configuration for CoreToolsPlugin."""

    http_client: httpx.AsyncClient | None = None
    search_fn: SearchFn | None = None
    dns_resolver: DnsResolver | None = None
    web_timeout_s: float = 15.0
    max_fetch_bytes: int = _MAX_FETCH_BYTES
    respect_policy_allow_network: bool = False


def _resolve_config(config: Any) -> CoreToolsConfig:
    if config is None:
        return CoreToolsConfig()
    if isinstance(config, CoreToolsConfig):
        return config
    if isinstance(config, Mapping):
        return CoreToolsConfig(
            http_client=config.get('http_client'),
            search_fn=config.get('search_fn'),
            dns_resolver=config.get('dns_resolver'),
            web_timeout_s=float(config.get('web_timeout_s', 15.0)),
            max_fetch_bytes=int(config.get('max_fetch_bytes', _MAX_FETCH_BYTES)),
            respect_policy_allow_network=bool(config.get('respect_policy_allow_network', False)),
        )
    raise TypeError(f'Unsupported CoreToolsPlugin config: {type(config).__name__}')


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


def _extract_readable_text(raw_bytes: bytes, content_type: str) -> str:
    text = raw_bytes.decode('utf-8', errors='replace')
    if 'html' not in content_type.lower() and '<html' not in text[:512].lower():
        return text
    soup = BeautifulSoup(text, 'html.parser')
    for tag in soup(['script', 'style', 'noscript', 'svg']):
        tag.decompose()
    lines = [line.strip() for line in soup.get_text(separator='\n').splitlines()]
    return '\n'.join(line for line in lines if line)


def _default_ddgs_search(query: str, max_results: int) -> list[dict[str, Any]]:
    from ddgs import DDGS

    with DDGS() as client:
        return list(client.text(query, max_results=max_results))


def _check_network_allowed(ctx: ToolExecutionContext, config: CoreToolsConfig) -> None:
    if config.respect_policy_allow_network and ctx.policy is not None and not ctx.policy.allow_network:
        raise PermissionError('Network tools are disabled by ExecutionPolicy (allow_network=False)')


class _CoreToolHandlers:
    """Handlers delegating strictly to harness capability seams."""

    def __init__(
        self,
        *,
        fs: FilesystemService,
        shell: ShellService,
        artifacts: ArtifactService,
        config: CoreToolsConfig,
    ) -> None:
        self._fs = fs
        self._shell = shell
        self._artifacts = artifacts
        self._config = config
        self._owns_client = config.http_client is None
        self._client: httpx.AsyncClient | None = config.http_client

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._config.web_timeout_s),
                follow_redirects=False,
                headers={'User-Agent': 'mini-hermes-harness/0.1'},
            )
        return self._client

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def read_file(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        path = str(args['path'])
        offset = int(args.get('offset', 0))
        raw_limit = args.get('limit')
        limit = int(raw_limit) if raw_limit is not None else None
        return await self._fs.read(path, offset=offset, limit=limit, policy=ctx.policy)

    async def write_file(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        path = str(args['path'])
        content = str(args['content'])
        stat = await self._fs.write(path, content, policy=ctx.policy)
        return json.dumps({'path': stat.path, 'size_bytes': stat.size_bytes}, ensure_ascii=False)

    async def edit_file(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        path = str(args['path'])
        old_text = str(args['old_text'])
        new_text = str(args['new_text'])
        replace_all = bool(args.get('replace_all', False))
        if hasattr(self._fs, 'edit_with_diff'):
            stat, diff = await self._fs.edit_with_diff(
                path,
                old_text,
                new_text,
                replace_all=replace_all,
                policy=ctx.policy,
            )
            return diff or f'Edited {stat.path} ({stat.size_bytes} bytes)'
        before = await self._fs.read(path, policy=ctx.policy)
        stat = await self._fs.edit(path, old_text, new_text, replace_all=replace_all, policy=ctx.policy)
        after = await self._fs.read(path, policy=ctx.policy)
        diff = ''.join(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile=f'a/{stat.path}',
                tofile=f'b/{stat.path}',
            )
        )
        return diff or f'Edited {stat.path} ({stat.size_bytes} bytes)'

    async def glob_files(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        pattern = str(args['pattern'])
        path = str(args.get('path', '.'))
        matches = await self._fs.glob(pattern, path=path, policy=ctx.policy)
        return json.dumps(list(matches), ensure_ascii=False)

    async def grep_files(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        pattern = str(args['pattern'])
        path = str(args.get('path', '.'))
        glob_filter = args.get('glob_filter')
        max_matches = int(args.get('max_matches', 200))
        matches = await self._fs.grep(
            pattern,
            path=path,
            glob_filter=str(glob_filter) if glob_filter is not None else None,
            max_matches=max_matches,
            policy=ctx.policy,
        )
        return json.dumps(
            [{'path': m.path, 'line_number': m.line_number, 'line_text': m.line_text} for m in matches],
            ensure_ascii=False,
        )

    async def run_shell(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        command = args['command']
        cwd = args.get('cwd')
        result = await self._shell.exec(
            command,
            cwd=str(cwd) if cwd is not None else None,
            policy=ctx.policy,
        )
        return json.dumps(
            {
                'exit_code': result.exit_code,
                'stdout': result.stdout,
                'stderr': result.stderr,
                'timed_out': result.timed_out,
                'duration_ms': result.duration_ms,
            },
            ensure_ascii=False,
        )

    async def manage_background_task(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        action = str(args['action'])
        if action == 'spawn':
            command = args['command']
            cwd = args.get('cwd')
            proc = await self._shell.spawn_background(
                command,
                cwd=str(cwd) if cwd is not None else None,
                policy=ctx.policy,
            )
        elif action == 'poll':
            proc = await self._shell.poll_background(str(args['process_id']))
        elif action == 'kill':
            proc = await self._shell.kill_background(str(args['process_id']))
        else:
            raise ValueError(f'Unsupported background action: {action!r}')
        return json.dumps(
            {
                'process_id': proc.process_id,
                'command': proc.command,
                'pid': proc.pid,
                'status': proc.status,
                'exit_code': proc.exit_code,
                'stdout_tail': proc.stdout_tail,
                'stderr_tail': proc.stderr_tail,
            },
            ensure_ascii=False,
        )

    async def read_artifact(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        artifact_id = str(args['artifact_id'])
        offset = int(args.get('offset', 0))
        limit = int(args.get('limit', 24_000))
        sliced = await self._artifacts.read_text_range(
            artifact_id,
            offset=offset,
            limit=limit,
            owner_id=ctx.principal.user_id,
        )
        return json.dumps(
            {
                'artifact_id': sliced.artifact_id,
                'text': sliced.text,
                'offset': sliced.offset,
                'next_offset': sliced.next_offset,
                'total_bytes': sliced.total_bytes,
                'has_more': sliced.has_more,
            },
            ensure_ascii=False,
        )

    async def web_search(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        _check_network_allowed(ctx, self._config)
        query = str(args['query']).strip()
        if not query:
            raise ValueError('query must be non-empty')
        max_results = max(1, min(int(args.get('max_results', 5)), 20))
        if self._config.search_fn is not None:
            res = self._config.search_fn(query, max_results)
            items = await res if asyncio.iscoroutine(res) or hasattr(res, '__await__') else res
        else:
            items = await asyncio.to_thread(_default_ddgs_search, query, max_results)
        return json.dumps(list(items), ensure_ascii=False, default=str)

    async def web_fetch(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        _check_network_allowed(ctx, self._config)
        current_url = await validate_public_url(str(args['url']), dns_resolver=self._config.dns_resolver)
        client = self._get_client()
        response = await self._fetch_with_ssrf_redirects(client, current_url)
        raw = response.content[: self._config.max_fetch_bytes]
        content_type = response.headers.get('content-type', 'text/plain')
        text = _extract_readable_text(raw, content_type)
        return json.dumps(
            {
                'url': str(response.url),
                'status_code': response.status_code,
                'content_type': content_type,
                'text': text,
            },
            ensure_ascii=False,
        )

    async def _fetch_with_ssrf_redirects(self, client: httpx.AsyncClient, url: str) -> httpx.Response:
        current = url
        for _ in range(_MAX_REDIRECTS + 1):
            response = await client.get(current, follow_redirects=False)
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get('location')
                if not location:
                    return response
                next_url = urljoin(current, location)
                current = await validate_public_url(next_url, dns_resolver=self._config.dns_resolver)
                continue
            response.raise_for_status()
            return response
        raise SsrfBlockedError('Too many HTTP redirects')

    async def ask_user(self, args: Mapping[str, Any], ctx: ToolExecutionContext) -> str:
        question = str(args['question'])
        raw_options = args.get('options') or ()
        options = tuple(str(item) for item in raw_options)

        resumed = ctx.metadata.get('user_input_response')
        if resumed is None and isinstance(ctx.metadata.get('user_inputs'), Mapping):
            resumed = ctx.metadata['user_inputs'].get(ctx.call_id)
        if resumed is not None:
            return json.dumps({'question': question, 'response': resumed}, ensure_ascii=False, default=str)

        raise UserInputRequiredError(question, options=options, call_id=ctx.call_id)


def _tool_specs(h: _CoreToolHandlers) -> tuple[tuple[ToolDefinition, Any], ...]:
    return (
        (
            ToolDefinition(
                name='read_file',
                description='Read UTF-8 text from a workspace file.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'path': {'type': 'string'},
                        'offset': {'type': 'integer', 'minimum': 0},
                        'limit': {'type': 'integer', 'minimum': 1},
                    },
                    'required': ['path'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.read_file,
        ),
        (
            ToolDefinition(
                name='write_file',
                description='Create or overwrite a workspace file.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'path': {'type': 'string'}, 'content': {'type': 'string'}},
                    'required': ['path', 'content'],
                },
                read_only=False,
                idempotent=True,
            ),
            h.write_file,
        ),
        (
            ToolDefinition(
                name='edit_file',
                description='Surgically replace text in a workspace file and return a unified diff.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'path': {'type': 'string'},
                        'old_text': {'type': 'string'},
                        'new_text': {'type': 'string'},
                        'replace_all': {'type': 'boolean'},
                    },
                    'required': ['path', 'old_text', 'new_text'],
                },
                read_only=False,
                idempotent=False,
            ),
            h.edit_file,
        ),
        (
            ToolDefinition(
                name='glob_files',
                description='Find workspace files matching a glob pattern.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'pattern': {'type': 'string'}, 'path': {'type': 'string'}},
                    'required': ['pattern'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.glob_files,
        ),
        (
            ToolDefinition(
                name='grep_files',
                description='Search workspace files using a regex pattern.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'pattern': {'type': 'string'},
                        'path': {'type': 'string'},
                        'glob_filter': {'type': 'string'},
                        'max_matches': {'type': 'integer', 'minimum': 1},
                    },
                    'required': ['pattern'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.grep_files,
        ),
        (
            ToolDefinition(
                name='run_shell',
                description='Execute a bounded shell command in the workspace.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'command': {'type': 'string'}, 'cwd': {'type': 'string'}},
                    'required': ['command'],
                },
                read_only=False,
                idempotent=False,
            ),
            h.run_shell,
        ),
        (
            ToolDefinition(
                name='manage_background_task',
                description='Spawn, poll, or kill a tracked background shell task.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'action': {'type': 'string', 'enum': ['spawn', 'poll', 'kill']},
                        'command': {'type': 'string'},
                        'cwd': {'type': 'string'},
                        'process_id': {'type': 'string'},
                    },
                    'required': ['action'],
                },
                read_only=False,
                idempotent=False,
            ),
            h.manage_background_task,
        ),
        (
            ToolDefinition(
                name='read_artifact',
                description='Read a bounded UTF-8 excerpt from an owner-scoped artifact.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'artifact_id': {'type': 'string'},
                        'offset': {'type': 'integer', 'minimum': 0},
                        'limit': {'type': 'integer', 'minimum': 1},
                    },
                    'required': ['artifact_id'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.read_artifact,
        ),
        (
            ToolDefinition(
                name='web_search',
                description='Search the web using DuckDuckGo (ddgs).',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'query': {'type': 'string'},
                        'max_results': {'type': 'integer', 'minimum': 1, 'maximum': 20},
                    },
                    'required': ['query'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.web_search,
        ),
        (
            ToolDefinition(
                name='web_fetch',
                description='Fetch and extract readable text from a public HTTP(S) URL with SSRF protection.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'url': {'type': 'string'}},
                    'required': ['url'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.web_fetch,
        ),
        (
            ToolDefinition(
                name='ask_user',
                description='Pause execution and ask the user a clarifying question.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'question': {'type': 'string'},
                        'options': {'type': 'array', 'items': {'type': 'string'}},
                    },
                    'required': ['question'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.ask_user,
        ),
    )


class CoreToolsPlugin:
    """Consumer plugin registering built-in tools strictly through harness service seams."""

    name: str = 'core-tools'
    inject = (FILESYSTEM_SERVICE, SHELL_SERVICE, ARTIFACT_SERVICE, TOOL_SERVICE)
    optional = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register all core tools onto TOOL_SERVICE and clean up on disposal."""
        resolved = _resolve_config(config)
        fs = ctx.get(FILESYSTEM_SERVICE)
        shell = ctx.get(SHELL_SERVICE)
        artifacts = ctx.get(ARTIFACT_SERVICE)
        tools = ctx.get(TOOL_SERVICE)

        handlers = _CoreToolHandlers(fs=fs, shell=shell, artifacts=artifacts, config=resolved)
        ctx.scope.effect(handlers.close)
        for definition, handler in _tool_specs(handlers):
            disposer = tools.register(definition, handler)
            ctx.scope.effect(disposer)
