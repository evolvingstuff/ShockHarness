"""Every setting is compared when the configuration changes, or says why it need not be.

The gaps these tests close (found by an audit, 2026-12-24): a key set tighter than the
strict profile could be put back, ``file_roles`` could take production files out of the
rules, and ``rules.call_boundaries.severity`` could be lowered, all without a finding.
"""

from collections.abc import Mapping
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from shockharness.config import CliOverrides, load_bundled_defaults, load_config_with_overrides
from shockharness.loosening import has_key, loosenings, value_at
from shockharness.loosening_keys import (
    CATALOGS,
    COMPARED_ELSEWHERE,
    DEPTHS,
    ENABLED_SUFFIX,
    NEUTRAL,
    ORDERED_SETTINGS,
    PERMISSIONS,
    THRESHOLDS,
)
from tests.unit.test_loosening import compare, write

DIRECT = (*ORDERED_SETTINGS, *THRESHOLDS, *DEPTHS, *CATALOGS, *PERMISSIONS)
ADDED = "an-added-entry"


def leaves(table: Mapping[str, Any], prefix: str) -> list[str]:
    found: list[str] = []
    for key, value in table.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, Mapping):
            found.extend(leaves(value, f"{dotted}."))
        else:
            found.append(dotted)
    return found


def places(key: str) -> list[str]:
    """Every table that accounts for ``key``."""
    found = ["direct"] * DIRECT.count(key)
    for name, table in (("elsewhere", COMPARED_ELSEWHERE), ("neutral", NEUTRAL)):
        found.extend(name for entry in table if key == entry or key.startswith(f"{entry}."))
    if len(found) == 0 and key.endswith(ENABLED_SUFFIX):
        found.append("enabled")
    return found


def test_every_setting_is_compared_or_says_why_not() -> None:
    accounted = {key: places(key) for key in leaves(load_bundled_defaults(), "")}
    assert {key: found for key, found in accounted.items() if len(found) != 1} == {}


def test_the_tables_name_only_settings_that_exist() -> None:
    defaults = load_bundled_defaults()
    named = [*DIRECT, *COMPARED_ELSEWHERE, *NEUTRAL]
    assert [key for key in named if not has_key(defaults, key)] == []


def test_every_switched_off_family_has_a_line(empty_root: Path) -> None:
    for key in leaves(load_bundled_defaults(), ""):
        if places(key) != ["enabled"]:
            continue
        section = key.removesuffix(ENABLED_SUFFIX)
        found = compare(
            empty_root, "[tool.shockharness]\n", f"[tool.shockharness.{section}]\nenabled = false\n"
        )
        assert [name for name, _ in found] == [section]


def with_value(key: str, value: Any) -> dict[str, Any]:
    values = load_bundled_defaults()
    node = values
    parts = key.split(".")
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value
    return values


def keys_of(key: str, before: Any, after: Any) -> list[str]:
    """What is reported for a change of ``key`` alone. No deviation lines are passed: the
    comparison must not depend on what the strict profile's value happens to be."""
    return [i.key for i in loosenings(with_value(key, before), [], with_value(key, after), [])]


@pytest.mark.parametrize("key", ORDERED_SETTINGS)
def test_each_ordered_setting_is_reported_only_when_it_loosens(key: str) -> None:
    order = ORDERED_SETTINGS[key]
    values = [{"True": True, "False": False}[v] if v in ("True", "False") else v for v in order]
    assert str(value_at(load_bundled_defaults(), key)) in order
    for tighter, looser in pairwise(values):
        assert keys_of(key, tighter, looser) == [key]
        assert keys_of(key, looser, tighter) == []


@pytest.mark.parametrize("key", [*THRESHOLDS, *DEPTHS])
def test_each_number_is_reported_only_when_it_loosens(key: str) -> None:
    low, high = 1, 2
    tighter, looser = (high, low) if key in DEPTHS else (low, high)
    assert keys_of(key, tighter, looser) == [key]
    assert keys_of(key, looser, tighter) == []


@pytest.mark.parametrize("key", CATALOGS)
def test_a_removed_catalog_entry_is_reported_whoever_added_it(key: str) -> None:
    entries = list(value_at(load_bundled_defaults(), key))
    assert keys_of(key, [*entries, ADDED], entries) == [key]
    assert keys_of(key, entries, [*entries, ADDED]) == []


@pytest.mark.parametrize("key", PERMISSIONS)
def test_an_added_permission_is_reported_and_a_removed_one_is_not(key: str) -> None:
    entries = list(value_at(load_bundled_defaults(), key))
    assert keys_of(key, entries, [*entries, ADDED]) == [key]
    assert keys_of(key, [*entries, ADDED], entries) == []


def test_a_setting_tightened_part_of_the_way_is_not_a_loosening(empty_root: Path) -> None:
    """The deviation line names every entry strict has and the project lacks, so its text
    changes when one comes back."""
    section = "[tool.shockharness.rules.async_lifecycle]\nroles = "
    assert compare(empty_root, section + "[]\n", section + '["production"]\n') == []
    looser = compare(empty_root, section + '["production"]\n', section + "[]\n")
    assert [key for key, _ in looser] == ["rules.async_lifecycle.roles"]


def test_a_production_file_named_as_configuration_is_reported(empty_root: Path) -> None:
    roles = "[tool.shockharness.file_roles]\nconfig = "
    found = compare(empty_root, roles + '["setup.py"]\n', roles + '["setup.py", "src/app.py"]\n')
    assert found == [
        (
            "file_roles.config",
            "file_roles.config adds 'src/app.py': rules that skip files of that role no longer "
            "judge the files they match",
        )
    ]


def test_a_widened_character_class_in_an_override_is_reported(empty_root: Path) -> None:
    def override(pattern: str) -> str:
        return (
            f'[[tool.shockharness.overrides]]\npaths = ["{pattern}"]\ndisable = ["EXC001"]\n'
            'reason = "generated"\n'
        )

    found = compare(empty_root, override("gen/v[1].py"), override("gen/v[123].py"))
    assert [key for key, _ in found] == ["overrides"]


@pytest.mark.parametrize(
    ("policy_key", "repository"),
    [
        (
            '[tool.shockharness.rules.defaults]\ntruthiness_fallbacks = "forbid"\n',
            '[tool.shockharness.rules.defaults]\ntruthiness_fallbacks = "review"\n',
        ),
        (
            "[tool.shockharness.file_roles]\nconfig = []\n",
            '[tool.shockharness.file_roles]\nconfig = ["src/app.py"]\n',
        ),
        (
            "[tool.shockharness.file_roles]\nconfig = []\n",
            '[tool.shockharness.rules.magic_numbers]\nconfiguration_files = ["src/app.py"]\n',
        ),
    ],
    ids=["tighter-than-strict", "file-roles", "legacy-spelling"],
)
def test_a_policy_file_holds_what_the_repository_would_put_back(
    empty_root: Path, tmp_path: Path, policy_key: str, repository: str
) -> None:
    write(tmp_path, "outside/policy.toml", policy_key)
    write(empty_root, ".shockharness.toml", repository)
    overrides = CliOverrides(
        profile=None, parse_errors=None, policy=tmp_path / "outside" / "policy.toml"
    )
    config = load_config_with_overrides(empty_root, None, overrides)
    assert len(config.policy_attempts) == 1
    assert config.values["file_roles"]["config"] == [] or "defaults" in policy_key
    assert config.values["rules"]["defaults"]["truthiness_fallbacks"] == (
        "forbid" if "defaults" in policy_key else "review"
    )
