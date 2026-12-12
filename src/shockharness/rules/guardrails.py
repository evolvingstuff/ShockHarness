"""H3 guardrails: EXC004, STUB001, STUB002, ASSERT001, BOOL001, STATE001 and IMPORT001.

The facts are syntax (ir/python_guardrails.py, ir/javascript_guardrails.py, plus the
existing imports, bindings, functions and comments); this module applies the
configuration: the catalogs, the permissions, and each section's severity. Role scoping
(``roles`` in each section) is decided in analysis.py, where a rule that does not apply to
a file's role is listed as disabled for that file with origin ``role``.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from shockharness.findings import STATUS_VIOLATION, Finding
from shockharness.globs import compile_globset
from shockharness.ir.model import (
    BINDING_VARIABLE,
    CONFIDENCE_APPROXIMATE,
    CONFIDENCE_EXACT,
    IMPORT_MODULE,
    IMPORT_NAMES,
    MODULE_SCOPE,
    PLACEHOLDER_EMPTY_BODY,
    PLACEHOLDER_NOT_IMPLEMENTED,
    UNIT_CLASS,
    UNIT_MODULE,
    ImportFact,
    ModuleFacts,
    Span,
)
from shockharness.rules.registry import (
    ASSERT001,
    ASSERT002,
    BOOL001,
    CSHARP,
    DOM001,
    EXC004,
    EXC006,
    IMPORT001,
    JAVASCRIPT,
    JAVASCRIPT_FAMILY,
    PYTHON,
    RUST,
    STATE001,
    STATE002,
    STATE003,
    STUB001,
    STUB002,
    TYPESCRIPT,
    RuleSpec,
)
from shockharness.rules.severity import section_severity
from shockharness.source import SourceText

# ASSERT001 and ASSERT002 are applied here and run in the cross-file phase (rules/dataflow.py).
GUARDRAIL_RULES = (
    EXC004,
    EXC006,
    STUB001,
    STUB002,
    ASSERT001,
    ASSERT002,
    BOOL001,
    STATE001,
    STATE002,
    STATE003,
    IMPORT001,
    DOM001,
)
NODE_PREFIX = "node:"
DEFAULT_EXPORT = "default"
PLACEHOLDER_MESSAGES = {
    PLACEHOLDER_NOT_IMPLEMENTED: "raises 'not implemented' instead of doing the work",
    PLACEHOLDER_EMPTY_BODY: "has an empty body (only pass, ... or a docstring)",
}
NOT_IMPLEMENTED_CONSTANT_MESSAGE = (
    "raises NotImplemented, which is not an exception (raising it is a TypeError); "
    "it stands in for an implementation"
)


def _finding(
    rule: RuleSpec,
    severity: str,
    path: str,
    span: Span,
    message: str,
    source: SourceText,
    scope: str | None,
    confidence: str,
) -> Finding:
    return Finding(
        rule_id=rule.rule_id,
        rule_version=rule.version,
        severity=severity,
        path=path,
        span=span,
        message=message,
        evidence=source.excerpt(span.line),
        confidence=confidence,
        status=STATUS_VIOLATION,
        remediation=rule.remediation,
        safe_autofix=False,
        scope=scope,
        suppression=None,
        fingerprint=None,
        baseline=None,
        occurrence=None,
    )


# -- EXC004 ------------------------------------------------------------------------------


def _exc004(facts: ModuleFacts, source: SourceText, path: str, severity: str) -> list[Finding]:
    return [
        _finding(
            EXC004,
            severity,
            path,
            exit_.span,
            f"{exit_.kind} leaves a finally block: an exception propagating through the try "
            f"is discarded and the {exit_.kind} takes its place",
            source,
            None,
            CONFIDENCE_EXACT,
        )
        for exit_ in facts.guardrails.finally_exits
    ]


def _exc006(facts: ModuleFacts, source: SourceText, path: str, severity: str) -> list[Finding]:
    return [
        _finding(
            EXC006,
            severity,
            path,
            exit_.span,
            f"{exit_.name} derives from {exit_.base}: except Exception does not catch it, and "
            "raising it ends the process with its argument as the exit status",
            source,
            exit_.name,
            CONFIDENCE_EXACT,
        )
        for exit_ in facts.guardrails.exit_exceptions
    ]


# -- STUB001 / STUB002 -------------------------------------------------------------------


def _stub001(
    facts: ModuleFacts, source: SourceText, path: str, settings: Mapping[str, Any]
) -> list[Finding]:
    severity = str(settings["severity"])
    found: list[Finding] = []
    for placeholder in facts.guardrails.placeholders:
        where = "the module" if placeholder.scope == MODULE_SCOPE else placeholder.scope
        if placeholder.kind in PLACEHOLDER_MESSAGES:
            message = f"{where} {PLACEHOLDER_MESSAGES[placeholder.kind]}: {placeholder.text}"
        else:
            message = f"{where} {NOT_IMPLEMENTED_CONSTANT_MESSAGE}: {placeholder.text}"
        found.append(
            _finding(
                STUB001,
                severity,
                path,
                placeholder.span,
                message,
                source,
                placeholder.scope,
                CONFIDENCE_EXACT,
            )
        )
    markers = [str(m) for m in settings["markers"]]
    if len(markers) > 0:
        # A marker opens a comment line (`# TODO: x`, `// FIXME`, ` * TODO(a)`), after the
        # comment syntax; the same word inside a sentence is not one.
        pattern = re.compile(
            r"^\s*(?:#+|//+|/\*+|\*+)?\s*(" + "|".join(re.escape(m) for m in markers) + r")\b",
            re.M,
        )
        for comment in facts.comments:
            match = pattern.search(comment.text)
            if match is not None:
                found.append(
                    _finding(
                        STUB001,
                        severity,
                        path,
                        comment.span,
                        f"comment marks unfinished work ({match.group(1)} is listed in "
                        "rules.stubs.markers)",
                        source,
                        None,
                        CONFIDENCE_EXACT,
                    )
                )
    return found


def _within(module: str, prefix: str, separator: str) -> bool:
    return module == prefix or module.startswith(prefix + separator)


def _module_segments(fact: ImportFact, language: str) -> list[str]:
    if language in (CSHARP, RUST):
        # A namespace or path (``MyGame.Tests``): its segments, compared like the listed ones.
        return [s.lower() for s in fact.module.split(".") if s != ""]
    if language == PYTHON:
        segments = [s for s in fact.module.split(".") if s != ""]
        if fact.module == "":
            segments.extend(name for name, _local in fact.names)
        return segments
    if not fact.module.startswith((".", "/")):
        return []  # a package name, not a path
    return [s for s in fact.module.split("/") if s not in ("", ".", "..")]


def _mock_module(fact: ImportFact, language: str, mocks: Sequence[str]) -> tuple[str, str] | None:
    """(the imported module as matched, the listed mock module), if one matches."""
    separator = "." if language in (PYTHON, CSHARP, RUST) else "/"
    candidates = [fact.module]
    if language == PYTHON and fact.kind == IMPORT_NAMES and fact.module != "":
        candidates.extend(f"{fact.module}.{name}" for name, _local in fact.names)
    for candidate in candidates:
        for mock in mocks:
            if _within(candidate, mock, separator):
                return candidate, mock
    return None


def _stub002(
    facts: ModuleFacts, source: SourceText, path: str, language: str, settings: Mapping[str, Any]
) -> list[Finding]:
    severity = str(settings["severity"])
    mocks = [str(m) for m in settings["mock_modules"]]
    segments = {str(s) for s in settings["test_path_segments"]}
    found: list[Finding] = []
    for fact in facts.imports:
        if fact.kind not in (IMPORT_MODULE, IMPORT_NAMES):
            continue
        matched = _mock_module(fact, language, mocks)
        test_segments = [s for s in _module_segments(fact, language) if s in segments]
        shown = fact.module if fact.module != "" else "."
        if matched is not None:
            shown, mock = matched
            why = f"{mock!r} is a mocking or fake-data library (rules.stubs.mock_modules)"
        elif len(test_segments) > 0:
            why = (
                f"the path has the test segment {test_segments[0]!r} "
                "(rules.stubs.test_path_segments)"
            )
        else:
            continue
        found.append(
            _finding(
                STUB002,
                severity,
                path,
                fact.span,
                f"production code imports {shown}: {why}",
                source,
                None,
                CONFIDENCE_EXACT,
            )
        )
    return found


# -- BOOL001 -----------------------------------------------------------------


ASSERTION_WORD = "assert"


def _is_assertion(callee: str) -> bool:
    """``assertEqual``, ``self.assertIs``, ``mock.assert_called_with``, ``assert.equal``,
    ``assert.strictEqual``: the Boolean is the expected value, and the assertion says what
    it means (in one project, 159 of its 353 BOOL001 findings were these)."""
    segments = callee.split(".")
    last = segments[len(segments) - 1]
    return last.lower().startswith(ASSERTION_WORD) or ASSERTION_WORD in segments


def _bool001(
    facts: ModuleFacts, source: SourceText, path: str, settings: Mapping[str, Any]
) -> list[Finding]:
    allowed = {str(c) for c in settings["allowed_callees"]}
    found: list[Finding] = []
    for argument in facts.guardrails.boolean_arguments:
        _receiver, _dot, last = argument.callee.rpartition(".")
        if last in allowed or _is_assertion(argument.callee):
            continue
        found.append(
            _finding(
                BOOL001,
                str(settings["severity"]),
                path,
                argument.span,
                f"a Boolean literal is passed as positional argument {argument.position + 1} "
                f"of {argument.callee}(...); the call does not say what it switches: "
                f"{argument.text}",
                source,
                None,
                CONFIDENCE_EXACT,
            )
        )
    return found


# -- STATE001 ----------------------------------------------------------------------------


def _writers(facts: ModuleFacts) -> dict[str, set[str]]:
    writers: dict[str, set[str]] = {}
    for unit in facts.functions:
        if unit.kind in (UNIT_MODULE, UNIT_CLASS):
            continue
        for name, _kind in unit.writes:
            if name not in writers:
                writers[name] = set()
            writers[name].add(unit.name)
    return writers


def _declared(path: str, name: str, allowed: Sequence[Mapping[str, Any]]) -> bool:
    return any(
        entry["name"] == name and compile_globset([str(entry["path"])]).matches(path)
        for entry in allowed
    )


def _state001(
    facts: ModuleFacts, source: SourceText, path: str, language: str, settings: Mapping[str, Any]
) -> list[Finding]:
    writers = _writers(facts)
    declared_global: set[str] = set()
    for unit in facts.functions:
        declared_global.update(unit.globals_declared)
    found: list[Finding] = []
    for binding in facts.bindings:
        # As in complexity/coupling.py: a variable bound to a mutable value, or named by a
        # ``global`` statement, is mutable.
        mutable = binding.mutable or binding.name in declared_global
        if binding.kind != BINDING_VARIABLE or not mutable or binding.name not in writers:
            continue
        if _declared(path, binding.name, settings["allowed"]):
            continue
        units = ", ".join(sorted(writers[binding.name]))
        found.append(
            _finding(
                STATE001,
                str(settings["severity"]),
                path,
                binding.span,
                f"{STATE_NOUNS[language]} {binding.name} is mutable shared state: "
                f"written by {units}",
                source,
                None,
                CONFIDENCE_APPROXIMATE,
            )
        )
    return found


# -- STATE002 ----------------------------------------------------------------------------


def _state002(
    facts: ModuleFacts, source: SourceText, path: str, settings: Mapping[str, Any]
) -> list[Finding]:
    return [
        _finding(
            STATE002,
            str(settings["state002_severity"]),
            path,
            publication.published,
            f"{publication.name} is published before it is initialized: line "
            f"{publication.published.line} assigns the new object, line "
            f"{publication.written.line} then sets its attribute "
            f"({publication.write_text.strip()}); a thread reading it in between sees it "
            "half-built",
            source,
            None,
            CONFIDENCE_EXACT,
        )
        for publication in facts.guardrails.early_publications
    ]


def _state003(
    facts: ModuleFacts, source: SourceText, path: str, settings: Mapping[str, Any]
) -> list[Finding]:
    return [
        _finding(
            STATE003,
            str(settings["state003_severity"]),
            path,
            read.span,
            f"{read.name} is read outside {' / '.join(read.locks)} in {read.scope}, while "
            f"{read.writer} (line {read.written.line}) writes it holding the lock: it can "
            "change between this read and what follows",
            source,
            read.scope,
            CONFIDENCE_APPROXIMATE,
        )
        for read in facts.guardrails.unlocked_reads
    ]


# -- IMPORT001 ---------------------------------------------------------------------------


def _strip(module: str) -> str:
    if module.startswith(NODE_PREFIX):
        return module[len(NODE_PREFIX) :]
    return module


def _target(fact: ImportFact, module: str, name: str, local: str, language: str) -> str | None:
    """What ``local`` refers to after this import (``None`` for a re-export)."""
    if fact.kind == IMPORT_MODULE:
        root, _dot, _rest = module.partition(".")
        if language == PYTHON and local == root:
            return root  # ``import os.path`` binds ``os``
        return module
    if fact.kind != IMPORT_NAMES:
        return None
    if name == DEFAULT_EXPORT and language in JAVASCRIPT_FAMILY:
        return module  # a CommonJS module's default export is the module object
    return f"{module}.{name}"


def import_aliases(imports: Sequence[ImportFact], language: str) -> dict[str, str]:
    """Local name -> the qualified name it refers to, from the file's own imports."""
    aliases: dict[str, str] = {}
    for fact in imports:
        if fact.level > 0:
            continue  # a relative module is the project's own code
        module = _strip(fact.module)
        for name, local in fact.names:
            target = _target(fact, module, name, local, language)
            if target is not None:
                aliases[local] = target
    return aliases


def qualified_callee(callee: str, aliases: Mapping[str, str]) -> str:
    head, _dot, rest = callee.partition(".")
    if head not in aliases:
        return callee
    if rest == "":
        return aliases[head]
    return f"{aliases[head]}.{rest}"


# How each language names its module state and its import time (C#: static fields, and
# the static initialization of a type).
STATE_NOUNS = {
    PYTHON: "module-level",
    JAVASCRIPT: "module-level",
    TYPESCRIPT: "module-level",
    CSHARP: "static field",
    RUST: "static",
}
IMPORT_TIMES = {
    PYTHON: "when the module is imported",
    JAVASCRIPT: "when the module is imported",
    TYPESCRIPT: "when the module is imported",
    CSHARP: "when the type is first used (static initialization)",
}
# Each language's catalog of operations that must not run at import (C#: static init).
OPERATION_KEYS = {
    PYTHON: "python_operations",
    JAVASCRIPT: "javascript_operations",
    TYPESCRIPT: "javascript_operations",
    CSHARP: "csharp_operations",
}


def _import001(
    facts: ModuleFacts, source: SourceText, path: str, language: str, settings: Mapping[str, Any]
) -> list[Finding]:
    operations = {str(o) for o in settings[OPERATION_KEYS[language]]}
    aliases = import_aliases(facts.imports, language)
    found: list[Finding] = []
    for call in facts.guardrails.import_time_calls:
        qualified = qualified_callee(call.callee, aliases)
        if qualified not in operations:
            continue
        found.append(
            _finding(
                IMPORT001,
                str(settings["severity"]),
                path,
                call.span,
                f"{qualified} runs {IMPORT_TIMES[language]}: {call.text}",
                source,
                None,
                CONFIDENCE_EXACT,
            )
        )
    return found


def run_guardrail_rules(
    facts: ModuleFacts,
    source: SourceText,
    rules: Mapping[str, Any],
    path: str,
    language: str,
    active: frozenset[str],
) -> list[Finding]:
    """Findings of the active H3 rules for one file; ``rules`` is the ``rules`` table."""
    exc004 = section_severity(rules["exceptions"], EXC004.default_severity)
    exc006 = section_severity(rules["exceptions"], EXC006.default_severity)
    runners: tuple[tuple[RuleSpec, Callable[[], list[Finding]]], ...] = (
        (EXC004, lambda: _exc004(facts, source, path, exc004)),
        (EXC006, lambda: _exc006(facts, source, path, exc006)),
        (STUB001, lambda: _stub001(facts, source, path, rules["stubs"])),
        (STUB002, lambda: _stub002(facts, source, path, language, rules["stubs"])),
        (BOOL001, lambda: _bool001(facts, source, path, rules["boolean_arguments"])),
        (STATE001, lambda: _state001(facts, source, path, language, rules["module_state"])),
        (STATE002, lambda: _state002(facts, source, path, rules["module_state"])),
        (STATE003, lambda: _state003(facts, source, path, rules["module_state"])),
        (IMPORT001, lambda: _import001(facts, source, path, language, rules["import_effects"])),
        (DOM001, lambda: _dom001(facts, source, path, rules["dom"])),
    )
    found: list[Finding] = []
    for rule, run in runners:
        if rule.rule_id in active:
            found.extend(run())
    return found


def _dom001(
    facts: ModuleFacts, source: SourceText, path: str, settings: Mapping[str, Any]
) -> list[Finding]:
    classes = {str(c) for c in settings["classes"]}
    return [
        _finding(
            DOM001,
            str(settings["severity"]),
            path,
            guard.span,
            f"{guard.subject} instanceof {guard.class_name} drops an event whose target is an "
            f"SVG element (an icon inside a button) before {guard.subject}.closest(...) "
            f"(line {guard.closest.line}), which works on any Element: test instanceof Element",
            source,
            None,
            CONFIDENCE_EXACT,
        )
        for guard in facts.guardrails.element_guards
        if guard.class_name in classes
    ]
