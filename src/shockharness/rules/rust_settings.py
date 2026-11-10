"""The settings of a Rust build that decide what the compiler and Clippy check (milestone
R4), read by VERIFY003: did a change turn a check down?

Read from the files a revision holds, outside build output (``target/``):

* ``Cargo.toml``: each lint's level in ``[lints.rust]``, ``[lints.clippy]``,
  ``[lints.rustdoc]`` and their ``[workspace.lints.*]`` forms, as a word or a table with
  ``level``; and ``[lints] workspace = true``, which makes a crate take the workspace's.
* ``clippy.toml`` / ``.clippy.toml``: the thresholds (a number under a key ending in
  ``-threshold`` or ``-limit``, or starting with ``max-``), the ``disallowed-*`` lists, and
  the ``allow-*`` switches turned on (``allow-unwrap-in-tests``).
* ``.cargo/config.toml`` (and the older ``.cargo/config``): the lint flags in the
  ``rustflags`` of ``[build]`` and ``[target.*]`` (``-D warnings``, ``-Dwarnings``,
  ``--deny=warnings``, ``-W``, ``-F``, ``-A``) and ``--cap-lints``.
* A crate root beside a ``Cargo.toml`` (``src/lib.rs``, ``src/main.rs``): its
  ``#![deny(...)]``, ``#![forbid(...)]``, ``#![warn(...)]`` and ``#![allow(...)]``.

Levels go from ``forbid`` down to ``allow``. Parsing the TOML is the caller's
(rules/tool_configs.py); this module reads the parsed tables.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from shockharness.rules.dotnet_settings import file_name, tree_files

MANIFEST = "Cargo.toml"
CLIPPY_FILES = frozenset({"clippy.toml", ".clippy.toml"})
CARGO_CONFIGS = (".cargo/config.toml", ".cargo/config")
CRATE_ROOTS = ("src/lib.rs", "src/main.rs")
SKIPPED = frozenset({".git", "target", "node_modules", ".venv", "venv"})
SLASH = "/"

# Strictest first; a later level checks less.
LEVEL_ORDER = ("forbid", "deny", "warn", "allow")
LEVEL_KEY = "level"
LINT_TOOLS = ("rust", "clippy", "rustdoc")
LINT_TABLES = (("lints",), ("workspace", "lints"))
WORKSPACE_LINTS = "lints.workspace = true"
INNER_LINTS = re.compile(r"#!\[\s*(?P<level>forbid|deny|warn|allow)\s*\((?P<lints>[^)]*)\)\s*\]")
LINT_SPLIT = re.compile(r"\s*,\s*")

THRESHOLD = re.compile(r"(?:-threshold|-limit)$|^max-")
DISALLOWED = ("disallowed-methods", "disallowed-types", "disallowed-macros", "disallowed-names")
DISALLOWED_KEYS = ("path", "name")
ALLOWANCE_PREFIX = "allow-"

RUSTFLAGS = "rustflags"
FLAG_LEVELS = {"D": "deny", "W": "warn", "F": "forbid", "A": "allow"}
CAP_LINTS = "--cap-lints"
LONG_FLAGS = {
    "--deny": "deny",
    "--warn": "warn",
    "--forbid": "forbid",
    "--allow": "allow",
    CAP_LINTS: CAP_LINTS,
}
SHORT_FLAG = re.compile(r"^-(?P<flag>[DWFA])(?P<lint>.*)$")
EQUALS = "="


def _under(path: str, suffix: str) -> bool:
    return path == suffix or path.endswith(SLASH + suffix)


def is_crate_root(path: str) -> bool:
    return any(_under(path, root) for root in CRATE_ROOTS)


def is_rust_settings(path: str) -> bool:
    name = file_name(path)
    configured = name == MANIFEST or name in CLIPPY_FILES
    return configured or any(_under(path, c) for c in CARGO_CONFIGS) or is_crate_root(path)


def _crate_directory(path: str) -> str:
    for root in CRATE_ROOTS:
        if _under(path, root):
            return path.removesuffix(root)
    return path


def rust_setting_files(root: Path) -> Iterator[str]:
    """The relative paths of the Rust settings files under ``root``, in a stable order: a
    crate root only beside a ``Cargo.toml``."""
    for relative in tree_files(root, SKIPPED):
        if not is_rust_settings(relative):
            continue
        if is_crate_root(relative) and not (root / _crate_directory(relative) / MANIFEST).is_file():
            continue
        yield relative


def nested(document: Mapping[str, Any], path: Sequence[str]) -> Mapping[str, Any]:
    """``document[a][b]...`` when each is a table; nothing configured otherwise."""
    current: Mapping[str, Any] = document
    for key in path:
        tables = [value for name, value in current.items() if name == key]
        if len(tables) == 0 or not isinstance(tables[0], Mapping):
            return {}
        current = tables[0]
    return current


def _level(value: Any) -> str | None:
    """``"deny"`` or ``{ level = "deny", priority = -1 }`` -> ``deny``."""
    written = [value]
    if isinstance(value, Mapping):
        written = [v for k, v in value.items() if k == LEVEL_KEY]
    levels = [str(w).lower() for w in written if str(w).lower() in LEVEL_ORDER]
    return levels[0] if len(levels) > 0 else None


def manifest_levels(document: Mapping[str, Any]) -> dict[str, str]:
    """``"[lints.clippy] unwrap_used"`` -> ``"deny"``."""
    found: dict[str, str] = {}
    for prefix in LINT_TABLES:
        for tool in LINT_TOOLS:
            path = (*prefix, tool)
            for lint, value in nested(document, path).items():
                level = _level(value)
                if level is not None:
                    found[f"[{'.'.join(path)}] {lint}"] = level
    return found


def manifest_switches(document: Mapping[str, Any]) -> set[str]:
    lints = nested(document, LINT_TABLES[0])
    return {WORKSPACE_LINTS for key, value in lints.items() if key == "workspace" and value is True}


def crate_levels(text: str) -> dict[str, str]:
    """``"crate attribute missing_docs"`` -> ``"deny"``, from a crate root's attributes."""
    found: dict[str, str] = {}
    for match in INNER_LINTS.finditer(text):
        for lint in LINT_SPLIT.split(match.group("lints").strip()):
            if lint != "" and EQUALS not in lint:
                found[f"crate attribute {''.join(lint.split())}"] = match.group("level")
    return found


def clippy_thresholds(document: Mapping[str, Any]) -> dict[str, float]:
    return {
        key: float(value)
        for key, value in document.items()
        if THRESHOLD.search(key) is not None
        and isinstance(value, int | float)
        and not isinstance(value, bool)
    }


def _disallowed_entry(entry: Any) -> str:
    """A ``disallowed-*`` entry: a path, or a table naming one."""
    if not isinstance(entry, Mapping):
        return str(entry)
    named = [str(v) for k, v in entry.items() if k in DISALLOWED_KEYS]
    return named[0] if len(named) > 0 else str(sorted(entry.items()))


def clippy_disallowed(document: Mapping[str, Any]) -> dict[str, list[str]]:
    """``disallowed-methods`` -> its entries."""
    return {
        key: [_disallowed_entry(e) for e in value]
        for key, value in document.items()
        if key in DISALLOWED and isinstance(value, list)
    }


def clippy_allowances(document: Mapping[str, Any]) -> set[str]:
    return {k for k, v in document.items() if k.startswith(ALLOWANCE_PREFIX) and v is True}


def _flag_tables(document: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """``[build]`` and each ``[target.<triple or cfg>]``, by name."""
    tables: list[tuple[str, Mapping[str, Any]]] = [("build", nested(document, ("build",)))]
    for name, table in nested(document, ("target",)).items():
        if isinstance(table, Mapping):
            tables.append((f"target.{name}", table))
    return tables


def _words(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    return str(value).split()


def _flag(word: str) -> tuple[str, str] | None:
    """(level or ``--cap-lints``, what is attached) of a flag: ``-Dwarnings`` and
    ``--deny=warnings`` carry their lint, ``-D`` and ``--deny`` take the next word."""
    long_name, _equals, attached = word.partition(EQUALS)
    if long_name in LONG_FLAGS:
        return LONG_FLAGS[long_name], attached
    short = SHORT_FLAG.match(word)
    if short is None:
        return None
    return FLAG_LEVELS[short.group("flag")], short.group("lint")


def _flags(words: Sequence[str]) -> Iterator[tuple[str, str]]:
    """(level, lint) of each lint flag, and (``--cap-lints``, its level)."""
    pending: str | None = None
    for word in words:
        if pending is not None:
            yield pending, word
            pending = None
            continue
        flag = _flag(word)
        if flag is not None and flag[1] == "":
            pending = flag[0]
        elif flag is not None:
            yield flag


def rustflag_settings(document: Mapping[str, Any]) -> tuple[dict[str, str], set[str]]:
    """(``"[build] rustflags warnings"`` -> ``"deny"``, the ``--cap-lints`` set)."""
    levels: dict[str, str] = {}
    caps: set[str] = set()
    for name, table in _flag_tables(document):
        words = [w for k, v in table.items() if k == RUSTFLAGS for w in _words(v)]
        for kind, value in _flags(words):
            if kind == CAP_LINTS:
                caps.add(f"[{name}] {CAP_LINTS} {value}")
            else:
                levels[f"[{name}] {RUSTFLAGS} {value}"] = kind
    return levels, caps
