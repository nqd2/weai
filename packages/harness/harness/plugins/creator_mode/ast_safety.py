"""Static Python AST and import safety analysis for Tier 2 candidate plugins."""

from __future__ import annotations

import ast as py_ast

from harness.plugins.creator_mode.schemas import StaticSafetyReport

_FORBIDDEN_IMPORT_ROOTS = frozenset(
    {
        'builtins',
        'ctypes',
        'fcntl',
        'http',
        'httpx',
        'importlib',
        'marshal',
        'multiprocessing',
        'os',
        'pickle',
        'pty',
        'requests',
        'shutil',
        'socket',
        'subprocess',
        'sys',
        'urllib',
        'weai',
        'winreg',
    }
)
_FORBIDDEN_CALL_NAMES = frozenset({'__import__', 'breakpoint', 'compile', 'eval', 'exec', 'open'})
_FORBIDDEN_ATTRS = frozenset(
    {'__bases__', '__builtins__', '__code__', '__dict__', '__globals__', '__import__', '__mro__', '__subclasses__'}
)


def _check_import_node(node: py_ast.Import | py_ast.ImportFrom, imports: list[str], violations: list[str]) -> None:
    if isinstance(node, py_ast.Import):
        for alias in node.names:
            root = alias.name.split('.', 1)[0]
            imports.append(alias.name)
            if root in _FORBIDDEN_IMPORT_ROOTS:
                violations.append(f'Forbidden import {alias.name!r} at line {node.lineno}')
        return
    if node.module:
        root = node.module.split('.', 1)[0]
        imports.append(node.module)
        if root in _FORBIDDEN_IMPORT_ROOTS:
            violations.append(f'Forbidden import from {node.module!r} at line {node.lineno}')


def _check_expr_node(node: py_ast.AST, violations: list[str]) -> None:
    if isinstance(node, py_ast.Call) and isinstance(node.func, py_ast.Name):
        if node.func.id in _FORBIDDEN_CALL_NAMES:
            violations.append(f'Forbidden builtin call {node.func.id}() at line {node.lineno}')
    elif isinstance(node, py_ast.Attribute) and node.attr in _FORBIDDEN_ATTRS:
        violations.append(f'Forbidden dunder attribute {node.attr!r} at line {node.lineno}')


def analyze_python_plugin_source(source: str) -> StaticSafetyReport:
    """Inspect Python plugin source with AST for dangerous imports, calls, and dunder escapes."""
    try:
        tree = py_ast.parse(source)
    except SyntaxError as exc:
        return StaticSafetyReport(safe=False, violations=(f'SyntaxError at line {exc.lineno}: {exc.msg}',))

    imports: list[str] = []
    violations: list[str] = []
    for node in py_ast.walk(tree):
        if isinstance(node, (py_ast.Import, py_ast.ImportFrom)):
            _check_import_node(node, imports, violations)
        else:
            _check_expr_node(node, violations)

    return StaticSafetyReport(
        safe=len(violations) == 0,
        violations=tuple(violations),
        imports=tuple(dict.fromkeys(imports)),
    )
