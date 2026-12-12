"""Check incremental results against a fresh run after sequences of edits and policy changes."""

from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule, run_state_machine_as_test

from shockharness.analysis import CACHE_BYPASSED, CACHE_CONFIGURED, AnalysisOptions
from shockharness.api import analyze_paths, apply_baseline, evaluate_gate, load_config
from shockharness.gating.baseline import build_baseline
from shockharness.output.json import render
from tests.conftest import without_cache_block


class GateSequence(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.directory = TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.source = self.root / "résumé 🐍.py"
        self.source.write_text("x = 2\n", encoding="utf-8")
        self.inline = True
        self.saved = self.baseline()

    def scan(self, cache):
        config = load_config(self.root, None)
        return analyze_paths([self.root], self.root, config, AnalysisOptions(self.inline, cache))

    def baseline(self):
        report = self.scan(CACHE_BYPASSED)
        return build_baseline(report.findings, report.tool_version, report.config.digest)

    @rule(
        value=st.sampled_from(
            ["1", "2", "3", "(", '4  # shockharness: ignore[MAGIC001] reason="fixture"']
        )
    )
    def edit(self, value):
        self.source.write_text(f"x = {value}\n", encoding="utf-8")

    @rule(legacy=st.sampled_from(["ignore", "baseline", "fail"]), inline=st.booleans())
    def change_policy(self, legacy, inline):
        self.inline = inline
        (self.root / ".shockharness.toml").write_text(
            f'[tool.shockharness.gates]\nlegacy = "{legacy}"\n', encoding="utf-8"
        )

    @rule()
    def save_baseline(self):
        self.saved = self.baseline()

    @rule()
    def corrupt_index(self):
        (self.root / ".shockharness-cache/index.json").write_bytes(b"{broken")

    @invariant()
    def compare(self):
        fresh = self.scan(CACHE_BYPASSED)
        config = fresh.config
        cached = self.scan(CACHE_CONFIGURED)
        assert without_cache_block(render(cached)) == without_cache_block(render(fresh))
        marked = apply_baseline(cached, self.saved, config)
        assert marked.gate == evaluate_gate(fresh, self.saved, config)
        assert evaluate_gate(marked, None, config) == fresh.gate
        replacement = self.baseline()
        assert evaluate_gate(marked, replacement, config) == evaluate_gate(
            fresh, replacement, config
        )

    def teardown(self):
        self.directory.cleanup()


def test_incremental_gate_matches_fresh_analysis():
    run_state_machine_as_test(
        GateSequence, settings=settings(max_examples=12, stateful_step_count=8, deadline=None)
    )
