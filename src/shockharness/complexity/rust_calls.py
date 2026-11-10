"""The Rust module tree and call resolution (milestone R3).

The tree comes from the ``mod`` declarations, not from the layout: a file no ``mod`` names
is a crate root (``lib.rs``, ``main.rs``, a binary, a test), and ``mod y;`` in a file is the
file beside it, by Rust's rules (``y.rs`` or ``y/mod.rs``, under ``x/`` for a file ``x.rs``)
or its ``#[path]``. A ``use`` and a path call walk that tree: ``crate``, ``self``, ``super``,
a child module, a name another ``use`` binds, a re-export, a glob, or another crate of the
workspace by its ``Cargo.toml`` name. Anything else (``std``, a dependency) is external.

A file depends on the files its ``use`` declarations and path calls reach. A ``mod``
declaration is not a dependency (each child would be in a cycle with any parent it uses),
and neither is anything in test code.

Calls: ``f()``, ``a::b::f()``, ``self.m()``, ``Self::m()``, ``Type::m()``, and ``x.m()`` for
a parameter or local of a stated type. A type's methods are found through its ``impl`` blocks
in any file, and the methods a trait it implements provides. Everything else stays unresolved.
"""

import posixpath
from collections.abc import Sequence
from dataclasses import dataclass

from shockharness.complexity.csharp_calls import (
    UNRESOLVED,
    CSharpResolution,
    enclosing_named,
    found_units,
)
from shockharness.complexity.metrics import UnitMetrics
from shockharness.ir.model import (
    CALL_ARGUMENT,
    CALL_ATTRIBUTE,
    CALL_NAME,
    MODULE_SCOPE,
    CallSite,
    RustModule,
    RustStructure,
    RustUse,
    Span,
)

SELF = "self"
SELF_TYPE = "Self"
SUPER = "super"
CRATE = "crate"
GLOB = "*"
DOT = "."
RS_SUFFIX = ".rs"
DIRECTORY_MODULES = frozenset({"mod", "lib", "main"})
MODULE_FILE = "mod.rs"
WALK_LIMIT = 8
TYPE_AND_METHOD = 2
NOT_FOUND = CSharpResolution(None, None, UNRESOLVED, "not a function of the project")

_Key = tuple[str, str]  # (file, dotted inline modules)


@dataclass(frozen=True)
class RustSource:
    path: str
    units: tuple[UnitMetrics, ...]
    structure: RustStructure
    typed: tuple[tuple[str, str, str], ...]  # (unit name, name, type)
    library: str  # the crate name when this file is a library's root, else ""


@dataclass
class _Module:
    key: _Key
    parent: _Key | None
    children: dict[str, _Key]
    uses: dict[str, RustUse]
    globs: list[RustUse]
    items: set[str]
    functions: dict[str, str]  # name -> unit key


def _new_module(key: _Key) -> _Module:
    return _Module(key, None, {}, {}, [], set(), {})


@dataclass(frozen=True)
class _Method:
    key: str
    module: _Key
    name: str


def _join(prefix: str, name: str) -> str:
    if prefix == "":
        return name
    return f"{prefix}{DOT}{name}"


def module_candidates(path: str, module: RustModule) -> list[str]:
    """The files ``mod name;`` in ``path`` can be."""
    directory = posixpath.dirname(path)
    if module.path is not None:
        return [posixpath.normpath(posixpath.join(directory, module.path))]
    stem = posixpath.basename(path).removesuffix(RS_SUFFIX)
    under = [directory]
    if stem not in DIRECTORY_MODULES:
        under = [posixpath.join(directory, stem), directory]  # a crate root is in directory
    inline = module.parent.split(DOT) if module.parent != "" else []
    found: list[str] = []
    for base in under:
        where = posixpath.join(base, *inline, module.name)
        found.extend((where + RS_SUFFIX, posixpath.join(where, MODULE_FILE)))
    return found


class RustIndex:
    def __init__(self, sources: Sequence[RustSource]) -> None:
        self.sources = {s.path: s for s in sources}
        self.modules: dict[_Key, _Module] = {}
        self.libraries: dict[str, _Key] = {}
        self.units: dict[str, str] = {}
        self.methods: dict[str, list[_Method]] = {}
        self.traits: dict[str, set[str]] = {}
        self.classes: set[tuple[str, str]] = set()
        self.typed: dict[tuple[str, str], str] = {}
        self._declare(sources)
        self._link(sources)
        for source in sources:
            self._add_units(source)

    def _declare(self, sources: Sequence[RustSource]) -> None:
        for source in sources:
            self.modules[(source.path, "")] = _new_module((source.path, ""))
            if source.library != "":
                self.libraries[source.library] = (source.path, "")
            for module in source.structure.modules:
                if module.inline:
                    key = (source.path, _join(module.parent, module.name))
                    self.modules[key] = _new_module(key)
            for scope, name, typed in source.typed:
                self.typed[(f"{source.path}::{scope}", name)] = typed

    def _link(self, sources: Sequence[RustSource]) -> None:
        for source in sources:
            for module in source.structure.modules:
                self._link_module(source.path, module)
            for used in source.structure.uses:
                self._add_use(source.path, used)
            for inline, name in source.structure.items:
                self.modules[(source.path, inline)].items.add(name)
            for typed, trait in source.structure.implements:
                self.traits.setdefault(typed, set()).add(trait)

    def _link_module(self, path: str, module: RustModule) -> None:
        parent = self.modules[(path, module.parent)]
        if module.inline:
            key = (path, _join(module.parent, module.name))
            parent.children[module.name] = key
            self.modules[key].parent = parent.key
            return
        for candidate in module_candidates(path, module):
            if candidate in self.sources:
                parent.children[module.name] = (candidate, "")
                self.modules[(candidate, "")].parent = parent.key
                return

    def _add_use(self, path: str, used: RustUse) -> None:
        module = self.modules[(path, used.module)]
        if used.local == GLOB:
            module.globs.append(used)
        else:
            module.uses[used.local] = used

    def _inline_of(self, path: str, name: str) -> str:
        """The inline modules around a unit: the longest that prefixes its name."""
        inline = ""
        for key in self.modules:
            if key[0] == path and len(key[1]) > len(inline) and name.startswith(key[1] + DOT):
                inline = key[1]
        return inline

    def _add_units(self, source: RustSource) -> None:
        for unit in source.units:
            inline = self._inline_of(source.path, unit.name)
            self.units[f"{source.path}::{unit.name}"] = unit.key
            own = unit.name.removeprefix(inline).lstrip(DOT)
            owner = unit.fact.class_name
            if owner is not None:
                self._add_method(source.path, inline, owner, unit)
            elif DOT not in own and own != MODULE_SCOPE:
                self.modules[(source.path, inline)].functions[own] = unit.key

    def _add_method(self, path: str, inline: str, owner: str, unit: UnitMetrics) -> None:
        self.classes.add((path, owner))
        parts = owner.removeprefix(inline).lstrip(DOT).split(DOT, 1)
        typed = parts[0]
        if len(parts) > 1:
            trait, _generic, _rest = parts[1].partition("<")
            self.traits.setdefault(typed, set()).add(trait)
        _head, _dot, name = unit.name.rpartition(DOT)
        self.methods.setdefault(typed, []).append(_Method(unit.key, (path, inline), name))

    def root_of(self, start: _Key) -> _Key:
        current = start
        for _step in range(len(self.modules)):
            parent = self.modules[current].parent
            if parent is None:
                return current
            current = parent
        return current

    def locate(
        self, start: _Key, segments: Sequence[str], depth: int
    ) -> tuple[_Key, list[str]] | None:
        """The module a path reaches from ``start`` and what is left of it (an item and
        anything under it); ``None`` when it leaves the project."""
        if depth > WALK_LIMIT or len(segments) == 0:
            return None
        head, *rest = segments
        module = self.modules[start]
        anchor = self._anchor(module, head)
        if anchor is not None:
            return self._descend(anchor, list(segments) if head == SUPER else rest, depth)
        if head in module.children:
            return self._descend(module.children[head], rest, depth)
        if head in module.uses and module.uses[head].path[0] != head:
            return self.locate(start, [*module.uses[head].path, *rest], depth + 1)
        if head in self.libraries:
            return self._descend(self.libraries[head], rest, depth)
        return self._through_globs(module, segments, depth)

    def _anchor(self, module: _Module, head: str) -> _Key | None:
        """The module a path's first segment names without looking at ``use``."""
        if head == CRATE:
            return self.root_of(module.key)
        if head in (SELF, SUPER):
            return module.key
        return None

    def _through_globs(
        self, module: _Module, segments: Sequence[str], depth: int
    ) -> tuple[_Key, list[str]] | None:
        for used in module.globs:
            target = self.locate(module.key, used.path, depth + 1)
            if target is not None and len(target[1]) == 0:
                inner = self.modules[target[0]]
                if self._defines(inner, segments[0]):
                    return self._descend(target[0], list(segments), depth + 1)
        return None

    def _defines(self, module: _Module, name: str) -> bool:
        return (
            name in module.items
            or name in module.functions
            or name in module.children
            or name in module.uses
        )

    def _descend(
        self, start: _Key, segments: list[str], depth: int
    ) -> tuple[_Key, list[str]] | None:
        current = start
        remaining = list(segments)
        while len(remaining) > 0:
            module = self.modules[current]
            head = remaining[0]
            if head == SUPER and module.parent is not None:
                current = module.parent
            elif head in module.children:
                current = module.children[head]
            else:
                return self._followed(module, remaining, depth)
            remaining = remaining[1:]
        return current, remaining

    def _followed(
        self, module: _Module, remaining: list[str], depth: int
    ) -> tuple[_Key, list[str]] | None:
        """Where a re-export or a glob takes the rest of a path; here when nothing does."""
        head = remaining[0]
        found = None
        if head in module.uses:
            used = module.uses[head]
            found = self.locate(module.key, [*used.path, *remaining[1:]], depth + 1)
        elif len(module.globs) > 0 and not self._defines(module, head):
            found = self._through_globs(module, remaining, depth + 1)
        if found is None:
            return module.key, remaining
        return found

    def use_edges(self) -> list[tuple[str, RustUse, str]]:
        """(file, use, the other file it reaches) for each ``use`` outside test code."""
        edges: list[tuple[str, RustUse, str]] = []
        for path, source in sorted(self.sources.items()):
            for used in source.structure.uses:
                found = None
                if not used.in_test:
                    found = self.locate((path, used.module), used.path, 0)
                if found is not None and found[0][0] != path:
                    edges.append((path, used, found[0][0]))
        return edges


class RustResolver:
    def __init__(self, index: RustIndex) -> None:
        self.index = index

    def _module_of(self, unit: UnitMetrics) -> _Key:
        return (unit.path, self.index._inline_of(unit.path, unit.name))

    def enclosing_class(self, unit: UnitMetrics) -> str | None:
        owners = {n for path, n in self.index.classes if path == unit.path}
        return enclosing_named(unit, owners)

    def _own_type(self, unit: UnitMetrics) -> str | None:
        owner = self.enclosing_class(unit)
        if owner is None:
            return None
        inline = self._module_of(unit)[1]
        return owner.removeprefix(inline).lstrip(DOT).split(DOT, 1)[0]

    def _in_test(self, unit: UnitMetrics, span: Span) -> bool:
        regions = self.index.sources[unit.path].structure.test_regions
        return any(r.line <= span.line <= r.end_line for r in regions)

    def resolve(self, unit: UnitMetrics, call: CallSite) -> CSharpResolution:
        found = self._resolve(unit, call)
        if self._in_test(unit, call.span):
            return CSharpResolution(found.unit, None, found.confidence, found.reason)
        return found

    def _resolve(self, unit: UnitMetrics, call: CallSite) -> CSharpResolution:
        if call.shape in (CALL_NAME, CALL_ARGUMENT):
            return self._name(unit, call.callee)
        if call.shape == CALL_ATTRIBUTE:
            return self._dotted(unit, call.callee.split(DOT))
        return CSharpResolution(None, None, UNRESOLVED, "computed callee")

    def _name(self, unit: UnitMetrics, name: str) -> CSharpResolution:
        nested = f"{unit.path}::{unit.name}{DOT}{name}"
        if nested in self.index.units:
            units = [self.index.units[nested]]
            return found_units(units, None, "function in the calling one", exact=True)
        start = self._module_of(unit)
        module = self.index.modules[start]
        if name in module.functions:
            return found_units(
                [module.functions[name]], None, "function of this module", exact=True
            )
        located = self.index.locate(start, [name], 0)
        if located is None:
            return NOT_FOUND
        return self._item(located, name)

    def _item(self, located: tuple[_Key, list[str]], written: str) -> CSharpResolution:
        """A function, or ``Type.method``, of the module a path reached."""
        key, rest = located
        module = self.index.modules[key]
        if len(rest) == 1 and rest[0] in module.functions:
            units = [module.functions[rest[0]]]
            return found_units(units, written, "function reached by path", exact=True)
        if len(rest) == TYPE_AND_METHOD:
            return self._method(rest[0], rest[1], key, written)
        return NOT_FOUND

    def _method(self, typed: str, name: str, module: _Key | None, owner: str) -> CSharpResolution:
        if typed not in self.index.methods:
            return self._provided(typed, name)
        known = self.index.methods[typed]
        here = [m.key for m in known if m.name == name and m.module == module]
        if len(here) > 0:
            return found_units(here, owner, "method of a type of that module", exact=True)
        anywhere = [m.key for m in known if m.name == name]
        if len(anywhere) > 0:
            # By name across the project: a call to count, not a dependency between files.
            return found_units(
                anywhere, None, "method of a project type by name", exact=len(anywhere) == 1
            )
        return self._provided(typed, name)

    def _provided(self, typed: str, name: str) -> CSharpResolution:
        """A method a trait the type implements provides."""
        if typed not in self.index.traits:
            return NOT_FOUND
        for trait in sorted(t for t in self.index.traits[typed] if t in self.index.methods):
            provided = [m.key for m in self.index.methods[trait] if m.name == name]
            if len(provided) > 0:
                return found_units(provided, None, f"provided by the trait {trait}", exact=False)
        return NOT_FOUND

    def _typed_name(self, unit: UnitMetrics, name: str) -> str | None:
        scope = unit.name
        while scope not in (MODULE_SCOPE, ""):
            key = (f"{unit.path}::{scope}", name)
            if key in self.index.typed:
                return self.index.typed[key]
            scope, _dot, _last = scope.rpartition(DOT)
        return None

    def _dotted(self, unit: UnitMetrics, parts: list[str]) -> CSharpResolution:
        head = parts[0]
        if head in (SELF, SELF_TYPE):
            own = self._own_type(unit)
            if own is None or len(parts) != TYPE_AND_METHOD:
                return NOT_FOUND
            return self._method(own, parts[1], self._module_of(unit), own)
        typed = self._typed_name(unit, head)
        if typed is not None and len(parts) == TYPE_AND_METHOD:
            return self._method(typed, parts[1], None, typed)
        start = self._module_of(unit)
        located = self.index.locate(start, parts, 0)
        if located is not None:
            return self._item(located, ".".join(parts))
        if len(parts) == TYPE_AND_METHOD and head in self.index.modules[start].items:
            return self._method(head, parts[1], start, head)
        return NOT_FOUND
