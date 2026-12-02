#!/usr/bin/env python3
"""Download and SHA-256 verify the 5 pinned Google Workspace CLI binaries."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import stat
import sys
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DEFAULT_MANIFEST = (
    Path(__file__).resolve().parents[1]
    / 'packages'
    / 'backend'
    / 'weai'
    / 'integrations'
    / 'google_workspace'
    / 'cli_manifest.json'
)


def detect_platform() -> str:
    sys_name = platform.system().lower()
    os_key = {'linux': 'linux', 'windows': 'windows', 'darwin': 'darwin'}.get(sys_name)
    if not os_key:
        raise RuntimeError(f'Unsupported OS: {platform.system()}')
    machine = platform.machine().lower()
    arch_key = {
        'x86_64': 'x86_64',
        'amd64': 'x86_64',
        'arm64': 'arm64',
        'aarch64': 'arm64',
    }.get(machine)
    if not arch_key:
        raise RuntimeError(f'Unsupported architecture: {platform.machine()}')
    return f'{os_key}_{arch_key}'


def binary_filename(tool: str, plat: str) -> str:
    return f'{tool}.exe' if plat.startswith('windows_') else tool


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while chunk := handle.read(131_072):
            digest.update(chunk)
    return digest.hexdigest()


def _install_one(tool: str, spec: dict, dest: Path, plat: str, verify_only: bool) -> str:
    platforms = spec.get('platforms') or {}
    if plat not in platforms:
        raise RuntimeError(f'No manifest entry for {tool} on {plat}')
    entry = platforms[plat]
    expected_sha = entry['sha256'].lower()
    url = entry['url']
    target = dest / binary_filename(tool, plat)

    if target.is_file():
        actual = sha256_file(target)
        if actual == expected_sha:
            if not plat.startswith('windows_'):
                target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            return f'ok (cached): {target.name} ({expected_sha[:12]})'
        if verify_only:
            raise RuntimeError(f'Checksum mismatch for {target}: expected {expected_sha}, got {actual}')

    if verify_only:
        raise RuntimeError(f'Missing binary: {target}')

    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest, prefix=f'.{tool}.', delete=False) as tmp_handle:
        tmp_path = Path(tmp_handle.name)
        digest = hashlib.sha256()
        try:
            with urllib.request.urlopen(url, timeout=120) as response:
                while chunk := response.read(131_072):
                    tmp_handle.write(chunk)
                    digest.update(chunk)
        except Exception:
            tmp_handle.close()
            tmp_path.unlink(missing_ok=True)
            raise

    actual_sha = digest.hexdigest()
    if actual_sha != expected_sha:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f'Checksum mismatch downloading {tool}: expected {expected_sha}, got {actual_sha}')

    if not plat.startswith('windows_'):
        os.chmod(tmp_path, 0o755)
    tmp_path.replace(target)
    return f'installed: {target.name} ({actual_sha[:12]})'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Install pinned Google Workspace CLI binaries with SHA-256 verification.')
    parser.add_argument('--manifest', type=Path, default=DEFAULT_MANIFEST, help='Path to cli_manifest.json')
    parser.add_argument('--dest', type=Path, required=True, help='Destination directory for CLI binaries')
    parser.add_argument('--platform', default=None, help='Override target platform (e.g. linux_x86_64)')
    parser.add_argument('--tools', nargs='*', default=None, help='Subset of CLIs to install')
    parser.add_argument('--verify-only', action='store_true', help='Verify existing binaries without downloading')
    args = parser.parse_args(argv)

    manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
    plat = args.platform or detect_platform()
    clis = manifest.get('clis') or {}
    selected = args.tools or list(clis.keys())

    unknown = [name for name in selected if name not in clis]
    if unknown:
        print(f'Unknown CLI tool(s): {", ".join(unknown)}', file=sys.stderr)
        return 2

    with ThreadPoolExecutor(max_workers=min(5, len(selected))) as pool:
        futures = [
            (name, pool.submit(_install_one, name, clis[name], args.dest, plat, args.verify_only))
            for name in selected
        ]
        failed = False
        for name, future in futures:
            try:
                print(future.result())
            except Exception as exc:
                print(f'ERROR [{name}]: {exc}', file=sys.stderr)
                failed = True
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
