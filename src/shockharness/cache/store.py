"""The on-disk content-hash cache of per-file results.

Layout under the cache directory::

    CACHEDIR.TAG                 the Cache Directory Tagging convention marker
    index.json                   {schema_version, tool_version, config_digest, host}
    entries/ab/<sha256(path)>.json   one entry per analyzed file
    contracts.json               the property-contracts phase of the last run


The index header names the tool version, the effective configuration digest and
the host (interpreter, parser core and grammars) the entries were produced with; any
difference invalidates every entry. An entry carries that header again plus the
language and the SHA-256 of the file's bytes; a lookup is a hit only when every
part of the key is equal. Writes are atomic (temporary file in the same directory,
then ``os.replace``). Nothing here raises for a cache problem: an unreadable,
corrupt or mismatched index or entry is counted, described once, and ignored, and
the file is analyzed afresh. Nothing read from the cache is ever executed.

Cross-file work is recomputed on every run, with one exception: the property-contracts
phase, whose findings are reused file by file while the header and everything a file's
findings depended on are unchanged (``contracts.json``; ``contracts/incremental.py``
decides).
"""

import hashlib
import json
import os
import platform
import re
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any

from shockharness.cache.codec import CacheEntryError
from shockharness.config import CACHE_KEY, EffectiveConfig
from shockharness.constants import CACHE_SCHEMA_VERSION, CACHE_SHARD_CHARS
from shockharness.version import __version__

INDEX_FILENAME = "index.json"
CONTRACTS_FILENAME = "contracts.json"
# coverage.cache.contracts: what the property-contracts phase did with its entry.
CONTRACTS_OFF = "off"  # the phase did not run (the family is off, or no file applies)
CONTRACTS_HIT = "hit"  # every checked file reused its entry
CONTRACTS_MISS = "miss"  # no file did (no entry, another header, or everything changed)
CONTRACTS_STALE = "stale"  # some did; the others were computed afresh
ENTRIES_DIRNAME = "entries"
TAG_FILENAME = "CACHEDIR.TAG"
TAG_CONTENT = (
    "Signature: 8a477f597d28d172789f06886806bc55\n"
    "# This directory is a ShockHarness cache (per-file analysis results).\n"
    "# It can be deleted at any time; see docs/configuration.md, Cache.\n"
)
STATUS_ENABLED = "enabled"
STATUS_DISABLED = "disabled"
STATUS_BYPASSED = "bypassed"
HEADER_KEYS = ("schema_version", "tool_version", "config_digest", "host")
ENTRY_KEYS = ("schema_version", "tool_version", "config_digest", "host", "language", "content")
REASON_ENABLED = "per-file results are read from and written to the cache directory"
REASON_DISABLED = "cache.enabled = false"
REASON_NO_CACHE_FLAG = "--no-cache"
REASON_NO_ROOT = "an in-memory source has no analysis root"
REASON_REVISION = "revision exports are always analyzed afresh"
REASON_BASELINE = "baseline create never reads the cache"


PARSER_PACKAGES = (
    "tree-sitter",
    "tree-sitter-javascript",
    "tree-sitter-typescript",
    "tree-sitter-c-sharp",
    "tree-sitter-rust",
)
CACHE_ARTIFACT = re.compile(
    r"(?:base/)?(?:CACHEDIR\.TAG|index\.json|contracts\.json|"
    r"entries/[0-9a-f]{2}/[0-9a-f]{64}\.json|hook/(?:state\.json|runs\.jsonl))(?:\.[a-z0-9_]{8})?"
)


def host_label() -> str:
    """Invalidate cached facts when the interpreter or any parser changes."""
    host = f"{platform.python_implementation()} {platform.python_version()}"
    return "; ".join([host, *(f"{name} {metadata.version(name)}" for name in PARSER_PACKAGES)])


def owns_directory(directory: Path) -> bool:
    return _ownership_issue(directory) is None


def _ownership_issue(directory: Path) -> str | None:
    tag = directory / TAG_FILENAME
    if directory.is_symlink() or tag.is_symlink() or not tag.is_file():
        return f"missing or linked cache marker {tag}"
    try:
        marker = tag.read_bytes()
    except OSError as exc:
        return f"cannot read cache marker {tag} ({exc})"
    if marker != TAG_CONTENT.encode("utf-8"):
        return f"unrecognized cache marker {tag}"
    return None


def _claim_empty(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink() or any(directory.iterdir()):
        return
    # An exclusive create cannot replace someone else's marker, including a link.
    with (directory / TAG_FILENAME).open("xb") as stream:
        stream.write(TAG_CONTENT.encode("utf-8"))


def claim_directory(directory: Path, problems: list[str]) -> bool:
    """Only an empty directory or our own existing cache can be used for storage."""
    if owns_directory(directory):
        return True
    try:
        _claim_empty(directory)
    except OSError as exc:
        if owns_directory(directory):
            return True  # another writer claimed it
        problems.append(f"cache directory {directory} could not be created ({exc})")
        return False
    issue = _ownership_issue(directory)
    if issue is None:
        return True
    problems.append(f"refusing to use unowned or linked cache directory {directory} ({issue})")
    return False


def linked_path(directory: Path, path: Path) -> bool:
    """Check the cache root and each component, including broken links."""
    current = directory
    if current.is_symlink():
        return True
    for part in path.relative_to(directory).parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def cache_directory(root: Path, config: EffectiveConfig) -> Path:
    """The configured cache directory, resolved against the analysis root."""
    configured = Path(str(config.values[CACHE_KEY]["directory"]))
    if configured.is_absolute():
        return configured
    return root / configured


def cache_coverage_without_cache(status: str, directory: str, reason: str) -> dict[str, Any]:
    """The ``coverage.cache`` block of a run that did not open the cache."""
    return {
        "status": status,
        "directory": directory,
        "reason": reason,
        "hits": 0,
        "misses": 0,
        "invalidated": 0,
        "errors": 0,
        "problems": [],
        "contracts": CONTRACTS_OFF,
        "contracts_reused": 0,
        "contracts_files": 0,
    }


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class _Counters:
    hits: int
    misses: int
    invalidated: int
    errors: int
    problems: list[str]

    def problem(self, message: str) -> None:
        self.errors += 1
        if message not in self.problems:
            self.problems.append(message)


class FileCache:
    """One run's view of the cache directory. ``open`` validates the index, ``lookup``
    and ``store`` serve the per-file phase, ``coverage`` reports what happened."""

    def __init__(self, directory: Path, configured: str, config_digest: str) -> None:
        self.directory = directory
        self.configured = configured
        self.header: dict[str, str] = {
            "schema_version": CACHE_SCHEMA_VERSION,
            "tool_version": __version__,
            "config_digest": config_digest,
            "host": host_label(),
        }
        self.counters = _Counters(0, 0, 0, 0, [])
        self.writable = False
        self.rebuilding = False
        self.contracts = CONTRACTS_OFF
        self.contracts_reused = 0
        self.contracts_files = 0

    # --- opening -----------------------------------------------------------------------

    def open(self) -> None:
        self.writable = False
        self.rebuilding = False
        if not claim_directory(self.directory, self.counters.problems):
            self.counters.errors += 1
            return
        index = self.directory / INDEX_FILENAME
        if not self._safe(index):
            return
        if not index.is_file():
            self._initialize()  # a new cache directory
            return
        document = self._read_json(index, "index.json")
        if document is None:
            self._initialize()  # unreadable or corrupt: already counted and described
            return
        if not isinstance(document, dict) or set(document) != set(HEADER_KEYS):
            self.counters.problem(
                "index.json does not have the expected shape; the cache was rebuilt"
            )
            self._initialize()
            return
        if document != self.header:
            self._initialize()  # another tool version, configuration or host
            return
        self.writable = True

    def _initialize(self) -> None:
        """Invalidate logically. Never enumerate or unlink files in a configured path."""
        self.rebuilding = True
        payload = json.dumps(self.header, indent=1, sort_keys=True).encode("utf-8")
        self.writable = self._write_atomic(self.directory / INDEX_FILENAME, payload)

    def _safe(self, path: Path) -> bool:
        if linked_path(self.directory, path):
            self.counters.problem(f"refusing to follow a link in cache path {path}")
            return False
        return True

    # --- per-file ------------------------------------------------------------------------

    def _entry_path(self, relative_path: str) -> Path:
        digest = _sha256(relative_path.encode("utf-8"))
        return self.directory / ENTRIES_DIRNAME / digest[:CACHE_SHARD_CHARS] / f"{digest}.json"

    def _key(self, language: str, content: bytes) -> dict[str, str]:
        return {**self.header, "language": language, "content": _sha256(content)}

    def _can_reuse(self, path: Path) -> bool:
        if not self.writable or not self._safe(path) or not path.is_file():
            return False
        if self.rebuilding:
            self.counters.invalidated += 1
            return False
        return True

    def lookup(
        self,
        relative_path: str,
        language: str,
        content: bytes,
        decode: Callable[[Any], Any],
    ) -> Any | None:
        """The decoded entry for ``relative_path`` when its key matches, else ``None``
        (a miss, an invalidated entry, or a counted and described problem)."""
        path = self._entry_path(relative_path)
        if not self._can_reuse(path):
            self.counters.misses += 1
            return None
        document = self._read_json(path, f"the cache entry for {relative_path}")
        if document is None:
            self.counters.misses += 1
            return None
        if not isinstance(document, dict) or set(document) != {"key", "path", "pending"}:
            self.counters.problem(
                f"the cache entry for {relative_path} does not have the expected shape; "
                "the file was analyzed afresh"
            )
            self.counters.misses += 1
            return None
        if document["key"] != self._key(language, content) or document["path"] != relative_path:
            self.counters.invalidated += 1
            self.counters.misses += 1
            return None
        # Boundary (declared in .shockharness.toml): an entry's content is external data.
        try:
            decoded = decode(document["pending"])
        except CacheEntryError as exc:
            self.counters.problem(
                f"the cache entry for {relative_path} could not be decoded ({exc}); the "
                "file was analyzed afresh"
            )
            self.counters.misses += 1
            return None
        self.counters.hits += 1
        return decoded

    def store(self, relative_path: str, language: str, content: bytes, plain: Any) -> None:
        if not self.writable:
            return
        document = {"key": self._key(language, content), "path": relative_path, "pending": plain}
        payload = json.dumps(document, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self._write_atomic(self._entry_path(relative_path), payload)

    # --- the property-contracts phase ----------------------------------------------------

    def lookup_contracts(self, key: Mapping[str, str], decode: Callable[[Any], Any]) -> Any | None:
        """The decoded result of the last run's contracts phase when ``key`` (with the
        header) matches; ``None`` otherwise. The caller checks each file's entry."""
        self.contracts = CONTRACTS_MISS
        path = self.directory / CONTRACTS_FILENAME
        if not self.writable or self.rebuilding or not self._safe(path) or not path.is_file():
            return None
        document = self._read_json(path, "the property-contracts entry")
        if document is None:
            return None
        if not isinstance(document, dict) or set(document) != {"key", "result"}:
            self.counters.problem(
                "the property-contracts entry does not have the expected shape; the phase "
                "ran afresh"
            )
            return None
        if document["key"] != {**self.header, **key}:
            return None
        # Boundary (declared in .shockharness.toml): an entry's content is external data.
        try:
            decoded = decode(document["result"])
        except CacheEntryError as exc:
            self.counters.problem(
                f"the property-contracts entry could not be decoded ({exc}); the phase ran afresh"
            )
            return None
        return decoded

    def contracts_counts(self, reused: int, files: int) -> None:
        """How many of the checked files reused their entry."""
        self.contracts_reused = reused
        self.contracts_files = files
        self.contracts = CONTRACTS_STALE
        if reused == files:
            self.contracts = CONTRACTS_HIT
        elif reused == 0:
            self.contracts = CONTRACTS_MISS

    def store_contracts(self, key: Mapping[str, str], plain: Any) -> None:
        if not self.writable:
            return
        document = {"key": {**self.header, **key}, "result": plain}
        payload = json.dumps(document, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self._write_atomic(self.directory / CONTRACTS_FILENAME, payload)

    # --- I/O ---------------------------------------------------------------------------

    def _read_json(self, path: Path, label: str) -> Any | None:
        # Boundary (declared in .shockharness.toml): cache files are external data.
        try:
            raw = path.read_bytes()
        except OSError as exc:
            self.counters.problem(f"{label} could not be read ({exc}); it was ignored")
            return None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            self.counters.problem(f"{label} is not valid UTF-8 ({exc}); it was ignored")
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            self.counters.problem(f"{label} is not valid JSON ({exc}); it was ignored")
            return None

    def _write_atomic(self, path: Path, payload: bytes) -> bool:
        """Write ``payload`` to ``path`` through a temporary file in the same directory."""
        if not self._safe(path):
            return False
        # Boundary (declared in .shockharness.toml): writing into the cache directory.
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.counters.problem(f"cache directory {path.parent} could not be created ({exc})")
            return False
        try:
            handle, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
        except OSError as exc:
            self.counters.problem(f"temporary cache file next to {path.name} failed ({exc})")
            return False
        try:
            self._fill_and_replace(handle, temporary, payload, path)
        except OSError as exc:
            self.counters.problem(f"cache file {path.name} could not be written ({exc})")
            self._discard(temporary)
            return False
        return True

    def _fill_and_replace(self, handle: int, temporary: str, payload: bytes, path: Path) -> None:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
        os.replace(temporary, path)

    def _discard(self, temporary: str) -> None:
        # Boundary (declared in .shockharness.toml): best-effort removal of a temp file.
        try:
            os.unlink(temporary)
        except OSError as exc:
            self.counters.problem(f"temporary cache file {temporary} was left behind ({exc})")

    # --- reporting -------------------------------------------------------------------------

    def coverage(self) -> dict[str, Any]:
        counters = self.counters
        return {
            "status": STATUS_ENABLED,
            "directory": self.configured,
            "reason": REASON_ENABLED,
            "hits": counters.hits,
            "misses": counters.misses,
            "invalidated": counters.invalidated,
            "errors": counters.errors,
            "problems": list(counters.problems),
            "contracts": self.contracts,
            "contracts_reused": self.contracts_reused,
            "contracts_files": self.contracts_files,
        }


def open_cache(root: Path, config: EffectiveConfig) -> FileCache:
    """Open (creating or rebuilding as needed) the cache configured for ``root``."""
    cache = FileCache(
        cache_directory(root, config), str(config.values[CACHE_KEY]["directory"]), config.digest
    )
    cache.open()
    return cache


def cache_settings(config: EffectiveConfig) -> Mapping[str, Any]:
    settings = config.values[CACHE_KEY]
    assert isinstance(settings, Mapping), "the cache table is validated"
    return settings
