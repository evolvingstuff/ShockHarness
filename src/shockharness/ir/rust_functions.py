"""Function facts for Rust: every unit's control tree, size, calls, locals and writes.

Units are the source file, each function (free, in an ``impl`` or a ``trait``, nested) and
each closure. A unit is named within its file by its modules, type and trait
(``cache.Store.insert``, ``Error.From<io::Error>.from``). ``async`` blocks and ``unsafe``
blocks are part of the unit that holds them.

Everything in Rust is an expression, so ``if``, ``match`` and the loops have the same shape
wherever they appear. Each ``match`` arm is a case (``_`` the default) and ``let ... else``
is a branch. ``?`` is not counted: it propagates and decides nothing here. Calls of the
macros ir/rust_macros.py expands are not calls; their arguments are read. Other macros are
opaque.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from tree_sitter import Node

from shockharness.ir.javascript_functions import Builder, freeze_builders, new_builder
from shockharness.ir.lines import logical_line_count
from shockharness.ir.model import (
    ANONYMOUS_SCOPE,
    CALL_ARGUMENT,
    CALL_ATTRIBUTE,
    CALL_DYNAMIC,
    CALL_NAME,
    CASE_DEFAULT,
    CK_BLOCK,
    CK_CASE,
    CK_ELIF,
    CK_EXPR,
    CK_IF,
    CK_JUMP,
    CK_LOOP,
    CK_RECURSION,
    CK_SWITCH,
    LOOP_FOR,
    LOOP_WHILE,
    MODULE_SCOPE,
    UNIT_ARROW,
    UNIT_FUNCTION,
    UNIT_METHOD,
    UNIT_MODULE,
    WRITE_ASSIGN,
    WRITE_MUTATE,
    CallSite,
    Comment,
    ControlNode,
    FunctionFact,
)
from shockharness.ir.python_functions import count_runs, nested_line_exclusions
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.tree_sitter_common import (
    first_line,
    node_span,
    node_text,
    unit_span,
    unwrap_parentheses,
)
from shockharness.source import SourceText

FUNCTION_TYPES = frozenset({Kind.FUNCTION_ITEM, Kind.CLOSURE_EXPRESSION})
COMMENTS = frozenset({Kind.LINE_COMMENT, Kind.BLOCK_COMMENT})
IF_EXPRESSION = "if_expression"
ELSE_CLAUSE = "else_clause"
MATCH_EXPRESSION = "match_expression"
MATCH_ARM = "match_arm"
MATCH_PATTERN = "match_pattern"
FOR_EXPRESSION = "for_expression"
WHILE_EXPRESSION = "while_expression"
LOOP_EXPRESSION = "loop_expression"
BREAK_EXPRESSION = "break_expression"
CONTINUE_EXPRESSION = "continue_expression"
LET_CONDITION = "let_condition"
LET_CHAIN = "let_chain"
ASSIGNMENT = "assignment_expression"
COMPOUND_ASSIGNMENT = "compound_assignment_expr"
CALL_EXPRESSION = "call_expression"
GENERIC_FUNCTION = "generic_function"
FIELD_EXPRESSION = "field_expression"
INDEX_EXPRESSION = "index_expression"
BLOCK = "block"
BLOCK_WRAPPERS = frozenset({BLOCK, "unsafe_block", "async_block", "const_block"})
LABEL = "label"
ARGUMENTS = "arguments"
PARAMETER = "parameter"
SELF_PARAMETER = "self_parameter"
FUNCTION_MODIFIERS = "function_modifiers"
ASYNC = "async"
SELF = "self"
SELF_TYPE = "Self"
PATH_ROOTS = frozenset({Kind.IDENTIFIER, SELF, "crate", "super", "metavariable"})
PATH_SEPARATOR = "::"
DOT = "."
WILDCARD = "_"
AND = "&&"
STATIC_WRITES = frozenset(
    {"lock", "write", "store", "swap", "fetch_add", "fetch_sub", "fetch_or", "fetch_and"}
)
CLOSURE_PUNCTUATION = frozenset({"|", ",", *COMMENTS})
BOOLEAN_OPERATORS = frozenset({AND, "||"})
SKIPPED = frozenset(
    {
        *COMMENTS,
        Kind.ATTRIBUTE_ITEM,
        Kind.INNER_ATTRIBUTE_ITEM,
        Kind.MACRO_DEFINITION,
        "empty_statement",
        "use_declaration",
        "extern_crate_declaration",
        "struct_item",
        "enum_item",
        "union_item",
        "type_item",
        "associated_type",
        "function_signature_item",
        "foreign_mod_item",
        LABEL,
    }
)
ITEM_CONTAINERS = frozenset({Kind.MOD_ITEM, Kind.IMPL_ITEM, Kind.TRAIT_ITEM})
ACCESS_CHAINS = frozenset({FIELD_EXPRESSION, INDEX_EXPRESSION, Kind.UNARY_EXPRESSION})
PATTERN_NAME_START = 0

_T_STATEMENT = "statement"
_T_EXPRESSION = "expression"
_Stack = list[tuple[str, Node, Builder]]


@dataclass(frozen=True)
class UnitInfo:
    node: Node
    name: str
    kind: str
    class_name: str | None


def _plain(text: str) -> str:
    return "".join(text.split())


def _base_type(node: Node) -> Node:
    """The type behind references and generic arguments."""
    current = node
    while current.type in (Kind.GENERIC_TYPE, Kind.REFERENCE_TYPE):
        inner = current.child_by_field_name(Field.TYPE)
        if inner is None:
            return current
        current = inner
    return current


def _last_segment(node: Node) -> str:
    if node.type == Kind.SCOPED_TYPE_IDENTIFIER:
        name = node.child_by_field_name(Field.NAME)
        if name is not None:
            return node_text(name)
    return _plain(node_text(node))


def _trait_name(trait: Node) -> str:
    """The trait, with its arguments: ``From<io::Error>`` and ``From<u8>`` differ."""
    name = _last_segment(_base_type(trait))
    arguments = trait.child_by_field_name(Field.TYPE_ARGUMENTS)
    if arguments is None:
        return name
    return name + _plain(node_text(arguments))


def _impl_name(node: Node) -> str:
    target = node.child_by_field_name(Field.TYPE)
    if target is None:
        return ANONYMOUS_SCOPE
    name = _last_segment(_base_type(target))
    trait = node.child_by_field_name(Field.TRAIT)
    if trait is None:
        return name
    return f"{name}{DOT}{_trait_name(trait)}"


def type_name(node: Node) -> str:
    """A type's own name, without references, arguments or its path."""
    return _last_segment(_base_type(node))


def impl_owner(node: Node) -> tuple[str, tuple[str, ...]]:
    """(the name a method's owner goes by, the traits it implements) of an ``impl`` or a
    trait: ``Store``, ``Store.Display`` with the base ``Display``, or the trait's own name."""
    if node.type == Kind.TRAIT_ITEM:
        return _own_name(node), ()
    target = node.child_by_field_name(Field.TYPE)
    name = ANONYMOUS_SCOPE
    if target is not None:
        name = _last_segment(_base_type(target))
    trait = node.child_by_field_name(Field.TRAIT)
    if trait is None:
        return name, ()
    base = _last_segment(_base_type(trait))
    return f"{name}{DOT}{base}", (base,)


def _closure_name(node: Node) -> str:
    """Best-effort name of a closure: the variable it is bound to."""
    parent = node.parent
    if parent is not None and parent.type == Kind.LET_DECLARATION:
        pattern = parent.child_by_field_name(Field.PATTERN)
        if pattern is not None and pattern.type == Kind.IDENTIFIER:
            return node_text(pattern)
    return ANONYMOUS_SCOPE


def _own_name(node: Node) -> str:
    if node.type == Kind.IMPL_ITEM:
        return _impl_name(node)
    if node.type == Kind.CLOSURE_EXPRESSION:
        return _closure_name(node)
    name = node.child_by_field_name(Field.NAME)
    if name is None:
        return ANONYMOUS_SCOPE
    return node_text(name)


def scope_for(node: Node, scope: str) -> str:
    """The qualified scope inside ``node``: functions, closures, modules, ``impl`` blocks
    and traits add their name; other nodes keep ``scope``."""
    if node.type not in FUNCTION_TYPES and node.type not in ITEM_CONTAINERS:
        return scope
    name = _own_name(node)
    if scope == MODULE_SCOPE:
        return name
    return f"{scope}{DOT}{name}"


def discover_units(root: Node) -> list[UnitInfo]:
    units: list[UnitInfo] = [UnitInfo(root, MODULE_SCOPE, UNIT_MODULE, None)]
    stack: list[tuple[Node, str, str | None]] = [(root, MODULE_SCOPE, None)]
    while len(stack) > 0:
        node, scope, class_name = stack.pop()
        if node.type in (Kind.MACRO_DEFINITION, Kind.TOKEN_TREE):
            continue
        inner = scope_for(node, scope)
        held = class_name
        if node.type in FUNCTION_TYPES:
            kind = UNIT_ARROW if node.type == Kind.CLOSURE_EXPRESSION else UNIT_FUNCTION
            if class_name is not None and node.type == Kind.FUNCTION_ITEM:
                kind = UNIT_METHOD
            units.append(UnitInfo(node, inner, kind, class_name))
            held = None
        elif node.type in (Kind.IMPL_ITEM, Kind.TRAIT_ITEM):
            held = inner
        elif node.type == Kind.MOD_ITEM:
            held = None
        stack.extend((child, inner, held) for child in reversed(node.children))
    units.sort(key=lambda u: (u.node.start_byte, -u.node.end_byte))
    return units


def dotted_path(node: Node) -> str | None:
    """``a.b.c`` for a path or field chain of plain names (``crate::a::f``, ``self.x.f``);
    ``None`` when a link in it is not a name."""
    parts: list[str] = []
    current: Node | None = node
    while current is not None:
        if current.type in PATH_ROOTS or current.type == SELF_TYPE:
            parts.append(node_text(current))
            return DOT.join(reversed(parts))
        name = None
        if current.type == Kind.SCOPED_IDENTIFIER:
            name, current = (
                current.child_by_field_name(Field.NAME),
                current.child_by_field_name(Field.PATH),
            )
        elif current.type == FIELD_EXPRESSION:
            name, current = (
                current.child_by_field_name(Field.FIELD),
                current.child_by_field_name(Field.VALUE),
            )
        if name is None:
            return None
        parts.append(node_text(name))
    return None


def _boolean_operator(node: Node) -> str | None:
    if node.type == LET_CHAIN:
        return AND
    if node.type != Kind.BINARY_EXPRESSION:
        return None
    operator = node.child_by_field_name(Field.OPERATOR)
    if operator is None or node_text(operator) not in BOOLEAN_OPERATORS:
        return None
    return node_text(operator)


def _flatten(root: Node) -> tuple[list[str], list[Node]]:
    """A chain of ``&&`` and ``||``: its operators in source order and its leaves."""
    operators: list[str] = []
    leaves: list[Node] = []
    stack: list[Node | str] = [root]
    while len(stack) > 0:
        item = stack.pop()
        if isinstance(item, str):
            operators.append(item)
            continue
        current = unwrap_parentheses(item)
        operator = _boolean_operator(current)
        if operator is None:
            leaves.append(item)
            continue
        parts = _members(current)
        for index, part in reversed(list(enumerate(parts))):
            stack.append(part)
            if index > 0:
                stack.append(operator)
    return operators, leaves


def _members(node: Node) -> list[Node]:
    return [c for c in node.named_children if c.type not in COMMENTS]


def _item_members(container: Node, body: Node) -> list[Node]:
    """What a module, ``impl`` or trait body contributes to its unit: an ``impl``'s methods
    are not names bound in the file."""
    members = _members(body)
    if container.type == Kind.MOD_ITEM:
        return members
    return [m for m in members if m.type == Kind.CONST_ITEM]


def pattern_names(pattern: Node) -> set[str]:
    """The variables a pattern binds. A name starting in upper case is a constant or an
    enum variant (``None``), and a path or a struct's own name binds nothing."""
    names: set[str] = set()
    stack = [pattern]
    while len(stack) > 0:
        node = stack.pop()
        if node.type == Kind.SCOPED_IDENTIFIER:
            continue
        if node.type in (Kind.IDENTIFIER, "shorthand_field_identifier"):
            text = node_text(node)
            if not text[PATTERN_NAME_START].isupper():
                names.add(text)
            continue
        constructor = node.child_by_field_name(Field.TYPE)
        stack.extend(
            c for c in node.named_children if constructor is None or c.id != constructor.id
        )
    return names


class _UnitCollector:
    def __init__(self, source: SourceText, unit: UnitInfo, expanded: frozenset[int]) -> None:
        self.source = source
        self.unit = unit
        self.expanded = expanded
        self.root = new_builder(CK_BLOCK, "")
        self.builders: list[Builder] = [self.root]
        self.calls: list[CallSite] = []
        self.locals: set[str] = set()
        self.assigned: list[str] = []
        self.mutated: list[str] = []
        self.statements = 0
        self.own_name = _own_name(unit.node) if unit.node.type in FUNCTION_TYPES else None
        self.controls: dict[str, Callable[[_Stack, Node, Builder], None]] = {
            IF_EXPRESSION: self._if_expression,
            MATCH_EXPRESSION: self._match,
            FOR_EXPRESSION: self._for,
            WHILE_EXPRESSION: self._while,
            LOOP_EXPRESSION: self._loop,
            **{wrapper: self._block for wrapper in BLOCK_WRAPPERS},
        }

    def _new(self, kind: str, label: str, parent: Builder) -> Builder:
        builder = new_builder(kind, label)
        parent.children.append(builder)
        self.builders.append(builder)
        return builder

    def _expr(self, stack: _Stack, node: Node | None, parent: Builder) -> None:
        if node is not None:
            stack.append((_T_EXPRESSION, node, parent))

    def _push_statements(self, stack: _Stack, members: Sequence[Node], parent: Builder) -> None:
        for member in reversed(members):
            stack.append((_T_STATEMENT, member, parent))

    def _push_body(self, stack: _Stack, body: Node | None, parent: Builder) -> None:
        """A block's statements, or a single expression as the one statement."""
        if body is None:
            return
        if body.type == BLOCK:
            self._push_statements(stack, _members(body), parent)
        else:
            stack.append((_T_STATEMENT, body, parent))

    # -- statements -------------------------------------------------------------------

    def _statement(self, stack: _Stack, node: Node, parent: Builder) -> None:
        kind = node.type
        if kind in SKIPPED:
            return
        if kind in ITEM_CONTAINERS:
            body = node.child_by_field_name(Field.BODY)
            if body is not None:
                self._push_statements(stack, _item_members(node, body), parent)
            return
        self.statements += 1
        if kind == Kind.FUNCTION_ITEM:
            self.locals.add(_own_name(node))
        elif kind == Kind.LET_DECLARATION:
            self._let(stack, node, parent)
        elif kind in (Kind.CONST_ITEM, Kind.STATIC_ITEM):
            self._expr(stack, node.child_by_field_name(Field.VALUE), self._new(CK_EXPR, "", parent))
        else:
            self._value(stack, node, parent)

    def _value(self, stack: _Stack, node: Node, parent: Builder) -> None:
        """An expression in statement position: control flow sits directly in the block."""
        inner = node
        if node.type == Kind.EXPRESSION_STATEMENT:
            members = _members(node)
            if len(members) != 1:
                return
            inner = members[0]
        if inner.type in self.controls:
            self.controls[inner.type](stack, inner, parent)
        else:
            self._expr(stack, inner, self._new(CK_EXPR, "", parent))

    def _let(self, stack: _Stack, node: Node, parent: Builder) -> None:
        pattern = node.child_by_field_name(Field.PATTERN)
        if pattern is not None:
            self.locals.update(pattern_names(pattern))
        value = node.child_by_field_name(Field.VALUE)
        otherwise = node.child_by_field_name(Field.ALTERNATIVE)
        if otherwise is None:
            self._expr(stack, value, self._new(CK_EXPR, "", parent))
            return
        branch = self._new(CK_IF, "", parent)  # let ... else { diverges }
        condition = self._new(CK_EXPR, "", branch)
        self._push_body(stack, otherwise, self._new(CK_BLOCK, "", branch))
        self._expr(stack, value, condition)

    # -- control flow -----------------------------------------------------------------

    def _if_expression(self, stack: _Stack, node: Node, parent: Builder) -> None:
        self._if(stack, node, parent, CK_IF)

    def _if(self, stack: _Stack, node: Node, parent: Builder, kind: str) -> None:
        """An ``if`` and its ``else if`` chain, in a loop (see the Python collector)."""
        branches: list[tuple[Node, Builder, Builder]] = []
        while True:
            builder = self._new(kind, "", parent)
            condition = self._new(CK_EXPR, "", builder)
            branches.append((node, self._new(CK_BLOCK, "", builder), condition))
            alternative = node.child_by_field_name(Field.ALTERNATIVE)
            if alternative is None or alternative.type != ELSE_CLAUSE:
                break
            members = _members(alternative)
            if len(members) != 1:
                break
            if members[0].type != IF_EXPRESSION:
                self._push_body(stack, members[0], self._new(CK_BLOCK, "", builder))
                break
            self.statements += 1
            node, parent, kind = members[0], builder, CK_ELIF
        for branch, then_block, condition in reversed(branches):
            self._push_body(stack, branch.child_by_field_name(Field.CONSEQUENCE), then_block)
            self._expr(stack, branch.child_by_field_name(Field.CONDITION), condition)

    def _match(self, stack: _Stack, node: Node, parent: Builder) -> None:
        builder = self._new(CK_SWITCH, "", parent)
        subject = self._new(CK_EXPR, "", builder)
        body = node.child_by_field_name(Field.BODY)
        if body is not None:
            for arm in body.named_children:
                if arm.type == MATCH_ARM:
                    self._arm(stack, arm, builder)
        self._expr(stack, node.child_by_field_name(Field.VALUE), subject)

    def _arm(self, stack: _Stack, arm: Node, builder: Builder) -> None:
        pattern = arm.child_by_field_name(Field.PATTERN)
        guard_node = None if pattern is None else pattern.child_by_field_name(Field.CONDITION)
        label = ""
        if pattern is not None and guard_node is None and node_text(pattern) == WILDCARD:
            label = CASE_DEFAULT
        case = self._new(CK_CASE, label, builder)
        guard = self._new(CK_EXPR, "", case)
        value = self._new(CK_BLOCK, "", case)
        self._push_body(stack, arm.child_by_field_name(Field.VALUE), value)
        self._expr(stack, guard_node, guard)
        if pattern is not None:
            for part in pattern.named_children:
                if guard_node is None or part.id != guard_node.id:
                    self.locals.update(pattern_names(part))

    def _for(self, stack: _Stack, node: Node, parent: Builder) -> None:
        loop = self._new(CK_LOOP, LOOP_FOR, parent)
        condition = self._new(CK_EXPR, "", loop)
        self._push_body(stack, node.child_by_field_name(Field.BODY), self._new(CK_BLOCK, "", loop))
        pattern = node.child_by_field_name(Field.PATTERN)
        if pattern is not None:
            self.locals.update(pattern_names(pattern))
        self._expr(stack, node.child_by_field_name(Field.VALUE), condition)

    def _while(self, stack: _Stack, node: Node, parent: Builder) -> None:
        loop = self._new(CK_LOOP, LOOP_WHILE, parent)
        condition = self._new(CK_EXPR, "", loop)
        self._push_body(stack, node.child_by_field_name(Field.BODY), self._new(CK_BLOCK, "", loop))
        self._expr(stack, node.child_by_field_name(Field.CONDITION), condition)

    def _loop(self, stack: _Stack, node: Node, parent: Builder) -> None:
        loop = self._new(CK_LOOP, LOOP_WHILE, parent)
        self._new(CK_EXPR, "", loop)
        self._push_body(stack, node.child_by_field_name(Field.BODY), self._new(CK_BLOCK, "", loop))

    def _block(self, stack: _Stack, node: Node, parent: Builder) -> None:
        """A plain, ``unsafe`` or ``async`` block runs its statements in this unit."""
        block = node
        if node.type != BLOCK:
            inner = [c for c in node.named_children if c.type == BLOCK]
            if len(inner) != 1:
                return
            block = inner[0]
        self._push_statements(stack, _members(block), self._new(CK_BLOCK, "", parent))

    # -- expressions ------------------------------------------------------------------

    def _expression(self, stack: _Stack, node: Node, parent: Builder) -> None:
        kind = node.type
        if kind in COMMENTS or kind in FUNCTION_TYPES or kind == Kind.MACRO_INVOCATION:
            return
        if kind in self.controls:
            self.controls[kind](stack, node, parent)
            return
        if _boolean_operator(unwrap_parentheses(node)) is not None:
            operators, leaves = _flatten(node)
            parent.operators += len(operators)
            parent.sequences += count_runs(operators)
            for leaf in reversed(leaves):
                self._expr(stack, leaf, parent)
            return
        self._record(node, parent)
        if kind == LET_CONDITION:
            self._expr(stack, node.child_by_field_name(Field.VALUE), parent)
            return
        for child in reversed(_members(node)):
            self._expr(stack, child, parent)

    def _record(self, node: Node, parent: Builder) -> None:
        """What an expression adds besides its children: writes, calls, bound names."""
        kind = node.type
        if kind in (ASSIGNMENT, COMPOUND_ASSIGNMENT) and not self._is_macro_argument(node):
            self._write(node.child_by_field_name(Field.LEFT))
        elif kind == CALL_EXPRESSION:
            self._call(node, parent)
        elif kind in (BREAK_EXPRESSION, CONTINUE_EXPRESSION):
            if any(c.type == LABEL for c in node.named_children):
                self._new(CK_JUMP, "", parent).labeled = True
        elif kind == LET_CONDITION:
            pattern = node.child_by_field_name(Field.PATTERN)
            if pattern is not None:
                self.locals.update(pattern_names(pattern))

    def _is_macro_argument(self, node: Node) -> bool:
        """``format!("{a}", a = 1)``: a named argument, not an assignment."""
        arguments = node.parent
        if arguments is None or arguments.type != ARGUMENTS or arguments.parent is None:
            return False
        return self._is_macro_call(arguments.parent)

    def _is_macro_call(self, call: Node) -> bool:
        function = call.child_by_field_name(Field.FUNCTION)
        return function is not None and function.end_byte - 1 in self.expanded

    def _write(self, target: Node | None) -> None:
        if target is None:
            return
        if target.type == Kind.IDENTIFIER:
            self.assigned.append(node_text(target))
            return
        current = target
        while current.type in ACCESS_CHAINS and current.named_child_count > 0:
            current = current.named_children[0]  # what is accessed comes first in each
        if current.type == Kind.IDENTIFIER:
            self.mutated.append(node_text(current))

    def _call(self, node: Node, parent: Builder) -> None:
        if self._is_macro_call(node):
            return
        function = node.child_by_field_name(Field.FUNCTION)
        if function is not None:
            self._callee(node, unwrap_parentheses(function), parent)
        arguments = node.child_by_field_name(Field.ARGUMENTS)
        if arguments is None:
            return
        for argument in arguments.named_children:
            if argument.type == Kind.IDENTIFIER:
                span = node_span(self.source, argument)
                self.calls.append(
                    CallSite(span, node_text(argument), CALL_ARGUMENT, receiver_self=False)
                )

    def _callee(self, call: Node, callee: Node, parent: Builder) -> None:
        span = node_span(self.source, call)
        if callee.type == GENERIC_FUNCTION:
            inner = callee.child_by_field_name(Field.FUNCTION)
            if inner is not None:
                callee = inner
        dotted = dotted_path(callee)
        if dotted is None:
            self.calls.append(CallSite(span, first_line(callee), CALL_DYNAMIC, receiver_self=False))
            return
        head, _dot, last = dotted.partition(DOT)
        if last in STATIC_WRITES and head.isupper():
            self.mutated.append(head)  # COUNTER.fetch_add(1, ..), STATE.lock(): a static written
        receiver = head in (SELF, SELF_TYPE)
        shape = CALL_NAME if last == "" else CALL_ATTRIBUTE
        self.calls.append(CallSite(span, dotted, shape, receiver))
        if dotted == self.own_name or (receiver and last == self.own_name):
            self._new(CK_RECURSION, "", parent)

    # -- driver -----------------------------------------------------------------------

    def _seed(self, stack: _Stack) -> None:
        node = self.unit.node
        if node.type not in FUNCTION_TYPES:
            self._push_statements(stack, _members(node), self.root)
            return
        parameters = node.child_by_field_name(Field.PARAMETERS)
        if parameters is not None:
            self.locals.update(_pattern_names_of_parameters(parameters))
        self._push_body(stack, node.child_by_field_name(Field.BODY), self.root)

    def run(self) -> None:
        stack: _Stack = []
        self._seed(stack)
        while len(stack) > 0:
            task, payload, parent = stack.pop()
            if task == _T_STATEMENT:
                self._statement(stack, payload, parent)
            else:
                self._expression(stack, payload, parent)

    def freeze(self) -> ControlNode:
        return freeze_builders(self.builders, self.root)

    def writes(self) -> tuple[tuple[str, str], ...]:
        found = {(n, WRITE_ASSIGN) for n in self.assigned if n not in self.locals}
        found.update((n, WRITE_MUTATE) for n in self.mutated if n not in self.locals)
        return tuple(sorted(found))


def _pattern_names_of_parameters(parameters: Node) -> set[str]:
    names: set[str] = set()
    for parameter in parameters.named_children:
        pattern = parameter.child_by_field_name(Field.PATTERN)
        if pattern is not None:
            names.update(pattern_names(pattern))
        elif parameter.type == Kind.IDENTIFIER:  # a closure's untyped parameter
            names.add(node_text(parameter))
    return names


def closure_parameters(parameters: Node | None) -> list[Node]:
    """A closure's parameters, ``|_|`` included (the grammar leaves ``_`` unnamed)."""
    if parameters is None:
        return []
    return [c for c in parameters.children if c.type not in CLOSURE_PUNCTUATION]


def _is_async(node: Node) -> bool:
    return any(
        modifier.type == ASYNC
        for child in node.named_children
        if child.type == FUNCTION_MODIFIERS
        for modifier in child.children
    )


def _parameter_count(node: Node) -> int:
    """The unit's own parameters, ``self`` included, as the other languages count them."""
    if node.type not in FUNCTION_TYPES:
        return 0
    parameters = node.child_by_field_name(Field.PARAMETERS)
    if parameters is None:
        return 0
    if node.type == Kind.CLOSURE_EXPRESSION:
        return len(closure_parameters(parameters))
    return sum(1 for c in parameters.named_children if c.type in (PARAMETER, SELF_PARAMETER))


def collect_rust_functions(
    source: SourceText, root: Node, comments: Sequence[Comment], expanded: frozenset[int]
) -> tuple[FunctionFact, ...]:
    units = discover_units(root)
    spans = [unit_span(source, unit.node, Kind.SOURCE_FILE) for unit in units]
    facts: list[FunctionFact] = []
    for index, unit in enumerate(units):
        collector = _UnitCollector(source, unit, expanded)
        collector.run()
        span = spans[index]
        nested = nested_line_exclusions(
            span,
            [
                (other, units[other_index].node.type == Kind.CLOSURE_EXPRESSION)
                for other_index, other in enumerate(spans)
                if other_index != index
            ],
        )
        facts.append(
            FunctionFact(
                name=unit.name,
                kind=unit.kind,
                is_async=_is_async(unit.node),
                is_generator=False,
                span=span,
                parameters=_parameter_count(unit.node),
                statements=collector.statements,
                logical_lines=logical_line_count(source, comments, span, nested),
                control=collector.freeze(),
                calls=tuple(sorted(collector.calls, key=lambda c: c.span)),
                class_name=unit.class_name,
                locals=frozenset(collector.locals),
                globals_declared=frozenset(),
                writes=collector.writes(),
            )
        )
    return tuple(facts)
