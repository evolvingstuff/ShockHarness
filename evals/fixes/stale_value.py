"""A prototype rule judged on the fix corpus: a value read from shared state before an
``await``, used after it, with that state not read again in between (the corpus's largest
kind, "a value read or captured earlier is applied after newer state replaced it").

    python evals/fixes/stale_value.py files FILE [FILE ...]
    python evals/fixes/stale_value.py pairs CLONE COMMIT [COMMIT ...]

In an async JavaScript or TypeScript function a local is set from shared state: a member
read rooted in ``this`` or in a name the function does not declare (an import, a
module-level binding), such as ``ModeContext.activeTabId``, or a getter call on one
(``ModeContext.getExecutedSearchQuery(tab)``). The function then awaits at its own level.
After the wait ends the local goes somewhere (an argument, an assigned or returned value, an
object property) other than a comparison, and no read of the same source comes between the
wait and the use. ``files`` reports each such use; ``pairs`` runs it on each fix's changed
files before and after, lists the findings whose read or use is on a line the fix changed,
and says whether the fix silenced them. It needs ShockHarness's tree-sitter parsers (the
repository's virtual environment). The results are in this directory's README.
"""

import argparse
import re
import subprocess
from pathlib import Path

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Parser

JAVASCRIPT = Parser(Language(tree_sitter_javascript.language()))
TYPESCRIPT = Parser(Language(tree_sitter_typescript.language_typescript()))
FUNCTIONS = frozenset(
    {"function_declaration", "function_expression", "arrow_function", "method_definition"}
)
BINDING_PARENTS = frozenset(
    {
        "formal_parameters",
        "required_parameter",
        "optional_parameter",
        "assignment_pattern",
        "rest_pattern",
        "array_pattern",
        "object_pattern",
        "pair_pattern",
        "arrow_function",
        "catch_clause",
        "for_in_statement",
    }
)
GLOBALS = frozenset(
    {
        "Math", "JSON", "Object", "Array", "Number", "String", "Boolean", "Promise", "console",
        "Symbol", "Date", "Error", "Reflect", "Intl", "URL", "Map", "Set", "WeakMap", "WeakSet",
        "globalThis", "RegExp", "Node", "Event", "performance", "navigator", "crypto",
        "process", "location", "history", "document", "window",
    }
)  # fmt: skip
DOM_QUERIES = re.compile(r"^(getElementById|querySelector(All)?|closest|getElementsBy\w+)$")
GETTER = re.compile(r"^(get|is|has|current|read|snapshot|capture)[A-Z_]")
CONSTANT = re.compile(r"^[A-Z][A-Z0-9_]+$")
COMPARISONS = frozenset({"===", "!==", "==", "!=", "<", ">", "<=", ">="})
CONDITIONS = frozenset({"if_statement", "while_statement", "ternary_expression"})
STATEMENTS = frozenset({"expression_statement", "lexical_declaration", "return_statement"})
WRAPPERS = frozenset({"parenthesized_expression", "as_expression", "non_null_expression"})
MEMBER_CHAINS = frozenset({"member_expression", "subscript_expression", "non_null_expression"})
CODE = (".js", ".mjs", ".ts")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+")
OLD_PATH_PREFIX = "--- a/"
DELETED = "--- /dev/null"


def text(node):
    return node.text.decode("utf8", "replace")


def own_nodes(function):
    """The function body's nodes, nested functions and classes left out."""
    body = function.child_by_field_name("body")
    stack = [] if body is None else [body]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(
            child
            for child in reversed(node.children)
            if child.type not in FUNCTIONS and child.type != "class_body"
        )


def declared_names(function):
    names = set()
    stack = [function]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        parent = node.parent
        if node.type == "shorthand_property_identifier_pattern":
            names.add(text(node))
        elif node.type == "identifier" and parent is not None:
            named = parent.child_by_field_name("name") == node
            if (parent.type == "variable_declarator" and named) or parent.type in BINDING_PARENTS:
                names.add(text(node))
    return names


def is_shared(node, local_names):
    while node.type in MEMBER_CHAINS:
        node = node.child_by_field_name("object") or node.children[0]
    if node.type == "this":
        return True
    name = text(node)
    return (
        node.type == "identifier"
        and name not in local_names
        and name not in GLOBALS
        and not CONSTANT.match(name)
    )


def source_of(value, local_names):
    """The shared-state path a value reads (a member read or a getter call), or None."""
    while value.type in WRAPPERS:
        value = value.named_children[0]
    member = value
    if value.type == "call_expression":
        member = value.child_by_field_name("function")
        if member is None or member.type != "member_expression":
            return None
    if member.type != "member_expression":
        return None
    prop = member.child_by_field_name("property")
    if prop is None or CONSTANT.match(text(prop)):
        return None
    if member is not value and (DOM_QUERIES.match(text(prop)) or not GETTER.match(text(prop))):
        return None
    return text(member) if is_shared(member, local_names) else None


def contains_await(node):
    return node.type == "await_expression" or any(
        contains_await(child) for child in node.children if child.type not in FUNCTIONS
    )


def captures(nodes, local_names):
    """(name, source, node) for each local set from shared state."""
    for node in nodes:
        if node.type == "variable_declarator":
            name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
        elif node.type == "assignment_expression":
            name, value = node.child_by_field_name("left"), node.child_by_field_name("right")
        else:
            continue
        if name is None or value is None or name.type != "identifier" or contains_await(value):
            continue
        if node.type == "assignment_expression" and text(name) not in local_names:
            continue
        source = source_of(value, local_names)
        if source is not None:
            yield text(name), source, node


def compared(use):
    node = use
    while node.parent is not None and node.parent.type not in STATEMENTS | FUNCTIONS:
        parent = node.parent
        operator = parent.child_by_field_name("operator")
        if parent.type == "binary_expression" and operator is not None:
            if text(operator) in COMPARISONS:
                return True
        if parent.type == "unary_expression":
            return True
        if parent.type in CONDITIONS and parent.child_by_field_name("condition") == node:
            return True
        node = parent
    return False


def goes_somewhere(use):
    parent = use.parent
    if parent is None:
        return False
    if parent.type in {"arguments", "return_statement", "shorthand_property_identifier"}:
        return True
    if parent.type == "assignment_expression":
        return parent.child_by_field_name("right") == use
    return parent.type == "pair" and parent.child_by_field_name("value") == use


def rebinds(use):
    parent = use.parent
    if parent is None:
        return False
    field = {"variable_declarator": "name", "assignment_expression": "left"}.get(parent.type)
    return field is not None and parent.child_by_field_name(field) == use


def stale_use(name, source, capture, nodes, waits):
    """The first use of the local that goes somewhere after a wait, with its wait."""
    later = [wait for wait in waits if wait.start_byte > capture.end_byte]
    if not later:
        return None
    rereads = [
        node.start_byte
        for node in nodes
        if node.type in {"member_expression", "call_expression"}
        and node.start_byte > later[0].start_byte
        and text(node).startswith(source)
    ]
    for use in nodes:
        if use.type != "identifier" or text(use) != name or use.start_byte <= later[0].start_byte:
            continue
        if rebinds(use):
            return None
        waited = [wait for wait in later if wait.end_byte <= use.start_byte]
        if not waited or compared(use) or not goes_somewhere(use):
            continue
        if any(waited[0].start_byte < read < use.start_byte for read in rereads):
            return None
        return use, waited[0]
    return None


def analyze(path, content):
    parser = TYPESCRIPT if path.endswith(".ts") else JAVASCRIPT
    findings = []
    stack = [parser.parse(content).root_node]
    while stack:
        function = stack.pop()
        stack.extend(function.children)
        if function.type not in FUNCTIONS or not any(c.type == "async" for c in function.children):
            continue
        nodes = list(own_nodes(function))
        waits = sorted(
            (node for node in nodes if node.type == "await_expression"), key=lambda n: n.start_byte
        )
        for name, source, capture in captures(nodes, declared_names(function)):
            found = stale_use(name, source, capture, nodes, waits)
            if found is not None:
                use, wait = found
                findings.append(
                    {
                        "path": path,
                        "name": name,
                        "source": source,
                        "read": capture.start_point[0] + 1,
                        "wait": wait.start_point[0] + 1,
                        "use": use.start_point[0] + 1,
                    }
                )
    return findings


def describe(finding):
    return (
        f"{finding['path']}:{finding['use']}: '{finding['name']}' was read from"
        f" {finding['source']} at line {finding['read']}, before the await at line"
        f" {finding['wait']}, and goes on here without reading it again"
    )


def git(clone, *args):
    command = ["git", "-C", str(clone), *args]
    done = subprocess.run(command, check=True, capture_output=True, text=True, errors="replace")
    return done.stdout


def changed_lines(clone, commit):
    """The lines of F^ that F changed or deleted, by path."""
    lines, path = {}, None
    for line in git(clone, "diff", "-U0", "--no-renames", f"{commit}^", commit, "--").splitlines():
        if line.startswith("--- "):
            path = None if line == DELETED else line[len(OLD_PATH_PREFIX) :]
            continue
        hunk = HUNK.match(line)
        if path is None or hunk is None:
            continue
        start = int(hunk.group(1))
        count = 1 if hunk.group(2) is None else int(hunk.group(2))
        lines.setdefault(path, set()).update(range(start, start + max(count, 1)))
    return lines


def analyze_at(clone, revision, path):
    shown = subprocess.run(
        ["git", "-C", str(clone), "show", f"{revision}:{path}"], capture_output=True
    )
    return [] if shown.returncode != 0 else analyze(path, shown.stdout)


def pairs(clone, commits):
    for commit in commits:
        names = git(clone, "diff", "--name-only", "--no-renames", f"{commit}^", commit).split()
        paths = [name for name in names if name.endswith(CODE) and "test" not in name]
        lines = changed_lines(clone, commit)
        before = [found for path in paths for found in analyze_at(clone, f"{commit}^", path)]
        after = {
            (found["path"], found["name"], found["source"])
            for path in paths
            for found in analyze_at(clone, commit, path)
        }
        on_fix = [
            found
            for found in before
            if {found["read"], found["use"]} & lines.get(found["path"], set())
        ]
        print(f"{commit[:10]}: {len(before)} before, {len(on_fix)} on the fix lines", flush=True)
        for found in on_fix:
            kept = (found["path"], found["name"], found["source"]) in after
            print(f"  [{'still after' if kept else 'gone after'}] {describe(found)}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    files = commands.add_parser("files", help="report the findings in files")
    files.add_argument("file", nargs="+", type=Path)
    pairing = commands.add_parser("pairs", help="each fix's changed files, before and after")
    pairing.add_argument("clone", type=Path)
    pairing.add_argument("commit", nargs="+")
    args = parser.parse_args()
    if args.command == "files":
        for path in args.file:
            for found in analyze(str(path), path.read_bytes()):
                print(describe(found))
    else:
        pairs(args.clone.resolve(), args.commit)


main()
