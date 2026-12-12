"""Require a passing control and a failing regression test for each deliberate fault.

Run with the development environment's Python. Each mutant runs from a private
copy of the package. The checkout and the installed package remain untouched.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "shockharness"


@dataclass(frozen=True)
class Mutation:
    module: str
    original: str
    fault: str
    test: str


MUTATIONS = (
    Mutation(
        "gate.py",
        "new_hard = hard - legacy_hard",
        "new_hard = 0",
        "test_gate_and_report.py::test_violations_fail",
    ),
    Mutation(
        "loosening.py",
        "order.index(new) > order.index(old)",
        "order.index(new) < order.index(old)",
        "test_loosening.py::test_ordered_settings_only_count_towards_the_looser_end",
    ),
    Mutation(
        "config.py",
        "stricter[key] = old",
        "stricter[key] = value_at(config.values, key)",
        "test_gate_review.py::test_switch_to_warn_cannot_approve_itself",
    ),
    Mutation(
        "gating/baseline.py",
        "keys.append(contexts[bounds])",
        "keys.append(_context(finding.evidence))",
        "test_gate_review.py::test_changed_construct_is_new",
    ),
    Mutation(
        "gating/baseline.py",
        "f.with_baseline(None) if f.baseline is not None else f",
        "f",
        "test_gate_review.py::test_reevaluation_drops_previous_baseline",
    ),
    Mutation(
        "gating/diff.py",
        "STATUS_UNCHANGED if fingerprint in base_by_fp else STATUS_NEW",
        "STATUS_UNCHANGED",
        "test_gate_review.py::test_changed_construct_is_new",
    ),
    Mutation(
        "discovery.py",
        "onerror=traversal_error",
        "onerror=None",
        "test_gate_failures.py::test_walk_failure_always_names_directory",
    ),
    Mutation(
        "cache/store.py",
        '"content": _sha256(content)',
        '"content": "same"',
        "test_cache.py::test_changing_one_file_reanalyzes_only_that_file",
    ),
)


def run_tests(directory: Path, tests: list[str]) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "PYTHONPATH": str(directory), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "--color=no",
            *("tests/unit/" + test for test in tests),
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def check_mutation(directory: Path, change: Mutation) -> None:
    target = directory / "shockharness" / change.module
    source = (PACKAGE / change.module).read_text(encoding="utf-8")
    if source.count(change.original) != 1:
        raise RuntimeError(f"Update mutation target in {change.module}: {change.original!r}")
    target.write_text(source.replace(change.original, change.fault), encoding="utf-8")
    result = run_tests(directory, [change.test])
    target.write_text(source, encoding="utf-8")
    if result.returncode == 0:
        raise RuntimeError(f"Undetected fault in {change.module}: {change.fault}")
    assertion = any(
        marker in result.stdout
        for marker in ("E   assert ", "E   AssertionError:", "E   Failed: DID NOT RAISE")
    )
    if result.returncode != 1 or not assertion:
        raise RuntimeError(f"Unexpected test error: {result.stdout}\n{result.stderr}")
    print(f"Detected {change.module} change with {change.test}")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="gate-mutations-") as temporary:
        directory = Path(temporary)
        shutil.copytree(
            PACKAGE,
            directory / "shockharness",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        control = run_tests(directory, sorted({item.test for item in MUTATIONS}))
        if control.returncode != 0:
            raise RuntimeError(f"Control failed: {control.stdout}\n{control.stderr}")
        for change in MUTATIONS:
            check_mutation(directory, change)
    print(f"Detected all {len(MUTATIONS)} deliberate faults")


if __name__ == "__main__":
    main()
