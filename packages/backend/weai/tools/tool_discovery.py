from __future__ import annotations

import logging

from fastapi import Request

from weai.utils.json_codec import JSONCodec

log = logging.getLogger(__name__)


async def search_tools(
    query: str,
    count: int = 5,
    __metadata__: dict = None,
    __user__: dict = None,
) -> str:
    """
    Search deferred tools from any connected source and return compact definitions.
    Pass keywords or exact tool name(s) (comma-separated for batch lookup).
    Invoke a result with call_tool(tool_name, params), where params is a JSON-encoded object
    matching the tool's parameters. Do not call deferred tools directly by name.

    :param query: Keywords describing the capability you need (e.g. "update document"), or exact tool name(s)
    :param count: Maximum number of results to return (default: 5, max: 20)
    :return: JSON with compact definitions of the matching tools for invocation via call_tool
    """
    from weai.utils.tool_schema_compaction import (
        DEFAULT_COMPACT_TOOL_SCHEMA_BYTES,
        MAX_SEARCH_TOOL_DESCRIPTION_CHARS,
        MAX_SEARCH_TOOLS_RESPONSE_CHARS,
        compact_json_schema,
        compact_tool_description,
        summarize_tool_spec,
    )
    from weai.utils.tool_search import search_deferred_tools

    metadata = __metadata__ if isinstance(__metadata__, dict) else {}
    tools = metadata.get('tools') or {}
    deferred_names = metadata.get('deferred_tools') or []
    candidates = {name: tools[name]['spec'] for name in deferred_names if name in tools}
    matches = search_deferred_tools(query, candidates, count, tool_meta=tools)
    if not matches:
        return JSONCodec.dumps(
            {'tools': [], 'message': 'No matching tools found. Try different keywords or the exact tool name.'}
        )

    owner_id = (__user__ or {}).get('id') or metadata.get('user_id')
    session_id = metadata.get('agent_session_id')
    turn_id = metadata.get('agent_turn_id')
    loaded_raw = metadata.get('_search_tools_returned')
    loaded_list: list[str] = list(loaded_raw) if isinstance(loaded_raw, list) else []
    loaded_set: set[str] = set(loaded_list)
    exact_single_query = (query or '').strip()

    results = []
    omitted_names: list[str] = []
    used_chars = len('{"tools":[]}')

    for name in matches:
        spec = candidates[name] or {}
        if name in loaded_set and exact_single_query != name:
            stub = {
                'name': name,
                'already_loaded': True,
                'note': 'Full definition was already returned earlier in this turn; invoke directly via call_tool.',
            }
            stub_chars = len(JSONCodec.dumps(stub, ensure_ascii=False)) + 1
            if not results or used_chars + stub_chars <= MAX_SEARCH_TOOLS_RESPONSE_CHARS:
                results.append(stub)
                used_chars += stub_chars
            else:
                omitted_names.append(name)
            continue

        raw_description = str(spec.get('description') or '')
        artifact_id = None
        if len(raw_description) > MAX_SEARCH_TOOL_DESCRIPTION_CHARS and owner_id:
            try:
                from weai.agent_runtime.runtime import AgentRuntime

                artifact = await AgentRuntime.configured().artifact_store.put(
                    str(owner_id),
                    f'tool-spec-{name}',
                    raw_description.encode('utf-8'),
                    'text/markdown; charset=utf-8',
                    session_id=session_id,
                    turn_id=turn_id,
                    metadata={'kind': 'tool_description', 'tool_name': name},
                )
                artifact_id = artifact.id
            except Exception:
                artifact_id = None

        bounded_description, _ = compact_tool_description(
            raw_description,
            max_chars=MAX_SEARCH_TOOL_DESCRIPTION_CHARS,
            artifact_id=artifact_id,
        )
        compact_spec = {
            **spec,
            'description': bounded_description,
            'parameters': compact_json_schema(
                spec.get('parameters'),
                max_bytes=DEFAULT_COMPACT_TOOL_SCHEMA_BYTES,
            ),
        }
        entry_chars = len(JSONCodec.dumps(compact_spec, ensure_ascii=False)) + 1
        if not results or used_chars + entry_chars <= MAX_SEARCH_TOOLS_RESPONSE_CHARS:
            results.append(compact_spec)
            used_chars += entry_chars
            if name not in loaded_set:
                loaded_set.add(name)
                loaded_list.append(name)
            continue

        summary_spec = summarize_tool_spec(spec, artifact_id=artifact_id)
        summary_chars = len(JSONCodec.dumps(summary_spec, ensure_ascii=False)) + 1
        if used_chars + summary_chars <= MAX_SEARCH_TOOLS_RESPONSE_CHARS:
            results.append(summary_spec)
            used_chars += summary_chars
        else:
            omitted_names.append(name)

    if isinstance(__metadata__, dict):
        __metadata__['_search_tools_returned'] = loaded_list

    payload: dict = {'tools': results}
    if omitted_names:
        payload['omitted_tools'] = omitted_names
        payload['note'] = 'Additional matches were omitted to stay within context budget; pass exact tool name(s) if needed.'
    return JSONCodec.dumps(payload, ensure_ascii=False)
