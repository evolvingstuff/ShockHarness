"""Which JavaScript calls are assertions, and which of those can never fail (VERIFY004,
ROLE001). Shared by the framework test cases (``javascript_verification.py``) and the
standalone scripts (``javascript_scripts.py``).

An assertion is a call whose callee is an identifier starting with ``expect`` or
``assert``, a method of ``assert``, or a call through any name the file binds to Node's
own assertion module (``AssertNames``): ``t.equal(...)`` after
``const t = require("node:assert")``, ``equal(...)`` after ``import { equal } from
"assert/strict"``.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from tree_sitter import Node

from shockharness.constants import EQUALITY_OPERANDS
from shockharness.ir.javascript_nodes import Field, Kind
from shockharness.ir.model import ImportFact
from shockharness.ir.tree_sitter_common import (
    call_arguments,
    node_text,
    root_identifier,
    walk_nodes,
)

ASSERT_MODULES = frozenset({"assert", "assert/strict", "node:assert", "node:assert/strict"})
# What the module offers that is the module again: its default export and `strict`.
WHOLE_MODULE = frozenset({"", "default", "strict"})
STRICT = "strict"
STRICT_REQUIRES = frozenset(
    f"require({quote}{module}{quote}).{STRICT}" for module in ASSERT_MODULES for quote in ("'", '"')
)

LITERALS = frozenset(
    {Kind.NUMBER, Kind.STRING, Kind.TEMPLATE_STRING, Kind.TRUE, Kind.FALSE, Kind.NULL}
)
FALSY_KEYWORDS = frozenset({Kind.FALSE, Kind.NULL})
EXPECT_PREFIX = "expect"
ASSERT = "assert"
OK = "ok"  # what calling the module itself does: assert(value) is assert.ok(value)
EQUALITY_MATCHERS = frozenset({"toBe", "toEqual", "toStrictEqual"})
TRUTHY_MATCHER = "toBeTruthy"
FALSY_MATCHER = "toBeFalsy"
ASSERT_EQUALITY = frozenset({"equal", "strictEqual", "deepEqual", "deepStrictEqual"})
MEMBER_CHAIN = frozenset({Kind.MEMBER_EXPRESSION})
# Characters that make a numeric literal's digits non-zero (hex digits included); the
# prefix letters of 0x/0o/0b, an exponent and a BigInt suffix are not digits.
NONZERO_DIGITS = frozenset("123456789abcdef")
NUMBER_PREFIXES = ("0x", "0o", "0b")
EXPONENT = "e"


@dataclass(frozen=True)
class AssertNames:
    """The local names a file binds to Node's assertion module: ``modules`` hold the whole
    module; ``called`` maps every name that can be called directly to the method that runs
    (``ok`` for the module itself). ``assert`` is in both without an import; ``bound`` says
    whether the file imports the module at all."""

    modules: frozenset[str]
    called: Mapping[str, str]
    bound: bool


def collapse(text: str) -> str:
    return " ".join(text.split())


def _strict_requires(root: Node) -> list[str]:
    """Names bound by ``const assert = require("assert").strict``, which the import facts
    record as a require that binds nothing."""
    found: list[str] = []
    for node in walk_nodes(root):
        name = node.child_by_field_name(Field.NAME)
        value = node.child_by_field_name(Field.VALUE)
        if node.type != Kind.VARIABLE_DECLARATOR or name is None or value is None:
            continue
        if name.type == Kind.IDENTIFIER and collapse(node_text(value)) in STRICT_REQUIRES:
            found.append(node_text(name))
    return found


def assert_names(root: Node, imports: Sequence[ImportFact]) -> AssertNames:
    required = [i for i in imports if i.module in ASSERT_MODULES]
    bindings = [binding for fact in required for binding in fact.names]
    modules = {ASSERT}
    modules.update(local for imported, local in bindings if imported in WHOLE_MODULE)
    if len(required) > 0:
        modules.update(_strict_requires(root))
    called = dict.fromkeys(modules, OK)
    called.update({local: name for name, local in bindings if name not in WHOLE_MODULE})
    return AssertNames(frozenset(modules), called, bound=len(required) > 0)


def literal_name(node: Node) -> str | None:
    """The value of a string literal or a template without substitutions."""
    if node.type == Kind.STRING or (
        node.type == Kind.TEMPLATE_STRING
        and not any(c.type == Kind.TEMPLATE_SUBSTITUTION for c in node.named_children)
    ):
        text = node_text(node)
        return text[1 : len(text) - 1]
    return None


def is_truthy_literal(node: Node) -> bool:
    if node.type == Kind.TRUE:
        return True
    if node.type in (Kind.STRING, Kind.TEMPLATE_STRING):
        name = literal_name(node)
        return name is not None and name != ""
    if node.type == Kind.NUMBER:
        digits = node_text(node).lower().replace("_", "").rstrip("n")
        for prefix in NUMBER_PREFIXES:
            if digits.startswith(prefix):
                digits = digits[len(prefix) :]
                return any(ch in NONZERO_DIGITS for ch in digits)
        mantissa = digits.split(EXPONENT)[0]
        return any(ch in NONZERO_DIGITS for ch in mantissa)
    return False


def is_falsy_literal(node: Node) -> bool:
    if node.type in FALSY_KEYWORDS:
        return True
    if node.type in (Kind.STRING, Kind.TEMPLATE_STRING):
        return literal_name(node) == ""
    return node.type == Kind.NUMBER and not is_truthy_literal(node)


def _same_literal(left: Node, right: Node) -> bool:
    return (
        left.type in LITERALS
        and left.type == right.type
        and collapse(node_text(left)) == collapse(node_text(right))
    )


def _expect_argument(node: Node | None) -> Node | None:
    """The single literal argument of ``expect(L)``, else None."""
    if node is None or node.type != Kind.CALL_EXPRESSION:
        return None
    function = node.child_by_field_name(Field.FUNCTION)
    if function is None or function.type != Kind.IDENTIFIER or node_text(function) != EXPECT_PREFIX:
        return None
    arguments = call_arguments(node)
    if len(arguments) != 1 or arguments[0].type not in LITERALS:
        return None
    return arguments[0]


def assert_method(call: Node, names: AssertNames) -> str | None:
    """The assertion-module method a call runs (``ok`` for ``assert(value)``), None when it
    is not a call into that module."""
    function = call.child_by_field_name(Field.FUNCTION)
    if function is None:
        return None
    if function.type == Kind.IDENTIFIER:
        return names.called.get(node_text(function))
    member = function.child_by_field_name(Field.PROPERTY)
    root = root_identifier(function, MEMBER_CHAIN, Field.OBJECT)
    if member is None or root not in names.modules:
        return None
    method = node_text(member)
    return OK if method == STRICT else method


def _assert_cannot_fail(method: str, arguments: list[Node]) -> bool:
    if method == OK and len(arguments) == 1:
        return is_truthy_literal(arguments[0])
    if method in ASSERT_EQUALITY and len(arguments) == EQUALITY_OPERANDS:
        return _same_literal(arguments[0], arguments[1])
    return False


def _expect_cannot_fail(call: Node, arguments: list[Node]) -> bool:
    function = call.child_by_field_name(Field.FUNCTION)
    if function is None:
        return False
    member = function.child_by_field_name(Field.PROPERTY)
    expected = _expect_argument(function.child_by_field_name(Field.OBJECT))
    if expected is None or member is None:
        return False
    matcher = node_text(member)
    if len(arguments) == 1:
        return matcher in EQUALITY_MATCHERS and _same_literal(expected, arguments[0])
    if len(arguments) > 0:
        return False
    if matcher == TRUTHY_MATCHER:
        return is_truthy_literal(expected)
    return matcher == FALSY_MATCHER and is_falsy_literal(expected)


def is_tautology(call: Node, names: AssertNames) -> bool:
    arguments = call_arguments(call)
    method = assert_method(call, names)
    if method is not None:
        return _assert_cannot_fail(method, arguments)
    return _expect_cannot_fail(call, arguments)


def is_assertion(call: Node, names: AssertNames) -> bool:
    if assert_method(call, names) is not None:
        return True
    function = call.child_by_field_name(Field.FUNCTION)
    return (
        function is not None
        and function.type == Kind.IDENTIFIER
        and node_text(function).startswith((EXPECT_PREFIX, ASSERT))
    )
