"""The only place ShockHarness runs ``git``.

Every call is local (no remote is ever contacted) and every failure is returned
as data: a :class:`GitResult` with ``ok = False`` and a reason. Callers decide
what a failure means (a usage error for ``diff``/``gate``, an explicit
``unavailable`` status for history metrics). The three ``try`` blocks here are
the declared git boundaries in ``.shockharness.toml``.
"""

import io
import os
import posixpath
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

from shockharness.constants import GIT_CHANGE_RECORD_TOKENS, GIT_RENAME_RECORD_TOKENS

GIT = "git"
RECORD_SEPARATOR = "\x1e"
FIELD_SEPARATOR = "\x1f"


@dataclass(frozen=True)
class GitResult:
    ok: bool
    stdout: bytes
    error: str | None


NO_INPUT = b""


def run_git(cwd: Path, args: Sequence[str], stdin: bytes) -> GitResult:
    """Run one git command in ``cwd``; never raises for git or OS failures."""
    return _run_git(cwd, args, stdin, os.environ)


def _run_git(
    cwd: Path, args: Sequence[str], stdin: bytes, environment: Mapping[str, str]
) -> GitResult:
    command = [GIT, "-c", "core.quotePath=false", *args]
    directory = str(cwd)
    # Boundary (declared in .shockharness.toml): the git subprocess. A non-zero exit
    # (not a repository, unknown revision) and an absent git binary both become data.
    try:
        completed = subprocess.run(
            command, cwd=directory, input=stdin, capture_output=True, check=True, env=environment
        )
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.decode("utf-8", errors="replace").strip()
        return GitResult(
            ok=False, stdout=b"", error=f"git {args[0]} failed (exit {exc.returncode}): {stderr}"
        )
    except OSError as exc:
        return GitResult(ok=False, stdout=b"", error=f"git could not be run: {exc}")
    return GitResult(ok=True, stdout=completed.stdout, error=None)


def decode_output(result: GitResult, what: str) -> tuple[str | None, str | None]:
    """Decode ``result.stdout`` as UTF-8. Returns (text, error); exactly one is set."""
    # Boundary (declared in .shockharness.toml): git output is external bytes.
    try:
        text = result.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        return None, f"git {what} output is not valid UTF-8: {exc}"
    return text, None


def run_git_text(cwd: Path, args: Sequence[str]) -> tuple[str | None, str | None]:
    """Run git and decode its output. Returns (text, error); exactly one is set."""
    result = run_git(cwd, args, NO_INPUT)
    if not result.ok:
        return None, result.error
    return decode_output(result, args[0])


@dataclass(frozen=True)
class RepositoryLocation:
    toplevel: Path
    prefix: str  # root relative to toplevel, "" or "a/b/" (trailing slash as git prints it)


def locate_repository(root: Path) -> tuple[RepositoryLocation | None, str | None]:
    text, error = run_git_text(root, ["rev-parse", "--show-toplevel", "--show-prefix"])
    if text is None:
        return None, error
    lines = text.splitlines()
    if len(lines) == 0:
        return None, "git rev-parse printed nothing"
    toplevel = Path(lines[0])
    prefix = lines[1] if len(lines) > 1 else ""
    return RepositoryLocation(toplevel=toplevel, prefix=prefix), None


RENAME_STATUS_PREFIX = "R"
COPY_STATUS_PREFIX = "C"
ADDED_STATUS = "A"
RETYPED_STATUS = "T"  # a file that became a symbolic link or a submodule, or the reverse
NUL = "\0"


@dataclass(frozen=True)
class FileChanges:
    """What git says happened to the files under the analysis root, root-relative."""

    # {head path: base path} (H2: VERIFY rules follow a renamed file to its base version)
    renames: Mapping[str, str]
    added: frozenset[str]  # copies included
    retyped: frozenset[str]


NO_CHANGES = FileChanges({}, frozenset(), frozenset())


def _name_status(
    location: RepositoryLocation, revisions: Sequence[str]
) -> tuple[str | None, str | None]:
    pathspec = location.prefix if location.prefix != "" else "."
    command = ["diff", "-M", "--name-status", "-z", *revisions, "--", pathspec]
    if len(revisions) > 1:
        return run_git_text(location.toplevel, command)
    # git pairs a file moved with a plain ``mv`` with nothing, its new path being untracked.
    # A copy of the index that lists the untracked files makes it a rename; the project's
    # own index is not touched.
    index, error = run_git_text(location.toplevel, ["rev-parse", "--git-path", "index"])
    if index is None:
        return None, error
    with tempfile.TemporaryDirectory(prefix="shockharness-") as directory:
        copy = Path(directory) / "index"
        original = location.toplevel / index.strip()
        if original.is_file():  # absent before the first `git add`
            shutil.copyfile(original, copy)
        environment = {**os.environ, "GIT_INDEX_FILE": str(copy)}
        listed = ["add", "--intent-to-add", "--", pathspec]
        for arguments in (listed, command):
            result = _run_git(location.toplevel, arguments, NO_INPUT, environment)
            if not result.ok:
                return None, result.error
    return decode_output(result, command[0])


def changed_files(
    location: RepositoryLocation, revisions: Sequence[str]
) -> tuple[FileChanges | None, str | None]:
    """What changed between two commits (``revisions`` is base and head; a base alone
    compares it with the working tree, untracked files included). Returns (changes, error);
    exactly one is set. Only files under the analysis root (``location.prefix``) are
    reported."""
    text, error = _name_status(location, revisions)
    if text is None:
        return None, error
    tokens = [token for token in text.split(NUL) if token != ""]
    prefix = location.prefix
    renames: dict[str, str] = {}
    added: set[str] = set()
    retyped: set[str] = set()
    index = 0
    while index < len(tokens):
        status = tokens[index]
        if not status.startswith((RENAME_STATUS_PREFIX, COPY_STATUS_PREFIX)):
            path = tokens[index + 1][len(prefix) :]
            index += GIT_CHANGE_RECORD_TOKENS
            if status == ADDED_STATUS:
                added.add(path)
            elif status == RETYPED_STATUS:
                retyped.add(path)
            continue
        _, old, new = tokens[index : index + GIT_RENAME_RECORD_TOKENS]
        index += GIT_RENAME_RECORD_TOKENS
        if not status.startswith(RENAME_STATUS_PREFIX):
            added.add(new[len(prefix) :])
        elif old.startswith(prefix) and new.startswith(prefix):
            renames[new[len(prefix) :]] = old[len(prefix) :]
    return FileChanges(renames, frozenset(added), frozenset(retyped)), None


def resolve_commit(root: Path, ref: str) -> tuple[str | None, str | None]:
    """The full commit hash ``ref`` names, or an error."""
    text, error = run_git_text(
        root, ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"]
    )
    if text is None:
        return None, error
    return text.strip(), None


def canonical_iso(text: str) -> str:
    """Normalize a git strict-ISO date to one spelling regardless of git version.

    Git 2.45 and later print UTC as ``Z`` (``2026-01-01T12:00:00Z``); earlier
    versions print ``+00:00``. Reports must not depend on the host's git, so every
    date is parsed and re-emitted with an explicit numeric offset.
    """
    return datetime.fromisoformat(text.strip()).isoformat()


def commit_date(root: Path, commit: str) -> tuple[str | None, str | None]:
    """The committer date of ``commit`` in canonical ISO 8601, or an error."""
    text, error = run_git_text(root, ["log", "-1", "--format=%cI", "--end-of-options", commit])
    if text is None:
        return None, error
    return canonical_iso(text), None


def _leaves_the_tree(member: tarfile.TarInfo) -> bool:
    """A symbolic link to somewhere outside the exported tree."""
    if not member.issym():
        return False
    target = posixpath.normpath(
        posixpath.join(posixpath.dirname(member.name), member.linkname)
    )  # an absolute link replaces what it is joined to
    return PurePosixPath(target).is_absolute() or PurePosixPath(target).parts[:1] == ("..",)


def _extract(result: GitResult, destination: Path) -> str | None:
    """Unpack a ``git archive``. A link out of the tree is left out (extracting it raises,
    and its target is not in the revision); :func:`export_tree` lists it."""
    if not result.ok:
        return result.error
    with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:") as archive:
        members = [m for m in archive.getmembers() if not _leaves_the_tree(m)]
        if hasattr(tarfile, "data_filter"):
            archive.extractall(destination, members, filter=tarfile.data_filter)
        else:
            archive.extractall(destination, members)
    return None


BLOB = "blob"
SUBMODULE = "commit"  # ls-tree's type for a gitlink
LINK_MODE = "120000"


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    kind: str
    sha: str
    path: str  # relative to the repository


def tree_entries(
    toplevel: Path, commit: str, paths: Sequence[str]
) -> tuple[list[TreeEntry] | None, str | None]:
    """Every file, link and submodule at ``commit``; only ``paths`` when there are any."""
    selected = ["--", *paths] if len(paths) > 0 else []
    text, error = run_git_text(toplevel, ["ls-tree", "-r", "-z", "--full-tree", commit, *selected])
    if text is None:
        return None, error
    entries: list[TreeEntry] = []
    for record in text.split(NUL):
        if record == "":
            continue
        description, _tab, path = record.partition("\t")
        mode, kind, sha = description.split(" ")
        entries.append(TreeEntry(mode, kind, sha, path))
    return entries, None


def _write_missing(toplevel: Path, entries: Iterable[TreeEntry], destination: Path) -> str | None:
    """Write the files ``git archive`` left out: ``export-ignore`` in ``.gitattributes``
    must not hide a file from the analysis. Returns an error or None."""
    missing = [
        e
        for e in entries
        if e.kind == BLOB and e.mode != LINK_MODE and not (destination / e.path).exists()
    ]
    if len(missing) == 0:
        return None
    asked = "".join(f"{e.sha}\n" for e in missing).encode()
    result = run_git(toplevel, ["cat-file", "--batch"], asked)
    if not result.ok:
        return result.error
    stream = io.BytesIO(result.stdout)
    for entry in missing:
        header = stream.readline().decode("ascii").strip()  # "<sha> blob <size>"
        _answer, kind, size = header.rpartition(f" {BLOB} ")
        if kind == "":
            return f"git cat-file could not read {entry.path} ({header})"
        content = stream.read(int(size))
        stream.readline()  # the newline after the content
        path = destination / entry.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return None


@dataclass(frozen=True)
class Export:
    """An exported tree: ``error`` when it failed, and what it does not hold (paths
    relative to the repository)."""

    error: str | None
    links: tuple[str, ...]  # symbolic links out of the tree
    submodules: tuple[str, ...]  # whose commit is not in this clone


def _failed_export(error: str | None) -> Export:
    return Export(error=error, links=(), submodules=())


def export_tree(toplevel: Path, commit: str, destination: Path, left_out: frozenset[str]) -> Export:
    """Extract the whole tree at ``commit`` into ``destination``, its submodules at the
    commits it names included, as they are part of what ``check`` analyzes. ``left_out``
    names submodules to leave out: the ones the other revision could not hold."""
    archive = ["archive", "--format=tar", "--end-of-options", commit]
    error = _extract(run_git(toplevel, archive, NO_INPUT), destination)
    if error is not None:
        return _failed_export(error)
    entries, error = tree_entries(toplevel, commit, ())
    if entries is None:
        return _failed_export(error)
    error = _write_missing(toplevel, entries, destination)
    if error is not None:
        return _failed_export(error)
    links = [
        e.path for e in entries if e.mode == LINK_MODE and not (destination / e.path).is_symlink()
    ]
    submodules: list[str] = []
    for entry in entries:
        if entry.kind != SUBMODULE:
            continue
        inside = None
        if entry.path not in left_out:
            inside = _export_submodule(toplevel, entry, destination, left_out)
        if inside is None:
            submodules.append(entry.path)
            continue
        if inside.error is not None:
            return _failed_export(f"submodule {entry.path}: {inside.error}")
        links.extend(f"{entry.path}/{p}" for p in inside.links)
        submodules.extend(f"{entry.path}/{p}" for p in inside.submodules)
    return Export(None, tuple(sorted(links)), tuple(sorted(submodules)))


def _export_submodule(
    toplevel: Path, entry: TreeEntry, destination: Path, left_out: frozenset[str]
) -> Export | None:
    """The submodule's tree under ``destination``; None when this clone does not have it
    (not checked out, or without that commit)."""
    checkout = toplevel / entry.path
    if not (checkout / ".git").exists():
        return None
    commit, _error = resolve_commit(checkout, entry.sha)
    if commit is None:
        return None
    inner = f"{entry.path}/"
    nested = frozenset(p.removeprefix(inner) for p in left_out if p.startswith(inner))
    return export_tree(checkout, commit, destination / entry.path, nested)


def committed_paths(
    toplevel: Path, commit: str, paths: Sequence[str]
) -> tuple[list[str] | None, str | None]:
    """Which of ``paths`` (relative to ``toplevel``) are files at ``commit``."""
    text, error = run_git_text(toplevel, ["ls-tree", "-z", "--name-only", commit, "--", *paths])
    if text is None:
        return None, error
    return [path for path in text.split("\0") if path != ""], None


def export_paths(
    toplevel: Path, commit: str, paths: Sequence[str], destination: Path
) -> str | None:
    """Extract the files ``paths`` (each present at ``commit``) into ``destination``."""
    command = ["archive", "--format=tar", "--end-of-options", commit, *paths]
    error = _extract(run_git(toplevel, command, NO_INPUT), destination)
    if error is not None:
        return error
    entries, error = tree_entries(toplevel, commit, paths)
    if entries is None:
        return error
    return _write_missing(toplevel, entries, destination)


@dataclass(frozen=True)
class Commit:
    sha: str
    committer_date: str
    author_date: str
    author: str
    paths: tuple[str, ...]  # root-relative POSIX paths of files the commit touched under root


def parse_log(text: str, prefix: str) -> list[Commit]:
    commits: list[Commit] = []
    for record in text.split(RECORD_SEPARATOR):
        if record.strip() == "":
            continue
        lines = record.split("\n")
        sha, committer_date, author_date, author = lines[0].split(FIELD_SEPARATOR)
        paths: list[str] = []
        for line in lines[1:]:
            if line == "":
                continue
            if not line.startswith(prefix):
                continue
            paths.append(line[len(prefix) :])
        commits.append(
            Commit(
                sha=sha,
                committer_date=canonical_iso(committer_date),
                author_date=canonical_iso(author_date),
                author=author,
                paths=tuple(sorted(set(paths))),
            )
        )
    return commits


def log_since(
    root: Path, commit: str, since: datetime, prefix: str
) -> tuple[list[Commit] | None, str | None]:
    """Commits reachable from ``commit`` that touch files under ``root`` and are not older
    than ``since`` (committer date). Renames are not followed (``--no-renames``); merge
    commits list no files and so count for nothing."""
    text, error = run_git_text(
        root,
        [
            "log",
            "--no-renames",
            f"--since={since.isoformat()}",
            f"--format={RECORD_SEPARATOR}%H{FIELD_SEPARATOR}%cI{FIELD_SEPARATOR}%aI"
            f"{FIELD_SEPARATOR}%aE",
            "--name-only",
            "--end-of-options",
            commit,
            "--",
            ".",
        ],
    )
    if text is None:
        return None, error
    kept = [c for c in parse_log(text, prefix) if datetime.fromisoformat(c.committer_date) >= since]
    return kept, None
