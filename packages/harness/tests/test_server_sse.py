"""Integration tests for FastAPI runtime endpoints and SSE stream / gap recovery."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from harness.bootstrap import HarnessApp, build_default_registry
from harness.config.loader import resolve_4_layers, resolve_config
from harness.config.schema import PatchLayer, PluginEntry, ProfileSpec
from harness.kernel.context import Context
from harness.kernel.service import ServiceKey
from harness.plugins.models import count_content_tokens, deterministic_dumps
from harness.plugins.tool_guard_ledger import ToolOutcomeUnknownError
from harness.seams.model import (
    MODEL_SERVICE,
    ModelRequest,
    ModelService,
    ModelStreamChunk,
    ModelUsage,
    SerializedRequest,
)
from harness.seams.storage import STORAGE_SERVICE
from harness.seams.tools import TOOL_SERVICE, ToolDefinition, ToolExecutionContext
from harness.seams.types import ChatMessage, ToolCallBlock
from harness.server.app import create_app


class _ScriptedModelService(ModelService):
    def __init__(self, scripts: list[list[ModelStreamChunk]]) -> None:
        self._scripts = list(scripts)
        self.requests: list[ModelRequest] = []

    def serialize_request(self, request: ModelRequest) -> SerializedRequest:
        body = deterministic_dumps(
            {
                'model': request.model,
                'messages': [{'role': m.role, 'content': str(m.content)} for m in request.messages],
                'tools': list(request.tools),
            }
        )
        return SerializedRequest(
            body_json=body,
            char_count=len(body),
            byte_count=len(body.encode('utf-8')),
            estimated_tokens=count_content_tokens(body, model=request.model),
        )

    def count_tokens(self, content: str | Sequence[ChatMessage], *, model: str | None = None) -> int:
        return count_content_tokens(content, model=model)

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamChunk]:
        self.requests.append(request)
        script = self._scripts.pop(0) if self._scripts else [
            ModelStreamChunk(delta_text='ok', finish_reason='stop', usage=ModelUsage(1, 1, 2))
        ]
        for chunk in script:
            await asyncio.sleep(0)
            yield chunk


class _ScriptedModelPlugin:
    name: str = 'scripted-model'
    inject: Sequence[ServiceKey[Any]] = ()
    optional: Sequence[ServiceKey[Any]] = ()
    config_schema: type[Any] | None = None

    def __init__(self, service: ModelService) -> None:
        self._service = service

    async def apply(self, ctx: Context, config: Any = None) -> None:
        ctx.provide(MODEL_SERVICE, self._service)


def _build_test_app(
    tmp_path: Path,
    scripts: list[list[ModelStreamChunk]],
    *,
    extra_entries: Sequence[PluginEntry] = (),
    include_creator_and_skills: bool = False,
) -> tuple[HarnessApp, _ScriptedModelService]:
    model_svc = _ScriptedModelService(scripts)
    registry = build_default_registry(extra_plugins={'test.model': lambda: _ScriptedModelPlugin(model_svc)})
    base = resolve_4_layers(profile='local_coding')
    plugins = [
        PluginEntry(entry_id='storage', plugin='harness.storage_sqlite', config={'db_path': ':memory:'}),
        PluginEntry(entry_id='artifacts', plugin='harness.artifacts_local', config={'root_dir': str(tmp_path / 'art')}),
        PluginEntry(
            entry_id='execution',
            plugin='harness.execution_local',
            config={'mode': 'workspace-write', 'root': str(tmp_path)},
        ),
        PluginEntry(entry_id='model', plugin='test.model', config={'api_key': 'super-secret-token'}),
    ]
    if include_creator_and_skills:
        skills_dir = tmp_path / '.harness' / 'skills'
        skills_dir.mkdir(parents=True, exist_ok=True)
        plugins.append(
            PluginEntry(
                entry_id='skills',
                plugin='harness.skills',
                config={'roots': [str(skills_dir)], 'workspace_root': str(tmp_path)},
            )
        )
        plugins.append(
            PluginEntry(
                entry_id='creator_mode',
                plugin='harness.creator_mode',
                config={'workspace_root': str(tmp_path), 'allow_code_plugins': False},
            )
        )
    plugins.extend(extra_entries)
    base_spec = ProfileSpec(
        name=base.profile_name,
        execution_mode=base.execution_mode,
        allow_code_plugins=base.allow_code_plugins,
        plugins=list(base.plugins),
        settings=dict(base.settings),
    )
    overlay = PatchLayer(layer='runtime_overlay', name='test-overlay', plugins=plugins)
    resolved = resolve_config([base_spec, overlay])
    return HarnessApp(resolved, registry=registry), model_svc


def _parse_sse_frames(raw_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in raw_text.strip().split('\n\n'):
        if not block.strip():
            continue
        frame: dict[str, Any] = {}
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith('id:'):
                frame['id'] = line[3:].strip()
            elif line.startswith('event:'):
                frame['event'] = line[6:].strip()
            elif line.startswith('data:'):
                data_lines.append(line[5:].strip())
        if data_lines:
            frame['data'] = json.loads('\n'.join(data_lines))
        frames.append(frame)
    return frames


def test_sessions_runs_idempotency_and_owner_isolation(tmp_path: Path) -> None:
    harness_app, _ = _build_test_app(
        tmp_path,
        [
            [
                ModelStreamChunk(delta_thinking='think-1'),
                ModelStreamChunk(delta_text='hello '),
                ModelStreamChunk(delta_text='world', finish_reason='stop', usage=ModelUsage(4, 2, 6)),
            ]
        ],
    )
    api = create_app(app=harness_app, default_owner_id='user-a')

    with TestClient(api) as client:
        s_resp = client.post('/v1/sessions', json={'session_id': 'sess-1'})
        assert s_resp.status_code == 201
        assert s_resp.json()['session_id'] == 'sess-1'

        # Owner-scoped session listing
        assert len(client.get('/v1/sessions').json()['sessions']) == 1
        assert client.get('/v1/sessions', headers={'X-Harness-Owner': 'user-b'}).json()['sessions'] == []

        # Idempotent run creation
        run_payload = {'prompt': 'Say hi'}
        r1 = client.post(
            '/v1/sessions/sess-1/runs',
            json=run_payload,
            headers={'Idempotency-Key': 'idem-run-1'},
        )
        assert r1.status_code == 202
        run_id = r1.json()['run_id']

        r2 = client.post(
            '/v1/sessions/sess-1/runs',
            json=run_payload,
            headers={'Idempotency-Key': 'idem-run-1'},
        )
        assert r2.status_code == 202
        assert r2.json()['run_id'] == run_id

        # Different payload with same Idempotency-Key -> 409
        r_conflict = client.post(
            '/v1/sessions/sess-1/runs',
            json={'prompt': 'Different prompt'},
            headers={'Idempotency-Key': 'idem-run-1'},
        )
        assert r_conflict.status_code == 409

        # Mismatched engine binding -> 409
        r_bind = client.post(
            '/v1/sessions/sess-1/runs',
            json={'prompt': 'Mismatch', 'engine_type': 'other.engine'},
            headers={'Idempotency-Key': 'idem-run-2'},
        )
        assert r_bind.status_code == 409

        # Wrong owner status lookup -> 404
        assert client.get(f'/v1/runs/{run_id}', headers={'X-Harness-Owner': 'user-b'}).status_code == 404

        # SSE stream returns monotonic sequence ids
        sse = client.get(f'/v1/runs/{run_id}/events')
        assert sse.status_code == 200
        frames = _parse_sse_frames(sse.text)
        seqs = [int(f['id']) for f in frames]
        assert seqs == sorted(seqs)
        assert len(set(seqs)) == len(seqs)
        assert any(f['event'] == 'assistant/thinking_delta' for f in frames)
        assert any(f['event'] == 'assistant/text_delta' for f in frames)
        assert frames[-1]['event'] == 'run/completed'

        # Replay using Last-Event-ID and ?after_sequence=
        replay_hdr = client.get(f'/v1/runs/{run_id}/events', headers={'Last-Event-ID': str(seqs[1])})
        hdr_seqs = [int(f['id']) for f in _parse_sse_frames(replay_hdr.text)]
        assert hdr_seqs == seqs[2:]

        replay_q = client.get(f'/v1/runs/{run_id}/events', params={'after_sequence': seqs[2]})
        q_seqs = [int(f['id']) for f in _parse_sse_frames(replay_q.text)]
        assert q_seqs == seqs[3:]


async def test_sse_gap_recovery_and_snapshot_required(tmp_path: Path) -> None:
    harness_app, _ = _build_test_app(
        tmp_path,
        [
            [
                ModelStreamChunk(delta_text='a'),
                ModelStreamChunk(delta_text='b', finish_reason='stop', usage=ModelUsage(2, 2, 4)),
            ]
        ],
    )
    api = create_app(app=harness_app, default_owner_id='user-a')

    async with harness_app:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://test') as client:
            await client.post('/v1/sessions', json={'session_id': 'sess-gap'})
            run_resp = await client.post(
                '/v1/sessions/sess-gap/runs',
                json={'run_id': 'run-gap', 'prompt': 'go'},
                headers={'Idempotency-Key': 'idem-gap'},
            )
            assert run_resp.status_code == 202

            # Wait for completion by streaming all events first
            full_sse = await client.get('/v1/runs/run-gap/events')
            assert full_sse.status_code == 200
            full_frames = _parse_sse_frames(full_sse.text)
            assert len(full_frames) >= 4

            # 1) Client cursor ahead of latest_sequence -> snapshot_required
            ahead_sse = await client.get('/v1/runs/run-gap/events', headers={'Last-Event-ID': '999'})
            assert ahead_sse.status_code == 200
            ahead_frames = _parse_sse_frames(ahead_sse.text)
            assert len(ahead_frames) == 1
            assert ahead_frames[0]['event'] == 'snapshot_required'
            assert ahead_frames[0]['data']['snapshot_required'] is True
            assert ahead_frames[0]['data']['gap_detected'] is True
            assert ahead_frames[0]['data']['snapshot'] is not None

            # 2) Simulate an actual log gap (delete sequence=2 from SQLite)
            storage = harness_app.ctx.get(STORAGE_SERVICE)
            conn = await storage._ensure_conn()  # type: ignore[attr-defined]
            await conn.execute('DELETE FROM events WHERE run_id = ? AND sequence = 2', ('run-gap',))

            gap_sse = await client.get('/v1/runs/run-gap/events', params={'after_sequence': 0})
            gap_frames = _parse_sse_frames(gap_sse.text)
            assert [f['event'] for f in gap_frames] == [full_frames[0]['event'], 'snapshot_required']
            assert gap_frames[0]['id'] == '1'
            assert gap_frames[1]['data']['gap_detected'] is True
            assert gap_frames[1]['data']['next_after_sequence'] == 1
            assert gap_frames[1]['data']['snapshot']['run_id'] == 'run-gap'

            # Invalid Last-Event-ID returns 400
            bad = await client.get('/v1/runs/run-gap/events', headers={'Last-Event-ID': 'not-an-int'})
            assert bad.status_code == 400


async def test_resume_tool_approval_and_ask_user_and_cancel(tmp_path: Path) -> None:
    target_file = tmp_path / 'note.txt'
    target_file.write_text('hello', encoding='utf-8')

    harness_app, _ = _build_test_app(
        tmp_path,
        [
            # Run 1: write_file requires approval -> paused -> resumed -> done
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='c-write',
                        name='write_file',
                        arguments={'path': 'note.txt', 'content': 'updated'},
                    )
                )
            ],
            [ModelStreamChunk(delta_text='wrote it', finish_reason='stop', usage=ModelUsage(2, 2, 4))],
            # Run 2: ask_user pauses -> resumed with answer -> done
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='c-ask',
                        name='ask_user',
                        arguments={'question': 'Color?', 'options': ['red', 'blue']},
                    )
                )
            ],
            [ModelStreamChunk(delta_text='picked blue', finish_reason='stop', usage=ModelUsage(2, 2, 4))],
            # Run 3: write_file pauses so cancel can cancel a paused run
            [
                ModelStreamChunk(
                    tool_call=ToolCallBlock(
                        call_id='c-can',
                        name='write_file',
                        arguments={'path': 'note.txt', 'content': 'should not write'},
                    )
                )
            ],
        ],
    )
    api = create_app(app=harness_app, default_owner_id='user-a')

    async with harness_app:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://test') as client:
            await client.post('/v1/sessions', json={'session_id': 'sess-res'})

            # Run 1: approval pause/resume
            r1 = await client.post(
                '/v1/sessions/sess-res/runs',
                json={'run_id': 'run-appr', 'prompt': 'write file'},
                headers={'Idempotency-Key': 'idem-appr'},
            )
            assert r1.status_code == 202
            ev1 = _parse_sse_frames((await client.get('/v1/runs/run-appr/events')).text)
            assert ev1[-1]['event'] == 'run/paused'
            assert (await client.get('/v1/runs/run-appr')).json()['status'] == 'waiting_approval'

            resumed1 = await client.post('/v1/runs/run-appr/resume', json={'approved': True})
            assert resumed1.status_code == 200
            ev1_after = _parse_sse_frames(
                (await client.get('/v1/runs/run-appr/events', headers={'Last-Event-ID': ev1[-1]['id']})).text
            )
            assert ev1_after[-1]['event'] == 'run/completed'
            assert target_file.read_text(encoding='utf-8') == 'updated'

            # Run 2: ask_user pause/resume
            r2 = await client.post(
                '/v1/sessions/sess-res/runs',
                json={'run_id': 'run-ask', 'prompt': 'ask me'},
                headers={'Idempotency-Key': 'idem-ask'},
            )
            assert r2.status_code == 202
            ev2 = _parse_sse_frames((await client.get('/v1/runs/run-ask/events')).text)
            assert ev2[-1]['event'] == 'run/paused'
            assert (await client.get('/v1/runs/run-ask')).json()['status'] == 'waiting_user_input'

            # Wrong owner cannot cancel or resume
            assert (
                await client.post('/v1/runs/run-ask/cancel', headers={'X-Harness-Owner': 'user-b'})
            ).status_code == 403

            resumed2 = await client.post('/v1/runs/run-ask/resume', json={'answer': 'blue'})
            assert resumed2.status_code == 200
            ev2_after = _parse_sse_frames(
                (await client.get('/v1/runs/run-ask/events', headers={'Last-Event-ID': ev2[-1]['id']})).text
            )
            assert ev2_after[-1]['event'] == 'run/completed'

            # Run 3: cancel paused run
            await client.post(
                '/v1/sessions/sess-res/runs',
                json={'run_id': 'run-can', 'prompt': 'cancel me'},
                headers={'Idempotency-Key': 'idem-can'},
            )
            _ = await client.get('/v1/runs/run-can/events')
            can = await client.post('/v1/runs/run-can/cancel', json={'reason': 'no longer needed'})
            assert can.status_code == 200
            assert can.json()['status'] == 'cancelled'


async def test_quarantine_reconciliation_and_plugins_reload(tmp_path: Path) -> None:
    harness_app, _ = _build_test_app(
        tmp_path,
        [
            [ModelStreamChunk(tool_call=ToolCallBlock(call_id='c-q', name='uncertain_op', arguments={'x': 1}))],
            [ModelStreamChunk(delta_text='recovered', finish_reason='stop', usage=ModelUsage(1, 1, 2))],
        ],
        include_creator_and_skills=True,
        extra_entries=[
            PluginEntry(
                entry_id='approval',
                plugin='harness.approval_local',
                config={'default_policy': 'ask', 'allow_patterns': ['uncertain_op']},
            )
        ],
    )
    api = create_app(app=harness_app, default_owner_id='user-a')

    async with harness_app:
        tools = harness_app.ctx.get(TOOL_SERVICE)

        async def _uncertain(_args: Mapping[str, Any], _ctx: ToolExecutionContext) -> str:
            raise ToolOutcomeUnknownError('network dropped mid-flight')

        tools.register(
            ToolDefinition(name='uncertain_op', description='Uncertain op', read_only=False, idempotent=False),
            _uncertain,
        )

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://test') as client:
            await client.post('/v1/sessions', json={'session_id': 'sess-q'})
            await client.post(
                '/v1/sessions/sess-q/runs',
                json={'run_id': 'run-q', 'prompt': 'run uncertain'},
                headers={'Idempotency-Key': 'idem-q'},
            )
            ev_q = _parse_sse_frames((await client.get('/v1/runs/run-q/events')).text)
            assert ev_q[-1]['event'] == 'run/quarantined'
            assert (await client.get('/v1/runs/run-q')).json()['status'] == 'quarantined'

            # Blind resume without reconciliation must fail closed (409)
            blocked = await client.post('/v1/runs/run-q/resume', json={})
            assert blocked.status_code == 409

            # Reconcile + resume via POST /v1/runs/{run_id}/resume
            rec = await client.post(
                '/v1/runs/run-q/resume',
                json={
                    'reconcile': {
                        'call_id': 'c-q',
                        'resolution': 'completed',
                        'result': {'confirmed': True},
                    }
                },
            )
            assert rec.status_code == 200
            ev_rec = _parse_sse_frames(
                (await client.get('/v1/runs/run-q/events', headers={'Last-Event-ID': ev_q[-1]['id']})).text
            )
            assert ev_rec[-1]['event'] == 'run/completed'

            # Plugins list (redacts api_key) and reload
            plug_list = await client.get('/v1/plugins')
            assert plug_list.status_code == 200
            body_text = json.dumps(plug_list.json())
            assert 'super-secret-token' not in body_text

            skill_dir = tmp_path / '.harness' / 'skills' / 'my-skill'
            skill_dir.mkdir(parents=True, exist_ok=True)
            (skill_dir / 'SKILL.md').write_text(
                '---\nskill_id: my-skill\nname: My Skill\ndescription: Test skill\n---\nInstructions.\n',
                encoding='utf-8',
            )
            reloaded = await client.post('/v1/plugins/reload', json={})
            assert reloaded.status_code == 200
            assert reloaded.json()['reloaded'] is True
            assert reloaded.json()['skills_reloaded'] is True
