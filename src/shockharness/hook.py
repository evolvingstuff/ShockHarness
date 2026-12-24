"""Edit-time feedback for coding agents: ``shockharness hook claude-code post-edit``.

A Claude Code ``PostToolUse`` hook (matcher ``Edit|Write|MultiEdit``) pipes the tool call
as JSON on stdin; the edited file is ``tool_input.file_path``. The file is analyzed under
the project's configuration (with the cache, so a hook run costs one file), and its
findings at or above ``--fail-on`` are written to stderr with exit 2, which Claude Code
shows to the agent while the edit is still in its context. A clean file, a file outside
the project, a file that is not source (``pyproject.toml``, ``README.md``) or one the
configuration does not include exits 0 and prints nothing.

Only the edited file is analyzed: the cross-file rules see that file alone, so the gate
(``check`` or ``gate`` in CI) stays the authority.

Whatever the tool, the project's ShockHarness configuration file is checked too: when its
content changed since the hook last saw it, every rule it switches off since the accepted
configuration (VERIFY003, spec 21.1 decision 35) and every key that tries to loosen the
``--policy`` file is fed back, so an agent hears at once that switching a rule off is the
user's decision.

When the project's installed skills are behind the installed ShockHarness (``skills
update`` would change them), the hook says so once per upgrade, with the command: the state
remembers, per agent, the versions it last told the agent about.

The first run of a session also records the commit ``HEAD`` is at, the base the
finish-time gate (``hook_stop``) compares the session's change against when no
``session-start`` hook recorded it.
"""

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shockharness.analysis import AnalysisOptions
from shockharness.api import analyze_paths
from shockharness.cache.store import cache_settings
from shockharness.config import SUPPORTED_EXTENSIONS, TIER_CLI, EffectiveConfig
from shockharness.constants import HOOK_FEEDBACK
from shockharness.findings import Finding
from shockharness.history.git import locate_repository, resolve_commit, run_git_text
from shockharness.hook_state import HookStore
from shockharness.output.text import finding_lines
from shockharness.rules.accepted_policy import accepted_policy
from shockharness.rules.policy_integrity import USER_TIERS, policy_attempt_findings
from shockharness.rules.registry import VERIFICATION_SECTION
from shockharness.skills.freshness import skills_drift

AGENT_CLAUDE_CODE = "claude-code"
HOOK_AGENTS = (AGENT_CLAUDE_CODE,)
EVENT_POST_EDIT = "post-edit"
EVENT_STOP = "stop"
EVENT_SESSION_START = "session-start"
HOOK_EVENTS = (EVENT_POST_EDIT, EVENT_STOP, EVENT_SESSION_START)
SESSION_ID = "session_id"
# A state key per session: the commit HEAD was at when the session started.
BASE_PREFIX = "session-base:"
TOOL_INPUT = "tool_input"
TOOL_NAME = "tool_name"
FILE_PATH = "file_path"
# Tools whose input names the file they changed; every other tool (Bash) may change any
# file, so the files git shows as changed are checked instead.
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit"})
# (A project's ``submodule.<name>.ignore`` setting must not hide a submodule's edits.)
GIT_STATUS = (
    "status",
    "--porcelain=v1",
    "-z",
    "--no-renames",
    "--untracked-files=all",
    "--ignore-submodules=none",
)
GIT_ENTRY = ".git"  # a directory in a repository, a file in a submodule
GIT_NUL = "\0"
# A porcelain v1 entry is "XY PATH": two status letters, a space, the path.
GIT_STATUS_WIDTH = 2  # the two status letters "XY" (git status --porcelain=v1)
GIT_DELETED = "D"
# Claude Code's hook protocol: 0 lets the agent go on, HOOK_FEEDBACK (2) feeds stderr
# back to it, any other code is a notice to the user that the agent does not act on.
HOOK_CLEAN = 0
HOOK_NOTICE = 1
# --fail-on: the severities that are fed back, from the most severe.
SEVERITY_ORDER = ("error", "warning", "review")


@dataclass(frozen=True)
class HookResult:
    exit_code: int
    message: str


@dataclass(frozen=True)
class HookEvent:
    """The hook's stdin: the parsed JSON, or why it is not JSON."""

    value: Any
    problem: str


def parse_event(event_text: str) -> HookEvent:
    try:
        value = json.loads(event_text)
    except json.JSONDecodeError as error:
        return HookEvent(None, f"shockharness hook: the hook input is not JSON ({error.msg})")
    return HookEvent(value, "")


def edited_path(event: Any) -> str | None:
    """The file a Claude Code Edit / Write / MultiEdit call changed; None for a tool call
    without one."""
    if not isinstance(event, Mapping) or TOOL_INPUT not in event:
        return None
    tool_input = event[TOOL_INPUT]
    if not isinstance(tool_input, Mapping) or FILE_PATH not in tool_input:
        return None
    path = tool_input[FILE_PATH]
    if not isinstance(path, str) or path == "":
        return None
    return path


def session_of(event: Any) -> str:
    """The event's ``session_id``; "" for an event without one."""
    if not isinstance(event, Mapping) or SESSION_ID not in event:
        return ""
    return str(event[SESSION_ID])


def remembered_base(root: Path, event: Any, state: Mapping[str, str]) -> dict[str, str]:
    """``{key: HEAD's commit}`` for a session no hook run has recorded yet; nothing when
    it has a base, or the project has no commit."""
    key = BASE_PREFIX + session_of(event)
    if key in state:
        return {}
    commit, _error = resolve_commit(root, "HEAD")
    if commit is None:
        return {}
    return {key: commit}


def _within(path: Path, root: Path) -> Path | None:
    """``path`` relative to ``root``, or None when it lies outside."""
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        return None
    return resolved.relative_to(root.resolve())


def _fed_back(findings: Sequence[Finding], fail_on: str) -> list[Finding]:
    severities = SEVERITY_ORDER[: SEVERITY_ORDER.index(fail_on) + 1]
    return [f for f in findings if f.severity in severities and f.suppression is None]


def _message(relative: str, findings: Sequence[Finding]) -> str:
    lines = [
        f"shockharness: {len(findings)} finding(s) in {relative} after this edit; "
        "fix them now, the intended way (the skills say how); do not suppress, skip or "
        "loosen the configuration to get past them:"
    ]
    lines.extend(finding_lines(findings))
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class Candidates:
    """The source files a tool call may have changed (relative to the root), and why
    there are none when there are none."""

    files: tuple[str, ...]
    note: str


def _source(path: Path, root: Path) -> str | None:
    relative = _within(path, root)
    if relative is None or relative.suffix not in SUPPORTED_EXTENSIONS:
        return None  # outside the project, or not a source file
    return relative.as_posix()


def _edited_files(event: Any, root: Path) -> Candidates:
    path = edited_path(event)
    if path is None:
        return Candidates((), "the edit names no file")
    relative = _source(Path(path), root)
    if relative is None:
        return Candidates((), "not a source file of the project")
    return Candidates((relative,), "")


def _status_paths(text: str) -> list[str]:
    """Paths of ``git status --porcelain=v1 -z --no-renames`` entries not deleted."""
    found: list[str] = []
    for entry in text.split(GIT_NUL):
        status, path = entry[:GIT_STATUS_WIDTH], entry[GIT_STATUS_WIDTH + 1 :]
        if path != "" and GIT_DELETED not in status:
            found.append(path)
    return found


def _uncommitted(root: Path) -> tuple[list[Path] | None, str]:
    """The files git shows as modified, added or untracked under ``root``, a submodule's
    own included; None with git's error."""
    location, error = locate_repository(root)
    if location is None:
        return None, str(error)
    text, error = run_git_text(root, [*GIT_STATUS, "--", "."])
    if text is None:
        return None, str(error)
    found: list[Path] = []
    for name in _status_paths(text):
        path = location.toplevel / name
        if not path.is_dir() or path.is_symlink():
            found.append(path)
            continue
        inside: list[Path] | None = None
        if (path / GIT_ENTRY).exists():  # a submodule, or a repository inside this one
            inside, error = _uncommitted(path)
        if inside is None:
            return None, f"{name}: {error}"
        found.extend(inside)
    return found, ""


def _committed(root: Path, base: str) -> tuple[list[Path] | None, str]:
    """The files of the commits made since ``base``, so that writing and committing in one
    command does not escape. Commits a remote already has are left out: a pull brings in
    other people's."""
    location, error = locate_repository(root)
    if location is None:
        return None, str(error)
    listed = ["log", "--format=", "--name-only", "-z", "--no-renames", f"{base}..HEAD"]
    text, error = run_git_text(root, [*listed, "--not", "--remotes", "--", "."])
    if text is None:
        return None, str(error)
    names = {name.strip("\n") for name in text.split(GIT_NUL)} - {""}
    paths = [location.toplevel / name for name in sorted(names)]
    return [path for path in paths if path.is_file()], ""


def _shell_files(root: Path, base: str | None) -> Candidates:
    """The source files a shell command may have changed: uncommitted ones, and those
    committed since ``base``, the session's. Without git, shell edits cannot be seen."""
    found, error = _uncommitted(root)
    if found is None:
        return Candidates((), f"shell edits are not checked: {error}")
    note = ""
    if base is not None:
        committed, error = _committed(root, base)
        if committed is None:
            note = f"files committed in this session are not checked: {error}"
        else:
            found = [*found, *committed]
    sources = {_source(path, root) for path in found}
    return Candidates(tuple(sorted(s for s in sources if s is not None)), note)


def _candidates(event: Any, root: Path, state: Mapping[str, str]) -> Candidates:
    tool = ""
    if isinstance(event, Mapping) and TOOL_NAME in event:
        tool = str(event[TOOL_NAME])
    if tool in EDIT_TOOLS:
        return _edited_files(event, root)
    key = BASE_PREFIX + session_of(event)
    if key not in state:
        return _shell_files(root, None)  # the session's first hook run: nothing before it
    return _shell_files(root, state[key])


def _changed(
    root: Path, files: Sequence[str], state: Mapping[str, str], store: HookStore
) -> dict[str, str]:
    """The files whose content differs from what the hook last analyzed, with their hash."""
    hashes = {name: store.content_hash(root / name) for name in files}
    return {
        name: digest
        for name, digest in hashes.items()
        if digest is not None and (name not in state or state[name] != digest)
    }


def _feedback(
    root: Path,
    files: Sequence[str],
    config: EffectiveConfig,
    options: AnalysisOptions,
    fail_on: str,
) -> tuple[str, list[str]]:
    """The message for the files that could not be analyzed and the findings at ``fail_on``
    or worse, and one short line per each (rule, place) for the run log."""
    report = analyze_paths([root / name for name in files], root, config, options)
    parts: list[str] = []
    details: list[str] = []
    for file in report.files:
        if file.failed:
            parts.append(
                f"shockharness: {file.path} could not be analyzed after this edit, so no rule "
                f"checked it: {file.error}. Fix it now; until then nothing here says the file "
                "is clean.\n"
            )
            details.append(f"not analyzed {file.path}")
    for name in files:
        shown = _fed_back([f for f in report.findings if f.path == name], fail_on)
        if len(shown) > 0:
            parts.append(_message(name, shown))
            details.extend(f"{f.rule_id} {f.path}:{f.span.line}" for f in shown)
    return "".join(parts), details


SKILLS_STATE_PREFIX = "skills-notice:"  # a state key per agent, beside the files' hashes


def _skills_feedback(root: Path, state: Mapping[str, str]) -> tuple[str, list[str], dict[str, str]]:
    """(message, run-log lines, new state) for installed skills that ``skills update``
    would change, told once per upgrade."""
    message = ""
    details: list[str] = []
    told: dict[str, str] = {}
    for drift in skills_drift(root):
        key = SKILLS_STATE_PREFIX + drift.agent
        if key in state and state[key] == drift.key:
            continue
        message += f"shockharness: {drift.notice}\n"
        details.append(f"skills {drift.agent}")
        told[key] = drift.key
    return message, details, told


def _config_name(root: Path, config: EffectiveConfig) -> str | None:
    """The project's configuration file relative to ``root``; None for the bundled
    defaults or a file outside the project."""
    if config.source.tier not in USER_TIERS:
        return None
    relative = _within(Path(config.source.path), root)
    if relative is None:
        return None
    return relative.as_posix()


def _config_feedback(
    root: Path,
    config: EffectiveConfig,
    state: Mapping[str, str],
    store: HookStore,
    fail_on: str,
) -> tuple[str, list[str], dict[str, str]]:
    """(message, run-log lines, new state) for a configuration file whose content
    changed since the hook last saw it, or that is gone."""
    if config.source.tier not in USER_TIERS:
        return _deleted_config_feedback(root, state, fail_on)
    name = _config_name(root, config)
    if name is None:
        return "", [], {}
    changed = _changed(root, [name], state, store)
    if len(changed) == 0:
        return "", [], {}
    explicit: Path | None = None
    if config.source.tier == TIER_CLI:
        explicit = Path(config.source.path)
    findings = [
        *accepted_policy(root, explicit).findings,
        *policy_attempt_findings(config, root, config.section(VERIFICATION_SECTION)),
    ]
    shown = _fed_back(findings, fail_on)
    if len(shown) == 0:
        return "", [], changed
    details = [f"{f.rule_id} {f.path}:{f.span.line}" for f in shown]
    return _message(name, shown), details, changed


CONFIG_GONE = "config-gone"  # state key: what was told about the configuration's deletion


def _deleted_config_feedback(
    root: Path, state: Mapping[str, str], fail_on: str
) -> tuple[str, list[str], dict[str, str]]:
    """What a project without a configuration file lost against the accepted revision's,
    told once; nothing when that revision has none either."""
    shown = _fed_back(accepted_policy(root, None).findings, fail_on)
    told = " ".join(sorted(str(f.fingerprint) for f in shown))
    if len(shown) == 0 or (CONFIG_GONE in state and state[CONFIG_GONE] == told):
        return "", [], {}
    details = [f"{f.rule_id} {f.path}:{f.span.line}" for f in shown]
    return _message(shown[0].path, shown), details, {CONFIG_GONE: told}


def run_post_edit(
    event_text: str,
    root: Path,
    config: EffectiveConfig,
    options: AnalysisOptions,
    fail_on: str,
) -> HookResult:
    event = parse_event(event_text)
    store = HookStore(root / str(cache_settings(config)["directory"]))
    if event.problem != "":
        # Malformed input is a notice to the user, not feedback: the agent did nothing wrong.
        record = {"tool": "", "files": [], "findings": 0, "exit": HOOK_NOTICE}
        store.log_run({**record, "note": event.problem})
        return HookResult(HOOK_NOTICE, event.problem + "\n")
    tool = ""
    if isinstance(event.value, Mapping) and TOOL_NAME in event.value:
        tool = str(event.value[TOOL_NAME])
    state = store.load_state()
    candidates = _candidates(event.value, root, state)
    changed = _changed(root, candidates.files, state, store)
    message = ""
    details: list[str] = []
    if len(changed) > 0:
        message, details = _feedback(root, sorted(changed), config, options, fail_on)
    config_message, config_details, config_changed = _config_feedback(
        root, config, state, store, fail_on
    )
    skills_message, skills_details, skills_told = _skills_feedback(root, state)
    updates = {
        **changed,
        **config_changed,
        **skills_told,
        **remembered_base(root, event.value, state),
    }
    if config.source.tier in USER_TIERS and CONFIG_GONE in state:
        updates[CONFIG_GONE] = ""  # it is back: a later deletion is news again
    if len(updates) > 0:
        store.save_state({**state, **updates})
    files = sorted({*changed, *config_changed} - {CONFIG_GONE})
    details = [*details, *config_details, *skills_details]
    message = message + config_message + skills_message
    return _finish(store, tool, files, details, message, candidates.note)


def _finish(
    store: HookStore, tool: str, files: list[str], details: list[str], message: str, note: str
) -> HookResult:
    """Log the run; feedback for the agent first, then a notice when the hook's own
    files could not be kept (the user sees it, the agent does not act on it)."""
    exit_code = HOOK_CLEAN
    if len(details) > 0:
        exit_code = HOOK_FEEDBACK
    record = {
        "tool": tool,
        "files": files,
        "findings": len(details),
        "details": details,
        "exit": exit_code,
        "note": note,
    }
    logged = store.log_run(record)
    if exit_code == HOOK_CLEAN and (not logged or len(store.problems) > 0):
        return HookResult(HOOK_NOTICE, f"shockharness hook: {'; '.join(store.problems)}\n")
    return HookResult(exit_code, message)


def write_result(result: HookResult, stream: Any) -> int:
    if result.message != "":
        stream.write(result.message)
    return result.exit_code


def read_stdin() -> str:
    return sys.stdin.read()
