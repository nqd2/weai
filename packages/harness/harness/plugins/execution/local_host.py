"""Cordis plugin mounting confined local FilesystemService and ShellService."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from harness.plugins.execution.local_fs import LocalFilesystemService
from harness.plugins.execution.local_shell import LocalShellService
from harness.plugins.execution.policy import LocalHostConfig, resolve_config
from harness.seams.execution import FILESYSTEM_SERVICE, SHELL_SERVICE

if TYPE_CHECKING:
    from harness.kernel.context import Context


class LocalHostExecutionPlugin:
    """Plugin providing confined local FilesystemService and ShellService."""

    name: str = 'execution-local'
    inject: Sequence[Any] = ()
    optional: Sequence[Any] = ()
    config_schema: type[Any] | None = None

    async def apply(self, ctx: Context, config: Any = None) -> None:
        """Register FILESYSTEM_SERVICE and SHELL_SERVICE onto ``ctx``."""
        resolved = resolve_config(config)
        if ctx.workspace and resolved.root == '.':
            resolved = LocalHostConfig(
                mode=resolved.mode,
                root=str(ctx.workspace),
                timeout_s=resolved.timeout_s,
                allow_network=resolved.allow_network,
                allowed_commands=resolved.allowed_commands,
                forbidden_patterns=resolved.forbidden_patterns,
                respect_gitignore=resolved.respect_gitignore,
                lock_root=resolved.lock_root,
                windows_shell=resolved.windows_shell,
                max_file_bytes=resolved.max_file_bytes,
                max_output_bytes=resolved.max_output_bytes,
            )
        fs = LocalFilesystemService(resolved)
        shell = LocalShellService(resolved)
        ctx.provide(FILESYSTEM_SERVICE, fs)
        ctx.provide(SHELL_SERVICE, shell)
        ctx.scope.effect(shell.shutdown)
