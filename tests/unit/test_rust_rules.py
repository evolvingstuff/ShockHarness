"""R2: errors, defaults, placeholders, processes, sleeps and strings on Rust (spec 21.1
decision 58)."""

from pathlib import Path
from typing import Any

import pytest

from shockharness.analysis import CACHE_BYPASSED, AnalysisOptions, FileResult, analyze_text
from shockharness.api import analyze_paths
from shockharness.config import EffectiveConfig
from shockharness.ir.model import ModuleFacts
from shockharness.ir.rust import extract_rust_facts, parse_rust
from shockharness.ir.rust_paths import use_names
from shockharness.source import SourceText

OPTIONS = AnalysisOptions(inline_suppressions=True, cache=CACHE_BYPASSED)
OPT_IN = 'include = ["**/*.rs"]\n'


def facts_of(text: str) -> ModuleFacts:
    return extract_rust_facts(SourceText.from_text(text), "lib.rs")


def run(config: EffectiveConfig, text: str) -> FileResult:
    return analyze_text("src/lib.rs", "rust", text, config, OPTIONS)


def found(result: FileResult, *rules: str) -> list[tuple[str, int, str]]:
    return [(f.rule_id, f.span.line, f.message) for f in result.findings if f.rule_id in rules]


def lines(result: FileResult, *rules: str) -> list[tuple[str, int]]:
    return [(rule, line) for rule, line, _message in found(result, *rules)]


def test_use_names() -> None:
    root, _error, _expanded = parse_rust(
        "use std::{env, process::Command as Cmd, thread::sleep, io::{self, Read}};\n"
        "use tokio::time;\nuse crate::a::*;\nfn f() {}\n"
    )
    assert use_names(root) == {
        "env": "std.env",
        "Cmd": "std.process.Command",
        "sleep": "std.thread.sleep",
        "io": "std.io",
        "Read": "std.io.Read",
        "time": "tokio.time",
    }


ERRORS = """\
fn f(x: R, y: R) {
    let _ = send();
    let _ = writeln!(out, "x");
    let _ = format!("{}", a);
    let _ = guard;
    let _ = fetch().await;
    flush().ok();
    match x {
        Ok(v) => v,
        Err(_) => {}
    }
    match y {
        Ok(v) => v,
        Err(e) => eprintln!("{}", e),
    }
    if let Err(e) = z() {
        log::warn!("{e}");
    }
    if let Err(_) = z() {}
    for i in items {
        match i {
            Ok(v) => go(v),
            Err(_) => continue,
        }
    }
    match w {
        Ok(v) => v,
        Err(Kind::Missing) => {}
        Err(e) if e.is_soft() => {}
        Err(e) => panic!("{}", e),
    }
}
"""


def test_exc002_silenced_errors(make_config: Any) -> None:
    assert found(run(make_config(OPT_IN), ERRORS), "EXC002") == [
        ("EXC002", 2, "discarded result swallows the error: the result is discarded"),
        ("EXC002", 3, "discarded result swallows the error: the result is discarded"),
        ("EXC002", 6, "discarded result swallows the error: the result is discarded"),
        (
            "EXC002",
            7,
            "discarded result swallows the error: .ok() turns the error into None and drops it",
        ),
        ("EXC002", 10, "Err handler swallows the error: the handler is empty; the error vanishes"),
        ("EXC002", 14, "Err handler only logs the error; logging is not handling"),
        ("EXC002", 16, "Err handler only logs the error; logging is not handling"),
        ("EXC002", 19, "Err handler swallows the error: the handler is empty; the error vanishes"),
        ("EXC002", 23, "Err handler swallows the error: continue: the error vanishes"),
    ]
    assert lines(run(make_config(OPT_IN), ERRORS), "EXC001") == []


CONVERTED = """\
fn f(x: R) -> Result<i32, E> {
    let a = match x { Ok(v) => v, Err(e) => return Err(e) };
    let b = match x { Ok(v) => v, Err(e) => return Err(Wrapped::new(e)) };
    let c = match x { Ok(v) => v, Err(e) => bail!("failed: {e}") };
    let d = match x { Ok(v) => v, Err(_) => return Err(Bad) };
    let g = match x { Ok(v) => v, Err(_) => bail!("failed") };
    let h = match x { Ok(v) => v, Err(_) => 0 };
    let i = match x { Ok(v) => v, Err(_) => return Ok(None) };
    let j = match x { Ok(v) => v, Err(_) => String::new() };
    let k = match x { Ok(v) => v, Err(_) => compute() };
    let l = x.unwrap_or_else(|_| 0);
    let m = x.unwrap_or_else(|e| { eprintln!("{}", e); exit(1) });
    Ok(a)
}
"""


def test_exc002_and_def005_on_what_a_handler_returns(make_config: Any) -> None:
    result = run(make_config(OPT_IN), CONVERTED)
    assert lines(result, "EXC002", "DEF005") == [
        ("EXC002", 5),
        ("EXC002", 6),
        ("DEF005", 7),
        ("DEF005", 8),
        ("DEF005", 9),
        ("DEF005", 11),
    ]
    messages = dict((line, message) for _rule, line, message in found(result, "EXC002", "DEF005"))
    assert messages[5] == "Err handler replaces the error without preserving its cause: Err(Bad)"
    assert (
        messages[6]
        == 'Err handler replaces the error without preserving its cause: bail!("failed")'
    )
    assert messages[11].startswith(
        "unwrap_or_else closure converts the error into a fallback value: 0"
    )


CATCH = """\
use std::panic;
fn f() {
    let r = panic::catch_unwind(|| run());
    let s = std::panic::catch_unwind(AssertUnwindSafe(|| run()));
}
"""


def test_exc001_catch_unwind(make_config: Any) -> None:
    result = run(make_config(OPT_IN), CATCH)
    assert lines(result, "EXC001") == [("EXC001", 3), ("EXC001", 4)]
    assert "broad catch of 'panic' is not approved" in found(result, "EXC001")[0][2]


def test_a_boundary_approves_catch_unwind(make_config: Any) -> None:
    boundary = (
        OPT_IN + "\n[[tool.shockharness.rules.exceptions.boundaries]]\n"
        'path = "src/**"\nlanguage = "rust"\nexception = "panic"\n'
        'reason = "the plugin host survives a plugin that panics"\n'
    )
    assert lines(run(make_config(boundary), CATCH), "EXC001") == []


DEFAULTS = """\
use std::env;
fn f(m: Map, o: Option<i32>, r: R) {
    let a = m.get(k).unwrap_or(&0);
    let b = m.get(k).cloned().unwrap_or_default();
    let c = m.entry(k).or_insert(0);
    let d = m.entry(k).or_default();
    let e = o.unwrap_or(5);
    let g = o.unwrap_or_default();
    let h = o.unwrap_or_else(|| compute());
    let i = o.map_or(false, |v| v > 1);
    let j = r.unwrap_or_else(|e| report(e));
    let k = o.map_or_else(|| 3, |v| v);
    let l = env::var("HOME").unwrap_or_default();
    let n = std::env::var("PORT").unwrap_or("80".to_string());
    let p = env::var("USER").unwrap_or_else(|_| "x".into());
    let q = env::var("OPT").ok();
    let s = env::var("REQ")?;
    let t = env::var("REQ").unwrap();
    let u = o.unwrap();
}
"""


def test_defaults_on_rust(make_config: Any) -> None:
    result = run(make_config(OPT_IN), DEFAULTS)
    assert lines(result, "DEF002", "DEF004", "DEF005", "DEF006") == [
        ("DEF002", 3),
        ("DEF002", 4),
        ("DEF002", 5),
        ("DEF002", 6),
        ("DEF004", 7),
        ("DEF004", 8),
        ("DEF004", 9),
        ("DEF004", 10),
        ("DEF004", 12),
        ("DEF006", 13),
        ("DEF006", 14),
        ("DEF006", 15),
        ("DEF006", 16),
    ]
    messages = {
        line: message for _rule, line, message in found(result, "DEF002", "DEF004", "DEF006")
    }
    assert messages[3].startswith("m.get(k) falls back to &0 when the key is missing")
    assert messages[7].startswith("o falls back to 5 when None or an error")
    assert messages[8].startswith("o falls back to the type's default")
    assert messages[14].startswith('environment variable "PORT" falls back to "80".to_string()')
    assert messages[16] == "environment variable read as optional; a missing one is None"


def test_a_closure_that_never_returns_is_no_fallback(make_config: Any) -> None:
    text = """\
fn f(m: Map, o: Option<i32>) {
    let a = m.get(k).unwrap_or_else(|| {
        panic!("{} missing", k)
    });
    let b = o.unwrap_or_else(|| unreachable!());
    let c = o.unwrap_or_else(|| std::process::exit(2));
    let d = o.unwrap_or_else(|| { eprintln!("none"); 0 });
}
"""
    assert lines(run(make_config(OPT_IN), text), "DEF002", "DEF004") == [("DEF004", 7)]


def test_a_macro_is_shown_as_written(make_config: Any) -> None:
    text = "fn f(m: M) { let a = m.entry(k).or_insert(vec![]); }\n"
    (message,) = [m for _r, _l, m in found(run(make_config(OPT_IN), text), "DEF002")]
    assert "falls back to vec![] when" in message


def test_stub001(make_config: Any) -> None:
    text = (
        'fn a() { todo!() }\nfn b() { unimplemented!("later {}", x); }\nfn c() { unreachable!() }\n'
    )
    assert found(run(make_config(OPT_IN), text), "STUB001") == [
        ("STUB001", 1, "a raises 'not implemented' instead of doing the work: todo!()"),
        (
            "STUB001",
            2,
            "b raises 'not implemented' instead of doing the work: unimplemented!(\"later {}\", x)",
        ),
    ]


PREDICATES = """\
pub fn is_ready() -> bool { true }
fn has_access(user: &User) -> bool { return true; }
fn is_real() -> bool { check() }
fn allow_all() -> bool { false }
fn answer() -> bool { true }
struct S;
impl S { fn can_run(&self) -> bool { true } }
trait Hook { fn should_run(&self) -> bool { true } fn is_switch(&self) -> bool; }
impl Hook for S { fn is_switch(&self) -> bool { true } }
trait Lonely { fn is_lonely(&self) -> bool { true } }
"""


def test_stub003(empty_root: Path, make_config: Any) -> None:
    (empty_root / "lib.rs").write_text(PREDICATES, encoding="utf-8")
    report = analyze_paths([empty_root], empty_root, make_config(OPT_IN), OPTIONS)
    assert [f.span.line for f in report.findings if f.rule_id == "STUB003"] == [1, 2, 7, 10]


def test_bool001(make_config: Any) -> None:
    text = (
        "fn f() {\n"
        "    open(path, true);\n"
        "    only(true);\n"
        "    assert!(a, true);\n"
        "    x.map_or(false, |v| v);\n"
        "    flag.store(true, Ordering::SeqCst);\n"
        "    s.configure(1, false);\n"
        "}\n"
    )
    result = found(run(make_config(OPT_IN), text), "BOOL001")
    assert [(line, message.split(";")[0]) for _r, line, message in result] == [
        (2, "a Boolean literal is passed as positional argument 2 of open(...)"),
        (7, "a Boolean literal is passed as positional argument 2 of s.configure(...)"),
    ]


PROCESSES = """\
use std::process::Command;
use tokio::process::Command as Async;
fn f(user: &str) -> R {
    Command::new("sh").arg("-c").arg(format!("rm {user}")).status()?;
    Command::new("sh").args(["-c", "ls"]).status().unwrap();
    let _ = Command::new("git").arg("pull").status();
    Command::new("git").arg("pull").spawn()?;
    let out = Command::new("git").arg("log").output()?;
    let ok = Command::new("git").status()?.success();
    Async::new("cargo").status().await?;
}
fn g() -> Output { Command::new("git").output().unwrap() }
fn h() { let c = Command::new("git"); run(c); }
"""


def test_process001(make_config: Any) -> None:
    result = found(run(make_config(OPT_IN), PROCESSES), "PROCESS001")
    assert [line for _r, line, _m in result] == [4, 5, 6, 7, 10]
    assert "runs a shell command built from data" in result[0][2]
    assert "nothing here checks it" in result[1][2]


SLEEPS = """\
use std::thread::{self, sleep};
use std::time::Duration;
use tokio::time;
fn f() {
    sleep(Duration::from_secs(1));
    thread::sleep(pause);
    while !ready() { std::thread::sleep(Duration::from_millis(5)); }
    thread::sleep(Duration::from_secs(0));
    thread::sleep(Duration::ZERO);
    my_sleep(1);
    other.sleep(1);
}
async fn g() { time::sleep(wait).await; tokio::time::sleep(wait).await; }
"""


def test_sleep001(make_config: Any) -> None:
    result = found(run(make_config(OPT_IN), SLEEPS), "SLEEP001")
    assert [line for _r, line, _m in result] == [5, 6, 7, 13, 13]
    assert result[2][2].startswith("polls with a fixed sleep in a loop")


def test_magic003_sentinels(make_config: Any) -> None:
    text = (
        "fn f() -> i32 {\n"
        "    let found = -1;\n"
        "    v.nth(-1);\n"
        "    use_it(-1);\n"
        "    s.limit = -1;\n"
        "    return -1;\n"
        "}\n"
    )
    result = lines(run(make_config(OPT_IN), text), "MAGIC003")
    assert result == [("MAGIC003", 2), ("MAGIC003", 4), ("MAGIC003", 5), ("MAGIC003", 6)]


def test_magic004_and_magic005(make_config: Any) -> None:
    text = (
        "const TWO: u32 = 2;\n"
        "fn f() {\n"
        '    let a = "  ".len();\n'
        '    let b = "30".parse::<i32>();\n'
        '    let c = i32::from_str("30");\n'
        '    let d = serde_json::from_str("[2, 3]");\n'
        "    let e = name.parse::<i32>();\n"
        "}\n"
    )
    result = run(make_config(OPT_IN), text)
    assert lines(result, "MAGIC004", "MAGIC005") == [
        ("MAGIC004", 1),
        ("MAGIC005", 3),
        ("MAGIC005", 4),
        ("MAGIC005", 5),
        ("MAGIC005", 6),
    ]


def test_strings_are_placed() -> None:
    facts = facts_of(
        '#[serde(rename = "attr")]\n'
        "struct S;\n"
        "fn f(x: &str) {\n"
        '    open("arg");\n'
        '    println!("message");\n'
        '    x.expect("expected");\n'
        '    if x == "cmp" {}\n'
        '    match x { "pat" | "alt" => {} _ => {} }\n'
        '    m["key"];\n'
        '    let v = "val";\n'
        '    custom!("opaque");\n'
        "}\n"
    )
    assert [(s.value, s.kind, s.callee) for s in facts.strings] == [
        ("arg", "argument", "open"),
        ("message", "argument", "println!"),
        ("expected", "argument", "expect!"),
        ("cmp", "compare", ""),
        ("pat", "compare", ""),
        ("alt", "compare", ""),
        ("key", "subscript", ""),
        ("val", "value", ""),
    ]


@pytest.mark.parametrize("name", ["println", "error", "bail"])
def test_magic002_leaves_messages_out(empty_root: Path, make_config: Any, name: str) -> None:
    body = f'fn f(s: &str) {{ if s == "chasing" {{ }} {name}!("chasing"); }}\n'
    for index in range(4):
        (empty_root / f"m{index}.rs").write_text(body, encoding="utf-8")
    report = analyze_paths([empty_root], empty_root, make_config(OPT_IN), OPTIONS)
    (finding,) = [f for f in report.findings if f.rule_id == "MAGIC002"]
    assert "4 times" in finding.message


def test_the_rules_follow_the_test_role(make_config: Any) -> None:
    exempt = (
        OPT_IN + '\n[[tool.shockharness.overrides]]\nroles = ["test"]\ndisable = ["EXC002"]\n'
        'reason = "a test may ignore what it does not assert"\n'
    )
    text = "#[test]\nfn t() { let _ = f(); }\nfn p() { let _ = f(); }\n"
    assert lines(run(make_config(exempt), text), "EXC002") == [("EXC002", 3)]
