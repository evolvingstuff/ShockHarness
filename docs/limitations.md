# Limitations

Stated so that a clean report is never read as more than it is.

## Coverage

* Only the error-severity rules (`MAGIC001`, `EXC001`-`EXC003`, `DEF001`-`DEF006`
  outside their review shapes, `SUPP001`) fail a gate under the defaults. A passing
  gate means "no magic numbers, no unapproved or suppressing catches, no
  over-wide approved try blocks, no recognized default or fallback shapes, and no
  bad suppressions", nothing more: the complexity family and every guardrail
  rule are advisory (warning or review) and a passing gate says nothing about
  them.
* Python syntax coverage is exactly the host interpreter's `ast`. Running on
  3.11 cannot parse 3.12-only syntax; such files are parse failures, not clean.
  The same holds for a tree the host's parser cannot build: on CPython 3.11 an
  expression a few thousand terms long raises `RecursionError` inside `ast.parse`
  and the file is a parse failure (`RecursionError: nested too deeply ...`);
  3.12 and later parse it. The report records `coverage.host_python`.
* JavaScript coverage is the pinned `tree-sitter-javascript` grammar (ESM,
  CommonJS, JSX). TypeScript coverage (H-TS) is the pinned
  `tree-sitter-typescript` grammar (`.ts`, `.mts`, `.cts`; `.tsx` with its TSX
  grammar), read by the JavaScript extractors; see TypeScript below. A file
  that an `include` pattern matches but no adapter parses (`.vue`, `.svelte`,
  `.pyx`) is an *unsupported source*: `unsupported_sources` (`warn` in `strict`
  and `recommended`: listed under `coverage.unsupported_sources` with a warning
  line; `fail`: an analysis failure and exit 3; `ignore` in `minimal`) is how a
  project notices that a file left the policy. An `include` pattern that names
  an unsupported extension literally (`**/*.vue`) is still a configuration
  error.
* Only UTF-8 (with or without BOM) sources are read. Other encodings are a
  `decode_error` file status. Python's PEP 263 coding declarations are not honored.
* File roles (H1) are labels from path globs, not from file contents: a test
  helper outside the test globs is `production`, a generated file outside the
  generated globs is analyzed as written by hand. Roles never exclude a file from
  analysis; `exclude` does that.
* The `unknown` status (H1) covers what the inventory in `docs/rules.md` lists
  and nothing more. Some shapes whose verdict also rests on missing information
  are not yet unknown findings: a capture manager with one readable exception
  type and further unreadable positional arguments (`suppress(OSError, *more)`)
  is judged by the readable type alone, and a unit whose unresolved calls could
  push it over `fan_out_warn` gets no CPLX005 finding (the resolved count is
  below the threshold). Turning these into findings would add findings, so it is
  left to a later milestone.

## MAGIC001

* Strings and regular-expression literals are not inspected. `"30"`, `'42'`,
  `/\d{3}/` and `` `value 7` `` are not findings.
* Numbers produced at runtime (`int("30")`, `Number("5")`) are not detected.
* `NaN`, `Infinity`, `math.pi`, `Math.PI` are identifiers, not literals.
* The rule flags literals; it does not judge whether a named constant is
  justified. `ITERATIONS = 2` is a finding.
* JavaScript legacy octal (`017`) is decoded as octal. Strict-mode JavaScript
  rejects it, but the grammar accepts it, so the value is reported as 15.

## EXC001-EXC003

* Context managers are catches only when they are `contextlib.suppress` or a
  manager listed in `rules.exceptions.capture_managers`; a manager whose
  `__exit__` swallows but is not listed is an ordinary `with`.
* A promise rejection handler passed by reference is classified only when the
  reference is a function defined at the top level of the same module; an
  imported or computed handler is unresolved and fails closed.

* Exception identity resolution is static and best effort. It follows builtins,
  module-level imports (exact), relative imports, module-level classes and
  nested imports (approximate). It does not follow star imports, runtime
  rebinding, or names bound by `exec`/`globals()`; those are `unresolved` and
  fail closed, never guessed. An import inside a function that shadows a
  module-level import is not scoped: the last binding seen wins.
* Class hierarchies are unknown. A boundary for `OSError` does not approve
  `FileNotFoundError`; a catch of a broad library base (`requests.RequestException`)
  is flagged only for lacking a boundary, not as broad.
* JavaScript has no static exception types. The `instanceof` guard convention is
  a documented proof obligation on the handler, not a type proof: a boundary for
  `TimeoutError` approves whatever `TimeoutError` is bound to at runtime.
  `err.name === "..."`, `||`-joined guards, `switch (err.constructor)` and
  `catch ({ message })` are untyped and fail.
* Promise rejection handlers are inspected only when written inline;
  `.catch(handleError)` is opaque and fails closed. Rejections handled through
  `Promise.allSettled`, `.then(undefined, h)` with a non-function, or event
  listeners are not catches to this tool.
* EXC002 classifies handler shapes, not semantics. A handler that returns a
  variable, calls a helper, or has several statements is "other": EXC001 still
  applies but EXC002 does not say whether it hides the failure. The exception
  is a new exception raised without its cause, which is reported anywhere in a
  Python, JavaScript, TypeScript or C# handler, though not inside a nested
  function or a nested `try`, nor when a variable or a helper's result is
  thrown. A fallback value returned in one branch is not reported, and the
  branches of a Rust handler are not read. A JavaScript class given the caught
  error (`new X(msg, err)`) is taken to keep it: its constructor is not read.
  DEF005 follows
  the returned value one step (module constants, one-return helpers); anything
  further is not traced.
* EXC003 reports what the `try` body contains, not which line raises. Arguments
  of the one attributed call may contain attribute access and constants that
  cannot raise the boundary exception; nested calls in arguments are counted as
  extra operations and flagged with `approximate` confidence. `finally`,
  `else`, and context-manager `__exit__` are not inspected.
* Python `except*` groups are handled like `except`; the group's contents are
  not inspected.

## DEF001-DEF006

* The rules are syntactic. They report value-substituting *expressions* and,
  since decision 34, the two `return` statement forms of a Python membership
  fallback (`if k in m: return m[k]` then `return v`, and the `not in` order).
  Other statement spellings (`if x is None: x = v`, `if k not in m: m[k] = v`,
  an `else:` branch, a JavaScript `if (o.has(k)) return o.get(k);`) are not
  inspected; rewriting an expression into one of them silences the rule without
  changing behaviour, and the policy relies on review for that.
* Fallback helpers are found by the shape of a module-level function and
  followed only to calls by name in the same file: a helper imported from
  another module, a method, or a helper whose default is computed from a
  parameter (`default or []`) is not followed.
* Types are not inferred. `.get`, `.setdefault` and `.pop` are matched by
  method name; the receiver is "known" only when the module binds or annotates
  it as a mapping, and then only by name, not by scope. An HTTP client's
  `session.get(url, params)` is an approximate DEF002 error;
  `session.get("path")` is an approximate review finding; `session.get(url)`
  is not reported at all.
* The implicit `None` of `m.get(k)` / `os.getenv("X")` is suppressed only when
  the same expression compares the result with `None` or feeds a reported
  `or`. A check on the next statement (`if raw is None: raise`) is not seen,
  so that pattern still produces a review finding.
* `or`/`||` operands that are Boolean *variables* (`return ok || done`) look
  like values and produce approximate review findings; only syntactic Boolean
  logic (comparisons, `not`, `and`) is excluded.
* Constant-shapedness is a naming heuristic: `DEFAULT_TIMEOUT` is treated as a
  constant because of its spelling. DEF005 never uses that heuristic alone: an
  `UPPER_CASE` name a handler returns is traced only when the module binds it.
* Dataclass detection is by decorator name (`dataclass`,
  `dataclasses.dataclass`); attrs, pydantic, `NamedTuple` and `TypedDict`
  defaults are not recognized. Python class attributes outside dataclasses and
  JavaScript class field initializers are not parameter defaults.
* JavaScript: a bare `process.env.X` or `o.x` read is not a finding because
  every absent property is `undefined`; object spread merging
  (`{ ...defaults, ...options }`), `Object.assign`, and `Map.prototype.get`
  without `??` are not recognized. Promise rejection handlers are covered by
  their literal body only (`.catch(() => null)`), not by traces.
* Environment reads through wrappers (`settings.env("X", 3)`, dotenv helpers)
  are not recognized; `os.environ.pop("X")` with one argument is not a finding.
* Rebinding is not followed: `DEFAULT = {}` traced by DEF005 may have been
  reassigned at runtime.

## Suppressions

* Only the single-line, same-line form is recognized. A suppression on the
  line above does nothing and is reported as unused.
* A suppression for a disabled or unimplemented rule is reported as unused.

## Positions

* A lone `\r` is treated as a line break for Python, matching `ast`. tree-sitter
  counts rows by `\n` only, so JavaScript files that use bare `\r` line breaks may
  report shifted line numbers. CRLF is handled correctly in both.
* Columns are 1-based character columns; editors that count UTF-16 code units
  (some IDEs) will differ on lines containing astral-plane characters such as emoji.

## Baselines and revision diff

* Version 2 fingerprints use complete lines covered by a finding, including
  multiline expressions. They also distinguish severity, status and suppression.
  They depend on the span provided by each rule. Changing adjacent code on a
  shared line can mark an unchanged construct new. Identical occurrences in
  one scope are numbered in source order. Review the
  [migration instructions](configuration.md#baselines) for version 1 files.
* A baseline does not freeze the policy. Fingerprints do not depend on the
  configuration; a stricter configuration produces new findings that are not
  in the baseline (the digest mismatch is reported, not refused).
* `diff` and `gate --base/--head` compare **committed trees only**. The
  working tree, the index, and untracked files are not analyzed; `--head HEAD`
  means the last commit. Trees are exported with `git archive`, and the files its
  `export-ignore` attributes leave out are added back. A symbolic link pointing out of
  the repository is left out and listed in the JSON report (`not_exported.links`).
* A **submodule** is analyzed at the commit each revision names, when this clone has it.
  Otherwise it is left out of both revisions, with a warning and
  `not_exported.submodules`: check submodules out in CI, or exclude them.
* A file **moved out of the analysis** is recognized through git's rename detection. A
  file deleted and written again elsewhere with most of its text changed looks like a
  deletion, and so does one moved outside the analysis root. New source files that are
  not analyzed are reported at `review`.
* A file that failed to parse at the base revision contributes no findings
  there, so every finding in it at head is `new`. Parse failures at head follow
  `parse_errors`; at base they are only recorded.
* Both revisions use the selected analysis policy. The comparison reads
  committed policy snapshots to detect weakening and retains the stricter
  accepted gate settings. Contract references must resolve at the head.
  A new catalog may name producers absent from the base.

## Git history

* File granularity only. Per-function attribution, rename following
  (`--no-renames`: a renamed file's history starts at the rename), and merge
  commits (which list no files in `git log --name-only`) are not handled.
* Author counts are distinct author e-mail addresses as recorded by git; no
  identity merging. The addresses themselves are not written to the report.
* Co-change pairs are counted per commit; a commit touching more than fifty
  analyzed files is excluded from pairing (and counted in
  `commits_excluded_from_cochange`) because a sweep says nothing about which
  files belong together.
* `commits_considered` is bounded by `git log --since`, which git evaluates on
  committer dates and which can stop a traversal early in histories with
  out-of-order dates; the result is deterministic for a given head commit.
* The hotspot score needs both history and complexity. Outside a repository,
  without git, or with `complexity.enabled = false` it is `null` with
  `hotspots_reason` naming the missing input; a file that failed to parse has
  churn but no score. It is file-level: a file with one hot function and ten
  cold ones scores as one file.

## Complexity metrics and the call graph

* The conventions are the tool's own (`docs/complexity.md`), versioned and
  stated in every message. `cognitive/1` follows the published description of
  cognitive complexity but is not a SonarSource score: nested units are
  measured separately, comprehension `for` clauses do not count, and operator
  runs are counted per parenthesized group. Numbers are not comparable with
  other tools, only with earlier runs of this one.
* A unit's numbers exclude nested units. Extracting code that sits two or more
  decision levels deep lowers the file's summed cognitive score by the nesting
  increments it no longer pays; the graph records the new edge but no score
  says whether the extraction helped a reader.
* NPath is an estimate: infeasible paths are counted, loops count as one
  branch, early returns prune nothing, and the value is clamped at
  `npath_cap` (reported as `>= cap`).
* The call graph is static and best effort. `unresolved` edges are honest
  gaps, not errors: computed callees (`o[k]()`, `getattr(o, n)()`, `f()()`),
  method calls on parameters, locals and other values of unknown type,
  unbound names (JavaScript globals outside the fixed builtin list included),
  and `self`/`this` attributes neither the class nor its analyzed bases define
  (assigned, decorated, dynamic) are never guessed. A method through an exact
  receiver resolves (`docs/proposal-receivers.md`, R1 for Python, R2 for
  JavaScript), on a closed world: a subclass outside the analyzed files that
  overrides the method is not seen, and a JavaScript object literal's method
  that another module reassigns is not seen either. Decorators that rebind,
  `__getattr__`, star imports, `exec`/`eval`, runtime rebinding, event
  handlers and callbacks registered elsewhere are not followed. A `probable`
  edge says the binding was not proven (a JavaScript default import's
  attribute is looked up as a module member; `self.m()` / `this.m()` is
  overridden in an analyzed subclass; `this` in an object literal's method
  depends on the call).
* Module edges resolve only among the analyzed files. A Python module's name
  starts at the first package (`__init__.py`) on its path; files outside any
  package answer to their basename. Namespace packages, `sys.path` tricks,
  `importlib`, and JavaScript path aliases (tsconfig `paths` and `baseUrl`
  included), bundler resolution, `package.json` `exports` and JSON imports are
  not understood: those
  edges are `external` or `unresolved`, and a cycle through them is not
  detected.
* Fan-out counts distinct targets of resolved and probable edges; builtins
  are excluded, unresolved calls are reported but never counted, so a unit
  built on dynamic dispatch has a low fan-out and a high unresolved count.
* Shared mutable state is a module-local heuristic: writes through aliases,
  through other modules, through `nonlocal`, or by functions that received
  the container as an argument are not seen; shadowing is tracked only by
  name within one unit.
* Abstraction displacement is experimental and off by default; it follows
  resolved edges only and marks every entry approximate.
* Regressions in a revision diff match units by `path::name` key: a renamed
  or moved unit is a new unit (its base value is taken as nothing), so a
  rename of an already-complex function shows up as a regression once.

## SARIF

* One run per document. `baselineState` is present only when a baseline file
  or base revision was applied; otherwise consumers see no state at all rather
  than a guessed one. Fixed findings of a diff appear as `absent` results with
  their base-revision locations.
* URIs are root-relative with `uriBaseId = "%SRCROOT%"`; the absolute root is
  not written so the document is byte-identical across machines.

## Skills

* `skills install` knows three destinations (`claude`, `codex`, `generic`);
  the Claude and Codex paths were verified against each vendor's documentation
  on 2026-10-14 and are a one-line table entry each in
  `src/shockharness/skills/adapters.py`. A vendor that moves its skills
  directory needs a new release of this package (or `--agent generic
  --project <dir>` in the meantime).
* The frontmatter parser reads the subset of YAML the shipped skills use
  (single-line `key: value` fields between two `---` lines); it is not a YAML
  parser and is applied only to the shipped files.
* `skills update` detects edits by hash; it does not merge. An edited file is
  left alone and reported, and the shipped version is available with
  `skills show`. `skills install --force` is the only command that overwrites
  an edited skill.
* The eval runner scores analyzer findings, the task's tests and added
  suppressions. It does not run agents, does not score review accuracy
  (`pre-commit-review` verdicts are compared by hand), and needs `node` on
  `PATH` for the JavaScript tasks (a missing `node` is reported as a test
  failure, never as a pass).
* The "Adopting ShockHarness" section embedded in every skill pins the
  package version of the skill's own release, so an installed skill may name
  an older version than the latest on PyPI until `skills update` is run.

## VERIFY001-VERIFY004

* They need a base revision. A plain `check` reports them as not applicable;
  only `diff` and `gate --base/--head` run them.
* Syntax, not intent. A skip inside a conditional branch of a test body, a
  skip applied by a fixture or a conftest hook, a test deselected by runner
  configuration (`-k`, `addopts`, `testPathIgnorePatterns`) and an ignore list
  in a tool's configuration file are not seen by `VERIFY001`; `VERIFY003`
  reports the configuration changes it knows (below).
* `VERIFY004` knows patterns, not semantics: an assertion weakened to one that
  is merely unlikely to fail (`assert len(x) >= 0`, a loosened tolerance) is
  not judged. Assertions are counted syntactically; a test that moved its
  checks into a helper whose name does not start with `assert` or `expect`
  looks as if it lost them.
* In a standalone assertion script, a function runs when running code mentions its name
  (scopes are not told apart), and callbacks and methods count as running where they are
  written. A `.catch(console.error)` that logs and lets the script exit 0, a condition
  that is false only at run time, a dynamic `import()` of the assertion module, and
  some but not all of a unit's assertions being deleted are not seen.
* Matching is by file (following git's rename detection) and by test name. A
  renamed test function or a file git does not recognise as renamed makes its
  existing markers and suppressions look added. A file whose base version could
  not be analyzed yields `unknown` findings.
* JavaScript skips carry no reason, so `allowed_skip_reasons` applies to Python
  markers only. `@ts-expect-error` is classified as a blanket suppression
  because it names no code.
* A local CLI cannot stop someone with write access from editing the
  configuration that would report them, or from not running the tool. The
  rules are enforceable when `gate` runs in CI as a required check on protected
  branches and policy files need review (spec section 21.1 decision 5).

* `VERIFY003` reads workflows as text, without a YAML parser: flow-style
  mappings, anchors and aliases, matrix-generated jobs and steps defined in a
  composite action or another reusable workflow are not interpreted, and a job
  renamed in the same change looks like a removed job plus a new one. Workflows
  are checked only when the analysis root is the repository's top level.
* `VERIFY003` compares the tool configuration files at the analysis root only,
  and only the settings listed in `docs/rules.md`. Not read: ESLint flat config
  (`eslint.config.js`), `package.json` `eslintConfig`, a YAML `.eslintrc`
  (reported as `unknown`), mypy, pyright, tsconfig, Jest/Vitest configuration,
  `conftest.py` hooks, and nested configuration files in subdirectories.
* Baseline growth is detected for files whose name contains `baseline` and that
  parse as ShockHarness baselines. A baseline passed with `--baseline` under
  another name is not compared.
* The policy floor protects the keys the policy file sets, compared with the
  same loosening test as `VERIFY003`. A key the policy does not set is the
  repository's to change. Command-line `--profile` and `--parse-errors` are not
  bound by the policy; a workflow that adds them is reported instead.

## EXC004, STUB001, STUB002, ASSERT001, BOOL001, STATE001, IMPORT001 (H3)

* They ship at `warning` (`BOOL001` at `review`) and never gate by default: their
  precision has not been measured on a reviewed corpus yet (spec 21.1 decision 9).
* Syntax, not intent. `STUB001` does not recognize an abstract API written
  without `ABC`, `Protocol` or `@abstractmethod`, and cannot tell a plausible
  fake (`return True`) from an implementation (that is the planned `STUB003`).
  `ASSERT001` knows external input only through its catalogs (data read from the
  project's own storage is an invariant to it); `ASSERT002` accepts any read of
  `sys.flags.optimize` as the guard and may not see one outside a partial run.
  `BOOL001` does not resolve the callee, so a flag whose meaning is obvious from
  the function name is reported too.
* `STUB002` matches import names, not files: a production package named
  `fixtures` is reported, and a mock reached through a re-export is not.
* `STATE001` is per file: writes through another module (`other.CACHE.append`)
  or an alias are not seen.
* `IMPORT001` recognizes only the configured qualified operations, resolved
  through the file's own imports; framework calls on objects (`app.run()`,
  `server.listen()`) and effects reached through a function called at import
  time are not reported. A local function that shadows a global such as `fetch`
  is still matched. The script exemption trusts a shebang even in a file that
  is also imported, and decides "nothing imports it" from resolved module edges
  among the analyzed files only (a `runpy` or subprocess invocation is not an
  import).
* JavaScript has no removable `assert`, so `ASSERT001` is Python only; empty
  JavaScript functions are not `STUB001` findings.

## ASYNC001-ASYNC003 (H4)

* They ship at `warning` and never gate by default (decision 9). An `ASYNC001`
  finding through a `probable` call-graph edge is `unknown` and gates only with
  `rules.async_lifecycle.fail_on_unknown = true`.
* `ASYNC001` sees a call that is a whole statement (or `void`). A coroutine or
  Promise stored in a variable and never awaited, passed to a function that
  drops it, or created inside an expression is not tracked. Without type
  information an arbitrary library call is not assumed to return a Promise:
  only the configured catalog and project functions declared `async` count.
  A function that returns a Promise without being declared `async` is not
  recognized. A global unhandled-rejection listener exempts every `void` call
  of the project, whatever the listener does beyond `preventDefault()`; a
  listener registered through a helper, or on an object other than `window`,
  `self`, `globalThis` or `process`, is not seen.
* `ASYNC002` recognizes a supervisor only by the `with`/`async with` that bound
  the receiver in the same function; a `TaskGroup` passed in as a parameter is
  not recognized, so `group.create_task(...)` there is reported (approximate).
  A task kept in a set or given a done-callback is not reported, and whether
  that owner retrieves its exception is not checked.
* `ASYNC003` recognizes inspection anywhere in the enclosing function, not
  traced to the batch's own results; a helper in another function that inspects
  them is not followed.
* Framework background-job queues, event emitters and callback APIs are not
  modeled.

## PROCESS001, PROCESS002, RESULT001, TYPE001, SLEEP001, RETRY001, BATCH001, STUB003 (H5)

* Advisory until measured (decision 9); `TYPE001`, `SLEEP001` and `STUB003` ship
  at `review` because the pattern is often deliberate.
* Catalogs, not types: a callee counts only when it resolves through the file's
  imports to a listed name; a wrapper the project wrote is invisible until it is
  listed. `RESULT001`'s method entries match any receiver by name and argument
  count: a project method with the same name and count as a pure one
  (`rich`'s in-place `Text.rstrip()`) is still reported, and a must-use call in a
  `try` with a handler is never reported, whether or not it can raise.
* `STUB003` matches classes by name, not through imports: two classes of one
  name in different modules are treated as one.
* `PROCESS001` does not trace whether interpolated data can contain shell syntax
  (H6), counts a status read anywhere in the function as checking it, and does
  not judge `Popen` / `spawn` exit handling.
* `PROCESS002` follows a command only through locals of the same function; one
  built by another function is not judged, there or here. It does not know whether
  the program is ever installed as a command, so a script only run as
  `python script.py` is reported too; `from sys import argv` is not recognized.
* `RETRY001` sees bounds only in the handler or the decorator; a timeout around
  the loop is not seen. `BATCH001` does not check whether recorded failures are
  ever reported. `SLEEP001` cannot tell pacing from synchronization.
* `TYPE001` lists escapes where they are written: an `any` inside a type alias
  is reported at the alias, not at each use; an assertion to the type a value
  already has is still reported; `unknown`, `object` and `Function` are not
  escapes. `// eslint-disable` of a `@typescript-eslint` rule is SUPP001/SUPP002's.

## TypeScript

* No type information is used: rules read the syntax, as for JavaScript. A
  call on a typed receiver (`client: Client` then `client.send()`) resolves no
  better than in JavaScript, and type annotations never narrow a finding.
* `import type`, `export type ... from` and `{ type X }` specifiers are erased
  (no import fact, no module edge), as the compiler erases them; a module that
  `verbatimModuleSyntax` keeps for its side effects is not modelled.
  `import x = require("m")` is a module import; `export =` and `import A = N.B`
  aliases are not followed.
* A `./m.js` (`.mjs`, `.cjs`) specifier resolves to `m.ts` / `m.tsx` (`.mts`,
  `.cts`) when no JavaScript file of that name is analyzed, as TypeScript's
  `node16` resolution does.
* Namespaces (`namespace N {}`) and `declare module` blocks are read as code,
  but their members are not module bindings, so `N.f()` does not resolve; enum
  declarations are not bindings either, and their member values are executable
  code for MAGIC001.
* Overload signatures, abstract members and interface members have no body and
  are not units. Decorators are code: their arguments are scanned.
* Declaration files (`**/*.d.ts`) are excluded by default; listing one
  explicitly analyzes it like any TypeScript file.

## Rust (milestones R1 to R4)

* **Opt-in and partial.** MAGIC001-MAGIC005, CPLX001-CPLX004, CPLX006, SUPP001, SUPP002,
  EXC001, EXC002, DEF002, DEF004-DEF006, STUB001-STUB003, BOOL001, PROCESS001, SLEEP001, CPLX005,
  STATE001, ASYNC001, ASYNC002, DUP001, DUP002, VERIFY001-VERIFY004, VERIFY006, ROLE001 and
  TYPE001 run on `.rs` files. Every other rule has no Rust facts:
  `coverage.rules_not_applicable.rust` lists them, and the text report prints a warning
  naming them. Not ported: DEAD001/DEAD002 (rustc's `dead_code`), RESULT001 (rustc's
  `unused_must_use`), DEF001, DEF003, EXC003-EXC006, IMPORT001 and ASSERT002 (no Rust form),
  VERIFY005 (no Rust mocking of project functions to follow), TYPE002 (Rust is always
  type-checked).
* **Syntax only.** No `rustc`, no `cargo`, no rust-analyzer, no macro expansion, no types.
  `#[cfg(...)]` is read only to find test code: both sides of a `cfg` are analyzed.
* **Macros.** Only the standard macros listed in docs/rules.md are read as expressions, and
  by name, so a project macro of the same name is read the same way. One whose arguments do
  not parse as expressions (`tracing::info!(target: "x", ?value)`), or one used where an
  item goes, stays a token tree. In a token tree (every other macro, and `macro_rules!`
  bodies) calls and control flow are invisible; numbers are seen as tokens, so `-1` reads
  as `1`, and a number in a macro's template is reported where the template is written.
* **Errors and fallbacks (R2) have no types.** `let _ = call();` is reported whatever the
  call returns, so a call that cannot fail is reported too. `unwrap_or` and the like are read
  as a fallback on an `Option` or a `Result` alike. `if let Ok(v) = x { ... }` with no `else`,
  and `while let Ok(..)`, also drop the error and are not read. A method resolved by name
  (`.get`, `.ok`, `.entry`) may belong to a project type.
* **PROCESS001 and SLEEP001 (R2)** follow a `Command` only along its method chain: one held
  in a variable and run later is not linked to its status check. Names come from the file's
  own `use` declarations; a glob `use a::*` binds nothing that is known.
* **The module graph (R3)** comes from `mod` declarations and Rust's file-layout rules, from
  `#[path]`, and from each `Cargo.toml` (`[package] name`, `[lib] path`) for crates of the
  same tree. A `mod` under a `cfg` is followed like any other; a module generated by a macro
  or `include!` is not seen, and a file no `mod` names is a crate root. A file depends on what
  its `use` declarations and path calls reach. Method calls resolve for `self`, `Self`,
  `Type::f` and parameters or locals of a stated type; a method on anything else (a field, a
  result, a closure's parameter) stays unresolved, and about two thirds of the corpus's call
  sites are. A method matched by name across the project is never a dependency between files.
  So CPLX005's fan-out undercounts, and an `async fn` called on such a receiver is not seen by
  ASYNC001.
* **STATE001 (R3)** reads `static mut` and a `static` holding a `Mutex`, an `RwLock` or an
  atomic, written directly or through `lock`, `write`, `store`, `swap` or `fetch_*` when the
  receiver is the static's own (upper-case) name. `lazy_static!`, `thread_local!`, `OnceLock`
  and a reference passed elsewhere are not read.
* **ASYNC002 (R3)** reads a dropped handle from `tokio::spawn` and its siblings, and
  `async_std::task::spawn` and `smol::spawn`. A spawn on a `JoinSet` is owned by the set. A
  dropped `std::thread::spawn` is not read. `let _ = async_fn();` is both ASYNC001's and
  EXC002's: the future never runs, and the result is discarded.
* **DUP001/DUP002 (R3)** leave out the methods of `impl Trait for T`, whose shape the trait
  dictates.
* **Tests (R4)** are found by attribute and by name. A test defined by a project macro is
  seen only when the macro's name contains `test` and it is invoked where an item goes; its
  name is its first argument. Assertions inside other project macros (ripgrep's `eqnice!`)
  are not counted, so such a test has none, which VERIFY004 only reports when the count
  falls from above zero. A helper that asserts under another name is not an assertion.
* **ROLE001 (R4)** knows a test crate's modules from its `mod` declarations; a test file
  included any other way (`include!`, `#[path]` from outside `tests/`) can look empty.
* **VERIFY002 (R4)** reads `#[allow]` and `#[expect]`, and `cfg_attr` one level deep. Lints
  set in `Cargo.toml` or `rustflags` are VERIFY003's. `#[expect(...)]`, which fails when the
  lint no longer fires, is classified like `#[allow(...)]`.
* **VERIFY003 (R4)** reads `Cargo.toml` and the other files as written: `[lints]` inherited
  from a workspace is compared in the workspace's manifest, a lint newly set to `allow` that
  was not set before is not reported (VERIFY002 sees an `#![allow]`), and a removed Clippy
  threshold is not reported (its default may be stricter or looser). Only `src/lib.rs` and
  `src/main.rs` count as crate roots; `[lib] path` and `[[bin]]` paths are not followed for
  this. `RUSTFLAGS` set in CI or the environment is not read.
* **TYPE001 (R4)** has no types: `as u32` is reported whatever the value's type, including a
  `u8` widened to `u32`, and `as u64` or `as usize` never are. An `unsafe fn` is reported at
  its declaration and each `unsafe` block in it again.
* **Test regions** are found from attributes in the file. A `#[cfg(test)] mod helpers;`
  declared elsewhere makes `helpers.rs` test code, which R1 cannot see without the module
  graph: the default globs cover `tests.rs` and `tests/`, and others need a `file_roles`
  entry. `#[cfg(any(test, feature = "x"))]` is production code, since it can be built
  without tests. Doc tests in comments are not analyzed.

## C# (Godot .NET, milestones G1 to G4)

* **Opt-in.** The default `include` does not list `**/*.cs`; a project adds it
  (docs/configuration.md).
* **Partial coverage.** MAGIC001, CPLX001-CPLX004, CPLX006, SUPP001 and SUPP002 (G1),
  EXC001-EXC003, EXC005, DEF001-DEF006, RESULT001, BOOL001 and STUB001 (G2), CPLX005,
  DEAD001, DEAD002, MAGIC002-MAGIC005, ASYNC001, STATE001, IMPORT001, PROCESS001, STUB002
  and STUB003 (G3), GODOT001-GODOT005, TYPE001, TYPE002, VERIFY001-VERIFY004, ROLE001 and
  SLEEP001 (G4) run on `.cs` files. Every other rule has
  no C# facts and does not run there: `coverage.rules_not_applicable.csharp` lists
  them, and the text report prints a warning naming them. A C# file is never clean for a
  rule that did not look at it. **VERIFY006 sees no C# targets:** it judges a deleted test
  file by the project modules it imported, and a C# `using` names a namespace, not a file,
  so a deleted C# test file is never reported.
* **Catch types are names as written**, at approximate confidence: `using` directives,
  global usings and the SDK's implicit usings are not resolved, so a boundary's
  `System.IO.IOException` matches a catch of `IOException` by its last segments, and a
  project type of the same name would match too. `catch (Exception)` and
  `catch (SystemException)` are broad; `catch { }` is untyped. A `when` filter narrows the
  catch only when it tests the caught exception's type (`when (e is A or B)`); any other
  filter leaves the written type. `throw e;` is reported (EXC002) because it resets the
  stack trace; `throw;` rethrows unchanged. EXC004 does not apply: C# rejects a `return`
  in `finally`. Godot logs an exception thrown in a callback and carries on, so a catch
  that only logs is reported like any other.
* **Defaults** (DEF001-DEF006): an optional parameter, except one the compiler fills
  (`[CallerMemberName]` and its siblings); `??` and `??=` (not `?? throw`), including lazy
  initialization (`return _x ??= new X();`), as in JavaScript; null ternaries in their
  four spellings; `string.IsNullOrEmpty(s) ? v : s` (DEF003); `GetValueOrDefault`, LINQ's
  `*OrDefault` (review without a fallback argument), `GetMeta(name, v)`, and
  `TryGetValue`/`ContainsKey` ternaries (DEF002); `Environment.GetEnvironmentVariable`,
  Godot's `OS.GetEnvironment`, `ProjectSettings.GetSetting(name, v)` and a three-argument
  `GetValue(section, key, v)`, read as a `ConfigFile` by its shape (DEF006). The statement
  forms of a membership fallback (`if (m.TryGetValue(k, out var v)) return v; return d;`)
  are not recognized yet.
* **RESULT001, BOOL001, STUB001.** RESULT001's `csharp_must_use` lists pure calls only;
  methods are matched by name on an untyped receiver (approximate), so a project method
  called `Trim` that does work would be reported. Godot's `Error` returns and a discarded
  `TryParse` change something and are not RESULT001's (docs/ideas.md). An explicit discard
  (`_ = F();`) is not reported. BOOL001 skips named arguments and Godot's calls whose first
  argument names the value's target (`SetShaderParameter`, `SetDeferred`, `Call`, `Rpc`,
  `EmitSignal`, ...). STUB001 reports `throw new NotImplementedException()`; an empty
  method body is not a placeholder (Godot's script template writes empty overrides).
* **Syntax only**, as for JavaScript: no Roslyn, no .NET at run time, no semantic model.
  Types, overloads and the members Godot's source generators add (`MethodName`,
  `SignalName`, `PropertyName`) are not known; generated files are not on disk.
* **Conditional compilation.** Before parsing, the `#if` branch of each conditional is
  kept and the `#elif`/`#else` branches and directive lines are blanked, as the compiler
  does when every condition holds. Code only in an `#else` branch is not analyzed.
  Lines and columns are unchanged.
* **Lambda parameter modifiers.** The pinned grammar (0.23.5) rejects `(in T x) => ...`.
  When a file fails to parse, the `in`/`ref`/`out` of such lambda parameters is blanked
  and the file parsed again; a file that still fails is a parse failure.
* **Named definitions** for MAGIC001: a `const` field (literal arithmetic, `<<`
  included), a `static readonly` field or an `[Export]` field or auto-property whose value
  is literal arithmetic or a Godot value type built from it (`new Vector2(64, 32)`,
  `new(1, 0.5f, 0)` for `Vector2`, `Vector2I`, `Vector3`, `Vector3I`, `Vector4`,
  `Vector4I`, `Color`, `Rect2`, `Rect2I`, `Quaternion`, `Plane`), and an explicit `enum`
  value. A local `const` inside a method is not one, as Python's function-level
  constants are not. Numbers in attribute arguments are executable code, as Python
  decorator arguments are. Values in `.tscn` scene files are data and never scanned.
* **Units** are named within the file, without the namespace (`Player._Ready`,
  `Player.Health.set`). `partial` declarations of one class in several files are separate
  classes until G3's type index merges them.
* **The call graph** (G3) resolves C# calls by the types the syntax states, through a
  project-wide index of classes (`partial` declarations merged): the enclosing class and
  its project bases, `this.`, `base.`, `Type.Static()`, a parameter, local, field or
  property of a stated type (`Player p`, `var p = GetNode<Player>(...)`, `new Player()`,
  a cast), and `new T()`. Two classes of one simple name in different namespaces make a
  call probable. Generic parameters, extension methods, `dynamic` and library calls stay
  unresolved. A file that calls into another file's class depends on it (a `type` module
  edge, the input of CPLX005's cycles); a class's own `partial` files do not.
* **Godot project files** (G3) are read with the standard library: `project.godot` (main
  scene, autoloads, input actions) and every `.tscn` and `.tres` under it (scripts
  attached, nodes, editor connections, animation method tracks), `res://` and `uid://`
  references both. Values are scanned, never evaluated. A file that cannot be read stops
  the C# dead-code judgment rather than guessing.
* **G3's per-file families.** STATE001's module state is a `static` field that is
  neither `readonly` nor `const` (a static `Instance` singleton written in `_Ready` is
  one; list deliberate ones under `rules.module_state.allowed`); IMPORT001's import time
  is static initialization (static field initializers, static constructors), against
  `rules.import_effects.csharp_operations`; ASYNC001 reports a dropped `Task` from a
  project `async` method (through the call graph) or from
  `rules.async_lifecycle.csharp_task_apis` (`Task.Run` included, so ASYNC002's spawned
  task is covered there); PROCESS001 reads `Process.Start` and Godot's `OS.Execute`
  family (`rules.processes.csharp_process_apis`); STUB002 reads `using` directives
  (mock libraries such as `Moq`, or a namespace with a test segment); STUB003's base
  classes are found by simple name across the project; MAGIC003 exempts
  `rules.sentinels.csharp_index_callees`. ASYNC003 has no C# form (`Task.WhenAll` throws);
  ASSERT001 needs C# input-flow facts and ASSERT002 is about Python's `-O` switch (C#
  release builds always strip `Debug.Assert`); STATE002 is not ported (Godot scripts run
  on the main thread; measure first).
* **Godot names (G4, GODOT001-GODOT005).** Only string literals are names; a name in a
  variable, a constant or built at run time is not seen, and neither is what GDScript
  defines or adds except through the scene and project files. Judged only on a
  whole-project run whose `project.godot`, scenes and resources could all be read, and
  only for C# files under a `project.godot`. Node paths (GODOT002) are resolved from the
  node a scene attaches the class's script to (a script named after its class), through
  `..`, `%Unique` names, `/root/<autoload>` and one level of instanced scene; a node added
  by code is not in the scene file, which is why GODOT002 is a review. Lowercase
  snake_case signals and connection methods are the engine's and are not judged.
* **Suppressions and type escapes (G4).** VERIFY002 and TYPE001 read `#pragma warning
  disable` (a region until its restore, narrow when it names codes), `#nullable disable`,
  `[SuppressMessage]`/`[UnconditionalSuppressMessage]` (an `[assembly: ...]` one, as in
  `GlobalSuppressions.cs`, has file scope although it covers the project), and
  `// ReSharper disable`. TYPE001 reports `dynamic` where a type is written, the
  null-forgiving `x!` (not `null!` or `default!`, the late-initialization idiom, as
  TypeScript's definite assignment is not reported), `#nullable disable`, and a pragma
  that names a nullable warning (CS86xx, CS87xx, an approximate range) or no code. A C#
  cast is checked at run time and is not an escape; a Variant conversion is not either.
* **The .NET build settings (G4).** TYPE002 and VERIFY003 read every `*.csproj`,
  `Directory.Build.props` and `.editorconfig` of the tree (not under `bin/`, `obj/` or
  `.godot/`) with the standard library. MSBuild is not evaluated: a property is read as
  written in any `PropertyGroup`, whatever its `Condition`; imports, `$(...)` references
  and SDK defaults are not followed. TYPE002 reports a project whose `<Nullable>` is not
  `enable` or `warnings` (in it or the nearest `Directory.Build.props` above it); files
  that turn it on themselves (`#nullable enable`) are not counted, and nullable warnings
  that are not errors are not reported, as a Python checker that CI does not run is not.
  VERIFY003 reports `Nullable`, `TreatWarningsAsErrors`,
  `CodeAnalysisTreatWarningsAsErrors`, `EnableNETAnalyzers` or `EnforceCodeStyleInBuild`
  turned off or removed, a code removed from `WarningsAsErrors` or added to `NoWarn`, a
  lower `AnalysisMode` or `AnalysisLevel` mode, and an `.editorconfig` analyzer severity
  turned down or removed. A settings file that moved is compared as deleted and added.
* **Test frameworks (G4).** A test case is a method with `[Test]`, `[TestCase]`,
  `[TestCaseSource]`, `[Fact]`, `[Theory]`, `[TestMethod]` or `[DataTestMethod]` (NUnit,
  xUnit, MSTest, gdUnit4, GoDotTest); an assertion is a call whose method or leftmost
  receiver is named `*Assert*`, `Should*` or `Verify*` (a helper named so counts, as
  `assert*` helpers do in Python); a fluent chain on `AssertThat(...)` counts twice. Skip
  markers: `[Ignore]`, `[Explicit]`, `[IgnoreUntil]`, xUnit's `Skip = "..."`. A test
  that is a plain method run by the game itself (no attribute) is not a test case, so a
  test-role file of such methods is ROLE001's empty test file. SLEEP001 reads
  `rules.sleep.csharp_sleep_apis` (`Thread.Sleep`, `Task.Delay`, Godot's `OS.DelayMsec`
  and `OS.DelayUsec`, gdUnit4's `AwaitMillis`), matched by last segments; a zero or
  missing delay is a yield; `GetTree().CreateTimer` is a game timer and not listed.
* `addons/` (Godot plugins) is analyzed like the project's own code; add
  `"addons/**"` to `exclude` to leave third-party plugins out.

## ROLE001

* Only resolved module edges count: an import the module graph cannot resolve
  (a computed specifier, a re-export it does not follow) is not seen.
* A helper that only tests import but that holds real logic is not judged; the
  empty-test check recognizes test cases syntactically (the VERIFY test-case
  facts) and support files by glob.
* A standalone script is recognized by Node's assertion module only. One that checks
  with a helper of its own (`if (!ok) throw Error(...)`) looks like any validation in
  production code, and one that exports its checks for a separate runner to call looks
  like a module: both are reported as empty tests. Use `node:assert`, add a main guard,
  or list the file in `support_files`.
* A production program renamed as a test that asserts something about itself when it
  starts passes the empty-test check. `VERIFY003` reports the reclassification.
* The diff side compares roles of files that exist at both revisions (renames
  followed); a new file added directly under `tests/` is not a reclassification.

## INPUT001-INPUT002 (H6)

* No path sensitivity and no guards: a check before the sink
  (`if not cmd.isalnum(): raise`) is not seen; only a catalog validator cleans
  a value, and it cleans it for every sink (`shlex.quote` makes a value clean
  for a SQL query too).
* Values are followed through locals, arguments and return values only: an
  attribute (`self.cmd = ...`), a module-level variable read in another
  function, a closure, a callback or a dynamically dispatched call breaks the
  chain. A method call resolves only as far as the call graph resolves it
  (`self.m(...)` is probable; `Runner().go(...)` is not resolved).
* A call the analysis cannot resolve passes everything on: `len(body)` would be
  tainted if `len` were not a validator. Constructors of project classes pass
  their arguments on rather than following `__init__`.
* Sources rooted at parameters match by name (`req.body` in any function
  whose parameter is called `req`); method-name sinks (`.execute`, `.query`)
  and validators (`.parse`) match any receiver.
* INPUT002 cannot tell a required variable from an optional one; a check in
  another function (a later `validate_config()`) is not seen, and destructuring
  `const { X } = process.env` is not followed.
* Code nested deeper than 100 statements or expressions is not followed (the
  unit's facts are marked truncated); long operator chains are flattened and
  never count against that depth.

## PROV001, GUARD001 (H6 part two)

* Intent is not known: a parameter that legitimately takes a new identifier or
  an existing one is reported, and so is a call whose guard is unnecessary at
  that site (the caller already knows the value is present).
* Issuers are recognized by name; an identifier that arrives as the caller's own
  parameter is not classified.
* A guard is a call on the same argument text: a check through another variable
  or attribute, a `try`/`except` around the call, a guard in the caller's caller,
  or a comparison that is not a call (`if key in table:`) is not seen.
* Only call sites the call graph resolves to one project function are compared;
  method calls on objects the graph cannot type are not.
* A callee's own check counts only among its leading statements and only on the
  parameter the first argument binds; a check further down is not seen.

## MAGIC003

* Whether a number means something is not known: plain arithmetic written as a
  value (`step = -1`, a direction passed to a project function, an index passed
  to a project method) is reported too, and a sentinel built at run time
  (`-len(x)`) is not seen.
* Index callees are matched by name (`.pop` on any receiver); a project method
  that takes an index needs adding to the catalog.

## DOM002

* Opt-in: whether a handler really acts on presses outside is the project's
  statement in `press_exclusions`; nothing is guessed.
* Vanilla DOM only: jQuery (`$("body").append`), portals and framework rendering
  are not read, and an element reached through an object property
  (`document.body.append(state.overlay)`) is not followed.
* Names given to an element outside the function that builds it, attribute and
  pseudo selectors, and helpers reached through anything but a plain call are not
  seen; whether a modal can open while the handler's mode is active is not known.

## LINK001-LINK003

* They check names, not meaning: that a linked function exists, not that it enforces the
  property. Nothing runs TLC or compares the model with the code's behavior.
* A module-level constant is not a name a link can use. Name the function that reads it, or
  the file.
* LINK002 sees calls, not a browser or another process: a test that drives the program from
  outside reaches nothing. Name one that calls the code beside it. C# and Rust calls are
  not followed, so there a named test is enough.
* LINK003 compares the linked functions' own text. A change in a function they call is not
  seen; link it too if the property depends on it.
* A `.cfg` is read for its `INVARIANT` and `PROPERTY` sections only. That it sets the
  constants the model needs is TLC's to say.

## MAGIC002

* Equal strings are grouped by value only: two copies that mean different
  things (a column name and a CLI word) are reported together, and two spellings
  of one meaning (`"Pending"`, `"pending"`) are not linked.
* Strings built at run time, f-string and template parts, and the values of
  UPPER_SNAKE_CASE definitions are not seen; a status kept in a lowercase module
  variable is counted like any other value.
* A message is recognized by its callee's last name (`message_callees`, or a
  name ending in `Error` / `Exception` / `Warning`); a message passed through a
  project helper is counted.

## DOM001

* Syntax only: a guard through a helper (`isHtml(target)`), a target stored on
  an object, or `closest()` reached through another variable is not seen, and
  only a test in the function's own body (not in a nested block) is considered.

## Empty trees, and checks a layered checker may still need

* A tree with no analyzable files passes: `check` reports `0 file(s)` and exits
  `0`. `unsupported_sources` is about files that are present but unsupported,
  not about the absence of files.
* For projects that run their own checker alongside ShockHarness, what is
  covered today: `contextlib.suppress` (a catch that swallows: `EXC001`,
  `EXC002`), JavaScript `.catch(...)` rejection handlers (`EXC001`, `EXC002`,
  `DEF005`), every `except`/`catch` outside a declared boundary, and since H3
  `return`/`break`/`continue` in a `finally` block (`EXC004`, at `warning`
  until measured), and since H4 `asyncio.gather(..., return_exceptions=True)`
  and `Promise.allSettled` whose results are never inspected (`ASYNC003`),
  dropped coroutines and Promises (`ASYNC001`) and tasks started without an
  owner (`ASYNC002`), and since H5 `subprocess` calls whose exit status is
  ignored and shell commands built from data (`PROCESS001`), and since H-TS
  all of it for TypeScript too, with its type escapes (`TYPE001`), and since
  H6 request data reaching a shell, query, file path or redirect unvalidated
  (`INPUT001`), unchecked optional configuration reads (`INPUT002`), made-up
  identifiers where issued ones are expected (`PROV001`) and calls left
  unguarded where the other callers check (`GUARD001`).

## Not yet built (see the specification)

The
remaining advanced-guardrail rules of specification section 21, per-function
churn and rename following, change-impact radius,
and `.gitignore` awareness. Unknown CLI commands are argparse
errors (exit 2). Profiles exist but are limited to the three built-in
ones (no user-defined or remote profiles), and the only command-line overrides
are `--profile` and `--parse-errors`. The example workflows reference the release tag `v0.39.0`.

## Platform

Tested locally on macOS with CPython 3.11, 3.12, 3.13, and 3.14 (the CI
matrix adds Linux and Windows). The symlink test is skipped on Windows.
