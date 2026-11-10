# Rust as a fifth language

Status: **accepted (Tom, 2026-11-10: every recommendation; question 7, which project, left
open); R1 built (decision 57); R2 built (decision 58; question 5 answered by measuring: no
`unwrap` rule).** R3 built (decision 59). R4 built (decision 60): all four milestones are done.

## Recommendation in one paragraph

Add **Rust** as a fifth language, `rust`, with its own extractors, parsed with
**`tree-sitter-rust` 0.24.2**. It is the tree-sitter organization's grammar, MIT
licensed, ships abi3 wheels, and uses language ABI 15, the same as our pinned core
(`tree-sitter>=0.25.1,<0.26`). It is syntax-only like the other four languages: no
`rustc`, `cargo` or rust-analyzer at run time. **Don't duplicate what the compiler and
Clippy already enforce** (unused results, dead code, most style). ShockHarness's value on
Rust is the same as everywhere: an agent's ways of making checks pass without the code
being right. In Rust those are swallowed errors, defaults that hide failures, stubs,
tests that were skipped or emptied, and lints switched off. Make Rust **opt-in**
(`**/*.rs` not in the default `include`) as C# is, and turn rules on one family at a time
with fixtures and a measurement. Build it in four milestones, **R1 to R4**, as Godot
was.

## 1. What Rust changes

Rust has no exceptions, no `null`, no truthiness, no parameter defaults and no import
time. Several families have no Rust form, and the ones that do take a new shape.

* **Errors are values.** `Result` and `Option` carry failure, `?` propagates it, and a
  panic ends the thread. The exception families map onto the ways an error is silenced:
  * `let _ = fallible();` and a statement ending in `.ok();` discard the error. These
    are exactly the forms the compiler's `unused_must_use` warning stops seeing.
  * `Err(_) => {}` arms and `if let Err(_) = x {}` do nothing with it.
  * `.unwrap_or_default()`, `.unwrap_or(v)` and `.unwrap_or_else(|_| v)` on a `Result`
    turn an error into a default (DEF005).
  * `std::panic::catch_unwind` is the one real catch (EXC001's broad catch).
* **Defaults.**
  * `map.get(k).unwrap_or(&d)`, `.cloned().unwrap_or_default()` and the `HashMap`
    `entry(...).or_insert(...)` reads are DEF002.
  * `Option::unwrap_or(v)` is the nullish fallback (DEF004).
  * `env::var("X").unwrap_or_else(|_| ...)` and `.unwrap_or("dev".into())` are DEF006.
  * DEF001 (no parameter defaults) and DEF003 (no truthiness) do not apply.
* **Panics and stubs.** `todo!()` and `unimplemented!()` are STUB001. `unwrap()`,
  `expect()` and `panic!` in production code are Clippy's restriction lints
  (`unwrap_used`, off by default). Whether ShockHarness should report them is question 5:
  it could be very noisy, so measure first.
* **Macros.** tree-sitter leaves a macro's arguments as an unparsed token tree. Code
  inside `vec![...]`, `format!(...)`, `assert_eq!(...)` and `println!(...)` would be
  invisible to the rules. This needs a decision, and it is R1's first task, as `#if` was
  for C#. Proposed: re-parse the arguments of the standard function-like macros
  (`assert!`, `assert_eq!`, `assert_ne!`, `debug_assert*!`, `vec!`, `format!`, `write!`,
  `writeln!`, `print*!`, `eprint*!`, `panic!`, `matches!`) as expressions. Leave other
  macros, and `macro_rules!` bodies, as token trees, and list the share of code inside
  them in the coverage. Measure that share on the corpus before deciding.
* **Tests live inside production files.** Unit tests sit in `#[cfg(test)] mod tests`
  in the same file as the code, so a per-file role is wrong for Rust. Proposed: **role
  regions**.
  * An item under `#[cfg(test)]`, or marked `#[test]`, has the test role. A finding
    inside it is judged by the test role's rules. VERIFY001/VERIFY004 and ROLE001 read
    its cases.
  * Files under `tests/` and `benches/` stay test by glob, `examples/**` is
    production, and `build.rs` is config.
  * This is the one architectural change: roles today are per file. It is question 3.
* **Numbers.**
  * MAGIC001 named definitions are `const`, `static`, explicit enum discriminants, and
    array lengths in a type (`[u8; 32]`). Those type lengths are left to MAGIC001's
    annotation setting, decided on the measurement.
  * Literal forms to fold: suffixes (`1u8`, `2.0f32`), separators (`1_000`), and
    `0x`/`0o`/`0b` prefixes. A range's `0..n` and `1..` count as 0 and 1 as elsewhere.
* **Types.** The compiler checks every type, so TYPE002 does not apply. TYPE001's escape
  hatches are:
  * `unsafe` blocks and functions, and `std::mem::transmute`;
  * a numeric `as` cast that can truncate or wrap (`x as u8`, approximate without types);
  * a crate-wide `#![allow(...)]` of a correctness lint.

## 2. The parser

`tree-sitter-rust` 0.24.2: MIT, published to PyPI by the tree-sitter organization on
2026-03-27, abi3 wheels for CPython 3.9 and later on the same platforms as the other
grammars, `LANGUAGE_VERSION 15` in its `parser.c` (checked at the v0.24.2 tag). The pin
would be `tree-sitter-rust>=0.24.2,<0.25`. Its declared optional core is
`tree-sitter~=0.22`, which our pinned 0.25 satisfies. Before R1 I would also confirm in a
scratch environment that it loads with tree-sitter 0.25.2 on every supported CPython. I
have not installed it anywhere.

## 3. How each rule family maps onto Rust

| Family | Rust form | Milestone |
|---|---|---|
| MAGIC001, MAGIC003-005 | literals outside `const`/`static`/enum values; suffixes and separators folded | R1, R2 |
| MAGIC002 | string literals repeated across files (map keys, `env::var` names, error codes) | R2 |
| CPLX001-004, CPLX006 | `fn`, methods in `impl` and `trait`, closures; `match` arms, `if let`/`while let`, `loop`/labelled `break` as branches; `?` not counted (it is propagation, not a decision) | R1 |
| CPLX005 | the module graph: `mod` declarations and the file layout (`a.rs`, `a/mod.rs`), `use crate::`, `super::`, `self::`, and workspace crates by `Cargo.toml` | R3 |
| SUPP001/002 | `// shockharness: ignore[...]` comments as everywhere | R1 |
| EXC001 | `catch_unwind` | R2 |
| EXC002 | `let _ = fallible();`, a statement `x.ok();`, `Err(_) => {}` and empty `if let Err(_)` | R2 |
| EXC003-006 | no Rust form (no try scope, no finally, no exception classes) | — |
| DEF002, DEF004-006 | the `unwrap_or*` family on `Option`/`Result`, map reads with defaults, `env::var` with defaults | R2 |
| DEF001, DEF003 | no Rust form | — |
| RESULT001 | mostly the compiler's `unused_must_use`; ShockHarness adds the `let _ =` bypass under EXC002 instead | — |
| STUB001 | `todo!()`, `unimplemented!()` | R2 |
| STUB002 | a mocking crate (`mockall`, `mockito`) used outside `#[cfg(test)]` | R3 |
| STUB003 | a check-named function whose body is `true` | R2 |
| BOOL001 | positional `true`/`false` with more than one argument | R2 |
| STATE001 | `static mut`, and a `static` of `Mutex`/`RwLock`/`OnceLock`/atomics written from functions | R3 |
| IMPORT001, ASSERT002 | no Rust form (no import time; `debug_assert!` is compiled out by design) | — |
| ASYNC001/002 | a future created and dropped (`let _ = async_fn();` never runs); a `tokio::spawn` handle dropped | R3 |
| PROCESS001 | `Command::new("sh").arg("-c").arg(format!(...))`; `.status()`/`.output()` whose result is not checked with `.success()` | R2 |
| SLEEP001 | `std::thread::sleep`, `tokio::time::sleep`, `async_std::task::sleep`; zero delays excluded | R2 |
| TYPE001 | `unsafe`, `transmute`, truncating `as`, crate-wide `#![allow]` of a correctness lint | R4 |
| VERIFY001 | `#[ignore]`, `#[ignore = "..."]` | R4 |
| VERIFY002 | `#[allow(...)]`, `#![allow(...)]` (file scope), `#[allow(clippy::all)]` (blanket); `#[expect(...)]` is narrow | R4 |
| VERIFY003 | `Cargo.toml` `[lints.rust]`, `[lints.clippy]`, `[workspace.lints]` lowered (`forbid` > `deny` > `warn` > `allow`); `clippy.toml` thresholds raised; `-D warnings` removed from `.cargo/config.toml` `rustflags`; a crate's `#![deny(...)]` removed | R4 |
| VERIFY004, ROLE001 | test cases `#[test]`, `#[tokio::test]`, `#[rstest]`, `proptest!`; assertions `assert*!`, `prop_assert*!`; tautologies `assert!(true)`, `assert_eq!(x, x)` | R4 |
| VERIFY006 | an integration test in `tests/` deleted while the crate items it `use`s remain (resolvable, unlike C#) | R4 |
| DEAD001/002 | not ported: `rustc`'s `dead_code` already reports private and crate-private items, test-only callers included. Report `#![allow(dead_code)]` under VERIFY002 instead | — |
| DUP001/002 | function shapes, as for Python and JavaScript | R3 |
| INPUT, PROP, CALL001, IMPORT002, DOM | later, on demand | — |

## 4. Milestones

Each milestone ends as the others do: fixtures, unit tests, the self-gate, an entry in
STATUS.md and CHANGELOG.md, and a measurement on the corpus.

* **R1, the adapter and facts.**
  * The dependency (once approved), `registry.RUST`, `.rs` in discovery, and
    `**/target/**` excluded.
  * Roles: `benches/**` test, `build.rs` config, and the role regions for
    `#[cfg(test)]`.
  * Facts: parse failures, comments, numbers and named definitions, and functions with
    their control trees, calls and locals.
  * Rules on: MAGIC001, CPLX001-004, CPLX006, SUPP001/002.
  * First task: parse the corpus, and decide on macros from the measured share of code
    inside token trees.
* **R2, errors, defaults and stubs.** EXC001/002, DEF002 and DEF004-006, STUB001,
  STUB003, BOOL001, PROCESS001, SLEEP001, MAGIC002-005, and the `unwrap`/`expect`
  measurement for question 5.
* **R3, the module graph.** `mod`/`use` resolution and workspaces, the call graph
  (`Type::f`, `self.f()`, trait methods by name, approximate), CPLX005, STUB002,
  STATE001, ASYNC001/002, DUP001/002.
* **R4, tests and policy.** Test cases and markers, VERIFY001/002/004/006, ROLE001,
  TYPE001, and the `Cargo.toml`/`clippy.toml`/`.cargo/config.toml` reader for VERIFY003.

**Fixtures.** Hand-written `.rs` files under `tests/fixtures/rust/`, and from R3 a small
Cargo workspace (two crates, a `tests/` directory, `#[cfg(test)]` modules, a
`clippy.toml`). The suite needs no Rust toolchain. Where one is installed, `cargo check`
on the fixture workspace confirms the fixtures are real Rust, run by hand and recorded in
STATUS.md.

**Measurement.** Open-source Rust cloned into scratch space, read only and never
committed. Candidates, all MIT or MIT/Apache-2.0:

* `BurntSushi/ripgrep`: a mature CLI with a workspace of crates;
* `sharkdp/fd`: a smaller CLI;
* `tokio-rs/mini-redis`: async code, for the ASYNC rules.

For each: parse failures (target 0), the share of code inside macro token trees,
findings per rule per thousand lines, and samples of each new rule's findings read by
hand. Then your own Rust code, if there is any, decides the defaults.

## Questions for Tom

1. **The package.** May `tree-sitter-rust` (`>=0.24.2,<0.25`, MIT, published by the
   tree-sitter organization) become the fifth runtime dependency, from R1 on?
2. **Compiler and Clippy.** Stay syntax-only, with no `cargo` or `rustc` at run time? And
   leave alone what the compiler and Clippy enforce (dead code, unused results), while
   reporting when their lints are switched off?
3. **Inline tests.** Treat items under `#[cfg(test)]` and `#[test]` as the test role
   (role regions inside a file)? Recommended. The alternative is per-file roles only,
   where inline tests are judged as production code and VERIFY001/004 see only `tests/`.
4. **Opt-in.** Keep `**/*.rs` out of the default `include`, as for C#? Recommended.
5. **`unwrap` and `expect`.** Measure a panic-in-production rule in R2 before deciding?
   Recommended. Or leave it to Clippy's `unwrap_used`?
6. **Downloads for measurement.** May I clone ripgrep, fd and mini-redis into scratch
   space (read only, never committed)?
7. **What is it for?** Is there a Rust project this should serve first (a path), and
   does it use async (tokio), a workspace, or a mocking crate? That decides what comes
   first after R1.
8. **Order.** R1, then R2, R3 and R4?
