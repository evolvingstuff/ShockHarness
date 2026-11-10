"""What a Rust file declares about itself (milestone R3): its modules, ``use`` declarations
and items for the module graph, ``use`` as import facts (STUB002), mutable statics
(STATE001), stated types of parameters and locals (method calls), and dropped calls
(ASYNC001, ASYNC002).

A ``static mut`` is mutable state, and so is a ``static`` holding a ``Mutex``, an ``RwLock``
or an atomic. ``lazy_static!`` and ``thread_local!`` are macros, and stay opaque.
"""

import re
from dataclasses import dataclass, replace

from tree_sitter import Node

from shockharness.ir.model import (
    BINDING_VARIABLE,
    IMPORT_MODULE,
    MODULE_SCOPE,
    NO_ASYNC,
    NO_RECEIVER_FACTS,
    AsyncFacts,
    DiscardedCall,
    ImportFact,
    ModuleBinding,
    ReceiverFacts,
    RustModule,
    RustStructure,
    RustUse,
    Span,
)
from shockharness.ir.rust_functions import impl_owner, scope_for, type_name
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.rust_paths import (
    DOT,
    RustFile,
    arguments_of,
    macro_of,
    qualified_callee,
    use_bindings,
)
from shockharness.ir.rust_strings import string_text
from shockharness.ir.tree_sitter_common import node_span, node_text

USE_DECLARATION = "use_declaration"
MUTABLE_SPECIFIER = "mutable_specifier"
PARAMETER = "parameter"
CALL = "call_expression"
SCOPED = Kind.SCOPED_IDENTIFIER
WILDCARD = "_"
ITEMS = frozenset(
    {
        Kind.FUNCTION_ITEM,
        Kind.CONST_ITEM,
        Kind.STATIC_ITEM,
        Kind.TRAIT_ITEM,
        "struct_item",
        "enum_item",
        "union_item",
        "type_item",
    }
)
UNOPENED = frozenset(
    {Kind.ATTRIBUTE_ITEM, Kind.INNER_ATTRIBUTE_ITEM, Kind.MACRO_DEFINITION, Kind.TOKEN_TREE}
)
SHARED_MUTABLE = re.compile(r"\b(Mutex|RwLock|Atomic[A-Z]\w*)\b")
CONSTRUCTORS = frozenset({"new", "default", "with_capacity"})
DYNAMIC = "<dynamic>"
PATH_ATTRIBUTE = Field.PATH


@dataclass(frozen=True)
class RustDeclarations:
    structure: RustStructure
    imports: tuple[ImportFact, ...]
    bindings: tuple[ModuleBinding, ...]
    receivers: ReceiverFacts
    asynchrony: AsyncFacts


def _path_attribute(module: Node) -> str | None:
    """The file a ``#[path = "x.rs"]`` before a ``mod`` names."""
    current = module.prev_named_sibling
    while current is not None and current.type == Kind.ATTRIBUTE_ITEM:
        attribute = current.named_children[0] if current.named_child_count > 0 else None
        value = None if attribute is None else attribute.child_by_field_name(Field.VALUE)
        if (
            attribute is not None
            and value is not None
            and attribute.named_child_count > 0
            and node_text(attribute.named_children[0]) == PATH_ATTRIBUTE
        ):
            return string_text(value)
        current = current.prev_named_sibling
    return None


def _nested(prefix: str, name: str) -> str:
    if prefix == "":
        return name
    return f"{prefix}{DOT}{name}"


class _Collector:
    def __init__(self, file: RustFile, regions: tuple[Span, ...]) -> None:
        self.file = file
        self.regions = regions
        self.modules: list[RustModule] = []
        self.uses: list[RustUse] = []
        self.items: list[tuple[str, str]] = []
        self.implements: list[tuple[str, str]] = []
        self.imports: list[ImportFact] = []
        self.bindings: list[ModuleBinding] = []
        self.typed: set[tuple[str, str, str]] = set()
        self.discarded: list[DiscardedCall] = []

    def _in_test(self, span: Span) -> bool:
        return any(r.line <= span.line <= r.end_line for r in self.regions)

    def visit(self, node: Node, scope: str, prefix: str) -> None:
        kind = node.type
        if kind == USE_DECLARATION:
            self._use(node, prefix)
        elif kind == Kind.MOD_ITEM:
            self._module(node, prefix)
        elif kind == PARAMETER:
            self._typed(node, scope)
        elif kind == Kind.LET_DECLARATION:
            self._typed(node, scope)
            self._let_discard(node)
        elif kind == Kind.EXPRESSION_STATEMENT and node.named_child_count > 0:
            self._dropped(node.named_children[0])
        elif kind in ITEMS:
            self._item(node, prefix)
        elif kind == Kind.IMPL_ITEM:
            name, traits = impl_owner(node)
            typed, _dot, _trait = name.partition(DOT)
            self.implements.extend((typed, trait) for trait in traits)

    def _item(self, node: Node, prefix: str) -> None:
        name = node.child_by_field_name(Field.NAME)
        if name is not None:
            self.items.append((prefix, node_text(name)))
        if node.type == Kind.STATIC_ITEM:
            self._static(node)

    def _let_discard(self, node: Node) -> None:
        pattern = node.child_by_field_name(Field.PATTERN)
        value = node.child_by_field_name(Field.VALUE)
        if pattern is not None and value is not None and node_text(pattern) == WILDCARD:
            self._dropped(value)

    def _use(self, declaration: Node, prefix: str) -> None:
        span = node_span(self.file.source, declaration)
        in_test = self._in_test(span)
        for local, dotted in use_bindings(declaration):
            path = tuple(dotted.split(DOT))
            self.uses.append(RustUse(prefix, local, path, in_test, span))
            self.imports.append(ImportFact(span, IMPORT_MODULE, dotted, 0, ()))

    def _module(self, node: Node, prefix: str) -> None:
        name = node.child_by_field_name(Field.NAME)
        if name is not None:
            inline = node.child_by_field_name(Field.BODY) is not None
            module = RustModule(prefix, node_text(name), inline, _path_attribute(node))
            self.modules.append(module)

    def _typed(self, node: Node, scope: str) -> None:
        pattern = node.child_by_field_name(Field.PATTERN)
        if pattern is None or pattern.type != Kind.IDENTIFIER:
            return
        stated = node.child_by_field_name(Field.TYPE)
        written = None
        if stated is not None:
            written = type_name(stated)
        else:
            written = _constructed_type(node.child_by_field_name(Field.VALUE))
        if written is not None:
            self.typed.add((scope, node_text(pattern), written))

    def _static(self, node: Node) -> None:
        name = node.child_by_field_name(Field.NAME)
        stated = node.child_by_field_name(Field.TYPE)
        if name is None:
            return
        mutable = any(c.type == MUTABLE_SPECIFIER for c in node.children)
        shared = stated is not None and SHARED_MUTABLE.search(node_text(stated)) is not None
        if mutable or shared:
            span = node_span(self.file.source, name)
            self.bindings.append(
                ModuleBinding(node_text(name), BINDING_VARIABLE, mutable=True, span=span)
            )

    def _dropped(self, value: Node) -> None:
        if value.type != CALL or macro_of(value, self.file.expanded) is not None:
            return
        callee = qualified_callee(value, self.file.names)
        if callee is None:
            callee = DYNAMIC
        self.discarded.append(
            DiscardedCall(
                callee=callee,
                text=self.file.shown(value),
                void=False,
                in_async=False,
                bound_by=None,
                arguments=len(arguments_of(value)),
                in_try=False,
                span=node_span(self.file.source, value),
            )
        )


def _constructed_type(value: Node | None) -> str | None:
    """``Foo`` of ``let x = Foo::new(...)``."""
    if value is None or value.type != CALL:
        return None
    function = value.child_by_field_name(Field.FUNCTION)
    if function is None or function.type != SCOPED:
        return None
    path = function.child_by_field_name(Field.PATH)
    name = function.child_by_field_name(Field.NAME)
    if path is None or name is None or node_text(name) not in CONSTRUCTORS:
        return None
    _head, _separator, last = node_text(path).rpartition("::")
    return last


def collect_rust_declarations(
    file: RustFile, root: Node, regions: tuple[Span, ...]
) -> RustDeclarations:
    collector = _Collector(file, regions)
    stack: list[tuple[Node, str, str]] = [(root, MODULE_SCOPE, "")]
    while len(stack) > 0:
        node, scope, prefix = stack.pop()
        if node.type in UNOPENED:
            continue
        collector.visit(node, scope, prefix)
        inner = scope_for(node, scope)
        held = prefix
        if node.type == Kind.MOD_ITEM:
            name = node.child_by_field_name(Field.NAME)
            if name is not None:
                held = _nested(prefix, node_text(name))
        stack.extend((child, inner, held) for child in reversed(node.children))
    return RustDeclarations(
        structure=RustStructure(
            modules=tuple(collector.modules),
            uses=tuple(collector.uses),
            items=tuple(collector.items),
            implements=tuple(collector.implements),
            test_regions=regions,
        ),
        imports=tuple(sorted(collector.imports, key=lambda i: (i.span, i.module))),
        bindings=tuple(collector.bindings),
        receivers=replace(NO_RECEIVER_FACTS, constructed=tuple(sorted(collector.typed))),
        asynchrony=replace(
            NO_ASYNC, discarded_calls=tuple(sorted(collector.discarded, key=lambda c: c.span))
        ),
    )
