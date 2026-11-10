"""TYPE001's escapes in Rust (milestone R4): where the code tells the compiler to stop
checking.

* ``unsafe``: a block, and an ``unsafe fn``, ``unsafe impl`` or ``unsafe trait``.
* ``mem::transmute`` (any path ending in ``transmute``): a type asserted, never checked.
* ``x as u8`` and the other narrower integers (``i8``, ``u16``, ``i16``, ``u32``, ``i32``):
  the value is cut to fit without a check. A literal operand is the compiler's to judge
  (``overflowing_literals``) and is left out; so is a wider target (``as u64``), where
  nothing is cut.
"""

from tree_sitter import Node

from shockharness.ir.model import (
    TYPE_ESCAPE_CAST,
    TYPE_ESCAPE_NARROWING,
    TYPE_ESCAPE_UNSAFE,
    TypeEscape,
)
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.rust_paths import DOT, RustFile, function_of, last_segment
from shockharness.ir.tree_sitter_common import node_span, node_text

UNSAFE = "unsafe"
UNSAFE_BLOCK = "unsafe_block"
FUNCTION_MODIFIERS = "function_modifiers"
CALL = "call_expression"
TRANSMUTE = "transmute"
NARROW_INTEGERS = frozenset({"u8", "i8", "u16", "i16", "u32", "i32"})
LITERAL_OPERANDS = frozenset(
    {Kind.INTEGER_LITERAL, Kind.FLOAT_LITERAL, "char_literal", "boolean_literal"}
)
UNSAFE_ITEMS = frozenset({Kind.FUNCTION_ITEM, Kind.IMPL_ITEM, Kind.TRAIT_ITEM})


def _declares_unsafe(node: Node) -> bool:
    """``unsafe fn``, ``unsafe impl`` or ``unsafe trait``."""
    holders = [node, *(c for c in node.children if c.type == FUNCTION_MODIFIERS)]
    return any(c.type == UNSAFE for holder in holders for c in holder.children)


def _heading(node: Node, file: RustFile) -> str:
    """An item as written up to its body: ``unsafe impl Send for Handle``."""
    body = node.child_by_field_name(Field.BODY)
    end = node.end_byte
    if body is not None:
        end = body.start_byte
    return " ".join(file.original[node.start_byte : end].decode("utf-8", "replace").split())


def _unsafe(node: Node, file: RustFile) -> TypeEscape | None:
    span = node_span(file.source, node)
    if node.type == UNSAFE_BLOCK:
        return TypeEscape(TYPE_ESCAPE_UNSAFE, file.shown(node), span)
    if node.type in UNSAFE_ITEMS and _declares_unsafe(node):
        return TypeEscape(TYPE_ESCAPE_UNSAFE, _heading(node, file), span)
    return None


def _transmute(node: Node, file: RustFile) -> TypeEscape | None:
    callee = function_of(node) if node.type == CALL else None
    if callee is None:
        return None
    called = node_text(callee).replace("::", DOT)
    if last_segment(called) != TRANSMUTE and called != TRANSMUTE:
        return None
    return TypeEscape(TYPE_ESCAPE_CAST, file.shown(node), node_span(file.source, node))


def _narrowing(node: Node, file: RustFile) -> TypeEscape | None:
    if node.type != Kind.TYPE_CAST_EXPRESSION:
        return None
    target = node.child_by_field_name(Field.TYPE)
    value = node.child_by_field_name(Field.VALUE)
    if target is None or value is None or node_text(target) not in NARROW_INTEGERS:
        return None
    if value.type in LITERAL_OPERANDS:
        return None
    return TypeEscape(TYPE_ESCAPE_NARROWING, file.shown(node), node_span(file.source, node))


ESCAPES = (_unsafe, _transmute, _narrowing)


def collect_rust_escapes(file: RustFile, root: Node) -> tuple[TypeEscape, ...]:
    found: list[TypeEscape] = []
    stack = [root]
    while len(stack) > 0:
        node = stack.pop()
        if node.type in (Kind.MACRO_DEFINITION, Kind.TOKEN_TREE):
            continue
        found.extend(e for e in (escape(node, file) for escape in ESCAPES) if e is not None)
        stack.extend(node.children)
    return tuple(sorted(found, key=lambda e: (e.span, e.kind)))
