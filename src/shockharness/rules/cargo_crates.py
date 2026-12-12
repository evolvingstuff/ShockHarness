"""The crates of a Rust project (milestone R3): which file is the library root of which
crate, from every ``Cargo.toml`` in the tree, so that ``use other_crate::x`` reaches the
workspace's own crate. An unreadable or invalid manifest names no crate."""

import os
from collections.abc import Iterator
from pathlib import Path

from shockharness.errors import traversal_error
from shockharness.rules.policy_integrity import read_text
from shockharness.rules.tool_configs import cargo_library_in

MANIFEST = "Cargo.toml"
SKIPPED = frozenset({".git", "target", "node_modules", ".venv", "venv"})


def _manifests(root: Path) -> Iterator[Path]:
    for current, directories, files in os.walk(root, onerror=traversal_error):
        directories[:] = sorted(d for d in directories if d not in SKIPPED)
        if MANIFEST in files:
            yield Path(current) / MANIFEST


def rust_libraries(root: Path) -> dict[str, str]:
    """The relative path of each library root, with its crate's name as code writes it."""
    found: dict[str, str] = {}
    for manifest in _manifests(root):
        text, _error = read_text(manifest)
        if text is None:
            continue
        library, _invalid = cargo_library_in(text)
        if library is not None:
            name, relative = library
            found[(manifest.parent / relative).relative_to(root).as_posix()] = name
    return found
