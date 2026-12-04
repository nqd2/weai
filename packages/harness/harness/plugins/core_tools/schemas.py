from __future__ import annotations

from typing import Any

from harness.plugins.core_tools.handlers import _CoreToolHandlers
from harness.seams.tools import ToolDefinition


def _tool_specs(h: _CoreToolHandlers) -> tuple[tuple[ToolDefinition, Any], ...]:
    return (
        (
            ToolDefinition(
                name='read_file',
                description='Read UTF-8 text from a workspace file.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'path': {'type': 'string'},
                        'offset': {'type': 'integer', 'minimum': 0},
                        'limit': {'type': 'integer', 'minimum': 1},
                    },
                    'required': ['path'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.read_file,
        ),
        (
            ToolDefinition(
                name='write_file',
                description='Create or overwrite a workspace file.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'path': {'type': 'string'}, 'content': {'type': 'string'}},
                    'required': ['path', 'content'],
                },
                read_only=False,
                idempotent=True,
            ),
            h.write_file,
        ),
        (
            ToolDefinition(
                name='edit_file',
                description='Surgically replace text in a workspace file and return a unified diff.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'path': {'type': 'string'},
                        'old_text': {'type': 'string'},
                        'new_text': {'type': 'string'},
                        'replace_all': {'type': 'boolean'},
                    },
                    'required': ['path', 'old_text', 'new_text'],
                },
                read_only=False,
                idempotent=False,
            ),
            h.edit_file,
        ),
        (
            ToolDefinition(
                name='glob_files',
                description='Find workspace files matching a glob pattern.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'pattern': {'type': 'string'}, 'path': {'type': 'string'}},
                    'required': ['pattern'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.glob_files,
        ),
        (
            ToolDefinition(
                name='grep_files',
                description='Search workspace files using a regex pattern.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'pattern': {'type': 'string'},
                        'path': {'type': 'string'},
                        'glob_filter': {'type': 'string'},
                        'max_matches': {'type': 'integer', 'minimum': 1},
                    },
                    'required': ['pattern'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.grep_files,
        ),
        (
            ToolDefinition(
                name='run_shell',
                description='Execute a bounded shell command in the workspace.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'command': {'type': 'string'}, 'cwd': {'type': 'string'}},
                    'required': ['command'],
                },
                read_only=False,
                idempotent=False,
            ),
            h.run_shell,
        ),
        (
            ToolDefinition(
                name='manage_background_task',
                description='Spawn, poll, or kill a tracked background shell task.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'action': {'type': 'string', 'enum': ['spawn', 'poll', 'kill']},
                        'command': {'type': 'string'},
                        'cwd': {'type': 'string'},
                        'process_id': {'type': 'string'},
                    },
                    'required': ['action'],
                },
                read_only=False,
                idempotent=False,
            ),
            h.manage_background_task,
        ),
        (
            ToolDefinition(
                name='read_artifact',
                description='Read a bounded UTF-8 excerpt from an owner-scoped artifact.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'artifact_id': {'type': 'string'},
                        'offset': {'type': 'integer', 'minimum': 0},
                        'limit': {'type': 'integer', 'minimum': 1},
                    },
                    'required': ['artifact_id'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.read_artifact,
        ),
        (
            ToolDefinition(
                name='web_search',
                description='Search the web using DuckDuckGo (ddgs).',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'query': {'type': 'string'},
                        'max_results': {'type': 'integer', 'minimum': 1, 'maximum': 20},
                    },
                    'required': ['query'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.web_search,
        ),
        (
            ToolDefinition(
                name='web_fetch',
                description='Fetch and extract readable text from a public HTTP(S) URL with SSRF protection.',
                parameters_schema={
                    'type': 'object',
                    'properties': {'url': {'type': 'string'}},
                    'required': ['url'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.web_fetch,
        ),
        (
            ToolDefinition(
                name='ask_user',
                description='Pause execution and ask the user a clarifying question.',
                parameters_schema={
                    'type': 'object',
                    'properties': {
                        'question': {'type': 'string'},
                        'options': {'type': 'array', 'items': {'type': 'string'}},
                    },
                    'required': ['question'],
                },
                read_only=True,
                idempotent=True,
            ),
            h.ask_user,
        ),
    )
