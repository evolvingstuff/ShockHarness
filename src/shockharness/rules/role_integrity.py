"""ROLE001: is code classified as a test really a test? (spec 21.1 decision 24)

The test role is an exemption: the H3/H5 rules apply to production files only. So the
claim "this is a test" is checked from two directions, in the cross-file phase:

* **who imports it** (exact): a production-role file that imports a test-role file,
  through a resolved edge of the module graph, ships that test-role code. The finding is
  at the import, in the production file;
* **what it contains** (review by default): a test-role file whose verification facts
  hold no test case, and that matches none of ``support_files``. A JavaScript script that
  verifies by running (Node's assertion module, no framework) counts when an assertion
  that can fail runs in it (``ir/javascript_scripts.py``). In Rust (R4), a test file
  that declares other files as modules (``mod util;``) gathers a test crate, and a file
  another test file declares that way is one of its modules: neither is judged.

The third direction (a change that newly classifies a production file as a test) needs a
base revision and is VERIFY003's (rules/policy_integrity.py).
"""

from collections.abc import Mapping, Sequence
from typing import Any

from shockharness.complexity.callgraph import CONFIDENCE_RESOLVED, CallGraph
from shockharness.complexity.rust_calls import module_candidates
from shockharness.findings import STATUS_VIOLATION, Finding
from shockharness.globs import compile_globset
from shockharness.ir.model import (
    CONFIDENCE_APPROXIMATE,
    CONFIDENCE_EXACT,
    ModuleFacts,
    ScriptFacts,
    Span,
)
from shockharness.roles import ROLE_PRODUCTION, ROLE_TEST
from shockharness.rules.registry import ROLE001
from shockharness.source import SourceText

FIRST_LINE_SPAN = Span(line=1, column=1, end_line=1, end_column=1)


class RoleFile:
    """What ROLE001 needs from one analyzed file."""

    def __init__(
        self,
        path: str,
        role: str,
        role_pattern: str | None,
        facts: ModuleFacts,
        source: SourceText,
        applies: bool,
    ) -> None:
        self.path = path
        self.role = role
        self.role_pattern = role_pattern
        self.facts = facts
        self.source = source
        self.applies = applies


def _finding(severity: str, file: RoleFile, span: Span, message: str, confidence: str) -> Finding:
    return Finding(
        rule_id=ROLE001.rule_id,
        rule_version=ROLE001.version,
        severity=severity,
        path=file.path,
        span=span,
        message=message,
        evidence=file.source.excerpt(span.line),
        confidence=confidence,
        status=STATUS_VIOLATION,
        remediation=ROLE001.remediation,
        safe_autofix=False,
        scope=None,
        suppression=None,
        fingerprint=None,
        baseline=None,
        occurrence=None,
    )


def _classified(file: RoleFile) -> str:
    if file.role_pattern is None:
        return "classified as a test file"
    return f"classified as a test file by {file.role_pattern!r}"


def _imports_of_tests(
    files: Mapping[str, RoleFile], graph: CallGraph, severity: str
) -> list[Finding]:
    found: list[Finding] = []
    for edge in graph.module_edges:
        if edge.confidence != CONFIDENCE_RESOLVED or edge.target is None:
            continue
        if edge.source not in files or edge.target not in files:
            continue
        importer, imported = files[edge.source], files[edge.target]
        if not importer.applies or importer.role != ROLE_PRODUCTION or imported.role != ROLE_TEST:
            continue
        found.append(
            _finding(
                severity,
                importer,
                edge.span,
                f"production code imports {imported.path}, {_classified(imported)}: that code "
                "ships, yet the production rules do not apply to it",
                CONFIDENCE_EXACT,
            )
        )
    return found


def _test_crate_parts(files: Mapping[str, RoleFile]) -> frozenset[str]:
    """Rust test files that gather modules from other files, and the files they gather."""
    found: set[str] = set()
    for file in files.values():
        declared = [m for m in file.facts.rust_structure.modules if not m.inline]
        if file.role != ROLE_TEST or len(declared) == 0:
            continue
        found.add(file.path)
        found.update(c for module in declared for c in module_candidates(file.path, module))
    return frozenset(found)


def _able_to_fail(script: ScriptFacts) -> int:
    """The assertions that run when the script does and are not always true."""
    return sum(check.assertions - len(check.tautologies) for check in script.checks)


def _why_not_a_test(script: ScriptFacts) -> str:
    """What a file with no framework test case holds instead."""
    written = sum(check.assertions + check.unrun for check in script.checks)
    if written == 0:
        return "contains no test case"
    if _able_to_fail(script) == 0:
        return (
            f"contains no test case, and none of its {written} assertion(s) both runs and can "
            "fail when the file is run as a script"
        )
    return (
        "contains no test case, and is not a standalone script either: it exports code "
        "without a main guard (require.main === module)"
    )


def _verifies(facts: ModuleFacts) -> bool:
    """The file holds a framework test case, or is a script whose assertions can fail."""
    verification = facts.verification
    if len(verification.cases) > 0:
        return True
    return verification.script.standalone and _able_to_fail(verification.script) > 0


def _empty_tests(files: Mapping[str, RoleFile], settings: Mapping[str, Any]) -> list[Finding]:
    support = compile_globset([str(g) for g in settings["support_files"]])
    severity = str(settings["empty_test_severity"])
    gathered = _test_crate_parts(files)
    found: list[Finding] = []
    for file in files.values():
        if not file.applies or file.role != ROLE_TEST or support.matches(file.path):
            continue
        if _verifies(file.facts) or file.path in gathered:
            continue
        found.append(
            _finding(
                severity,
                file,
                FIRST_LINE_SPAN,
                f"{file.path} is {_classified(file)} but "
                f"{_why_not_a_test(file.facts.verification.script)}; if it is support "
                "code, list it in rules.role_integrity.support_files, otherwise it should not be "
                "exempt from the production rules",
                CONFIDENCE_APPROXIMATE,
            )
        )
    return found


def run_role_integrity(
    files: Sequence[RoleFile], graph: CallGraph, settings: Mapping[str, Any]
) -> dict[str, list[Finding]]:
    """ROLE001 findings per path, for the files where the rule applies."""
    by_path = {file.path: file for file in files}
    found: dict[str, list[Finding]] = {}
    for finding in [
        *_imports_of_tests(by_path, graph, str(settings["severity"])),
        *_empty_tests(by_path, settings),
    ]:
        if finding.path not in found:
            found[finding.path] = []
        found[finding.path].append(finding)
    return found
