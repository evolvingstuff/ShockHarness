"""DEAD001 and DEAD002: functions nothing in production reaches, reported by cluster.

Reachability from roots over the call graph and the references it does not record:

* Roots: module and class bodies, functions something registers without a call (a
  decorator, ``__all__``, a dunder, a JavaScript ``constructor``, an entry point in
  ``rules.dead_code.entry_points``), and every method of a class derived from a class
  the project does not define (a framework calls those: ``HTMLParser.handle_*``,
  ``NodeVisitor.visit_*``, ``HTMLElement.connectedCallback``).
* Edges: every call-graph edge to a unit (resolved or probable, calls and arguments); an
  unresolved call reaches every function or method of its final name; a member reference
  (``obj.name``) reaches every function or method of that name; a bare reference reaches
  the file's functions of that name and the function an import of it names; a function
  or lambda reaches the units nested in it.
* Overrides: a method is alive while any method it overrides, or any that overrides it,
  is alive (dispatch decides which runs).

Tests (the ``test`` and ``config`` roles) are roots of their own: a function only they
reach is reported by DEAD002, the rest by DEAD001. One finding per head, a dead function
no other dead function reaches, listing what is reachable only through it.
"""

import fnmatch
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from shockharness.complexity.callgraph import (
    TARGET_EXTERNAL,
    TARGET_UNIT,
    TARGET_UNRESOLVED,
    CallGraph,
)
from shockharness.complexity.metrics import UnitMetrics
from shockharness.findings import CONFIDENCE_APPROXIMATE, STATUS_VIOLATION, Finding
from shockharness.godot_project import GodotProject, SceneNode
from shockharness.ir.csharp_usage import OVERRIDE
from shockharness.ir.model import (
    UNIT_CLASS,
    UNIT_MODULE,
    ImportFact,
    ReceiverClass,
    UsageFacts,
)
from shockharness.rules.defaults import script_functions
from shockharness.rules.registry import CSHARP, DEAD001, DEAD002, RuleSpec
from shockharness.source import SourceText

SETTING_ENTRY_POINTS = "entry_points"
SETTING_SEVERITY = "severity"
SETTING_DEAD002_SEVERITY = "dead002_severity"
CONTAINERS = frozenset({UNIT_MODULE, UNIT_CLASS})
# Bases that carry no framework callbacks: a class derived only from these is the
# project's own, and its methods are judged like any other.
NEUTRAL_BASES = frozenset(
    {
        "object",
        "ABC",
        "Protocol",
        "Generic",
        "NamedTuple",
        "TypedDict",
        "Enum",
        "IntEnum",
        "StrEnum",
        "Flag",
        "IntFlag",
        "BaseException",
        "Exception",
        "Error",
        "ValueError",
        "TypeError",
        "RuntimeError",
        "KeyError",
        "LookupError",
        "OSError",
        "Object",
    }
)
DUNDER = re.compile(r"^__\w+__$")
JS_CONSTRUCTOR = "constructor"
PROJECT_MEMBER = "::"
DUPLICATE_SUFFIX = re.compile(r"#\d+$")
LISTED = 6  # members named in a message; the rest are counted


@dataclass(frozen=True)
class DeadFile:
    path: str
    tested: bool  # a test or config file: its units are the tests' roots
    applied: frozenset[str]  # which of DEAD001/DEAD002 apply to the file
    source: SourceText
    units: tuple[UnitMetrics, ...]
    usage: UsageFacts
    imports: tuple[ImportFact, ...]
    classes: tuple[ReceiverClass, ...]
    language: str


# -- Godot (G3) -----------------------------------------------------------------------------

CSHARP_SUFFIX = ".cs"
# What registers a C# class without a code reference: the editor instantiates it.
EDITOR_CLASSES = frozenset({"[GlobalClass]", "[Tool]"})


@dataclass(frozen=True)
class GodotUse:
    """What a Godot project's scene and project files say calls or loads C# code: the
    classes of the scripts scenes attach and autoloads load (a script is named like its
    class), the (class, method) pairs editor connections call, and the method names
    connections to an unknown script and animation tracks call. ``complete`` is false
    when a scene or project file could not be read: then no C# is judged."""

    classes: frozenset[str]
    connected: frozenset[tuple[str, str]]
    named: frozenset[str]
    complete: bool


NO_GODOT = GodotUse(frozenset(), frozenset(), frozenset(), complete=True)


def _stem(path: str) -> str:
    _directory, _slash, name = path.rpartition("/")
    return name.removesuffix(CSHARP_SUFFIX)


def godot_use(projects: Sequence[GodotProject]) -> GodotUse:
    classes: set[str] = set()
    connected: set[tuple[str, str]] = set()
    named: set[str] = set()
    for project in projects:
        roots = {scene.path: _root_script(scene.nodes) for scene in project.scenes}
        scripts = [s for scene in project.scenes for s in scene.scripts]
        scripts.extend(path for _name, path in project.autoloads)
        classes.update(_stem(s) for s in scripts if s.endswith(CSHARP_SUFFIX))
        for scene in project.scenes:
            named.update(scene.track_methods)
            nodes = {node.path: node for node in scene.nodes}
            for connection in scene.connections:
                script = _node_script(nodes, connection.target, roots)
                if script is None or not script.endswith(CSHARP_SUFFIX):
                    named.add(connection.method)
                else:
                    connected.add((_stem(script), connection.method))
    complete = all(len(project.problems) == 0 for project in projects)
    return GodotUse(frozenset(classes), frozenset(connected), frozenset(named), complete)


def _root_script(nodes: Sequence[SceneNode]) -> str | None:
    for node in nodes:
        if node.path == ".":
            return node.script
    return None


def _node_script(
    nodes: Mapping[str, SceneNode], target: str, roots: Mapping[str, str | None]
) -> str | None:
    """The script on the node a connection calls: its own, or the root script of the
    scene it instances."""
    if target not in nodes:
        return None
    node = nodes[target]
    if node.script is not None:
        return node.script
    if node.instance is not None and node.instance in roots:
        return roots[node.instance]
    return None


def final_name(dotted: str) -> str:
    _head, _dot, last = dotted.rpartition(".")
    return last


def short_name(unit: UnitMetrics) -> str:
    return final_name(unit.name)


def _add_node(table: dict[str, list[tuple[str, str]]], key: str, value: tuple[str, str]) -> None:
    if key not in table:
        table[key] = []
    table[key].append(value)


def _add(table: dict[str, list[str]], key: str, value: str) -> None:
    if key not in table:
        table[key] = []
    table[key].append(value)


class Project:
    """The units, their names and the files they are in. ``by_name`` holds every unit of
    a final name; ``in_file`` the same per "path::name"."""

    def __init__(self, files: Sequence[DeadFile]) -> None:
        self.files = {f.path: f for f in files}
        self.units: dict[str, UnitMetrics] = {}
        self.path_of: dict[str, str] = {}
        self.at: dict[tuple[str, int, int], str] = {}
        self.by_name: dict[str, list[str]] = {}
        self.in_file: dict[str, list[str]] = {}
        for f in files:
            for unit in f.units:
                self.units[unit.key] = unit
                self.path_of[unit.key] = f.path
                self.at[(f.path, unit.fact.span.line, unit.fact.span.column)] = unit.key
                if unit.kind not in CONTAINERS:
                    _add(self.by_name, short_name(unit), unit.key)
                    _add(self.in_file, f"{f.path}::{short_name(unit)}", unit.key)


# -- edges ----------------------------------------------------------------------------------


def _module_targets(graph: CallGraph) -> dict[tuple[str, int, int], list[str]]:
    """The files each import statement resolves to, by (path, line, column)."""
    targets: dict[tuple[str, int, int], list[str]] = {}
    for edge in graph.module_edges:
        if edge.target is not None:
            key = (edge.source, edge.span.line, edge.span.column)
            if key not in targets:
                targets[key] = []
            targets[key].append(edge.target)
    return targets


def _imported_targets(project: Project, graph: CallGraph) -> dict[str, list[tuple[str, str]]]:
    """For each "path::local" a bare name may be, the (file, name) its import names."""
    targets = _module_targets(graph)
    found: dict[str, list[tuple[str, str]]] = {}
    for f in project.files.values():
        for fact in f.imports:
            key = (f.path, fact.span.line, fact.span.column)
            if key in targets:
                _bind_names(found, f.path, fact, targets[key])
    return found


def _bind_names(
    found: dict[str, list[tuple[str, str]]], path: str, fact: ImportFact, targets: list[str]
) -> None:
    """Each name the import binds, to the (file, name) it imports; whole-module imports
    bind no function."""
    for imported, local in fact.names:
        if imported == "":
            continue
        local_key = f"{path}::{local}"
        if local_key not in found:
            found[local_key] = []
        found[local_key].extend((target, imported) for target in targets)


class _Edges:
    def __init__(self, project: Project) -> None:
        self.project = project
        self.out: dict[str, set[str]] = {key: set() for key in project.units}

    def add(self, source: str, targets: Iterable[str]) -> None:
        self.out[source].update(t for t in targets if t != source)

    def _add_named(self, source: str, name: str) -> None:
        """Every function or method of this final name; a name no unit has adds nothing."""
        if name in self.project.by_name:
            self.add(source, self.project.by_name[name])

    def calls(self, graph: CallGraph) -> None:
        for edge in graph.edges:
            if edge.source not in self.out:
                continue
            if edge.target.kind == TARGET_UNIT:
                self.add(edge.source, [edge.target.identifier])
            elif edge.target.kind == TARGET_UNRESOLVED:
                self._add_named(edge.source, final_name(edge.target.identifier))
            elif edge.target.kind == TARGET_EXTERNAL and PROJECT_MEMBER in edge.target.identifier:
                # "path::name.member": a project module's value the graph did not resolve
                # to a unit (an exported instance, a name another module re-exports).
                _module, _separator, member = edge.target.identifier.partition(PROJECT_MEMBER)
                self._add_named(edge.source, final_name(member))

    def references(self, imported: Mapping[str, list[tuple[str, str]]]) -> None:
        project = self.project
        for f in project.files.values():
            for reference in f.usage.references:
                at = (f.path, reference.line, reference.column)
                if at not in project.at:
                    continue
                source = project.at[at]
                if reference.member:
                    self._add_named(source, reference.name)
                    continue
                local = f"{f.path}::{reference.name}"
                if local in project.in_file:
                    self.add(source, project.in_file[local])
                if local in imported:
                    self._add_imported(source, imported[local])

    def _add_imported(self, source: str, pairs: Sequence[tuple[str, str]]) -> None:
        """The functions an imported name is: in the target file, or, for a package that
        re-exports it, every function of that name."""
        for target, name in pairs:
            here = f"{target}::{name}"
            if here in self.project.in_file:
                self.add(source, self.project.in_file[here])
            else:
                self._add_named(source, name)

    def nesting(self, declared: frozenset[str]) -> None:
        """A function reaches what is nested in it. A module or class body reaches its
        anonymous functions and classes, not the functions it declares."""
        for f in self.project.files.values():
            open_units: list[UnitMetrics] = []
            for unit in sorted(f.units, key=lambda u: (u.fact.span, -u.fact.span.end_line)):
                while len(open_units) > 0 and not _contains(open_units[len(open_units) - 1], unit):
                    open_units.pop()
                if len(open_units) > 0:
                    parent = open_units[len(open_units) - 1]
                    if parent.kind not in CONTAINERS or unit.key not in declared:
                        self.add(parent.key, [unit.key])
                open_units.append(unit)


def _contains(outer: UnitMetrics, inner: UnitMetrics) -> bool:
    a, b = outer.fact.span, inner.fact.span
    return (a.line, a.column) <= (b.line, b.column) and (b.end_line, b.end_column) <= (
        a.end_line,
        a.end_column,
    )


# -- classes --------------------------------------------------------------------------------


class _Classes:
    """Inheritance among the project's module-level classes: method families, and the
    classes derived from a class the project does not define."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.parent: dict[tuple[str, str], tuple[str, str]] = {}
        self.defined: dict[str, list[tuple[str, str]]] = {}
        self.external: dict[tuple[str, str], str] = {}
        self.bases: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for f in project.files.values():
            for cls in f.classes:
                node = (f.path, cls.name)
                self.parent[node] = node
                self.bases[node] = []
                if cls.name not in self.defined:
                    self.defined[cls.name] = []
                self.defined[cls.name].append(node)
        for f in project.files.values():
            for cls in f.classes:
                self._link(f.path, cls)
        self._merge_partials()

    def _merge_partials(self) -> None:
        """C#'s ``partial`` declarations of a class are one class: one family, and derived
        from an engine class when any declaration says so (only one has to name the base)."""
        declarations: dict[str, list[tuple[str, str]]] = {}
        for f in self.project.files.values():
            if f.language == CSHARP:
                for cls in f.classes:
                    _add_node(declarations, cls.name, (f.path, cls.name))
        for nodes in declarations.values():
            external = [self.external[n] for n in nodes if n in self.external]
            for node in nodes:
                self.parent[self._find(node)] = self._find(nodes[0])
                if len(external) > 0 and node not in self.external:
                    self.external[node] = external[0]

    def _find(self, node: tuple[str, str]) -> tuple[str, str]:
        while self.parent[node] != node:
            self.parent[node] = self.parent[self.parent[node]]
            node = self.parent[node]
        return node

    def _link(self, path: str, cls: ReceiverClass) -> None:
        for base in cls.bases:
            final = final_name(base)
            if final == "" or final in NEUTRAL_BASES:
                continue
            if final not in self.defined:
                self.external[(path, cls.name)] = base
                continue
            for other in self.defined[final]:
                self.parent[self._find(other)] = self._find((path, cls.name))
                self.bases[(path, cls.name)].append(other)

    def families(self) -> dict[str, list[str]]:
        """Each method's family: the methods of its name in related classes."""
        groups: dict[tuple[tuple[str, str], str], list[str]] = {}
        for unit in self.project.units.values():
            owner = unit.fact.class_name
            if owner is None or (self.project.path_of[unit.key], owner) not in self.parent:
                continue
            group = (self._find((self.project.path_of[unit.key], owner)), short_name(unit))
            if group not in groups:
                groups[group] = []
            groups[group].append(unit.key)
        return {key: members for members in groups.values() for key in members}

    def framework_method(self, unit: UnitMetrics) -> bool:
        """A method a framework may call: its class derives from a class the project does
        not define, or is nested in a function, where its bases are not known."""
        if unit.fact.class_name is None:
            return False
        node = (self.project.path_of[unit.key], unit.fact.class_name)
        return node not in self.parent or self._derives_externally(node, set())

    def framework_class(self, path: str, name: str) -> bool:
        """The class at ``path`` derives from a class the project does not define."""
        node = (path, name)
        return node in self.parent and self._derives_externally(node, set())

    def _derives_externally(self, node: tuple[str, str], seen: set[tuple[str, str]]) -> bool:
        """The class or a project ancestor has a base the project does not define."""
        if node in self.external:
            return True
        seen.add(node)
        return any(self._derives_externally(a, seen) for a in self.bases[node] if a not in seen)


# -- reachability ---------------------------------------------------------------------------


def _reach(out: Mapping[str, set[str]], starts: Iterable[str], seen: set[str]) -> set[str]:
    stack = [s for s in starts if s not in seen]
    seen.update(stack)
    while len(stack) > 0:
        for target in out[stack.pop()]:
            if target not in seen:
                seen.add(target)
                stack.append(target)
    return seen


def _alive(
    out: Mapping[str, set[str]], roots: Iterable[str], families: Mapping[str, list[str]]
) -> set[str]:
    """What the roots reach, with every method of a live method's family alive too."""
    live = _reach(out, roots, set())
    while True:
        extra = {m for key in live if key in families for m in families[key] if m not in live}
        if len(extra) == 0:
            return live
        live = _reach(out, extra, live)


def _matches(key: str, patterns: Sequence[str]) -> bool:
    plain = DUPLICATE_SUFFIX.sub("", key)
    return any(fnmatch.fnmatchcase(plain, p) for p in patterns)


def _handed(project: Project) -> frozenset[str]:
    """The classes whose instances some file hands to a library (``sys.stdout = s``)."""
    return frozenset(name for f in project.files.values() for name in f.usage.handed)


def _handed_method(unit: UnitMetrics, handed: frozenset[str]) -> bool:
    return unit.fact.class_name is not None and final_name(unit.fact.class_name) in handed


def _csharp(project: Project, key: str) -> bool:
    return project.files[project.path_of[key]].language == CSHARP


def _registered(
    project: Project,
    classes: _Classes,
    declared: Mapping[str, str],
    patterns: Sequence[str],
    godot: GodotUse,
) -> set[str]:
    handed = _handed(project)
    found: set[str] = set()
    for key, reason in declared.items():
        unit = project.units[key]
        name = short_name(unit)
        if _csharp(project, key):
            if _csharp_registered(project, key, reason, godot) or _matches(key, patterns):
                found.add(key)
            continue
        if (
            reason != ""
            or DUNDER.match(name) is not None
            or name == JS_CONSTRUCTOR
            or classes.framework_method(unit)
            or _handed_method(unit, handed)
            or _matches(key, patterns)
        ):
            found.add(key)
    return found


def _csharp_registered(project: Project, key: str, reason: str, godot: GodotUse) -> bool:
    """A C# method something registers, or one a scene connection or an animation track
    names. An ``override`` is not one: its class reaches it (see ``_script_edges``)."""
    unit = project.units[key]
    if unit.kind == UNIT_CLASS:
        return reason in EDITOR_CLASSES
    if reason not in ("", OVERRIDE):
        return True
    name = short_name(unit)
    owner = unit.fact.class_name
    if owner is not None and (final_name(owner), name) in godot.connected:
        return True
    return name in godot.named


def _scripts_in_use(project: Project, classes: _Classes, godot: GodotUse) -> set[str]:
    """The C# class units that are not roots: Godot scripts (classes derived from an
    engine class) that no scene attaches, no autoload loads and no file names."""
    mentioned = {t for f in project.files.values() for t in f.usage.types}
    unused: set[str] = set()
    for key, unit in project.units.items():
        if unit.kind != UNIT_CLASS or not _csharp(project, key):
            continue
        name = final_name(unit.name)
        if not classes.framework_class(project.path_of[key], unit.name):
            continue
        if name in godot.classes or name in mentioned:
            continue
        unused.add(key)
    return unused


def _script_edges(edges: _Edges, project: Project, classes: _Classes) -> None:
    """A C# class reaches its ``override`` methods when it derives from an engine class:
    the engine calls them while an instance of the class exists."""
    class_units: dict[str, list[str]] = {}
    for key, unit in project.units.items():
        if unit.kind == UNIT_CLASS and _csharp(project, key):
            _add(class_units, unit.name, key)
    for unit in _overrides(project):
        owner = unit.fact.class_name
        if owner is not None and owner in class_units and classes.framework_method(unit):
            for holder in class_units[owner]:
                edges.add(holder, [unit.key])


def _overrides(project: Project) -> list[UnitMetrics]:
    """The C# methods declared ``override``."""
    found: list[UnitMetrics] = []
    for f in project.files.values():
        if f.language != CSHARP:
            continue
        for function in f.usage.declared:
            at = (f.path, function.line, function.column)
            if function.registered == OVERRIDE and at in project.at:
                found.append(project.units[project.at[at]])
    return found


def _script_patterns(project: Project, scripts: Sequence[str]) -> list[str]:
    """``[project.scripts]`` targets ("module:function") as unit patterns."""
    return [
        f"{path}::{function}"
        for path in project.files
        for function in sorted(script_functions(scripts, path))
    ]


def _declared(project: Project) -> dict[str, str]:
    """Each judged function's unit key and what registers it ("" for nothing)."""
    found: dict[str, str] = {}
    for f in project.files.values():
        for function in f.usage.declared:
            at = (f.path, function.line, function.column)
            if at in project.at:
                found[project.at[at]] = function.registered
    return found


# -- clusters and findings ------------------------------------------------------------------


@dataclass(frozen=True)
class _Cluster:
    head: str
    members: tuple[str, ...]  # reachable only through the head, head excluded
    tested: bool  # the tests reach the head
    tested_members: tuple[str, ...]


def _heads(inner: Mapping[str, set[str]], dead: set[str]) -> list[str]:
    """Dead functions no other dead function reaches; then, for dead cycles that have
    none, the first function of each such cycle."""
    reached = {t for key in dead for t in inner[key]}
    heads = sorted(dead - reached)
    covered = _reach(inner, heads, set())
    for key in sorted(dead):
        if key not in covered:
            heads.append(key)
            _reach(inner, [key], covered)
    return heads


def _within(out: Mapping[str, set[str]], keep: set[str]) -> dict[str, set[str]]:
    return {key: {t for t in targets if t in keep} for key, targets in out.items()}


def _clusters(
    out: Mapping[str, set[str]],
    dead: set[str],
    reach: tuple[set[str], set[str]],
    families: Mapping[str, list[str]],
) -> list[_Cluster]:
    """``reach``: what the tests reach, and what a test calls or names itself. A dead
    method and its dead overrides are one cluster."""
    tested, called = reach
    inner = _within(out, dead)
    for key in dead:
        if key in families:
            inner[key].update(m for m in families[key] if m in dead and m != key)
    clusters: list[_Cluster] = []
    for head in _heads(inner, dead):
        members = sorted(_reach(inner, [head], set()) - {head})
        clusters.append(
            _Cluster(
                head,
                tuple(members),
                head in tested,
                tuple(m for m in members if m in called),
            )
        )
    return clusters


def _label(project: Project, key: str, head_path: str) -> str:
    unit = project.units[key]
    path = project.path_of[key]
    if path == head_path:
        return unit.name
    return f"{unit.name} ({path})"


def _listing(project: Project, keys: Sequence[str], head_path: str) -> str:
    """The head's file first, then the others by path."""
    ordered = sorted(keys, key=lambda k: (project.path_of[k] != head_path, k))
    shown = ", ".join(_label(project, k, head_path) for k in ordered[:LISTED])
    rest = len(keys) - LISTED
    if rest > 0:
        return f"{shown} and {rest} more"
    return shown


def _message(project: Project, cluster: _Cluster) -> str:
    head = project.units[cluster.head]
    path = project.path_of[cluster.head]
    if head.kind == UNIT_CLASS:
        message = (
            f"{head.name} derives from a class outside the project (an engine or library "
            "type), but no scene attaches its script, no autoload loads it and no code names it"
        )
        if cluster.tested:
            message += " outside the tests"
    elif cluster.tested:
        opening = f"{head.name} is called only by tests: no production code calls or names it"
        message = f"{opening}, and nothing registers it (decorator, __all__, entry point)"
    else:
        opening = f"{head.name}: no production code calls or names it"
        message = f"{opening}, and nothing registers it (decorator, __all__, entry point)"
    if len(cluster.members) > 0:
        lines = sum(project.units[k].fact.logical_lines for k in (cluster.head, *cluster.members))
        message += (
            f"; {len(cluster.members)} more functions are reachable only through it: "
            f"{_listing(project, cluster.members, path)} ({lines} lines in all)"
        )
    if len(cluster.tested_members) > 0:
        message += (
            "; tests still call "
            f"{_listing(project, cluster.tested_members, path)}, so they pass while "
            "production never runs it"
        )
    return message


def _finding(
    rule: RuleSpec, severity: str, unit: UnitMetrics, path: str, message: str, source: SourceText
) -> Finding:
    span = unit.fact.span
    return Finding(
        rule_id=rule.rule_id,
        rule_version=rule.version,
        severity=severity,
        path=path,
        span=span,
        message=message,
        evidence=source.excerpt(span.line),
        confidence=CONFIDENCE_APPROXIMATE,
        status=STATUS_VIOLATION,
        remediation=rule.remediation,
        safe_autofix=False,
        scope=unit.name,
        suppression=None,
        fingerprint=None,
        baseline=None,
        occurrence=None,
    )


def _graph(project: Project, graph: CallGraph, declared: Mapping[str, str]) -> _Edges:
    edges = _Edges(project)
    edges.calls(graph)
    edges.references(_imported_targets(project, graph))
    edges.nesting(frozenset(declared))
    return edges


def _judge(
    project: Project, graph: CallGraph, patterns: Sequence[str], godot: GodotUse
) -> list[_Cluster]:
    """The dead clusters: what production roots do not reach, by head."""
    declared = _declared(project)
    classes = _Classes(project)
    edges = _graph(project, graph, declared)
    _script_edges(edges, project, classes)
    out = edges.out
    registered = _registered(project, classes, declared, patterns, godot)
    unused_scripts = _scripts_in_use(project, classes, godot)
    tests = [k for k in project.units if project.files[project.path_of[k]].tested]
    production = set(project.units) - set(tests)
    roots = [
        k
        for k in production
        if (project.units[k].kind in CONTAINERS and k not in unused_scripts) or k in registered
    ]
    families = classes.families()
    live = _alive(out, roots, families)
    tested = _alive(out, tests, families)
    called = {target for key in tests for target in out[key]}
    dead = {k for k in declared if k not in live and k in production}
    if not godot.complete:
        dead = {k for k in dead if not _csharp(project, k)}
    return _clusters(out, dead, (tested, called), families)


def reachability(
    files: Sequence[DeadFile], graph: CallGraph
) -> tuple[Project, Mapping[str, set[str]]]:
    """The project's units and what each one reaches in one step: call-graph edges,
    same-name fallbacks, value references and nesting (VERIFY005 follows them too)."""
    project = Project(files)
    return project, _graph(project, graph, _declared(project)).out


def reach_from(out: Mapping[str, set[str]], start: str) -> set[str]:
    return _reach(out, [start], set())


def reached_by(out: Mapping[str, set[str]]) -> dict[str, set[str]]:
    """The same edges the other way round: what reaches each unit in one step."""
    back: dict[str, set[str]] = {key: set() for key in out}
    for key, targets in out.items():
        for target in targets:
            back[target].add(key)
    return back


def run_dead_code(
    files: Sequence[DeadFile],
    graph: CallGraph,
    settings: Mapping[str, Any],
    libraries: Sequence[str],
    scripts: Sequence[str],
    godot: GodotUse,
) -> dict[str, list[Finding]]:
    """``libraries``: the files installed as libraries (the property-contracts runtime),
    whose functions are there to be called, not judged. ``scripts``: the project's
    ``[project.scripts]`` targets, "module:function"."""
    project = Project(files)
    entry_points = [str(p) for p in settings[SETTING_ENTRY_POINTS]]
    patterns = [
        *entry_points,
        *(f"{p}::*" for p in libraries),
        *_script_patterns(project, scripts),
    ]
    found: dict[str, list[Finding]] = {}
    for cluster in _judge(project, graph, patterns, godot):
        rule, severity_key = DEAD001, SETTING_SEVERITY
        if cluster.tested:
            rule, severity_key = DEAD002, SETTING_DEAD002_SEVERITY
        path = project.path_of[cluster.head]
        f = project.files[path]
        if rule.rule_id not in f.applied:
            continue
        unit = project.units[cluster.head]
        message = _message(project, cluster)
        severity = str(settings[severity_key])
        _add_finding(found, _finding(rule, severity, unit, path, message, f.source))
    return found


def _add_finding(found: dict[str, list[Finding]], finding: Finding) -> None:
    if finding.path not in found:
        found[finding.path] = []
    found[finding.path].append(finding)
