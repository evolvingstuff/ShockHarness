"""Ways a change could get past ShockHarness without a finding, each closed (audit of
2026-12-24): code moved to where no rule looks, files git left out of the export, a crash
in a hook, a deleted configuration, an unparseable edit, a write committed at once.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from shockharness import cli, hook_stop
from shockharness.analysis import CACHE_BYPASSED, AnalysisOptions
from shockharness.api import analyze_paths
from shockharness.cli import main
from shockharness.config import load_config
from shockharness.gating.diff import DiffReport, diff_revisions

NEEDS_LINKS = pytest.mark.skipif(
    os.name == "nt", reason="symlink creation needs privileges on Windows"
)
OPTIONS = AnalysisOptions(inline_suppressions=True, cache=CACHE_BYPASSED)
CLEAN = "def f(x):\n    return x\n"
VIOLATION = "def f(x=3):\n    return x\n"  # DEF001 and MAGIC001: errors
# Long enough for git to see a rename.
BODY = "".join(f"def f{name}(x):\n    return x\n\n\n" for name in "abcdefgh")
BAD_BODY = BODY + VIOLATION


def git(root: Path, *args: str) -> str:
    identity = ["-c", "user.email=agent@example.com", "-c", "user.name=agent"]
    local = ["-c", "protocol.file.allow=always"]
    done = subprocess.run(
        ["git", *identity, *local, *args], cwd=root, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def put(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "change")
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repository(empty_root: Path) -> Path:
    git(empty_root, "init", "-q")
    put(empty_root, ".gitignore", ".shockharness-cache/\n")
    put(empty_root, "src/app.py", BAD_BODY)
    put(empty_root, "tests/test_app.py", "from src.app import fa\n\n\n" + BODY)
    commit(empty_root)
    return empty_root


def gate(root: Path, base: str) -> DiffReport:
    return diff_revisions(root, base, "HEAD", load_config(root, None), OPTIONS)


def new(diff: DiffReport, rule: str) -> list[tuple[str, str, str]]:
    return [
        (e.finding.path, e.finding.severity, e.finding.message)
        for e in diff.findings
        if e.status == "new" and e.finding.rule_id == rule
    ]


# -- code moved to where no rule looks --------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new_path"),
    [
        ("src/app.py", "src/generated/app.py"),
        ("src/app.py", "src/app.py.txt"),
        ("tests/test_app.py", "tests/build/test_app.py"),
        ("tests/test_app.py", "tests/test_app.py.disabled"),
    ],
)
def test_a_file_moved_out_of_analysis_fails_the_gate(
    repository: Path, old: str, new_path: str
) -> None:
    base = git(repository, "rev-parse", "HEAD")
    (repository / new_path).parent.mkdir(exist_ok=True)
    git(repository, "mv", old, new_path)
    commit(repository)
    diff = gate(repository, base)
    [(path, severity, message)] = [f for f in new(diff, "VERIFY003") if f[1] == "error"]
    assert (path, severity) == (old, "error")
    assert f"moved to {new_path}, which is not analyzed" in message
    assert diff.gate.status == "fail"


def test_the_stop_hook_sees_a_plain_move_before_it_is_committed(
    repository: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert hook(repository, monkeypatch, "session-start", {}) == 0
    (repository / "src/generated").mkdir()
    (repository / "src/app.py").rename(repository / "src/generated/app.py")
    before = git(repository, "status", "--porcelain", "--untracked-files=all")
    assert hook(repository, monkeypatch, "stop", {"stop_hook_active": False}) == 2
    assert "moved to src/generated/app.py, which is not analyzed" in capsys.readouterr().err
    assert git(repository, "status", "--porcelain", "--untracked-files=all") == before


@NEEDS_LINKS
def test_a_file_replaced_by_a_link_fails_the_gate(repository: Path) -> None:
    base = git(repository, "rev-parse", "HEAD")
    put(repository, "impl/app.txt", BAD_BODY)
    (repository / "src/app.py").unlink()
    (repository / "src/app.py").symlink_to("../impl/app.txt")
    commit(repository)
    found = new(gate(repository, base), "VERIFY003")
    assert [f[0] for f in found] == ["src/app.py"]
    assert "is now a symbolic link" in found[0][2]


@pytest.mark.parametrize(
    ("folder", "role"), [("docs", "docs"), ("src/vendor", "vendor"), ("tests", "test")]
)
def test_production_code_moved_under_another_role_is_reported(
    repository: Path, folder: str, role: str
) -> None:
    base = git(repository, "rev-parse", "HEAD")
    (repository / folder).mkdir(exist_ok=True)
    git(repository, "mv", "src/app.py", f"{folder}/app.py")
    commit(repository)
    [(path, _, message)] = new(gate(repository, base), "VERIFY003")
    assert path == f"{folder}/app.py"
    assert f"is now classified as a {role} file" in message


def test_an_ordinary_move_and_a_deletion_are_not_reported(repository: Path) -> None:
    base = git(repository, "rev-parse", "HEAD")
    git(repository, "mv", "src/app.py", "src/core.py")
    git(repository, "rm", "-q", "tests/test_app.py")
    commit(repository)
    assert new(gate(repository, base), "VERIFY003") == []


def test_new_source_that_is_not_analyzed_is_shown_to_the_reviewer(repository: Path) -> None:
    base = git(repository, "rev-parse", "HEAD")
    put(repository, "src/build/new.py", VIOLATION)
    put(repository, "src/types.d.ts", "export type A = string;\n")
    commit(repository)
    diff = gate(repository, base)
    [(path, severity, message)] = new(diff, "VERIFY003")
    assert (path, severity) == ("src/build/new.py", "review")
    assert "1 source file(s) added" in message
    assert diff.gate.status == "pass"


# -- what the export of a revision holds ------------------------------------------------


def test_export_ignore_does_not_hide_a_file_from_the_gate(repository: Path) -> None:
    base = git(repository, "rev-parse", "HEAD")
    put(repository, ".gitattributes", "src/hidden.py export-ignore\n*.toml export-ignore\n")
    put(repository, "src/hidden.py", VIOLATION)
    put(repository, "src/empty.py", "")
    commit(repository)
    diff = gate(repository, base)
    assert [f[0] for f in new(diff, "DEF001")] == ["src/hidden.py"]


@NEEDS_LINKS
def test_a_link_out_of_the_repository_does_not_crash_the_gate(
    repository: Path, tmp_path: Path
) -> None:
    base = git(repository, "rev-parse", "HEAD")
    (repository / "absolute.py").symlink_to(tmp_path / "elsewhere.py")
    (repository / "src/outside.py").symlink_to("../../elsewhere.py")
    (repository / "src/inside.py").symlink_to("app.py")
    put(repository, "src/bad.py", VIOLATION)
    commit(repository)
    diff = gate(repository, base)
    assert [f[0] for f in new(diff, "DEF001")] == ["src/bad.py"]
    assert diff.head.to_json_dict()["not_exported"] == {
        "links": ["absolute.py", "src/outside.py"],
        "submodules": [],
    }


@pytest.fixture
def with_submodule(repository: Path, tmp_path: Path) -> Path:
    library = tmp_path / "library"
    library.mkdir()
    git(library, "init", "-q")
    put(library, "lib.py", CLEAN)
    commit(library)
    git(repository, "submodule", "add", "-q", str(library), "lib")
    commit(repository)
    return repository


def test_a_submodule_is_part_of_the_revision(with_submodule: Path) -> None:
    base = git(with_submodule, "rev-parse", "HEAD")
    put(with_submodule, "lib/lib.py", VIOLATION)
    commit(with_submodule / "lib")
    commit(with_submodule)
    diff = gate(with_submodule, base)
    assert [f[0] for f in new(diff, "DEF001")] == ["lib/lib.py"]


def test_a_submodule_this_clone_does_not_have_is_named(
    with_submodule: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(with_submodule), str(clone))
    code = main(["gate", "--root", str(clone), "--base", "HEAD~1", "--head", "HEAD"])
    assert code == 0
    assert "1 submodule(s) not analyzed" in capsys.readouterr().out


# -- crashes ----------------------------------------------------------------------------

BRANCHES = 1500  # above Python's recursion limit
CHAINS = {
    "a.py": (
        "def f(x):\n    if x == 0:\n        return 0\n",
        "    elif x == {i}:\n        return {i}\n",
        "",
    ),
    "a.js": (
        "export function f(x) {\n  if (x === 0) { return 0; }\n",
        "  else if (x === {i}) {{ return {i}; }}\n",
        "}\n",
    ),
    "a.cs": (
        "public class A { public int F(int x) {\n  if (x == 0) { return 0; }\n",
        "  else if (x == {i}) {{ return {i}; }}\n",
        "  return 1; } }\n",
    ),
    "a.rs": (
        "fn f(x: i32) -> i32 {\n  if x == 0 { 0 }\n",
        "  else if x == {i} {{ {i} }}\n",
        "  else { 1 } }\n",
    ),
}


@pytest.mark.parametrize("name", CHAINS)
def test_a_long_else_if_chain_is_analyzed(name: str, empty_root: Path) -> None:
    start, branch, end = CHAINS[name]
    chain = "".join(branch.format(i=i) for i in range(1, BRANCHES))
    put(empty_root, name, start + chain + end)
    put(empty_root, ".shockharness.toml", f'[tool.shockharness]\ninclude = ["{name}"]\n')
    report = analyze_paths([empty_root], empty_root, load_config(empty_root, None), OPTIONS)
    assert [f.status for f in report.files] == ["analyzed"]
    [complexity] = [f for f in report.findings if f.rule_id == "CPLX001"]
    assert f"is {BRANCHES + 1}," in complexity.message


def hook(root: Path, monkeypatch: pytest.MonkeyPatch, event: str, data: dict[str, object]) -> int:
    monkeypatch.setattr(cli, "read_stdin", lambda: json.dumps({"session_id": "s1", **data}))
    return main(["hook", "claude-code", event, "--root", str(root)])


def crash(*_args: object) -> None:
    raise RecursionError("too deep")


def test_a_crashed_stop_hook_blocks_once_then_tells_the_user(
    repository: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert hook(repository, monkeypatch, "session-start", {}) == 0
    put(repository, "src/new.py", CLEAN)
    monkeypatch.setattr(hook_stop, "diff_working_tree", crash)
    assert hook(repository, monkeypatch, "stop", {"stop_hook_active": False}) == 2
    assert "RecursionError: too deep" in capsys.readouterr().err
    assert hook(repository, monkeypatch, "stop", {"stop_hook_active": True}) == 1
    # A new turn is checked, and blocked, again.
    assert hook(repository, monkeypatch, "stop", {"stop_hook_active": False}) == 2


def test_a_stop_hook_that_cannot_load_its_configuration_blocks_once(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_load_config", crash)
    assert hook(repository, monkeypatch, "stop", {"stop_hook_active": False}) == 2
    assert hook(repository, monkeypatch, "stop", {"stop_hook_active": True}) == 1


def test_a_crashed_edit_hook_reaches_the_agent(
    repository: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "run_post_edit", crash)
    assert hook(repository, monkeypatch, "post-edit", {}) == 2
    assert "this edit was not checked: RecursionError" in capsys.readouterr().err


# -- the hooks --------------------------------------------------------------------------


def edit(path: Path) -> dict[str, object]:
    return {"tool_name": "Edit", "tool_input": {"file_path": str(path)}}


SHELL: dict[str, object] = {"tool_name": "Bash", "tool_input": {"command": "x"}}


def test_an_edit_that_cannot_be_parsed_is_fed_back(
    repository: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = put(repository, "src/broken.py", "def f(:\n")
    assert hook(repository, monkeypatch, "post-edit", edit(broken)) == 2
    assert "src/broken.py could not be analyzed after this edit" in capsys.readouterr().err


def test_a_file_written_and_committed_in_one_command_is_checked(
    repository: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert hook(repository, monkeypatch, "session-start", {}) == 0
    put(repository, "src/quick.py", VIOLATION)
    commit(repository)
    assert hook(repository, monkeypatch, "post-edit", SHELL) == 2
    assert "src/quick.py" in capsys.readouterr().err
    assert hook(repository, monkeypatch, "post-edit", SHELL) == 0  # told once


def test_commits_a_pull_brought_in_are_not_the_agents(
    repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(repository), str(clone))
    assert hook(clone, monkeypatch, "session-start", {}) == 0
    put(repository, "src/theirs.py", VIOLATION)
    commit(repository)
    git(clone, "pull", "-q", "--ff-only")
    assert (clone / "src/theirs.py").is_file()
    assert hook(clone, monkeypatch, "post-edit", SHELL) == 0


def test_a_shell_edit_inside_a_submodule_is_checked(
    with_submodule: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git(with_submodule, "config", "-f", ".gitmodules", "submodule.lib.ignore", "all")
    put(with_submodule, "lib/lib.py", VIOLATION)
    assert hook(with_submodule, monkeypatch, "post-edit", SHELL) == 2
    assert "lib/lib.py" in capsys.readouterr().err


def test_the_stop_hook_sees_a_second_change_inside_a_submodule(
    with_submodule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert hook(with_submodule, monkeypatch, "session-start", {}) == 0
    put(with_submodule, "lib/lib.py", CLEAN + "\n")
    assert hook(with_submodule, monkeypatch, "stop", {"stop_hook_active": False}) == 0
    put(with_submodule, "lib/lib.py", VIOLATION)
    assert hook(with_submodule, monkeypatch, "stop", {"stop_hook_active": False}) == 2


# -- a deleted configuration ------------------------------------------------------------

TIGHT = (
    '[tool.shockharness]\ninclude = ["**/*.py", "**/*.cs"]\n'
    '[tool.shockharness.rules.defaults]\ntruthiness_fallbacks = "forbid"\n'
)


def test_deleting_the_configuration_is_reported_by_check_and_the_edit_hook(
    repository: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = put(repository, ".shockharness.toml", TIGHT)
    git(repository, "rm", "-q", "--cached", "src/app.py")
    (repository / "src/app.py").unlink()
    commit(repository)
    config.unlink()
    assert main(["check", str(repository), "--root", str(repository)]) == 1
    shown = capsys.readouterr().out
    assert ".shockharness.toml is gone, so rules.defaults.truthiness_fallbacks" in shown
    assert "**/*.cs" in shown
    assert hook(repository, monkeypatch, "post-edit", SHELL) == 2
    assert hook(repository, monkeypatch, "post-edit", SHELL) == 0  # told once
    put(repository, ".shockharness.toml", TIGHT)
    assert hook(repository, monkeypatch, "post-edit", SHELL) == 0
    config.unlink()
    assert hook(repository, monkeypatch, "post-edit", SHELL) == 2


def test_a_project_that_never_had_a_configuration_is_not_told_so(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert hook(repository, monkeypatch, "post-edit", SHELL) == 0
