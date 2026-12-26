"""The ways Rust code silences an error, as catch facts (milestone R2).

Rust has no exceptions: an error is a value and a panic ends the thread. What corresponds
to a catch, for EXC001, EXC002 and DEF005:

* ``std::panic::catch_unwind``, the one real catch: a broad catch of ``panic``, which an
  ``[[rules.exceptions.boundaries]]`` entry for language ``rust`` may approve (EXC001);
* ``Err(_) => ...`` and ``Err(e) => ...`` match arms and ``if let Err(e) = x { ... }``,
  classified by what they do. An arm for one error (``Err(Kind::Missing)``) or with a guard
  chooses what it handles and is not one;
* ``let _ = call();`` and a statement ``call().ok();``, which discard the result, and are
  the forms the compiler's ``unused_must_use`` stops seeing. A call may not be fallible:
  the facts have no types;
* ``.unwrap_or_else(|e| ...)``: only ``Result``'s takes the error as a parameter.

The value handlers are never EXC001's: every ``Result`` is handled by one.
"""

from tree_sitter import Node

from shockharness.ir.model import (
    BODY_EMPTY,
    BODY_LOGGING_ONLY,
    BODY_OTHER,
    BODY_RAISE_CHAINED,
    BODY_RAISE_OTHER,
    BODY_RERAISE,
    BODY_RETURN_FALLBACK,
    CATCH_RUST_DISCARD,
    CATCH_RUST_ERR,
    CATCH_RUST_FALLBACK,
    CATCH_RUST_PANIC,
    CONFIDENCE_EXACT,
    MODULE_SCOPE,
    CatchFact,
    ExceptionIdentity,
    HandlerBody,
    TryStatement,
)
from shockharness.ir.rust_functions import closure_parameters, scope_for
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
from shockharness.ir.tree_sitter_common import node_span, node_text

PANIC = "panic"
CATCH_UNWIND = "catch_unwind"
ERR = "Err"
OK_OR_SOME = frozenset({"Ok", "Some"})
OK = "ok"
UNWRAP_OR_ELSE = "unwrap_or_else"
ENV_READS = frozenset({"std.env.var", "std.env.var_os", "env.var", "env.var_os"})
PASSED_THROUGH = frozenset({"ok", "map_err"})
WRITING_MACROS = frozenset({"write", "writeln"})
RAISING_MACROS = frozenset({"bail", "anyhow"})
DIVERGING_MACROS = frozenset({"panic", "unreachable", "todo", "unimplemented"})
DIVERGING_CALLS = frozenset(
    {"std.process.exit", "process.exit", "std.process.abort", "process.abort"}
)
LOGGING_MACROS = frozenset(
    {"trace", "debug", "info", "warn", "error", "print", "println", "eprint", "eprintln", "dbg"}
)
LITERAL_KINDS = frozenset(
    {
        Kind.INTEGER_LITERAL,
        Kind.FLOAT_LITERAL,
        "boolean_literal",
        "string_literal",
        "raw_string_literal",
        "char_literal",
        "unit_expression",
    }
)
NONE = "None"
VECTOR = "vec"
EMPTY_CONSTRUCTORS = frozenset({"new", "default"})
TUPLE_STRUCT_PATTERN = "tuple_struct_pattern"
MATCH_ARM = "match_arm"
MATCH_PATTERN = "match_pattern"
IF_EXPRESSION = "if_expression"
LET_CONDITION = "let_condition"
BLOCK = "block"
RETURN = "return_expression"
JUMPS = frozenset({"continue_expression", "break_expression"})
AWAIT = "await_expression"
CALL = "call_expression"
CLOSURE_PARAMETERS = "closure_parameters"
PATTERN_WILDCARD = "_"
WILDCARD_DISCARD = "the result is discarded"
EMPTY_DETAIL = "the handler is empty; the error vanishes"
UNCLASSIFIED = HandlerBody(BODY_OTHER, "handler body is not classified")


def is_env_read(node: Node, names: dict[str, str]) -> bool:
    """``env::var("X")``, seen through ``.ok()`` and ``.map_err(...)``."""
    current = node
    while True:
        method = method_of(current)
        if method is None or method[1] not in PASSED_THROUGH:
            break
        current = method[0]
    if current.type != CALL:
        return False
    return qualified_callee(current, names) in ENV_READS


def is_literal_like(node: Node, file: RustFile) -> bool:
    """A literal, ``None``, ``()``, an empty ``vec![]``, ``String::new()``,
    ``T::default()``, or one of those inside ``Ok``/``Some``."""
    if node.type in LITERAL_KINDS or node_text(node) == NONE:
        return True
    if node.type != CALL:
        return False
    return _is_empty_call(node, file)


def _is_empty_call(call: Node, file: RustFile) -> bool:
    """``vec![]``, ``T::new()``, ``T::default()``, or a literal inside ``Ok``/``Some``."""
    arguments = arguments_of(call)
    macro = macro_of(call, file.expanded)
    if macro is not None:
        return macro == VECTOR and len(arguments) == 0
    callee = function_of(call)
    if callee is None:
        return False
    name = last_segment(node_text(callee).replace("::", "."))
    if name in OK_OR_SOME and len(arguments) == 1:
        return is_literal_like(arguments[0], file)
    return name in EMPTY_CONSTRUCTORS and len(arguments) == 0


def _mentions(node: Node, name: str | None) -> bool:
    """The caught error's name appears in the expression, a format string's ``{e}`` too."""
    if name is None:
        return False
    stack = [node]
    while len(stack) > 0:
        current = stack.pop()
        if current.type == Kind.IDENTIFIER and node_text(current) == name:
            return True
        if current.type == "string_content" and "{" + name in node_text(current):
            return True
        stack.extend(current.children)
    return False


def _is_logging(statement: Node, file: RustFile) -> bool:
    value = _unwrapped(statement)
    return macro_of(value, file.expanded) in LOGGING_MACROS


def _unwrapped(statement: Node) -> Node:
    if statement.type == Kind.EXPRESSION_STATEMENT and statement.named_child_count > 0:
        return statement.named_children[0]
    return statement


def _classify_err(call: Node, name: str | None, file: RustFile) -> HandlerBody:
    arguments = arguments_of(call)
    text = file.shown(call)
    if len(arguments) == 1 and name is not None and node_text(arguments[0]) == name:
        return HandlerBody(BODY_RERAISE, text)
    if _mentions(call, name):
        return HandlerBody(BODY_RAISE_CHAINED, text)
    return HandlerBody(BODY_RAISE_OTHER, file.shown(call))


def _is_err(node: Node) -> bool:
    if node.type != CALL:
        return False
    callee = function_of(node)
    return callee is not None and node_text(callee) == ERR


def _classify_value(value: Node, name: str | None, file: RustFile) -> HandlerBody:
    if value.type == "unit_expression":
        return HandlerBody(BODY_EMPTY, EMPTY_DETAIL)
    if _is_err(value) or macro_of(value, file.expanded) in RAISING_MACROS:
        return _classify_err(value, name, file)
    if is_literal_like(value, file):
        return HandlerBody(BODY_RETURN_FALLBACK, file.shown(value))
    return UNCLASSIFIED


def classify_statements(statements: list[Node], name: str | None, file: RustFile) -> HandlerBody:
    if len(statements) == 0:
        return HandlerBody(BODY_EMPTY, EMPTY_DETAIL)
    remaining = [s for s in statements if not _is_logging(s, file)]
    if len(remaining) == 0:
        return HandlerBody(BODY_LOGGING_ONLY, "handler only logs")
    if len(remaining) != 1:
        return UNCLASSIFIED
    value = _unwrapped(remaining[0])
    if value.type in JUMPS:
        return HandlerBody(BODY_EMPTY, f"{node_text(value)}: the error vanishes")
    if value.type != RETURN:
        return _classify_value(value, name, file)
    if value.named_child_count == 0:
        return HandlerBody(BODY_RETURN_FALLBACK, node_text(value))
    return _classify_value(value.named_children[0], name, file)


def diverges(body: Node, file: RustFile) -> bool:
    """``body`` never yields a value: it ends in ``panic!``, ``unreachable!``, ``todo!``,
    ``unimplemented!`` or a call to ``process::exit`` or ``process::abort``."""
    statements = _body_statements(body)
    if len(statements) == 0:
        return False
    *_, final = statements
    last = _unwrapped(final)
    if macro_of(last, file.expanded) in DIVERGING_MACROS:
        return True
    return last.type == CALL and qualified_callee(last, file.names) in DIVERGING_CALLS


def _body_statements(body: Node | None) -> list[Node]:
    if body is None:
        return []
    if body.type != BLOCK:
        return [body]
    return [c for c in body.named_children if c.type not in (Kind.LINE_COMMENT, Kind.BLOCK_COMMENT)]


def err_binding(pattern: Node | None) -> tuple[bool, str | None]:
    """(``pattern`` is ``Err(_)`` or ``Err(name)``, the name)."""
    if pattern is None or pattern.type != TUPLE_STRUCT_PATTERN:
        return False, None
    constructor = pattern.child_by_field_name(Field.TYPE)
    if constructor is None or last_segment(node_text(constructor).replace("::", ".")) != ERR:
        return False, None
    bound = [c for c in pattern.named_children if c.id != constructor.id]
    if len(bound) == 0:
        return True, None
    if len(bound) == 1 and bound[0].type == Kind.IDENTIFIER:
        return True, node_text(bound[0])
    return False, None


def _arm_pattern(arm: Node) -> Node | None:
    """The pattern of an arm without a guard."""
    pattern = arm.child_by_field_name(Field.PATTERN)
    if pattern is None or pattern.child_by_field_name(Field.CONDITION) is not None:
        return None
    parts = pattern.named_children
    return parts[0] if len(parts) == 1 else None


class _Collector:
    def __init__(self, file: RustFile) -> None:
        self.file = file
        self.found: list[CatchFact] = []

    def _add(
        self,
        node: Node,
        kind: str,
        scope: str,
        body: HandlerBody,
        name: str | None,
    ) -> None:
        self.found.append(
            CatchFact(
                span=node_span(self.file.source, node),
                kind=kind,
                scope=scope,
                identities=(),
                bare=True,
                bound_name=name,
                body=body,
                try_statements=(),
                narrowed_from=None,
                guard_call=None,
                guard_body=None,
                lost_causes=(),
            )
        )

    def visit(self, node: Node, scope: str) -> None:
        if node.type == MATCH_ARM:
            self._arm(node, scope)
        elif node.type == IF_EXPRESSION:
            self._if_let(node, scope)
        elif node.type == Kind.LET_DECLARATION:
            self._let(node, scope)
        elif node.type == Kind.EXPRESSION_STATEMENT:
            self._dropped_ok(node, scope)
        elif node.type == CALL:
            self._call(node, scope)

    def _arm(self, arm: Node, scope: str) -> None:
        matches, name = err_binding(_arm_pattern(arm))
        if matches:
            statements = _body_statements(arm.child_by_field_name(Field.VALUE))
            body = classify_statements(statements, name, self.file)
            self._add(arm, CATCH_RUST_ERR, scope, body, name)

    def _if_let(self, node: Node, scope: str) -> None:
        condition = node.child_by_field_name(Field.CONDITION)
        if condition is None or condition.type != LET_CONDITION:
            return
        matches, name = err_binding(condition.child_by_field_name(Field.PATTERN))
        if matches:
            statements = _body_statements(node.child_by_field_name(Field.CONSEQUENCE))
            body = classify_statements(statements, name, self.file)
            self._add(node, CATCH_RUST_ERR, scope, body, name)

    def _is_discarded_call(self, value: Node) -> bool:
        current = value
        if current.type == AWAIT and current.named_child_count > 0:
            current = current.named_children[0]
        macro = macro_of(current, self.file.expanded)
        if macro is not None:
            return macro in WRITING_MACROS
        return current.type == CALL

    def _let(self, node: Node, scope: str) -> None:
        pattern = node.child_by_field_name(Field.PATTERN)
        value = node.child_by_field_name(Field.VALUE)
        if pattern is None or value is None or node_text(pattern) != PATTERN_WILDCARD:
            return
        if self._is_discarded_call(value):
            self._add(
                node, CATCH_RUST_DISCARD, scope, HandlerBody(BODY_EMPTY, WILDCARD_DISCARD), None
            )

    def _dropped_ok(self, statement: Node, scope: str) -> None:
        value = _unwrapped(statement)
        method = method_of(value)
        if method is not None and method[1] == OK and len(arguments_of(value)) == 0:
            detail = HandlerBody(BODY_EMPTY, ".ok() turns the error into None and drops it")
            self._add(statement, CATCH_RUST_DISCARD, scope, detail, None)

    def _call(self, call: Node, scope: str) -> None:
        callee = qualified_callee(call, self.file.names)
        if callee is not None and last_segment(callee) == CATCH_UNWIND:
            self._catch_unwind(call, scope)
            return
        method = method_of(call)
        if method is not None and method[1] == UNWRAP_OR_ELSE:
            if not is_env_read(method[0], self.file.names):
                self._unwrap_or_else(call, scope)

    def _unwrap_or_else(self, call: Node, scope: str) -> None:
        closure = arguments_of(call)
        if len(closure) != 1 or closure[0].type != Kind.CLOSURE_EXPRESSION:
            return
        parameters = closure[0].child_by_field_name(Field.PARAMETERS)
        bound = closure_parameters(parameters)
        if len(bound) != 1:
            return  # Option's unwrap_or_else takes no parameter: DEF004's
        name = None
        if bound[0].type == Kind.IDENTIFIER:
            name = node_text(bound[0])
        statements = _body_statements(closure[0].child_by_field_name(Field.BODY))
        body = classify_statements(statements, name, self.file)
        self._add(call, CATCH_RUST_FALLBACK, scope, body, name)

    def _catch_unwind(self, call: Node, scope: str) -> None:
        identity = ExceptionIdentity(PANIC, PANIC, CONFIDENCE_EXACT, broad=True)
        arguments = arguments_of(call)
        statements = [] if len(arguments) == 0 else [arguments[0]]
        self.found.append(
            CatchFact(
                span=node_span(self.file.source, call),
                kind=CATCH_RUST_PANIC,
                scope=scope,
                identities=(identity,),
                bare=False,
                bound_name=None,
                body=UNCLASSIFIED,
                try_statements=tuple(
                    TryStatement(node_span(self.file.source, s), self.file.shown(s), None)
                    for s in statements
                ),
                narrowed_from=None,
                guard_call=None,
                guard_body=None,
                lost_causes=(),
            )
        )


def collect_rust_catches(file: RustFile, root: Node) -> tuple[CatchFact, ...]:
    collector = _Collector(file)
    stack: list[tuple[Node, str]] = [(root, MODULE_SCOPE)]
    while len(stack) > 0:
        node, scope = stack.pop()
        collector.visit(node, scope)
        inner = scope_for(node, scope)
        stack.extend((child, inner) for child in reversed(node.children))
    return tuple(sorted(collector.found, key=lambda fact: fact.span))
