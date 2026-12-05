from __future__ import annotations

import asyncio
import difflib
import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from harness.plugins.core_tools.config import CoreToolsConfig
from harness.plugins.core_tools.ssrf import SsrfBlockedError, validate_public_url
from harness.seams.artifacts import ArtifactService
from harness.seams.execution import FilesystemService, ShellService
from harness.seams.tools import ToolExecutionContext

_MAX_REDIRECTS = 5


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
