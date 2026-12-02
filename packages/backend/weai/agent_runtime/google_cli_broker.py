"""Brokered execution of pinned Google Workspace CLI binaries inside the sandbox workspace.

Security invariants:
1. Only the 5 pinned binaries (`gdrive`, `gdocs`, `gsheets`, `gslides`, `gmail`) may run.
2. Only `readonly` and `mutate` namespaces with allowlisted subcommands are accepted.
3. Execution uses direct `execve` (`create_subprocess_exec`) — never a shell.
4. File path arguments are strictly contained inside workspace `inputs/`, `work/`, `outputs/`.
5. `GCLI_ACCESS_TOKEN` is injected solely into the child process env and scrubbed from output.
6. Ordinary sandbox tools (`POST /run`) stay network air-gapped and never see CLI binaries or tokens.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import signal
import subprocess
import sys
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Callable

from fastapi import HTTPException
from pydantic import BaseModel, Field

ALLOWED_CLI_SERVICES = frozenset({'gdrive', 'gdocs', 'gsheets', 'gslides', 'gmail'})
ALLOWED_NAMESPACES = frozenset({'readonly', 'mutate'})
MAX_CLI_ARGS = 64
MAX_ARG_CHARS = 32_768
DEFAULT_CLI_TIMEOUT = 45
MAX_CLI_TIMEOUT = 180

# Allowlisted subcommands per (cli, namespace). Unknown commands fail closed.
# Streaming/background daemons (e.g. `gdrive readonly watch`) and auth commands are excluded.
ALLOWED_SUBCOMMANDS: dict[str, dict[str, frozenset[str]]] = {
    'gdrive': {
        'readonly': frozenset({
            'ls', 'count', 'search', 'info', 'url', 'download', 'export',
            'permissions', 'audit-permissions', 'capabilities', 'recent',
            'starred', 'quota', 'revisions', 'shared-drives', 'tree',
            'list-comments',
        }),
        'mutate': frozenset({
            'upload', 'update', 'mkdir', 'create-shortcut', 'cp', 'mv',
            'rename', 'trash', 'untrash', 'empty-trash', 'share',
            'remove-permission', 'add-comment', 'reply-comment',
            'resolve-comment', 'batch',
        }),
    },
    'gdocs': {
        'readonly': frozenset({
            'read', 'info', 'parse-md', 'pull', 'list-comments',
            'list-revisions', 'diff-revisions', 'pull-revision', 'export',
            'get-url', 'permissions', 'word-count', 'toc', 'list-tabs',
            'read-tab', 'footnotes', 'style', 'list-images', 'download-image',
            'extract-tables', 'extract-links', 'structure', 'dump-body',
        }),
        'mutate': frozenset({
            'create', 'copy', 'append', 'insert', 'replace', 'heading',
            'delete', 'delete-doc', 'format-text', 'format-paragraph',
            'format-named-styles', 'bullets', 'insert-table',
            'insert-page-break', 'insert-image', 'insert-image-from-file',
            'insert-chip', 'set-alt-text', 'import-md', 'sync',
            'create-from-template', 'add-comment', 'reply-comment',
            'resolve-comment', 'delete-comment', 'share', 'create-tab',
            'delete-tab', 'rename-tab', 'duplicate-tab', 'move-tab', 'batch',
            'sed', 'clear', 'write', 'update-table', 'merge-cells',
            'unmerge-cells', 'add-column', 'delete-column', 'add-row',
            'delete-row', 'style-table', 'style-table-columns',
            'auto-fit-tables', 'replace-image', 'replace-image-from-file',
            'replace-image-safe', 'pageless', 'rename',
        }),
    },
    'gsheets': {
        'readonly': frozenset({
            'read', 'read-all', 'read-links', 'info', 'list',
            'list-revisions', 'list-sheets', 'list-named-ranges',
            'list-filter-views', 'list-comments', 'get-settings',
            'inspect-cell', 'export', 'export-chart',
        }),
        'mutate': frozenset({
            'write', 'append', 'clear', 'create', 'delete', 'rename',
            'copy-spreadsheet', 'add-sheet', 'delete-sheet', 'rename-sheet',
            'copy-sheet', 'format', 'set-col-width', 'autosize', 'merge',
            'unmerge', 'sort', 'freeze', 'borders', 'conditional-format',
            'insert-rows', 'delete-rows', 'insert-cols', 'delete-cols',
            'copy-paste', 'auto-fill', 'smart-fill', 'formula-fill',
            'find-replace', 'notes', 'add-named-range', 'import-csv',
            'data-validation', 'protect', 'change-settings', 'add-chart',
            'add-filter-view', 'delete-filter-view', 'pivot', 'share',
            'create-from-template', 'add-table', 'update-table',
            'delete-table', 'batch', 'raw-batch', 'add-comment',
            'reply-comment', 'resolve-comment',
        }),
    },
    'gslides': {
        'readonly': frozenset({
            'read', 'read-all', 'info', 'list-slides', 'get-notes', 'export',
            'export-thumbnail', 'list-elements', 'get-page', 'extract-images',
        }),
        'mutate': frozenset({
            'create', 'copy', 'add-slide', 'duplicate', 'delete-slide',
            'reorder-slide', 'add-textbox', 'add-text', 'update-text',
            'delete-element', 'add-image', 'insert-image-from-file',
            'add-table', 'set-table-cell', 'set-background', 'set-notes',
            'move-element', 'resize-element', 'update-shape', 'share',
            'batch',
        }),
    },
    'gmail': {
        'readonly': frozenset({
            'search', 'read', 'get', 'threads', 'get-thread', 'drafts',
            'get-draft', 'labels', 'get-label', 'list-reactions',
            'get-vacation', 'forwarding-addresses', 'get-autoforward',
            'sendas', 'history', 'download-attachment',
        }),
        'mutate': frozenset({
            'send', 'send-with-attachment', 'reply', 'forward', 'react',
            'create-reaction', 'delete-reaction', 'unreact', 'create-draft',
            'update-draft', 'send-draft', 'delete-draft', 'create-label',
            'update-label', 'add-label', 'remove-label', 'delete-label',
            'mark-read', 'mark-unread', 'archive', 'trash', 'thread-modify',
            'batch-modify',
        }),
    },
}

# Flags that accept a local filesystem path (must stay inside inputs/, work/, or outputs/).
PATH_READ_FLAGS = frozenset({'-f', '--file', '--body-file', '--alt-description-file'})
PATH_WRITE_FLAGS = frozenset({'-o', '--out', '--output'})

# Commands with positional local file paths: (cli, namespace, command) -> {pos_index: ('read' | 'write')}
POSITIONAL_PATH_ARGS: dict[tuple[str, str, str], dict[int, str]] = {
    ('gdrive', 'mutate', 'upload'): {0: 'read'},
    ('gdrive', 'mutate', 'update'): {1: 'read'},
    ('gdrive', 'readonly', 'export'): {1: 'write'},
    ('gdocs', 'mutate', 'import-md'): {0: 'read'},
    ('gdocs', 'mutate', 'sync'): {1: 'read'},
    ('gdocs', 'mutate', 'insert-image-from-file'): {1: 'read'},
    ('gdocs', 'mutate', 'replace-image-from-file'): {1: 'read'},
    ('gdocs', 'mutate', 'replace-image-safe'): {1: 'read'},
    ('gsheets', 'mutate', 'import-csv'): {1: 'read'},
    ('gsheets', 'readonly', 'export'): {1: 'write'},
    ('gslides', 'readonly', 'export'): {1: 'write'},
    ('gslides', 'readonly', 'export-thumbnail'): {1: 'write'},
    ('gslides', 'mutate', 'batch'): {1: 'read'},
    ('gmail', 'readonly', 'download-attachment'): {2: 'write'},
}

_SUBCOMMAND_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')
_WINDOWS_DRIVE_RE = re.compile(r'^[A-Za-z]:')


class GoogleCliRunRequest(BaseModel):
    workspace_id: str
    service: str
    namespace: str
    command: str
    args: list[str] = Field(default_factory=list)
    timeout_seconds: int = Field(default=DEFAULT_CLI_TIMEOUT, ge=1, le=MAX_CLI_TIMEOUT)
    unattended: bool = False
    inputs: dict[str, str] = Field(default_factory=dict)
    input_revisions: dict[str, int | str] = Field(default_factory=dict)


def _validate_workspace_path(root: Path, raw_path: str, *, mode: str) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip() or '\x00' in raw_path:
        raise HTTPException(400, 'Invalid workspace file path')
    if raw_path == '-':
        raise HTTPException(400, 'Standard input/output path "-" is not allowed; use a file under work/ or outputs/')
    cleaned = raw_path.strip()
    if '\\' in cleaned or _WINDOWS_DRIVE_RE.match(cleaned) or cleaned.startswith('/'):
        raise HTTPException(400, f'File path must be relative under inputs/, work/, or outputs/: {raw_path}')
    rel = PurePosixPath(cleaned)
    allowed_roots = ('inputs', 'work', 'outputs') if mode == 'read' else ('work', 'outputs')
    if not rel.parts or rel.is_absolute() or '..' in rel.parts or rel.parts[0] not in allowed_roots:
        raise HTTPException(
            400,
            f'File path must stay inside {"/ or ".join(allowed_roots)}/: {raw_path}',
        )
    # Check symlink containment against the live workspace root.
    resolved_root = root.resolve()
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise HTTPException(400, 'Symlinks are not allowed in workspace paths')
    if current.exists() and not current.resolve().is_relative_to(resolved_root):
        raise HTTPException(400, 'Workspace path escapes workspace root')
    if current.parent.exists() and not current.parent.resolve().is_relative_to(resolved_root):
        raise HTTPException(400, 'Workspace path escapes workspace root')
    return rel.as_posix()


def validate_cli_invocation(
    root: Path,
    service: str,
    namespace: str,
    command: str,
    args: list[str],
) -> list[str]:
    """Validate service, namespace, subcommand, flags, and workspace path containment."""
    if service not in ALLOWED_CLI_SERVICES:
        raise HTTPException(400, f'Unsupported Google Workspace CLI: {service}')
    if namespace not in ALLOWED_NAMESPACES:
        raise HTTPException(400, f'Unsupported CLI namespace: {namespace}')
    if not isinstance(command, str) or not _SUBCOMMAND_RE.fullmatch(command):
        raise HTTPException(400, f'Invalid CLI subcommand: {command}')
    if command not in ALLOWED_SUBCOMMANDS[service][namespace]:
        raise HTTPException(403, f'Subcommand "{namespace} {command}" is not allowed for {service}')
    if not isinstance(args, list) or len(args) > MAX_CLI_ARGS:
        raise HTTPException(400, f'CLI accepts at most {MAX_CLI_ARGS} arguments')

    sanitized: list[str] = []
    positional_rules = POSITIONAL_PATH_ARGS.get((service, namespace, command), {})
    positional_idx = 0
    expect_path_mode: str | None = None
    after_double_dash = False

    for raw in args:
        if not isinstance(raw, str) or '\x00' in raw or len(raw) > MAX_ARG_CHARS:
            raise HTTPException(400, 'Invalid CLI argument')
        if expect_path_mode is not None:
            sanitized.append(_validate_workspace_path(root, raw, mode=expect_path_mode))
            expect_path_mode = None
            continue

        if not after_double_dash and raw == '--':
            after_double_dash = True
            sanitized.append(raw)
            continue

        if not after_double_dash and raw.startswith('-'):
            if '=' in raw:
                flag, value = raw.split('=', 1)
                if flag in PATH_READ_FLAGS:
                    validated = _validate_workspace_path(root, value, mode='read')
                    sanitized.append(f'{flag}={validated}')
                    continue
                if flag in PATH_WRITE_FLAGS:
                    validated = _validate_workspace_path(root, value, mode='write')
                    sanitized.append(f'{flag}={validated}')
                    continue
            else:
                if raw in PATH_READ_FLAGS:
                    expect_path_mode = 'read'
                    sanitized.append(raw)
                    continue
                if raw in PATH_WRITE_FLAGS:
                    expect_path_mode = 'write'
                    sanitized.append(raw)
                    continue
            sanitized.append(raw)
            continue

        # Positional argument
        if positional_idx in positional_rules:
            sanitized.append(_validate_workspace_path(root, raw, mode=positional_rules[positional_idx]))
        else:
            sanitized.append(raw)
        positional_idx += 1

    if expect_path_mode is not None:
        raise HTTPException(400, 'Missing file path value for CLI path flag')

    return sanitized


def resolve_cli_binary(service: str) -> Path:
    if service not in ALLOWED_CLI_SERVICES:
        raise HTTPException(400, f'Unsupported Google Workspace CLI: {service}')
    configured_dir = os.getenv('AGENT_RUNTIME_GOOGLE_CLI_DIR')
    candidates: list[Path] = []
    if configured_dir:
        candidates.append(Path(configured_dir))
    else:
        candidates.append(Path('/opt/google-workspace-cli/bin'))
        candidates.append(Path(__file__).resolve().parents[2] / 'data' / 'google-workspace-cli' / 'bin')

    filename = f'{service}.exe' if os.name == 'nt' else service
    for base in candidates:
        candidate = base / filename
        if candidate.is_file():
            return candidate
    raise HTTPException(
        503,
        f'Google Workspace CLI "{service}" is not installed. Run scripts/install_google_workspace_clis.py.',
    )


def redact_secrets(text: str, access_token: str) -> str:
    if not text:
        return text
    cleaned = text
    if access_token:
        cleaned = cleaned.replace(access_token, '[REDACTED_TOKEN]')
    cleaned = re.sub(r'(?i)(GCLI_ACCESS_TOKEN\s*=\s*)(\S+)', r'\1[REDACTED_TOKEN]', cleaned)
    cleaned = re.sub(r'(?i)(Authorization\s*:\s*Bearer\s+)(\S+)', r'\1[REDACTED_TOKEN]', cleaned)
    return cleaned


async def run_google_cli_in_workspace(
    root: Path,
    request: GoogleCliRunRequest,
    access_token: str,
    *,
    uid: int | None,
    child_setup: Callable[[int | None, None, int], None],
    read_excerpt: Callable,
    decode_output: Callable[[bytes | str], str],
    max_output_bytes: int,
    max_output_files: int,
    load_metadata: Callable[[Path], dict],
    save_metadata: Callable[[Path, dict], None],
) -> dict:
    """Execute a pinned Google Workspace CLI binary directly inside `root` without shell."""
    if not access_token or not isinstance(access_token, str):
        raise HTTPException(401, 'Missing Google Workspace access token')

    binary = resolve_cli_binary(request.service)
    sanitized_args = validate_cli_invocation(
        root, request.service, request.namespace, request.command, request.args
    )
    argv = [str(binary), request.namespace, request.command, *sanitized_args]

    work_tmp = root / 'work'
    work_tmp.mkdir(parents=True, exist_ok=True)
    environment: dict[str, str] = {
        'HOME': str(root),
        'TMPDIR': str(work_tmp),
        'TEMP': str(work_tmp),
        'TMP': str(work_tmp),
        'TZ': 'UTC',
        'GCLI_ACCESS_TOKEN': access_token,
    }
    if request.unattended:
        environment['AGY_UNATTENDED'] = '1'
    if os.name == 'nt':
        environment['SYSTEMROOT'] = os.getenv('SYSTEMROOT', '')
        environment['USERPROFILE'] = str(root)
        try:
            completed = await asyncio.to_thread(
                subprocess.run,
                argv,
                cwd=root,
                env=environment,
                capture_output=True,
                timeout=request.timeout_seconds + 2,
                check=False,
                encoding='utf-8',
                errors='replace',
            )
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(408, 'Google Workspace CLI execution timed out') from exc
        return_code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
        stdout_cut, stderr_cut = len(stdout) > 20_000, len(stderr) > 20_000
    else:
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=root,
            env=environment,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Keep UID isolation and RLIMITs, omit the AF_UNIX-only seccomp filter
            # solely for this pinned binary so it can reach *.googleapis.com.
            preexec_fn=partial(child_setup, uid, None, request.timeout_seconds),
            start_new_session=True,
        )
        readers = asyncio.gather(read_excerpt(process.stdout), read_excerpt(process.stderr))
        try:
            async with asyncio.timeout(request.timeout_seconds + 2):
                (stdout, stdout_cut), (stderr, stderr_cut) = await asyncio.shield(readers)
                await process.wait()
        except asyncio.TimeoutError as exc:
            raise HTTPException(408, 'Google Workspace CLI execution timed out') from exc
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            await readers
        return_code = process.returncode

    outputs: list[str] = []
    if (root / 'outputs').is_symlink():
        raise HTTPException(409, 'Invalid output directory')
    for item in (root / 'outputs').rglob('*'):
        if item.is_symlink():
            item.unlink()
            continue
        if item.is_file() and item.stat().st_size <= max_output_bytes:
            outputs.append(item.relative_to(root).as_posix())
            if len(outputs) >= max_output_files:
                break

    input_paths = sorted(request.input_revisions)
    metadata = load_metadata(root)
    output_metadata = {p: meta for p, meta in metadata.get('outputs', {}).items() if p in outputs}
    for output_path in outputs:
        target = root.joinpath(*PurePosixPath(output_path).parts)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        previous = output_metadata.get(output_path, {})
        if previous.get('sha256') != digest:
            if return_code:
                output_metadata.pop(output_path, None)
                continue
            output_metadata[output_path] = {
                'sha256': digest,
                'input_paths': input_paths,
                'input_revisions': request.input_revisions,
            }
    metadata['outputs'] = output_metadata
    save_metadata(root, metadata)

    return {
        'exit_code': return_code,
        'stdout': redact_secrets(decode_output(stdout), access_token),
        'stderr': redact_secrets(decode_output(stderr), access_token),
        'stdout_truncated': stdout_cut,
        'stderr_truncated': stderr_cut,
        'outputs': sorted(outputs),
        'input_paths': input_paths,
    }
