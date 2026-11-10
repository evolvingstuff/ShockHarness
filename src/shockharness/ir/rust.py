"""Rust adapter built on tree-sitter with the pinned Rust grammar (milestone R1).

tree-sitter recovers from syntax errors instead of raising. Any ``ERROR`` or ``MISSING``
node anywhere in the tree is a parse failure (spec section 3), as for JavaScript.

The arguments of the standard macros are parsed as expressions (ir/rust_macros.py), and
the parts of a file that are test code are recorded (ir/rust_regions.py). The analysis is
syntax only: no ``rustc``, no ``cargo``, no macro expansion. Numbers, comments, functions
and their complexity are read in R1; errors, defaults and stubs in R2; the module graph
in R3; tests, lint suppressions and type escapes in R4. A family with no Rust facts does
not list Rust among its rules' languages, and the report lists it as not applicable.
"""

from dataclasses import replace
from importlib import metadata

import tree_sitter_rust
from tree_sitter import Language, Node, Parser

from shockharness.ir.model import (
    MODULE_SCOPE,
    NO_ANNOTATIONS,
    NO_DATAFLOW,
    NO_DOM,
    NO_STUBS,
    NO_USAGE,
    Comment,
    ConstantDefinition,
    ModuleFacts,
    NumericLiteral,
    failed_facts,
)
from shockharness.ir.rust_catches import collect_rust_catches
from shockharness.ir.rust_defaults import collect_rust_defaults
from shockharness.ir.rust_escapes import collect_rust_escapes
from shockharness.ir.rust_functions import collect_rust_functions, scope_for
from shockharness.ir.rust_macros import expand
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.rust_numbers import parse_rust_number
from shockharness.ir.rust_paths import RustFile, use_names
from shockharness.ir.rust_policy import collect_rust_policy
from shockharness.ir.rust_regions import collect_test_regions
from shockharness.ir.rust_shapes import collect_rust_shapes
from shockharness.ir.rust_strings import collect_rust_strings
from shockharness.ir.rust_structure import collect_rust_declarations
from shockharness.ir.rust_verification import collect_rust_verification
from shockharness.ir.tree_sitter_common import (
    every_operand_accepted,
    first_error,
    node_span,
    node_text,
    parse_failure,
    unwrap_parentheses,
)
from shockharness.source import SourceText

_PARSER = Parser(Language(tree_sitter_rust.language()))
PARSER_NAME = "tree-sitter-rust " + metadata.version("tree-sitter-rust")
RUST_LANGUAGE = "rust"

LITERALS = frozenset({Kind.INTEGER_LITERAL, Kind.FLOAT_LITERAL})
COMMENTS = frozenset({Kind.LINE_COMMENT, Kind.BLOCK_COMMENT})
MINUS = "-"
# A literal in a type: the length of `[u8; 32]`, a const generic argument.
TYPE_POSITIONS = frozenset({Kind.ARRAY_TYPE, Kind.TYPE_ARGUMENTS})
CONSTANT_ITEMS = frozenset({Kind.CONST_ITEM, Kind.STATIC_ITEM})
CONSTANT_OPERATORS = frozenset({"+", "-", "*", "/", "%", "<<"})


def _parse(text: bytes) -> Node:
    return _PARSER.parse(text).root_node


def parse_rust(text: str) -> tuple[Node, Node | None, frozenset[int]]:
    """(root, first error or ``None``, the bytes that were a rewritten macro's ``!``)."""
    root, expanded = expand(text.encode("utf-8"), _parse)
    return root, first_error(root), expanded


def extract_rust_facts(source: SourceText, filename: str) -> ModuleFacts:
    """The facts of a Rust file: numbers and named definitions, comments, function facts
    and test regions (R1)."""
    root, error, expanded = parse_rust(source.text)
    if error is not None:
        return failed_facts(RUST_LANGUAGE, PARSER_NAME, parse_failure(source, filename, error))
    file = RustFile(source, source.text.encode("utf-8"), expanded, use_names(root))
    return _module_facts(file, root, filename)


def _module_facts(file: RustFile, root: Node, filename: str) -> ModuleFacts:
    source = file.source
    held = _definition_literals(root)
    regions = collect_test_regions(source, root)
    declared = collect_rust_declarations(file, root, regions)
    guardrails, catalog = collect_rust_policy(file, root)
    strings, sentinels, disguises = collect_rust_strings(file, root)
    literals, comments = _literals_and_comments(source, root, held)
    return ModuleFacts(
        language=RUST_LANGUAGE,
        parser=PARSER_NAME,
        numeric_literals=literals,
        constants=_definitions(source, root),
        comments=comments,
        catches=collect_rust_catches(file, root),
        managers=(),
        defaults=collect_rust_defaults(file, root),
        functions=collect_rust_functions(source, root, comments, file.expanded),
        imports=declared.imports,
        bindings=declared.bindings,
        verification=collect_rust_verification(file, root, comments),
        guardrails=guardrails,
        asynchrony=declared.asynchrony,
        catalog=replace(catalog, type_escapes=collect_rust_escapes(file, root)),
        dataflow=NO_DATAFLOW,
        sentinels=sentinels,
        strings=strings,
        dom=NO_DOM,
        receivers=declared.receivers,
        disguises=disguises,
        annotations=NO_ANNOTATIONS,
        usage=NO_USAGE,
        shapes=collect_rust_shapes(source, root, filename),
        stubs=NO_STUBS,
        godot=(),
        test_regions=regions,
        rust_structure=declared.structure,
        parse_failure=None,
    )


# -- literals ---------------------------------------------------------------------------


def _is_negation(node: Node) -> bool:
    return (
        node.type == Kind.UNARY_EXPRESSION
        and node.child_count > 0
        and node_text(node.children[0]) == MINUS
    )


def _fold_negation(node: Node) -> tuple[Node, bool] | None:
    """A chain of unary ``-`` over a numeric literal: the literal and its sign."""
    negative = False
    current = node
    while _is_negation(current) and current.named_child_count == 1:
        negative = not negative
        current = current.named_children[0]
    if current is node or current.type not in LITERALS:
        return None
    return current, negative


def _literal(
    source: SourceText, node: Node, scope: str, definition: bool, annotated: bool
) -> NumericLiteral | None:
    folded = _fold_negation(node)
    if folded is not None:
        number, negated = folded
    elif node.type in LITERALS:
        number, negated = node, False
    else:
        return None
    value = parse_rust_number(node_text(number))
    return NumericLiteral(
        span=node_span(source, node),
        raw=node_text(node),
        value=-value if negated else value,
        negated=negated,
        in_annotation=annotated,
        scope=scope,
        constant_definition=definition,
    )


def _literals_and_comments(
    source: SourceText, root: Node, held: set[int]
) -> tuple[tuple[NumericLiteral, ...], tuple[Comment, ...]]:
    """Every numeric literal (a sign chain folded into one) and every comment. A ``-1``
    inside an unexpanded macro is two tokens, and is read as ``1``."""
    literals: list[NumericLiteral] = []
    comments: list[Comment] = []
    stack: list[tuple[Node, str, bool]] = [(root, MODULE_SCOPE, False)]
    while len(stack) > 0:
        node, scope, annotated = stack.pop()
        if node.type in COMMENTS:
            comments.append(Comment(span=node_span(source, node), text=node_text(node)))
            continue
        literal = _literal(source, node, scope, node.id in held, annotated)
        if literal is not None:
            literals.append(literal)
            continue
        inner = scope_for(node, scope)
        typed = annotated or node.type in TYPE_POSITIONS
        stack.extend((child, inner, typed) for child in reversed(node.children))
    literals.sort(key=lambda lit: lit.span)
    comments.sort(key=lambda comment: comment.span)
    return tuple(literals), tuple(comments)


# -- named definitions ---------------------------------------------------------------------


def _definition_values(root: Node) -> list[Node]:
    """What a named definition holds: every ``const`` and ``static`` at any depth, whose
    initializer the compiler must evaluate, type included, and each explicit enum value.
    Unlike a C# or Python local, a ``const`` inside a function is a named constant."""
    found: list[Node] = []
    stack = [root]
    while len(stack) > 0:
        node = stack.pop()
        if node.type in CONSTANT_ITEMS:
            found.append(node)
            continue
        if node.type == Kind.ENUM_VARIANT:
            value = node.child_by_field_name(Field.VALUE)
            if value is not None:
                found.append(value)
            continue
        stack.extend(node.named_children)
    return found


def _definition_literals(root: Node) -> set[int]:
    """Ids of the literals the definitions hold, as the literal collector records them: a
    sign chain over a literal is one node."""
    ids: set[int] = set()
    stack = _definition_values(root)
    while len(stack) > 0:
        node = stack.pop()
        if node.type in LITERALS or _fold_negation(node) is not None:
            ids.add(node.id)
            continue
        stack.extend(node.children)
    return ids


def _arithmetic_operands(node: Node) -> list[Node] | None:
    """The operands of a node accepted in literal arithmetic, or ``None`` when it is not."""
    current = unwrap_parentheses(node)
    if current.type in LITERALS:
        return []
    if _is_negation(current):
        return current.named_children
    if current.type == Kind.TYPE_CAST_EXPRESSION:
        value = current.child_by_field_name(Field.VALUE)
        return None if value is None else [value]
    if current.type == Kind.BINARY_EXPRESSION:
        operator = current.child_by_field_name(Field.OPERATOR)
        if operator is not None and node_text(operator) in CONSTANT_OPERATORS:
            return current.named_children
    return None


def _is_literal_arithmetic(value: Node) -> bool:
    return every_operand_accepted(value, _arithmetic_operands)


def _definitions(source: SourceText, root: Node) -> tuple[ConstantDefinition, ...]:
    """The ``const``s and ``static``s whose value is literal arithmetic: MAGIC004's names."""
    found: list[ConstantDefinition] = []
    stack = [root]
    while len(stack) > 0:
        node = stack.pop()
        if node.type in CONSTANT_ITEMS:
            name = node.child_by_field_name(Field.NAME)
            value = node.child_by_field_name(Field.VALUE)
            if name is not None and value is not None and _is_literal_arithmetic(value):
                found.append(ConstantDefinition(node_text(name), node_span(source, name)))
            continue
        stack.extend(node.named_children)
    return tuple(sorted(found, key=lambda d: d.span))
