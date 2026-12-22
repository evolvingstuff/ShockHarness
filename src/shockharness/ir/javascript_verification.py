"""Verification facts for JavaScript sources (H2): skip and focus markers, test cases,
suppression directives.

Suites and tests follow the Jest / Mocha / Vitest / Jasmine call conventions:
``describe(name, fn)``, ``it(name, fn)`` and ``test(name, fn)``, with ``.skip`` and
``.only`` variants and the ``xdescribe`` / ``xit`` / ``xtest`` (skip) and ``fdescribe`` /
``fit`` (focus) spellings. A test's qualified name joins the enclosing suite names with
``" > "``; a name that is not a string literal (or a template without substitutions)
is ``<dynamic>``.

Assertions counted anywhere in a test's callback: calls whose callee is an identifier
starting with ``expect`` or ``assert`` (each ``expect(...)`` once, however long its
matcher chain), ``assert.<method>(...)`` calls, and calls through the names the file binds
to Node's assertion module (``javascript_assertions.py``). A file with no test case may be
a standalone assertion script (``javascript_scripts.py``). Tautologies:
``expect(L).toBe(L)`` / ``toEqual`` / ``toStrictEqual`` with the same literal on both
sides, ``expect(L).toBeTruthy()`` on a truthy literal, ``expect(L).toBeFalsy()`` on a
falsy literal, ``assert(L)`` / ``assert.ok(L)`` on a truthy literal, and
``assert.equal`` / ``strictEqual`` / ``deepEqual`` / ``deepStrictEqual`` on the same
literal twice.
"""

from collections.abc import Sequence

from tree_sitter import Node

from shockharness.ir.javascript_assertions import (
    AssertNames,
    assert_names,
    collapse,
    is_assertion,
    is_tautology,
    literal_name,
)
from shockharness.ir.javascript_catches import node_span, node_text
from shockharness.ir.javascript_nodes import Field, Kind
from shockharness.ir.javascript_scripts import body_empty, collect_script
from shockharness.ir.model import (
    MARKER_FOCUS,
    MARKER_SKIP,
    NO_SCRIPT,
    CaseFact,
    Comment,
    ImportFact,
    SkipMarker,
    Span,
    Tautology,
    VerificationFacts,
)
from shockharness.ir.suppression_directives import javascript_directives
from shockharness.ir.tree_sitter_common import call_arguments
from shockharness.source import SourceText

SUITE = "describe"
TESTS = frozenset({"it", "test"})
CALLEES = frozenset({SUITE, *TESTS})
PREFIXED = {
    "xdescribe": (SUITE, MARKER_SKIP),
    "xit": ("it", MARKER_SKIP),
    "xtest": ("test", MARKER_SKIP),
    "fdescribe": (SUITE, MARKER_FOCUS),
    "fit": ("it", MARKER_FOCUS),
}
MEMBER_MARKERS = {"skip": MARKER_SKIP, "only": MARKER_FOCUS}
NAME_SEPARATOR = " > "
DYNAMIC_NAME = "<dynamic>"

CALL = Kind.CALL_EXPRESSION
MEMBER = Kind.MEMBER_EXPRESSION
IDENTIFIER = Kind.IDENTIFIER
STATEMENT_BLOCK = Kind.STATEMENT_BLOCK
COMMENT = Kind.COMMENT
FUNCTIONS = frozenset({Kind.ARROW_FUNCTION, Kind.FUNCTION_EXPRESSION, Kind.FUNCTION})


def _callee(call: Node) -> tuple[str, str | None] | None:
    """(``describe``|``it``|``test``, marker kind or None) for a suite or test call."""
    function = call.child_by_field_name(Field.FUNCTION)
    if function is None:
        return None
    if function.type == IDENTIFIER:
        name = node_text(function)
        if name in CALLEES:
            return name, None
        return PREFIXED.get(name)  # xit, fdescribe, ...; None: not a test call
    if function.type != MEMBER:
        return None
    target = function.child_by_field_name(Field.OBJECT)
    member = function.child_by_field_name(Field.PROPERTY)
    if target is None or member is None or target.type != IDENTIFIER:
        return None
    base = node_text(target)
    marker = node_text(member)
    if base in CALLEES and marker in MEMBER_MARKERS:
        return base, MEMBER_MARKERS[marker]
    return None


def _case(
    source: SourceText, call: Node, callback: Node, name: str, names: AssertNames
) -> CaseFact:
    assertions = 0
    tautologies: list[Tautology] = []
    stack: list[Node] = [callback]
    while len(stack) > 0:
        node = stack.pop()
        if node.type == CALL:
            if is_assertion(node, names):
                assertions += 1
            if is_tautology(node, names):
                tautologies.append(Tautology(collapse(node_text(node)), node_span(source, node)))
        stack.extend(reversed(node.children))
    span = node_span(source, call)
    return CaseFact(
        name=name,
        span=Span(span.line, span.column, span.line, span.column),
        assertions=assertions,
        tautologies=tuple(sorted(tautologies, key=lambda t: (t.span, t.text))),
        body_empty=body_empty(callback),
    )


def _marker_text(call: Node, name: str) -> str:
    function = call.child_by_field_name(Field.FUNCTION)
    assert function is not None
    return f"{collapse(node_text(function))}({name!r})"


def collect_javascript_verification(
    source: SourceText, root: Node, comments: Sequence[Comment], imports: Sequence[ImportFact]
) -> VerificationFacts:
    names = assert_names(root, imports)
    markers: list[SkipMarker] = []
    cases: list[CaseFact] = []
    stack: list[tuple[Node, tuple[str, ...]]] = [(root, ())]
    while len(stack) > 0:
        node, suites = stack.pop()
        child_suites = suites
        if node.type == CALL:
            callee = _callee(node)
            if callee is not None:
                base, marker = callee
                arguments = call_arguments(node)
                name = DYNAMIC_NAME
                if len(arguments) > 0:
                    literal = literal_name(arguments[0])
                    if literal is not None:
                        name = literal
                qualified = NAME_SEPARATOR.join((*suites, name))
                if marker is not None:
                    function = node.child_by_field_name(Field.FUNCTION)
                    assert function is not None
                    markers.append(
                        SkipMarker(
                            kind=marker,
                            test=qualified,
                            text=_marker_text(node, name),
                            reason=None,
                            span=node_span(source, function),
                        )
                    )
                if base == SUITE:
                    child_suites = (*suites, name)
                else:
                    callbacks = [a for a in arguments if a.type in FUNCTIONS]
                    if len(callbacks) > 0:
                        cases.append(_case(source, node, callbacks[0], qualified, names))
        for child in reversed(node.children):
            stack.append((child, child_suites))
    markers.sort(key=lambda m: (m.span, m.text))
    cases.sort(key=lambda c: (c.span, c.name))
    return VerificationFacts(
        markers=tuple(markers),
        suppressions=javascript_directives(comments),
        cases=tuple(cases),
        script=collect_script(source, root, names) if len(cases) == 0 else NO_SCRIPT,
    )
