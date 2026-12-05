"""Lightweight .gitignore parser and path matcher for local workspace traversal."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


@dataclass(frozen=True, slots=True)
class IgnoreRule:
    """Parsed single .gitignore rule entry."""

    negated: bool
    anchored: bool
    dir_only: bool
    pattern: str


def parse_gitignore_line(raw_line: str) -> IgnoreRule | None:
    """Parse one line from .gitignore into an IgnoreRule or None for comments/blanks."""
    line = raw_line.strip()
    if not line or line.startswith('#'):
        return None
    negated = line.startswith('!')
    if negated:
        line = line[1:].strip()
    if not line:
        return None
    dir_only = line.endswith('/')
    if dir_only:
        line = line.rstrip('/')
    anchored = line.startswith('/')
    if anchored:
        line = line.lstrip('/')
    return IgnoreRule(negated=negated, anchored=anchored, dir_only=dir_only, pattern=line)


def match_gitignore_rule(rule: IgnoreRule, rel_posix: str, name: str) -> bool:
    """Return True if a parsed IgnoreRule matches rel_posix or its basename."""
    pat = rule.pattern
    if rule.anchored or '/' in pat:
        return fnmatch.fnmatchcase(rel_posix, pat) or rel_posix.startswith(f'{pat}/')
    return fnmatch.fnmatchcase(name, pat)


class GitIgnoreMatcher:
    """Lightweight .gitignore rule evaluator."""

    def __init__(self, rules: tuple[IgnoreRule, ...]) -> None:
        self._rules = rules

    @classmethod
    def from_root(cls, root_real: Path, enabled: bool) -> GitIgnoreMatcher:
        """Load .gitignore rules from root_real if enabled and not a symlink."""
        if not enabled:
            return cls(())
        gitignore = root_real / '.gitignore'
        if not gitignore.is_file() or gitignore.is_symlink():
            return cls(())
        rules: list[IgnoreRule] = []
        for raw_line in gitignore.read_text(encoding='utf-8', errors='replace').splitlines():
            rule = parse_gitignore_line(raw_line)
            if rule is not None:
                rules.append(rule)
        return cls(tuple(rules))

    def is_ignored(self, rel_posix: str, *, is_dir: bool) -> bool:
        """Evaluate whether rel_posix should be skipped by .gitignore or .git exclusion."""
        parts = PurePosixPath(rel_posix).parts
        if '.git' in parts:
            return True
        ignored = False
        name = parts[-1] if parts else rel_posix
        for rule in self._rules:
            if rule.dir_only and not is_dir:
                continue
            matched = match_gitignore_rule(rule, rel_posix, name)
            if matched:
                ignored = not rule.negated
        return ignored
