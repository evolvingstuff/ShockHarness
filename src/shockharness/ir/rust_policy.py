"""Placeholder, Boolean, process, sleep and predicate facts for Rust (milestone R2).

* STUB001: ``todo!()`` and ``unimplemented!()``.
* STUB003: a function named as a check whose whole body is ``true``, and every ``impl`` and
  ``trait`` with the trait it implements. A trait's provided method is a hook default when
  something implements the trait; a type's own method is a stub. A method in ``impl Trait
  for T`` answers the trait's question for that type (ripgrep's 69 ``is_switch``) and is not
  read at all.
* BOOL001: a ``true``/``false`` among more than one argument (Rust has no named arguments),
  except where the Boolean is the value being handled (``map_or``, an atomic's ``store``).
* PROCESS001: ``Command::new(...)`` and the chain built on it: the shell and its ``-c``,
  whether the command is built with ``format!``, and whether what ``status()``, ``output()``
  or ``spawn()`` gives back is dropped, returned, or read in the function. A command held in
  a variable and run later is only seen as read or not.
* SLEEP001: calls whose last segment is ``sleep``, resolved through the file's ``use``
  declarations; the rule keeps the ones ``rules.sleep.rust_sleep_apis`` lists.
"""

import re
from dataclasses import replace

from tree_sitter import Node

from shockharness.ir.model import (
    CHECK_ABSENT,
    MODULE_SCOPE,
    NO_CATALOG,
    NO_GUARDRAILS,
    PLACEHOLDER_NOT_IMPLEMENTED,
    BooleanArgument,
    CatalogFacts,
    ClassDecl,
    ConstantPredicate,
    GuardrailFacts,
    Placeholder,
    ProcessCall,
    SleepCall,
)
from shockharness.ir.rust_functions import FUNCTION_TYPES, dotted_path, impl_owner, scope_for
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.rust_paths import (
    RustFile,
    arguments_of,
    function_of,
    last_segment,
    macro_of,
    method_of,
    qualified_callee,
)
from shockharness.ir.rust_strings import string_text
from shockharness.ir.tree_sitter_common import is_within, node_span, node_text

CALL = "call_expression"
PLACEHOLDER_MACROS = frozenset({"todo", "unimplemented"})
BOOLEAN_LITERAL = "boolean_literal"
BOOLEAN_VALUE_METHODS = frozenset(
    {
        "map_or",
        "store",
        "swap",
        "fetch_and",
        "fetch_or",
        "fetch_xor",
        "fetch_nand",
        "compare_exchange",
        "compare_exchange_weak",
    }
)
DOT = "."
DYNAMIC = "<dynamic>"
PREDICATE = re.compile(
    r"^(is|has|can|should)_|^(check|validate|verify|authori[sz]e|authenticate|allow)"
)
TRUE = "true"
BLOCK = "block"
RETURN = "return_expression"
COMMENTS = frozenset({Kind.LINE_COMMENT, Kind.BLOCK_COMMENT})
COMMAND_NEW = "Command.new"
SHELLS = frozenset(
    {"sh", "bash", "zsh", "/bin/sh", "/bin/bash", "cmd", "cmd.exe", "powershell", "pwsh"}
)
SHELL_FLAGS = frozenset({"-c", "/c", "/C", "-Command"})
RUNNERS = frozenset({"status", "output", "spawn"})
UNWRAPPERS = frozenset({"unwrap", "expect"})
TRY = "try_expression"
AWAIT = "await_expression"
FORMAT = "format"
FIELD_EXPRESSION = "field_expression"
STRING_KINDS = frozenset({"string_literal", "raw_string_literal"})
SLEEP = "sleep"
LOOPS = frozenset({"for_expression", "while_expression", "loop_expression"})
ZERO_DURATION = re.compile(r"Duration::(from_(secs|millis|micros|nanos)\(0\)|ZERO)")
STATUS_READS = re.compile(r"\.(success|code|status)\b")
WILDCARD = "_"


def _chain_of(call: Node) -> list[tuple[str, Node]]:
    """The methods chained on ``call``, innermost first, each with its call."""
    chain: list[tuple[str, Node]] = []
    current = call
    while True:
        parent = current.parent
        outer = None if parent is None else parent.parent
        if parent is None or parent.type != FIELD_EXPRESSION or outer is None or outer.type != CALL:
            return chain
        method = method_of(outer)
        if method is None or method[0].id != current.id:
            return chain
        chain.append((method[1], outer))
        current = outer


def _result_holder(run: Node) -> Node:
    """What receives a runner's result, past ``?``, ``.await``, ``.unwrap()``."""
    current = run
    while current.parent is not None:
        parent = current.parent
        if parent.type in (TRY, AWAIT):
            current = parent
            continue
        outer = parent.parent
        if parent.type == FIELD_EXPRESSION and outer is not None and outer.type == CALL:
            method = method_of(outer)
            if method is not None and method[0].id == current.id and method[1] in UNWRAPPERS:
                current = outer
                continue
        break
    return current


def _is_dropped(value: Node) -> bool:
    parent = value.parent
    if parent is None:
        return False
    if parent.type == Kind.EXPRESSION_STATEMENT:
        return True
    pattern = parent.child_by_field_name(Field.PATTERN)
    return (
        parent.type == Kind.LET_DECLARATION
        and pattern is not None
        and node_text(pattern) == WILDCARD
    )


def _is_returned(value: Node) -> bool:
    """The value of a ``return``, or the last expression of a function's body."""
    parent = value.parent
    if parent is None:
        return False
    if parent.type == RETURN:
        return True
    return (
        parent.type == BLOCK
        and parent.parent is not None
        and parent.parent.type == Kind.FUNCTION_ITEM
        and parent.named_children[parent.named_child_count - 1].id == value.id
    )


def _literals_in(node: Node) -> list[str]:
    found: list[str] = []
    stack = [node]
    while len(stack) > 0:
        current = stack.pop()
        if current.type in STRING_KINDS:
            found.append(string_text(current))
            continue
        stack.extend(current.named_children)
    return found


class _Collector:
    def __init__(self, file: RustFile) -> None:
        self.file = file
        self.placeholders: list[Placeholder] = []
        self.booleans: list[BooleanArgument] = []
        self.processes: list[ProcessCall] = []
        self.sleeps: list[SleepCall] = []
        self.predicates: list[ConstantPredicate] = []
        self.classes: list[ClassDecl] = []

    def visit(self, node: Node, scope: str, function: Node | None, owner: str | None) -> None:
        is_trait_impl = owner is not None and DOT in owner
        if node.type in (CALL, Kind.MACRO_INVOCATION):
            self._placeholder(node, scope)
        if node.type == CALL and macro_of(node, self.file.expanded) is None:
            self._booleans(node)
            self._process(node, function)
            self._sleep(node)
        elif node.type == Kind.FUNCTION_ITEM and not is_trait_impl:
            self._predicate(node, owner)
        elif node.type in (Kind.IMPL_ITEM, Kind.TRAIT_ITEM):
            name, bases = impl_owner(node)
            self.classes.append(ClassDecl(name, bases, node_span(self.file.source, node)))

    def _placeholder(self, node: Node, scope: str) -> None:
        if macro_of(node, self.file.expanded) in PLACEHOLDER_MACROS:
            span = node_span(self.file.source, node)
            shown = self.file.shown(node)
            self.placeholders.append(Placeholder(PLACEHOLDER_NOT_IMPLEMENTED, shown, scope, span))

    def _callee_text(self, call: Node) -> str:
        callee = function_of(call)
        if callee is None:
            return DYNAMIC
        dotted = dotted_path(callee)
        if dotted is not None:
            return dotted
        method = method_of(call)
        if method is None:
            return DYNAMIC
        return f"{DYNAMIC}.{method[1]}"

    def _booleans(self, call: Node) -> None:
        arguments = arguments_of(call)
        method = method_of(call)
        if len(arguments) <= 1 or (method is not None and method[1] in BOOLEAN_VALUE_METHODS):
            return
        for position, argument in enumerate(arguments):
            if argument.type == BOOLEAN_LITERAL:
                self.booleans.append(
                    BooleanArgument(
                        callee=self._callee_text(call),
                        position=position,
                        text=self.file.shown(call),
                        span=node_span(self.file.source, argument),
                    )
                )

    def _predicate(self, function: Node, owner: str | None) -> None:
        name = function.child_by_field_name(Field.NAME)
        if name is None or PREDICATE.match(node_text(name)) is None or not _returns_true(function):
            return
        span = node_span(self.file.source, function)
        self.predicates.append(ConstantPredicate(node_text(name), owner, span))

    def _is_shell(self, call: Node, chain: list[tuple[str, Node]]) -> bool:
        program = arguments_of(call)
        if len(program) != 1 or program[0].type not in STRING_KINDS:
            return False
        if string_text(program[0]) not in SHELLS:
            return False
        passed = [text for _name, link in chain for text in _literals_in(link)]
        return any(text in SHELL_FLAGS for text in passed)

    def _is_built(self, chain: list[tuple[str, Node]]) -> bool:
        """An argument built with ``format!`` from something, or by concatenation."""
        for _name, link in chain:
            for argument in arguments_of(link):
                if macro_of(argument, self.file.expanded) == FORMAT:
                    written = self.file.written(argument)
                    if len(arguments_of(argument)) > 1 or "{" in written:
                        return True
                if argument.type == Kind.BINARY_EXPRESSION:
                    return True
        return False

    def _process(self, call: Node, function: Node | None) -> None:
        callee = qualified_callee(call, self.file.names)
        if callee is None or not callee.endswith(COMMAND_NEW) or function is None:
            return
        chain = _chain_of(call)
        runs = [link for name, link in chain if name in RUNNERS]
        holder = None if len(runs) == 0 else _result_holder(runs[len(runs) - 1])
        self.processes.append(
            ProcessCall(
                callee=callee,
                text=self.file.shown(call),
                shell=self._is_shell(call, chain),
                interpolated=self._is_built(chain),
                check=CHECK_ABSENT,
                discarded=holder is not None and _is_dropped(holder),
                status_read=STATUS_READS.search(self.file.written(function)) is not None,
                returned=holder is not None and _is_returned(holder),
                span=node_span(self.file.source, call),
            )
        )

    def _sleep(self, call: Node) -> None:
        callee = qualified_callee(call, self.file.names)
        if callee is None or last_segment(callee) != SLEEP:
            return
        arguments = arguments_of(call)
        zero = (
            len(arguments) == 0 or ZERO_DURATION.search(self.file.written(arguments[0])) is not None
        )
        span = node_span(self.file.source, call)
        self.sleeps.append(SleepCall(callee, self.file.shown(call), _in_loop(call), zero, span))


def _in_loop(call: Node) -> bool:
    return is_within(call, LOOPS, FUNCTION_TYPES)


def _returns_true(function: Node) -> bool:
    body = function.child_by_field_name(Field.BODY)
    if body is None:
        return False
    parts = [c for c in body.named_children if c.type not in COMMENTS]
    if len(parts) != 1:
        return False
    value = parts[0]
    if value.type == Kind.EXPRESSION_STATEMENT and value.named_child_count == 1:
        value = value.named_children[0]
    if value.type == RETURN and value.named_child_count == 1:
        value = value.named_children[0]
    return node_text(value) == TRUE


def collect_rust_policy(file: RustFile, root: Node) -> tuple[GuardrailFacts, CatalogFacts]:
    collector = _Collector(file)
    stack: list[tuple[Node, str, Node | None, str | None]] = [(root, MODULE_SCOPE, None, None)]
    while len(stack) > 0:
        node, scope, function, owner = stack.pop()
        collector.visit(node, scope, function, owner)
        inner = scope_for(node, scope)
        held = node if node.type in FUNCTION_TYPES else function
        holder = owner
        if node.type in (Kind.IMPL_ITEM, Kind.TRAIT_ITEM):
            holder = impl_owner(node)[0]
        stack.extend((child, inner, held, holder) for child in reversed(node.children))
    guardrails = replace(
        NO_GUARDRAILS,
        placeholders=tuple(sorted(collector.placeholders, key=lambda p: (p.span, p.kind))),
        boolean_arguments=tuple(sorted(collector.booleans, key=lambda b: (b.span, b.position))),
    )
    catalog = replace(
        NO_CATALOG,
        process_calls=tuple(sorted(collector.processes, key=lambda c: c.span)),
        sleeps=tuple(sorted(collector.sleeps, key=lambda c: (c.span, c.callee))),
        constant_predicates=tuple(sorted(collector.predicates, key=lambda p: p.span)),
        classes=tuple(collector.classes),
    )
    return guardrails, catalog
