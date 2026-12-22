"""Standalone assertion scripts: JavaScript files that verify by running (``node
verify-map.cjs``) and asserting with Node's own module, with no test framework.

The question is which assertions *run* when the script does, so importing the module, or
writing an assertion in a function nothing uses, is no verification. The walk starts at
the top level and follows named functions from the places that use them:

* A function declared by name (``function check() {}``, ``const check = () => {}``) runs
  when code that runs mentions it: a call, or a mention as a value (``seeds.forEach(check)``).
* A function with no name of its own (a callback, an immediately called function, a method
  of an object or class) counts as part of the code it is written in.
* Exporting a function does not run it.

Left out, because it cannot run or cannot fail the script: code after an unconditional
``return``, ``throw``, ``break``, ``continue`` or ``process.exit()`` in its block; the dead
side of a literal condition (``if (false)``, ``while (0)``, ``false && ...``); a ``try``
body whose ``catch`` is empty; and a promise whose ``.catch`` handler is empty.
"""

from tree_sitter import Node

from shockharness.ir.javascript_assertions import (
    AssertNames,
    assert_method,
    collapse,
    is_falsy_literal,
    is_tautology,
    is_truthy_literal,
)
from shockharness.ir.javascript_nodes import Field, Kind
from shockharness.ir.model import NO_SCRIPT, ScriptCheck, ScriptFacts, Span, Tautology
from shockharness.ir.tree_sitter_common import (
    call_arguments,
    node_span,
    node_text,
    unwrap_parentheses,
    walk_nodes,
)
from shockharness.source import SourceText

SCRIPT_NAME = "<script>"
NAME_SEPARATOR = " > "
FUNCTION_VALUES = frozenset(
    {
        Kind.ARROW_FUNCTION,
        Kind.FUNCTION_EXPRESSION,
        Kind.FUNCTION,
        Kind.GENERATOR_FUNCTION,
    }
)
FUNCTION_DECLARATIONS = frozenset({Kind.FUNCTION_DECLARATION, Kind.GENERATOR_FUNCTION_DECLARATION})
MENTIONS = frozenset({Kind.IDENTIFIER, Kind.SHORTHAND_PROPERTY_IDENTIFIER})
BLOCKS = frozenset({Kind.PROGRAM, Kind.STATEMENT_BLOCK, Kind.SWITCH_CASE, Kind.SWITCH_DEFAULT})
LEAVING = frozenset(
    {Kind.RETURN_STATEMENT, Kind.THROW_STATEMENT, Kind.BREAK_STATEMENT, Kind.CONTINUE_STATEMENT}
)
CONDITIONAL = frozenset({Kind.IF_STATEMENT, Kind.TERNARY_EXPRESSION})
PROCESS_EXIT = "process.exit"
CATCH = "catch"
AND = "&&"
OR = "||"
MODULE_EXPORTS = "module.exports"
EXPORTS_MEMBER = "exports."
# The conditions that ask "was this file run directly?".
MAIN_GUARDS = ("require.main", "import.meta.main", "import.meta.url")


def body_empty(function: Node) -> bool:
    body = function.child_by_field_name(Field.BODY)
    if body is None or body.type != Kind.STATEMENT_BLOCK:
        return False
    return all(child.type == Kind.COMMENT for child in body.named_children)


def _discards(handler: Node) -> bool:
    """A ``.catch`` argument that does nothing: ``() => {}``, ``() => null``."""
    if handler.type not in FUNCTION_VALUES:
        return False
    body = handler.child_by_field_name(Field.BODY)
    if body is None or body.type == Kind.STATEMENT_BLOCK:
        return body_empty(handler)
    return is_falsy_literal(body) or body.type == Kind.UNDEFINED


def _literal_truth(condition: Node | None) -> bool | None:
    """The value of a condition that is a literal, None when it is decided at run time."""
    if condition is None:
        return None
    value = unwrap_parentheses(condition)
    if is_truthy_literal(value):
        return True
    return False if is_falsy_literal(value) else None


def _member_call(node: Node) -> tuple[Node, str] | None:
    """(object, method) of ``object.method(...)``."""
    function = node.child_by_field_name(Field.FUNCTION)
    if node.type != Kind.CALL_EXPRESSION or function is None:
        return None
    target = function.child_by_field_name(Field.OBJECT)
    member = function.child_by_field_name(Field.PROPERTY)
    if target is None or member is None:
        return None
    return target, node_text(member)


def _leaves(statement: Node) -> bool:
    """Nothing after this statement runs in its block."""
    if statement.type in LEAVING:
        return True
    if statement.type != Kind.EXPRESSION_STATEMENT or len(statement.named_children) == 0:
        return False
    call = statement.named_children[0]
    function = call.child_by_field_name(Field.FUNCTION)
    return (
        call.type == Kind.CALL_EXPRESSION
        and function is not None
        and collapse(node_text(function)) == PROCESS_EXIT
    )


def _dead_side(node: Node) -> Node | None:
    """The branch a literal condition switches off."""
    if node.type in CONDITIONAL:
        truth = _literal_truth(node.child_by_field_name(Field.CONDITION))
        if truth is None:
            return None
        return node.child_by_field_name(Field.ALTERNATIVE if truth else Field.CONSEQUENCE)
    if node.type == Kind.WHILE_STATEMENT:
        truth = _literal_truth(node.child_by_field_name(Field.CONDITION))
        return node.child_by_field_name(Field.BODY) if truth is False else None
    if node.type == Kind.BINARY_EXPRESSION:
        operator = node.child_by_field_name(Field.OPERATOR)
        truth = _literal_truth(node.child_by_field_name(Field.LEFT))
        if operator is None or truth is None:
            return None
        if (node_text(operator), truth) in ((AND, False), (OR, True)):
            return node.child_by_field_name(Field.RIGHT)
    return None


def _swallowed(node: Node) -> Node | None:
    """The part of the node whose failure an empty handler discards."""
    if node.type == Kind.TRY_STATEMENT:
        handler = node.child_by_field_name(Field.HANDLER)
        if handler is not None and body_empty(handler):
            return node.child_by_field_name(Field.BODY)
        return None
    call = _member_call(node)
    if call is None or call[1] != CATCH:
        return None
    arguments = call_arguments(node)
    if len(arguments) == 1 and _discards(arguments[0]):
        return node.child_by_field_name(Field.FUNCTION)
    return None


def _running_children(node: Node) -> list[Node]:
    """The children that can run, and whose failure is not discarded, when ``node`` runs."""
    children = list(node.children)
    if node.type in BLOCKS:
        for index, child in enumerate(children):
            if _leaves(child):
                return children[: index + 1]
        return children
    skipped = [part for part in (_dead_side(node), _swallowed(node)) if part is not None]
    return [child for child in children if child not in skipped]


def _exports(node: Node) -> bool:
    """``module.exports = ...``, ``exports.name = ...`` and ``module.exports.name = ...``."""
    if node.type != Kind.ASSIGNMENT_EXPRESSION:
        return False
    left = node.child_by_field_name(Field.LEFT)
    if left is None or left.type != Kind.MEMBER_EXPRESSION:
        return False
    target = collapse(node_text(left))
    return target.startswith((MODULE_EXPORTS, EXPORTS_MEMBER))


def _export_only(node: Node) -> bool:
    """Code that hands a value out without running it. ``export const x = build()`` is a
    declaration and does run."""
    if node.type == Kind.EXPORT_STATEMENT:
        return node.child_by_field_name(Field.DECLARATION) is None
    return _exports(node)


def _is_main_guard(node: Node) -> bool:
    if node.type != Kind.IF_STATEMENT:
        return False
    condition = node.child_by_field_name(Field.CONDITION)
    if condition is None:
        return False
    text = collapse(node_text(condition))
    return any(guard in text for guard in MAIN_GUARDS)


class _Unit:
    """The top level or one named function, while it is being counted."""

    def __init__(self, name: str, node: Node, function: Node) -> None:
        self.name = name
        self.node = node  # what declares it
        self.function = function
        self.written = 0
        self.running = 0
        self.tautologies: list[Tautology] = []


def _named_function(node: Node) -> tuple[str, Node] | None:
    """(name, function) for a function declared under a name of its own."""
    name = node.child_by_field_name(Field.NAME)
    if name is None:
        return None
    if node.type in FUNCTION_DECLARATIONS:
        return node_text(name), node
    if node.type != Kind.VARIABLE_DECLARATOR or name.type != Kind.IDENTIFIER:
        return None
    value = node.child_by_field_name(Field.VALUE)
    if value is None:
        return None
    function = unwrap_parentheses(value)
    if function.type not in FUNCTION_VALUES:
        return None
    return node_text(name), function


class _Script:
    def __init__(self, source: SourceText, root: Node, names: AssertNames) -> None:
        self.source = source
        self.root = root
        self.names = names
        self.top = _Unit(SCRIPT_NAME, root, root)
        self.units: dict[int, _Unit] = {root.id: self.top}  # by declaring node
        self.by_name: dict[str, list[_Unit]] = {}

    def index(self) -> None:
        """Every named function as a unit, and the assertions written in each unit."""
        stack: list[tuple[Node, _Unit]] = [(self.root, self.top)]
        while len(stack) > 0:
            node, unit = stack.pop()
            named = _named_function(node)
            if named is not None:
                name, function = named
                qualified = name
                if unit is not self.top:
                    qualified = f"{unit.name}{NAME_SEPARATOR}{name}"
                unit = _Unit(qualified, node, function)
                self.units[node.id] = unit
                self.by_name.setdefault(name, []).append(unit)
            if node.type == Kind.CALL_EXPRESSION and assert_method(node, self.names) is not None:
                unit.written += 1
            stack.extend((child, unit) for child in node.children)

    def run(self) -> None:
        """Follow what runs from the top level into the functions it uses."""
        started = {self.root.id}
        waiting = [self.top]
        while len(waiting) > 0:
            unit = waiting.pop()
            for name in self._run_unit(unit):
                if name not in self.by_name:
                    continue
                for used in self.by_name[name]:
                    if used.node.id not in started:
                        started.add(used.node.id)
                        waiting.append(used)

    def _run_unit(self, unit: _Unit) -> set[str]:
        """Count the unit's running assertions; the names its running code mentions."""
        mentioned: set[str] = set()
        stack = [unit.function]
        while len(stack) > 0:
            node = stack.pop()
            if (node.id in self.units and node.id != unit.node.id) or _export_only(node):
                continue
            if node.type in MENTIONS:
                mentioned.add(node_text(node))
            if node.type == Kind.CALL_EXPRESSION and assert_method(node, self.names) is not None:
                unit.running += 1
                if is_tautology(node, self.names):
                    text = collapse(node_text(node))
                    unit.tautologies.append(Tautology(text, node_span(self.source, node)))
            stack.extend(_running_children(node))
        return mentioned

    def checks(self) -> tuple[ScriptCheck, ...]:
        """The units by name; functions of the same name in one scope chain are one."""
        merged: dict[str, ScriptCheck] = {}
        for unit in self.units.values():
            span = node_span(self.source, unit.node)
            check = ScriptCheck(
                name=unit.name,
                span=Span(span.line, span.column, span.line, span.column),
                assertions=unit.running,
                unrun=unit.written - unit.running,
                tautologies=tuple(sorted(unit.tautologies, key=lambda t: (t.span, t.text))),
                body_empty=body_empty(unit.function),
            )
            if unit.name in merged:
                check = _merge(merged[unit.name], check)
            merged[unit.name] = check
        return tuple(sorted(merged.values(), key=lambda c: (c.span, c.name)))


def _merge(one: ScriptCheck, other: ScriptCheck) -> ScriptCheck:
    return ScriptCheck(
        name=one.name,
        span=min(one.span, other.span),
        assertions=one.assertions + other.assertions,
        unrun=one.unrun + other.unrun,
        tautologies=one.tautologies + other.tautologies,
        body_empty=one.body_empty and other.body_empty,
    )


def _standalone(root: Node) -> bool:
    nodes = walk_nodes(root)
    if any(_is_main_guard(node) for node in nodes):
        return True
    return not any(node.type == Kind.EXPORT_STATEMENT or _exports(node) for node in nodes)


def collect_script(source: SourceText, root: Node, names: AssertNames) -> ScriptFacts:
    """The script's units, for a file that binds Node's assertion module."""
    if not names.bound:
        return NO_SCRIPT
    script = _Script(source, root, names)
    script.index()
    script.run()
    return ScriptFacts(standalone=_standalone(root), checks=script.checks())
