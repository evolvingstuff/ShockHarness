"""Test code inside production files (milestone R1, spec 21.1 decision 57).

Rust's unit tests live in the file they test, in ``#[cfg(test)] mod tests``, so a role per
file is wrong for Rust. A region is an item with a test attribute, from the attribute to
the end of the item, or the whole file or module under an inner ``#![cfg(test)]``.
"""

from tree_sitter import Node

from shockharness.ir.model import Span
from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.tree_sitter_common import node_span, node_text, unit_span
from shockharness.source import SourceText

COMMENTS = frozenset({Kind.LINE_COMMENT, Kind.BLOCK_COMMENT})
CONFIGURATION = "cfg"
TEST = "test"
ALL_OF = "all"
TEST_ATTRIBUTES = frozenset(
    {
        TEST,
        "bench",
        "tokio::test",
        "async_std::test",
        "actix_rt::test",
        "actix_web::test",
        "test_log::test",
        "rstest",
        "test_case",
    }
)
CONTAINERS = frozenset({Kind.MOD_ITEM, Kind.IMPL_ITEM, Kind.TRAIT_ITEM})


def _attribute(item: Node) -> Node | None:
    found = [c for c in item.named_children if c.type == Kind.ATTRIBUTE]
    return found[0] if len(found) == 1 else None


def _configured_for_tests(attribute: Node) -> bool:
    """``cfg(test)`` or ``cfg(all(test, ...))``: compiled for tests only. ``any(test, x)``
    is compiled without tests too, and ``not(test)`` is the opposite."""
    arguments = attribute.child_by_field_name(Field.ARGUMENTS)
    if arguments is None:
        return False
    parts = arguments.named_children
    if len(parts) == 1:
        return node_text(parts[0]) == TEST
    return (
        len(parts) > 1
        and node_text(parts[0]) == ALL_OF
        and any(node_text(c) == TEST for c in parts[1].named_children)
    )


def _marks_tests(item: Node) -> bool:
    attribute = _attribute(item)
    if attribute is None or attribute.named_child_count == 0:
        return False
    name = node_text(attribute.named_children[0])
    return name in TEST_ATTRIBUTES or (name == CONFIGURATION and _configured_for_tests(attribute))


def _members(container: Node) -> Node:
    body = container.child_by_field_name(Field.BODY)
    if body is None:
        return container
    return body


def _attributed(members: Node) -> tuple[list[Node], list[tuple[list[Node], Node]]]:
    """The inner attributes of a body, and each item with the attributes before it."""
    inner: list[Node] = []
    items: list[tuple[list[Node], Node]] = []
    attributes: list[Node] = []
    for child in members.named_children:
        if child.type == Kind.INNER_ATTRIBUTE_ITEM:
            inner.append(child)
        elif child.type == Kind.ATTRIBUTE_ITEM:
            attributes.append(child)
        elif child.type not in COMMENTS:
            items.append((attributes, child))
            attributes = []
    return inner, items


class _Regions:
    def __init__(self, source: SourceText) -> None:
        self.source = source
        self.found: list[Span] = []
        self.containers: list[Node] = []

    def _whole(self, owner: Node) -> None:
        self.found.append(unit_span(self.source, owner, Kind.SOURCE_FILE))

    def _item(self, first: Node, item: Node) -> None:
        start = node_span(self.source, first)
        end = node_span(self.source, item)
        self.found.append(Span(start.line, start.column, end.end_line, end.end_column))

    def visit(self, owner: Node) -> None:
        """The regions directly in ``owner``; containers that hold none are looked in."""
        inner, items = _attributed(_members(owner))
        if any(_marks_tests(attribute) for attribute in inner):
            self._whole(owner)
            return
        for attributes, item in items:
            if any(_marks_tests(attribute) for attribute in attributes):
                self._item(attributes[0], item)
            elif item.type in CONTAINERS:
                self.containers.append(item)


def collect_test_regions(source: SourceText, root: Node) -> tuple[Span, ...]:
    regions = _Regions(source)
    regions.containers.append(root)
    while len(regions.containers) > 0:
        regions.visit(regions.containers.pop())
    return tuple(sorted(regions.found))
