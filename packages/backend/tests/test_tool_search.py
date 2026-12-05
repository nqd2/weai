import sys
import types
from importlib import import_module
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('configured', [True, False])
async def test_document_summary_tools_stay_loaded_when_tool_search_defers_large_schemas(monkeypatch, configured):
    config_module = types.ModuleType('weai.models.config')
    config_module.Config = type('Config', (), {})
    monkeypatch.setitem(sys.modules, 'weai.models.config', config_module)

    misc_module = types.ModuleType('weai.utils.message_tree')
    misc_module.add_or_update_system_message = lambda _text, messages, **_kwargs: messages
    monkeypatch.setitem(sys.modules, 'weai.utils.message_tree', misc_module)

    tool_utils = types.ModuleType('weai.utils.tools.schema_compiler')
    tool_utils.get_async_tool_function_and_apply_extra_params = AsyncMock(return_value=lambda: None)
    tool_utils.get_builtin_function_introspection = lambda _function: {}
    tool_utils.get_builtin_tool_spec = lambda function: {
        'name': function.__name__, 'description': '', 'parameters': {'type': 'object'}
    }
    monkeypatch.setitem(sys.modules, 'weai.utils.tools.schema_compiler', tool_utils)
    tool_search = import_module('weai.utils.tool_search')

    monkeypatch.setattr(
        tool_search,
        'get_tool_search_config',
        AsyncMock(return_value={'defer_threshold': 1, 'always_loaded': [], 'defer_builtin_tools': True} if configured else None),
    )

    builtin_module = types.ModuleType('weai.tools.tool_discovery')

    async def search_tools(query: str):
        return []

    builtin_module.search_tools = search_tools
    monkeypatch.setitem(sys.modules, 'weai.tools.tool_discovery', builtin_module)

    required_tools = {'list_editable_documents', 'start_document_summary_task', 'get_document_task'}
    tools = {
        name: {'type': 'builtin', 'spec': {'name': name, 'description': 'Large schema' * 10}}
        for name in required_tools | {'other_large_tool'}
    }
    tools['other_large_tool']['spec']['description'] = 'Unrelated scheduling capability. ' * 600
    # Tool resolution runs before evidence retrieval sets resource_summary_task_required.
    metadata = {
        'resource_aware_files': True,
        'resource_execution_requested': True,
        'resource_context_mode': 'HIERARCHICAL',
        'resource_scope_ids': ['upload-1'],
        'agent_task_state': {
            'requires_complete_coverage': True,
            'coverage_complete': False,
            'status': 'in_progress',
        },
    }

    deferred = await tool_search.apply_tool_search({'messages': []}, metadata, tools)

    assert deferred == {'other_large_tool'}
    assert not required_tools.intersection(deferred)
    assert 'strict' not in tools['call_tool']['spec']
    sys.modules.pop('weai.utils.tool_search', None)


@pytest.mark.asyncio
async def test_apply_tool_search_auto_defers_unrelated_builtins_when_mcp_schemas_crowd_budget(monkeypatch):
    config_module = types.ModuleType('weai.models.config')
    config_module.Config = type('Config', (), {})
    monkeypatch.setitem(sys.modules, 'weai.models.config', config_module)

    misc_module = types.ModuleType('weai.utils.message_tree')
    misc_module.add_or_update_system_message = lambda _text, messages, **_kwargs: messages
    monkeypatch.setitem(sys.modules, 'weai.utils.message_tree', misc_module)

    tool_utils = types.ModuleType('weai.utils.tools.schema_compiler')
    tool_utils.get_async_tool_function_and_apply_extra_params = AsyncMock(return_value=lambda: None)
    tool_utils.get_builtin_function_introspection = lambda _function: {}
    tool_utils.get_builtin_tool_spec = lambda function: {
        'name': function.__name__, 'description': '', 'parameters': {'type': 'object'}
    }
    monkeypatch.setitem(sys.modules, 'weai.utils.tools.schema_compiler', tool_utils)
    tool_search = import_module('weai.utils.tool_search')

    monkeypatch.setattr(tool_search, 'get_tool_search_config', AsyncMock(return_value=None))

    builtin_module = types.ModuleType('weai.tools.tool_discovery')

    async def search_tools(query: str):
        return []

    builtin_module.search_tools = search_tools
    monkeypatch.setitem(sys.modules, 'weai.tools.tool_discovery', builtin_module)

    tools = {
        'google-docs_update_doc': {'type': 'mcp', 'spec': {'name': 'google-docs_update_doc', 'description': 'x' * 40_000}},
        'google-drive_read_file_content': {'type': 'mcp', 'spec': {'name': 'google-drive_read_file_content', 'description': 'y' * 20_000}},
        'ask_user': {'type': 'builtin', 'spec': {'name': 'ask_user', 'description': 'Ask user'}},
        'read_agent_artifact': {'type': 'builtin', 'spec': {'name': 'read_agent_artifact', 'description': 'Read artifact'}},
        'create_skill': {'type': 'builtin', 'spec': {'name': 'create_skill', 'description': 'z' * 15_000}},
        'search_chats': {'type': 'builtin', 'spec': {'name': 'search_chats', 'description': 'w' * 15_000}},
    }

    metadata = {}
    deferred = await tool_search.apply_tool_search({'messages': []}, metadata, tools)

    assert deferred == {'create_skill', 'search_chats'}
    assert 'google-docs_update_doc' not in deferred
    assert 'google-drive_read_file_content' not in deferred
    assert 'ask_user' not in deferred
    assert 'read_agent_artifact' not in deferred
    assert 'search_tools' in tools and 'call_tool' in tools
    sys.modules.pop('weai.utils.tool_search', None)


@pytest.mark.asyncio
async def test_codex_hybrid_defers_all_connection_types_and_lists_sources_in_search_tools(monkeypatch):
    from types import SimpleNamespace
    from weai.agent_runtime.runtime import AgentRuntime
    from weai.tools.tool_discovery import search_tools as builtin_search_tools
    from weai.utils import tool_search
    from weai.utils.json_codec import JSONCodec

    monkeypatch.setattr(
        tool_search,
        'get_tool_search_config',
        AsyncMock(return_value={'defer_threshold': 0, 'always_loaded': [], 'defer_builtin_tools': True}),
    )

    huge_desc = 'Batch update manual.\n- `replaceAllText`: Replace text.\n' + ('x' * 9_500) + '\n- `insertText`: Insert text.\n'
    huge_schema = {
        'type': 'object',
        'properties': {
            'documentId': {'type': 'string', 'description': 'Target ID'},
            **{f'opt_{i}': {'type': 'string', 'description': 'Long option description ' * 20} for i in range(25)},
        },
        'required': ['documentId'],
    }

    tools = {
        'ask_user': {'type': 'builtin', 'spec': {'name': 'ask_user', 'description': 'Ask user', 'parameters': {'type': 'object', 'properties': {}}}},
        'read_agent_artifact': {'type': 'builtin', 'spec': {'name': 'read_agent_artifact', 'description': 'Read artifact', 'parameters': {'type': 'object', 'properties': {}}}},
        'github_create_issue': {
            'type': 'mcp',
            'mcp_server_id': 'github',
            'mcp_tool_name': 'create_issue',
            'spec': {'name': 'github_create_issue', 'description': 'Create a GitHub issue', 'parameters': {'type': 'object', 'properties': {'repo': {'type': 'string'}}}},
        },
        'google-docs_update_doc': {
            'type': 'mcp',
            'mcp_server_id': 'google-docs',
            'mcp_tool_name': 'update_doc',
            'spec': {'name': 'google-docs_update_doc', 'description': huge_desc, 'parameters': huge_schema},
        },
        'linear_list_issues': {
            'type': 'external',
            'server': {'info': {'id': 'linear', 'title': 'Linear'}},
            'spec': {'name': 'linear_list_issues', 'description': 'List Linear issues', 'parameters': {'type': 'object', 'properties': {'team': {'type': 'string'}}}},
        },
        'crm_lookup': {
            'type': 'custom',
            'tool_id': 'crm_suite',
            'spec': {'name': 'crm_lookup', 'description': 'Lookup CRM customer record', 'parameters': {'type': 'object', 'properties': {'email': {'type': 'string'}}}},
        },
        'search_chats': {'type': 'builtin', 'spec': {'name': 'search_chats', 'description': 'Search previous chats', 'parameters': {'type': 'object', 'properties': {}}}},
    }

    messages = [{'role': 'system', 'content': 'Base system prompt'}]
    metadata = {'tools': tools, 'user_id': 'user-1', 'agent_session_id': 'sess-1', 'agent_turn_id': 'turn-1'}
    deferred = await tool_search.apply_tool_search({'messages': messages}, metadata, tools)

    # Every external connection (MCP, OpenAPI/external, custom) and secondary builtin is deferred.
    assert deferred == {'github_create_issue', 'google-docs_update_doc', 'linear_list_issues', 'crm_lookup', 'search_chats'}
    # Core tools stay direct.
    assert 'ask_user' not in deferred
    assert 'read_agent_artifact' not in deferred
    # No <available_tools> dump in system prompt â€” Codex-style source listing lives in search_tools description.
    assert '<available_tools>' not in messages[0]['content']
    search_desc = tools['search_tools']['spec']['description']
    assert '- github (1 tool): create_issue' in search_desc
    assert '- google-docs (1 tool): update_doc' in search_desc
    assert '- linear (1 tool): list_issues' in search_desc
    assert '- crm_suite (1 tool): crm_lookup' in search_desc
    assert '- chats (1 tool): search_chats' in search_desc

    # Direct provider tools payload stays tiny (< 5,000 chars).
    direct_specs = [tool['spec'] for name, tool in tools.items() if name not in deferred]
    assert len(JSONCodec.dumps(direct_specs)) < 5_000

    # search_tools compacts schema (<= 5KB), bounds description (<= 8KB + operation index), and writes full artifact.
    stored_artifacts = []

    class _FakeArtifacts:
        async def put(self, owner_id, filename, data, content_type, **kwargs):
            stored_artifacts.append((owner_id, filename, len(data), kwargs))
            return SimpleNamespace(id='art-full-spec-1')

    monkeypatch.setattr(AgentRuntime, 'configured', classmethod(lambda cls: SimpleNamespace(artifact_store=_FakeArtifacts())))

    raw_res = await builtin_search_tools(
        'google-docs_update_doc, github_create_issue',
        __metadata__=metadata,
        __user__={'id': 'user-1'},
    )
    parsed = JSONCodec.loads(raw_res)
    assert [item['name'] for item in parsed['tools']] == ['google-docs_update_doc', 'github_create_issue']
    update_spec = parsed['tools'][0]
    assert len(JSONCodec.dumps(update_spec['parameters']).encode('utf-8')) <= 5_000
    assert 'insertText' in update_spec['description']
    assert 'artifact_id=art-full-spec-1' in update_spec['description']
    assert len(stored_artifacts) == 1

    # resolve_tool_call unwraps call_tool cleanly so HITL / execution sees the real target tool.
    call = {
        'id': 'call_1',
        'function': {
            'name': 'call_tool',
            'arguments': JSONCodec.dumps({'tool_name': 'google-docs_update_doc', 'params': '{"documentId":"doc-1"}'}),
        },
    }
    assert tool_search.resolve_tool_call(call, tools) is None
    assert call['function']['name'] == 'google-docs_update_doc'
    assert JSONCodec.loads(call['function']['arguments']) == {'documentId': 'doc-1'}
    assert call['provider_function']['name'] == 'call_tool'


@pytest.mark.asyncio
async def test_search_tools_enforces_response_budget_and_deduplicates_within_turn(monkeypatch):
    from types import SimpleNamespace
    from weai.agent_runtime.runtime import AgentRuntime
    from weai.tools.tool_discovery import search_tools as builtin_search_tools
    from weai.utils.json_codec import JSONCodec
    from weai.utils.tool_schema_compaction import MAX_SEARCH_TOOLS_RESPONSE_CHARS

    counter = 0

    class _FakeArtifactStore:
        async def put(self, owner_id, filename, data, content_type, **kwargs):
            nonlocal counter
            counter += 1
            return SimpleNamespace(id=f'art-{counter}')

    monkeypatch.setattr(AgentRuntime, 'configured', classmethod(lambda cls: SimpleNamespace(artifact_store=_FakeArtifactStore())))

    verbose_tools = {}
    for idx in range(7):
        name = f'docs_op_{idx}'
        verbose_tools[name] = {
            'type': 'mcp',
            'mcp_server_id': 'docs',
            'mcp_tool_name': f'op_{idx}',
            'spec': {
                'name': name,
                'description': f'Update document operation {idx}.\n' + (f'Detailed docs for op_{idx}. ' * 260),
                'parameters': {
                    'type': 'object',
                    'properties': {
                        'documentId': {'type': 'string', 'description': 'Document ID ' * 40},
                        'requests': {'type': 'array', 'description': 'Batch requests ' * 40, 'items': {'type': 'object'}},
                    },
                    'required': ['documentId'],
                },
            },
        }

    metadata = {
        'tools': verbose_tools,
        'deferred_tools': list(verbose_tools.keys()),
        'user_id': 'user-1',
        'agent_session_id': 'sess-1',
        'agent_turn_id': 'turn-1',
    }

    # First search: default count=5, total response strictly bounded by MAX_SEARCH_TOOLS_RESPONSE_CHARS.
    first_raw = await builtin_search_tools('update document operation', __metadata__=metadata, __user__={'id': 'user-1'})
    assert len(first_raw) <= MAX_SEARCH_TOOLS_RESPONSE_CHARS + 300
    first_parsed = JSONCodec.loads(first_raw)
    assert len(first_parsed['tools']) <= 5
    full_names = [t['name'] for t in first_parsed['tools'] if not t.get('compact_summary')]
    summary_names = [t['name'] for t in first_parsed['tools'] if t.get('compact_summary')]
    assert len(full_names) >= 1
    assert len(summary_names) >= 1
    assert 'artifact_id=art-1' in first_parsed['tools'][0]['description']

    # Second keyword search in same turn deduplicates already-loaded full tools into tiny stubs.
    second_raw = await builtin_search_tools('update document operation', __metadata__=metadata, __user__={'id': 'user-1'})
    second_parsed = JSONCodec.loads(second_raw)
    stubs = {t['name']: t for t in second_parsed['tools'] if t.get('already_loaded')}
    for loaded_name in full_names:
        assert loaded_name in stubs
    assert len(second_raw) < len(first_raw)

    # Explicit exact single-tool query bypasses dedup so the model can re-read after compaction.
    exact_raw = await builtin_search_tools(full_names[0], __metadata__=metadata, __user__={'id': 'user-1'})
    exact_parsed = JSONCodec.loads(exact_raw)
    assert len(exact_parsed['tools']) == 1
    assert exact_parsed['tools'][0]['name'] == full_names[0]
    assert not exact_parsed['tools'][0].get('already_loaded')
    assert 'parameters' in exact_parsed['tools'][0]


@pytest.mark.asyncio
async def test_sticky_promotion_promotes_executed_tools_mru_with_compacted_specs_and_budget(monkeypatch):
    from weai.utils import tool_search
    from weai.utils.json_codec import JSONCodec

    monkeypatch.setattr(
        tool_search,
        'get_tool_search_config',
        AsyncMock(return_value={'defer_threshold': 0, 'always_loaded': [], 'defer_builtin_tools': True}),
    )

    tools = {
        'ask_user': {'type': 'builtin', 'spec': {'name': 'ask_user', 'description': 'Ask user', 'parameters': {'type': 'object', 'properties': {}}}},
        'read_agent_artifact': {'type': 'builtin', 'spec': {'name': 'read_agent_artifact', 'description': 'Read artifact', 'parameters': {'type': 'object', 'properties': {}}}},
    }
    original_specs = {}
    for idx in range(10):
        name = f'mcp_tool_{idx}'
        spec = {
            'name': name,
            'description': f'Tool {idx} manual.\n' + ('detail ' * 700),
            'parameters': {
                'type': 'object',
                'properties': {'id': {'type': 'string', 'description': 'Target id'}},
                'required': ['id'],
            },
        }
        original_specs[name] = spec
        tools[name] = {'type': 'mcp', 'mcp_server_id': 'demo', 'mcp_tool_name': f'tool_{idx}', 'spec': spec}

    # Turn 1 executed mcp_tool_0 via call_tool and mcp_tool_1 directly;
    # Turn 2 executed mcp_tool_2..9 via call_tool / output function_call plus search_tools (which must be ignored).
    messages = [
        {'role': 'user', 'content': 'Turn 1'},
        {
            'role': 'assistant',
            'tool_calls': [
                {'id': 'c0', 'function': {'name': 'search_tools', 'arguments': '{"query":"demo"}'}},
                {'id': 'c1', 'function': {'name': 'call_tool', 'arguments': '{"tool_name":"mcp_tool_0","params":"{}"}'}},
                {'id': 'c2', 'function': {'name': 'mcp_tool_1', 'arguments': '{}'}},
            ],
        },
        {'role': 'user', 'content': 'Turn 2'},
        {
            'role': 'assistant',
            'output': [
                {'type': 'function_call', 'name': 'call_tool', 'arguments': '{"tool_name":"mcp_tool_2","params":"{}"}'},
                {'type': 'function_call', 'name': 'mcp_tool_3', 'arguments': '{}'},
                {'type': 'function_call', 'name': 'mcp_tool_4', 'arguments': '{}'},
                {'type': 'function_call', 'name': 'mcp_tool_5', 'arguments': '{}'},
                {'type': 'function_call', 'name': 'mcp_tool_6', 'arguments': '{}'},
                {'type': 'function_call', 'name': 'mcp_tool_7', 'arguments': '{}'},
                {'type': 'function_call', 'name': 'mcp_tool_8', 'arguments': '{}'},
            ],
        },
        {'role': 'user', 'content': 'Turn 3'},
    ]

    metadata = {'tools': tools, 'user_id': 'user-1'}
    deferred = await tool_search.apply_tool_search({'messages': messages}, metadata, tools)

    promoted = metadata.get('sticky_promoted_tools') or []
    # MRU order: mcp_tool_8 down to mcp_tool_1/0, capped by MAX_STICKY_PROMOTED_TOOLS and MAX_STICKY_PROMOTED_CHARS.
    assert promoted[0] == 'mcp_tool_8'
    assert len(promoted) <= tool_search.MAX_STICKY_PROMOTED_TOOLS
    assert 'mcp_tool_9' not in promoted  # Never executed in history
    assert 'mcp_tool_9' in deferred

    total_promoted_chars = sum(len(JSONCodec.dumps(tools[name]['spec'], ensure_ascii=False)) for name in promoted)
    assert total_promoted_chars <= tool_search.MAX_STICKY_PROMOTED_CHARS
    for name in promoted:
        assert name not in deferred
        # Promoted spec is compacted and original cached spec dict is untouched.
        assert len(tools[name]['spec']['description']) < len(original_specs[name]['description'])
        assert tools[name]['spec'] is not original_specs[name]
