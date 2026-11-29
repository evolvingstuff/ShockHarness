"""Run ShockHarness over a project's fix commits: the code before each fix against the code
after it, so a rule is judged on bugs that existed rather than on today's code, where they
are already fixed.

    python evals/fixes/run_fixes.py scan CLONE COMMITS OUT.jsonl
    python evals/fixes/run_fixes.py confirm CLONE COMMIT [COMMIT ...]

CLONE is a throwaway clone (it is checked out at each revision); COMMITS is a file of commit
ids. ``scan`` analyzes, for each commit F, the code files F changed, at F^ and at F, and
writes one JSON line per commit: the findings F removed, each marked ``on_fix_lines`` when
its span meets a line F changed or deleted. It is fast (seconds per commit, the cache warm
across commits) but sees only those files, so a rule that reads the whole project can
differ: ASYNC001 trusts a project-wide reporting ``unhandledrejection`` listener that a
single file does not contain. ``confirm`` checks the whole tree at F^ (a minute or two per
commit) and prints the findings on the lines F changed: use it before counting a catch.
``shockharness`` must be on PATH. The project's own configuration at each revision applies.
"""

import argparse
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

CODE = re.compile(r"\.(py|js|mjs|ts)$")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+")
DELETED = "--- /dev/null"
OLD_PATH_PREFIX = "--- a/"
MESSAGE_CHARACTERS = 240
ERROR_CHARACTERS = 400
SHOWN_MESSAGE_CHARACTERS = 150
COMPLEXITY_PREFIX = "CPLX"


def git(clone, *args):
    return subprocess.run(
        ["git", "-C", str(clone), *args],
        check=True,
        capture_output=True,
        text=True,
        errors="replace",
    ).stdout


def changed_lines(clone, commit):
    """The lines of F^ that F changed or deleted, by path; a pure insertion marks the line it
    follows."""
    lines, path = {}, None
    for line in git(clone, "diff", "-U0", "--no-renames", f"{commit}^", commit, "--").splitlines():
        if line.startswith("--- "):
            path = None if line == DELETED else line[len(OLD_PATH_PREFIX) :]
            continue
        hunk = HUNK.match(line)
        if path is None or hunk is None:
            continue
        start = int(hunk.group(1))
        count = 1 if hunk.group(2) is None else int(hunk.group(2))
        lines.setdefault(path, set()).update(range(start, start + max(count, 1)))
    return lines


def on_lines(finding, lines):
    span = finding["span"]
    return bool(lines.get(finding["path"], set()) & set(range(span["line"], span["end_line"] + 1)))


def check(clone, targets):
    """Findings of ``shockharness check`` on targets, or an error record."""
    with tempfile.TemporaryDirectory() as scratch:
        report = Path(scratch) / "report.json"
        command = ["shockharness", "check", "--root", str(clone), "--format", "json"]
        done = subprocess.run(
            [*command, "--exit-zero", "--output", str(report), *targets],
            cwd=clone,
            capture_output=True,
            text=True,
        )
        if done.returncode != 0 or not report.is_file():
            return None, done.stderr[-ERROR_CHARACTERS:]
        return json.loads(report.read_text())["findings"], None


def analyze_at(clone, revision, paths):
    git(clone, "checkout", "-q", "--detach", "--force", revision)
    present = [path for path in paths if (clone / path).is_file()]
    if not present:
        return [], None
    return check(clone, present)


def key(finding):
    return (finding["rule_id"], finding["path"], finding["fingerprint"])


def removed_record(finding, lines):
    return {
        "rule_id": finding["rule_id"],
        "severity": finding["severity"],
        "path": finding["path"],
        "line": finding["span"]["line"],
        "on_fix_lines": on_lines(finding, lines),
        "suppressed": finding["suppression"] is not None,
        "message": finding["message"][:MESSAGE_CHARACTERS],
    }


def scan_commit(clone, commit):
    started = time.monotonic()
    names = git(clone, "diff", "--name-only", "--no-renames", f"{commit}^", commit).split("\n")
    paths = [name for name in names if CODE.search(name)]
    before, before_error = analyze_at(clone, f"{commit}^", paths)
    after, after_error = analyze_at(clone, commit, paths)
    errors = [error for error in (before_error, after_error) if error is not None]
    after_keys = {key(finding) for finding in after or []}
    lines = changed_lines(clone, commit)
    removed = [
        removed_record(finding, lines) for finding in before or [] if key(finding) not in after_keys
    ]
    return {
        "commit": commit,
        "subject": git(clone, "log", "-1", "--format=%s", commit).strip(),
        "paths": paths,
        "errors": errors,
        "before": len(before or []),
        "after": len(after_keys),
        "removed": removed,
        "seconds": round(time.monotonic() - started, 1),
    }


def scan(clone, commits, out_path):
    done = set()
    if out_path.is_file():
        done = {json.loads(line)["commit"] for line in out_path.read_text().splitlines() if line}
    with out_path.open("a") as out:
        for commit in commits:
            if commit in done:
                continue
            record = scan_commit(clone, commit)
            out.write(json.dumps(record) + "\n")
            out.flush()
            on_fix = sum(removed["on_fix_lines"] for removed in record["removed"])
            print(
                f"{commit}: {len(record['paths'])} file(s), {len(record['removed'])} removed,"
                f" {on_fix} on the fix lines, {record['seconds']} s",
                flush=True,
            )


def confirm(clone, commits):
    for commit in commits:
        lines = changed_lines(clone, commit)
        git(clone, "checkout", "-q", "--detach", "--force", f"{commit}^")
        started = time.monotonic()
        findings, error = check(clone, ["."])
        if findings is None:
            print(f"{commit}: check failed: {error}", flush=True)
            continue
        hits = [finding for finding in findings if on_lines(finding, lines)]
        print(
            f"{commit}: {len(findings)} finding(s) in the tree before the fix, {len(hits)} on"
            f" the fix lines, {round(time.monotonic() - started)} s",
            flush=True,
        )
        for finding in hits:
            if finding["rule_id"].startswith(COMPLEXITY_PREFIX):
                continue
            suppressed = " (suppressed)" if finding["suppression"] is not None else ""
            print(
                f"  {finding['rule_id']} {finding['path']}:{finding['span']['line']}{suppressed}"
                f" {finding['message'][:SHOWN_MESSAGE_CHARACTERS]}",
                flush=True,
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    scanning = commands.add_parser("scan", help="the changed files before and after each fix")
    scanning.add_argument("clone", type=Path)
    scanning.add_argument("commits", type=Path, help="a file of commit ids")
    scanning.add_argument("out", type=Path, help="JSON lines, appended; done commits skipped")
    confirming = commands.add_parser("confirm", help="the whole tree before each fix")
    confirming.add_argument("clone", type=Path)
    confirming.add_argument("commit", nargs="+")
    args = parser.parse_args()
    if args.command == "scan":
        scan(args.clone.resolve(), args.commits.read_text().split(), args.out)
    else:
        confirm(args.clone.resolve(), args.commit)


main()
