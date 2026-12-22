"""File discovery: explicit targets, include/exclude globs, language routing.

Deterministic: the result is sorted by relative path. Symlinks are not followed
unless ``follow_symlinks`` is configured, so analysis never escapes the root
through a link by accident. Targets outside the root are a usage error rather
than a silently relative-less path.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shockharness.cache.store import CACHE_ARTIFACT, cache_directory, owns_directory
from shockharness.config import SUPPORTED_EXTENSIONS, EffectiveConfig
from shockharness.errors import UsageError, traversal_error
from shockharness.globs import GlobSet, compile_globset

GIT_DIR = ".git"

STATUS_EXCLUDED = "excluded"


@dataclass(frozen=True)
class DiscoveredFile:
    path: Path
    relative: str
    language: str


@dataclass(frozen=True)
class SkippedFile:
    relative: str
    reason: str


@dataclass(frozen=True)
class DiscoveryResult:
    """``unsupported`` lists the files ``include`` matched (and ``exclude`` kept) whose
    extension no adapter parses; ``unsupported_sources`` decides what they mean."""

    files: tuple[DiscoveredFile, ...]
    explicit_excluded: tuple[SkippedFile, ...]
    unsupported: tuple[SkippedFile, ...]
    counts: Mapping[str, int]

    def counts_json(self) -> dict[str, Any]:
        return dict(sorted(self.counts.items()))


def relative_posix(root: Path, path: Path) -> str:
    resolved_root = root.resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(resolved_root):
        raise UsageError(
            f"target is outside the analysis root {resolved_root}; pass --root", str(path)
        )
    return resolved.relative_to(resolved_root).as_posix()


def is_supported(path: Path) -> bool:
    return path.suffix in SUPPORTED_EXTENSIONS


@dataclass(frozen=True)
class _Walk:
    root: Path
    include: GlobSet
    exclude: GlobSet
    follow_symlinks: bool
    cache_dir: Path
    counts: dict[str, int]
    cache_files: list[Path]  # look like the cache's; settle_cache decides

    def skip_link(self, path: Path) -> bool:
        if self.follow_symlinks or not path.is_symlink():
            return False
        self.counts["symlinks_skipped"] += 1
        return True

    def descend(self, child: Path) -> bool:
        if child.name == GIT_DIR or self.skip_link(child):
            return False
        if self.exclude.prunes_directory(relative_posix(self.root, child)):
            self.counts["directories_pruned"] += 1
            return False
        return True

    def cache_artifact(self, path: Path) -> bool:
        if is_supported(path):
            return False
        absolute = path.absolute()
        if not absolute.is_relative_to(self.cache_dir):
            return False
        return CACHE_ARTIFACT.fullmatch(absolute.relative_to(self.cache_dir).as_posix()) is not None

    def collect(
        self, child: Path, found: dict[str, DiscoveredFile], unsupported: dict[str, SkippedFile]
    ) -> None:
        if self.skip_link(child):
            return
        if self.cache_artifact(child):
            self.cache_files.append(child)
            return
        self.classify(child, found, unsupported)

    def settle_cache(
        self, found: dict[str, DiscoveredFile], unsupported: dict[str, SkippedFile]
    ) -> None:
        """Files named like the cache's are project files when the directory is not ours.
        Asked after the walk: another run may create the cache during it."""
        if owns_directory(self.cache_dir):
            return
        for path in self.cache_files:
            self.classify(path, found, unsupported)

    def classify(
        self, child: Path, found: dict[str, DiscoveredFile], unsupported: dict[str, SkippedFile]
    ) -> None:
        relative = relative_posix(self.root, child)
        if not is_supported(child):
            self.counts["unsupported_extension"] += 1
            if self.include.matches(relative) and not self.exclude.matches(relative):
                self.counts["unsupported_sources"] += 1
                unsupported[relative] = SkippedFile(
                    relative, f"extension {child.suffix!r} is not a supported language"
                )
        elif not self.include.matches(relative):
            self.counts["not_included"] += 1
        elif self.exclude.matches(relative):
            self.counts["excluded"] += 1
        else:
            found[relative] = DiscoveredFile(child, relative, SUPPORTED_EXTENSIONS[child.suffix])

    def directory(
        self, directory: Path, found: dict[str, DiscoveredFile], unsupported: dict[str, SkippedFile]
    ) -> None:
        visited: set[Path] = set()
        for current, dirnames, filenames in os.walk(
            directory, followlinks=self.follow_symlinks, onerror=traversal_error
        ):
            here = Path(current)
            if self.follow_symlinks:
                resolved = here.resolve()
                if resolved in visited:
                    dirnames.clear()
                    continue
                visited.add(resolved)
            dirnames[:] = [name for name in sorted(dirnames) if self.descend(here / name)]
            for name in sorted(filenames):
                self.collect(here / name, found, unsupported)


def discover(root: Path, targets: list[Path], config: EffectiveConfig) -> DiscoveryResult:
    include = compile_globset(list(config.values["include"]))
    exclude = compile_globset(list(config.values["exclude"]))
    follow_symlinks = bool(config.values["follow_symlinks"])
    cache_dir = cache_directory(root, config).absolute()
    found: dict[str, DiscoveredFile] = {}
    unsupported: dict[str, SkippedFile] = {}
    explicit_excluded: list[SkippedFile] = []
    counts: dict[str, int] = {
        "not_included": 0,
        "excluded": 0,
        "unsupported_extension": 0,
        "unsupported_sources": 0,
        "symlinks_skipped": 0,
        "directories_pruned": 0,
    }
    walker = _Walk(root, include, exclude, follow_symlinks, cache_dir, counts, [])
    if len(targets) == 0:
        raise UsageError("at least one file or directory to analyze is required", None)
    for target in targets:
        if not target.exists():
            raise UsageError("path does not exist", str(target))
        if target.is_dir():
            walker.directory(target, found, unsupported)
            continue
        relative = relative_posix(root, target)
        if not is_supported(target):
            supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            raise UsageError(f"unsupported file type (supported: {supported})", str(target))
        language = SUPPORTED_EXTENSIONS[target.suffix]
        if exclude.matches(relative):
            pattern = exclude.first_match(relative)
            explicit_excluded.append(SkippedFile(relative, f"matches exclude pattern {pattern!r}"))
            continue
        found[relative] = DiscoveredFile(path=target, relative=relative, language=language)
    walker.settle_cache(found, unsupported)
    ordered = tuple(found[key] for key in sorted(found))
    return DiscoveryResult(
        files=ordered,
        explicit_excluded=tuple(sorted(explicit_excluded, key=lambda s: s.relative)),
        unsupported=tuple(unsupported[key] for key in sorted(unsupported)),
        counts=counts,
    )
