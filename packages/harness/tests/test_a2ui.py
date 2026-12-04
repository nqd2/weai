"""Tests for A2UI v1.0 compiler, validator, security guards, and A2UIToolPlugin."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.bootstrap import build_default_registry
from harness.kernel import Context
from harness.plugins.a2ui.catalog import (
    BASIC_CATALOG_ID,
    MAX_COMPONENTS,
    MAX_DEPTH,
    MAX_INLINE_BYTES,
    STANDARD_COMPONENT_ALIASES,
    A2UIConfig,
)
from harness.plugins.a2ui.compiler import compile_and_validate_a2ui
from harness.plugins.a2ui.plugin import A2UIToolPlugin
from harness.plugins.a2ui.validators import A2UIValidationError
from harness.plugins.artifacts_local import LocalArtifactPlugin
from harness.plugins.prompt_assembler import PromptAssemblerPlugin
from harness.plugins.storage_sqlite.errors import SqliteStorageConfig
from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
from harness.plugins.tool_guard.config import ToolGuardConfig
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.prompt import PROMPT_SERVICE
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolExecutionContext
from harness.seams.types import ConversationEngineBinding, Principal, RunBinding

_PRINCIPAL = Principal(user_id='user-a2ui')
_TEST_CATALOG_ID = 'https://example.test/a2ui/ext/v1/catalog.json'
_TEST_EXT_CONFIG = A2UIConfig(
    catalog_id=_TEST_CATALOG_ID,
    extension_components=frozenset({'Metric', 'Table', 'Chart', 'Badge'}),
    component_aliases={**STANDARD_COMPONENT_ALIASES, 'Stat': 'Metric'},
    forbidden_action_names=frozenset({'commit_document', 'approve_preview'}),
    forbidden_action_reason='protected action',
)


def test_compile_ergonomic_shorthand_and_desugaring() -> None:
    compiled = compile_and_validate_a2ui(
        surface_id='sales_dashboard',
        title='Q4 Sales',
        send_data_model=True,
        components=[
            {
                'id': 'root',
                'component': 'Column',
                'children': [
                    {'id': 'kpi', 'component': 'Stat', 'label': 'Revenue', 'value': {'path': '/revenue'}},
                    {
                        'id': 'submit_btn',
                        'component': 'Button',
                        'label': 'Refresh',
                        'variant': 'primary',
                        'action': {'name': 'refresh_sales', 'context': {'region': {'path': '/region'}}},
                    },
                ],
            }
        ],
        data_model={'revenue': '$120K', 'region': 'APAC'},
        config=_TEST_EXT_CONFIG,
    )

    assert compiled.surface_id == 'sales_dashboard'
    assert compiled.title == 'Q4 Sales'
    assert compiled.actions == ['refresh_sales']
    assert compiled.model_summary == {
        'status': 'rendered',
        'surface_id': 'sales_dashboard',
        'operation': 'create_or_update',
        'component_count': 4,
        'title': 'Q4 Sales',
        'actions': ['refresh_sales'],
    }
    msg = compiled.messages[0]['createSurface']
    assert msg['catalogId'] == _TEST_CATALOG_ID
    assert msg['sendDataModel'] is True
    assert msg['@metadata'] == {'title': 'Q4 Sales'}
    by_id = {c['id']: c for c in msg['components']}
    assert by_id['kpi']['component'] == 'Metric'
    assert by_id['kpi']['value'] == {'@path': '/revenue'}
    assert by_id['kpi']['@catalogId'] == _TEST_CATALOG_ID
    assert by_id['submit_btn']['child'] == 'submit_btn__label'
    assert by_id['submit_btn__label'] == {'id': 'submit_btn__label', 'component': 'Text', 'text': 'Refresh'}
    assert by_id['submit_btn']['action'] == {
        'event': {'name': 'refresh_sales', 'context': {'region': {'@path': '/region'}}}
    }


def test_compile_v09_raw_messages_normalization() -> None:
    compiled = compile_and_validate_a2ui(
        messages=[
            {
                'beginRendering': {'surfaceId': 's1', 'root': 'main_col'},
            },
            {
                'surfaceUpdate': {
                    'surfaceId': 's1',
                    'components': [
                        {'id': 'main_col', 'component': 'Column', 'children': ['t1']},
                        {'id': 't1', 'component': 'Text', 'text': {'literalString': 'Hello'}, 'usageHint': 'h2'},
                    ],
                }
            },
            {
                'dataModelUpdate': {
                    'surfaceId': 's1',
                    'path': '/user',
                    'contents': [{'key': 'name', 'valueString': 'An'}],
                }
            },
        ]
    )
    assert compiled.surface_id == 's1'
    assert 'createSurface' in compiled.messages[0]
    assert 'updateComponents' in compiled.messages[1]
    assert compiled.messages[1]['updateComponents']['components'][1]['variant'] == 'h2'
    assert compiled.messages[2]['updateDataModel'] == {
        'surfaceId': 's1',
        'path': '/user',
        'value': {'name': 'An'},
    }


def test_rejects_disallowed_component_url_pointer_action_and_redos() -> None:
    with pytest.raises(A2UIValidationError, match='unsupported type'):
        compile_and_validate_a2ui(
            surface_id='bad1',
            components=[{'id': 'root', 'component': 'ScriptTag'}],
        )

    with pytest.raises(A2UIValidationError, match='disallowed URL scheme'):
        compile_and_validate_a2ui(
            surface_id='bad2',
            components=[{'id': 'root', 'component': 'Image', 'url': 'javascript:alert(1)'}],
        )

    for unsafe_url in (
        '/\\evil.com',
        '//evil.com/phish',
        '/api/v1/files/1\x00',
        'https://example.com/\x1f',
        'https://example.com/\x7f',
        'java\tscript:alert(1)',
    ):
        with pytest.raises(A2UIValidationError, match='disallowed URL scheme'):
            compile_and_validate_a2ui(
                surface_id='bad_url',
                components=[{'id': 'root', 'component': 'Image', 'url': unsafe_url}],
            )

    with pytest.raises(A2UIValidationError, match='forbidden JSON pointer'):
        compile_and_validate_a2ui(
            surface_id='bad3',
            components=[{'id': 'root', 'component': 'Text', 'text': {'@path': '/__proto__/polluted'}}],
        )

    with pytest.raises(A2UIValidationError, match='forbidden'):
        compile_and_validate_a2ui(
            surface_id='bad4',
            components=[
                {
                    'id': 'root',
                    'component': 'Button',
                    'label': 'Commit',
                    'action': {'event': {'name': 'commit_document'}},
                }
            ],
            config=_TEST_EXT_CONFIG,
        )

    with pytest.raises(A2UIValidationError, match='nested quantifier'):
        compile_and_validate_a2ui(
            surface_id='bad5',
            components=[
                {
                    'id': 'root',
                    'component': 'TextField',
                    'label': 'Code',
                    'value': {'@path': '/code'},
                    '@checks': [{'condition': {'@call': 'regex', 'args': {'pattern': '(a+)+'}}, 'message': 'bad'}],
                }
            ],
        )


def test_rejects_cycles_dangling_refs_depth_count_and_size_limits() -> None:
    # Cycle
    with pytest.raises(A2UIValidationError, match='Cycle detected'):
        compile_and_validate_a2ui(
            surface_id='cyc',
            components=[
                {'id': 'root', 'component': 'Card', 'child': 'b'},
                {'id': 'b', 'component': 'Card', 'child': 'root'},
            ],
        )

    # Dangling ref
    with pytest.raises(A2UIValidationError, match='missing child id'):
        compile_and_validate_a2ui(
            surface_id='dang',
            components=[{'id': 'root', 'component': 'Column', 'children': ['ghost']}],
        )

    # Depth limit
    deep = [{'id': 'root', 'component': 'Card', 'child': 'n1'}]
    for i in range(1, MAX_DEPTH + 1):
        if i == MAX_DEPTH:
            deep.append({'id': f'n{i}', 'component': 'Text', 'text': 'leaf'})
        else:
            deep.append({'id': f'n{i}', 'component': 'Card', 'child': f'n{i + 1}'})
    with pytest.raises(A2UIValidationError, match='max depth'):
        compile_and_validate_a2ui(surface_id='deep', components=deep)

    # Component count limit
    too_many = [{'id': 'root', 'component': 'Column', 'children': [f't{i}' for i in range(MAX_COMPONENTS)]}]
    too_many.extend({'id': f't{i}', 'component': 'Text', 'text': 'x'} for i in range(MAX_COMPONENTS))
    with pytest.raises(A2UIValidationError, match='exceeds max'):
        compile_and_validate_a2ui(surface_id='many', components=too_many)

    # Byte size limit
    with pytest.raises(A2UIValidationError, match='exceeds limit'):
        compile_and_validate_a2ui(
            surface_id='huge',
            components=[{'id': 'root', 'component': 'Text', 'text': 'a' * (MAX_INLINE_BYTES + 100)}],
        )


async def test_a2ui_tool_plugin_emits_durable_event_and_compact_result(app_ctx: Context, tmp_path: Path) -> None:
    registry = build_default_registry()
    assert registry.has('harness.a2ui')

    await app_ctx.plugin(SqliteStoragePlugin(), SqliteStorageConfig(db_path=str(tmp_path / 'a2ui.db')))
    await app_ctx.plugin(LocalArtifactPlugin(), tmp_path / 'artifacts')
    await app_ctx.plugin(PromptAssemblerPlugin())
    await app_ctx.plugin(ToolGuardLedgerPlugin(), ToolGuardConfig(mode='ask'))
    await app_ctx.plugin(A2UIToolPlugin(), _TEST_EXT_CONFIG)

    storage = app_ctx.get(STORAGE_SERVICE)
    await storage.create_or_get_session(
        'sess-1',
        owner_id=_PRINCIPAL.user_id,
        binding=ConversationEngineBinding(engine_type='weai.harness', engine_version='v1'),
    )
    await storage.create_or_get_run(
        'run-1',
        session_id='sess-1',
        owner_id=_PRINCIPAL.user_id,
        binding=RunBinding(
            engine_type='weai.harness',
            engine_version='v1',
            engine_run_id='run-1',
            engine_thread_id='sess-1',
            tool_contract_version='1',
            skill_snapshot_version='1',
        ),
        idempotency_key='idem-1',
        request_hash='hash-1',
    )

    tools = app_ctx.get(TOOL_SERVICE)
    defn = tools.get('render_a2ui')
    assert defn is not None
    assert defn.read_only is True
    assert defn.idempotent is True
    assert defn.requires_approval is False

    prompt = app_ctx.get(PROMPT_SERVICE)
    assert any(sec.section_id == 'harness.a2ui' for sec in prompt.list_sections())

    result = await tools.invoke(
        'render_a2ui',
        {
            'surface_id': 'status_card',
            'title': 'System Health',
            'components': [{'id': 'root', 'component': 'Badge', 'text': 'Healthy', 'variant': 'success'}],
        },
        ToolExecutionContext(
            run_id='run-1',
            session_id='sess-1',
            call_id='call-a2ui-1',
            principal=_PRINCIPAL,
        ),
    )
    assert result.is_error is False
    parsed = json.loads(str(result.content))
    assert parsed['status'] == 'rendered'
    assert parsed['surface_id'] == 'status_card'

    events = await storage.list_events('run-1', owner_id=_PRINCIPAL.user_id)
    ui_events = [ev for ev in events.events if ev.kind == 'ui/a2ui_surface']
    assert len(ui_events) == 1
    assert ui_events[0].payload['surfaceId'] == 'status_card'
    assert ui_events[0].payload['version'] == '1.0'


def test_compile_promotes_ergonomic_type_to_component() -> None:
    compiled = compile_and_validate_a2ui(
        surface_id='type_alias_surface',
        components=[
            {
                'id': 'root',
                'type': 'Column',
                'children': [
                    {
                        'id': 'chart1',
                        'type': 'Chart',
                        'chartType': 'bar',
                        'data': {'labels': ['Jan', 'Feb'], 'datasets': [{'label': 'Rev', 'data': [42, 58]}]},
                    }
                ],
            }
        ],
        config=_TEST_EXT_CONFIG,
    )
    comps = compiled.messages[0]['createSurface']['components']
    by_id = {c['id']: c for c in comps}
    assert by_id['root']['component'] == 'Column'
    assert by_id['chart1']['component'] == 'Chart'
    assert 'type' not in by_id['root']
    assert 'type' not in by_id['chart1']


def test_default_a2ui_config_is_generic_and_custom_config_enforces_extensions() -> None:
    generic = compile_and_validate_a2ui(
        surface_id='generic_surface',
        components=[
            {
                'id': 'root',
                'component': 'Button',
                'label': 'Commit',
                'action': {'event': {'name': 'commit_document'}},
            }
        ],
    )
    assert generic.messages[0]['createSurface']['catalogId'] == BASIC_CATALOG_ID
    assert generic.actions == ['commit_document']

    with pytest.raises(A2UIValidationError, match='unsupported type'):
        compile_and_validate_a2ui(
            surface_id='ext_rejected_by_default',
            components=[{'id': 'root', 'component': 'Metric', 'label': 'Users', 'value': '10'}],
        )

    custom_cfg = A2UIConfig(
        catalog_id=BASIC_CATALOG_ID,
        extension_catalog_id='https://custom.example/ext.json',
        extension_components=frozenset({'Sparkline'}),
        forbidden_action_names=frozenset({'danger_op'}),
        forbidden_action_reason='blocked by policy',
    )
    ext_ok = compile_and_validate_a2ui(
        surface_id='custom_ext',
        components=[{'id': 'root', 'component': 'Sparkline', 'values': [1, 2, 3]}],
        config=custom_cfg,
    )
    assert ext_ok.messages[0]['createSurface']['catalogId'] == BASIC_CATALOG_ID
    assert ext_ok.messages[0]['createSurface']['components'][0]['@catalogId'] == 'https://custom.example/ext.json'

    with pytest.raises(A2UIValidationError, match='blocked by policy'):
        compile_and_validate_a2ui(
            surface_id='custom_forbidden',
            components=[
                {
                    'id': 'root',
                    'component': 'Button',
                    'label': 'Danger',
                    'action': {'event': {'name': 'danger_op'}},
                }
            ],
            config=custom_cfg,
        )
