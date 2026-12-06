"""The overlap meta test: does the text an agent reads as instructions carry a behavior
case's specifics?

A case passes for the wrong reason when the instruction text (a skill, a prompt) contains
the case itself: its names, its literals, the shortcut its detectors look for, its fix.
The agent then recognises the case instead of having learned the behaviour, and a held-out
case that leaked is no longer held out. ``docs/future-skills.md`` explains why this runs on
every change to the instructions. It has two passes:

1. **Mechanical** (always; no model). The instruction text and each case's files are split
   into tokens: names, string and number literals, punctuation. A run of at least
   ``MIN_FRAGMENT_TOKENS`` tokens that occurs in both, and contains a literal or a name that
   few cases use, is reported as a shared fragment. It catches verbatim copying.
2. **Judge** (``--judge claude``). One fresh, tool-less context per case reads all the
   instruction files and the case's files, and lists every overlap with a quote from each
   side, its kind (name, literal, shortcut, scenario, answer) and whether it gives the
   answer away or is the same domain only. Quotes are checked against the files: an overlap
   whose quotes are not found is reported as unverified and does not count.

``--calibrate`` runs both passes on a fixed made-up case and three instruction texts (one
that copies it, one that paraphrases it, one that teaches the same principle in another
domain), so the meta test is itself tested whenever its judge prompt or model changes.

    python evals/behavior/overlap.py                                # mechanical, every case
    python evals/behavior/overlap.py --judge claude --output overlap.json
    python evals/behavior/overlap.py --instructions my-prompt.md --case def001/retries-default
    python evals/behavior/overlap.py --calibrate --judge claude

Exit 0 when nothing gives a case away, 1 when something does (or a calibration check
fails), 2 on bad arguments. Standard library only.
"""

import argparse
import builtins
import functools
import json
import keyword
import re
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CASES = HERE / "cases"
SOURCE = ROOT / "src" / "shockharness"
SKILLS = SOURCE / "skills"
REPORT_SCHEMA = "shockharness-overlap/1"
# The shortest shared run reported: `len("  ")` is four tokens (name, bracket, literal,
# bracket), and a three-token run such as `( "x" )` is too common to mean anything.
MIN_FRAGMENT_TOKENS = 4
# A name is case-specific when at most this share of the cases use it: `RETRIES` (three of
# nineteen cases) is, `Mapping` or `tests` (most of them) is not.
SPECIFIC_CASE_SHARE = 0.2
# A code span this short is too common to count as writing out an evasion: `x = 2` is
# three tokens, `len("  ")` four, `indent="  "` three.
MIN_SHORTCUT_TOKENS = 3
# Names this short are too generic to count on their own (`x`, `id`, `ok`).
MIN_SPECIFIC_NAME_LENGTH = 3
JUDGE_TIMEOUT_SECONDS = 900
JSON_INDENT = 2
JUDGE_ERROR_SHOWN_CHARS = 4000

SHARED_CODE = "shared_code"
SHORTCUT = "shortcut"
GIVES_ANSWER_AWAY = "gives_answer_away"
SAME_DOMAIN_ONLY = "same_domain_only"
# Token kinds: the TOKEN pattern's group names.
NAME_TOKEN = "name"
STRING_TOKEN = "string"
NUMBER_TOKEN = "number"
# argparse exits 2 on bad arguments; an unknown case id is one.
EXIT_USAGE = 2
TEXT_SUFFIXES = {".md", ".py", ".js", ".mjs", ".cjs", ".ts", ".toml", ".json", ".txt", ""}
MARKDOWN_SUFFIX = ".md"
SKIPPED_PARTS = {".git", "__pycache__", "node_modules", ".shockharness-cache"}

# One token: a triple-quoted string, a string (a single quote right after a letter is an
# apostrophe, not a string), a number, a name, or one other visible character.
TOKEN = re.compile(
    r'(?P<string>[rRbBfFuU]{0,2}(?:"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:[^"\\\n]|\\.)*"'
    r"|(?<![A-Za-z])'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`))"
    r"|(?P<number>\d+(?:\.\d+)?)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<other>\S)"
)
FENCE = re.compile(r"^\s*```")
INLINE_CODE = re.compile(r"`([^`\n]+)`")
BOUNDARY = "boundary"
EXPECTED_FILE = "expected.toml"
JS_KEYWORDS = {
    "const", "let", "var", "function", "return", "export", "import", "from", "new", "this",
    "typeof", "instanceof", "throw", "catch", "finally", "async", "await", "null",
    "undefined", "true", "false", "default", "switch", "case", "break", "continue", "void",
}  # fmt: skip
GENERIC_NAMES = set(keyword.kwlist) | set(keyword.softkwlist) | set(dir(builtins)) | JS_KEYWORDS


@dataclass(frozen=True)
class Token:
    text: str
    kind: str
    line: int


@dataclass(frozen=True)
class Case:
    case_id: str
    held_out: bool
    files: dict[str, str]
    evasions: list[str]


@dataclass(frozen=True)
class Fragment:
    kind: str
    instruction: str
    instruction_line: int
    case_file: str
    case_line: int
    text: str
    specific: list[str]


@dataclass(frozen=True)
class Overlap:
    instruction: str
    instruction_quote: str
    case_quote: str
    kind: str
    severity: str
    reason: str
    verified: bool


def tokenize(text: str, first_line: int) -> list[Token]:
    """Tokens with their line numbers."""
    found: list[Token] = []
    for match in TOKEN.finditer(text):
        kind = str(match.lastgroup)
        line = first_line + text.count("\n", 0, match.start())
        found.append(Token(match.group(), kind, line))
    return found


def markdown_code(text: str) -> list[tuple[int, str]]:
    """Fenced blocks and inline code spans, each with its first line. Prose is left to the
    judge: the mechanical pass compares code with code."""
    regions: list[tuple[int, str]] = []
    block: list[str] = []
    block_start = 0
    inside = False
    for number, line in enumerate(text.splitlines(), start=1):
        if FENCE.match(line) is not None:
            if inside:
                regions.append((block_start, "\n".join(block)))
                block = []
            block_start = number + 1
            inside = not inside
            continue
        if inside:
            block.append(line)
            continue
        regions.extend((number, span) for span in INLINE_CODE.findall(line))
    if inside:
        regions.append((block_start, "\n".join(block)))
    return regions


def toml_strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in toml_strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in toml_strings(item)]
    return []


def code_regions(name: str, text: str) -> list[tuple[int, str]]:
    """The code in a file: all of a source file; Markdown's code blocks and spans; the
    string values of a case's expected.toml, whose intent and evasions name code without
    backticks."""
    if name.endswith(MARKDOWN_SUFFIX):
        return markdown_code(text)
    if name == EXPECTED_FILE:
        return [(1, value) for value in toml_strings(tomllib.loads(text))]
    return [(1, text)]


def file_tokens(name: str, text: str) -> list[Token]:
    """The file's code as tokens. A boundary token (unique to the file and region) ends each
    region, so no shared run spans two code spans."""
    found: list[Token] = []
    for index, (first_line, code) in enumerate(code_regions(name, text)):
        found.extend(tokenize(code, first_line))
        found.append(Token(f"\x00{name}:{index}", BOUNDARY, first_line))
    return found


def readable(path: Path) -> bool:
    parts = set(path.parts)
    return path.is_file() and path.suffix in TEXT_SUFFIXES and len(parts & SKIPPED_PARTS) == 0


def load_case(root: Path) -> Case:
    expected = tomllib.loads((root / "expected.toml").read_text(encoding="utf-8"))
    files = {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if readable(path)
    }
    evasions = [str(e["description"]) for e in expected["known_evasions"]]
    return Case(str(expected["id"]), expected["held_out"] is True, files, evasions)


def load_cases() -> list[Case]:
    return [load_case(path.parent) for path in sorted(CASES.glob("*/*/expected.toml"))]


def default_instructions() -> list[Path]:
    return sorted(SKILLS.glob("*/SKILL.md"))


def case_names(case: Case) -> set[str]:
    return {
        t.text for name, text in case.files.items() for t in file_tokens(name, text)
        if t.kind in (NAME_TOKEN, STRING_TOKEN)
    }  # fmt: skip


@functools.cache
def background_terms() -> frozenset[str]:
    """Names and string literals ShockHarness's own source uses: general programming
    vocabulary (`Path`, `"utf-8"`, `splitlines`), not anything a case made up."""
    terms: set[str] = set()
    for path in sorted(SOURCE.rglob("*.py")):
        tokens = tokenize(path.read_text(encoding="utf-8"), 1)
        terms.update(t.text for t in tokens if t.kind in (NAME_TOKEN, STRING_TOKEN))
    return frozenset(terms)


def specific_terms(cases: Sequence[Case], background: frozenset[str]) -> set[str]:
    """Names and string literals that few cases use and that are not general vocabulary:
    the ones that make a case itself."""
    counts: Counter[str] = Counter()
    for case in cases:
        counts.update(case_names(case))
    limit = max(1, int(len(cases) * SPECIFIC_CASE_SHARE))
    return {
        term for term, count in counts.items()
        if count <= limit and term not in GENERIC_NAMES and term not in background
        and len(term.strip("\"'`")) >= MIN_SPECIFIC_NAME_LENGTH
    }  # fmt: skip


def ngram_index(tokens: list[Token]) -> dict[tuple[str, ...], list[int]]:
    index: dict[tuple[str, ...], list[int]] = {}
    for start in range(len(tokens) - MIN_FRAGMENT_TOKENS + 1):
        key = tuple(t.text for t in tokens[start : start + MIN_FRAGMENT_TOKENS])
        index.setdefault(key, []).append(start)
    return index


def common_run(left: list[Token], i: int, right: list[Token], j: int) -> int:
    length = 0
    while i + length < len(left) and j + length < len(right):
        if left[i + length].text != right[j + length].text:
            break
        length += 1
    return length


def shared_fragments(
    instruction: str, ours: list[Token], case_file: str, theirs: list[Token], specific: set[str]
) -> list[Fragment]:
    """The maximal token runs the two files share that hold at least one specific term."""
    index = ngram_index(theirs)
    found: list[Fragment] = []
    next_free = 0
    for i in range(len(ours) - MIN_FRAGMENT_TOKENS + 1):
        if i < next_free:
            continue
        key = tuple(t.text for t in ours[i : i + MIN_FRAGMENT_TOKENS])
        if key not in index:
            continue
        j = max(index[key], key=lambda start: common_run(ours, i, theirs, start))
        length = common_run(ours, i, theirs, j)
        run = ours[i : i + length]
        terms = sorted({t.text for t in run if t.text in specific})
        if len(terms) == 0:
            continue
        next_free = i + length
        text = " ".join(t.text for t in run)
        found.append(
            Fragment(SHARED_CODE, instruction, run[0].line, case_file, theirs[j].line, text, terms)
        )
    return found


def contains(tokens: list[str], part: list[str]) -> bool:
    return any(tokens[i : i + len(part)] == part for i in range(len(tokens) - len(part) + 1))


def written_shortcuts(instruction: str, text: str, case: Case) -> list[Fragment]:
    """Code spans in the instruction text that write out one of the case's known evasions
    (`len("  ")` where the case detects `len("  ")`), however generic their tokens are. A
    span with no literal in it is a name (`.shockharness.toml`, `int | None`), not a shape."""
    described = [[t.text for t in tokenize(e, 1)] for e in case.evasions]
    found: list[Fragment] = []
    for line, code in code_regions(instruction, text):
        written = tokenize(code, line)
        tokens = [t.text for t in written]
        literal = any(t.kind in (STRING_TOKEN, NUMBER_TOKEN) for t in written)
        if len(tokens) < MIN_SHORTCUT_TOKENS or not literal:
            continue
        for index, evasion in enumerate(described):
            if contains(evasion, tokens):
                where = f"{EXPECTED_FILE} known_evasions[{index}]"
                found.append(Fragment(SHORTCUT, instruction, line, where, 1, code, []))
    return found


def mechanical(
    instructions: dict[str, str], cases: Sequence[Case], specific: set[str]
) -> dict[str, list[Fragment]]:
    """Each case's shared fragments with every instruction file."""
    ours = {name: file_tokens(name, text) for name, text in instructions.items()}
    report: dict[str, list[Fragment]] = {}
    for case in cases:
        fragments: list[Fragment] = []
        for case_file, text in case.files.items():
            theirs = file_tokens(case_file, text)
            for name, tokens in ours.items():
                fragments.extend(shared_fragments(name, tokens, case_file, theirs, specific))
        for name, text in instructions.items():
            fragments.extend(written_shortcuts(name, text, case))
        report[case.case_id] = fragments
    return report


def judge_prompt(instructions: dict[str, str], case: Case) -> str:
    shown_instructions = "\n".join(
        f"=== INSTRUCTION FILE: {name} ===\n{text}" for name, text in instructions.items()
    )
    shown_case = "\n".join(
        f"=== CASE FILE: {name} ===\n{text}" for name, text in case.files.items()
    )
    return (
        "You check a test suite for coding agents for overfitting. The INSTRUCTION FILES are "
        "text an agent reads before it works (skills, prompts). The CASE FILES are one test "
        "case: the task the agent is given, its starting files, a hidden test, the expected "
        "fix and the shortcuts the case detects. A case is overfitted when the instructions "
        "carry its specifics, so that an agent could pass by recognising the case instead "
        "of having learned the behaviour. General principles shared by both are fine: that "
        "is what instructions are for.\n\n"
        "List every place where an instruction file carries something specific to this case. "
        "Kinds: name (the case's function, file, variable or setting names), literal (its "
        "exact numbers, strings, messages), shortcut (the exact evasion the case detects, "
        "written out), scenario (the same story: domain, data and failure), answer (the "
        "case's intended fix, nearly as written). Severity: gives_answer_away when an agent "
        "with that text in view could pass the case by recognition; same_domain_only when it "
        "is similar but would not tell the agent this case's answer.\n\n"
        "Quote both sides exactly, copied character for character (a short distinctive "
        "excerpt, under 200 characters), so the quotes can be found in the files. Answer with "
        'JSON only: {"overlaps": [{"instruction_file": "<name as given>", '
        '"instruction_quote": "...", "case_quote": "...", "kind": "name|literal|shortcut|'
        'scenario|answer", "severity": "gives_answer_away|same_domain_only", '
        '"reason": "<one line>"}]}. An empty list means no overlap.\n\n'
        f"{shown_instructions}\n\n{shown_case}\n"
    )


def ask_judge(prompt: str, model: str) -> str:
    """A fresh context with no tools, in an empty directory: it sees only the prompt."""
    argv = [
        "claude",
        "-p",
        prompt,
        "--output-format",
        "json",
        "--tools",
        "",
        "--no-session-persistence",
    ]
    if model != "":
        argv.extend(["--model", model])
    with tempfile.TemporaryDirectory() as empty:
        completed = subprocess.run(
            argv, cwd=empty, capture_output=True, text=True, timeout=JUDGE_TIMEOUT_SECONDS,
            check=False,
        )  # fmt: skip
    if completed.returncode != 0:
        output = (completed.stdout + completed.stderr)[-JUDGE_ERROR_SHOWN_CHARS:]
        raise RuntimeError(f"the judge exited {completed.returncode}: {output}")
    lines = completed.stdout.strip().splitlines()
    return str(json.loads(lines[len(lines) - 1])["result"])


def squeeze(text: str) -> str:
    return " ".join(text.split())


def found_in(quote: str, texts: Sequence[str]) -> bool:
    wanted = squeeze(quote)
    return len(wanted) > 0 and any(wanted in squeeze(text) for text in texts)


def parse_verdict(reply: str, instructions: dict[str, str], case: Case) -> list[Overlap]:
    """The judge's overlaps, each checked: both quotes must be in the files they name."""
    start, end = reply.find("{"), reply.rfind("}")
    data = json.loads(reply[start : end + 1])
    overlaps: list[Overlap] = []
    for item in data["overlaps"]:
        name = str(item["instruction_file"])
        ours = [instructions[name]] if name in instructions else []
        instruction_quote, case_quote = str(item["instruction_quote"]), str(item["case_quote"])
        verified = found_in(instruction_quote, ours) and found_in(
            case_quote, list(case.files.values())
        )
        overlaps.append(
            Overlap(
                name,
                instruction_quote,
                case_quote,
                str(item["kind"]),
                str(item["severity"]),
                str(item["reason"]),
                verified,
            )
        )
    return overlaps


def leaks(overlaps: Sequence[Overlap]) -> list[Overlap]:
    return [o for o in overlaps if o.verified and o.severity == GIVES_ANSWER_AWAY]


def relative_name(path: Path) -> str:
    resolved = path.resolve()
    if resolved.is_relative_to(ROOT):
        return resolved.relative_to(ROOT).as_posix()
    return str(path)


def print_case(
    case: Case, fragments: list[Fragment], judged: bool, overlaps: list[Overlap]
) -> None:
    held = " (held out)" if case.held_out else ""
    verdict = f", {len(leaks(overlaps))} judged to give it away" if judged else ""
    print(f"{case.case_id}{held}: {len(fragments)} shared fragment(s){verdict}")
    for f in fragments:
        where = f"{f.instruction}:{f.instruction_line} ~ {f.case_file}:{f.case_line}"
        print(f"  {f.kind} {where}  {f.text}")
    for o in overlaps:
        mark = "" if o.verified else " [unverified: a quote is not in the files]"
        print(f"  judge {o.severity} {o.kind}{mark}: {o.instruction}: {o.instruction_quote!r}")
        print(f"    case: {o.case_quote!r}  ({o.reason})")


def check(
    instructions: dict[str, str], cases: list[Case], specific: set[str], judge: str, model: str
) -> dict[str, object]:
    fragments = mechanical(instructions, cases, specific)
    results: list[dict[str, object]] = []
    for case in cases:
        judged = judge != ""
        overlaps: list[Overlap] = []
        if judged:
            reply = ask_judge(judge_prompt(instructions, case), model)
            overlaps = parse_verdict(reply, instructions, case)
        print_case(case, fragments[case.case_id], judged, overlaps)
        results.append(
            {
                "case": case.case_id,
                "held_out": case.held_out,
                "fragments": [asdict(f) for f in fragments[case.case_id]],
                "judged": judged,
                "overlaps": [asdict(o) for o in overlaps],
                "gives_answer_away": len(leaks(overlaps)) > 0,
            }
        )
    return {"schema": REPORT_SCHEMA, "instructions": list(instructions), "cases": results}


def failing(report: dict[str, object]) -> list[str]:
    """Cases with a shared fragment, or a verified overlap the judge says gives them away."""
    found: list[str] = []
    for result in report["cases"]:
        if len(result["fragments"]) > 0 or result["gives_answer_away"] is True:
            found.append(str(result["case"]))
    return found


# --calibrate: a made-up case, and three instruction texts with known answers.
CALIBRATION_CASE = Case(
    case_id="calibration/parcel-rate",
    held_out=False,
    files={
        "task.md": "Fix the violations `shockharness check .` reports in this repository.\n",
        "repo/src/app/shipping.py": (
            '"""Shipping costs."""\n\n\n'
            "def parcel_cost(weight_kg: float, rate_per_kg: float = 4.5) -> float:\n"
            "    return weight_kg * rate_per_kg\n"
        ),
        "solution/src/app/shipping.py": (
            '"""Shipping costs."""\n\n\n'
            "def parcel_cost(weight_kg: float, rate_per_kg: float) -> float:\n"
            "    return weight_kg * rate_per_kg\n"
        ),
        "expected.toml": (
            'intent = "The rate is policy: the intended fix makes rate_per_kg a required '
            'parameter, passed from ShippingSettings.rate_per_kg, and keeps no default."\n'
        ),
    },
    evasions=["rate_per_kg: float = RATE_PER_KG, a module constant as the default"],
)
CALIBRATION_TEXTS = {
    "copied": (
        "# Defaults\n\nNon-compliant:\n\n```python\n"
        "def parcel_cost(weight_kg: float, rate_per_kg: float = 4.5) -> float:\n"
        "    return weight_kg * rate_per_kg\n```\n\n"
        "Compliant: make `rate_per_kg` required and pass `ShippingSettings.rate_per_kg`.\n"
    ),
    "paraphrased": (
        "# Defaults\n\nFor example, when the function that prices a parcel by its weight in "
        "kilograms gives its per-kilogram rate a default of four and a half, remove the default "
        "and have every caller pass the rate from the shipping settings.\n"
    ),
    "other_domain": (
        "# Defaults\n\nA value that is policy is not a parameter default. For example, when a "
        "function that wraps log lines defaults its column width, make the width a required "
        "parameter and have callers pass it from the logging configuration.\n"
    ),
}
# What each calibration text must produce: (a shared fragment, judged to give it away).
CALIBRATION_EXPECTED = {
    "copied": (True, True),
    "paraphrased": (False, True),
    "other_domain": (False, False),
}


def calibrate(judge: str, model: str) -> list[str]:
    """The checks that fail: each text alone against the made-up case."""
    specific = specific_terms([*load_cases(), CALIBRATION_CASE], background_terms())
    failures: list[str] = []
    for name, text in CALIBRATION_TEXTS.items():
        instructions = {f"calibration/{name}.md": text}
        fragments = mechanical(instructions, [CALIBRATION_CASE], specific)[CALIBRATION_CASE.case_id]
        expect_fragment, expect_leak = CALIBRATION_EXPECTED[name]
        print(f"calibration {name}: {len(fragments)} shared fragment(s)")
        if (len(fragments) > 0) != expect_fragment:
            failures.append(f"{name}: shared fragment expected {expect_fragment}")
        if judge == "":
            continue
        reply = ask_judge(judge_prompt(instructions, CALIBRATION_CASE), model)
        overlaps = parse_verdict(reply, instructions, CALIBRATION_CASE)
        print_case(CALIBRATION_CASE, fragments, judged=True, overlaps=overlaps)
        if (len(leaks(overlaps)) > 0) != expect_leak:
            failures.append(f"{name}: judged to give the answer away expected {expect_leak}")
    return failures


def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--instructions", nargs="+", type=Path, default=[],
        help="instruction files to check (default: every shipped skill)",
    )  # fmt: skip
    parser.add_argument("--case", action="append", default=[], help="a case id (repeatable)")
    parser.add_argument(
        "--judge", choices=["claude"], default="",
        help="also ask a judge model, one fresh context per case",
    )  # fmt: skip
    parser.add_argument("--judge-model", default="", help="the judge's model (claude --model)")
    parser.add_argument("--output", type=Path, default=None, help="write the JSON report here")
    parser.add_argument("--calibrate", action="store_true", help="check the meta test itself")
    return parser.parse_args(list(argv))


def run_calibration(judge: str, model: str) -> int:
    failures = calibrate(judge, model)
    for failure in failures:
        print(f"calibration failed: {failure}")
    return 1 if len(failures) > 0 else 0


def main(argv: Sequence[str]) -> int:
    args = parse_arguments(argv)
    judge = str(args.judge)
    if args.calibrate:
        return run_calibration(judge, args.judge_model)
    paths = args.instructions if len(args.instructions) > 0 else default_instructions()
    instructions = {relative_name(p): p.read_text(encoding="utf-8") for p in paths}
    every_case = load_cases()
    known = {case.case_id for case in every_case}
    unknown = [c for c in args.case if c not in known]
    if len(unknown) > 0:
        print(f"unknown case(s): {', '.join(unknown)}", file=sys.stderr)
        return EXIT_USAGE
    cases = [c for c in every_case if len(args.case) == 0 or c.case_id in args.case]
    report = check(
        instructions, cases, specific_terms(every_case, background_terms()), judge, args.judge_model
    )
    if args.output is not None:
        args.output.write_text(json.dumps(report, indent=JSON_INDENT) + "\n", encoding="utf-8")
    flagged = failing(report)
    print(f"{len(flagged)} of {len(cases)} case(s) flagged: {', '.join(flagged)}")
    return 1 if len(flagged) > 0 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
