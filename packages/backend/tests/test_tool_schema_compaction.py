"""Regression tests for Codex-style 4-pass JSON Schema compaction and description bounding."""

from weai.utils.json_codec import JSONCodec
from weai.utils.tool_schema_compaction import (
    DEFAULT_COMPACT_TOOL_SCHEMA_BYTES,
    MAX_SEARCH_TOOL_DESCRIPTION_CHARS,
    compact_json_schema,
    compact_tool_description,
    extract_operation_headings,
    extract_schema_property_names,
    summarize_tool_spec,
)


def test_compact_json_schema_preserves_small_schema_without_mutating_input():
    original = {
        'type': 'object',
        'properties': {
            'fileId': {'type': 'string', 'description': 'Exact file ID'},
        },
        'required': ['fileId'],
    }
    compacted = compact_json_schema(original, max_bytes=DEFAULT_COMPACT_TOOL_SCHEMA_BYTES)
    assert compacted == original
    assert compacted is not original


def test_compact_json_schema_stops_early_after_stripping_descriptions():
    schema = {
        'type': 'object',
        'properties': {
            f'field_{i}': {'type': 'string', 'description': 'Long explanation ' * 25}
            for i in range(15)
        },
        'required': ['field_0'],
    }
    compacted = compact_json_schema(schema, max_bytes=5_000)
    assert len(JSONCodec.dumps(compacted).encode('utf-8')) <= 5_000
    assert 'field_0' in compacted['properties']
    assert 'description' not in compacted['properties']['field_0']
    # Original schema must not be mutated.
    assert 'description' in schema['properties']['field_0']


def test_compact_json_schema_drops_defs_collapses_deep_objects_and_prunes_compositions():
    schema = {
        'type': 'object',
        '$defs': {
            'HugeDef': {
                'type': 'object',
                'properties': {f'k_{i}': {'type': 'string'} for i in range(120)},
            }
        },
        'properties': {
            'refField': {'$ref': '#/$defs/HugeDef'},
            'deepField': {
                'type': 'object',
                'properties': {
                    'level2': {
                        'type': 'object',
                        'properties': {
                            'level3': {
                                'type': 'object',
                                'properties': {f'nested_{i}': {'type': 'string'} for i in range(80)},
                            }
                        },
                    }
                },
            },
            'unionField': {
                'anyOf': [
                    {'type': 'object', 'properties': {f'u_{i}': {'type': 'string'} for i in range(60)}}
                    for _ in range(4)
                ]
            },
        },
        'required': ['refField'],
    }

    compacted = compact_json_schema(schema, max_bytes=1_000)
    assert '$defs' not in compacted
    assert compacted['properties']['refField'] == {}
    assert compacted['properties']['unionField'] == {}
    assert compacted['required'] == ['refField']
    assert len(JSONCodec.dumps(compacted).encode('utf-8')) <= 1_000


def test_compact_tool_description_keeps_head_extracts_operations_and_links_artifact():
    short_desc, truncated_short = compact_tool_description('Simple tool description')
    assert short_desc == 'Simple tool description'
    assert truncated_short is False

    head_block = 'Updates a document.\n- `replaceAllText`: Replaces matching text.\n' + ('detail line\n' * 800)
    tail_block = (
        '- `insertText`: Inserts text at a location.\n'
        '- `deleteContentRange`: Deletes a range.\n'
        '### Table Operations\n'
        '- `mergeTableCells`: Merges cells.\n'
    )
    long_desc = head_block + tail_block
    assert len(long_desc) > MAX_SEARCH_TOOL_DESCRIPTION_CHARS

    bounded, truncated = compact_tool_description(
        long_desc,
        max_chars=MAX_SEARCH_TOOL_DESCRIPTION_CHARS,
        artifact_id='art-desc-1',
    )
    assert truncated is True
    assert 'replaceAllText' in bounded
    assert 'Remaining operations/sections:' in bounded
    assert 'insertText' in bounded
    assert 'deleteContentRange' in bounded
    assert 'mergeTableCells' in bounded
    assert 'artifact_id=art-desc-1' in bounded
    assert 'read_agent_artifact' in bounded
    assert len(bounded) < len(long_desc)


def test_extract_operation_headings_and_schema_property_names():
    headings = extract_operation_headings('- `createIssue`: New issue\n* `updateIssue`: Edit\n## Webhooks\n- `createIssue`: dup')
    assert headings == ['createIssue', 'updateIssue', 'Webhooks']

    props = extract_schema_property_names(
        {
            'type': 'object',
            'properties': {
                'documentId': {'type': 'string'},
                'requests': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {'replaceAllText': {'type': 'object'}},
                    },
                },
            },
        }
    )
    assert props == ['documentId', 'requests', 'replaceAllText']


def test_summarize_tool_spec_keeps_compact_surface_and_artifact_hint():
    summary = summarize_tool_spec(
        {
            'name': 'google-docs_update_doc',
            'description': 'Updates a Google Doc via batchUpdate.\n' + ('long manual ' * 500),
            'parameters': {
                'type': 'object',
                'properties': {
                    'documentId': {'type': 'string', 'description': 'Long doc id description'},
                    'requests': {'type': 'array', 'description': 'Long requests description'},
                },
                'required': ['documentId', 'requests'],
            },
        },
        artifact_id='art-99',
    )
    assert summary['name'] == 'google-docs_update_doc'
    assert summary['compact_summary'] is True
    assert 'artifact_id="art-99"' in summary['description']
    assert summary['parameters'] == {
        'type': 'object',
        'properties': {'documentId': {'type': 'string'}, 'requests': {'type': 'array'}},
        'required': ['documentId', 'requests'],
    }
