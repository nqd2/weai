"""Tests for layered config schema, TOML/JSON resolution, full-block replacement, and registry validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from harness.config import (
    ConfigRegistry,
    ConfigRegistryError,
    PatchLayer,
    PluginEntry,
    ProfileSpec,
    load_profile,
    resolve_4_layers,
)
from harness.kernel.context import Context
from harness.kernel.service import ServiceKey
from harness.seams import (
    AGENT_LOOP_SERVICE,
    APPROVAL_SERVICE,
    ARTIFACT_SERVICE,
    FILESYSTEM_SERVICE,
    MCP_SERVICE,
    MEMORY_SERVICE,
    MODEL_SERVICE,
    PLAN_SERVICE,
    PROMPT_SERVICE,
    SHELL_SERVICE,
    SKILL_SERVICE,
    STORAGE_SERVICE,
    SUBAGENT_SERVICE,
    TOOL_SERVICE,
    ConversationEngineBinding,
    RunBinding,
)


class _StrictConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    timeout_s: int
    endpoint: str = 'https://api.example.test'


class _RecordingPlugin:
    inject: tuple[ServiceKey[object], ...] = ()
    optional: tuple[ServiceKey[object], ...] = ()

    def __init__(self, name: str, *, schema: type[BaseModel] | None = None, log: list[str] | None = None) -> None:
        self.name = name
        self.config_schema = schema
        self._log = log if log is not None else []
        self.mounted_configs: list[object] = []

    async def apply(self, ctx: Context, config: object) -> None:
        self.mounted_configs.append(config)
        self._log.append(f'mount:{self.name}')
        ctx.scope.effect(lambda: self._log.append(f'dispose:{self.name}'))


class _FailingPlugin(_RecordingPlugin):
    async def apply(self, ctx: Context, config: object) -> None:
        raise RuntimeError('boom during apply')


def test_builtin_profile_defaults_and_zero_ollama() -> None:
    coding = load_profile('local_coding')
    readonly = load_profile('local_readonly')
    enterprise = load_profile('weai_enterprise')

    assert coding.execution_mode == 'workspace-write'
    assert coding.allow_code_plugins is True
    assert readonly.execution_mode == 'read-only'
    assert readonly.allow_code_plugins is False
    assert enterprise.allow_code_plugins is False
    assert enterprise.settings['max_prep_chars'] == 95000
    assert enterprise.settings['max_wire_chars'] == 100000

    for profile in (coding, readonly, enterprise):
        serialized = profile.model_dump_json().lower()
        assert 'ollama' not in serialized


def test_four_layer_resolution_and_full_block_replacement(tmp_path: Path) -> None:
    base_toml = tmp_path / 'base.toml'
    base_toml.write_text(
        '\n'.join(
            [
                "layer = 'base_bundle'",
                "name = 'base'",
                'execution_mode = "read-only"',
                'allow_code_plugins = false',
                '',
                '[settings]',
                'keep_key = 1',
                'override_key = "from_base"',
                '',
                '[[plugins]]',
                "entry_id = 'model'",
                "plugin = 'harness.model_a'",
                'enabled = true',
                '',
                '[plugins.config]',
                'endpoint = "https://base.example"',
                'stale_field = "must_disappear"',
                '',
                '[[plugins]]',
                "entry_id = 'extra'",
                "plugin = 'harness.extra'",
                'enabled = true',
            ],
        ),
        encoding='utf-8',
    )
    user_json = tmp_path / 'user.patch.json'
    user_json.write_text(
        json.dumps(
            {
                'name': 'user-override',
                'settings': {'override_key': 'from_user'},
                'plugins': [
                    {
                        'entry_id': 'model',
                        'plugin': 'harness.model_b',
                        'enabled': True,
                        'config': {'endpoint': 'https://user.example'},
                    },
                ],
            },
        ),
        encoding='utf-8',
    )
    overlay = PatchLayer(
        layer='runtime_overlay',
        name='cli-overlay',
        execution_mode='full',
        plugins=[
            PluginEntry(entry_id='extra', plugin='harness.extra', enabled=False, config={}),
        ],
    )

    resolved = resolve_4_layers(
        base_bundle=base_toml,
        profile='local_readonly',
        user_patch=user_json,
        runtime_overlay=overlay,
    )

    assert resolved.profile_name == 'local_readonly'
    assert resolved.execution_mode == 'full'
    assert resolved.settings['keep_key'] == 1
    assert resolved.settings['override_key'] == 'from_user'

    model_entry = resolved.get_entry('model')
    assert model_entry is not None
    assert model_entry.plugin == 'harness.model_b'
    # Full-block replacement: stale_field from base_bundle MUST NOT survive.
    assert model_entry.config == {'endpoint': 'https://user.example'}

    extra_entry = resolved.get_entry('extra')
    assert extra_entry is not None
    assert extra_entry.enabled is False
    assert all(entry.entry_id != 'extra' for entry in resolved.enabled_plugins())


def test_schema_validation_errors_rejected_strictly() -> None:
    with pytest.raises(ValidationError):
        PluginEntry(entry_id='', plugin='ok')

    with pytest.raises(ValidationError):
        PluginEntry(entry_id='x', plugin='ok', unknown_field=123)  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        ProfileSpec(
            name='dup',
            plugins=[
                PluginEntry(entry_id='same', plugin='a'),
                PluginEntry(entry_id='same', plugin='b'),
            ],
        )


async def test_registry_validates_all_schemas_before_any_mount() -> None:
    log: list[str] = []
    registry = ConfigRegistry()
    plugin_ok = _RecordingPlugin('ok_plugin', schema=_StrictConfig, log=log)
    plugin_bad = _RecordingPlugin('bad_plugin', schema=_StrictConfig, log=log)
    registry.register('test.ok', plugin_ok)
    registry.register('test.bad', plugin_bad)

    resolved = resolve_4_layers(
        profile=ProfileSpec(
            name='strict_test',
            plugins=[
                PluginEntry(entry_id='first', plugin='test.ok', config={'timeout_s': 10}),
                PluginEntry(entry_id='second', plugin='test.bad', config={'timeout_s': 5, 'extra_key': 'bad'}),
            ],
        ),
    )

    ctx = Context.root()
    with pytest.raises(ConfigRegistryError, match='second'):
        await registry.mount(ctx, resolved)

    # Strict validation runs before mounting the first plugin, so nothing mounted.
    assert log == []
    await ctx.dispose()


async def test_registry_blocks_code_plugins_in_enterprise_profile() -> None:
    enterprise = load_profile('weai_enterprise')
    registry = ConfigRegistry()
    for entry in enterprise.plugins:
        registry.register(entry.plugin, _RecordingPlugin(entry.plugin))
    registry.register('code.exec', _RecordingPlugin('code_exec'), is_code_plugin=True)

    resolved = resolve_4_layers(
        profile='weai_enterprise',
        runtime_overlay=PatchLayer(
            layer='runtime_overlay',
            plugins=[PluginEntry(entry_id='code', plugin='code.exec')],
        ),
    )
    assert resolved.allow_code_plugins is False

    ctx = Context.root()
    with pytest.raises(ConfigRegistryError, match='allow_code_plugins=true'):
        await registry.mount(ctx, resolved)
    await ctx.dispose()


async def test_registry_mounts_valid_config_and_disposes_cleanly() -> None:
    log: list[str] = []
    registry = ConfigRegistry()
    plugin_a = _RecordingPlugin('plugin_a', schema=_StrictConfig, log=log)
    plugin_b = _RecordingPlugin('plugin_b', schema=_StrictConfig, log=log)
    registry.register('test.a', plugin_a)
    registry.register('test.b', plugin_b)

    resolved = resolve_4_layers(
        base_bundle=ProfileSpec(
            name='base',
            plugins=[
                PluginEntry(entry_id='a', plugin='test.a', config={'timeout_s': 5, 'endpoint': 'https://old'}),
                PluginEntry(entry_id='b', plugin='test.b', config={'timeout_s': 10}),
            ],
        ),
        user_patch=PatchLayer(
            layer='user_patch',
            plugins=[PluginEntry(entry_id='a', plugin='test.a', config={'timeout_s': 15})],
        ),
    )

    ctx = Context.root()
    mounted = await registry.mount(ctx, resolved)
    assert set(mounted.keys()) == {'a', 'b'}
    assert log == ['mount:plugin_a', 'mount:plugin_b']
    assert plugin_a.mounted_configs == [_StrictConfig(timeout_s=15, endpoint='https://api.example.test')]

    await ctx.dispose()
    assert log == ['mount:plugin_a', 'mount:plugin_b', 'dispose:plugin_b', 'dispose:plugin_a']


async def test_registry_rolls_back_mounted_plugins_if_apply_fails() -> None:
    log: list[str] = []
    registry = ConfigRegistry()
    registry.register('test.ok', _RecordingPlugin('ok_plugin', schema=_StrictConfig, log=log))
    registry.register('test.fail', _FailingPlugin('fail_plugin', schema=_StrictConfig, log=log))

    resolved = resolve_4_layers(
        profile=ProfileSpec(
            name='rollback_test',
            plugins=[
                PluginEntry(entry_id='first', plugin='test.ok', config={'timeout_s': 10}),
                PluginEntry(entry_id='second', plugin='test.fail', config={'timeout_s': 20}),
            ],
        ),
    )

    ctx = Context.root()
    with pytest.raises(RuntimeError, match='boom during apply'):
        await registry.mount(ctx, resolved)

    assert log == ['mount:ok_plugin', 'dispose:ok_plugin']
    await ctx.dispose()


def test_seams_service_keys_and_binding_invariants() -> None:
    keys = {
        AGENT_LOOP_SERVICE,
        APPROVAL_SERVICE,
        ARTIFACT_SERVICE,
        FILESYSTEM_SERVICE,
        MCP_SERVICE,
        MEMORY_SERVICE,
        MODEL_SERVICE,
        PLAN_SERVICE,
        PROMPT_SERVICE,
        SHELL_SERVICE,
        SKILL_SERVICE,
        STORAGE_SERVICE,
        SUBAGENT_SERVICE,
        TOOL_SERVICE,
    }
    assert len(keys) == 14

    conv = ConversationEngineBinding(engine_type='weai.agent_runtime', engine_version='v1')
    good_run = RunBinding(
        engine_type='weai.agent_runtime',
        engine_version='v1',
        engine_run_id='run-1',
        engine_thread_id='thr-1',
        tool_contract_version='tc-1',
        skill_snapshot_version='sk-1',
    )
    bad_run = RunBinding(
        engine_type='weai.agent_runtime',
        engine_version='v2',
        engine_run_id='run-2',
        engine_thread_id='thr-2',
        tool_contract_version='tc-1',
        skill_snapshot_version='sk-1',
    )
    assert good_run.matches_conversation(conv) is True
    assert bad_run.matches_conversation(conv) is False
