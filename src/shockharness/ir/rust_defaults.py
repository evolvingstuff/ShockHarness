"""Default and fallback facts for Rust (milestone R2), the shapes DEF002-DEF006 judge.

* DEF002: a map or slice read with a fallback (``m.get(k).unwrap_or(&d)``, seen through
  ``.cloned()`` and the like), and ``m.entry(k).or_insert(v)``, ``.or_default()``.
* DEF004: ``unwrap_or``, ``unwrap_or_default``, ``map_or``, ``map_or_else`` on any other
  receiver, and ``unwrap_or_else(|| v)``. With no types the receiver may be an ``Option``
  or a ``Result``, so these are approximate. A closure that panics or exits
  (``|| panic!(...)``) substitutes nothing and is not one.
* DEF006: ``env::var("X")`` with any of those, and the variable read through ``.ok()``.

DEF001 and DEF003 have no Rust form (no parameter defaults, no truthiness). DEF005 comes
from the catch facts (``.unwrap_or_else(|e| v)``, ``Err(_) => v``).
"""

from tree_sitter import Node

from shockharness.ir.model import (
    CONFIDENCE_APPROXIMATE,
    CONFIDENCE_EXACT,
    CONTEXT_ARGUMENT,
    CONTEXT_ASSIGNMENT,
    CONTEXT_EXPRESSION,
    CONTEXT_RETURN,
    FAMILY_CONFIGURATION,
    FAMILY_MAPPING,
    FAMILY_NULLISH,
    KIND_ENV_GET,
    KIND_ENV_GET_IMPLICIT,
    KIND_MAPPING_GET,
    KIND_NULLISH_COALESCE,
    MODULE_SCOPE,
    DefaultFact,
)
from shockharness.ir.rust_catches import diverges, is_env_read, is_literal_like
from shockharness.ir.rust_functions import closure_parameters, scope_for
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.rust_paths import RustFile, arguments_of, method_of
from shockharness.ir.tree_sitter_common import node_span

OK = "ok"
GET = "get"
ENTRY = "entry"
UNWRAP_OR = "unwrap_or"
UNWRAP_OR_DEFAULT = "unwrap_or_default"
UNWRAP_OR_ELSE = "unwrap_or_else"
MAP_OR = "map_or"
MAP_OR_ELSE = "map_or_else"
FALLBACK_METHODS = frozenset({UNWRAP_OR, UNWRAP_OR_DEFAULT, UNWRAP_OR_ELSE, MAP_OR, MAP_OR_ELSE})
ENTRY_METHODS = frozenset({"or_insert", "or_insert_with", "or_insert_with_key", "or_default"})
# Methods between a read and its fallback that do not change what is absent.
PASSED_THROUGH = frozenset(
    {"cloned", "copied", "as_ref", "as_deref", "as_mut", "map", "and_then", "filter", "to_owned"}
)
TYPE_DEFAULT = "the type's default"
CONTEXTS = {
    Kind.LET_DECLARATION: CONTEXT_ASSIGNMENT,
    "assignment_expression": CONTEXT_ASSIGNMENT,
    "return_expression": CONTEXT_RETURN,
    "arguments": CONTEXT_ARGUMENT,
}
NULLISH_DETAIL = "an absent value or an error becomes a default the caller cannot tell from a value"
MAPPING_DETAIL = "a missing key becomes a default the caller cannot tell from a stored value"
ENTRY_DETAIL = "a missing key is created with this value"
ENV_DETAIL = "a missing variable silently becomes a built-in value"
ENV_IMPLICIT_DETAIL = "environment variable read as optional; a missing one is None"


def _context(node: Node) -> str:
    parent = node.parent
    if parent is None or parent.type not in CONTEXTS:
        return CONTEXT_EXPRESSION
    return CONTEXTS[parent.type]


def _read_behind(receiver: Node) -> Node:
    """The call ``receiver`` comes from, past methods that keep what is absent."""
    current = receiver
    while True:
        method = method_of(current)
        if method is None or method[1] not in PASSED_THROUGH:
            return current
        current = method[0]


def _closure_value(closure: Node) -> Node:
    body = closure.child_by_field_name(Field.BODY)
    if body is None:
        return closure
    return body


class _Collector:
    def __init__(self, file: RustFile) -> None:
        self.file = file
        self.facts: list[DefaultFact] = []

    def _add(
        self,
        node: Node,
        scope: str,
        family_kind: tuple[str, str],
        subject: str,
        fallback: tuple[str, bool],
        confidence: str,
        detail: str,
    ) -> None:
        family, kind = family_kind
        text, constant = fallback
        self.facts.append(
            DefaultFact(
                span=node_span(self.file.source, node),
                scope=scope,
                family=family,
                kind=kind,
                subject=subject,
                fallback=text,
                fallback_constant=constant,
                context=_context(node),
                confidence=confidence,
                detail=detail,
            )
        )

    def visit(self, node: Node, scope: str) -> None:
        method = method_of(node)
        if method is None:
            return
        receiver, name = method
        if name in FALLBACK_METHODS:
            self._fallback(node, scope, receiver, name)
        elif name in ENTRY_METHODS:
            self._entry(node, scope, receiver, name)
        elif name == OK and is_env_read(receiver, self.file.names):
            self._optional_variable(node, scope, receiver)

    def _fallback_value(self, call: Node, name: str) -> tuple[str, bool] | None:
        """(the fallback as written, whether it is constant-shaped); ``None`` when the
        method's closure takes the error, which is the catch facts' to read, or never
        returns (``|| panic!(...)``), which substitutes nothing."""
        arguments = arguments_of(call)
        if name == UNWRAP_OR_DEFAULT or len(arguments) == 0:
            return TYPE_DEFAULT, True
        value = arguments[0]
        if name in (UNWRAP_OR_ELSE, MAP_OR_ELSE) and value.type == Kind.CLOSURE_EXPRESSION:
            parameters = value.child_by_field_name(Field.PARAMETERS)
            if parameters is not None and len(closure_parameters(parameters)) > 0:
                return None
            value = _closure_value(value)
            if diverges(value, self.file):
                return None
        return self.file.shown(value), is_literal_like(value, self.file)

    def _fallback(self, node: Node, scope: str, receiver: Node, name: str) -> None:
        if is_env_read(receiver, self.file.names):
            self._variable(node, scope, receiver, name)
            return
        fallback = self._fallback_value(node, name)
        if fallback is None:
            return
        subject = self.file.shown(receiver)
        behind = method_of(_read_behind(receiver))
        if behind is not None and behind[1] == GET:
            family = (FAMILY_MAPPING, KIND_MAPPING_GET)
            self._add(node, scope, family, subject, fallback, CONFIDENCE_EXACT, MAPPING_DETAIL)
            return
        family = (FAMILY_NULLISH, KIND_NULLISH_COALESCE)
        self._add(node, scope, family, subject, fallback, CONFIDENCE_APPROXIMATE, NULLISH_DETAIL)

    def _variable_name(self, read: Node) -> str:
        current = read
        while True:
            method = method_of(current)
            if method is None:
                break
            current = method[0]
        arguments = arguments_of(current)
        return self.file.shown(arguments[0]) if len(arguments) > 0 else self.file.shown(read)

    def _variable(self, node: Node, scope: str, receiver: Node, name: str) -> None:
        arguments = arguments_of(node)
        fallback = (TYPE_DEFAULT, True)
        if name != UNWRAP_OR_DEFAULT and len(arguments) > 0:
            value = arguments[0]
            if value.type == Kind.CLOSURE_EXPRESSION:
                value = _closure_value(value)
            fallback = (self.file.shown(value), is_literal_like(value, self.file))
        family = (FAMILY_CONFIGURATION, KIND_ENV_GET)
        subject = self._variable_name(receiver)
        self._add(node, scope, family, subject, fallback, CONFIDENCE_EXACT, ENV_DETAIL)

    def _optional_variable(self, node: Node, scope: str, receiver: Node) -> None:
        parent = node.parent
        if parent is not None and method_of_parent(parent):
            return  # a fallback follows, reported there
        family = (FAMILY_CONFIGURATION, KIND_ENV_GET_IMPLICIT)
        subject = self._variable_name(receiver)
        self._add(
            node, scope, family, subject, ("None", True), CONFIDENCE_EXACT, ENV_IMPLICIT_DETAIL
        )

    def _entry(self, node: Node, scope: str, receiver: Node, name: str) -> None:
        behind = method_of(receiver)
        if behind is None or behind[1] != ENTRY:
            return
        arguments = arguments_of(node)
        fallback = (TYPE_DEFAULT, True)
        if len(arguments) > 0:
            fallback = (self.file.shown(arguments[0]), is_literal_like(arguments[0], self.file))
        family = (FAMILY_MAPPING, KIND_MAPPING_GET)
        self._add(
            node, scope, family, self.file.shown(receiver), fallback, CONFIDENCE_EXACT, ENTRY_DETAIL
        )


def method_of_parent(parent: Node) -> bool:
    """``node`` is the receiver of a fallback method."""
    if parent.type != "field_expression" or parent.parent is None:
        return False
    method = method_of(parent.parent)
    return method is not None and method[1] in FALLBACK_METHODS


def collect_rust_defaults(file: RustFile, root: Node) -> tuple[DefaultFact, ...]:
    collector = _Collector(file)
    stack: list[tuple[Node, str]] = [(root, MODULE_SCOPE)]
    while len(stack) > 0:
        node, scope = stack.pop()
        collector.visit(node, scope)
        inner = scope_for(node, scope)
        stack.extend((child, inner) for child in reversed(node.children))
    return tuple(sorted(collector.facts, key=lambda fact: fact.span))
