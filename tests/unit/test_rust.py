"""R1: Rust through tree-sitter-rust: parsing, the standard macros, numeric literals and
named definitions, function facts, test regions, and the rules that run on Rust (spec 21.1
decision 57)."""

from pathlib import Path
from typing import Any

import pytest

from shockharness.analysis import CACHE_BYPASSED, AnalysisOptions, FileResult, analyze_text
from shockharness.api import analyze_paths
from shockharness.complexity.cognitive import cognitive
from shockharness.complexity.cyclomatic import cyclomatic
from shockharness.config import EffectiveConfig
from shockharness.discovery import discover
from shockharness.ir.model import FunctionFact, ModuleFacts
from shockharness.ir.rust import extract_rust_facts, parse_rust
from shockharness.ir.rust_numbers import parse_rust_number
from shockharness.rules import registry
from shockharness.source import SourceText

OPTIONS = AnalysisOptions(inline_suppressions=True, cache=CACHE_BYPASSED)
OPT_IN = 'include = ["**/*.rs"]\n'
TESTS_EXEMPT = (
    OPT_IN + '\n[[tool.shockharness.overrides]]\nroles = ["test"]\ndisable = ["MAGIC001"]\n'
    'reason = "tests hold literal expected values"\n'
)


def facts_of(text: str) -> ModuleFacts:
    return extract_rust_facts(SourceText.from_text(text), "lib.rs")


def unit(facts: ModuleFacts, name: str) -> FunctionFact:
    (found,) = [f for f in facts.functions if f.name == name]
    return found


def run(config: EffectiveConfig, text: str, path: str = "src/lib.rs") -> FileResult:
    return analyze_text(path, "rust", text, config, OPTIONS)


def magic(result: FileResult) -> list[int]:
    return [f.span.line for f in result.findings if f.rule_id == "MAGIC001"]


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        ("0", 0),
        ("1_000", 1000),
        ("255u8", 255),
        ("0xFF", 255),
        ("0x_ffu8", 255),
        ("0x1f32", 0x1F32),
        ("0o77", 63),
        ("0b1010_i32", 10),
        ("1.5", 1.5),
        ("1.", 1.0),
        ("1e3", 1000.0),
        ("2.5f32", 2.5),
        ("1f64", 1.0),
        ("12usize", 12),
    ],
)
def test_number_values(raw: str, value: float) -> None:
    assert parse_rust_number(raw) == value


def test_a_file_that_does_not_parse_is_a_failure(strict_config: EffectiveConfig) -> None:
    result = run(strict_config, "fn broken( {\n")
    assert result.status == "parse_error"
    assert result.parse_failure is not None


def test_literals_and_named_definitions() -> None:
    facts = facts_of(
        "const SIZE: usize = 4 * 1024;\n"
        "static LIMIT: i32 = -3;\n"
        "const TIMEOUT: Duration = Duration::from_secs(30);\n"
        "enum Level { Low = 7, High }\n"
        "impl S { const K: u8 = 9; }\n"
        "fn f() { const LOCAL: u8 = 5; let a = -2; let b: [u8; 32] = [0; 16]; }\n"
    )
    found = [
        (n.raw, n.value, n.constant_definition, n.in_annotation) for n in facts.numeric_literals
    ]
    assert found == [
        ("4", 4, True, False),
        ("1024", 1024, True, False),
        ("-3", -3, True, False),
        ("30", 30, True, False),
        ("7", 7, True, False),
        ("9", 9, True, False),
        ("5", 5, True, False),
        ("-2", -2, False, False),
        ("32", 32, False, True),
        ("0", 0, False, False),
        ("16", 16, False, False),
    ]
    assert [c.name for c in facts.constants] == ["SIZE", "LIMIT", "K", "LOCAL"]
    assert [n.scope for n in facts.numeric_literals][5:7] == ["S", "f"]


MACROS = """\
fn f(a: i32, v: Vec<i32>) {
    assert_eq!(g(a), 42, "message {}", h(a));
    let x = vec![a; 8];
    let y = vec![1, 2, 3];
    println!("{n}", n = a + 7);
    log::debug!("{}", k(a));
    assert!(matches!(a, 5), "{}", format!("{}", m(a)));
    custom!(n(a), 6);
    tracing::info!(target: "x", "{}", p(a));
}
"""


def test_standard_macros_are_read_as_calls() -> None:
    facts = facts_of(MACROS)
    calls = [(c.callee, c.span.line) for c in unit(facts, "f").calls if c.shape == "name"]
    assert calls == [("g", 2), ("h", 2), ("k", 6), ("m", 7)]
    assert unit(facts, "f").writes == ()  # a named argument is not an assignment


def test_expanding_a_macro_keeps_every_line_and_column() -> None:
    facts = facts_of(MACROS)
    lines = MACROS.split("\n")
    literals = facts.numeric_literals
    assert [(n.raw, n.span.line) for n in literals] == [
        ("42", 2),
        ("8", 3),
        ("1", 4),
        ("2", 4),
        ("3", 4),
        ("7", 5),
        ("5", 7),
        ("6", 8),  # a token of an opaque macro is still a literal
    ]
    for literal in literals:
        start = literal.span.column - 1
        assert lines[literal.span.line - 1][start : start + len(literal.raw)] == literal.raw


def test_a_macro_whose_arguments_are_not_expressions_stays_opaque() -> None:
    root, error, expanded = parse_rust('fn f() { info!(target: "x", "m"); assert!(a); }\n')
    assert error is None
    assert len(expanded) == 1
    assert root.has_error is False


def test_a_macro_in_item_position_is_not_a_call() -> None:
    root, error, expanded = parse_rust('matches!(one, "a", "a");\nfn f() { assert!(a); }\n')
    assert error is None and root.has_error is False
    assert len(expanded) == 1


def test_macro_rules_bodies_are_not_rewritten() -> None:
    text = "macro_rules! m { ($x:expr) => { assert_eq!($x, 3); }; }\nfn f() {}\n"
    _root, error, expanded = parse_rust(text)
    assert error is None and expanded == frozenset()
    assert [f.name for f in facts_of(text).functions] == ["<module>", "f"]


NAMES = """\
mod cache {
    pub struct Store;
    impl<T> Store<T> { pub fn insert(&mut self, k: u8) {} }
    impl fmt::Display for Store { fn fmt(&self) {} }
    impl From<io::Error> for Store { fn from(e: io::Error) -> Self { Store } }
    impl From<u8> for &Store { fn from(e: u8) -> Self { Store } }
    trait Tr { fn sig(&self); fn provided(&self) {} }
}
fn outer() { fn inner() {} let c = |x, y| x + y; go(|z| z); }
async fn later() {}
"""


def test_units_and_their_names() -> None:
    facts = facts_of(NAMES)
    assert [(f.name, f.kind, f.class_name, f.parameters) for f in facts.functions] == [
        ("<module>", "module", None, 0),
        ("cache.Store.insert", "method", "cache.Store", 2),
        ("cache.Store.Display.fmt", "method", "cache.Store.Display", 1),
        ("cache.Store.From<io::Error>.from", "method", "cache.Store.From<io::Error>", 1),
        ("cache.Store.From<u8>.from", "method", "cache.Store.From<u8>", 1),
        ("cache.Tr.provided", "method", "cache.Tr", 1),
        ("outer", "function", None, 0),
        ("outer.inner", "function", None, 0),
        ("outer.c", "arrow", None, 2),
        ("outer.<anonymous>", "arrow", None, 1),
        ("later", "function", None, 0),
    ]
    assert unit(facts, "later").is_async is True
    assert unit(facts, "outer").is_async is False


CONTROL = """\
fn f(a: i32, b: Option<i32>) -> i32 {
    let Some(c) = b else { return 0 };
    if let Some(d) = b {
        if a > 0 && c > 0 || d > 0 { g(); }
    } else if a < 0 {
        h();
    } else {
        k();
    }
    for i in 0..a {
        while i > 0 {
            match a {
                1 | 2 => g(),
                n if n > 3 => { h(); }
                _ => k(),
            }
        }
    }
    'outer: loop {
        break 'outer;
    }
    let e = if a == 1 { 2 } else { 3 };
    run(a)?;
    f(a, b)
}
"""


def test_control_flow_measures() -> None:
    fact = unit(facts_of(CONTROL), "f")
    # let-else 1, if 1, inner if 1, && and || 2, else-if 1, for 1, while 1, two matched
    # arms 2, loop 1, the expression if 1; the base 1. `?` decides nothing.
    assert cyclomatic(fact.control, True) == 13
    # let-else 1; if 1, nested if 2, && || 2, else if 1, else 1; for 1, while 2, match 3;
    # loop 1, labelled break 1; the expression if 1 and its else 1; recursion 1.
    assert cognitive(fact.control) == 19
    # let-else and its return 2; if, else-if, inner if, g, h, k 6; for, while, match, three
    # arms 6; loop, break 2; let and the two values of its if 3; run, f 2.
    assert fact.statements == 21
    assert sorted(fact.locals) == ["a", "b", "c", "d", "e", "i", "n"]
    assert [c.callee for c in fact.calls if c.callee == "f"] == ["f"]


def test_let_chains_count_their_operators() -> None:
    fact = unit(facts_of("fn f(a: i32) { if let Some(x) = g() && x > 1 { h(); } }\n"), "f")
    assert cyclomatic(fact.control, True) == 3
    assert "x" in fact.locals


def test_callee_shapes_writes_and_recursion() -> None:
    facts = facts_of(
        "impl S {\n"
        "    fn m(&mut self, r: &mut R) {\n"
        "        self.helper();\n"
        "        Self::make(cb);\n"
        "        crate::a::b();\n"
        "        Vec::<u8>::new();\n"
        "        x.y.z();\n"
        "        make().chain();\n"
        "        self.m(r);\n"
        "        self.count += 1;\n"
        "        r.total = 2;\n"
        "        shared = 3;\n"
        "        other.items[0] = 4;\n"
        "        *global = 5;\n"
        "    }\n"
        "}\n"
    )
    fact = unit(facts, "S.m")
    assert [(c.callee, c.shape, c.receiver_self) for c in fact.calls] == [
        ("self.helper", "attribute", True),
        ("Self.make", "attribute", True),
        ("cb", "argument", False),
        ("crate.a.b", "attribute", False),
        ("Vec::<u8>::new", "dynamic", False),
        ("x.y.z", "attribute", False),
        ("make", "name", False),
        ("make().chain", "dynamic", False),
        ("self.m", "attribute", True),
        ("r", "argument", False),
    ]
    assert fact.writes == (("global", "mutate"), ("other", "mutate"), ("shared", "assign"))
    assert cognitive(fact.control) == 1  # self.m is the method itself


REGIONS = """\
#[cfg(test)]
mod tests {
    #[test]
    fn t() { check(5); }
}

#[test]
fn free() { check(6); }

#[tokio::test]
#[ignore]
async fn later() { check(7); }

#[cfg(all(test, unix))]
fn a() { check(8); }

#[cfg(not(test))]
fn b() { check(9); }

#[cfg(any(test, feature = "x"))]
fn c() { check(11); }

mod inner {
    #[cfg(test)]
    fn d() { check(12); }

    fn e() { check(13); }
}

fn production() { check(14); }
"""


def test_test_regions() -> None:
    spans = [(r.line, r.end_line) for r in facts_of(REGIONS).test_regions]
    assert spans == [(1, 5), (7, 8), (10, 12), (14, 15), (24, 25)]


def test_an_inner_cfg_test_covers_its_file_or_module() -> None:
    whole = facts_of("//! docs\n#![cfg(test)]\nfn t() {}\nfn u() {}\n")
    assert [(r.line, r.end_line) for r in whole.test_regions] == [(1, 4)]
    module = facts_of("mod m {\n    #![cfg(test)]\n    fn t() {}\n}\nfn u() {}\n")
    assert [(r.line, r.end_line) for r in module.test_regions] == [(1, 4)]


def test_test_regions_follow_the_test_role(make_config: Any) -> None:
    assert magic(run(make_config(OPT_IN), REGIONS)) == [4, 8, 12, 15, 18, 21, 25, 27, 30]
    assert magic(run(make_config(TESTS_EXEMPT), REGIONS)) == [18, 21, 27, 30]


def test_a_test_role_file_and_a_path_override_are_not_regions(make_config: Any) -> None:
    result = run(make_config(TESTS_EXEMPT), "fn f() { check(5); }\n", "tests/parse.rs")
    assert magic(result) == []
    overridden = (
        OPT_IN + '\n[[tool.shockharness.overrides]]\npaths = ["src/**"]\ndisable = ["MAGIC001"]\n'
        'reason = "applies to the whole file"\n'
    )
    assert magic(run(make_config(overridden), REGIONS)) == []


def test_suppression_comments_work_on_rust(make_config: Any) -> None:
    text = (
        "fn f() {\n"
        '    check(5); // shockharness: ignore[MAGIC001] reason="the protocol version"\n'
        "}\n"
    )
    result = run(make_config(OPT_IN), text)
    (finding,) = [f for f in result.findings if f.rule_id == "MAGIC001"]
    assert finding.is_suppressed is True


def test_a_long_function_is_reported(make_config: Any) -> None:
    body = "".join(f"    step{n}();\n" for n in range(60))
    result = run(make_config(OPT_IN), f"fn long() {{\n{body}}}\n")
    assert [f.rule_id for f in result.findings if f.rule_id.startswith("CPLX")] == ["CPLX006"]


def test_the_rules_that_run_on_rust() -> None:
    running = {r.rule_id for r in registry.RULES if registry.RUST in r.languages}
    assert running == {
        "MAGIC001",
        "MAGIC002",
        "MAGIC003",
        "MAGIC004",
        "MAGIC005",
        "CPLX001",
        "CPLX002",
        "CPLX003",
        "CPLX004",
        "CPLX005",
        "CPLX006",
        "SUPP001",
        "SUPP002",
        "EXC001",
        "EXC002",
        "DEF002",
        "DEF004",
        "DEF005",
        "DEF006",
        "STUB001",
        "STUB003",
        "BOOL001",
        "PROCESS001",
        "SLEEP001",
        "STUB002",
        "STATE001",
        "ASYNC001",
        "ASYNC002",
        "DUP001",
        "DUP002",
        "VERIFY001",
        "VERIFY002",
        "VERIFY003",
        "VERIFY004",
        "VERIFY006",
        "ROLE001",
        "TYPE001",
    }
    assert "VERIFY005" in registry.not_applicable_ids(registry.RUST)
    assert registry.RUST in registry.PARTIAL_LANGUAGES


def test_rust_is_opt_in_and_target_is_excluded(
    empty_root: Path, make_config: Any, strict_config: EffectiveConfig
) -> None:
    for name in ("src/lib.rs", "target/debug/build/gen.rs", "app.py"):
        path = empty_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    defaulted = [f.relative for f in discover(empty_root, [empty_root], strict_config).files]
    assert defaulted == ["app.py"]
    config = make_config(OPT_IN)
    assert [f.relative for f in discover(empty_root, [empty_root], config).files] == ["src/lib.rs"]


def test_rust_next_to_python_and_the_coverage_list(empty_root: Path, make_config: Any) -> None:
    (empty_root / "lib.rs").write_text("fn f() { g(5); }\n", encoding="utf-8")
    (empty_root / "app.py").write_text("def f():\n    return g()\n", encoding="utf-8")
    config = make_config('include = ["**/*.rs", "**/*.py"]\n')
    report = analyze_paths([empty_root], empty_root, config, OPTIONS)
    assert [(f.rule_id, f.path) for f in report.findings] == [("MAGIC001", "lib.rs")]
    assert "VERIFY005" in report.coverage["rules_not_applicable"]["rust"]


@pytest.mark.parametrize(
    "text",
    [
        "fn f() { let x = " + "(" * 3000 + "1" + ")" * 3000 + "; }\n",
        "fn f() " + "{" * 3000 + "}" * 3000 + "\n",
        "fn f() { let x = a" + " && a" * 5000 + "; }\n",
        "fn f() { " + "if a { " * 800 + "}" * 800 + " }\n",
        "fn f() { " + "assert!(" * 400 + "a" + ")" * 400 + "; }\n",
    ],
)
def test_deep_nesting_is_read_without_recursion(text: str) -> None:
    assert facts_of(text).parse_failure is None


def test_a_closure_parameter_named_underscore_counts() -> None:
    facts = facts_of("fn f() { g(|_| 1); g(|_, x| 2); g(|| 3); }\n")
    assert [c.parameters for c in facts.functions if c.kind == "arrow"] == [1, 2, 0]
