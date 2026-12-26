"""Run a linked TLA+ model: once as written, then once per fault in its link file.

As written, the model must pass. Each fault must break the property it is listed under: a
fault's run checks that one property only, so failing for another reason is no pass. A
probe (an assumption held in a model constant) is tried the same way, with every change in it.

TLC and Java are the caller's: nothing is downloaded.

    python evals/formal-models/run_model.py MODEL_DIR --java JAVA --tlc tla2tools.jar
"""

import argparse
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LINKS = "*.links.toml"
NO_FAULT = "none"
EXIT_FAILED = 1
WORKERS = 4
HEAP = "-Xmx1g"
PASSED = "Model checking completed. No error has been found."
BROKEN = re.compile(r"(?:Invariant|Temporal property) (\w+) (?:is|was) violated")
STATES = re.compile(r"([\d,]+) states generated, ([\d,]+) distinct states found")
SECTION = re.compile(r"^(INVARIANTS|PROPERTIES)\n((?:[ \t]+\w+\n)+)", re.MULTILINE)


@dataclass(frozen=True)
class Run:
    name: str
    config: str
    broken: str | None  # the property the run must break; None when it must pass


def checked_properties(config: str) -> dict[str, str]:
    """Each property a configuration checks, with the section it is listed in."""
    return {name: section for section, names in SECTION.findall(config) for name in names.split()}


def with_only(config: str, name: str, section: str) -> str:
    """The configuration checking one property."""
    return SECTION.sub("", config) + f"{section}\n    {name}\n"


def with_constant(config: str, constant: str, value: str) -> str:
    changed, count = re.subn(rf"(?m)^(\s+{constant} = ).*$", rf"\g<1>{value}", config)
    if count != 1:
        raise ValueError(f"the configuration sets {constant} {count} times, not once")
    return changed


def constant(config: str, name: str) -> str:
    found = re.search(rf"(?m)^\s+{name} = (.*)$", config)
    if found is None:
        raise ValueError(f"the configuration does not set {name}")
    return found.group(1)


def planned(config: str, links: dict[str, Any]) -> list[Run]:
    sections = checked_properties(config)
    properties = links["properties"]
    if set(properties) != set(sections):
        raise ValueError(f"linked or checked, not both: {set(properties) ^ set(sections)}")
    runs = [Run(NO_FAULT, config, None)]
    for name, entry in properties.items():
        only = with_only(config, name, sections[name])
        runs += [
            Run(f"{fault} -> {name}", with_constant(only, "Fault", f'"{fault}"'), name)
            for fault in entry["faults"]
        ]
    for probed, entry in links["probes"].items():
        name = entry["breaks"]
        only = with_only(config, name, sections[name])
        broken = with_constant(only, probed, constant(config, "Changes"))
        runs.append(Run(f"assumption {probed} -> {name}", broken, name))
    return runs


def check(run: Run, model: Path, java: str, tlc: Path) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as made:
        folder = Path(made)
        (folder / model.name).write_text(model.read_text(encoding="utf-8"), encoding="utf-8")
        config = folder / "run.cfg"
        config.write_text(run.config, encoding="utf-8")
        command = [java, HEAP, "-XX:+UseParallelGC", "-cp", str(tlc), "tlc2.TLC"]
        command += ["-workers", "1", "-config", config.name, model.name]
        done = subprocess.run(command, cwd=folder, capture_output=True, text=True, check=False)
    output = done.stdout + done.stderr
    counted = STATES.findall(output)
    states = f"{counted[-1][1]} states" if counted else "no state count"
    summary = f"{run.name}: exit {done.returncode}, {states}"
    if run.broken is None:
        return PASSED in output, summary
    return BROKEN.findall(output) == [run.broken], summary


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_dir", type=Path)
    parser.add_argument("--java", required=True)
    parser.add_argument("--tlc", type=Path, required=True)
    options = parser.parse_args(argv)
    (link_file,) = options.model_dir.glob(LINKS)
    links = tomllib.loads(link_file.read_text(encoding="utf-8"))
    model = options.model_dir / f"{links['model']}.tla"
    config = model.with_suffix(".cfg").read_text(encoding="utf-8")
    runs = planned(config, links)
    tlc = options.tlc.resolve()
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda run: check(run, model, options.java, tlc), runs))
    for is_as_expected, summary in results:
        print(f"{'as expected' if is_as_expected else 'NOT AS EXPECTED'}  {summary}")
    return 0 if all(is_as_expected for is_as_expected, _ in results) else EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
