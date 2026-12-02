"""Dynamic system prompt assembly capability seam."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from harness.kernel.service import ServiceKey


@dataclass(frozen=True, slots=True)
class PromptSection:
    """Ordered prompt section contributed by a plugin."""

    section_id: str
    title: str
    content: str
    priority: int = 100
    required: bool = False


@dataclass(frozen=True, slots=True)
class PromptAssembly:
    """Assembled system prompt and section breakdown."""

    system_prompt: str
    sections: tuple[PromptSection, ...] = ()
    total_chars: int = 0
    metadata: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class PromptService(Protocol):
    """Composable prompt section registry and deterministic assembler."""

    def register_section(self, section: PromptSection) -> Callable[[], None]:
        """Register or replace a prompt section and return a disposer."""
        ...

    def remove_section(self, section_id: str) -> bool:
        """Remove a registered prompt section by ID."""
        ...

    def list_sections(self) -> tuple[PromptSection, ...]:
        """Return ordered prompt sections."""
        ...

    def assemble(self, variables: Mapping[str, Any] | None = None) -> PromptAssembly:
        """Render and concatenate registered sections into a system prompt."""
        ...


PROMPT_SERVICE: ServiceKey[PromptService] = ServiceKey('prompt')
