"""Explicit registry for Agent Runtime tools exposed through WeAI's tool loop."""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class AgentTool:
    handler: Callable
    permission: str
    mutates: bool = False
    requires_preview: bool = False


def get_agent_tools() -> list[Callable]:
    """Return registered handlers; handlers retain WeAI's user context and checks."""
    from .tools.document_read import (
        list_editable_documents,
        read_editable_document,
        search_editable_document,
    )
    from .tools.document_tasks import (
        cancel_document_task,
        get_document_task,
        propose_document_edit,
        resume_document_task,
        start_document_summary_task,
    )
    from .tools.publish import publish_document_output
    from .tools.workspace_exec import (
        read_document_skill,
        run_document_code,
        run_skill_script,
        run_workspace_command,
    )
    from .tools.workspace_fs import (
        edit_workspace_file,
        list_workspace_files,
        read_workspace_file,
        run_workspace_subtasks,
        search_workspace_files,
        write_workspace_file,
    )

    from weai.integrations.outline_brain import (
        OUTLINE_BRAIN_READONLY_TOOL_NAMES,
        get_outline_brain_tools,
    )
    from weai.tools.file_view_tools import render_a2ui

    registry = [
        AgentTool(render_a2ui, permission='documents.read'),
        AgentTool(list_editable_documents, permission='documents.read'),
        AgentTool(read_editable_document, permission='documents.read'),
        AgentTool(search_editable_document, permission='documents.read'),
        AgentTool(start_document_summary_task, permission='documents.read'),
        AgentTool(get_document_task, permission='documents.read'),
        AgentTool(cancel_document_task, permission='documents.read'),
        AgentTool(resume_document_task, permission='documents.read'),
        AgentTool(read_document_skill, permission='documents.read'),
        AgentTool(list_workspace_files, permission='documents.read'),
        AgentTool(read_workspace_file, permission='documents.read'),
        AgentTool(search_workspace_files, permission='documents.read'),
        AgentTool(write_workspace_file, permission='documents.write', mutates=True),
        AgentTool(edit_workspace_file, permission='documents.write', mutates=True),
        AgentTool(run_workspace_command, permission='documents.write', mutates=True),
        AgentTool(run_workspace_subtasks, permission='documents.write', mutates=True),
        AgentTool(run_document_code, permission='documents.write', mutates=True),
        AgentTool(run_skill_script, permission='documents.write', mutates=True),
        AgentTool(publish_document_output, permission='documents.write', mutates=True, requires_preview=True),
        AgentTool(propose_document_edit, permission='documents.write', mutates=True, requires_preview=True),
    ]
    for fn in get_outline_brain_tools():
        is_readonly = fn.__name__ in OUTLINE_BRAIN_READONLY_TOOL_NAMES
        registry.append(
            AgentTool(
                fn,
                permission='documents.read' if is_readonly else 'documents.write',
                mutates=not is_readonly,
                requires_preview=False,
            )
        )
    return [entry.handler for entry in registry]
