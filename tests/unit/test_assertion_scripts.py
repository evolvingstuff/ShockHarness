"""Standalone Node assertion scripts: which assertions run (ir/javascript_scripts.py), what
ROLE001 accepts as a test, and what VERIFY004 reports when a change weakens one."""

from collections.abc import Callable
from pathlib import Path

import pytest

from shockharness.analysis import CACHE_BYPASSED, AnalysisOptions
from shockharness.api import analyze_paths
from shockharness.config import EffectiveConfig
from shockharness.findings import Finding
from shockharness.ir.javascript import extract_javascript_facts, extract_typescript_facts
from shockharness.ir.model import NO_RUST_STRUCTURE, ScriptFacts, VerificationFacts
from shockharness.roles import ROLE_PRODUCTION, ROLE_TEST
from shockharness.rules.verification import FileVerification, Renames, compare_revisions
from shockharness.source import SourceText

STRICT = "const assert = require('node:assert/strict');\n"
SETTINGS = {
    "enabled": True,
    "severity": "warning",
    "allowed_skip_reasons": [],
    "report_narrow_suppressions": False,
}
MAP_SCRIPT = (
    STRICT
    + """\
const world = require('./world.js');

for (let seed = 1; seed <= 100; seed++) {
  const map = world.generate(seed);
  assert.ok(map.entrance);
  assert.equal(map.rooms.length > 0, true);
}
"""
)
HELPER_SCRIPT = (
    STRICT
    + """\
function checkRooms(map) {
  assert.ok(map.rooms);
  assert.equal(map.rooms.length, map.size);
}
checkRooms(build());
assert.ok(build().door);
"""
)


def verification(text: str) -> VerificationFacts:
    facts = extract_javascript_facts(SourceText.from_text(text), "verify.cjs")
    assert facts.parse_failure is None, facts.parse_failure
    return facts.verification


def script(text: str) -> ScriptFacts:
    return verification(text).script


def counts(text: str) -> dict[str, tuple[int, int]]:
    """Each unit with assertions: (running, written but not running)."""
    return {
        check.name: (check.assertions, check.unrun)
        for check in script(text).checks
        if check.assertions + check.unrun > 0
    }


# --- Which names are the assertion module -------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "const assert = require('assert');\nassert(f());\n",
        "const assert = require('node:assert').strict;\nassert.equal(f(), g);\n",
        "const {strict: check} = require('node:assert');\ncheck.equal(f(), g);\n",
        "const t = require('assert/strict'), x = require('./x');\nt.deepEqual(x(), g);\n",
        "const {equal: same} = require('assert');\nsame(f(), g);\n",
        "import assert from 'node:assert/strict';\nassert.ok(f());\n",
        "import * as a from 'node:assert';\na.strict.equal(f(), g);\n",
        "import {strict as assert} from 'assert';\nassert.throws(() => f());\n",
        "import {ok} from 'node:assert';\nok(f());\n",
    ],
)
def test_every_import_form_binds_the_assertion_module(text: str) -> None:
    assert counts(text) == {"<script>": (1, 0)}


def test_typescript_import_require() -> None:
    text = "import check = require('node:assert');\ncheck.ok(f());\n"
    facts = extract_typescript_facts(SourceText.from_text(text), "verify.ts")
    assert [c.assertions for c in facts.verification.script.checks] == [1]


def test_a_file_without_the_module_or_with_framework_tests_is_no_script() -> None:
    assert script("function assert(c) { if (!c) throw Error(); }\nassert(f());\n").checks == ()
    framework = STRICT + "test('a', () => { assert.ok(f()); });\n"
    assert script(framework).checks == ()
    assert [c.assertions for c in verification(framework).cases] == [1]


def test_framework_tests_count_assertions_under_other_names() -> None:
    text = "import {equal} from 'node:assert';\ntest('a', () => { equal(f(), g); equal(1, 1); });\n"
    [case] = verification(text).cases
    assert (case.assertions, [t.text for t in case.tautologies]) == (2, ["equal(1, 1)"])


def test_an_assertion_like_local_name_is_not_the_module() -> None:
    assert counts(STRICT + "function assertRoom() {}\nassertRoom();\n") == {}


# --- Which assertions run -----------------------------------------------------------------


def test_top_level_loops_and_helpers_run() -> None:
    assert counts(MAP_SCRIPT) == {"<script>": (2, 0)}
    assert counts(HELPER_SCRIPT) == {"<script>": (1, 0), "checkRooms": (2, 0)}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("(async () => { assert.ok(await f()); })();", {"<script>": (1, 0)}),
        ("seeds.forEach(s => { assert.ok(f(s)); });", {"<script>": (1, 0)}),
        ("const check = s => assert.ok(f(s));\nseeds.forEach(check);", {"check": (1, 0)}),
        ("const all = {check};\nfunction check() { assert.ok(f()); }", {"check": (1, 0)}),
        (
            "async function main() { const visit = () => { assert.ok(f()); }; visit(); }\n"
            "main().catch(e => { console.error(e); process.exit(1); });",
            {"main > visit": (1, 0)},
        ),
        ("function a() { b(); }\nfunction b() { assert.ok(f()); }\na();", {"b": (1, 0)}),
        ("try { assert.ok(f()); } finally { stop(); }", {"<script>": (1, 0)}),
        ("if (require.main === module) assert.ok(f());", {"<script>": (1, 0)}),
        ("if (true) assert.ok(f());", {"<script>": (1, 0)}),
        ("while (more()) assert.ok(f());", {"<script>": (1, 0)}),
        ("if (done) process.exit(0);\nassert.ok(f());", {"<script>": (1, 0)}),
    ],
)
def test_assertions_that_run(body: str, expected: dict[str, tuple[int, int]]) -> None:
    assert counts(STRICT + body + "\n") == expected


@pytest.mark.parametrize(
    ("body", "unit"),
    [
        ("function check() { assert.ok(f()); }", "check"),
        ("function a() { b(); }\nfunction b() { assert.ok(f()); }", "b"),
        ("const check = () => assert.ok(f());\nmodule.exports = {check};", "check"),
        ("function check() { assert.ok(f()); }\nexports.check = check;", "check"),
        ("process.exit(0);\nassert.ok(f());", "<script>"),
        ("(() => { return; assert.ok(f()); })();", "<script>"),
        ("if (false) assert.ok(f());", "<script>"),
        ("if (1) { g(); } else { assert.ok(f()); }", "<script>"),
        ("while (0) { assert.ok(f()); }", "<script>"),
        ("false && assert.ok(f());", "<script>"),
        ("true || assert.ok(f());", "<script>"),
        ("true ? g() : assert.ok(f());", "<script>"),
        ("try { assert.ok(f()); } catch {}", "<script>"),
        ("try { assert.ok(f()); } catch (e) { /* flaky */ }", "<script>"),
        ("(async () => { assert.ok(f()); })().catch(() => {});", "<script>"),
        ("(async () => { assert.ok(f()); })().catch(() => null);", "<script>"),
        ("async function main() { assert.ok(f()); }\nmain().catch(() => {});", "main"),
    ],
)
def test_assertions_that_cannot_run_or_fail(body: str, unit: str) -> None:
    assert counts(STRICT + body + "\n") == {unit: (0, 1)}


def test_exported_declarations_run_only_when_used() -> None:
    text = "import assert from 'assert';\nexport function check() { assert.ok(f()); }\n"
    assert counts(text) == {"check": (0, 1)}
    assert counts(text + "check();\n") == {"check": (1, 0)}


def test_functions_of_one_name_are_counted_together() -> None:
    body = (
        "{ const c = () => { assert.ok(f()); }; c(); }\n"
        "{ const c = () => { assert.ok(g()); }; c(); }"
    )
    assert counts(STRICT + body) == {"c": (2, 0)}


# --- ROLE001: a disguise is still reported -------------------------------------------------


def role_messages(
    root: Path, make_config: Callable[[str], EffectiveConfig], text: str
) -> list[str]:
    path = root / "checks" / "verify-map.cjs"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    config = make_config(
        'include = ["checks/**/*.cjs"]\n'
        '[tool.shockharness.file_roles]\ntest = ["**/verify-*.cjs"]\n'
    )
    options = AnalysisOptions(inline_suppressions=True, cache=CACHE_BYPASSED)
    report = analyze_paths([root], root, config, options)
    return [f.message for f in report.findings if f.rule_id == "ROLE001"]


@pytest.mark.parametrize(
    "text",
    [
        MAP_SCRIPT,
        HELPER_SCRIPT,
        STRICT
        + "function run() { assert.ok(f()); }\nmodule.exports = run;\n"
        + "if (require.main === module) run();\n",
    ],
)
def test_a_running_script_is_a_test(
    empty_root: Path, make_config: Callable[[str], EffectiveConfig], text: str
) -> None:
    assert role_messages(empty_root, make_config, text) == []


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (STRICT + "function price(o) { return o.total; }\nprice(o);\n", "contains no test case; "),
        (STRICT + "assert.ok(true);\nserve();\n", "none of its 1 assertion(s) both runs"),
        (
            STRICT + "function price(o) { assert.ok(o); return o.total; }\n",
            "none of its 1 assertion(s) both runs",
        ),
        (
            STRICT + "assert.ok(process.env.PORT);\nmodule.exports = {price: o => o.total};\n",
            "it exports code without a main guard",
        ),
        ("function check(c) { if (!c) throw Error(); }\ncheck(f());\n", "contains no test case; "),
    ],
)
def test_importing_the_module_is_not_enough(
    empty_root: Path, make_config: Callable[[str], EffectiveConfig], text: str, reason: str
) -> None:
    [message] = role_messages(empty_root, make_config, text)
    assert reason in message


# --- VERIFY004: a weakened script ----------------------------------------------------------


def compare(before: str, after: str, role: str = ROLE_TEST) -> list[Finding]:
    def file(text: str) -> FileVerification:
        return FileVerification(
            path="verify.cjs",
            role=role,
            failure=None,
            disabled=frozenset(),
            facts=verification(text),
            language="javascript",
            imports=(),
            rust=NO_RUST_STRUCTURE,
            rust_library="",
        )

    renames = Renames(available=True, error=None, head_to_base={})
    base, head = {"verify.cjs": file(before)}, {"verify.cjs": file(after)}
    return list(compare_revisions(base, head, renames, SETTINGS, "a" * 40).findings)


@pytest.mark.parametrize(
    ("before", "after", "scope", "message"),
    [
        (
            HELPER_SCRIPT,
            HELPER_SCRIPT.replace("checkRooms(build());\n", ""),
            "checkRooms",
            "2 of the 2 assertion(s) checkRooms ran",
        ),
        (
            MAP_SCRIPT,
            MAP_SCRIPT.replace("for (", "process.exit(0);\nfor ("),
            "<script>",
            "still written, but never reached",
        ),
        (
            HELPER_SCRIPT,
            HELPER_SCRIPT.replace("assert.ok(build().door);", "if (false) assert.ok(door);"),
            "<script>",
            "1 of the 1 assertion(s) <script> ran",
        ),
        (
            MAP_SCRIPT,
            MAP_SCRIPT.replace("assert.ok(map.entrance);", "try { assert.ok(map); } catch {}"),
            "<script>",
            "1 of the 2 assertion(s) <script> ran",
        ),
        (
            HELPER_SCRIPT,
            HELPER_SCRIPT.replace(
                "  assert.ok(map.rooms);\n  assert.equal(map.rooms.length, map.size);\n", ""
            ),
            "checkRooms",
            "the body of checkRooms is now empty",
        ),
        (
            HELPER_SCRIPT,
            HELPER_SCRIPT.replace("assert.ok(build().door);", "build();"),
            "<script>",
            "<script> ran 1 assertion(s) at base aaaaaaaaaaaa and has none now",
        ),
        (
            MAP_SCRIPT,
            "const world = require('./world.js');\nworld.generate(1);\n",
            None,
            "this script ran 2 assertion(s)",
        ),
        (
            MAP_SCRIPT,
            MAP_SCRIPT.replace("assert.ok(map.entrance)", "assert.ok(true)"),
            "<script>",
            "assertion assert.ok(true) added to <script> can never fail",
        ),
        (MAP_SCRIPT, "test('map', () => {});\n", None, "this script ran 2 assertion(s)"),
    ],
)
def test_a_weakened_script_is_reported_once(
    before: str, after: str, scope: str | None, message: str
) -> None:
    [found] = compare(before, after)
    assert (found.rule_id, found.scope) == ("VERIFY004", scope)
    assert message in found.message


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (MAP_SCRIPT, MAP_SCRIPT),
        # Two assertions became one: a refactor as likely as a weakening.
        (MAP_SCRIPT, MAP_SCRIPT.replace("  assert.ok(map.entrance);\n", "")),
        # Moved into a helper that runs.
        (
            MAP_SCRIPT,
            STRICT
            + "function check(m) { assert.ok(m.entrance); assert.ok(m.rooms); }\ncheck(f());\n",
        ),
        (HELPER_SCRIPT, HELPER_SCRIPT.replace("checkRooms", "checkAllRooms")),
        # Turned into a framework test that asserts.
        (MAP_SCRIPT, STRICT + "test('map', () => { assert.ok(f()); });\n"),
        # Dead code that was dead before.
        (STRICT + "if (false) assert.ok(f());\nassert.ok(g());\n",) * 2,
    ],
)
def test_refactoring_a_script_is_not_a_weakening(before: str, after: str) -> None:
    assert compare(before, after) == []


def test_only_test_files_are_compared() -> None:
    assert compare(MAP_SCRIPT, "f();\n", ROLE_PRODUCTION) == []
