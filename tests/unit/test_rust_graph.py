"""R3: the Rust module tree, call graph, CPLX005, STUB002, STATE001, ASYNC001, ASYNC002 and
DUP001/DUP002 (spec 21.1 decision 59)."""

from pathlib import Path
from typing import Any

from shockharness.analysis import CACHE_BYPASSED, AnalysisOptions
from shockharness.api import analyze_paths
from shockharness.complexity.callgraph import ModuleInput, build_call_graph
from shockharness.complexity.metrics import measure_units
from shockharness.config import load_bundled_defaults
from shockharness.ir.model import ModuleFacts
from shockharness.ir.rust import extract_rust_facts
from shockharness.source import SourceText

OPTIONS = AnalysisOptions(inline_suppressions=True, cache=CACHE_BYPASSED)
OPT_IN = 'include = ["**/*.rs"]\n'
DUPLICATES = OPT_IN + "\n[tool.shockharness.rules.duplicates]\nenabled = true\n"


def facts_of(text: str, path: str = "src/lib.rs") -> ModuleFacts:
    return extract_rust_facts(SourceText.from_text(text), path)


def graph_of(files: dict[str, str], libraries: dict[str, str]) -> Any:
    complexity = load_bundled_defaults()["complexity"]
    modules = []
    crate_names = {**dict.fromkeys(files, ""), **libraries}
    for path, text in files.items():
        facts = facts_of(text, path)
        assert facts.parse_failure is None
        modules.append(
            ModuleInput(
                path,
                "rust",
                measure_units(path, facts.functions, complexity),
                facts.imports,
                facts.bindings,
                facts.receivers,
                facts.rust_structure,
                crate_names[path],
            )
        )
    return build_call_graph(modules)


def module_edges(graph: Any) -> list[tuple[str, str]]:
    return sorted((e.source, e.target) for e in graph.module_edges)


def calls(graph: Any) -> set[tuple[str, str, str]]:
    return {(e.source, e.target.identifier, e.confidence) for e in graph.edges}


TREE = {
    "src/lib.rs": """\
pub mod net;
mod util;
pub use net::client::Client;
pub fn run() { util::helper(); net::client::connect(); }
""",
    "src/net/mod.rs": "pub mod client;\npub fn up() { client::connect(); }\n",
    "src/net/client.rs": """\
use crate::util;
use super::up;
use std::io;
pub struct Client;
impl Client {
    pub fn new() -> Self { Client }
    pub fn go(&self) { self.step(); Self::new(); }
    fn step(&self) {}
}
pub fn connect() { util::helper(); up(); let c = Client::new(); c.go(); }
""",
    "src/util.rs": "pub fn helper() {}\n",
    "src/main.rs": "use demo::{run, Client};\nfn main() { run(); Client::new(); }\n",
}


def test_modules_are_found_through_mod_declarations() -> None:
    graph = graph_of(TREE, {"src/lib.rs": "demo"})
    assert module_edges(graph) == [
        ("src/lib.rs", "src/net/client.rs"),
        ("src/lib.rs", "src/util.rs"),
        ("src/main.rs", "src/lib.rs"),
        ("src/main.rs", "src/net/client.rs"),
        ("src/net/client.rs", "src/net/mod.rs"),
        ("src/net/client.rs", "src/util.rs"),
        ("src/net/mod.rs", "src/net/client.rs"),
    ]


def test_calls_resolve_through_paths_and_types() -> None:
    edges = calls(graph_of(TREE, {"src/lib.rs": "demo"}))
    for edge in (
        ("src/lib.rs::run", "src/util.rs::helper", "resolved"),
        ("src/lib.rs::run", "src/net/client.rs::connect", "resolved"),
        ("src/net/client.rs::connect", "src/util.rs::helper", "resolved"),
        ("src/net/client.rs::connect", "src/net/mod.rs::up", "resolved"),
        ("src/net/client.rs::connect", "src/net/client.rs::Client.new", "resolved"),
        ("src/net/client.rs::connect", "src/net/client.rs::Client.go", "resolved"),
        ("src/net/client.rs::Client.go", "src/net/client.rs::Client.step", "resolved"),
        ("src/net/client.rs::Client.go", "src/net/client.rs::Client.new", "resolved"),
        ("src/main.rs::main", "src/lib.rs::run", "resolved"),
        ("src/main.rs::main", "src/net/client.rs::Client.new", "resolved"),
    ):
        assert edge in edges, edge


def test_a_non_mod_rs_file_finds_its_children_beneath_it() -> None:
    files = {
        "src/lib.rs": "mod a;\n",
        "src/a.rs": "mod b;\nuse b::f;\npub fn g() { f(); }\n",
        "src/a/b.rs": "pub fn f() {}\n",
    }
    assert ("src/a.rs", "src/a/b.rs") in module_edges(graph_of(files, {}))


def test_a_path_attribute_and_inline_modules() -> None:
    files = {
        "src/lib.rs": (
            '#[path = "other/place.rs"]\nmod moved;\n'
            "mod inline {\n    pub mod deep;\n    pub fn f() { deep::g(); }\n}\n"
            "fn h() { moved::m(); inline::f(); }\n"
        ),
        "src/other/place.rs": "pub fn m() {}\n",
        "src/inline/deep.rs": "pub fn g() {}\n",
    }
    edges = calls(graph_of(files, {}))
    assert ("src/lib.rs::h", "src/other/place.rs::m", "resolved") in edges
    assert ("src/lib.rs::h", "src/lib.rs::inline.f", "resolved") in edges
    assert ("src/lib.rs::inline.f", "src/inline/deep.rs::g", "resolved") in edges


def test_globs_and_the_trait_a_type_implements() -> None:
    files = {
        "src/lib.rs": (
            "mod a;\nmod b;\nuse a::*;\nfn f(s: S) { helper(); s.provided(); s.own(); }\n"
        ),
        "src/a.rs": (
            "pub fn helper() {}\npub struct S;\n"
            "pub trait T { fn provided(&self) {} }\nimpl T for S {}\n"
            "impl S { pub fn own(&self) {} }\n"
        ),
        "src/b.rs": "",
    }
    edges = calls(graph_of(files, {}))
    assert ("src/lib.rs::f", "src/a.rs::helper", "resolved") in edges
    assert ("src/lib.rs::f", "src/a.rs::T.provided", "probable") in edges
    assert any(s == "src/lib.rs::f" and t == "src/a.rs::S.own" for s, t, _c in edges)


def test_external_paths_and_test_code_make_no_edge() -> None:
    files = {
        "src/lib.rs": "mod a;\nuse std::fs;\npub fn f() { fs::read(p); }\n",
        "src/a.rs": (
            "use crate::f;\n#[cfg(test)]\nmod tests {\n    use crate::a;\n"
            "    #[test] fn t() { crate::f(); }\n}\n"
        ),
    }
    edges = module_edges(graph_of(files, {}))
    assert edges == [("src/a.rs", "src/lib.rs")]
    files["src/a.rs"] = (
        "#[cfg(test)]\nmod tests {\n    use crate::f;\n    #[test] fn t() { f(); }\n}\n"
    )
    assert module_edges(graph_of(files, {})) == []


def project(root: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def report_of(root: Path, make_config: Any, config: str, files: dict[str, str]) -> Any:
    project(root, files)
    return analyze_paths([root], root, make_config(config), OPTIONS)


def test_cplx005_a_cycle_and_a_workspace_crate(empty_root: Path, make_config: Any) -> None:
    files = {
        "core/Cargo.toml": '[package]\nname = "my-core"\n',
        "core/src/lib.rs": "pub mod a;\npub mod b;\n",
        "core/src/a.rs": "use crate::b::g;\npub fn f() { g(); }\n",
        "core/src/b.rs": "use crate::a::f;\npub fn g() { f(); }\n",
        "app/Cargo.toml": '[package]\nname = "app"\n',
        "app/src/main.rs": "use my_core::a::f;\nfn main() { f(); }\n",
    }
    report = report_of(empty_root, make_config, OPT_IN, files)
    (cycle,) = [f for f in report.findings if f.rule_id == "CPLX005"]
    assert "module import cycle of 2 Rust module(s)" in cycle.message
    assert "whose use of" in cycle.message
    edges = {(e["from"], e["to"]) for e in report.metrics["graph"]["module_edges"]}
    assert ("app/src/main.rs", "core/src/a.rs") in edges


def test_stub002(empty_root: Path, make_config: Any) -> None:
    files = {
        "src/lib.rs": (
            "use mockall::predicate::eq;\nuse crate::tests::helper;\nuse std::fs;\n"
            "#[cfg(test)]\nmod t {\n    use mockall::mock;\n}\n"
        ),
    }
    report = report_of(empty_root, make_config, OPT_IN, files)
    found = [(f.span.line, f.message) for f in report.findings if f.rule_id == "STUB002"]
    assert [line for line, _m in found] == [1, 2]
    assert "'mockall' is a mocking or fake-data library" in found[0][1]


def test_state001(empty_root: Path, make_config: Any) -> None:
    files = {
        "src/lib.rs": """\
static mut COUNT: u32 = 0;
static TOTAL: AtomicUsize = AtomicUsize::new(0);
static LOCK: Mutex<Vec<u8>> = Mutex::new(Vec::new());
static NAME: &str = "x";
static UNUSED: AtomicBool = AtomicBool::new(false);
fn a() { unsafe { COUNT += 1; } }
fn b() { TOTAL.fetch_add(1, Ordering::SeqCst); }
fn c() { LOCK.lock().unwrap().push(1); }
fn d() -> usize { TOTAL.load(Ordering::SeqCst) }
"""
    }
    report = report_of(empty_root, make_config, OPT_IN, files)
    found = [f.message for f in report.findings if f.rule_id == "STATE001"]
    assert found == [
        "static COUNT is mutable shared state: written by a",
        "static TOTAL is mutable shared state: written by b",
        "static LOCK is mutable shared state: written by c",
    ]


ASYNC = """\
use tokio::task;
async fn work() {}
fn plain() {}
struct S;
impl S { async fn go(&self) {} fn run(&self) { self.go(); } }
async fn f() {
    work();
    let _ = work();
    work().await;
    plain();
    tokio::spawn(work());
    task::spawn_blocking(plain);
    let handle = tokio::spawn(work());
    let _ = tokio::spawn(work());
    set.spawn(work());
    tokio::time::sleep(wait);
}
"""


def test_async001_and_async002(empty_root: Path, make_config: Any) -> None:
    report = report_of(empty_root, make_config, OPT_IN, {"src/lib.rs": ASYNC})
    found = [(f.rule_id, f.span.line) for f in report.findings if f.rule_id.startswith("ASYNC")]
    assert sorted(found) == [
        ("ASYNC001", 5),
        ("ASYNC001", 7),
        ("ASYNC001", 8),
        ("ASYNC001", 16),
        ("ASYNC002", 11),
        ("ASYNC002", 12),
        ("ASYNC002", 14),
    ]
    messages = {f.span.line: f.message for f in report.findings if f.rule_id == "ASYNC001"}
    assert messages[7].startswith("work(...) is async; its future is created and thrown away")


SHAPE = """\
fn {name}(items: &[u8]) -> usize {{
    let mut total = 0;
    for item in items {{
        total += usize::from(*item) + {extra};
    }}
    println!("{{}}", total);
    total
}}
"""


def test_dup001_and_dup002(empty_root: Path, make_config: Any) -> None:
    files = {
        "src/a.rs": SHAPE.format(name="sum_all", extra=2),
        "src/b.rs": SHAPE.format(name="sum_all", extra=2),
        "src/c.rs": SHAPE.format(name="add_up", extra=9).replace("println", "eprintln"),
        "src/d.rs": SHAPE.format(name="add_up", extra=9),
        "src/e.rs": "struct A;\nimpl T for A {\n" + SHAPE.format(name="same", extra=3) + "}\n",
        "src/f.rs": "struct B;\nimpl T for B {\n" + SHAPE.format(name="same", extra=3) + "}\n",
    }
    report = report_of(empty_root, make_config, DUPLICATES, files)
    found = sorted((f.rule_id, f.path) for f in report.findings if f.rule_id.startswith("DUP"))
    assert found == [("DUP001", "src/a.rs"), ("DUP002", "src/c.rs")]
