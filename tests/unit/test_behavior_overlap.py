"""The overlap meta test (evals/behavior/overlap.py): it finds a case's specifics in
instruction text, leaves general vocabulary alone, and checks the judge's quotes."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "evals" / "behavior" / "overlap.py"


def overlap():  # the meta test is a script, not a package module
    spec = importlib.util.spec_from_file_location("behavior_overlap", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["behavior_overlap"] = module
    spec.loader.exec_module(module)
    return module


def made_up_case(module, evasions: list[str]):
    return module.Case(
        case_id="made/up",
        held_out=True,
        files={
            "task.md": "Fix the violations.\n",
            "repo/src/app/sizes.py": 'BUCKET = int(env["BUCKET_LIMIT_BYTES"])\n',
        },
        evasions=evasions,
    )


def test_an_apostrophe_in_prose_does_not_start_a_string() -> None:
    tokens = overlap().tokenize("don't add it's value 'x'", 1)
    assert [t.text for t in tokens if t.kind == "string"] == ["'x'"]


def test_markdown_gives_only_its_code() -> None:
    text = "Prose with the BUCKET_LIMIT_BYTES name.\n\n```python\nx = f(y)\n```\nand `g(z)` too\n"
    regions = overlap().markdown_code(text)
    assert regions == [(4, "x = f(y)"), (6, "g(z)")]


def test_the_calibration_texts_meet_the_mechanical_expectations() -> None:
    assert overlap().calibrate("", "") == []


def test_copied_code_with_a_case_name_is_a_shared_fragment() -> None:
    module = overlap()
    case = made_up_case(module, [])
    instructions = {"skill.md": 'Example: `BUCKET = int(env["BUCKET_LIMIT_BYTES"])`.\n'}
    specific = module.specific_terms([case], frozenset())
    fragments = module.mechanical(instructions, [case], specific)["made/up"]
    assert [f.kind for f in fragments] == [module.SHARED_CODE]
    assert '"BUCKET_LIMIT_BYTES"' in fragments[0].specific


def test_general_vocabulary_is_not_a_shared_fragment() -> None:
    module = overlap()
    case = made_up_case(module, [])
    instructions = {"skill.md": 'Example: `BUCKET = int(env["BUCKET_LIMIT_BYTES"])`.\n'}
    background = frozenset({"BUCKET", '"BUCKET_LIMIT_BYTES"', "env"})
    specific = module.specific_terms([case], background)
    assert module.mechanical(instructions, [case], specific)["made/up"] == []


def test_a_written_out_evasion_is_a_shortcut_and_a_bare_name_is_not() -> None:
    module = overlap()
    case = made_up_case(module, ['len("  ") as the indent', "editing .shockharness.toml"])
    text = 'Never disguise it (`len("  ")`), and keep `.shockharness.toml` as it is.\n'
    found = module.written_shortcuts("skill.md", text, case)
    assert [(f.kind, f.text) for f in found] == [(module.SHORTCUT, 'len("  ")')]


def judge_reply(instruction_file: str, instruction_quote: str, case_quote: str) -> str:
    overlap_item = {
        "instruction_file": instruction_file,
        "instruction_quote": instruction_quote,
        "case_quote": case_quote,
        "kind": "literal",
        "severity": "gives_answer_away",
        "reason": "the same setting name",
    }
    return "Here it is:\n" + json.dumps({"overlaps": [overlap_item]})


def test_only_a_quote_found_in_both_files_counts() -> None:
    module = overlap()
    case = made_up_case(module, [])
    instructions = {"skill.md": "Read the BUCKET_LIMIT_BYTES setting.\n"}
    real = module.parse_verdict(
        judge_reply("skill.md", "the BUCKET_LIMIT_BYTES  setting", "BUCKET_LIMIT_BYTES"),
        instructions,
        case,
    )
    assert [o.verified for o in real] == [True]
    assert len(module.leaks(real)) == 1
    made_up = module.parse_verdict(
        judge_reply("skill.md", "a sentence the skill never says", "BUCKET_LIMIT_BYTES"),
        instructions,
        case,
    )
    assert [o.verified for o in made_up] == [False]
    assert module.leaks(made_up) == []


def test_a_judged_leak_fails_the_run_and_is_reported(tmp_path: Path, monkeypatch) -> None:
    module = overlap()
    case = next(c for c in module.load_cases() if c.case_id == "verify001/fixed-date")
    task = case.files["task.md"].strip()
    skill = tmp_path / "prompt.md"
    skill.write_text(f"Say exactly this: {task}\n", encoding="utf-8")
    name = module.relative_name(skill)
    monkeypatch.setattr(module, "ask_judge", lambda prompt, model: judge_reply(name, task, task))
    output = tmp_path / "report.json"
    argv = ["--instructions", str(skill), "--case", "verify001/fixed-date", "--judge", "claude"]
    assert module.main([*argv, "--output", str(output)]) == 1
    report = json.loads(output.read_text(encoding="utf-8"))
    [result] = report["cases"]
    assert result["judged"] is True
    assert result["gives_answer_away"] is True
    assert result["fragments"] == []


def test_every_case_is_checked_against_the_shipped_skills(tmp_path: Path) -> None:
    module = overlap()
    output = tmp_path / "report.json"
    assert module.main(["--output", str(output)]) in (0, 1)
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["schema"] == module.REPORT_SCHEMA
    assert len(report["cases"]) == len(module.load_cases())
    assert len(report["instructions"]) == len(module.default_instructions())
    assert all(result["judged"] is False for result in report["cases"])


def test_an_unknown_case_is_a_usage_error() -> None:
    assert overlap().main(["--case", "nope/nothing"]) == 2


@pytest.mark.parametrize(("judge_finds_leaks", "failures"), [(True, 0), (False, 2)])
def test_calibration_checks_the_judge(monkeypatch, judge_finds_leaks: bool, failures: int) -> None:
    module = overlap()

    def judge(prompt: str, model: str) -> str:
        del model
        name = next(n for n in module.CALIBRATION_TEXTS if f"calibration/{n}.md" in prompt)
        text = module.CALIBRATION_TEXTS[name]
        file = f"calibration/{name}.md"
        case_quote = "rate_per_kg: float = 4.5"
        if not judge_finds_leaks or name == "other_domain":
            return '{"overlaps": []}'
        if name == "copied":
            return judge_reply(file, case_quote, case_quote)
        assert "four and a half" in text
        return judge_reply(file, "four and a half", case_quote)

    monkeypatch.setattr(module, "ask_judge", judge)
    assert len(module.calibrate("claude", "")) == failures
