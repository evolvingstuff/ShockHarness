"""Which way each configuration setting loosens: the tables :mod:`shockharness.loosening`
compares two configurations with.

Every key of the bundled defaults is in exactly one place here: compared directly (an
order, a threshold, a catalog, a permission), or in :data:`COMPARED_ELSEWHERE` or
:data:`NEUTRAL` with the reason. ``tests/unit/test_loosening_keys.py`` fails for a new
setting that is in none, so a setting cannot be added that loosens without a word.

The comparison is between the two configurations, not with the strict profile: a project
that set a key tighter than strict is told when it is put back.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from shockharness.schema import MUST_USE_ENTRY

# RESULT001's section: its catalog entries may carry an argument count.
RESULTS_SECTION = "results"
# In a guardrail section, removing an entry of a catalog loosens, and adding one to a
# permission does.
GUARDRAIL_CATALOGS = (
    ("stubs", "roles"),
    ("stubs", "test_path_segments"),
    ("stubs", "mock_modules"),
    ("assertions", "roles"),
    ("assertions", "external_reads"),
    ("boolean_arguments", "roles"),
    ("module_state", "roles"),
    ("import_effects", "roles"),
    ("import_effects", "python_operations"),
    ("import_effects", "javascript_operations"),
    ("import_effects", "csharp_operations"),
    ("async_lifecycle", "roles"),
    ("async_lifecycle", "python_coroutine_apis"),
    ("async_lifecycle", "javascript_promise_apis"),
    ("async_lifecycle", "csharp_task_apis"),
    ("async_lifecycle", "rust_future_apis"),
    ("async_lifecycle", "gates"),
    ("call_boundaries", "python_disk_writes"),
    ("call_boundaries", "javascript_disk_writes"),
    ("call_boundaries", "python_network"),
    ("call_boundaries", "javascript_network"),
    ("processes", "roles"),
    ("processes", "python_process_apis"),
    ("processes", "javascript_process_apis"),
    ("processes", "csharp_process_apis"),
    ("processes", "rust_process_apis"),
    ("processes", "python_relaunch_apis"),
    ("results", "roles"),
    ("results", "python_must_use"),
    ("results", "javascript_must_use"),
    ("results", "csharp_must_use"),
    ("types", "roles"),
    ("sleep", "roles"),
    ("godot_names", "roles"),
    ("sleep", "python_sleep_apis"),
    ("sleep", "csharp_sleep_apis"),
    ("sleep", "rust_sleep_apis"),
    ("retry", "roles"),
    ("retry", "retry_decorators"),
    ("batches", "roles"),
    ("input", "roles"),
    ("input", "python_sources"),
    ("input", "javascript_sources"),
    ("input", "python_sinks"),
    ("input", "javascript_sinks"),
    ("input", "python_config_reads"),
    ("input", "javascript_config_reads"),
    ("consistency", "roles"),
    ("consistency", "python_fabricators"),
    ("consistency", "javascript_fabricators"),
    ("consistency", "issuer_prefixes"),
    ("sentinels", "roles"),
    ("sentinels", "values"),
    ("dom", "roles"),
    ("dom", "classes"),
    ("magic_strings", "roles"),
    ("magic_strings", "kinds"),
)
TYPE_SWITCHES = (
    "report_any",
    "report_cast",
    "report_non_null",
    "report_unsafe",
    "report_type_ignore",
)
GUARDRAIL_PERMISSIONS = (
    ("boolean_arguments", "allowed_callees"),
    ("async_lifecycle", "supervisors"),
    ("role_integrity", "support_files"),
    ("import_effects", "script_files"),
    ("input", "python_validators"),
    ("input", "javascript_validators"),
    ("sentinels", "python_index_callees"),
    ("sentinels", "javascript_index_callees"),
    ("sentinels", "csharp_index_callees"),
    ("sentinels", "rust_index_callees"),
    ("sentinels", "standard_targets"),
    ("magic_strings", "message_callees"),
    ("magic_strings", "allowed"),
)

SEVERITIES = ("error", "warning", "review")
MODES = ("forbid", "review", "allow")
TIGHT_WHEN_TRUE = ("True", "False")
TIGHT_WHEN_FALSE = ("False", "True")

# Strictest first: a later value is looser.
ORDERED_SETTINGS: Mapping[str, tuple[str, ...]] = {
    "gates.new_hard_violations": ("fail", "warn"),
    "gates.legacy": ("fail", "baseline", "ignore"),
    "gates.complexity_regressions": ("fail", "warn", "ignore"),
    "unsupported_sources": ("fail", "warn", "ignore"),
    "parse_errors": ("fail", "warn"),
    "rules.verification.severity": SEVERITIES,
    "rules.verification.rule_switching_severity": SEVERITIES,
    # Allowing -1 is the default; a project that had it off and turns it on loosens.
    "rules.magic_numbers.allow_unary_negative_one": ("False", "True"),
    "rules.magic_numbers.named_constant_definitions": ("report", "allow"),
    "rules.magic_numbers.magic004_severity": SEVERITIES,
    "rules.magic_numbers.magic005_severity": SEVERITIES,
    "rules.types.type002_severity": SEVERITIES,
    "complexity.fan_out_severity": ("warning", "review"),
    "rules.stubs.severity": SEVERITIES,
    "rules.assertions.severity": SEVERITIES,
    "rules.boolean_arguments.severity": SEVERITIES,
    "rules.module_state.severity": SEVERITIES,
    "rules.module_state.state002_severity": SEVERITIES,
    "rules.module_state.state003_severity": SEVERITIES,
    "rules.import_effects.severity": SEVERITIES,
    "rules.async_lifecycle.severity": SEVERITIES,
    "rules.stubs.stub003_severity": SEVERITIES,
    "rules.processes.severity": SEVERITIES,
    "rules.results.severity": SEVERITIES,
    "rules.types.severity": SEVERITIES,
    "rules.sleep.severity": SEVERITIES,
    "rules.retry.severity": SEVERITIES,
    "rules.batches.severity": SEVERITIES,
    "rules.role_integrity.severity": SEVERITIES,
    "rules.role_integrity.empty_test_severity": SEVERITIES,
    "rules.input.severity": SEVERITIES,
    "rules.assertions.assert002_severity": SEVERITIES,
    "rules.input.input002_severity": SEVERITIES,
    "rules.consistency.severity": SEVERITIES,
    "rules.sentinels.severity": SEVERITIES,
    "rules.dom.severity": SEVERITIES,
    "rules.dom.dom002_severity": SEVERITIES,
    "rules.dom.dom003_severity": SEVERITIES,
    "rules.dead_code.severity": SEVERITIES,
    "rules.dead_code.dead002_severity": SEVERITIES,
    "rules.duplicates.severity": SEVERITIES,
    "rules.duplicates.dup002_severity": SEVERITIES,
    "rules.import_boundaries.severity": SEVERITIES,
    "rules.godot_names.severity": SEVERITIES,
    "rules.godot_names.godot002_severity": SEVERITIES,
    "rules.godot_names.godot004_severity": SEVERITIES,
    "rules.magic_strings.mode": ("fail", "review"),
    "rules.call_boundaries.severity": SEVERITIES,
    "rules.model_links.severity": SEVERITIES,
    "rules.model_links.link002_severity": SEVERITIES,
    "rules.model_links.link003_severity": SEVERITIES,
    "rules.magic_numbers.severity": ("error", "review"),
    "rules.exceptions.severity": ("error", "review"),
    "rules.defaults.severity": ("error", "review"),
    "rules.defaults.function_parameters": MODES,
    "rules.defaults.dataclass_fields": MODES,
    "rules.defaults.missing_value_fallbacks": MODES,
    "rules.defaults.truthiness_fallbacks": MODES,
    "rules.defaults.nullish_fallbacks": MODES,
    "rules.defaults.configuration_fallbacks": MODES,
    "rules.defaults.fallback_helpers": MODES,
    "rules.magic_numbers.exclude_configuration_files": TIGHT_WHEN_FALSE,
    "rules.exceptions.transparent_rethrow": TIGHT_WHEN_FALSE,
    "rules.assertions.allow_type_narrowing": TIGHT_WHEN_FALSE,
    "rules.verification.report_narrow_suppressions": TIGHT_WHEN_TRUE,
    "rules.types.report_any": TIGHT_WHEN_TRUE,
    "rules.types.report_cast": TIGHT_WHEN_TRUE,
    "rules.types.report_non_null": TIGHT_WHEN_TRUE,
    "rules.types.report_unsafe": TIGHT_WHEN_TRUE,
    "rules.types.report_type_ignore": TIGHT_WHEN_TRUE,
    "rules.magic_numbers.fail_on_unknown": TIGHT_WHEN_TRUE,
    "rules.exceptions.fail_on_unknown": TIGHT_WHEN_TRUE,
    "rules.defaults.fail_on_unknown": TIGHT_WHEN_TRUE,
    "rules.verification.fail_on_unknown": TIGHT_WHEN_TRUE,
    "rules.async_lifecycle.fail_on_unknown": TIGHT_WHEN_TRUE,
    "complexity.fail_on_unknown": TIGHT_WHEN_TRUE,
    "complexity.cyclomatic_counts_boolean_operators": TIGHT_WHEN_TRUE,
    # Files behind a symbolic link are analyzed only while it is on.
    "follow_symlinks": TIGHT_WHEN_TRUE,
}
# A higher value reports less.
THRESHOLDS = (
    "complexity.cognitive_warn",
    "complexity.cyclomatic_warn",
    "complexity.max_nesting_warn",
    "complexity.npath_warn",
    "complexity.fan_out_warn",
    "complexity.max_lines_warn",
    "rules.types.annotated_share",  # TYPE002: a higher share needed before it reports
    "rules.types.min_annotated_functions",
    "rules.duplicates.min_statements",  # DUP001/DUP002: larger functions only
    "rules.duplicates.min_tokens",
    "rules.duplicates.similarity",  # DUP002: versions must be more alike to be linked
    "rules.magic_strings.min_length",
    "rules.magic_strings.min_occurrences",
    "rules.magic_strings.min_files",
    "rules.magic_strings.min_compared_files",
    "rules.consistency.guard_min_sites",
    "rules.consistency.guard_min_percent",
)
# A lower value reports less, or lets an agent stop sooner.
# (NPath saturates at its cap: a cap at or under the threshold silences CPLX004.)
DEPTHS = ("rules.input.max_depth", "complexity.npath_cap", "hooks.stop.max_blocks")

FILE_ROLE_LISTS = (
    "file_roles.generated",
    "file_roles.vendor",
    "file_roles.config",
    "file_roles.test",
    "file_roles.docs",
)
# Removing an entry loosens.
CATALOGS = (
    *(f"rules.{section}.{key}" for section, key in GUARDRAIL_CATALOGS),
    "rules.stubs.markers",
    "rules.model_links.files",
)
# Adding an entry loosens.
PERMISSIONS = (
    *(f"rules.{section}.{key}" for section, key in GUARDRAIL_PERMISSIONS),
    *FILE_ROLE_LISTS,
    "rules.magic_numbers.allowed_values",
    "rules.dom.press_exclusions",
)

# Keys, or tables of keys, that ``loosening`` compares in another way.
COMPARED_ELSEWHERE: Mapping[str, str] = {
    "profile": "a deviation line, and the values it sets are compared",
    "include": "loosening._scope",
    "exclude": "loosening._scope",
    "overrides": "a deviation line per entry",
    "rules.exceptions.transparent_guards": "a deviation line per entry",
    "rules.exceptions.capture_managers": "a deviation line per entry",
    "rules.exceptions.boundaries": "a deviation line per entry",
    "rules.module_state.allowed": "a deviation line per entry",
    "rules.verification.allowed_skip_reasons": "a deviation line per entry",
    "rules.property_contracts": "loosening._property_contracts",
    "rules.dead_code.enabled": "loosening._dead_code",
    "rules.dead_code.roles": "loosening._dead_code",
    "rules.dead_code.entry_points": "loosening._dead_code",
    "rules.duplicates.enabled": "loosening._opt_in_off_or_roles",
    "rules.duplicates.roles": "loosening._opt_in_off_or_roles",
    "rules.import_boundaries.forbidden": "loosening._import_boundaries",
    "rules.call_boundaries.forbidden": "loosening._call_boundaries",
    "suppressions.forbidden": "loosening._suppression_bans",
    "rules.magic_numbers.configuration_files": "merged into file_roles.config when loaded",
}
# ``<section>.enabled`` of every other family: a deviation line ("... is disabled").
ENABLED_SUFFIX = ".enabled"

# Settings whose value cannot hide a finding, and why.
NEUTRAL: Mapping[str, str] = {
    "rules.exceptions.mode": "it has one value",
    "complexity.npath_only_without_cognitive": "the NPath number moves into CPLX002's message",
    "complexity.abstraction_displacement": "an experimental metric with no rule",
    "history": "report-only metrics",
    "cache": "where results are kept",
    "skills": "a notice beside the report",
    "hooks.stop.shown": "how many of a block's findings are printed in full",
}


def listed(section: str, value: Any, entries: Sequence[Any]) -> bool:
    """``value`` is in ``entries``; a RESULT001 entry with an argument count
    (``.join/1``) is also covered by the same callee without one (``.join``)."""
    if value in entries:
        return True
    if section != RESULTS_SECTION:
        return False
    match = MUST_USE_ENTRY.fullmatch(str(value))
    return match is not None and match.group("name") in entries
