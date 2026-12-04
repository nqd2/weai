"""Subprocess execution, resource limits, and output capture for the sandbox server."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

from .config import MAX_OUTPUT_BYTES, MAX_OUTPUT_FILES, RunRequest, _max_open_files
from .workspace import _metadata, _save_metadata, _skill_script, _sync_workspace_inputs


def _limits(timeout_seconds: int) -> None:
    if os.name != 'posix':
        return
    import resource

    nofile = _max_open_files()
    resource.setrlimit(resource.RLIMIT_CPU, (timeout_seconds, timeout_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
    resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))


def _child_setup(uid: int | None, install_filter, timeout_seconds: int) -> None:
    _limits(timeout_seconds)
    if uid is not None:
        os.setgroups([])
        os.setgid(uid)
        os.setuid(uid)
    if install_filter is not None:
        install_filter()


async def _read_excerpt(stream):
    head, tail = bytearray(), bytearray()
    size = 0
    while block := await stream.read(32_768):
        split = min(len(block), 10_000 - len(head))
        head.extend(block[:split])
        tail.extend(block[split:])
        del tail[:max(0, len(tail) - 10_000)]
        size += len(block)
    if size <= 20_000:
        return bytes(head + tail), False
    marker = b'\n... output truncated ...\n'
    return bytes(head + marker + tail[len(marker):]), True


def _decode_output(output: bytes | str) -> str:
    if isinstance(output, str):
        return output[:20_000]
    return output[:20_000].decode('utf-8', errors='replace')


def _subprocess_environment(root: Path, skill: str | None) -> dict[str, str]:
    environment = {'PATH': os.getenv('PATH', ''), 'HOME': str(root), 'TMPDIR': str(root),
                   'TEMP': str(root), 'TMP': str(root),
                   'NODE_PATH': os.getenv('NODE_PATH', ''),
                   'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUNBUFFERED': '1',
                   'PYTHONIOENCODING': 'utf-8'}
    if skill in {'docx', 'pptx', 'xlsx'}:
        environment['PYTHONPATH'] = str(Path(__file__).resolve().parents[1] / 'skills' / '_office_common')
    if os.name == 'nt':
        environment['SYSTEMROOT'] = os.getenv('SYSTEMROOT', '')
    return environment


async def _run_workspace(root: Path, request: RunRequest) -> dict:
    if request.skill:
        script = _skill_script(request.skill, request.script)
        if len(request.args) > 30 or any(len(arg) > 4096 or '\x00' in arg for arg in request.args):
            raise HTTPException(400, 'Invalid script arguments')
        command = [sys.executable, '-B', str(script), *request.args]
    else:
        if request.language not in {'shell', 'python', 'javascript', 'node'} or not request.code or len(request.code) > 100_000:
            raise HTTPException(400, 'Expected shell, Python or JavaScript code up to 100 KB')
        if request.language == 'shell':
            if sys.platform != 'linux':
                raise HTTPException(503, 'The workspace terminal requires the Linux sandbox service')
            command = ['/bin/sh', str(root / 'agent.sh')]
        elif request.language == 'python':
            command = [sys.executable, '-B', str(root / 'agent.py')]
        else:
            node = shutil.which('node')
            if not node:
                raise HTTPException(503, 'Node is unavailable in sandbox')
            command = [node, str(root / 'agent.js')]
    _, _, uid = _sync_workspace_inputs(
        root,
        request.input_revisions,
        request.inputs,
        allow_missing=False,
    )
    if not request.skill:
        source = Path(command[-1])
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=root, delete=False) as script_file:
            script_file.write(request.code)
        staged = Path(script_file.name)
        staged.chmod(0o400)
        if uid is not None:
            os.chown(staged, 0, uid)
            staged.chmod(0o440)
        if os.name == 'nt' and source.exists() and not source.is_symlink():
            source.chmod(0o600)
        staged.replace(source)
    environment = _subprocess_environment(root, request.skill)
    if os.name == 'nt':
        try:
            completed = await asyncio.to_thread(
                subprocess.run, command, cwd=root, env=environment, capture_output=True,
                timeout=request.timeout_seconds + 2, check=False, encoding='utf-8', errors='replace')
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(408, 'Execution timed out') from exc
        return_code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
        stdout_cut, stderr_cut = len(stdout) > 20_000, len(stderr) > 20_000
    else:
        from ..sandbox_process import child_filter

        install_filter = child_filter() if sys.platform == 'linux' else None
        process = await asyncio.create_subprocess_exec(
            *command, cwd=root, env=environment, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, preexec_fn=partial(_child_setup, uid, install_filter, request.timeout_seconds),
            start_new_session=True,
        )
        readers = asyncio.gather(_read_excerpt(process.stdout), _read_excerpt(process.stderr))
        try:
            async with asyncio.timeout(request.timeout_seconds + 2):
                (stdout, stdout_cut), (stderr, stderr_cut) = await asyncio.shield(readers)
                await process.wait()
        except asyncio.TimeoutError as exc:
            raise HTTPException(408, 'Execution timed out') from exc
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            await readers
        return_code = process.returncode
    outputs = []
    if (root / 'outputs').is_symlink():
        raise HTTPException(409, 'Invalid output directory')
    for item in (root / 'outputs').rglob('*'):
        if item.is_symlink():
            item.unlink()
            continue
        if item.is_file() and item.stat().st_size <= MAX_OUTPUT_BYTES:
            outputs.append(item.relative_to(root).as_posix())
            if len(outputs) >= MAX_OUTPUT_FILES:
                break
    input_paths = sorted(request.input_revisions)
    metadata = _metadata(root)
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
    _save_metadata(root, metadata)
    return {'exit_code': return_code, 'stdout': _decode_output(stdout),
            'stderr': _decode_output(stderr), 'stdout_truncated': stdout_cut, 'stderr_truncated': stderr_cut,
            'outputs': sorted(outputs),
            'input_paths': input_paths}
