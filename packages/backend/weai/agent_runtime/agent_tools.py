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
    from .tools import (
        cancel_document_task, edit_workspace_file, get_document_task, list_editable_documents,
        list_workspace_files, propose_document_edit, publish_document_output, read_document_skill,
        read_editable_document, read_workspace_file, resume_document_task, run_document_code,
        run_skill_script, run_workspace_command, run_workspace_subtasks, search_editable_document,
        search_workspace_files, start_document_summary_task, write_workspace_file,
    )

    from weai.tools.builtin import render_a2ui

    registry = (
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
    )
    return [entry.handler for entry in registry]
