"""Tier 2 local Python plugin proposal, approval gate, importlib loading, and ForkScope rollback."""

from __future__ import annotations

import difflib
import hashlib
import importlib.util
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.kernel.scope import ForkScope
from harness.plugins.creator_mode.ast_safety import analyze_python_plugin_source
from harness.plugins.creator_mode.declarative import atomic_write_text, resolve_confined_subdir
from harness.plugins.creator_mode.schemas import (
    _NAME_RE,
    CreatorModeError,
    LoadPythonPluginSchema,
    ProposePythonPluginSchema,
    PythonPluginProposal,
    UnsafePluginError,
)
from harness.seams.approval import APPROVAL_SERVICE, ApprovalRequest, ApprovalResolution

if TYPE_CHECKING:
    from harness.kernel.context import Context


def extract_plugin_object(module: Any) -> Any:
    """Resolve a plugin instance from a dynamically imported candidate module."""
    if hasattr(module, 'create_plugin') and callable(module.create_plugin):
        return module.create_plugin()
    if hasattr(module, 'plugin'):
        return module.plugin
    if hasattr(module, 'Plugin') and isinstance(module.Plugin, type):
        return module.Plugin()
    for attr_name in dir(module):
        if attr_name.startswith('_'):
            continue
        candidate = getattr(module, attr_name)
        if isinstance(candidate, type) and hasattr(candidate, 'apply') and candidate.__module__ == module.__name__:
            return candidate()
    raise CreatorModeError(f'Module {module.__name__!r} does not define a Plugin class, plugin, or create_plugin()')


async def require_code_plugin_approval(
    ctx: Context,
    *,
    name: str,
    plugin_file: Path,
    sha256: str,
    owner_id: str,
    run_id: str,
    session_id: str,
    approval_resolution: ApprovalResolution | None,
) -> None:
    """Enforce fail-closed approval verification before loading Tier 2 Python code."""
    if approval_resolution is not None:
        if approval_resolution.approved and approval_resolution.approver_id:
            return
        raise PermissionError(f'Code plugin {name!r} rejected: {approval_resolution.reason}')

    approval_service = ctx.try_get(APPROVAL_SERVICE)
    if approval_service is None:
        raise PermissionError('Tier 2 load_python_plugin requires APPROVAL_SERVICE confirmation (fail-closed)')

    req = ApprovalRequest(
        request_id=f'code-plugin:{name}:{sha256[:19]}',
        run_id=run_id,
        session_id=session_id,
        owner_id=owner_id,
        action='load_python_plugin',
        resource_id=str(plugin_file),
        tool_name='load_python_plugin',
        arguments={'name': name, 'path': str(plugin_file), 'sha256': sha256},
        reason=f'Load Tier 2 Python plugin {name!r} ({sha256[:19]})',
    )
    res = await approval_service.request_approval(req)
    if not res.approved or not res.approver_id:
        raise PermissionError(f'Approval denied for Python plugin {name!r}: {res.reason}')


async def propose_python_plugin(
    *,
    allow_code_plugins: bool,
    plugins_root: Path,
    proposals: dict[str, PythonPluginProposal],
    raw_proposal: Mapping[str, Any] | ProposePythonPluginSchema,
) -> PythonPluginProposal:
    """Tier 2 (local only): run AST/import safety check, write candidate, and return unified diff."""
    if not allow_code_plugins:
        raise PermissionError('Tier 2 Python code plugins are hard-blocked (allow_code_plugins=False)')

    schema = (
        raw_proposal
        if isinstance(raw_proposal, ProposePythonPluginSchema)
        else ProposePythonPluginSchema.model_validate(dict(raw_proposal))
    )
    safety = analyze_python_plugin_source(schema.code)
    if not safety.safe:
        raise UnsafePluginError('; '.join(safety.violations))

    plugin_dir = resolve_confined_subdir(plugins_root, schema.name, pattern=_NAME_RE)
    plugin_file = plugin_dir / 'plugin.py'
    old_lines = plugin_file.read_text(encoding='utf-8').splitlines(keepends=True) if plugin_file.exists() else []
    new_lines = schema.code.splitlines(keepends=True)
    diff = ''.join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f'a/{schema.name}/plugin.py',
            tofile=f'b/{schema.name}/plugin.py',
        )
    )

    atomic_write_text(plugin_file, schema.code)
    init_file = plugin_dir / '__init__.py'
    if not init_file.exists():
        atomic_write_text(init_file, 'from .plugin import *\n')

    digest = hashlib.sha256(schema.code.encode('utf-8')).hexdigest()
    proposal = PythonPluginProposal(
        proposal_id=f'prop-{uuid.uuid4().hex[:12]}',
        name=schema.name,
        path=plugin_file,
        sha256=f'sha256:{digest}',
        diff=diff,
        safety=safety,
    )
    proposals[schema.name] = proposal
    return proposal


async def load_python_plugin(
    *,
    ctx: Context,
    dest: Context,
    allow_code_plugins: bool,
    plugins_root: Path,
    mounted_forks: dict[tuple[int, str], tuple[ForkScope, Any]],
    raw_load: Mapping[str, Any] | LoadPythonPluginSchema,
    owner_id: str = 'local-user',
    run_id: str = 'creator-run',
    session_id: str = 'creator-session',
    approval_resolution: ApprovalResolution | None = None,
) -> dict[str, Any]:
    """Tier 2 (local only): verify safety + approval, import, and mount in isolated ForkScope with rollback."""
    if not allow_code_plugins:
        raise PermissionError('Tier 2 Python code plugins are hard-blocked (allow_code_plugins=False)')

    schema = (
        raw_load
        if isinstance(raw_load, LoadPythonPluginSchema)
        else LoadPythonPluginSchema.model_validate(dict(raw_load))
    )
    plugin_dir = resolve_confined_subdir(plugins_root, schema.name, pattern=_NAME_RE)
    plugin_file = plugin_dir / 'plugin.py'
    if not plugin_file.is_file():
        raise FileNotFoundError(f'Candidate plugin file not found: {plugin_file}')

    source = plugin_file.read_text(encoding='utf-8')
    safety = analyze_python_plugin_source(source)
    if not safety.safe:
        raise UnsafePluginError('; '.join(safety.violations))

    sha256 = f'sha256:{hashlib.sha256(source.encode("utf-8")).hexdigest()}'
    await require_code_plugin_approval(
        ctx,
        name=schema.name,
        plugin_file=plugin_file,
        sha256=sha256,
        owner_id=owner_id,
        run_id=run_id,
        session_id=session_id,
        approval_resolution=approval_resolution,
    )

    entry_id = schema.entry_id or f'code:{schema.name}'
    key = (id(dest), entry_id)
    previous = mounted_forks.get(key)

    module_name = f'_harness_creator_plugin_{schema.name.replace("-", "_")}_{sha256[7:15]}'
    spec = importlib.util.spec_from_file_location(module_name, plugin_file)
    if spec is None or spec.loader is None:
        raise CreatorModeError(f'Could not create import spec for {plugin_file}')

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
        plugin_obj = extract_plugin_object(module)
        if previous is not None and not previous[0].disposed:
            await previous[0].dispose()
        fork = await dest.plugin(plugin_obj, dict(schema.config), entry_id=entry_id)
        mounted_forks[key] = (fork, dict(schema.config))
    except Exception:
        sys.modules.pop(module_name, None)
        if previous is not None and previous[0].disposed:
            # Roll back to previous plugin mount if reload failed mid-flight.
            restored = await dest.plugin(previous[0].plugin, previous[1], entry_id=entry_id)
            mounted_forks[key] = (restored, previous[1])
        raise

    return {
        'entry_id': entry_id,
        'name': schema.name,
        'sha256': sha256,
        'fork_name': fork.name,
        'active': fork.active,
    }
