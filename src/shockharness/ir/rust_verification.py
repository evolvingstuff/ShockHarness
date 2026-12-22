"""Verification facts for Rust (milestone R4): the lint suppressions VERIFY002 compares
between revisions and TYPE001 reads, and the test cases and skip markers VERIFY001,
VERIFY004 and ROLE001 read.

Suppressions:

* ``#[allow(dead_code)]`` and ``#[expect(...)]`` on an item, also inside
  ``#[cfg_attr(cond, allow(...))]``: they cover the item they are attached to.
* ``#![allow(...)]`` at the top of a file covers the whole file (a crate root's covers
  the crate), and is blanket; inside a module or function it covers that item.
* A lint group (``warnings``, ``clippy::all``) makes any of them blanket
  (ir/suppression_directives.py). A ``reason = "..."`` is not a lint and is left out.
* ShockHarness's own ``// shockharness: ignore[...]`` comments.

Tests:

* A test case is a function with a test attribute (``#[test]``, ``#[tokio::test]``,
  ``#[rstest]``, ``#[test_case(...)]``, ``#[bench]``; ir/rust_regions.py), a ``fn``
  inside ``proptest! { ... }``, or an item-level invocation of a macro named with
  ``test`` that defines one (ripgrep's ``rgtest!(name, |dir, cmd| { ... })``), named by
  its first argument. Its name is qualified by its modules and ``impl`` blocks
  (``tests.adds``).
* An assertion is a macro named like one (``assert!``, ``assert_eq!``, ``debug_assert!``,
  ``prop_assert_eq!``, ``assert_matches!``, ``insta::assert_snapshot!``), a call of a
  function or method named so (``cmd.assert()``, ``assert_search(...)``), and
  ``#[should_panic]`` on the test.
* A tautology: ``assert!(true)``, and ``assert_eq!`` of two arguments written the same.
* A skip marker: ``#[ignore]``, ``#[ignore = "reason"]`` and ``#[cfg_attr(cond, ignore)]``.
"""

import re
from collections.abc import Iterator

from tree_sitter import Node

from shockharness.ir.model import (
    DIRECTIVE_SCOPE_FILE,
    DIRECTIVE_SCOPE_ITEM,
    MARKER_SKIP,
    MODULE_SCOPE,
    NO_SCRIPT,
    CaseFact,
    Comment,
    SkipMarker,
    Span,
    SuppressionDirective,
    Tautology,
    VerificationFacts,
)
from shockharness.ir.rust_functions import scope_for
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.rust_paths import (
    DOT,
    RustFile,
    arguments_of,
    function_of,
    last_segment,
    macro_of,
    text_of,
)
from shockharness.ir.rust_regions import TEST_ATTRIBUTES
from shockharness.ir.rust_strings import string_text
from shockharness.ir.suppression_directives import (
    TOOL_RUST_ALLOW,
    TOOL_RUST_EXPECT,
    rust_directive,
    rust_directives,
)
from shockharness.ir.tree_sitter_common import node_span, node_text

COMMENTS = frozenset({Kind.LINE_COMMENT, Kind.BLOCK_COMMENT})
ATTRIBUTE_ITEMS = frozenset({Kind.ATTRIBUTE_ITEM, Kind.INNER_ATTRIBUTE_ITEM})
SUPPRESSING = {"allow": TOOL_RUST_ALLOW, "expect": TOOL_RUST_EXPECT}
CONDITIONAL = "cfg_attr"
IGNORE = "ignore"
SHOULD_PANIC = "should_panic"
PROPTEST = "proptest"
TEST_MACRO = re.compile(r"test")
ITEM_HOLDERS = frozenset({Kind.SOURCE_FILE, "declaration_list"})
FN = "fn"
BANG = "!"
EQUALS = "="
STRING = "string_literal"
BLOCK = "block"
BRACE = "{"
CALL = "call_expression"
ASSERTION = re.compile(r"^(?:\w+_)?assert(?:_\w+)?$")
TRUE_MACROS = frozenset({"assert", "debug_assert", "prop_assert"})
SAME_MACROS = frozenset({"assert_eq", "debug_assert_eq", "prop_assert_eq"})
SAME_ARGUMENTS = 2
TRUE = "true"
LINT_SEPARATOR = ","
DELIMITERS = "()"


def _path_text(node: Node) -> str:
    return "".join(node_text(node).split())


def _attribute_name(item: Node) -> tuple[str, Node] | None:
    """(name as written, the attribute) of an ``#[...]`` or ``#![...]`` item."""
    attributes = [c for c in item.named_children if c.type == Kind.ATTRIBUTE]
    if len(attributes) != 1 or attributes[0].named_child_count == 0:
        return None
    return _path_text(attributes[0].named_children[0]), attributes[0]


def _outer_attributes(item: Node) -> list[Node]:
    """The ``#[...]`` items written before ``item``, nearest last."""
    found: list[Node] = []
    current = item.prev_named_sibling
    while current is not None and (current.type == Kind.ATTRIBUTE_ITEM or current.type in COMMENTS):
        if current.type == Kind.ATTRIBUTE_ITEM:
            found.append(current)
        current = current.prev_named_sibling
    found.reverse()
    return found


def _lints(tree: Node) -> tuple[str, ...]:
    """The lints a ``(a, clippy::b, reason = "...")`` token tree names."""
    inner = node_text(tree).strip(DELIMITERS)
    parts = ("".join(part.split()) for part in inner.split(LINT_SEPARATOR))
    return tuple(part for part in parts if part != "" and EQUALS not in part)


def _conditional(tree: Node) -> Iterator[tuple[str, Node | None, Node | None]]:
    """(name, the token tree after it, the string after ``=``) of each attribute inside a
    ``cfg_attr``'s arguments after the condition."""
    children = tree.children
    commas = [i for i, c in enumerate(children) if node_text(c) == LINT_SEPARATOR]
    if len(commas) == 0:
        return
    padded: list[Node | None] = [*children[commas[0] + 1 :], None, None]
    following = padded[1:]
    for child, after, value in zip(padded, following, following[1:], strict=False):
        if child is not None and child.type == Kind.IDENTIFIER:
            yield node_text(child), _token_tree(after), _assigned(after, value)


def _token_tree(node: Node | None) -> Node | None:
    if node is not None and node.type == Kind.TOKEN_TREE:
        return node
    return None


def _assigned(equals: Node | None, value: Node | None) -> Node | None:
    """The string after an ``=``."""
    if equals is None or value is None or node_text(equals) != EQUALS:
        return None
    if value.type != STRING:
        return None
    return value


def _applied(item: Node) -> list[tuple[str, Node | None, Node | None]]:
    """(name, arguments, ``= value``) of the attribute an item applies, unconditional or
    under ``cfg_attr``."""
    named = _attribute_name(item)
    if named is None:
        return []
    name, attribute = named
    arguments = attribute.child_by_field_name(Field.ARGUMENTS)
    if name != CONDITIONAL:
        return [(name, arguments, attribute.child_by_field_name(Field.VALUE))]
    if arguments is None:
        return []
    return list(_conditional(arguments))


def _suppressions(item: Node, file: RustFile) -> list[SuppressionDirective]:
    inner = item.type == Kind.INNER_ATTRIBUTE_ITEM
    parent = item.parent
    at_top = inner and parent is not None and parent.type == Kind.SOURCE_FILE
    scope = DIRECTIVE_SCOPE_FILE if at_top else DIRECTIVE_SCOPE_ITEM
    found: list[SuppressionDirective] = []
    for name, arguments, _value in _applied(item):
        if name not in SUPPRESSING or arguments is None:
            continue
        lints = _lints(arguments)
        text = f"#{BANG if inner else ''}[{name}({', '.join(lints)})]"
        span = node_span(file.source, item)
        found.append(rust_directive(SUPPRESSING[name], scope, lints, text, span))
    return found


def _markers(attributes: list[Node], test: str, file: RustFile) -> list[SkipMarker]:
    found: list[SkipMarker] = []
    for item in attributes:
        for name, _arguments, value in _applied(item):
            if name != IGNORE:
                continue
            reason = None if value is None else string_text(value)
            text = " ".join(file.written(item).split())
            found.append(SkipMarker(MARKER_SKIP, test, text, reason, node_span(file.source, item)))
    return found


def _is_tautology(call: Node, macro: str, file: RustFile) -> bool:
    values = [" ".join(file.written(a).split()) for a in arguments_of(call)]
    if macro in TRUE_MACROS:
        return len(values) > 0 and values[0] == TRUE
    return macro in SAME_MACROS and len(values) >= SAME_ARGUMENTS and values[0] == values[1]


def _called_name(call: Node) -> str:
    """The last segment of what a call calls: ``assert`` in ``cmd.assert()``."""
    callee = function_of(call)
    if callee is None:
        return ""
    if callee.type == "field_expression":
        return text_of(callee.child_by_field_name(Field.FIELD))
    return last_segment(_path_text(callee).replace("::", DOT))


def _token_assertion(node: Node) -> bool:
    """``name!`` inside a token tree, named like an assertion."""
    following = node.next_sibling
    return (
        node.type == Kind.IDENTIFIER
        and following is not None
        and following.type == BANG
        and ASSERTION.match(node_text(node)) is not None
    )


class _Body:
    """The assertions and tautologies of one test body."""

    def __init__(self, file: RustFile) -> None:
        self.file = file
        self.assertions = 0
        self.tautologies: list[Tautology] = []

    def _call(self, node: Node) -> None:
        macro = macro_of(node, self.file.expanded)
        if macro is None:
            self.assertions += int(ASSERTION.match(_called_name(node)) is not None)
            return
        if ASSERTION.match(macro) is None:
            return
        self.assertions += 1
        if _is_tautology(node, macro, self.file):
            text = " ".join(self.file.written(node).split())
            self.tautologies.append(Tautology(text, node_span(self.file.source, node)))

    def read(self, body: Node) -> None:
        stack = [body]
        while len(stack) > 0:
            node = stack.pop()
            stack.extend(node.children)
            if node.type == CALL:
                self._call(node)
            elif node.type == Kind.MACRO_INVOCATION:
                name = macro_of(node, self.file.expanded)
                self.assertions += int(name is not None and ASSERTION.match(name) is not None)
            elif node.parent is not None and node.parent.type == Kind.TOKEN_TREE:
                self.assertions += int(_token_assertion(node))


def _is_empty(body: Node | None) -> bool:
    return body is not None and all(c.type in COMMENTS for c in body.named_children)


def _qualified(scope: str, name: str) -> str:
    if scope == MODULE_SCOPE:
        return name
    return f"{scope}{DOT}{name}"


def _point(span: Span) -> Span:
    return Span(span.line, span.column, span.line, span.column)


class _Tests:
    def __init__(self, file: RustFile) -> None:
        self.file = file
        self.cases: list[CaseFact] = []
        self.markers: list[SkipMarker] = []

    def _case(self, name: str, at: Node, body: Node | None, extra: int) -> None:
        reader = _Body(self.file)
        if body is not None:
            reader.read(body)
        self.cases.append(
            CaseFact(
                name=name,
                span=_point(node_span(self.file.source, at)),
                assertions=reader.assertions + extra,
                tautologies=tuple(sorted(reader.tautologies, key=lambda t: (t.span, t.text))),
                body_empty=_is_empty(body),
            )
        )

    def function(self, node: Node, name: str) -> None:
        attributes = _outer_attributes(node)
        self.markers.extend(_markers(attributes, name, self.file))
        names = {applied for item in attributes for applied, _a, _v in _applied(item)}
        if names.isdisjoint(TEST_ATTRIBUTES):
            return
        panics = int(SHOULD_PANIC in names)
        self._case(name, node, node.child_by_field_name(Field.BODY), panics)

    def macro(self, node: Node, scope: str) -> None:
        """A test-defining macro at item level: ``proptest!``, ``rgtest!(name, ...)``."""
        trees = [c for c in node.children if c.type == Kind.TOKEN_TREE]
        name = macro_of(node, self.file.expanded)
        parent = node.parent
        if name is None or len(trees) != 1 or TEST_MACRO.search(name) is None:
            return
        if name == PROPTEST:
            self._proptest(trees[0], scope)
            return
        tokens = trees[0].named_children
        if parent is None or parent.type not in ITEM_HOLDERS or len(tokens) == 0:
            return
        test = node_text(tokens[0]) if tokens[0].type == Kind.IDENTIFIER else name
        self._case(_qualified(scope, test), node, trees[0], 0)

    def _proptest(self, tree: Node, scope: str) -> None:
        """Each ``fn name(...) { ... }`` in ``proptest! { ... }``."""
        tokens = tree.children
        for index, token in enumerate(tokens):
            if token.type != FN or index + 1 >= len(tokens):
                continue
            bodies = [
                t
                for t in tokens[index + 1 :]
                if t.type == Kind.TOKEN_TREE and node_text(t).startswith(BRACE)
            ]
            body = bodies[0] if len(bodies) > 0 else None
            name = node_text(tokens[index + 1])
            self._case(_qualified(scope, name), token, body, 0)


def collect_rust_verification(
    file: RustFile, root: Node, comments: tuple[Comment, ...]
) -> VerificationFacts:
    found = list(rust_directives(comments))
    tests = _Tests(file)
    stack = [(root, MODULE_SCOPE)]
    while len(stack) > 0:
        node, scope = stack.pop()
        if node.type in (Kind.MACRO_DEFINITION, Kind.TOKEN_TREE):
            continue
        inner = scope_for(node, scope)
        if node.type in ATTRIBUTE_ITEMS:
            found.extend(_suppressions(node, file))
        elif node.type == Kind.FUNCTION_ITEM:
            tests.function(node, inner)
        elif node.type == Kind.MACRO_INVOCATION:
            tests.macro(node, scope)
        stack.extend((child, inner) for child in node.children)
    found.sort(key=lambda d: (d.span, d.tool, d.text))
    return VerificationFacts(
        markers=tuple(sorted(tests.markers, key=lambda m: (m.span, m.test))),
        suppressions=tuple(found),
        cases=tuple(sorted(tests.cases, key=lambda c: (c.span, c.name))),
        script=NO_SCRIPT,
    )
