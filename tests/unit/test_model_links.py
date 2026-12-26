"""LINK001-LINK003: a specification's properties, tied to the code that enforces them."""

import subprocess
from pathlib import Path

import pytest

from shockharness.analysis import CACHE_BYPASSED, AnalysisOptions
from shockharness.api import analyze_paths
from shockharness.config import load_config
from shockharness.errors import ConfigError
from shockharness.findings import Finding
from shockharness.gating.diff import diff_revisions
from shockharness.loosening import loosenings
from shockharness.rules.link_files import checked_properties

OPTIONS = AnalysisOptions(inline_suppressions=True, cache=CACHE_BYPASSED)
CONFIG = '[tool.shockharness.rules.model_links]\nfiles = ["models/*.links.toml"]\n'
CHANGES = '''"""Changes."""

from app.wrap import once


class Store:
    @once
    def apply(self, change):
        """Apply it."""
        return self.record(change)

    def record(self, change):
        return change


def unrelated(change):
    return change
'''
WRAP = "def once(function):\n    return function\n"
TESTS = """from app.changes import Store, unrelated


def test_repeat():
    store = Store()
    assert store.apply("a") == "a"


def test_elsewhere():
    assert unrelated("a") == "a"
"""
PAGE = """export async function send(url) {
    // The pause is the caller's.
    return await fetch(url);
}
"""
PAGE_TESTS = """import { send } from '../app/page.js';
import assert from 'node:assert';

describe('page', () => {
    test('sends a change once', async () => {
        assert.equal(await send('/a'), 1);
    });
});
"""
MODEL = "---- MODULE Retry ----\nOnce == TRUE\nEnds == TRUE\n====\n"
MODEL_CONFIG = 'SPECIFICATION Spec\nCONSTANT Fault = "none"\nINVARIANT Once\nPROPERTY Ends\n'
LINKS = """model = "Retry"

[properties.Once]
rule = "A change applies once."
code = ["app/changes.py::Store.apply"]
tests = ["tests/test_changes.py::test_repeat"]

[properties.Ends]
rule = "Sending ends."
code = ["app/page.js::send"]
tests = ["tests/page.test.mjs::sends a change once"]
"""
FILES = {
    ".shockharness.toml": CONFIG,
    ".gitignore": ".shockharness-cache/\n",
    "app/changes.py": CHANGES,
    "app/wrap.py": WRAP,
    "app/page.js": PAGE,
    "tests/test_changes.py": TESTS,
    "tests/page.test.mjs": PAGE_TESTS,
    "models/Retry.tla": MODEL,
    "models/Retry.cfg": MODEL_CONFIG,
    "models/Retry.links.toml": LINKS,
}
LINK_FILE = "models/Retry.links.toml"
ONCE_LINE = 3


def put(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def edit(root: Path, name: str, old: str, new: str) -> None:
    text = (root / name).read_text(encoding="utf-8")
    assert old in text, (name, old)
    put(root, name, text.replace(old, new))


@pytest.fixture
def project(empty_root: Path) -> Path:
    for name, text in FILES.items():
        put(empty_root, name, text)
    return empty_root


def links(root: Path, paths: list[Path]) -> list[Finding]:
    report = analyze_paths(paths, root, load_config(root, None), OPTIONS)
    return [f for f in report.findings if f.rule_id.startswith("LINK")]


def told(root: Path) -> list[tuple[str, str, int, str]]:
    return [(f.rule_id, f.status, f.span.line, f.message) for f in links(root, [root])]


# -- LINK001 -----------------------------------------------------------------------------


def test_links_that_hold_report_nothing(project: Path) -> None:
    assert told(project) == []


def test_nothing_is_judged_until_a_project_lists_its_link_files(project: Path) -> None:
    edit(project, LINK_FILE, "Store.apply", "gone")
    put(project, ".shockharness.toml", "[tool.shockharness]\n")
    assert told(project) == []


def test_a_function_that_was_renamed_is_reported_where_it_is_named(project: Path) -> None:
    edit(project, "app/changes.py", "def apply(", "def apply_change(")
    (finding,) = [f for f in links(project, [project]) if f.rule_id == "LINK001"]
    assert (finding.path, finding.severity) == (LINK_FILE, "error")
    assert finding.span.line == ONCE_LINE + 2
    assert "app/changes.py has no such function or class" in finding.message


@pytest.mark.parametrize(
    ("old", "new", "says"),
    [
        ("app/changes.py::Store.apply", "app/moved.py::Store.apply", "which is not there"),
        ("::test_repeat", "::test_renamed", "has no such test"),
        ("::sends a change once", "::sends it", "has no such test"),
        ("app/changes.py::Store.apply", "../app/changes.py::x", "a path in the project"),
        ("app/changes.py::Store.apply", "/etc/hosts", "a path in the project"),
        ('code = ["app/page.js::send"]', "code = []", "names nothing that enforces it"),
        ('code = ["app/page.js::send"]', 'code = "app/page.js::send"', "must be a list"),
        ('rule = "Sending ends."\n', "", "`rule` must say"),
        ('model = "Retry"', 'model = "Gone"', "cannot be read"),
        ('model = "Retry"\n', "", "must name the specification"),
        ("[properties.Ends]", "[properties.Ended]", "which no entry here links"),
        ("[properties.Ends]", "[properties.Ended]", "does not check it"),
        ('model = "Retry"', "model = ", "not valid TOML"),
    ],
)
def test_a_link_that_does_not_hold_is_an_error(
    project: Path, old: str, new: str, says: str
) -> None:
    edit(project, LINK_FILE, old, new)
    found = [(f.severity, f.message) for f in links(project, [project]) if f.rule_id == "LINK001"]
    assert any(says in message for _severity, message in found), found
    assert {severity for severity, _message in found} == {"error"}


def test_a_property_added_to_the_model_needs_an_entry(project: Path) -> None:
    put(project, "models/Retry.cfg", MODEL_CONFIG + "INVARIANTS\n  Paired \\* new\n")
    ((rule, _status, _line, message),) = told(project)
    assert rule == "LINK001"
    assert message == "models/Retry.cfg checks Paired, which no entry here links to code"


def test_a_name_goes_by_its_last_part_and_a_file_can_be_named_whole(project: Path) -> None:
    edit(project, LINK_FILE, "changes.py::Store.apply", "changes.py::apply")
    edit(project, LINK_FILE, "page.js::send", "page.js")
    edit(project, LINK_FILE, "::sends a change once", "::page > sends a change once")
    assert told(project) == []


def test_a_method_of_an_object_goes_by_the_objects_name(project: Path) -> None:
    method = "    async open(url) {\n        return send(url);\n    },\n"
    put(project, "app/page.js", PAGE + "export const Page = {\n" + method + "};\n")
    both = '["app/page.js::send", "app/page.js::Page.open"]'
    edit(project, LINK_FILE, '["app/page.js::send"]', both)
    assert told(project) == []
    edit(project, LINK_FILE, "Page.open", "Sheet.open")
    assert [rule for rule, *_ in told(project)] == ["LINK001"]
    edit(project, LINK_FILE, "Sheet.open", "Page.close")
    assert [rule for rule, *_ in told(project)] == ["LINK001"]


def test_a_file_that_is_not_analyzed_is_unknown_and_one_named_whole_is_enough(
    project: Path,
) -> None:
    put(project, "app/schema.sql", "CREATE TABLE changes (id);\n")
    edit(project, LINK_FILE, '["app/page.js::send"]', '["app/page.js::send", "app/schema.sql"]')
    assert told(project) == []
    edit(project, LINK_FILE, "app/schema.sql", "app/schema.sql::changes")
    ((rule, status, _line, message),) = told(project)
    assert (rule, status) == ("LINK001", "unknown")
    assert "is not an analyzed file" in message


def test_a_file_that_does_not_parse_is_unknown(project: Path) -> None:
    put(project, "app/changes.py", "def broken(:\n")
    assert ("LINK001", "unknown") in [(rule, status) for rule, status, *_ in told(project)]


def test_a_specification_of_another_kind_only_has_to_be_there(project: Path) -> None:
    edit(project, LINK_FILE, 'model = "Retry"', 'model = "protocol.md"')
    assert ["cannot be read" in message for *_, message in told(project)] == [True]
    put(project, "models/protocol.md", "# Protocol\n")
    assert told(project) == []


def test_a_pattern_that_matches_no_file_is_reported_in_the_configuration(project: Path) -> None:
    (project / LINK_FILE).unlink()
    (finding,) = links(project, [project])
    assert (finding.rule_id, finding.path, finding.span.line) == (
        "LINK001",
        ".shockharness.toml",
        2,
    )
    assert "'models/*.links.toml', which matches no file" in finding.message


def test_a_partial_run_judges_nothing(project: Path) -> None:
    edit(project, "app/changes.py", "def apply(", "def apply_change(")
    assert links(project, [project / "app" / "page.js"]) == []


def test_an_invalid_pattern_is_a_configuration_error(project: Path) -> None:
    put(project, ".shockharness.toml", CONFIG.replace("models/*", "models/[*"))
    with pytest.raises(ConfigError, match=r"rules\.model_links\.files\[0\]"):
        load_config(project, None)


def test_the_properties_a_configuration_checks() -> None:
    text = (
        "SPECIFICATION Spec\n\\* INVARIANT Old\n(* PROPERTY\n Older *)\n"
        "INVARIANTS A B\n  C\nCONSTANTS N = 3\nPROPERTY D\nCHECK_DEADLOCK FALSE\n"
    )
    assert checked_properties(text) == ("A", "B", "C", "D")


# -- LINK002 -----------------------------------------------------------------------------


def test_a_property_without_a_test_must_say_why(project: Path) -> None:
    edit(project, LINK_FILE, '["tests/test_changes.py::test_repeat"]', "[]")
    (finding,) = links(project, [project])
    assert (finding.rule_id, finding.severity, finding.confidence) == (
        "LINK002",
        "warning",
        "exact",
    )
    assert finding.message.startswith("Once names no test")
    edit(project, LINK_FILE, "tests = []", 'tests = []\ngap = "Needs a storage drill."')
    assert told(project) == []


def test_a_test_that_reaches_none_of_the_code_is_reported(project: Path) -> None:
    edit(project, LINK_FILE, "::test_repeat", "::test_elsewhere")
    ((rule, _status, line, message),) = told(project)
    assert (rule, line) == ("LINK002", ONCE_LINE)
    assert "no test Once names reaches any of its code (Store.apply)" in message
    # One that does is enough.
    both = '::test_elsewhere", "tests/test_changes.py::test_repeat"'
    edit(project, LINK_FILE, '::test_elsewhere"', both)
    assert told(project) == []


def test_a_javascript_test_reaches_what_its_callback_calls(project: Path) -> None:
    edit(project, "tests/page.test.mjs", "await send('/a')", "await Promise.resolve(1)")
    ((rule, _status, _line, message),) = told(project)
    assert rule == "LINK002"
    assert "no test Ends names" in message


# -- LINK003 -----------------------------------------------------------------------------


def git(root: Path, *args: str) -> str:
    identity = ["-c", "user.email=agent@example.com", "-c", "user.name=agent"]
    done = subprocess.run(
        ["git", *identity, *args], cwd=root, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "change")
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def base(project: Path) -> str:
    git(project, "init", "-q")
    return commit(project)


def since(root: Path, base: str) -> list[tuple[str, str]]:
    commit(root)
    diff = diff_revisions(root, base, "HEAD", load_config(root, None), OPTIONS)
    return [
        (e.finding.severity, e.finding.message)
        for e in diff.findings
        if e.status == "new" and e.finding.rule_id == "LINK003"
    ]


def test_code_that_changed_without_its_model_is_for_review(project: Path, base: str) -> None:
    edit(project, "app/changes.py", "return self.record(change)", "return change")
    ((severity, message),) = since(project, base)
    assert severity == "review"
    assert message.startswith(f"app/changes.py::Store.apply changed since {base[:12]}, and neither")
    assert "check that Once still describes the code" in message


def test_a_decorator_removed_is_a_change(project: Path, base: str) -> None:
    edit(project, "app/changes.py", "    @once\n", "")
    assert len(since(project, base)) == 1


def test_a_javascript_function_that_changed_is_for_review(project: Path, base: str) -> None:
    edit(project, "app/page.js", "await fetch(url)", "await fetch(url, {})")
    assert ["app/page.js::send" in message for _severity, message in since(project, base)] == [True]


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("app/changes.py", '"""Apply it."""', '"""Apply the change."""  # once'),
        (
            "app/changes.py",
            "def record(self, change):",
            "def record(self, change):\n        # kept",
        ),
        ("app/changes.py", "class Store:", "LIMIT = 1\n\n\nclass Store:"),
        ("app/page.js", "// The pause is the caller's.", "// No pause here."),
        ("app/page.js", "    return await", "        return await"),
    ],
)
def test_comments_layout_and_other_code_are_no_change(
    project: Path, base: str, name: str, old: str, new: str
) -> None:
    edit(project, name, old, new)
    assert since(project, base) == []


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("models/Retry.tla", "Once == TRUE", "Once == 1 = 1"),
        (LINK_FILE, "A change applies once.", "A change applies once, sent twice or not."),
    ],
)
def test_a_change_to_the_model_or_the_entry_answers_it(
    project: Path, base: str, name: str, old: str, new: str
) -> None:
    edit(project, "app/changes.py", "return self.record(change)", "return change")
    edit(project, name, old, new)
    assert since(project, base) == []


def test_a_property_dropped_from_the_model_and_the_links_is_for_review(
    project: Path, base: str
) -> None:
    edit(project, "models/Retry.cfg", "PROPERTY Ends\n", "")
    put(project, LINK_FILE, LINKS.split("[properties.Ends]")[0])
    ((severity, message),) = since(project, base)
    assert severity == "review"
    assert message.startswith("Ends was linked to its code at")


def test_a_link_file_that_moved_drops_nothing(project: Path, base: str) -> None:
    for name in ("Retry.tla", "Retry.cfg", "Retry.links.toml"):
        (project / "models" / name).rename(project / "models" / name.replace("Retry", "Resend"))
    edit(project, "models/Resend.links.toml", 'model = "Retry"', 'model = "Resend"')
    assert since(project, base) == []


def test_dropping_the_link_files_from_the_configuration_is_a_loosening(project: Path) -> None:
    before = load_config(project, None)
    put(project, ".shockharness.toml", "[tool.shockharness]\n")
    after = load_config(project, None)
    found = loosenings(before.values, before.deviations, after.values, after.deviations)
    assert [item.key for item in found] == ["rules.model_links.files"]
