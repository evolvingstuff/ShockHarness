"""Public library API.

Library consumers never need the CLI. All inputs are explicit (no defaults);
all failures are typed exceptions from :mod:`shockharness.errors` or explicit
statuses inside the returned structures.
"""

import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from shockharness import gate as gate_module
from shockharness.analysis import (
    CACHE_BYPASSED,
    AnalysisOptions,
    AnalysisOutcome,
    FileResult,
    analyze_files,
    analyze_text,
    with_unsupported_sources,
)
from shockharness.cache.store import (
    REASON_DISABLED,
    REASON_NO_CACHE_FLAG,
    STATUS_BYPASSED,
    STATUS_DISABLED,
    FileCache,
    cache_coverage_without_cache,
    cache_settings,
    open_cache,
)
from shockharness.config import EffectiveConfig, load_config, protected_gate
from shockharness.contracts.references import reference_issues
from shockharness.discovery import DiscoveryResult, discover
from shockharness.errors import ConfigError, UsageError
from shockharness.findings import Finding
from shockharness.gate import NO_REGRESSIONS, GateResult
from shockharness.gating.baseline import Baseline, unmarked
from shockharness.gating.baseline import apply_baseline as apply_baseline_fingerprints
from shockharness.history.hotspots import collect_history
from shockharness.report import (
    Report,
    build_report,
    build_summary,
    execution_summary,
    rebuild_with_findings,
)
from shockharness.roles import FILE_ROLES_KEY, role_classifier
from shockharness.rules import registry
from shockharness.rules.accepted_policy import AcceptedResult, accepted_policy
from shockharness.rules.boundary_usage import unused_boundary_findings
from shockharness.rules.policy_integrity import fingerprinted, policy_attempt_findings
from shockharness.rules.property_registrations import predicate_findings
from shockharness.rules.registry import VERIFICATION_SECTION

SOURCE_PSEUDO_PATH = "<source>"


def analyze_source(source: str, language: str, config: EffectiveConfig) -> FileResult:
    """Analyze one in-memory source text. ``language`` is ``python``, ``javascript``,
    ``typescript`` or ``csharp``."""
    if language not in registry.SUPPORTED_LANGUAGES:
        raise UsageError(
            f"unsupported language {language!r}; "
            f"use one of {', '.join(registry.SUPPORTED_LANGUAGES)}",
            None,
        )
    return analyze_text(
        SOURCE_PSEUDO_PATH,
        language,
        source,
        config,
        AnalysisOptions(inline_suppressions=True, cache=CACHE_BYPASSED),
    )


def analyze_paths(
    paths: Sequence[Path],
    root: Path,
    config: EffectiveConfig,
    options: AnalysisOptions,
) -> Report:
    """Discover files under ``paths`` (relative to ``root``), analyze them, evaluate the gate.

    Pure analysis: no git is run. ``metrics.complexity`` and ``metrics.graph`` are
    complete; ``metrics.history`` says ``not_collected`` until :func:`with_history`
    is applied. Complexity never affects the gate here.
    """
    started = time.perf_counter()
    check_contract_references(root, config)
    discovery = discover(root, list(paths), config)
    cache, cache_coverage = open_run_cache(root, config, options)
    return analyze_tree(
        root, discovery, config, options, cache, cache_coverage, started, include_attempts=True
    )[0]


def analyze_tree(
    root: Path,
    discovery: DiscoveryResult,
    config: EffectiveConfig,
    options: AnalysisOptions,
    cache: FileCache | None,
    cache_coverage: dict[str, Any],
    started: float,
    *,
    include_attempts: bool,
) -> tuple[Report, AnalysisOutcome]:
    """One pipeline for a checkout or an exported tree. Revision comparisons add
    policy attempts once, with the stricter verification settings, after both scans."""
    tree_config = replace(config, root=root)
    # Anchor configuration findings to the exported file when one exists. The
    # selected policy still comes from the caller, never the tree being checked.
    source = Path(config.source.path).resolve()
    if root != config.root and source.is_relative_to(config.root.resolve()):
        anchor = root / source.relative_to(config.root.resolve())
        tree_config = replace(tree_config, source=replace(config.source, path=str(anchor)))
    outcome = analyze_files(discovery.files, tree_config, options, cache)
    if cache is not None:
        cache_coverage = cache.coverage()
    files = with_unsupported_sources(outcome.files, discovery, config)
    # VERIFY003 for repository keys that tried to loosen the --policy file (H2 part 2):
    # the only verification finding a run without a base revision can produce.
    attempts: tuple[Finding, ...] = ()
    if include_attempts:
        attempts = fingerprinted(
            policy_attempt_findings(config, root, config.section(VERIFICATION_SECTION))
        )
    extra = (
        *attempts,
        # EXC005: a declared boundary that no catch in its files uses.
        *unused_boundary_findings(outcome.catches, root, tree_config),
        # PROP005: a verify-level catalog whose registration module misses predicates.
        *predicate_findings(root, tree_config),
        # LINK001, LINK002: link files that do not hold, properties nothing tests.
        *outcome.links.findings,
    )
    classifier = role_classifier(config.values[FILE_ROLES_KEY])
    extra_roles = {f.path: classifier.classify(f.path).role for f in extra}
    findings = [*(f for result in files for f in result.findings), *extra]
    verdict = gate_module.evaluate(findings, files, config, None, NO_REGRESSIONS)
    elapsed = time.perf_counter() - started
    return build_report(
        files,
        discovery,
        config,
        verdict,
        outcome.metrics,
        elapsed,
        cache_coverage,
        extra,
        extra_roles,
    ), outcome


def check_contract_references(root: Path, config: EffectiveConfig) -> None:
    """Property contracts (enabled): every Python producer and sink reference must resolve
    in the project (spec §8.1); an unresolved one is a configuration error (exit 2)."""
    issues = reference_issues(root, config.values)
    if len(issues) > 0:
        raise ConfigError(
            "property contract references do not resolve:\n  "
            + "\n  ".join(issue.render() for issue in issues),
            config.source.path,
        )


def open_run_cache(
    root: Path, config: EffectiveConfig, options: AnalysisOptions
) -> tuple[FileCache | None, dict[str, Any]]:
    """The cache for this run (``None`` when disabled or bypassed) and the
    ``coverage.cache`` block that applies when no cache is open."""
    settings = cache_settings(config)
    directory = str(settings["directory"])
    if options.cache == CACHE_BYPASSED:
        return None, cache_coverage_without_cache(STATUS_BYPASSED, directory, REASON_NO_CACHE_FLAG)
    if settings["enabled"] is False:
        return None, cache_coverage_without_cache(STATUS_DISABLED, directory, REASON_DISABLED)
    return open_cache(root, config), {}


def apply_baseline(report: Report, baseline: Baseline, config: EffectiveConfig) -> Report:
    """Mark the report's findings against ``baseline`` and re-evaluate the gate.

    ``gates.legacy`` decides what a match means: ``baseline`` (counted, never fails),
    ``ignore`` (not counted), ``fail`` (the baseline is recorded but not applied).
    """
    config = protected_gate(config, report.accepted)
    marked, application = apply_baseline_fingerprints(
        report.findings, baseline, config.values["gates"]["legacy"], config.digest
    )
    verdict = gate_module.evaluate(marked, report.files, config, application, NO_REGRESSIONS)
    return rebuild_with_findings(report, marked, verdict)


def evaluate_gate(report: Report, baseline: Baseline | None, config: EffectiveConfig) -> GateResult:
    """Re-evaluate a report's gate under ``config``, optionally against ``baseline``."""
    if baseline is None:
        config = protected_gate(config, report.accepted)
        return gate_module.evaluate(
            unmarked(report.findings),
            list(report.files),
            config,
            None,
            NO_REGRESSIONS,
        )
    if not isinstance(baseline, Baseline):
        raise UsageError(
            "baseline must be a shockharness.gating.baseline.Baseline, "
            f"got {type(baseline).__name__}",
            None,
        )
    return apply_baseline(report, baseline, config).gate


ACCEPTED_COVERAGE = "accepted_configuration"


def with_accepted_policy(
    report: Report, root: Path, explicit: Path | None, config: EffectiveConfig
) -> Report:
    """Add VERIFY003 for every rule the working configuration switches off since the
    accepted one (spec 21.1 decision 35) and re-evaluate the gate.

    Runs local git (the accepted configuration is the merge base with ``origin/HEAD``, else
    ``HEAD``, else what ``init`` writes); ``explicit`` is the run's ``--config`` path.
    ``coverage.accepted_configuration`` says what was compared, or why nothing was.
    """
    result = accepted_policy(root, explicit)
    return _add_accepted(report, result, protected_gate(config, result.floor))


def checked_paths(
    paths: Sequence[Path],
    root: Path,
    explicit: Path | None,
    config: EffectiveConfig,
    options: AnalysisOptions,
) -> Report:
    """Enforce the accepted gate before discovery statuses and the verdict are computed."""
    result = accepted_policy(root, explicit)
    effective = protected_gate(config, result.floor)
    return _add_accepted(analyze_paths(paths, root, effective, options), result, effective)


def _add_accepted(report: Report, result: AcceptedResult, config: EffectiveConfig) -> Report:
    findings = [*report.findings, *result.findings]
    verdict = gate_module.evaluate(findings, list(report.files), config, None, NO_REGRESSIONS)
    rebuilt = rebuild_with_findings(report, findings, verdict)
    analyzed = {file.path for file in rebuilt.files}
    classifier = role_classifier(config.values[FILE_ROLES_KEY])
    roles = {
        f.path: classifier.classify(f.path).role for f in rebuilt.findings if f.path not in analyzed
    }
    return replace(
        rebuilt,
        config=config,
        accepted=result.floor,
        coverage={**report.coverage, ACCEPTED_COVERAGE: result.coverage},
        execution_summary=execution_summary(rebuilt.files, rebuilt.findings),
        summary=build_summary(rebuilt.files, rebuilt.findings, report.metrics, roles),
    )


def with_history(report: Report, root: Path, revision: str, config: EffectiveConfig) -> Report:
    """Attach ``metrics.history`` read from local git for the report's files at ``revision``.

    Degrades explicitly: without git, outside a repository, or with
    ``history.enabled = false`` the metrics say so and why. Hotspots are computed from
    the churn and ``metrics.complexity``. Never affects the gate.
    """
    history = collect_history(
        root, revision, [f.path for f in report.files], config, report.metrics["complexity"]
    )
    metrics = dict(report.metrics)
    metrics["history"] = history
    return replace(report, metrics=metrics)


__all__ = [
    "AnalysisOptions",
    "Baseline",
    "EffectiveConfig",
    "FileResult",
    "GateResult",
    "Report",
    "analyze_paths",
    "analyze_source",
    "apply_baseline",
    "evaluate_gate",
    "load_config",
    "with_accepted_policy",
    "with_history",
]
