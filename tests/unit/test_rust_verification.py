"""R4: Rust's tests, lint suppressions, type escapes and build settings, for VERIFY001-004,
VERIFY006, ROLE001 and TYPE001 (spec 21.1 decision 60)."""

import json
from pathlib import Path
from typing import Any

import pytest

from shockharness.analysis import CACHE_BYPASSED, AnalysisOptions, analyze_text
from shockharness.api import analyze_paths
from shockharness.cli import main
from shockharness.ir.model import NO_RUST_STRUCTURE, ModuleFacts
from shockharness.ir.rust import extract_rust_facts
from shockharness.roles import ROLE_PRODUCTION
from shockharness.rules.rust_settings import rust_setting_files
from shockharness.rules.tool_configs import ToolSettings, read_tool_settings, tool_loosenings
from shockharness.rules.verification import FileVerification, Renames, compare_revisions
from shockharness.source import SourceText
from tests.conftest import commit_all, init_repo

OPTIONS = AnalysisOptions(inline_suppressions=True, cache=CACHE_BYPASSED)
OPT_IN = 'include = ["**/*.rs"]\n'
BASE_DATE = "2026-01-01T12:00:00+00:00"
HEAD_DATE = "2026-01-02T12:00:00+00:00"

LIBRARY = r"""#![allow(dead_code)]
#![allow(clippy::all)]
use std::mem;

#[allow(clippy::needless_return, reason = "clarity")]
pub fn add(a: i64, b: i64) -> i64 {
    let n = a as u8;
    let k = 300 as u16;
    let wide = a as u64;
    unsafe { mem::transmute::<i64, i64>(a + b) }
}

unsafe impl Send for Handle {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adds() { assert_eq!(add(1, 2), 3); }

    #[test]
    #[ignore = "slow on CI"]
    fn slow() { assert!(true); }

    #[tokio::test]
    #[cfg_attr(windows, ignore)]
    async fn same() { assert_eq!(x, x); cmd.assert().success(); }

    #[test]
    #[should_panic]
    fn panics() { add(1, 2); }

    #[test]
    fn empty() {
        // later
    }

    #[cfg_attr(test, expect(unused_variables))]
    fn helper() { unsafe { touch() } }

    proptest! {
        #[test]
        fn parses(s in "\\PC*") { prop_assert!(parse(&s).is_ok()); }
    }

    rgtest!(searches, |dir, cmd| { assert_snapshot!(cmd.stdout()); });
}
"""


def facts_of(text: str, path: str = "src/lib.rs") -> ModuleFacts:
    facts = extract_rust_facts(SourceText.from_text(text), path)
    assert facts.parse_failure is None
    return facts


def test_suppressions_markers_and_cases() -> None:
    found = facts_of(LIBRARY).verification
    assert [
        (d.tool, d.scope, d.codes, d.narrow, d.text, d.span.line) for d in found.suppressions
    ] == [
        ("rust-allow", "file", ("dead_code",), False, "#![allow(dead_code)]", 1),
        ("rust-allow", "file", ("clippy::all",), False, "#![allow(clippy::all)]", 2),
        (
            "rust-allow",
            "item",
            ("clippy::needless_return",),
            True,
            "#[allow(clippy::needless_return)]",
            5,
        ),
        ("rust-expect", "item", ("unused_variables",), True, "#[expect(unused_variables)]", 39),
    ]
    assert [(m.test, m.text, m.reason, m.span.line) for m in found.markers] == [
        ("tests.slow", '#[ignore = "slow on CI"]', "slow on CI", 23),
        ("tests.same", "#[cfg_attr(windows, ignore)]", None, 27),
    ]
    cases = [
        (c.name, c.assertions, [t.text for t in c.tautologies], c.body_empty) for c in found.cases
    ]
    assert cases == [
        ("tests.adds", 1, [], False),
        ("tests.slow", 1, ["assert!(true)"], False),
        ("tests.same", 2, ["assert_eq!(x, x)"], False),  # and cmd.assert()
        ("tests.panics", 1, [], False),  # #[should_panic]
        ("tests.empty", 0, [], True),
        ("tests.parses", 1, [], False),  # inside proptest!
        ("tests.searches", 1, [], False),  # a test-defining macro
    ]


def test_a_blanket_group_on_one_item() -> None:
    found = facts_of(
        "#[allow(unused)]\nfn f() {}\n#[allow(warnings, clippy::pedantic)]\nfn g() {}\n"
    )
    assert [(d.text, d.narrow) for d in found.verification.suppressions] == [
        ("#[allow(unused)]", False),
        ("#[allow(warnings, clippy::pedantic)]", False),
    ]


def test_type001_on_rust(make_config: Any) -> None:
    result = analyze_text("src/lib.rs", "rust", LIBRARY, make_config(OPT_IN), OPTIONS)
    found = [(f.span.line, f.message) for f in result.findings if f.rule_id == "TYPE001"]
    assert found == [
        (2, "#![allow(clippy::all)] turns clippy::all off for the whole file"),
        (
            7,
            "as converts to a narrower integer and cuts the value without checking it fits: "
            "a as u8",
        ),
        (
            10,
            "unsafe turns the compiler's memory-safety checks off here: "
            "unsafe { mem::transmute::<i64, i64>(a + b) }",
        ),
        (
            10,
            "mem::transmute asserts a type without checking it: mem::transmute::<i64, i64>(a + b)",
        ),
        (
            13,
            "unsafe turns the compiler's memory-safety checks off here: "
            "unsafe impl Send for Handle",
        ),
    ]  # the unsafe block in the inline tests (line 38) is test code


@pytest.mark.parametrize(
    ("switch", "left"), [("report_unsafe", 3), ("report_cast", 3), ("report_type_ignore", 4)]
)
def test_type001_switches(make_config: Any, switch: str, left: int) -> None:
    config = make_config(OPT_IN + f"\n[tool.shockharness.rules.types]\n{switch} = false\n")
    result = analyze_text("src/lib.rs", "rust", LIBRARY, config, OPTIONS)
    assert len([f for f in result.findings if f.rule_id == "TYPE001"]) == left


def verification(text: str, path: str = "src/lib.rs") -> FileVerification:
    return FileVerification(
        path=path,
        role=ROLE_PRODUCTION,
        failure=None,
        disabled=frozenset(),
        facts=facts_of(text, path).verification,
        language="rust",
        imports=(),
        rust=NO_RUST_STRUCTURE,
        rust_library="",
    )


SETTINGS: dict[str, Any] = {
    "enabled": True,
    "severity": "warning",
    "fail_on_unknown": False,
    "allowed_skip_reasons": [],
    "report_narrow_suppressions": False,
}
BASE = """\
pub fn add(a: i32, b: i32) -> i32 { a + b }

#[cfg(test)]
mod tests {
    #[test]
    fn adds() { assert_eq!(super::add(1, 2), 3); }
}
"""


def test_verify001_002_004_on_inline_tests_of_a_production_file() -> None:
    head = "#![allow(dead_code)]\n" + BASE.replace(
        "    #[test]\n", '    #[test]\n    #[ignore = "later"]\n'
    ).replace("assert_eq!(super::add(1, 2), 3);", "super::add(1, 2);")
    result = compare_revisions(
        {"src/lib.rs": verification(BASE)},
        {"src/lib.rs": verification(head)},
        Renames(available=True, error=None, head_to_base={}),
        SETTINGS,
        "a" * 40,
    )
    found = [(f.rule_id, f.span.line, f.message) for f in result.findings]
    assert [(rule, line) for rule, line, _m in found] == [
        ("VERIFY002", 1),
        ("VERIFY001", 7),
        ("VERIFY004", 8),
    ]
    assert found[0][2].startswith(
        "blanket suppression #![allow(dead_code)] added: it silences dead_code in the whole file"
    )
    assert result.applied["src/lib.rs"] == ("VERIFY001", "VERIFY002", "VERIFY004")


def project(root: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def test_role001_test_crates_and_their_modules(empty_root: Path, make_config: Any) -> None:
    project(
        empty_root,
        {
            "Cargo.toml": '[package]\nname = "app"\n',
            "src/lib.rs": "pub fn one() -> i32 { 1 }\n",
            "tests/tests.rs": "mod util;\nmod search;\n",
            "tests/util.rs": "pub fn dir() {}\n",
            "tests/search.rs": 'rgtest!(finds, |dir, cmd| { eqnice!(cmd.stdout(), "x"); });\n',
            "tests/stray.rs": "pub fn helper() {}\n",
            "tests/common/mod.rs": "pub fn setup() {}\n",
        },
    )
    report = analyze_paths([empty_root], empty_root, make_config(OPT_IN), OPTIONS)
    found = sorted(f.path for f in report.findings if f.rule_id == "ROLE001")
    assert found == ["tests/common/mod.rs", "tests/stray.rs"]


def settings(name: str, text: str) -> ToolSettings:
    parsed, error = read_tool_settings(name, text)
    assert error is None and parsed is not None
    return parsed


def changes(name: str, before: str, after: str) -> list[tuple[str, str, str]]:
    found = tool_loosenings(settings(name, before), settings(name, after))
    return [(item.category, item.item, item.message) for item in found]


MANIFEST = """\
[package]
name = "app"

[lints]
workspace = true

[lints.rust]
unsafe_code = "forbid"
missing_docs = { level = "warn", priority = -1 }

[lints.clippy]
unwrap_used = "deny"
pedantic = "allow"

[workspace.lints.clippy]
all = "deny"
"""


def test_cargo_lints_turned_down() -> None:
    after = (
        MANIFEST.replace('unsafe_code = "forbid"', 'unsafe_code = "warn"')
        .replace('unwrap_used = "deny"\n', "")
        .replace("[lints]\nworkspace = true\n", "")
        .replace('pedantic = "allow"', 'pedantic = "deny"')
    )
    assert changes("Cargo.toml", MANIFEST, after) == [
        (
            "cargo.lints",
            "lints.workspace = true",
            "cargo.lints no longer includes 'lints.workspace = true'",
        ),
        (
            "rust.levels",
            "[lints.clippy] unwrap_used",
            "[lints.clippy] unwrap_used (deny) was removed",
        ),
        (
            "rust.levels",
            "[lints.rust] unsafe_code",
            "[lints.rust] unsafe_code turned down from forbid to warn",
        ),
    ]
    back = changes("crates/core/Cargo.toml", after, MANIFEST)  # all stricter but pedantic
    assert back == [
        (
            "rust.levels",
            "[lints.clippy] pedantic",
            "[lints.clippy] pedantic turned down from deny to allow",
        )
    ]


CLIPPY = """\
too-many-lines-threshold = 80
cognitive-complexity-threshold = 15
max-fn-params-bools = 2
msrv = "1.70"
disallowed-methods = ["std::env::set_var", { path = "std::process::exit", reason = "no" }]
allow-unwrap-in-tests = false
"""


def test_clippy_thresholds_lists_and_switches() -> None:
    after = (
        CLIPPY.replace("= 80", "= 200")
        .replace("= 15", "= 10")
        .replace(', { path = "std::process::exit", reason = "no" }', "")
        .replace("allow-unwrap-in-tests = false", "allow-unwrap-in-tests = true")
    )
    assert [(c, i) for c, i, _m in changes("clippy.toml", CLIPPY, after)] == [
        ("clippy.allow", "allow-unwrap-in-tests"),
        ("clippy.disallowed-methods", "std::process::exit"),
        ("clippy.too-many-lines-threshold", "200"),
    ]


CARGO_CONFIG = """\
[build]
rustflags = ["-D", "warnings", "-Dclippy::unwrap_used", "--deny=missing_docs", "-C", "opt-level=2"]

[target.'cfg(unix)']
rustflags = "-W unused"
"""


def test_rustflags_lint_levels() -> None:
    after = CARGO_CONFIG.replace('"-D", "warnings", ', "").replace(
        '"--deny=missing_docs"', '"--cap-lints", "warn"'
    )
    assert [(c, i) for c, i, _m in changes(".cargo/config.toml", CARGO_CONFIG, after)] == [
        ("cargo.cap-lints", "[build] --cap-lints warn"),
        ("rust.levels", "[build] rustflags missing_docs"),
        ("rust.levels", "[build] rustflags warnings"),
    ]


def test_crate_root_attributes() -> None:
    before = "#![deny(missing_docs, unsafe_code)]\n#![forbid(unused_must_use)]\nfn main() {}\n"
    after = "#![allow(missing_docs)]\n#![forbid(unused_must_use)]\nfn main() {}\n"
    assert [(c, i) for c, i, _m in changes("src/main.rs", before, after)] == [
        ("rust.levels", "crate attribute missing_docs"),
        ("rust.levels", "crate attribute unsafe_code"),
    ]


def test_invalid_cargo_toml_is_not_comparable() -> None:
    parsed, error = read_tool_settings("Cargo.toml", "[lints\n")
    assert parsed is None and error is not None and error.startswith("Cargo.toml is not valid TOML")


def test_the_settings_files_of_a_tree(empty_root: Path) -> None:
    for name in (
        "Cargo.toml",
        "src/lib.rs",
        "src/util.rs",
        "clippy.toml",
        ".cargo/config.toml",
        "crates/core/Cargo.toml",
        "crates/core/src/main.rs",
        "loose/src/lib.rs",
        "target/debug/Cargo.toml",
    ):
        project(empty_root, {name: ""})
    assert list(rust_setting_files(empty_root)) == [
        "Cargo.toml",
        "clippy.toml",
        ".cargo/config.toml",
        "crates/core/Cargo.toml",
        "crates/core/src/main.rs",
        "src/lib.rs",
    ]


def write(root: Path, relative: str, body: str) -> None:
    project(root, {relative: body})


def test_verify003_and_verify006_on_a_rust_change(
    empty_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    init_repo(empty_root)
    write(empty_root, ".shockharness.toml", "[tool.shockharness]\n" + OPT_IN)
    write(
        empty_root,
        "Cargo.toml",
        '[package]\nname = "my-app"\n\n[lints.clippy]\nunwrap_used = "deny"\n',
    )
    write(empty_root, "src/lib.rs", "#![deny(missing_docs)]\npub mod tokens;\n")
    write(empty_root, "src/tokens.rs", "pub fn issue() -> u32 { 1 }\n")
    write(
        empty_root,
        "tests/tokens.rs",
        "use my_app::tokens::issue;\n#[test]\nfn issues() { assert_eq!(issue(), 1); }\n",
    )
    base = commit_all(empty_root, "base", BASE_DATE, "one@example.invalid")
    write(empty_root, "Cargo.toml", '[package]\nname = "my-app"\n')
    write(empty_root, "src/lib.rs", "pub mod tokens;\n")
    (empty_root / "tests/tokens.rs").unlink()
    commit_all(empty_root, "loosen", HEAD_DATE, "two@example.invalid")
    revision = ["--base", base, "--head", "HEAD", "--root", str(empty_root)]
    main(["diff", *revision, "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    found = sorted(
        (f["rule_id"], f["path"], f["span"]["line"], f["message"])
        for f in data["findings"]
        if f["rule_id"] in ("VERIFY003", "VERIFY006")
    )
    assert [(rule, path) for rule, path, _line, _message in found] == [
        ("VERIFY003", "Cargo.toml"),
        ("VERIFY003", "src/lib.rs"),
        ("VERIFY006", "tests/tokens.rs"),
    ]
    assert found[0][3].startswith("[lints.clippy] unwrap_used (deny) was removed in Cargo.toml")
    assert "while the project code it imported remains (src/tokens.rs)" in found[2][3]
