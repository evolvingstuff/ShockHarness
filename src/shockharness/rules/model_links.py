"""LINK001-LINK003: a specification's properties, tied to the code that enforces them.

A model can pass every check while the code does something else. A project writes down, in
a link file (``rules/link_files.py``), which functions enforce each property and which
tests exercise them; these rules keep that file true:

* LINK001: a link that does not hold. A named function, test, file or model is not there,
  the model checks a property with no entry (or an entry is for one it does not check), or
  a configured pattern matches no link file.
* LINK002: a property nothing tests. It names no test and says no reason (``gap``), or no
  test it names reaches any of its code, by the edges the dead-code rules follow.
* LINK003: the code moved and the model did not. Compared with a base revision, a function
  that enforces a property changed while the model's files and the property's entry stayed
  the same; or a linked property is gone. Whether the model still holds is a person's call.

Nothing is executed: no model checker, no test. Judged on whole-project runs only, since a
partial run cannot tell a missing function from one it did not analyze.
"""

import ast
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shockharness.complexity.callgraph import CallGraph
from shockharness.complexity.metrics import UnitMetrics
from shockharness.config import EffectiveConfig
from shockharness.contracts.disk import text_digest
from shockharness.findings import (
    CONFIDENCE_APPROXIMATE,
    CONFIDENCE_EXACT,
    CONFIDENCE_UNRESOLVED,
    STATUS_UNKNOWN,
    STATUS_VIOLATION,
    Finding,
)
from shockharness.globs import compile_globset
from shockharness.ir.model import MODULE_SCOPE, CaseFact, Comment, ModuleFacts, Span
from shockharness.rules.boundary_usage import config_anchor
from shockharness.rules.dead_code import DeadFile, reach_from, reachability
from shockharness.rules.dotnet_settings import tree_files
from shockharness.rules.link_files import (
    FIRST_LINE,
    LinkedProperty,
    LinkFile,
    Reference,
    checked_properties,
    names,
    read_link_file,
    unreadable,
)
from shockharness.rules.policy_integrity import fingerprinted, read_text, toml_key_line
from shockharness.rules.registry import (
    LINK001,
    LINK002,
    LINK003,
    MODEL_LINKS_SECTION,
    PYTHON,
    RuleSpec,
)
from shockharness.rules.tool_configs import parsed_toml
from shockharness.source import SourceText

FILES_KEY = "files"
SEVERITY_KEYS: Mapping[str, str] = {
    LINK001.rule_id: "severity",
    LINK002.rule_id: "link002_severity",
    LINK003.rule_id: "link003_severity",
}
# Directories no link file is looked for in, whatever `exclude` says.
SKIPPED = frozenset({".git", "node_modules", ".venv", "venv"})
SUITE_SEPARATOR = " > "  # between a JavaScript suite's title and its test's
MEMBER_SEPARATOR = "."
Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


@dataclass(frozen=True)
class ParsedSource:
    source: SourceText
    facts: ModuleFacts


@dataclass(frozen=True)
class LinkSource:
    """One discovered file, as the links see it; ``parsed`` is None when it did not parse."""

    path: str
    language: str
    parsed: ParsedSource | None
    units: tuple[UnitMetrics, ...]


@dataclass(frozen=True)
class LinkRecord:
    """One linked property at one revision, for LINK003 to compare with another."""

    path: str
    name: str
    line: int
    model: str  # a digest of the model's files
    entry: str
    code: Mapping[str, str]  # each reference as written, to a digest of what it names


@dataclass(frozen=True)
class LinkResult:
    findings: tuple[Finding, ...]
    records: tuple[LinkRecord, ...]


NO_LINKS = LinkResult((), ())


def link_patterns(config: EffectiveConfig) -> tuple[str, ...]:
    """The configured link files; none when the family is off."""
    settings = config.section(MODEL_LINKS_SECTION)
    if settings["enabled"] is not True:
        return ()
    return tuple(str(pattern) for pattern in settings[FILES_KEY])


def _finding(
    rule: RuleSpec,
    settings: Mapping[str, Any],
    place: tuple[str, int],
    message: str,
    evidence: str,
    confidence: str,
) -> Finding:
    path, line = place
    return Finding(
        rule_id=rule.rule_id,
        rule_version=rule.version,
        severity=str(settings[SEVERITY_KEYS[rule.rule_id]]),
        path=path,
        span=Span(line, FIRST_LINE, line, FIRST_LINE),
        message=message,
        evidence=evidence,
        confidence=confidence,
        status=STATUS_UNKNOWN if confidence == CONFIDENCE_UNRESOLVED else STATUS_VIOLATION,
        remediation=rule.remediation,
        safe_autofix=False,
        scope=MODULE_SCOPE,
        suppression=None,
        fingerprint=None,
        baseline=None,
        occurrence=None,
    )


# -- what a reference names -----------------------------------------------------------------


@dataclass(frozen=True)
class _Named:
    """What a reference resolved to: units, or (a file named whole) none and its text."""

    units: tuple[UnitMetrics, ...]
    is_file: bool


def _units_named(source: LinkSource, name: str) -> tuple[UnitMetrics, ...]:
    """The units of that qualified name; else those it is the last part of
    (``receiveEditorView`` for ``ModeContext.receiveEditorView``); else, for a name written
    ``Owner.member``, the ``member`` of an object literal the file calls ``Owner`` (its
    methods are units under their own name alone)."""
    exact = tuple(unit for unit in source.units if unit.name == name)
    if len(exact) > 0:
        return exact
    ending = tuple(u for u in source.units if u.name.endswith(MEMBER_SEPARATOR + name))
    owner, _separator, member = name.rpartition(MEMBER_SEPARATOR)
    if len(ending) > 0 or owner == "" or source.parsed is None:
        return ending
    *_outer, last = owner.split(MEMBER_SEPARATOR)
    lines = _object_lines(source.parsed.source, last)
    return tuple(
        unit
        for unit in source.units
        if unit.name == member and any(line <= unit.fact.span.line for line in lines)
    )


def _object_lines(source: SourceText, name: str) -> list[int]:
    """The lines that start an object literal called ``name`` (``NotesAPI = {``)."""
    opens = re.compile(rf"\b{re.escape(name)}\s*[:=]\s*(?:[\w.]+\(\s*)?\{{")
    return [n for n, line in enumerate(source.lines, start=FIRST_LINE) if opens.search(line)]


def _start(span: Span) -> tuple[int, int]:
    return span.line, span.column


def _case_units(
    source: LinkSource, cases: Sequence[CaseFact], title: str
) -> tuple[UnitMetrics, ...] | None:
    """The callback of each test call of that title, with or without its suites' titles;
    None when no test has it. A case records where its call starts: its callback is the
    first function after that, and before the next case."""
    titled = [
        _start(case.span)
        for case in cases
        if case.name == title or case.name.endswith(SUITE_SEPARATOR + title)
    ]
    if len(titled) == 0:
        return None
    starts = sorted(_start(case.span) for case in cases)
    units = sorted(
        (unit for unit in source.units if unit.name != MODULE_SCOPE),
        key=lambda unit: _start(unit.fact.span),
    )
    return tuple(unit for here in titled for unit in _callback(units, starts, here))


def _callback(
    units: Sequence[UnitMetrics], starts: Sequence[tuple[int, int]], here: tuple[int, int]
) -> Iterator[UnitMetrics]:
    """The first of ``units`` from ``here`` on, unless another case starts before it."""
    for unit in units:
        at = _start(unit.fact.span)
        if at >= here:
            if not any(here < start <= at for start in starts):
                yield unit
            return


def _code_text(source: SourceText, comments: Sequence[Comment], unit: UnitMetrics) -> str:
    """The unit's lines with comments and layout dropped."""
    span = unit.fact.span
    text = "\n".join(source.line_text(n) for n in range(span.line, span.end_line + FIRST_LINE))
    for comment in comments:
        if span.line <= comment.span.line <= span.end_line:
            text = text.replace(comment.text, "", 1)
    return " ".join(text.split())


def _without_docstrings(node: ast.AST) -> ast.AST:
    for inner in ast.walk(node):
        if isinstance(inner, Definition) and ast.get_docstring(inner, clean=False) is not None:
            inner.body = inner.body[1:]
    return node


def _python_code(tree: ast.Module, unit: UnitMetrics) -> str:
    """The definition's syntax, decorators included, docstrings, comments and layout not."""
    return "\n".join(
        ast.dump(_without_docstrings(node))
        for node in ast.walk(tree)
        if isinstance(node, Definition) and node.lineno == unit.fact.span.line
    )


def _digest(source: LinkSource, named: _Named) -> str:
    assert source.parsed is not None, "only a parsed file's names are resolved"
    text = source.parsed.source
    if named.is_file:
        return text_digest(text.text)
    if source.language == PYTHON:
        tree = ast.parse(text.text)
        return text_digest("\n".join(_python_code(tree, unit) for unit in named.units))
    comments = source.parsed.facts.comments
    return text_digest("\n".join(_code_text(text, comments, u) for u in named.units))


# -- judging one run ------------------------------------------------------------------------


class _Judge:
    def __init__(
        self,
        root: Path,
        settings: Mapping[str, Any],
        sources: Sequence[LinkSource],
        dead_files: Sequence[DeadFile],
        graph: CallGraph,
    ) -> None:
        self.root = root
        self.settings = settings
        self.sources = {source.path: source for source in sources}
        # A file that did not parse hides calls, so what a test reaches is not known.
        self.is_complete = all(source.parsed is not None for source in sources)
        self.project, self.out = reachability(dead_files, graph)
        self.findings: list[Finding] = []
        self.records: list[LinkRecord] = []

    def _broken(self, place: tuple[str, int], message: str, evidence: str) -> None:
        self.findings.append(
            _finding(LINK001, self.settings, place, message, evidence, CONFIDENCE_EXACT)
        )

    def _parsed(self, file: LinkFile, owner: str, reference: Reference) -> LinkSource | None:
        """The analyzed file a reference points into; None, with a finding, when it is not
        there or its names cannot be read."""
        place = (file.path, reference.line)
        if reference.path in self.sources:
            source = self.sources[reference.path]
            if source.parsed is not None:
                return source
            self._not_known(place, owner, reference, "could not be parsed")
        elif not (self.root / reference.path).is_file():
            message = f"{owner} names {reference.path}, which is not there"
            self._broken(place, message, f"{owner}: {reference.text}")
        elif reference.name != "":  # named whole, a file of another kind only has to be there
            self._not_known(place, owner, reference, "is not an analyzed file")
        return None

    def _resolve(
        self, file: LinkFile, owner: str, reference: Reference, *, is_test: bool
    ) -> _Named | None:
        """What the reference names; None, with a finding, when nothing or not known."""
        source = self._parsed(file, owner, reference)
        if source is None or source.parsed is None:
            return None
        if reference.name == "":
            return _Named(source.units, is_file=True)
        units = _units_named(source, reference.name)
        if len(units) > 0:
            return _Named(units, is_file=False)
        if is_test:
            cases = _case_units(source, source.parsed.facts.verification.cases, reference.name)
            if cases is not None:
                return _Named(cases, is_file=False)
        kind = "test" if is_test else "function or class"
        message = f"{owner} names {reference.text}, but {reference.path} has no such {kind}"
        self._broken((file.path, reference.line), message, f"{owner}: {reference.text}")
        return None

    def _not_known(
        self, place: tuple[str, int], owner: str, reference: Reference, why: str
    ) -> None:
        message = (
            f"{owner} names {reference.text}, but {reference.path} {why}, so whether the name "
            "is there cannot be established"
        )
        self.findings.append(
            _finding(
                LINK001,
                self.settings,
                place,
                message,
                f"{owner}: {reference.text}",
                CONFIDENCE_UNRESOLVED,
            )
        )

    def _model(self, file: LinkFile) -> str:
        """Checks that the model is there and that the links cover what it checks; the
        digest of its files."""
        texts: list[str] = []
        for path in file.model_files:
            text, _error = read_text(self.root / path)
            if text is None:
                place = (file.path, FIRST_LINE)
                self._broken(place, f"the model's file {path} cannot be read", path)
                continue
            texts.append(text)
            if path == file.config_file():
                self._covered(file, path, text)
        return text_digest("\n".join(texts))

    def _covered(self, file: LinkFile, config_file: str, text: str) -> None:
        linked = names(file.properties)
        checked = checked_properties(text)
        for name in checked:
            if name not in linked:
                message = f"{config_file} checks {name}, which no entry here links to code"
                self._broken((file.path, FIRST_LINE), message, f"unlinked: {name}")
        for item in file.properties:
            if item.name not in checked:
                message = f"{item.name} is linked, but {config_file} does not check it"
                self._broken((file.path, item.line), message, f"unchecked: {item.name}")

    def judge(self, file: LinkFile) -> None:
        for problem in file.problems:
            self._broken((file.path, problem.line), problem.message, problem.message)
        model = self._model(file)
        for item in file.properties:
            code = {r.text: self._resolve(file, item.name, r, is_test=False) for r in item.code}
            tests = [self._resolve(file, item.name, r, is_test=True) for r in item.tests]
            self._tested(file, item, list(code.values()), tests)
            paths = {r.text: r.path for r in item.code}
            digests = {
                text: _digest(self.sources[paths[text]], named)
                for text, named in code.items()
                if named is not None
            }
            record = LinkRecord(file.path, item.name, item.line, model, item.entry, digests)
            self.records.append(record)

    def _untested(
        self, file: LinkFile, item: LinkedProperty, message: str, evidence: str, confidence: str
    ) -> None:
        place = (file.path, item.line)
        self.findings.append(_finding(LINK002, self.settings, place, message, evidence, confidence))

    def _tested(
        self,
        file: LinkFile,
        item: LinkedProperty,
        code: Sequence[_Named | None],
        tests: Sequence[_Named | None],
    ) -> None:
        if len(item.tests) == 0 and not item.has_gap:
            message = f"{item.name} names no test, and no `gap` says what is not tested and why"
            self._untested(file, item, message, f"untested: {item.name}", CONFIDENCE_EXACT)
        # Reach is judged once every file parses and every name resolves.
        if self.is_complete and None not in (*code, *tests) and self._misses(code, tests):
            message = (
                f"no test {item.name} names reaches any of its code ({_listing(item.code)}), "
                "as far as calls show"
            )
            self._untested(file, item, message, f"unreached: {item.name}", CONFIDENCE_APPROXIMATE)

    def _misses(self, code: Sequence[_Named | None], tests: Sequence[_Named | None]) -> bool:
        """Whether there are tests and code whose calls are followed, and no test reaches
        any of the code."""
        targets = {key for key in _keys(code) if key in self.project.units}
        starts = [key for key in _keys(tests) if key in self.project.units]
        if len(targets) == 0 or len(starts) == 0:
            return False
        return all(targets.isdisjoint({s, *reach_from(self.out, s)}) for s in starts)


def _keys(named: Sequence[_Named | None]) -> Iterator[str]:
    for item in named:
        if item is not None:
            yield from (unit.key for unit in item.units)


def _listing(references: Sequence[Reference]) -> str:
    return ", ".join(r.name if r.name != "" else r.path for r in references)


def _link_files(root: Path, config: EffectiveConfig) -> dict[str, list[str]]:
    """Each configured pattern, with the files it matches outside ``exclude``."""
    exclude = compile_globset([str(p) for p in config.values["exclude"]])
    patterns = {pattern: compile_globset([pattern]) for pattern in link_patterns(config)}
    found: dict[str, list[str]] = {pattern: [] for pattern in patterns}
    for relative in tree_files(root, SKIPPED):
        for pattern, globs in patterns.items():
            if globs.matches(relative) and not exclude.matches(relative):
                found[pattern].append(relative)
    return found


def _read(root: Path, path: str) -> LinkFile:
    text, error = read_text(root / path)
    if text is None:
        return unreadable(path, str(error))
    document, error = parsed_toml(path, text)
    if document is None:
        return unreadable(path, str(error))
    return read_link_file(path, text, document)


def run_model_links(
    root: Path,
    config: EffectiveConfig,
    sources: Sequence[LinkSource],
    dead_files: Sequence[DeadFile],
    graph: CallGraph,
) -> LinkResult:
    """LINK001 and LINK002 for the tree under ``root``, and what LINK003 compares.
    ``sources`` is every discovered file, so a name none of them has is not there."""
    settings = config.section(MODEL_LINKS_SECTION)
    judge = _Judge(root, settings, sources, dead_files, graph)
    matched = _link_files(root, config)
    anchor = config_anchor(root, config)
    config_text, _error = read_text(root / anchor)
    for pattern, paths in matched.items():
        if len(paths) == 0:
            line = FIRST_LINE
            if config_text is not None:
                line = toml_key_line(config_text, f"{MODEL_LINKS_SECTION}.{FILES_KEY}")
            message = f"{MODEL_LINKS_SECTION}.{FILES_KEY} lists {pattern!r}, which matches no file"
            judge.findings.append(
                _finding(LINK001, settings, (anchor, line), message, pattern, CONFIDENCE_EXACT)
            )
    for path in sorted({path for paths in matched.values() for path in paths}):
        judge.judge(_read(root, path))
    return LinkResult(fingerprinted(judge.findings), tuple(judge.records))


# -- comparing two revisions ----------------------------------------------------------------


def changed_links(
    base: Sequence[LinkRecord],
    head: Sequence[LinkRecord],
    config: EffectiveConfig,
    base_commit: str,
) -> tuple[Finding, ...]:
    """LINK003: what the change did to linked code without touching the model or the entry,
    and the properties it left without a link."""
    if len(link_patterns(config)) == 0:
        return ()
    settings = config.section(MODEL_LINKS_SECTION)
    before = {(record.path, record.name): record for record in base}
    found: list[Finding] = []
    for record in head:
        key = (record.path, record.name)
        if key not in before:
            continue
        old = before[key]
        if old.model != record.model or old.entry != record.entry:
            continue
        changed = [t for t in record.code if t in old.code and old.code[t] != record.code[t]]
        if len(changed) > 0:
            message = (
                f"{', '.join(changed)} changed since {base_commit}, and neither the model nor "
                f"this entry did: check that {record.name} still describes the code"
            )
            place = (record.path, record.line)
            evidence = f"{record.name}: {', '.join(changed)}"
            found.append(_finding(LINK003, settings, place, message, evidence, CONFIDENCE_EXACT))
    found.extend(_unlinked(base, head, settings, base_commit))
    return fingerprinted(found)


def _unlinked(
    base: Sequence[LinkRecord],
    head: Sequence[LinkRecord],
    settings: Mapping[str, Any],
    base_commit: str,
) -> Iterator[Finding]:
    """Properties linked at the base that no link file links any more (one that moved to
    another file under its name is still linked)."""
    linked = {record.name for record in head}
    for record in base:
        if record.name not in linked:
            message = (
                f"{record.name} was linked to its code at {base_commit} and no longer is: "
                "check that the property was dropped on purpose"
            )
            place = (record.path, FIRST_LINE)
            evidence = f"unlinked since the base: {record.name}"
            yield _finding(LINK003, settings, place, message, evidence, CONFIDENCE_EXACT)
