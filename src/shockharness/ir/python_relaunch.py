"""Relaunch facts for Python (PROCESS002 in rules/api_catalog.py): a process started with
``sys.executable`` and the program's own ``sys.argv[0]``, the program running itself again.

Syntax only, per function scope (nested functions, lambdas and classes are their own). A
call whose last callee segment starts a process (``execv``, ``execve``, ``spawnl``,
``posix_spawn``, ``Popen``, ``run``, ``create_subprocess_exec``, ...; the rule keeps those
whose resolved callee is in its catalog) is recorded when its arguments hold both
``sys.executable`` and ``sys.argv`` whole (plain or starred), ``sys.argv[0]``,
``sys.argv[:]`` or ``sys.argv[0:]``, directly or through a local the same function builds
from them (``argv = [sys.executable, *sys.argv]``; ``+=``, ``.append``, ``.extend``,
``.insert``), and no ``"-m"`` literal is written in the call (``-m package`` with ``sys.argv[1:]``
is the safe form). A value returned by another call is not followed: a helper that builds
the command is where a check of ``sys.argv[0]`` belongs. ``argv_checked`` is true when the
function tests a path built from ``sys.argv`` (``.is_file()``, ``.exists()``,
``os.path.isfile``, ``os.path.exists``), following calls there (``Path(sys.argv[0])``).
"""

import ast

from shockharness.ir.model import RelaunchCall
from shockharness.ir.python_async import scope_nodes
from shockharness.ir.python_catches import dotted_name, excerpt, node_span
from shockharness.source import SourceText

SYS_EXECUTABLE = "sys.executable"
SYS_ARGV = "sys.argv"
MODULE_FLAG = "-m"
# Last callee segments that start a process from an argument list.
LAUNCH_NAMES = frozenset(
    {
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
        "posix_spawn",
        "posix_spawnp",
        "Popen",
        "run",
        "call",
        "check_call",
        "check_output",
        "create_subprocess_exec",
    }
)
# Copies that keep their argument's contents: followed like the argument itself.
COPIES = frozenset({"list", "tuple"})
# Methods that add their arguments to a local list.
LIST_ADDITIONS = frozenset({"append", "extend", "insert"})
# Tests that a path names a file.
PATH_TESTS = frozenset({"is_file", "exists", "isfile"})


class _Mentions:
    """What an argument list holds, following the function's locals once each."""

    def __init__(self, bindings: dict[str, list[ast.expr]], *, into_calls: bool) -> None:
        self.bindings = bindings
        self.into_calls = into_calls
        self.followed: set[str] = set()
        self.executable = False
        self.argv = False

    def visit(self, node: ast.AST) -> None:
        stack: list[ast.AST] = [node]
        while len(stack) > 0:
            current = stack.pop()
            stack.extend(self._step(current))

    def _step(self, node: ast.AST) -> list[ast.AST]:
        """Record what ``node`` is; return what to look at next."""
        if not isinstance(node, ast.expr):
            return list(ast.iter_child_nodes(node))
        if self._record(node) or self._built_elsewhere(node):
            return []
        if isinstance(node, ast.Name):
            return self._follow(node.id)
        return list(ast.iter_child_nodes(node))

    def _record(self, node: ast.expr) -> bool:
        """Note ``sys.executable`` and the program's ``sys.argv``; true when the node is one
        of them."""
        if dotted_name(node) == SYS_EXECUTABLE:
            self.executable = True
        elif _is_argv(node):
            if _names_the_program(node):
                self.argv = True
        else:
            return False
        return True

    def _built_elsewhere(self, node: ast.expr) -> bool:
        """A call's value, which another function builds (``list()`` and ``tuple()`` copies
        aside); followed only when looking for a path test's subject."""
        if not isinstance(node, ast.Call) or self.into_calls:
            return False
        return dotted_name(node.func) not in COPIES

    def _follow(self, name: str) -> list[ast.AST]:
        if name in self.followed or name not in self.bindings:
            return []  # followed already, or not a local this function builds
        self.followed.add(name)
        return list(self.bindings[name])


def _is_argv(node: ast.expr) -> bool:
    """``sys.argv`` itself, or a subscript of it."""
    if isinstance(node, ast.Subscript):
        return dotted_name(node.value) == SYS_ARGV
    return dotted_name(node) == SYS_ARGV


def _names_the_program(node: ast.expr) -> bool:
    """``sys.argv`` whole, ``[0]``, ``[:]`` or ``[0:]``: what includes the program's path."""
    if not isinstance(node, ast.Subscript):
        return True
    index = node.slice
    if isinstance(index, ast.Slice):
        return index.step is None and (index.lower is None or _is_zero(index.lower))
    return _is_zero(index)


def _is_zero(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and not isinstance(node.value, bool) and node.value == 0


def _bindings(nodes: list[tuple[ast.AST, ast.AST]]) -> dict[str, list[ast.expr]]:
    """Each local name and the values the function gives it or adds to it."""
    bound: dict[str, list[ast.expr]] = {}
    for node, _parent in nodes:
        for name, value in _bound_values(node):
            bound.setdefault(name, []).append(value)
    return bound


def _bound_values(node: ast.AST) -> list[tuple[str, ast.expr]]:
    if isinstance(node, ast.Assign):
        return [(target.id, node.value) for target in node.targets if isinstance(target, ast.Name)]
    if isinstance(node, ast.AugAssign | ast.AnnAssign):
        return _target_value(node)
    if isinstance(node, ast.Call):
        return _list_additions(node)
    return []


def _target_value(node: ast.AugAssign | ast.AnnAssign) -> list[tuple[str, ast.expr]]:
    """``name += value`` / ``name: T = value``."""
    if not isinstance(node.target, ast.Name) or node.value is None:
        return []
    return [(node.target.id, node.value)]


def _list_additions(call: ast.Call) -> list[tuple[str, ast.expr]]:
    """``name.append(value)``, ``.extend(values)``, ``.insert(index, value)``."""
    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr not in LIST_ADDITIONS:
        return []
    if not isinstance(func.value, ast.Name):
        return []
    return [(func.value.id, argument) for argument in call.args]


def _last(callee: str) -> str:
    _receiver, _dot, last = callee.rpartition(".")
    return last


def _module_flag(call: ast.Call) -> bool:
    """A ``"-m"`` literal written in the call itself: a binding that adds one may be only
    one of the ways the command is built."""
    return any(
        isinstance(node, ast.Constant) and node.value == MODULE_FLAG
        for argument in _launch_arguments(call)
        for node in ast.walk(argument)
    )


def _launch_arguments(call: ast.Call) -> list[ast.expr]:
    return [*call.args, *(keyword.value for keyword in call.keywords)]


def _argv_checked(nodes: list[tuple[ast.AST, ast.AST]], bound: dict[str, list[ast.expr]]) -> bool:
    """The function tests whether a path built from ``sys.argv`` is a file."""
    for node, _parent in nodes:
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in PATH_TESTS:
            continue
        tested = _Mentions(bound, into_calls=True)
        tested.visit(node.func.value)
        for argument in node.args:
            tested.visit(argument)
        if tested.argv:
            return True
    return False


def _scope_relaunches(source: SourceText, scope: ast.AST) -> list[RelaunchCall]:
    nodes = scope_nodes(scope)
    bound = _bindings(nodes)
    found: list[RelaunchCall] = []
    for node, _parent in nodes:
        if not isinstance(node, ast.Call):
            continue
        callee = dotted_name(node.func)
        if callee is None or _last(callee) not in LAUNCH_NAMES:
            continue
        held = _Mentions(bound, into_calls=False)
        for argument in _launch_arguments(node):
            held.visit(argument)
        if held.executable and held.argv and not _module_flag(node):
            checked = _argv_checked(nodes, bound)
            found.append(RelaunchCall(callee, excerpt(node), checked, node_span(source, node)))
    return found


def collect_python_relaunches(source: SourceText, module: ast.Module) -> list[RelaunchCall]:
    scopes: list[ast.AST] = [module]
    scopes.extend(
        node
        for node in ast.walk(module)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef)
    )
    found: list[RelaunchCall] = []
    for scope in scopes:
        found.extend(_scope_relaunches(source, scope))
    return found
