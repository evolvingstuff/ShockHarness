"""What the Rust facts share: ``use`` declarations, method calls, the standard macros."""

from dataclasses import dataclass

from tree_sitter import Node

from shockharness.ir.rust_functions import dotted_path
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.tree_sitter_common import collapsed, node_text, unwrap_parentheses
from shockharness.source import SourceText

DOT = "."
GENERIC_FUNCTION = "generic_function"
FIELD_EXPRESSION = "field_expression"
CALL_EXPRESSION = "call_expression"
USE_DECLARATION = "use_declaration"
USE_LIST = "use_list"
SCOPED_USE_LIST = "scoped_use_list"
USE_AS_CLAUSE = "use_as_clause"
USE_WILDCARD = "use_wildcard"
GLOB = "*"
PATH_LEAVES = frozenset({Kind.IDENTIFIER, Kind.SCOPED_IDENTIFIER, "crate", "super"})
ALIAS = "alias"
LIST = "list"
ARGUMENT = "argument"
COMMENTS = frozenset({Kind.LINE_COMMENT, Kind.BLOCK_COMMENT})
MACRO_MARK = "_"
SELF = "self"


@dataclass(frozen=True)
class RustFile:
    """A file as the facts read it: ``original`` holds the bytes as written (the tree was
    parsed from them with the standard macros rewritten), ``expanded`` the rewritten
    macros' ``!`` bytes, and ``names`` what its ``use`` declarations bind."""

    source: SourceText
    original: bytes
    expanded: frozenset[int]
    names: dict[str, str]

    def written(self, node: Node) -> str:
        return self.original[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

    def shown(self, node: Node) -> str:
        """The node as written, on one line, cut to the evidence length."""
        return collapsed(self.written(node))


def _joined(prefix: str, path: Node | None) -> str:
    if path is None:
        return prefix
    written = node_text(path).replace("::", DOT)
    if prefix == "":
        return written
    return f"{prefix}{DOT}{written}"


def _scoped_list(node: Node, prefix: str) -> list[tuple[Node, str]]:
    listed = node.child_by_field_name(LIST)
    if listed is None:
        return []
    inner = _joined(prefix, node.child_by_field_name(Field.PATH))
    return [(child, inner) for child in listed.named_children]


def use_bindings(declaration: Node) -> list[tuple[str, str]]:
    """(local name, dotted path) of each name a ``use`` declaration binds; a glob's local
    name is :data:`GLOB`."""
    argument = declaration.child_by_field_name(ARGUMENT)
    if argument is None:
        return []
    names: list[tuple[str, str]] = []
    stack: list[tuple[Node, str]] = [(argument, "")]
    while len(stack) > 0:
        node, prefix = stack.pop()
        if node.type in PATH_LEAVES:
            full = _joined(prefix, node)
            names.append((last_segment(full), full))
        elif node.type == SELF and prefix != "":
            names.append((last_segment(prefix), prefix))
        elif node.type == USE_AS_CLAUSE:
            alias = node.child_by_field_name(ALIAS)
            if alias is not None:
                names.append(
                    (node_text(alias), _joined(prefix, node.child_by_field_name(Field.PATH)))
                )
        elif node.type == SCOPED_USE_LIST:
            stack.extend(_scoped_list(node, prefix))
        elif node.type == USE_LIST:
            stack.extend((child, prefix) for child in node.named_children)
        elif node.type == USE_WILDCARD and node.named_child_count > 0:
            names.append((GLOB, _joined(prefix, node.named_children[0])))
    return names


def use_names(root: Node) -> dict[str, str]:
    """Each name the top-level ``use`` declarations bind, with the path it stands for
    (``Command`` -> ``std.process.Command``); ``use a::*`` binds no name that is known."""
    return {
        local: path
        for declaration in root.named_children
        if declaration.type == USE_DECLARATION
        for local, path in use_bindings(declaration)
        if local != GLOB
    }


def text_of(node: Node | None) -> str:
    """A node's text; nothing for a missing node (an absent field is not a value)."""
    if node is None:
        return ""
    return node_text(node)


def function_of(call: Node) -> Node | None:
    """What a call calls, without parentheses or a turbofish."""
    function = call.child_by_field_name(Field.FUNCTION)
    if function is None:
        return None
    callee = unwrap_parentheses(function)
    if callee.type == GENERIC_FUNCTION:
        inner = callee.child_by_field_name(Field.FUNCTION)
        if inner is not None:
            return inner
    return callee


def qualified_callee(call: Node, names: dict[str, str]) -> str | None:
    """The dotted callee with its first segment resolved through the file's ``use``
    declarations (``thread.sleep`` -> ``std.thread.sleep``), or ``None`` when it is not a
    path of names."""
    callee = function_of(call)
    if callee is None:
        return None
    dotted = dotted_path(callee)
    if dotted is None:
        return None
    head, dot, rest = dotted.partition(DOT)
    if head in names:
        return f"{names[head]}{dot}{rest}"
    return dotted


def method_of(call: Node) -> tuple[Node, str] | None:
    """(receiver, method name) of ``receiver.method(...)``."""
    if call.type != CALL_EXPRESSION:
        return None
    callee = function_of(call)
    if callee is None or callee.type != FIELD_EXPRESSION:
        return None
    receiver = callee.child_by_field_name(Field.VALUE)
    method = callee.child_by_field_name(Field.FIELD)
    if receiver is None or method is None:
        return None
    return receiver, node_text(method)


def arguments_of(call: Node) -> list[Node]:
    arguments = call.child_by_field_name(Field.ARGUMENTS)
    if arguments is None:
        return []
    return [c for c in arguments.named_children if c.type not in COMMENTS]


def last_segment(dotted: str) -> str:
    _head, _dot, last = dotted.rpartition(DOT)
    return last


def macro_of(node: Node, expanded: frozenset[int]) -> str | None:
    """The name of the macro ``node`` is: a standard macro read as a call, or an invocation
    left as a token tree."""
    if node.type == Kind.MACRO_INVOCATION:
        name = node.child_by_field_name("macro")
        if name is None:
            return None
        return last_segment(node_text(name).replace("::", DOT))
    if node.type != CALL_EXPRESSION:
        return None
    function = node.child_by_field_name(Field.FUNCTION)
    if function is None or function.end_byte - 1 not in expanded:
        return None
    return last_segment(node_text(function).replace("::", DOT)).removesuffix(MACRO_MARK)
