"""Docker sandbox execution for the WeAI profile."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from harness.plugins.execution import DockerSandboxExecutionPlugin
from harness.seams.execution import ExecutionMode

from ...sandbox import SandboxClient

if TYPE_CHECKING:
    from harness.kernel.context import Context


class WeAISandboxPlugin:
    """Configures DockerSandboxExecutionPlugin using WeAI's SandboxClient URL and token."""

    name: str = 'weai-sandbox'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    def __init__(self, *, client: SandboxClient | None = None) -> None:
        self._client = client

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Mount DockerSandboxExecutionPlugin with SandboxClient base URL and token."""
        import os

        cfg = dict(config) if isinstance(config, Mapping) else {}
        sandbox_client = cfg.get('sandbox_client') or self._client or SandboxClient()
        base_url = str(cfg.get('base_url') or getattr(sandbox_client, 'url', 'http://127.0.0.1:8765'))
        token = str(cfg.get('token') or os.getenv('AGENT_RUNTIME_SANDBOX_TOKEN', ''))
        mode: ExecutionMode = cfg.get('mode', 'read-only')
        docker_cfg = {
            'base_url': base_url,
            'token': token,
            'workspace_id': str(cfg.get('workspace_id', '')),
            'mode': mode,
            'timeout_s': float(cfg.get('timeout_s', 30.0)),
            'allow_network': bool(cfg.get('allow_network', False)),
            'allowed_commands': tuple(cfg.get('allowed_commands', ())),
            'client': cfg.get('http_client'),
        }
        await ctx.plugin(DockerSandboxExecutionPlugin(), docker_cfg, entry_id='weai:sandbox_docker')
