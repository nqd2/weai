"""Tests for progressive-disclosure SkillsPlugin (SKILL.md parsing, SHA-256 pinning, load_skill, hot-reload)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from harness.kernel.context import Context
from harness.plugins.prompt_assembler import PromptAssemblerPlugin
from harness.plugins.skills.frontmatter import parse_frontmatter
from harness.plugins.skills.plugin import SkillsPlugin
from harness.plugins.skills.service import SkillAccessError, SkillNotFoundError
from harness.plugins.tool_guard.plugin import ToolGuardLedgerPlugin
from harness.seams.prompt import PROMPT_SERVICE
from harness.seams.skills import SKILL_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolExecutionContext
from harness.seams.types import Principal


def _write_skill(
    root: Path,
    folder: str,
    *,
    skill_md: str,
    resources: dict[str, str] | None = None,
) -> Path:
    bundle_dir = root / folder
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / 'SKILL.md').write_text(skill_md, encoding='utf-8')
    for rel, content in (resources or {}).items():
        target = bundle_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
    return bundle_dir


def test_safe_frontmatter_parser_without_pyyaml() -> None:
    raw = """---
skill_id: code-review
name: "Code Review: Deep"
version: 1.2.0
enabled: true
permissions:
  - read_file
  - grep_files
tags: [quality, security]
metadata:
  author: alice
  max_depth: 3
notes: |
  Line one
  Line two
---

# Instructions
Follow strict review checklists.
"""
    fm, body = parse_frontmatter(raw)
    assert fm['skill_id'] == 'code-review'
    assert fm['name'] == 'Code Review: Deep'
    assert fm['version'] == '1.2.0'
    assert fm['enabled'] is True
    assert fm['permissions'] == ['read_file', 'grep_files']
    assert fm['tags'] == ['quality', 'security']
    assert fm['metadata'] == {'author': 'alice', 'max_depth': 3}
    assert fm['notes'] == 'Line one\nLine two'
    assert 'Follow strict review checklists.' in body


async def test_progressive_disclosure_catalog_and_load_skill_tool(tmp_path: Path) -> None:
    skills_root = tmp_path / 'skills'
    _write_skill(
        skills_root,
        'deploy-check',
        skill_md="""---
skill_id: deploy-check
name: Deploy Checker
description: Verify staging readiness before rollout
version: 1.0.0
permissions: [read_file]
---

SECRET_FULL_BODY_MARKER: Never put this entire checklist in the default system prompt.
Step 1: Inspect manifests.
""",
        resources={'references/checklist.md': 'Check DB backups and health probes.'},
    )

    ctx = Context.root('test-skills')
    await ctx.plugin(PromptAssemblerPlugin(), {'include_workspace_rules': False})
    await ctx.plugin(ToolGuardLedgerPlugin(), {'mode': 'ask'})
    await ctx.plugin(SkillsPlugin(), {'roots': [str(skills_root)]})
    await ctx.settle()

    prompt_svc = ctx.get(PROMPT_SERVICE)
    assembly = prompt_svc.assemble()
    assert 'deploy-check' in assembly.system_prompt
    assert 'Verify staging readiness before rollout' in assembly.system_prompt
    # Progressive disclosure: full SKILL.md body MUST NOT be eagerly injected into PromptService.
    assert 'SECRET_FULL_BODY_MARKER' not in assembly.system_prompt

    tool_svc = ctx.get(TOOL_SERVICE)
    tool_ctx = ToolExecutionContext(
        run_id='run-1',
        session_id='sess-1',
        call_id='call-1',
        principal=Principal(user_id='alice'),
    )
    loaded = await tool_svc.invoke('load_skill', {'skill_id': 'deploy-check'}, tool_ctx)
    assert loaded.is_error is False
    assert 'SECRET_FULL_BODY_MARKER' in str(loaded.content)
    assert 'references/checklist.md' in str(loaded.content)

    resource = await tool_svc.invoke(
        'load_skill',
        {'skill_id': 'deploy-check', 'resource_path': 'references/checklist.md'},
        ToolExecutionContext(
            run_id='run-1',
            session_id='sess-1',
            call_id='call-2',
            principal=Principal(user_id='alice'),
        ),
    )
    assert resource.is_error is False
    assert 'Check DB backups and health probes.' in str(resource.content)

    await ctx.dispose()


async def test_skill_sha256_version_pinning_hot_reload_and_confinement(tmp_path: Path) -> None:
    skills_root = tmp_path / 'skills'
    outside_secret = tmp_path / 'outside.txt'
    outside_secret.write_text('TOP_SECRET', encoding='utf-8')

    bundle_dir = _write_skill(
        skills_root,
        'audit-skill',
        skill_md="""---
skill_id: audit-skill
name: Audit Skill
description: Original description
version: 1.0.0
---
Original instructions v1.
""",
        resources={'notes.txt': 'v1 notes'},
    )

    ctx = Context.root('test-skills-reload')
    await ctx.plugin(PromptAssemblerPlugin(), {'include_workspace_rules': False})
    await ctx.plugin(SkillsPlugin(), {'roots': [str(skills_root)]})
    await ctx.settle()

    skill_svc = ctx.get(SKILL_SERVICE)
    prompt_svc = ctx.get(PROMPT_SERVICE)

    ctx_v1 = await skill_svc.resolve_context(['audit-skill'], owner_id='alice')
    pin_v1 = ctx_v1.pinned_versions['audit-skill']
    assert pin_v1.startswith('sha256:')
    snap_v1 = await skill_svc.compute_snapshot_version(['audit-skill'], owner_id='alice')
    assert snap_v1.startswith('sha256:')

    # Escape attempt must be blocked.
    with pytest.raises(SkillAccessError):
        await skill_svc.load_skill('audit-skill', owner_id='alice', resource_path='../outside.txt')

    # Modify skill and hot-reload via EffectScope disposal/rescan.
    reloaded_events: list[object] = []
    ctx.events.on('skills/reloaded', lambda p: reloaded_events.append(p))

    (bundle_dir / 'SKILL.md').write_text(
        """---
skill_id: audit-skill
name: Audit Skill
description: Updated v2 description
version: 2.0.0
---
Updated instructions v2.
""",
        encoding='utf-8',
    )
    await skill_svc.reload()

    assert len(reloaded_events) == 1
    assert 'Updated v2 description' in prompt_svc.assemble().system_prompt

    ctx_v2 = await skill_svc.resolve_context(['audit-skill'], owner_id='alice')
    pin_v2 = ctx_v2.pinned_versions['audit-skill']
    assert pin_v2 != pin_v1
    assert await skill_svc.compute_snapshot_version(['audit-skill'], owner_id='alice') != snap_v1

    # Immutable archive preserves earlier pinned snapshot version.
    old_loaded = await skill_svc.load_skill('audit-skill', owner_id='alice', version=pin_v1)
    assert 'Original instructions v1.' in old_loaded['instructions']
    latest_loaded = await skill_svc.load_skill('audit-skill', owner_id='alice')
    assert 'Updated instructions v2.' in latest_loaded['instructions']

    await ctx.dispose()


async def test_skill_owner_isolation(tmp_path: Path) -> None:
    skills_root = tmp_path / 'skills'
    _write_skill(
        skills_root,
        'private-skill',
        skill_md="""---
skill_id: private-skill
name: Private Skill
description: Only for alice
owner_id: alice
---
Private body.
""",
    )
    _write_skill(
        skills_root,
        'shared-skill',
        skill_md="""---
skill_id: shared-skill
name: Shared Skill
description: Public skill
---
Shared body.
""",
    )

    ctx = Context.root('test-skill-owner')
    await ctx.plugin(SkillsPlugin(), {'roots': [str(skills_root)]})
    skill_svc = ctx.get(SKILL_SERVICE)

    alice_ids = {s.skill_id for s in await skill_svc.list_skills(owner_id='alice')}
    bob_ids = {s.skill_id for s in await skill_svc.list_skills(owner_id='bob')}
    assert alice_ids == {'private-skill', 'shared-skill'}
    assert bob_ids == {'shared-skill'}

    with pytest.raises(SkillAccessError):
        await skill_svc.resolve_context(['private-skill'], owner_id='bob')
    with pytest.raises(SkillAccessError):
        await skill_svc.load_skill('private-skill', owner_id='bob')
    with pytest.raises(SkillNotFoundError):
        await skill_svc.resolve_context(['missing-skill'], owner_id='alice')

    await ctx.dispose()


async def test_skill_snapshot_version_pins_agent_loop_run_binding(tmp_path: Path) -> None:
    from harness.plugins.agent_loop.plugin import AgentLoopPlugin
    from harness.plugins.storage_sqlite.plugin import SqliteStoragePlugin
    from harness.seams.agent_loop import AGENT_LOOP_SERVICE, StartRunRequest
    from harness.seams.model import MODEL_SERVICE, ModelRequest, ModelStreamChunk, ModelUsage, SerializedRequest
    from harness.seams.types import ChatMessage, RunBinding

    class _StubModel:
        async def stream(self, request: ModelRequest) -> Any:
            yield ModelStreamChunk(delta_text='ok')
            yield ModelStreamChunk(finish_reason='stop', usage=ModelUsage(1, 1, 2))

        def serialize_request(self, request: ModelRequest) -> SerializedRequest:
            return SerializedRequest(body_json='{}', char_count=2, byte_count=2, estimated_tokens=1)

        def count_tokens(self, content: Any, *, model: str | None = None) -> int:
            return 10

    skills_root = tmp_path / 'skills'
    bundle_dir = _write_skill(
        skills_root,
        'pinned-skill',
        skill_md="""---
skill_id: pinned-skill
name: Pinned Skill
description: Pin test
version: 1.0.0
---
Body v1.
""",
    )

    ctx = Context.root('test-skill-run-binding')
    await ctx.plugin(SqliteStoragePlugin(), {'db_path': str(tmp_path / 'state.db')})
    ctx.provide(MODEL_SERVICE, _StubModel())
    await ctx.plugin(SkillsPlugin(), {'roots': [str(skills_root)]})
    await ctx.plugin(AgentLoopPlugin(), {'max_steps': 5})
    await ctx.settle()

    loop_svc = ctx.get(AGENT_LOOP_SERVICE)
    skill_svc = ctx.get(SKILL_SERVICE)

    def _req(run_id: str) -> StartRunRequest:
        return StartRunRequest(
            run_id=run_id,
            session_id='s-pin',
            owner_id='alice',
            model='stub',
            idempotency_key=f'idem-{run_id}',
            binding=RunBinding(
                engine_type='harness.agent_loop',
                engine_version='0.1.0',
                engine_run_id=run_id,
                engine_thread_id='t-1',
                tool_contract_version='auto',
                skill_snapshot_version='auto',
            ),
            messages=(ChatMessage(role='user', content='hi'),),
            metadata={'skill_ids': ['pinned-skill']},
        )

    st1 = await loop_svc.start(_req('run-pin-1'))
    assert st1.binding.skill_snapshot_version.startswith('sha256:')

    (bundle_dir / 'SKILL.md').write_text(
        """---
skill_id: pinned-skill
name: Pinned Skill
description: Pin test
version: 2.0.0
---
Body v2.
""",
        encoding='utf-8',
    )
    await skill_svc.reload()
    st2 = await loop_svc.start(_req('run-pin-2'))
    assert st2.binding.skill_snapshot_version.startswith('sha256:')
    assert st2.binding.skill_snapshot_version != st1.binding.skill_snapshot_version

    await ctx.dispose()
