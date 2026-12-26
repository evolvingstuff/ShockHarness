"""Link files: what ties each property of a specification to the code that enforces it.

A link file is TOML, read as data::

    model = "BatchRetry"      # BatchRetry.tla and BatchRetry.cfg, beside this file

    [properties.Once]
    rule = "A duplicate request creates at most one sibling."
    code = ["app/transactions.py::transactional_route"]
    tests = ["tests/test_changes.py::test_a_repeat_changes_nothing"]
    gap = "The browser is not covered."

``code`` and ``tests`` name a function or class as ``path::name``, or a whole file as
``path``; a JavaScript test is named by its title. ``model`` with a suffix names another
kind of specification (``protocol.md``), of which only the file is checked. Other keys
(assumptions, faults) are the project's own and are not read.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

FIRST_LINE = 1
SEPARATOR = "::"
PARENT = ".."
MODEL_KEY = "model"
PROPERTIES_KEY = "properties"
RULE_KEY = "rule"
CODE_KEY = "code"
TESTS_KEY = "tests"
GAP_KEY = "gap"
MODEL_SUFFIX = ".tla"
CONFIG_SUFFIX = ".cfg"

# TLC's configuration file: the keywords that start a section, and the two that list what
# the model checks.
CHECKED_KEYWORDS = frozenset({"INVARIANT", "INVARIANTS", "PROPERTY", "PROPERTIES"})
KEYWORDS = CHECKED_KEYWORDS | {
    "SPECIFICATION",
    "INIT",
    "NEXT",
    "CONSTANT",
    "CONSTANTS",
    "CONSTRAINT",
    "CONSTRAINTS",
    "ACTION_CONSTRAINT",
    "ACTION_CONSTRAINTS",
    "SYMMETRY",
    "VIEW",
    "ALIAS",
    "POSTCONDITION",
    "CHECK_DEADLOCK",
}
CONFIG_COMMENT = re.compile(r"\\\*[^\n]*|\(\*.*?\*\)", re.DOTALL)


@dataclass(frozen=True)
class Problem:
    line: int
    message: str


@dataclass(frozen=True)
class Reference:
    text: str  # as written
    path: str
    name: str  # "" for the whole file
    line: int


@dataclass(frozen=True)
class LinkedProperty:
    name: str
    line: int
    code: tuple[Reference, ...]
    tests: tuple[Reference, ...]
    has_gap: bool  # says in words what is not tested
    entry: str  # everything written about it, to tell whether a change touched it


@dataclass(frozen=True)
class LinkFile:
    path: str
    model_files: tuple[str, ...]  # what the model consists of, root-relative
    properties: tuple[LinkedProperty, ...]
    problems: tuple[Problem, ...]

    def config_file(self) -> str | None:
        """The model's TLC configuration, when it is a TLA+ model."""
        for path in self.model_files:
            if path.endswith(CONFIG_SUFFIX):
                return path
        return None


def checked_properties(config_text: str) -> tuple[str, ...]:
    """The invariants and temporal properties a TLC configuration checks, in order."""
    names: list[str] = []
    is_checked = False
    for word in CONFIG_COMMENT.sub(" ", config_text).split():
        if word in KEYWORDS:
            is_checked = word in CHECKED_KEYWORDS
        elif is_checked:
            names.append(word)
    return tuple(names)


class _Reader:
    """Reads one parsed link file, collecting what is wrong with it."""

    def __init__(self, path: str, text: str) -> None:
        self.path = path
        self.lines = text.splitlines()
        self.problems: list[Problem] = []

    def line_of(self, needle: str, after: int) -> int:
        """The first line from ``after`` on that holds ``needle``, else ``after``."""
        for number, line in enumerate(self.lines, start=FIRST_LINE):
            if number >= after and needle in line:
                return number
        return after

    def _header(self, name: str) -> int:
        pattern = re.compile(
            rf"""\s*\[\s*{PROPERTIES_KEY}\s*\.\s*["']?{re.escape(name)}["']?\s*\]"""
        )
        for number, line in enumerate(self.lines, start=FIRST_LINE):
            if pattern.match(line):
                return number
        return self.line_of(name, FIRST_LINE)

    def problem(self, line: int, message: str) -> None:
        self.problems.append(Problem(line, message))

    def model_files(self, document: Mapping[str, Any]) -> tuple[str, ...]:
        if MODEL_KEY not in document or not _is_text(document[MODEL_KEY]):
            self.problem(FIRST_LINE, f'`{MODEL_KEY} = "..."` must name the specification')
            return ()
        written = str(document[MODEL_KEY])
        model = PurePosixPath(written)
        if not _is_inside(written):
            line = self.line_of(MODEL_KEY, FIRST_LINE)
            self.problem(line, f"the model {written!r} must be a path below this file's folder")
            return ()
        beside = PurePosixPath(self.path).parent / model
        if model.suffix not in ("", MODEL_SUFFIX):
            return (beside.as_posix(),)
        return (
            beside.with_suffix(MODEL_SUFFIX).as_posix(),
            beside.with_suffix(CONFIG_SUFFIX).as_posix(),
        )

    def _references(
        self, name: str, line: int, entry: Mapping[str, Any], key: str
    ) -> tuple[Reference, ...]:
        if key not in entry or not _is_text_list(entry[key]):
            self.problem(line, f"{name}: `{key}` must be a list of `path::name` references")
            return ()
        found: list[Reference] = []
        for text in entry[key]:
            at = self.line_of(text, line)
            path, _separator, symbol = text.partition(SEPARATOR)
            if not _is_inside(path):
                self.problem(at, f"{name}: {text!r} must start with a path in the project")
                continue
            found.append(Reference(text, path, symbol, at))
        return tuple(found)

    def linked(self, name: str, entry: Any) -> LinkedProperty | None:
        line = self._header(name)
        if not isinstance(entry, dict):
            self.problem(line, f"{name} must be a table: [{PROPERTIES_KEY}.{name}]")
            return None
        if RULE_KEY not in entry or not _is_text(entry[RULE_KEY]):
            self.problem(line, f"{name}: `{RULE_KEY}` must say in words what must hold")
        code = self._references(name, line, entry, CODE_KEY)
        if CODE_KEY in entry and entry[CODE_KEY] == []:
            self.problem(line, f"{name}: `{CODE_KEY}` names nothing that enforces it")
        return LinkedProperty(
            name=name,
            line=line,
            code=code,
            tests=self._references(name, line, entry, TESTS_KEY),
            has_gap=GAP_KEY in entry and _is_text(entry[GAP_KEY]),
            entry=json.dumps(entry, sort_keys=True, default=str),
        )


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _is_text_list(value: Any) -> bool:
    return isinstance(value, list) and all(_is_text(item) for item in value)


def _is_inside(path: str) -> bool:
    pure = PurePosixPath(path)
    return path != "" and "\\" not in path and not pure.is_absolute() and PARENT not in pure.parts


def read_link_file(path: str, text: str, document: Mapping[str, Any]) -> LinkFile:
    """``document`` is ``text`` parsed; ``path`` is relative to the analysis root."""
    reader = _Reader(path, text)
    model_files = reader.model_files(document)
    entries: Mapping[str, Any] = {}
    if PROPERTIES_KEY in document and isinstance(document[PROPERTIES_KEY], dict):
        entries = document[PROPERTIES_KEY]
    if len(entries) == 0:
        reader.problem(FIRST_LINE, f"no [{PROPERTIES_KEY}.<name>] entry links anything")
    linked = [reader.linked(str(name), entry) for name, entry in entries.items()]
    return LinkFile(
        path=path,
        model_files=model_files,
        properties=tuple(item for item in linked if item is not None),
        problems=tuple(reader.problems),
    )


def unreadable(path: str, message: str) -> LinkFile:
    return LinkFile(path, (), (), (Problem(FIRST_LINE, message),))


def names(properties: Sequence[LinkedProperty]) -> frozenset[str]:
    return frozenset(item.name for item in properties)
