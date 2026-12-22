"""Failures at the filesystem, parser and git boundaries must have visible outcomes."""

import errno
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path

import pytest

from shockharness.analysis import CACHE_CONFIGURED, AnalysisOptions
from shockharness.api import analyze_paths, load_config
from shockharness.cache.store import INDEX_FILENAME, PARSER_PACKAGES, open_cache
from shockharness.discovery import discover
from shockharness.errors import UsageError
from shockharness.gating.diff import diff_revisions
from shockharness.output.json import render
from tests.conftest import without_cache_block

OPTIONS = AnalysisOptions(True, CACHE_CONFIGURED)


def scan(root):
    return analyze_paths([root], root, load_config(root, None), OPTIONS)


def test_disappearing_source_after_discovery(tmp_path, monkeypatch):
    source = tmp_path / "file.py"
    source.write_text("x = 2\n")
    original = Path.read_bytes

    def read_bytes(path):
        if path == source:
            raise FileNotFoundError("removed between discovery and read")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    report = scan(tmp_path)
    assert report.gate.exit_code == 3
    assert report.files[0].status == "read_error"
    assert "removed between" in report.files[0].error


def test_walk_failure_always_names_directory(tmp_path, monkeypatch):
    folder = tmp_path / "unreadable"
    folder.mkdir()
    original = os.scandir

    def scandir(path):
        if path == folder or path == str(folder):
            raise PermissionError(errno.EACCES, "injected failure", str(folder))
        return original(path)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(UsageError, match="unreadable"):
        scan(tmp_path)


def test_disk_full_preserves_old_entry_and_reports_miss(tmp_path, monkeypatch):
    source = tmp_path / "file.py"
    source.write_text("x = 1\n")
    assert scan(tmp_path).gate.exit_code == 0
    entries = tmp_path / ".shockharness-cache/entries"
    (entry,) = entries.rglob("*.json")
    original = entry.read_bytes()
    source.write_text("x = 2\n")

    def disk_full(temporary, destination):
        raise OSError(errno.ENOSPC, "disk full")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", disk_full)
        report = scan(tmp_path)
    assert report.gate.exit_code == 1
    assert report.coverage["cache"]["errors"] == 1
    assert "disk full" in report.coverage["cache"]["problems"][0]
    assert entry.read_bytes() == original
    assert list(entry.parent.iterdir()) == [entry]
    assert scan(tmp_path).gate.exit_code == 1


@pytest.mark.parametrize("package", PARSER_PACKAGES)
def test_changing_each_parser_version_invalidates_cache(tmp_path, monkeypatch, package):
    (tmp_path / "main.ts").write_text("const n: number = 2;\n")
    scan(tmp_path)
    assert scan(tmp_path).coverage["cache"]["hits"] == 1
    original = metadata.version

    def changed(name):
        if name == package:
            return "changed"
        return original(name)

    monkeypatch.setattr(metadata, "version", changed)
    report = scan(tmp_path)
    assert report.coverage["cache"]["invalidated"] == 1
    assert report.coverage["cache"]["hits"] == 0


@pytest.mark.skipif(os.name == "nt", reason="Symlinks require Windows privileges")
@pytest.mark.parametrize("link", ["entries", "index.json", "CACHEDIR.TAG"])
def test_linked_cache_components_are_left_alone(tmp_path, link):
    cache = open_cache(tmp_path, load_config(tmp_path, None))
    target = tmp_path / "unrelated"
    target.mkdir()
    path = cache.directory / link
    if path.exists():
        path.unlink()
    path.symlink_to(target, target_is_directory=True)
    (tmp_path / "main.py").write_text("x = 2\n")
    report = scan(tmp_path)
    assert report.gate.exit_code == 1
    assert report.coverage["cache"]["errors"] > 0
    assert path.is_symlink()
    assert list(target.iterdir()) == []


def test_rebuild_does_not_delete_foreign_files_or_hide_sources(tmp_path):
    cache = open_cache(tmp_path, load_config(tmp_path, None))
    folder = cache.directory / "entries/ab"
    folder.mkdir(parents=True)
    marker = folder / "notes.txt"
    marker.write_bytes(b"keep")
    (folder / "code.py").write_text("x = 2\n")
    (cache.directory / INDEX_FILENAME).write_bytes(b"broken")
    report = scan(tmp_path)
    assert report.gate.exit_code == 1
    assert marker.read_bytes() == b"keep"
    assert report.coverage["cache"]["errors"] == 1


def test_git_unavailable_is_a_usage_error(tmp_path, monkeypatch):
    def missing_git(*args, **kwargs):
        raise FileNotFoundError("git unavailable")

    monkeypatch.setattr(subprocess, "run", missing_git)
    with pytest.raises(UsageError, match="git unavailable"):
        diff_revisions(tmp_path, "HEAD~1", "HEAD", load_config(tmp_path, None), OPTIONS)


def test_processes_share_cache_across_hash_seeds(tmp_path):
    (tmp_path / "é💡.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    (tmp_path / "module.js").write_text("function f() { return 3; }\n")

    def check(seed):
        run = subprocess.run(
            [sys.executable, "-m", "shockharness", "check", ".", "--format", "json"],
            cwd=tmp_path,
            env={**os.environ, "PYTHONHASHSEED": str(seed)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert run.returncode == 1, run.stderr
        return without_cache_block(run.stdout)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(check, [1, 2, 3]))
    warm = scan(tmp_path)
    assert warm.coverage["cache"]["hits"] == 2
    for result in results:
        assert json.loads(result)["findings"] == json.loads(render(warm))["findings"]
    assert len(set(results)) == 1


def test_a_cache_created_during_discovery_is_not_counted(tmp_path, monkeypatch):
    """Another run may create the cache while this one lists the files: its files are the
    cache's all the same, not project files of an unsupported type."""
    (tmp_path / "file.py").write_text("x = 2\n")
    config = load_config(tmp_path, None)
    alone = discover(tmp_path, [tmp_path], config)
    original = os.walk

    def walk(*args, **kwargs):
        open_cache(tmp_path, config)
        return original(*args, **kwargs)

    monkeypatch.setattr(os, "walk", walk)
    assert discover(tmp_path, [tmp_path], config) == alone
    assert (tmp_path / ".shockharness-cache" / INDEX_FILENAME).is_file()
