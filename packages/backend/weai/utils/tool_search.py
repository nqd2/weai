"""
Codex-style deferred tool discovery: core tools stay loaded directly while MCP servers,
external/OpenAPI connections, custom tools, terminal tools, and secondary builtins are
deferred behind BM25 `search_tools` + provider-agnostic `call_tool`.

Active deferred tool sources are listed concisely in `search_tools`'s own description
(no system-prompt tool dump), and `search_tools` returns compacted schemas (<= 5KB) and
bounded descriptions (<= 8KB + operation index + artifact spillover).
"""

from __future__ import annotations

import fnmatch
import re
import unicodedata
from collections import OrderedDict

import regex
from weai.models.config import Config
from weai.utils.json_codec import JSONCodec
from weai.utils.tool_schema_compaction import (
    DEFAULT_COMPACT_TOOL_SCHEMA_BYTES,
    compact_json_schema,
    compact_tool_description,
    extract_schema_property_names,
)

SEARCH_TOOL_NAME = 'search_tools'
CALL_TOOL_NAME = 'call_tool'
MANIFEST_DESCRIPTION_MAX_CHARS = 100
MAX_SEARCH_COUNT = 20
DEFAULT_SEARCH_COUNT = 5
MAX_SOURCE_LINE_CHARS = 220
MAX_SOURCE_LISTING_CHARS = 4_000
MAX_STICKY_PROMOTED_TOOLS = 8
MAX_STICKY_PROMOTED_CHARS = 16_000
STICKY_TOOL_DESCRIPTION_CHARS = 2_500
# Safety valve when an admin explicitly disables chat.tool_search.enable but attached
# tool schemas still threaten the 95,000-char request preparation budget.
AUTO_TOOL_SCHEMA_BUDGET_CHARS = 68_000
CORE_DIRECT_TOOLS = frozenset(
    {
        'ask_user',
        'read_agent_artifact',
        'outline_brain_list',
        'outline_brain_search',
        'outline_brain_read',
        'outline_brain_upsert',
    }
)
RESOURCE_SUMMARY_TOOLS = {
    'list_editable_documents',
    'start_document_summary_task',
    'get_document_task',
}
RESOURCE_DOCUMENT_TOOLS = RESOURCE_SUMMARY_TOOLS | {
    'ask_user', 'list_chat_files', 'view_file', 'grep_chat_files', 'display_file',
    'read_editable_document', 'search_editable_document', 'read_document_skill',
    'list_workspace_files', 'read_workspace_file', 'write_workspace_file',
    'edit_workspace_file', 'search_workspace_files', 'run_workspace_command',
    'run_workspace_subtasks', 'run_document_code', 'run_skill_script',
    'publish_document_output', 'propose_document_edit', 'read_agent_artifact',
    'cancel_document_task', 'resume_document_task',
}

_BUILTIN_SOURCE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('knowledge', ('knowledge',)),
    ('memory', ('memory', 'memories')),
    ('brain', ('outline_brain',)),
    ('chats', ('chat',)),
    ('tasks', ('task',)),
    ('notes', ('note',)),
    ('skills', ('skill',)),
    ('workspace', ('workspace', 'editable_document', 'document_')),
    ('web', ('web', 'fetch_url', 'search_web')),
    ('media', ('image', 'audio', 'video')),
)


def _resource_summary_tools_required(metadata: dict) -> bool:
    state = metadata.get('agent_task_state') or {}
    task_ids = state.get('resource_task_ids') or metadata.get('pending_resource_task_ids') or []
    return bool(
        metadata.get('resource_aware_files')
        and metadata.get('resource_execution_requested')
        and metadata.get('resource_context_mode') in {'FULL', 'HIERARCHICAL'}
        and state.get('requires_complete_coverage') is True
        and state.get('coverage_complete') is not True
        and state.get('status') not in {'blocked', 'cancelled'}
        and (
            state.get('status') != 'pending'
            or task_ids
            or state.get('reason') == 'resource_index_pending'
        )
        and len(metadata.get('resource_scope_ids') or []) == 1
        and (metadata.get('params') or {}).get('function_calling') != 'legacy'
    )


_MANIFEST_RE = re.compile(r'\n?<available_tools>\n.*?</available_tools>', re.DOTALL)


async def get_tool_search_config() -> dict | None:
    """Tool search settings, or None when the feature is off."""
    if not await Config.get('chat.tool_search.enable'):
        return None
    values = await Config.get_many(
        'chat.tool_search.defer_threshold',
        'chat.tool_search.always_loaded',
        'chat.tool_search.defer_builtin_tools',
    )
    return {
        'defer_threshold': values['chat.tool_search.defer_threshold'],
        'always_loaded': values['chat.tool_search.always_loaded'],
        'defer_builtin_tools': values['chat.tool_search.defer_builtin_tools'],
    }


def _resolve_tool_source(name: str, tool: dict) -> str:
    """Return a clean, connection-agnostic source label for any tool entry in ``tools_dict``."""
    tool_type = str(tool.get('type') or '').strip().lower()
    if tool_type == 'mcp':
        server_id = str(tool.get('mcp_server_id') or '').strip()
        if server_id:
            return server_id
        return name.split('_', 1)[0] if '_' in name else 'mcp'

    server = tool.get('server')
    if isinstance(server, dict):
        info = server.get('info') if isinstance(server.get('info'), dict) else {}
        label = (
            info.get('id')
            or info.get('name')
            or info.get('title')
            or server.get('name')
            or server.get('id')
        )
        if label:
            return str(label).strip()
    if tool_type == 'terminal':
        return 'terminal'
    if tool_type in {'external', 'direct'}:
        raw_id = str(tool.get('tool_id') or '').strip()
        if raw_id:
            return raw_id.removeprefix('server:')
        return tool_type

    raw_tool_id = str(tool.get('tool_id') or '').strip()
    if raw_tool_id and not raw_tool_id.startswith('builtin:'):
        return raw_tool_id.removeprefix('server:')

    lowered = name.lower()
    for group, keywords in _BUILTIN_SOURCE_RULES:
        if any(keyword in lowered for keyword in keywords):
            return group
    return 'utilities'


def _short_tool_label(name: str, source: str, tool: dict) -> str:
    """Strip redundant `<source>_` prefix when displaying a tool under its own source heading."""
    mcp_tool_name = tool.get('mcp_tool_name')
    if isinstance(mcp_tool_name, str) and mcp_tool_name.strip():
        return mcp_tool_name.strip()
    prefix = f'{source}_'
    if name.startswith(prefix) and len(name) > len(prefix):
        return name[len(prefix) :]
    return name


def build_tool_search_description(tools_dict: dict[str, dict], deferred: list[str]) -> str:
    """Build a Codex-style `search_tools` description listing active deferred tool sources."""
    grouped: OrderedDict[str, list[str]] = OrderedDict()
    for name in sorted(deferred):
        tool = tools_dict.get(name) or {}
        source = _resolve_tool_source(name, tool)
        grouped.setdefault(source, []).append(_short_tool_label(name, source, tool))

    # Show connected external/MCP sources first, then builtin capability groups alphabetically.
    builtin_groups = {group for group, _ in _BUILTIN_SOURCE_RULES} | {'utilities'}
    ordered_sources = sorted(grouped.keys(), key=lambda src: (src in builtin_groups, src.lower()))

    source_lines: list[str] = []
    used_chars = 0
    for source in ordered_sources:
        labels = grouped[source]
        count = len(labels)
        header = f'- {source} ({count} {"tool" if count == 1 else "tools"}): '
        preview_parts: list[str] = []
        preview_len = len(header)
        omitted = 0
        for idx, label in enumerate(labels):
            sep = ', ' if preview_parts else ''
            remaining_after = count - idx - 1
            suffix = f', +{remaining_after} more' if remaining_after > 0 else ''
            if preview_len + len(sep) + len(label) + len(suffix) > MAX_SOURCE_LINE_CHARS and preview_parts:
                omitted = count - idx
                break
            preview_parts.append(label)
            preview_len += len(sep) + len(label)
        line = header + ', '.join(preview_parts)
        if omitted:
            line += f', +{omitted} more'
        if used_chars + len(line) + 1 > MAX_SOURCE_LISTING_CHARS:
            remaining_sources = len(ordered_sources) - len(source_lines)
            source_lines.append(f'- (+{remaining_sources} more tool sources; query by keyword)')
            break
        source_lines.append(line)
        used_chars += len(line) + 1

    sources_block = '\n'.join(source_lines) if source_lines else 'None currently enabled.'
    return (
        '# Tool discovery\n\n'
        'Searches over deferred tool metadata with BM25 and returns compact definitions '
        f'(compacted parameters and bounded descriptions) for invocation via `{CALL_TOOL_NAME}`.\n\n'
        f'You have access to deferred tools from the following sources:\n{sources_block}\n\n'
        f'Call `{SEARCH_TOOL_NAME}` with keywords or exact tool name(s) (comma-separated for batch lookup) '
        f'before calling `{CALL_TOOL_NAME}(tool_name, params)`. Never tell the user a capability is unavailable '
        'without searching first.'
    )


def select_deferred_tools(
    tools_dict: dict[str, dict], config: dict, *, protected_names: set[str] | None = None
) -> list[str]:
    """Sorted names of tools whose schema exceeds the threshold and that are not protected/always-loaded."""
    patterns = config.get('always_loaded') or []
    defer_threshold = max(0, int(config.get('defer_threshold') or 0))
    defer_builtins = bool(config.get('defer_builtin_tools', True))
    protected = (protected_names or set()) | CORE_DIRECT_TOOLS
    return sorted(
        name
        for name, tool in tools_dict.items()
        if (defer_builtins or tool.get('type') != 'builtin')
        and name not in protected
        and not any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)
        and len(JSONCodec.dumps(tool.get('spec') or {})) > defer_threshold
    )


def select_schema_budget_deferred_tools(
    tools_dict: dict[str, dict],
    *,
    budget_chars: int = AUTO_TOOL_SCHEMA_BUDGET_CHARS,
    protected_names: set[str] | None = None,
) -> list[str]:
    """Fallback safety deferral if tool search is disabled yet inline schemas crowd the 95k char budget."""
    spec_sizes = {name: len(JSONCodec.dumps(tool.get('spec') or {})) for name, tool in tools_dict.items()}
    total_chars = sum(spec_sizes.values())
    if total_chars <= budget_chars:
        return []

    protected = (protected_names or set()) | CORE_DIRECT_TOOLS
    deferred: set[str] = set()

    for name in sorted(
        (n for n, tool in tools_dict.items() if tool.get('type') == 'builtin' and n not in protected),
        key=lambda n: (-spec_sizes[n], n),
    ):
        if total_chars <= budget_chars:
            break
        deferred.add(name)
        total_chars -= spec_sizes[name]

    if total_chars > budget_chars:
        for name in sorted(
            (n for n in tools_dict if n not in protected and n not in deferred),
            key=lambda n: (-spec_sizes[n], n),
        ):
            if total_chars <= budget_chars:
                break
            deferred.add(name)
            total_chars -= spec_sizes[name]

    return sorted(deferred)


def _truncate_description(description: str | None) -> str:
    text = ' '.join(str(description or '').split())
    if len(text) > MANIFEST_DESCRIPTION_MAX_CHARS:
        text = text[: MANIFEST_DESCRIPTION_MAX_CHARS - 1].rstrip() + '…'
    return text


def build_deferred_tools_manifest(tools_dict: dict[str, dict], deferred: list[str]) -> str:
    """Legacy helper retained for callers/tests inspecting XML manifest formatting."""
    entries = ''
    for name in deferred:
        description = _truncate_description(tools_dict[name].get('spec', {}).get('description'))
        entries += f'<tool>\n<name>{name}</name>\n<description>{description}</description>\n</tool>\n'

    return (
        '<available_tools>\n'
        'The following tools are available but their definitions are not loaded. '
        f'To use one, call `{SEARCH_TOOL_NAME}` with a short keyword query or the exact tool name to get its '
        f'definition, then use `{CALL_TOOL_NAME}` with `tool_name` set to its exact name and `params` set '
        'to a JSON-encoded object containing its arguments. Do not call deferred tools directly. '
        'For example: call_tool(tool_name="get_weather", params=\'{"city":"Dubai"}\'). '
        'Never tell the user a capability is unavailable without searching first.\n'
        f'{entries}</available_tools>'
    )


def _unwrap_executed_tool_name(name: str | None, arguments: object) -> str | None:
    if not isinstance(name, str) or not name.strip():
        return None
    tool_name = name.strip()
    if tool_name != CALL_TOOL_NAME:
        return tool_name
    parsed = arguments
    if isinstance(arguments, str):
        try:
            parsed = JSONCodec.loads(arguments)
        except Exception:
            return None
    if isinstance(parsed, dict):
        inner = parsed.get('tool_name')
        if isinstance(inner, str) and inner.strip():
            return inner.strip()
    return None


def extract_executed_tool_names(messages: list[dict] | None) -> list[str]:
    """Return unique tool names actually executed in prior turns, ordered MRU (most recent first)."""
    if not isinstance(messages, list):
        return []
    ignored = {SEARCH_TOOL_NAME, CALL_TOOL_NAME} | CORE_DIRECT_TOOLS
    seen: set[str] = set()
    ordered: list[str] = []

    def _record(candidate: str | None) -> None:
        if not candidate or candidate in ignored or candidate in seen:
            return
        seen.add(candidate)
        ordered.append(candidate)

    for message in reversed(messages):
        if not isinstance(message, dict) or message.get('role') != 'assistant':
            continue
        tool_calls = message.get('tool_calls')
        if isinstance(tool_calls, list):
            for call in reversed(tool_calls):
                if not isinstance(call, dict):
                    continue
                fn = call.get('function') if isinstance(call.get('function'), dict) else {}
                _record(_unwrap_executed_tool_name(fn.get('name'), fn.get('arguments')))
        output_items = message.get('output')
        if isinstance(output_items, list):
            for item in reversed(output_items):
                if not isinstance(item, dict) or item.get('type') != 'function_call':
                    continue
                _record(_unwrap_executed_tool_name(item.get('name'), item.get('arguments')))
    return ordered


def promote_sticky_tools(
    form_data: dict,
    tools_dict: dict[str, dict],
    deferred: list[str],
    *,
    max_tools: int = MAX_STICKY_PROMOTED_TOOLS,
    max_chars: int = MAX_STICKY_PROMOTED_CHARS,
) -> tuple[list[str], list[str]]:
    """Promote previously executed deferred tools directly into the turn's tool list with compacted specs."""
    if not deferred or max_tools <= 0 or max_chars <= 0:
        return [], list(deferred)
    deferred_set = set(deferred)
    candidates = [name for name in extract_executed_tool_names(form_data.get('messages')) if name in deferred_set]
    if not candidates:
        return [], list(deferred)

    promoted: list[str] = []
    used_chars = 0
    for name in candidates:
        if len(promoted) >= max_tools:
            break
        tool = tools_dict.get(name)
        if not isinstance(tool, dict):
            continue
        spec = tool.get('spec') or {}
        bounded_desc, _ = compact_tool_description(
            spec.get('description'),
            max_chars=STICKY_TOOL_DESCRIPTION_CHARS,
        )
        compact_spec = {
            **spec,
            'description': bounded_desc,
            'parameters': compact_json_schema(
                spec.get('parameters'),
                max_bytes=DEFAULT_COMPACT_TOOL_SCHEMA_BYTES,
            ),
        }
        entry_chars = len(JSONCodec.dumps(compact_spec, ensure_ascii=False))
        if used_chars + entry_chars > max_chars:
            continue
        # Copy the tool dict so we never mutate cached MCP tool_specs in place.
        tools_dict[name] = {**tool, 'spec': compact_spec}
        promoted.append(name)
        used_chars += entry_chars

    if not promoted:
        return [], list(deferred)
    promoted_set = set(promoted)
    remaining = [name for name in deferred if name not in promoted_set]
    return promoted, remaining


async def apply_tool_search(
    form_data: dict, metadata: dict, tools_dict: dict[str, dict], extra_tools: list[dict] | None = None
) -> set[str]:
    """Expose Codex-style `search_tools` + `call_tool` when tools are deferred; return omitted tool names."""
    names = set(tools_dict) | {(tool.get('function') or tool).get('name') for tool in extra_tools or []}
    already_present = bool(names.intersection({SEARCH_TOOL_NAME, CALL_TOOL_NAME}))
    config = None if already_present else await get_tool_search_config()
    active_document_task = bool(
        metadata.get('resource_aware_files') and metadata.get('resource_execution_requested')
    )
    budget_deferral = (
        not config
        and not already_present
        and active_document_task
        and len(JSONCodec.dumps([tool.get('spec') or {} for tool in tools_dict.values()]))
        > max(12_000, int(metadata.get('resource_file_context_char_budget') or 6000) * 2)
    )
    if budget_deferral:
        config = {'defer_threshold': 0, 'always_loaded': [], 'defer_builtin_tools': True}

    summary_phase = metadata.get('resource_summary_task_phase')
    protected_names = (
        set(RESOURCE_SUMMARY_TOOLS)
        if _resource_summary_tools_required(metadata)
        or (metadata.get('resource_summary_task_required') and summary_phase in {'list', 'start', 'status'})
        else set()
    )
    if active_document_task:
        protected_names = protected_names | RESOURCE_DOCUMENT_TOOLS

    if config:
        deferred = select_deferred_tools(tools_dict, config, protected_names=protected_names)
    elif not already_present:
        deferred = select_schema_budget_deferred_tools(tools_dict, protected_names=protected_names)
    else:
        deferred = []
    if not deferred:
        return set()

    promoted, deferred = promote_sticky_tools(form_data, tools_dict, deferred)
    if promoted:
        metadata['sticky_promoted_tools'] = promoted
    if not deferred:
        return set()

    from weai.tools.tool_discovery import search_tools
    from weai.utils.tools.schema_compiler import (
        get_async_tool_function_and_apply_extra_params,
        get_builtin_function_introspection,
        get_builtin_tool_spec,
    )

    metadata['deferred_tools'] = deferred
    user_payload = {'id': metadata.get('user_id')} if metadata.get('user_id') else None
    search_spec = dict(get_builtin_tool_spec(search_tools))
    search_spec['description'] = build_tool_search_description(tools_dict, deferred)

    tools_dict[SEARCH_TOOL_NAME] = {
        'tool_id': f'builtin:{SEARCH_TOOL_NAME}',
        'callable': await get_async_tool_function_and_apply_extra_params(
            search_tools,
            {'__metadata__': metadata, '__user__': user_payload},
            get_builtin_function_introspection(search_tools),
        ),
        'spec': search_spec,
        'type': 'builtin',
    }
    # Middleware resolves this before approvals and execution, preserving the target tool's behavior.
    tools_dict[CALL_TOOL_NAME] = {
        'tool_id': f'builtin:{CALL_TOOL_NAME}',
        'type': 'builtin',
        'spec': {
            'name': CALL_TOOL_NAME,
            'description': (
                'Invoke a deferred tool found by search_tools. Pass its exact name as tool_name and encode '
                'its arguments as a JSON object string in params. Use "{}" for a tool without arguments.'
            ),
            'parameters': {
                'type': 'object',
                'properties': {
                    'tool_name': {'type': 'string', 'description': 'Exact tool name returned by search_tools.'},
                    'params': {'type': 'string', 'description': 'JSON-encoded object of arguments for the tool.'},
                },
                'required': ['tool_name', 'params'],
                'additionalProperties': False,
            },
        },
    }
    return set(deferred)


def resolve_tool_call(tool_call: dict, tools: dict[str, dict]) -> str | None:
    """Unwrap our dispatcher in place, retaining the provider call for history replay. Never execute here."""
    function = tool_call.get('function', {})
    if (
        function.get('name') != CALL_TOOL_NAME
        or tools.get(CALL_TOOL_NAME, {}).get('tool_id') != f'builtin:{CALL_TOOL_NAME}'
    ):
        return None

    try:
        arguments = JSONCodec.loads(function.get('arguments', ''))
        if not isinstance(arguments, dict) or set(arguments) != {'tool_name', 'params'}:
            raise ValueError('call_tool requires tool_name and params.')
        name = arguments['tool_name']
        if not isinstance(name, str) or not name.strip():
            raise ValueError('tool_name must be a non-empty string.')
        if name in {SEARCH_TOOL_NAME, CALL_TOOL_NAME}:
            raise ValueError('call_tool cannot invoke search_tools or itself.')
        if name not in tools:
            raise ValueError(f'Tool "{name}" is not available. Search for an available tool.')
        if not isinstance(arguments['params'], str):
            raise ValueError('params must be a JSON-encoded object string.')
        params = JSONCodec.loads(arguments['params'])
        if not isinstance(params, dict):
            raise ValueError('params must decode to a JSON object.')
    except (TypeError, ValueError) as error:
        return f'Error: {error}'

    tool_call['provider_function'] = dict(function)
    tool_call['function'] = {'name': name, 'arguments': JSONCodec.dumps(params)}
    return None


def strip_deferred_tools_manifest(system_prompt: str | None) -> str | None:
    """Remove any legacy `<available_tools>` manifest from a reused system prompt."""
    return _MANIFEST_RE.sub('', system_prompt) if system_prompt else system_prompt


# Letters, digits and combining marks, so vowel signs in scripts like Devanagari stay attached to their word.
_WORD_RE = regex.compile(r'[\p{L}\p{N}\p{M}]+')
_CAMEL_RE = re.compile(r'(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])')
# Scripts written without spaces between words: Han, Hiragana, Katakana and Hangul.
_CJK_RE = re.compile(r'([\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]+)')


def tokenize(text: str | None) -> list[str]:
    """Lowercase word tokens split on camelCase boundaries, with CJK runs split into character bigrams."""
    tokens = []
    for word in _WORD_RE.findall(unicodedata.normalize('NFKC', text or '')):
        for part in _CAMEL_RE.split(word):
            for chunk in _CJK_RE.split(part.casefold()):
                if _CJK_RE.fullmatch(chunk):
                    tokens.extend([chunk[i : i + 2] for i in range(len(chunk) - 1)] or [chunk])
                elif chunk:
                    tokens.append(chunk)
    return tokens


def _document_text(name: str, spec: dict, tool: dict | None = None) -> str:
    parts = [name, name.replace('_', ' '), str(spec.get('description') or '')]
    if isinstance(tool, dict):
        source = _resolve_tool_source(name, tool)
        parts.extend([source, source.replace('-', ' ').replace('_', ' ')])
        mcp_tool_name = tool.get('mcp_tool_name')
        if isinstance(mcp_tool_name, str) and mcp_tool_name:
            parts.extend([mcp_tool_name, mcp_tool_name.replace('_', ' ')])
    parts.extend(extract_schema_property_names(spec.get('parameters')))
    return ' '.join(part for part in parts if part)


def search_deferred_tools(
    query: str,
    candidates: dict[str, dict],
    count: int = DEFAULT_SEARCH_COUNT,
    *,
    tool_meta: dict[str, dict] | None = None,
) -> list[str]:
    """Rank candidate tools (name -> spec) against the query; exact tool names win outright."""
    from rank_bm25 import BM25Okapi

    limit = max(1, min(count, MAX_SEARCH_COUNT))
    query = (query or '').strip()
    if not candidates or not query:
        return []
    if query in candidates:
        return [query]

    # Support comma-separated batch exact tool lookups (e.g. "google-docs_read_doc, google-docs_update_doc").
    if ',' in query:
        requested = [part.strip() for part in query.split(',') if part.strip()]
        exact_matches = list(dict.fromkeys(name for name in requested if name in candidates))
        if exact_matches and len(exact_matches) == len(requested):
            return exact_matches[:limit]

    query_tokens = tokenize(query)
    if not query_tokens:
        return []

    names = list(candidates)
    documents = [
        tokenize(_document_text(name, candidates[name], (tool_meta or {}).get(name))) or ['_']
        for name in names
    ]
    # BM25 IDF is zero for a term found in half the corpus, common with small tool sets,
    # so raw token overlap keeps every matching term rankable.
    bm25 = BM25Okapi(documents).get_scores(query_tokens)
    scores = {
        name: max(0.0, float(bm25[index])) + len(set(query_tokens) & set(documents[index]))
        for index, name in enumerate(names)
    }

    ranked = sorted((name for name in names if scores[name] > 0), key=lambda name: (-scores[name], name))
    return ranked[:limit]
