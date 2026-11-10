"""String, sentinel and disguised-number facts for Rust (milestone R2).

* MAGIC002 reads every string literal outside attributes and opaque macros with where it
  stands: an argument (with its callee; a macro's and ``.expect``'s written ``name!``, so
  the message callees can name them), a subscript, a comparison (``==``, ``!=``, a
  ``match`` pattern), or a value.
* MAGIC003 reads numbers bound by ``let``, assigned, returned, passed, or given to a struct
  field. A ``const`` or ``static`` already has its name.
* MAGIC005 reads numbers written as something else: ``"  ".len()``, ``"30".parse()``,
  ``i32::from_str("30")`` and numbers inside a literal handed to ``serde_json::from_str``.
"""

from tree_sitter import Node

from shockharness.ir.javascript_disguises import converted_number
from shockharness.ir.model import (
    DISGUISE_CONVERSION,
    DISGUISE_LENGTH,
    DISGUISE_PARSED,
    MODULE_SCOPE,
    SENTINEL_ARGUMENT,
    SENTINEL_ASSIGN,
    SENTINEL_ENTRY,
    SENTINEL_RETURN,
    STRING_ARGUMENT,
    STRING_COMPARE,
    STRING_SUBSCRIPT,
    STRING_VALUE,
    Disguise,
    SentinelUse,
    StringUse,
)
from shockharness.ir.python_disguises import TEXT_LIMIT, numbers_in
from shockharness.ir.rust_functions import dotted_path, scope_for
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.rust_numbers import parse_rust_number
from shockharness.ir.rust_paths import (
    RustFile,
    arguments_of,
    function_of,
    macro_of,
    method_of,
    qualified_callee,
    text_of,
)
from shockharness.ir.tree_sitter_common import node_span, node_text

STRING_KINDS = frozenset({"string_literal", "raw_string_literal"})
NUMBERS = frozenset({Kind.INTEGER_LITERAL, Kind.FLOAT_LITERAL})
UNOPENED = frozenset(
    {Kind.ATTRIBUTE_ITEM, Kind.INNER_ATTRIBUTE_ITEM, Kind.MACRO_DEFINITION, Kind.TOKEN_TREE}
)
COMPARISONS = frozenset({"==", "!="})
PATTERN_PARENTS = frozenset({"match_pattern", "or_pattern"})
ARGUMENTS = "arguments"
CALL = "call_expression"
INDEX = "index_expression"
RETURN = "return_expression"
ASSIGNMENT = "assignment_expression"
FIELD_INITIALIZER = "field_initializer"
MINUS = "-"
LENGTH = "len"
PARSE = "parse"
EXPECT = "expect"
MARK = "!"
INTEGER_TYPES = ("i8", "i16", "i32", "i64", "i128", "isize", "u8", "u16", "u32", "u64", "u128")
NUMBER_TYPES = (*INTEGER_TYPES, "usize", "f32", "f64")
FROM_STR = frozenset(f"{t}.from_str" for t in NUMBER_TYPES)
PARSERS = frozenset({"serde_json.from_str", "toml.from_str", "serde_yaml.from_str"})


def string_text(node: Node) -> str:
    """The contents of a string literal, escapes as written."""
    return "".join(node_text(c) for c in node.named_children)


def _message_name(call: Node, file: RustFile) -> str | None:
    """``name!`` for a macro call or ``.expect``: their string is a message."""
    macro = macro_of(call, file.expanded)
    if macro is not None:
        return macro + MARK
    method = method_of(call)
    if method is not None and method[1] == EXPECT:
        return EXPECT + MARK
    return None


def _callee(call: Node, file: RustFile) -> str:
    named = _message_name(call, file)
    if named is not None:
        return named
    callee = function_of(call)
    dotted = None if callee is None else dotted_path(callee)
    if dotted is not None:
        return dotted
    method = method_of(call)
    if method is None:
        return ""
    return method[1]


def _string_position(node: Node, file: RustFile) -> tuple[str, str]:
    parent = node.parent
    if parent is None:
        return STRING_VALUE, ""
    if parent.type == ARGUMENTS and parent.parent is not None and parent.parent.type == CALL:
        return STRING_ARGUMENT, _callee(parent.parent, file)
    if parent.type == INDEX:
        return STRING_SUBSCRIPT, ""
    if parent.type in PATTERN_PARENTS:
        return STRING_COMPARE, ""
    if parent.type == Kind.BINARY_EXPRESSION:
        operator = parent.child_by_field_name(Field.OPERATOR)
        if operator is not None and node_text(operator) in COMPARISONS:
            return STRING_COMPARE, ""
    return STRING_VALUE, ""


def _folded_number(node: Node) -> tuple[float, Node] | None:
    negative = False
    current = node
    while current.type == Kind.UNARY_EXPRESSION and current.child_count > 0:
        if node_text(current.children[0]) != MINUS or current.named_child_count != 1:
            return None
        negative = not negative
        current = current.named_children[0]
    if current.type not in NUMBERS:
        return None
    value = float(parse_rust_number(node_text(current)))
    return (-value if negative else value), node


class _Collector:
    def __init__(self, file: RustFile) -> None:
        self.file = file
        self.strings: list[StringUse] = []
        self.sentinels: list[SentinelUse] = []
        self.disguises: list[Disguise] = []

    def visit(self, node: Node, scope: str) -> None:
        kind = node.type
        if kind in STRING_KINDS:
            position, callee = _string_position(node, self.file)
            span = node_span(self.file.source, node)
            self.strings.append(StringUse(span, string_text(node), position, callee))
        elif kind == RETURN and node.named_child_count == 1:
            self._sentinel(node.named_children[0], SENTINEL_RETURN, "")
        elif kind == Kind.LET_DECLARATION:
            target = text_of(node.child_by_field_name(Field.PATTERN))
            self._sentinel(node.child_by_field_name(Field.VALUE), SENTINEL_ASSIGN, target)
        elif kind == ASSIGNMENT:
            target = text_of(node.child_by_field_name(Field.LEFT))
            self._sentinel(node.child_by_field_name(Field.RIGHT), SENTINEL_ASSIGN, target)
        elif kind == FIELD_INITIALIZER:
            target = text_of(node.child_by_field_name(Field.FIELD))
            self._sentinel(node.child_by_field_name(Field.VALUE), SENTINEL_ENTRY, target)
        elif kind == CALL:
            self._call(node, scope)

    def _sentinel(self, node: Node | None, kind: str, target: str) -> None:
        if node is None:
            return
        folded = _folded_number(node)
        if folded is None:
            return
        value, outer = folded
        raw = node_text(outer)[:TEXT_LIMIT]
        span = node_span(self.file.source, outer)
        self.sentinels.append(SentinelUse(span, value, raw, kind, target))

    def _call(self, call: Node, scope: str) -> None:
        if macro_of(call, self.file.expanded) is None:
            target = _callee(call, self.file)
            for argument in arguments_of(call):
                self._sentinel(argument, SENTINEL_ARGUMENT, target)
        found = _length(call)
        if found is None:
            found = _conversion(call, self.file)
        if found is not None:
            kind, values = found
            shown = self.file.written(call).replace("\n", " ")[:TEXT_LIMIT]
            span = node_span(self.file.source, call)
            self.disguises.append(Disguise(span, kind, values, shown, scope))


def _length(call: Node) -> tuple[str, tuple[int | float, ...]] | None:
    """``"  ".len()`` of a whitespace literal."""
    method = method_of(call)
    if method is None or method[1] != LENGTH or method[0].type not in STRING_KINDS:
        return None
    text = string_text(method[0])
    if text == "" or not text.isspace():
        return None
    return DISGUISE_LENGTH, (len(text),)


def _conversion(call: Node, file: RustFile) -> tuple[str, tuple[int | float, ...]] | None:
    """``"30".parse()``, ``i32::from_str("30")``, ``serde_json::from_str("[2, 3]")``."""
    method = method_of(call)
    if method is not None and method[1] == PARSE and method[0].type in STRING_KINDS:
        value = converted_number(string_text(method[0]))
        return None if value is None else (DISGUISE_CONVERSION, (value,))
    arguments = arguments_of(call)
    callee = qualified_callee(call, file.names)
    if callee is None or len(arguments) != 1 or arguments[0].type not in STRING_KINDS:
        return None
    text = string_text(arguments[0])
    if callee in FROM_STR:
        value = converted_number(text)
        return None if value is None else (DISGUISE_CONVERSION, (value,))
    if callee in PARSERS:
        numbers = numbers_in(text)
        return None if len(numbers) == 0 else (DISGUISE_PARSED, numbers)
    return None


def collect_rust_strings(
    file: RustFile, root: Node
) -> tuple[tuple[StringUse, ...], tuple[SentinelUse, ...], tuple[Disguise, ...]]:
    collector = _Collector(file)
    stack: list[tuple[Node, str]] = [(root, MODULE_SCOPE)]
    while len(stack) > 0:
        node, scope = stack.pop()
        if node.type in UNOPENED:
            continue
        collector.visit(node, scope)
        inner = scope_for(node, scope)
        stack.extend((child, inner) for child in reversed(node.children))
    return (
        tuple(sorted(collector.strings, key=lambda s: s.span)),
        tuple(sorted(collector.sentinels, key=lambda s: s.span)),
        tuple(sorted(collector.disguises, key=lambda d: d.span)),
    )
