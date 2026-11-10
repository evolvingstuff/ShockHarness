"""The arguments of Rust's standard macros, made visible to the rules (milestone R1).

tree-sitter leaves a macro's arguments as an unparsed token tree. On the measured corpus
15% of the source is inside macro invocations, most of it ``assert_eq!`` and the like, so
the code there would be invisible. The arguments of the macros below are ordinary
expressions, so the source is rewritten before the final parse: ``name!(`` becomes
``name_(``, a call, and ``vec![a; n]`` becomes ``vec_(a, n)``. Each edit replaces one byte
with one byte, so every line and column of the source is unchanged, and :func:`expand`
reports the rewritten bytes so the callers can tell a macro from a real call.

An invocation whose arguments do not parse as expressions (``tracing``'s ``target: "x"``,
``matches!`` with a guard) goes back to being a token tree, and so does one where an item
goes (it generates items). Other macros and ``macro_rules!`` bodies stay opaque. Numbers
inside them are still seen, as tokens.
"""

from collections.abc import Callable
from dataclasses import dataclass

from tree_sitter import Node

from shockharness.ir.rust_nodes import Field, Kind
from shockharness.ir.tree_sitter_common import first_error, node_text

EXPRESSION_MACROS = frozenset(
    {
        "assert",
        "assert_eq",
        "assert_ne",
        "debug_assert",
        "debug_assert_eq",
        "debug_assert_ne",
        "format",
        "print",
        "println",
        "eprint",
        "eprintln",
        "write",
        "writeln",
        "panic",
        "todo",
        "unimplemented",
        "unreachable",
        "matches",
        "dbg",
        "vec",
        "trace",
        "debug",
        "info",
        "warn",
        "error",
        "anyhow",
        "bail",
        "ensure",
    }
)
VECTOR = "vec"
BANG = "!"
SEMICOLON = ";"
OPEN_PARENTHESIS = "("
OPEN_BRACKET = "["
CALL_BYTE = ord("_")
CALL_OPEN = ord("(")
CALL_CLOSE = ord(")")
ARGUMENT_SEPARATOR = ord(",")
NO_SEPARATOR = -1
LAST_BYTE = 1  # a node's last byte is its end offset less one
# How many invocations may be put back before the whole file is left unexpanded.
MAX_REPAIRS = 32
# A macro invoked where an item goes generates items: a call is not valid there.
ITEM_POSITIONS = frozenset({Kind.SOURCE_FILE, "declaration_list"})
UNOPENED = frozenset({Kind.ATTRIBUTE_ITEM, Kind.INNER_ATTRIBUTE_ITEM, Kind.MACRO_DEFINITION})


@dataclass(frozen=True)
class MacroSite:
    """One invocation to rewrite: the byte offsets of its ``!`` and its delimiters, of a
    ``vec!``'s ``;`` (or -1), and the range the invocation covers."""

    bang: int
    opening: int
    closing: int
    separator: int
    start: int
    end: int


def _last_name(macro: Node) -> str:
    if macro.type == Kind.SCOPED_IDENTIFIER:
        name = macro.child_by_field_name(Field.NAME)
        if name is not None:
            return node_text(name)
    return node_text(macro)


def _site(name: Node, bang: Node, tree: Node, start: int) -> MacroSite | None:
    """The site of ``name ! tree`` when it is a macro to expand and is delimited as one."""
    macro = _last_name(name)
    delimiter = node_text(tree)[:1]
    expected = OPEN_BRACKET if macro == VECTOR else OPEN_PARENTHESIS
    if macro not in EXPRESSION_MACROS or delimiter != expected:
        return None
    separators = [c.start_byte for c in tree.children if c.type == SEMICOLON]
    separator = NO_SEPARATOR
    if macro == VECTOR and len(separators) == 1:
        separator = separators[0]
    closing = tree.end_byte - LAST_BYTE
    return MacroSite(bang.start_byte, tree.start_byte, closing, separator, start, tree.end_byte)


def _invocation_parts(node: Node) -> tuple[Node, Node, Node] | None:
    """The macro name, ``!`` and token tree of a ``macro_invocation``."""
    name = node.child_by_field_name(Field.MACRO)
    bangs = [c for c in node.children if c.type == BANG]
    trees = [c for c in node.children if c.type == Kind.TOKEN_TREE]
    if name is None or len(bangs) != 1 or len(trees) != 1:
        return None
    return name, bangs[0], trees[0]


def _in_token_tree(tree: Node) -> tuple[list[MacroSite], list[Node]]:
    """The macros written inside a token tree (``identifier ! tree``), which the grammar
    does not mark as invocations, and the token trees to look in next."""
    found: list[MacroSite] = []
    inner: list[Node] = []
    children = tree.children
    claimed: set[int] = set()
    for index, child in enumerate(children):
        if child.type != BANG or index == 0 or index + 1 == len(children):
            continue
        name, following = children[index - 1], children[index + 1]
        if name.type != Kind.IDENTIFIER or following.type != Kind.TOKEN_TREE:
            continue
        claimed.add(following.id)
        site = _site(name, child, following, name.start_byte)
        if site is not None:
            found.append(site)
            inner.append(following)
    inner.extend(c for c in children if c.type == Kind.TOKEN_TREE and c.id not in claimed)
    return found, inner


def _at_item_position(invocation: Node) -> bool:
    """Directly in a file or module body; the grammar also accepts ``m!(...);`` at the top
    of a file as a statement."""
    parent = invocation.parent
    if parent is not None and parent.type == Kind.EXPRESSION_STATEMENT:
        parent = parent.parent
    return parent is not None and parent.type in ITEM_POSITIONS


def _invocation_site(invocation: Node) -> tuple[MacroSite | None, list[Node]]:
    """The site of an invocation to rewrite, and its token tree to look in next."""
    parts = _invocation_parts(invocation)
    if parts is None or _at_item_position(invocation):
        return None, []
    name, bang, tree = parts
    return _site(name, bang, tree, invocation.start_byte), [tree]


def find_sites(root: Node) -> list[MacroSite]:
    """Every invocation to rewrite; arguments are looked into only where the macro around
    them is rewritten too."""
    found: list[MacroSite] = []
    stack = [root]
    while len(stack) > 0:
        node = stack.pop()
        if node.type in UNOPENED:
            continue
        if node.type == Kind.TOKEN_TREE:
            sites, inner = _in_token_tree(node)
            found.extend(sites)
            stack.extend(inner)
        elif node.type == Kind.MACRO_INVOCATION:
            site, arguments = _invocation_site(node)
            if site is not None:
                found.append(site)
                stack.extend(arguments)
        else:
            stack.extend(node.children)
    return found


def _rewritten(source: bytes, sites: list[MacroSite]) -> bytes:
    edited = bytearray(source)
    for site in sites:
        edited[site.bang] = CALL_BYTE
        edited[site.opening] = CALL_OPEN
        edited[site.closing] = CALL_CLOSE
        if site.separator != NO_SEPARATOR:
            edited[site.separator] = ARGUMENT_SEPARATOR
    return bytes(edited)


def _without(sites: list[MacroSite], failed: MacroSite) -> list[MacroSite]:
    """``sites`` without ``failed`` and those nested in it."""
    return [s for s in sites if not (failed.start <= s.start and s.end <= failed.end)]


def _holding(sites: list[MacroSite], error: int) -> MacroSite | None:
    """The innermost site an error is in."""
    holding = [s for s in sites if s.start <= error < s.end]
    if len(holding) == 0:
        return None
    return min(holding, key=lambda s: s.end - s.start)


def expand(source: bytes, parse: Callable[[bytes], Node]) -> tuple[Node, frozenset[int]]:
    """The tree of ``source`` with the standard macros as calls, and the offsets of the
    bytes that were each macro's ``!``. A file that does not parse comes back as parsed."""
    original = parse(source)
    if first_error(original) is not None:
        return original, frozenset()
    sites: list[MacroSite] | None = find_sites(original)
    for _repair in range(MAX_REPAIRS):
        if sites is None or len(sites) == 0:
            break
        root = parse(_rewritten(source, sites))
        error = first_error(root)
        if error is None:
            return root, frozenset(site.bang for site in sites)
        failed = _holding(sites, error.start_byte)
        sites = None if failed is None else _without(sites, failed)
    return original, frozenset()
