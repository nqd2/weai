"""Phase B boundary hardening regression tests for standalone packages/harness."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from harness.config.registry import ConfigRegistry
from harness.config.schema import PluginEntry
from harness.kernel.context import Context
from harness.plugins.a2ui.catalog import BASIC_CATALOG_ID, A2UIConfig
from harness.plugins.a2ui.compiler import compile_and_validate_a2ui
from harness.plugins.a2ui.validators import A2UIValidationError
from harness.seams.model import MODEL_SERVICE
from harness.server.config_builder import is_model_provider_entry

_HARNESS_SRC_ROOT = Path(__file__).resolve().parents[1] / 'harness'


def test_zero_weai_imports_and_domain_leaks_in_harness_package() -> None:
    """Ensure packages/harness/harness/** has zero weai imports or WEAI domain leaks."""
    for py_file in sorted(_HARNESS_SRC_ROOT.rglob('*.py')):
        rel = py_file.relative_to(_HARNESS_SRC_ROOT).as_posix()
        source = py_file.read_text(encoding='utf-8')
        tree = ast.parse(source, filename=rel)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith('weai'), f'Forbidden import {alias.name!r} in {rel}'
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith('weai'), f'Forbidden import from {node.module!r} in {rel}'

        assert 'WEAI_' not in source, f'Unexpected WEAI_* symbol/constant in {rel}'
        assert 'weai.provider_gateway' not in source, f'Hardcoded weai.provider_gateway in {rel}'
        assert 'Revision Service boundary' not in source, f'WeAI Revision Service text in {rel}'

        if rel != 'plugins/creator_mode/ast_safety.py':
            assert "'weai'" not in source and '"weai"' not in source, f'Unexpected weai literal in {rel}'


def test_zero_sqlite_private_seam_bypasses_in_server_and_cli() -> None:
    """Ensure server and cli use StorageService seam methods rather than _ensure_conn/_fetchall."""
    for folder in ('server', 'cli'):
        for py_file in sorted((_HARNESS_SRC_ROOT / folder).rglob('*.py')):
            rel = py_file.relative_to(_HARNESS_SRC_ROOT).as_posix()
            source = py_file.read_text(encoding='utf-8')
            assert '_ensure_conn' not in source, f'Storage seam bypass _ensure_conn in {rel}'
            assert '_fetchall' not in source, f'Storage seam bypass _fetchall in {rel}'


def test_is_model_provider_entry_uses_role_or_capability_without_weai_string() -> None:
    """Verify model plugin detection works by entry_id, prefix, config capability, or provides."""
    assert is_model_provider_entry(PluginEntry(entry_id='model', plugin='custom.llm')) is True
    assert is_model_provider_entry(PluginEntry(entry_id='provider_gateway', plugin='custom.gateway')) is True
    assert is_model_provider_entry(PluginEntry(entry_id='llm', plugin='harness.model_openai')) is True
    assert (
        is_model_provider_entry(
            PluginEntry(entry_id='custom', plugin='external.gateway', config={'capability': 'model'})
        )
        is True
    )
    assert is_model_provider_entry(PluginEntry(entry_id='provider_gateway', plugin='custom.gateway', enabled=False)) is False
    assert is_model_provider_entry(PluginEntry(entry_id='storage', plugin='harness.storage_sqlite')) is False

    class _CapabilityModelPlugin:
        name = 'cap-model'
        inject = ()
        optional = ()
        provides = (MODEL_SERVICE,)
        config_schema = None

        async def apply(self, ctx: Context, config: Any = None) -> None:
            return None

    registry = ConfigRegistry()
    registry.register('ext.cap_model', lambda: _CapabilityModelPlugin())
    assert (
        is_model_provider_entry(PluginEntry(entry_id='primary', plugin='ext.cap_model'), registry)
        is True
    )


def test_a2ui_config_injectable_catalog_and_forbidden_actions() -> None:
    """Verify A2UIConfig decouples generic catalog defaults from caller-specific extensions and bans."""
    cfg = A2UIConfig(
        catalog_id='https://tenant.example/catalog.json',
        extension_components=frozenset({'KpiCard'}),
        forbidden_action_names=frozenset({'restricted_commit'}),
        forbidden_action_reason='tenant policy',
    )
    compiled = compile_and_validate_a2ui(
        surface_id='tenant_dash',
        components=[{'id': 'root', 'component': 'KpiCard', 'label': 'Active', 'value': '5'}],
        config=cfg,
    )
    surface = compiled.messages[0]['createSurface']
    assert surface['catalogId'] == 'https://tenant.example/catalog.json'
    assert surface['components'][0]['@catalogId'] == 'https://tenant.example/catalog.json'

    try:
        compile_and_validate_a2ui(
            surface_id='tenant_bad',
            components=[
                {
                    'id': 'root',
                    'component': 'Button',
                    'label': 'Go',
                    'action': {'event': {'name': 'restricted_commit'}},
                }
            ],
            config=cfg,
        )
    except A2UIValidationError as exc:
        assert 'tenant policy' in str(exc)
    else:
        raise AssertionError('Expected A2UIValidationError for forbidden action')

    default_surface = compile_and_validate_a2ui(
        surface_id='generic_ok',
        components=[{'id': 'root', 'component': 'Text', 'text': 'Hello'}],
    )
    assert default_surface.messages[0]['createSurface']['catalogId'] == BASIC_CATALOG_ID


def test_no_private_approval_config_mutation_in_cli_or_bootstrap() -> None:
    """Ensure the REPL and bootstrap use GuardedApprovalService public API instead of ._config."""
    repl_files = (_HARNESS_SRC_ROOT / 'cli/repl').glob('*.py')
    for path in [*repl_files, _HARNESS_SRC_ROOT / 'bootstrap.py']:
        source = path.read_text(encoding='utf-8')
        assert '._config' not in source, f'Private ._config access found in {path}'
