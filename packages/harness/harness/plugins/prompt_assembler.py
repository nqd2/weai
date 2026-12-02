"""Composable system prompt assembler and early agent/pre-step waterfall plugin."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness.seams.execution import FILESYSTEM_SERVICE, ExecutionPolicy, FilesystemService
from harness.seams.prompt import PROMPT_SERVICE, PromptAssembly, PromptSection, PromptService
from harness.seams.types import ChatMessage

if TYPE_CHECKING:
    from harness.kernel.context import Context

_VAR_RE = re.compile(r'\{\{([a-zA-Z0-9_]+)\}\}')
_INSTRUCTION_FILES: tuple[str, ...] = ('AGENTS.md', 'CLAUDE.md')
_DEFAULT_MAX_INSTRUCTION_CHARS = 12_000


@dataclass(frozen=True, slots=True)
class PromptAssemblerConfig:
    """Configuration for PromptAssemblerPlugin."""

    include_workspace_rules: bool = True
    workspace_root: str | None = None
    instruction_files: tuple[str, ...] = _INSTRUCTION_FILES
    max_instruction_chars: int = _DEFAULT_MAX_INSTRUCTION_CHARS
    base_identity: str = (
        'You are a disciplined software engineering agent running inside the mini-hermes harness. '
        'Inspect files and command outputs directly, never fabricate results, respect workspace and approval '
        'boundaries, and keep responses concise and accurate.'
    )
    mode_guidance: str = (
        'Execution mode: {{execution_mode}}. '
        'Prefer read-only inspection before editing, use surgical edits when modifying files, '
        'and use read_artifact to inspect truncated tool outputs.'
    )


def _resolve_config(config: Any) -> PromptAssemblerConfig:
    if config is None:
        return PromptAssemblerConfig()
    if isinstance(config, PromptAssemblerConfig):
        return config
    if isinstance(config, Mapping):
        raw_files = config.get('instruction_files')
        instruction_files = tuple(str(f) for f in raw_files) if raw_files is not None else _INSTRUCTION_FILES
        return PromptAssemblerConfig(
            include_workspace_rules=bool(config.get('include_workspace_rules', True)),
            workspace_root=str(config['workspace_root']) if config.get('workspace_root') is not None else None,
            instruction_files=instruction_files,
            max_instruction_chars=int(config.get('max_instruction_chars', _DEFAULT_MAX_INSTRUCTION_CHARS)),
            base_identity=str(config.get('base_identity', PromptAssemblerConfig.base_identity)),
            mode_guidance=str(config.get('mode_guidance', PromptAssemblerConfig.mode_guidance)),
        )
    raise TypeError(f'Unsupported PromptAssemblerPlugin config: {type(config).__name__}')


def _render_template(template: str, variables: Mapping[str, Any]) -> str:
    if not variables:
        return template

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in variables and variables[key] is not None:
            return str(variables[key])
        return match.group(0)

    return _VAR_RE.sub(_replace, template)


async def _discover_via_fs(
    fs: FilesystemService,
    files: tuple[str, ...],
    max_chars: int,
    policy: ExecutionPolicy | None = None,
) -> str:
    chunks: list[str] = []
    for filename in files:
        try:
            stat = await fs.stat(filename, policy=policy)
            if stat is None or stat.is_dir:
                continue
            text = (await fs.read(filename, policy=policy)).strip()
        except Exception:
            continue
        if not text:
            continue
        if len(text) > max_chars:
            text = f'{text[:max_chars]}\n... [truncated {filename}]'
        chunks.append(f'### {filename}\n{text}')
    return '\n\n'.join(chunks)


def _discover_from_root(root: str, files: tuple[str, ...], max_chars: int) -> str:
    base = Path(root)
    chunks: list[str] = []
    for filename in files:
        target = base / filename
        if not target.is_file() or target.is_symlink():
            continue
        try:
            text = target.read_text(encoding='utf-8', errors='replace').strip()
        except OSError:
            continue
        if not text:
            continue
        if len(text) > max_chars:
            text = f'{text[:max_chars]}\n... [truncated {filename}]'
        chunks.append(f'### {filename}\n{text}')
    return '\n\n'.join(chunks)


class DefaultPromptService:
    """Deterministic priority-ordered PromptService."""

    def __init__(self) -> None:
        self._sections: dict[str, PromptSection] = {}

    def register_section(self, section: PromptSection) -> Callable[[], None]:
        """Register or replace a prompt section and return a disposer."""
        self._sections[section.section_id] = section

        def _dispose() -> None:
            current = self._sections.get(section.section_id)
            if current is section:
                self._sections.pop(section.section_id, None)

        return _dispose

    def remove_section(self, section_id: str) -> bool:
        """Remove a registered prompt section by ID."""
        return self._sections.pop(section_id, None) is not None

    def list_sections(self) -> tuple[PromptSection, ...]:
        """Return ordered prompt sections sorted by (priority, section_id)."""
        return tuple(sorted(self._sections.values(), key=lambda s: (s.priority, s.section_id)))

    def assemble(self, variables: Mapping[str, Any] | None = None) -> PromptAssembly:
        """Render and concatenate registered sections into a system prompt."""
        merged_vars: dict[str, Any] = {'execution_mode': 'read-only'}
        if variables:
            merged_vars.update(variables)
        ordered = self.list_sections()
        rendered_sections: list[PromptSection] = []
        blocks: list[str] = []
        for sec in ordered:
            rendered_content = _render_template(sec.content, merged_vars).strip()
            if not rendered_content:
                continue
            rendered_sec = PromptSection(
                section_id=sec.section_id,
                title=sec.title,
                content=rendered_content,
                priority=sec.priority,
                required=sec.required,
            )
            rendered_sections.append(rendered_sec)
            blocks.append(f'## {sec.title}\n{rendered_content}' if sec.title else rendered_content)

        system_prompt = '\n\n'.join(blocks)
        return PromptAssembly(
            system_prompt=system_prompt,
            sections=tuple(rendered_sections),
            total_chars=len(system_prompt),
            metadata={'section_ids': tuple(s.section_id for s in rendered_sections)},
        )


def _upsert_system_message(messages: list[ChatMessage], system_prompt: str, total_chars: int) -> list[ChatMessage]:
    if not system_prompt:
        return messages
    sys_msg = ChatMessage(
        role='system',
        content=system_prompt,
        metadata={'source': 'prompt_assembler', 'total_chars': total_chars},
    )
    updated = [
        msg for msg in messages if not (msg.role == 'system' and msg.metadata.get('source') == 'prompt_assembler')
    ]
    updated.insert(0, sys_msg)
    return updated


class PromptAssemblerPlugin:
    """Plugin providing PROMPT_SERVICE and early agent/pre-step prompt assembly."""

    name: str = 'prompt-assembler'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = (FILESYSTEM_SERVICE,)
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount DefaultPromptService, register core sections, and hook agent/pre-step."""
        resolved = _resolve_config(config)
        service = DefaultPromptService()

        service.register_section(
            PromptSection(
                section_id='base_identity',
                title='System Identity',
                content=resolved.base_identity,
                priority=10,
                required=True,
            )
        )
        service.register_section(
            PromptSection(
                section_id='mode_guidance',
                title='Execution Guidance',
                content=resolved.mode_guidance,
                priority=50,
                required=True,
            )
        )

        if resolved.include_workspace_rules:
            await self._register_workspace_section(ctx, service, resolved)

        ctx.provide(PROMPT_SERVICE, service)
        ctx.events.on(
            'agent/pre-step',
            lambda payload, nxt: self._on_pre_step(ctx, service, resolved, payload, nxt),
            priority=-100,
        )

    async def _register_workspace_section(
        self,
        ctx: Context,
        service: DefaultPromptService,
        resolved: PromptAssemblerConfig,
        policy: ExecutionPolicy | None = None,
    ) -> None:
        fs = ctx.try_get(FILESYSTEM_SERVICE)
        discovered = ''
        if fs is not None:
            discovered = await _discover_via_fs(
                fs,
                resolved.instruction_files,
                resolved.max_instruction_chars,
                policy=policy,
            )
        elif resolved.workspace_root or ctx.workspace:
            root = resolved.workspace_root or str(ctx.workspace)
            discovered = _discover_from_root(root, resolved.instruction_files, resolved.max_instruction_chars)

        if discovered:
            service.register_section(
                PromptSection(
                    section_id='workspace_instructions',
                    title='Workspace Instructions',
                    content=discovered,
                    priority=30,
                    required=False,
                )
            )

    async def _on_pre_step(
        self,
        ctx: Context,
        service: DefaultPromptService,
        resolved: PromptAssemblerConfig,
        payload: Any,
        nxt: Callable[[Any], Any],
    ) -> Any:
        if not isinstance(payload, dict):
            return await nxt(payload)

        policy = payload.get('policy')
        if resolved.include_workspace_rules and not any(
            sec.section_id == 'workspace_instructions' for sec in service.list_sections()
        ):
            await self._register_workspace_section(
                ctx,
                service,
                resolved,
                policy=policy if isinstance(policy, ExecutionPolicy) else None,
            )

        variables = dict(payload.get('prompt_variables') or {})
        if isinstance(policy, ExecutionPolicy):
            variables.setdefault('execution_mode', policy.mode)
        if payload.get('model'):
            variables.setdefault('model', payload['model'])
        if payload.get('step') is not None:
            variables.setdefault('step', payload['step'])

        assembly = service.assemble(variables)
        payload['system_prompt'] = assembly.system_prompt
        messages = list(payload.get('messages') or ())
        payload['messages'] = _upsert_system_message(messages, assembly.system_prompt, assembly.total_chars)
        metadata = dict(payload.get('metadata') or {})
        metadata['prompt_sections'] = [sec.section_id for sec in assembly.sections]
        metadata['prompt_total_chars'] = assembly.total_chars
        payload['metadata'] = metadata
        return await nxt(payload)


assert isinstance(DefaultPromptService(), PromptService)
