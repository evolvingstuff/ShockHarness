"""Regression checks for discovery, baselines and revision gates."""

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from shockharness.analysis import CACHE_BYPASSED, AnalysisOptions
from shockharness.api import analyze_paths, apply_baseline, evaluate_gate, load_config
from shockharness.gating.baseline import build_baseline


def config(root: Path, settings: str) -> None:
    (root / ".shockharness.toml").write_text("[tool.shockharness]\n" + settings, encoding="utf-8")


def commit(root: Path) -> None:
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Review",
                "-c",
                "user.email=test@example.com",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.hooksPath=" + os.devnull,
                *args,
            ],
            cwd=root,
            check=True,
        )


def run(root: Path, *args: str):
    return subprocess.run(
        [sys.executable, "-m", "shockharness", *args, "--format", "json"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def gate(root: Path):
    return run(root, "gate", "--base", "HEAD~1", "--head", "HEAD")


def test_unowned_files_survive_cache_initialization(tmp_path):
    config(tmp_path, '[tool.shockharness.cache]\ndirectory="data"\n')
    marker = tmp_path / "data/entries/2026/notes.txt"
    marker.parent.mkdir(parents=True)
    index = tmp_path / "data/index.json"
    original = {marker: b"project data", index: b'{"original":true}'}
    for path, data in original.items():
        path.write_bytes(data)
    (tmp_path / "a.py").write_text("x = 1\n")
    result = run(tmp_path, "check", ".")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["coverage"]["cache"]["errors"] > 0
    assert {p: p.read_bytes() if p.exists() else None for p in original} == original


def test_disabled_cache_cannot_hide_a_source_directory(tmp_path):
    config(tmp_path, '[tool.shockharness.cache]\ndirectory="src"\nenabled=false\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 2\n")
    result = run(tmp_path, "check", ".", "--no-cache")
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["coverage"]["files_analyzed"] == 1


@contextmanager
def unreadable(folder, mode):
    try:
        folder.chmod(0)
        yield
    finally:
        folder.chmod(mode)


@pytest.mark.skipif(os.name == "nt", reason="Uses POSIX directory permissions")
def test_unreadable_directory_is_visible(tmp_path):
    folder = tmp_path / "pkg"
    folder.mkdir()
    (folder / "app.py").write_text("x = 2\n")
    assert run(tmp_path, "check", ".", "--no-cache").returncode == 1
    mode = folder.stat().st_mode
    with unreadable(folder, mode):
        if os.access(folder, os.R_OK):
            pytest.skip("Process can read mode-zero directories")
        result = run(tmp_path, "check", ".", "--no-cache")
    assert result.returncode == 2 and "pkg" in result.stderr


@pytest.mark.parametrize("committed", [False, True])
def test_switch_to_warn_cannot_approve_itself(tmp_path, committed):
    prefix = "[tool.shockharness.gates]\n"
    config(tmp_path, prefix + 'new_hard_violations = "fail"\n')
    (tmp_path / "app.py").write_text("x = 1\n")
    commit(tmp_path)
    config(tmp_path, prefix + 'new_hard_violations = "warn"\n')
    if committed:
        commit(tmp_path)
        result = gate(tmp_path)
    else:
        result = run(tmp_path, "check", ".", "--no-cache")
    report = json.loads(result.stdout)
    assert any(f["rule_id"] == "VERIFY003" and f["severity"] == "error" for f in report["findings"])
    assert result.returncode == 1, report["gate"]["reasons"]


@pytest.mark.parametrize("kind", ["long", "multiline"])
def test_changed_construct_is_new(tmp_path, kind):
    for value in ("2", "3"):
        if kind == "long":
            source = 'result = process("' + "x" * 120 + '", ' + value + ")\n"
        else:
            source = (
                'def f(data):\n    return data.get(\n        "name",\n        "'
                + value
                + '",\n    )\n'
            )
        (tmp_path / "app.py").write_text(source)
        commit(tmp_path)
    result = gate(tmp_path)
    report = json.loads(result.stdout)
    assert report["summary"]["new"] == 1, report["summary"]
    assert report["summary"]["fixed"] == 1
    if kind == "long":
        assert result.returncode == 1


def test_revision_gate_sees_removed_predicate(tmp_path):
    config(
        tmp_path,
        """[tool.shockharness.rules.property_contracts]
enabled = true
runtime_module = ["app/contracts.py"]
runtime_mode_required = "verify"
registration_module = "app.predicates"
[tool.shockharness.rules.property_contracts.severities]
PROP005 = "error"
[[tool.shockharness.rules.property_contracts.properties]]
name = "redacted"
description = "text with addresses masked"
producers = ["app.text.redact"]
runtime = "verify"
""",
    )
    (tmp_path / "app").mkdir()
    (tmp_path / "app/__init__.py").touch()
    (tmp_path / "app/text.py").write_text(
        "from app.contracts import produces\n"
        'def redact(text):\n    return produces(text, "redacted")\n'
    )
    reg = tmp_path / "app/predicates.py"
    imports = "from app.contracts import register\n"
    reg.write_text(imports + 'register("redacted", lambda text: "@" not in text, "no addresses")\n')
    commit(tmp_path)
    assert run(tmp_path, "check", ".", "--no-cache").returncode == 0
    reg.write_text(imports)
    commit(tmp_path)
    check = run(tmp_path, "check", ".", "--no-cache")
    assert check.returncode == 1 and "PROP005" in check.stdout
    diff = gate(tmp_path)
    assert diff.returncode == 1, diff.stderr
    assert [(f["rule_id"], f["status"]) for f in json.loads(diff.stdout)["findings"]] == [
        ("PROP005", "new")
    ]


@pytest.mark.parametrize("replacement", ["none", "empty"])
def test_reevaluation_drops_previous_baseline(tmp_path, replacement):
    (tmp_path / "app.py").write_text("x = 2\n")
    settings = load_config(tmp_path, None)
    report = analyze_paths([tmp_path], tmp_path, settings, AnalysisOptions(True, CACHE_BYPASSED))
    assert report.gate.status == "fail"
    baseline = build_baseline(report.findings, report.tool_version, settings.digest)
    marked = apply_baseline(report, baseline, settings)
    assert marked.gate.status == "pass"
    other = (
        None if replacement == "none" else build_baseline([], report.tool_version, settings.digest)
    )
    verdict = evaluate_gate(marked, other, settings)
    assert verdict == evaluate_gate(report, other, settings)


def test_accepted_warn_stays_advisory_and_only_pending_weakening_is_blocked(tmp_path):
    config(tmp_path, '[tool.shockharness.gates]\nnew_hard_violations = "warn"\n')
    (tmp_path / "app.py").write_text("x = 2\n")
    commit(tmp_path)
    result = run(tmp_path, "check", ".", "--no-cache")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["gate"]["new_hard_violations"] == 1


def test_pending_looser_parse_policy_cannot_mask_errors(tmp_path):
    config(tmp_path, 'parse_errors = "fail"\n')
    (tmp_path / "app.py").write_text("x = 1\n")
    commit(tmp_path)
    config(tmp_path, 'parse_errors = "warn"\n')
    (tmp_path / "app.py").write_text("def (\n")
    result = run(tmp_path, "check", ".", "--no-cache")
    assert result.returncode == 3, result.stderr
    report = json.loads(result.stdout)
    assert report["analysis_status"] == "failed"
    assert any("accepted policy keeps parse_errors" in note for note in report["config"]["notes"])
    commit(tmp_path)
    assert gate(tmp_path).returncode == 3


def test_unused_boundary_appears_in_both_checks_and_uses_exported_sources(tmp_path):
    config(
        tmp_path,
        """
[[tool.shockharness.rules.exceptions.boundaries]]
path = "app.py"
language = "python"
exception = "OSError"
reason = "Reading local files"
""",
    )
    original = (
        "def read(path):\n    try:\n        return path.read_bytes()\n"
        "    except OSError:\n        raise\n"
    )
    source = tmp_path / "app.py"
    source.write_text(original)
    commit(tmp_path)
    source.write_text("def read(path):\n    return path.read_bytes()\n")
    commit(tmp_path)
    check = json.loads(run(tmp_path, "check", ".", "--no-cache").stdout)
    source.write_text(original)
    revision = json.loads(gate(tmp_path).stdout)
    found = [f for f in revision["findings"] if f["rule_id"] == "EXC005"]
    assert [f["status"] for f in found] == ["new"]
    assert [f["fingerprint"] for f in check["findings"] if f["rule_id"] == "EXC005"] == [
        found[0]["fingerprint"]
    ]
