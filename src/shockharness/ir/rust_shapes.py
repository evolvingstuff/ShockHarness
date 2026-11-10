"""The shapes of Rust functions (DUP001, DUP002), as ``python_shapes`` does for Python: the
body's tokens in source order with comments and layout dropped, parameters and locals
renamed by first appearance, and a string's mention of the file's own path or the function's
own name replaced. A method of ``impl Trait for T`` is left out: its shape is the trait's.
"""

from tree_sitter import Node

from shockharness.ir.model import SHAPE_FILE, SHAPE_MIN_STATEMENTS, SHAPE_NAME, FunctionShape
from shockharness.ir.rust_functions import impl_owner, pattern_names
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.tree_sitter_common import node_span, node_text, walk_nodes
from shockharness.source import SourceText

COMMENTS = frozenset({Kind.LINE_COMMENT, Kind.BLOCK_COMMENT})
BLOCK = "block"
STRING_CONTENT = "string_content"
PARAMETER = "parameter"
CLOSURE_PARAMETERS = "closure_parameters"
MATCH_PATTERN = "match_pattern"
RETURN_TYPE = "return_type"
RETURNS = "->"
OWNERS = frozenset({Kind.IMPL_ITEM, Kind.TRAIT_ITEM})
DECLARATION_LIST = "declaration_list"
UNDERSCORE = "_"
DOT = "."


def _owner(function: Node) -> str | None:
    """The type a method is defined on, "" for a free function, ``None`` in a trait impl."""
    body = function.parent
    holder = None if body is None or body.type != DECLARATION_LIST else body.parent
    if holder is None or holder.type not in OWNERS:
        return ""
    name, bases = impl_owner(holder)
    return None if len(bases) > 0 else name


def _locals(function: Node, nodes: list[Node]) -> set[str]:
    names: set[str] = set()
    for node in [*walk_nodes(function.child_by_field_name(Field.PARAMETERS) or function), *nodes]:
        pattern = node.child_by_field_name(Field.PATTERN)
        if pattern is not None:
            names.update(pattern_names(pattern))
        elif node.type == CLOSURE_PARAMETERS:
            for parameter in node.named_children:
                names.update(pattern_names(parameter))
        elif node.type == MATCH_PATTERN:
            names.update(pattern_names(node))
    return names


def _stated_types(function: Node) -> tuple[str, ...]:
    found: list[str] = []
    parameters = function.child_by_field_name(Field.PARAMETERS)
    if parameters is not None:
        for parameter in parameters.named_children:
            stated = parameter.child_by_field_name(Field.TYPE)
            if parameter.type == PARAMETER and stated is not None:
                found.append(node_text(stated))
    returned = function.child_by_field_name(RETURN_TYPE)
    if returned is not None:
        found.extend((RETURNS, node_text(returned)))
    return tuple(found)


def _tokens(nodes: list[Node], local: set[str], path: str, own: str) -> tuple[str, ...]:
    renamed: dict[str, str] = {}
    tokens: list[str] = []
    for node in nodes:
        if node.type in COMMENTS or node.child_count > 0:
            continue
        text = node_text(node)
        if node.type == STRING_CONTENT:
            text = text.replace(path, SHAPE_FILE).replace(own, SHAPE_NAME)
        elif node.type == Kind.IDENTIFIER and text in local:
            if text not in renamed:
                renamed[text] = f"v{len(renamed)}"
            text = renamed[text]
        tokens.append(text)
    return tuple(tokens)


def _statements(nodes: list[Node]) -> int:
    return sum(
        1
        for node in nodes
        if node.type == BLOCK
        for member in node.named_children
        if member.type not in COMMENTS
    )


def collect_rust_shapes(source: SourceText, root: Node, path: str) -> tuple[FunctionShape, ...]:
    shapes: list[FunctionShape] = []
    for function in walk_nodes(root):
        if function.type != Kind.FUNCTION_ITEM:
            continue
        name = function.child_by_field_name(Field.NAME)
        body = function.child_by_field_name(Field.BODY)
        owner = _owner(function)
        if name is None or body is None or owner is None:
            continue
        nodes = walk_nodes(body)
        statements = _statements(nodes)
        if statements < SHAPE_MIN_STATEMENTS:
            continue
        own = node_text(name)
        tokens = _tokens(nodes, _locals(function, nodes), path, own.lstrip(UNDERSCORE))
        span = node_span(source, function)
        shapes.append(
            FunctionShape(
                span.line,
                span.column,
                span.end_line,
                own,
                owner,
                statements,
                tokens,
                _stated_types(function),
            )
        )
    shapes.sort(key=lambda s: (s.line, s.column))
    return tuple(shapes)
