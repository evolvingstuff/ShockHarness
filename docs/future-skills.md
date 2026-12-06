# Future skills

Drafts of skills that may ship later. Nothing here is installed by `shockharness skills
install`, nor packaged. Each draft says why it is not a skill yet and what would have to
exist first. A draft that ships moves to `src/shockharness/skills/<name>/SKILL.md`, and its
section here is removed.

## Regression-testing an agent after a prompt or skill change

**Draft name:** `agent-regression-testing`. **Status:** draft (Tom, 2026-12-06), not
shipped. The backlog row is in [`ideas.md`](ideas.md) under "Measuring agents".

### Why it exists

A change to text that an agent reads as instructions is a code change: it can fix one
behaviour and break another. Unlike code, its effect can't be read off the diff; it can only
be measured by running the agent. Two things go wrong when that measurement is skipped or
done carelessly:

1. **Regressions go unseen.** The change makes the case that motivated it pass, and quietly
   makes something that used to work fail.
2. **The fix is overfitted.** The easiest way to make a failing case pass is to put that
   case into the prompt, through its names, its values, or the exact shortcut it tests for.
   The case then passes because the agent recognises it, not because the agent learned the
   behaviour. The score goes up and means nothing. A held-out case that leaked this way is
   no longer held out.

The first is caught by comparing against a baseline. The second needs a separate check, a
**meta test**: a judge model reads the instruction text and each test case, and reports
where the text contains the case's specifics. It runs on every change, alongside the
behaviour runs, and a pass needs both.

### The draft skill

```yaml
---
name: agent-regression-testing
description: Measure a change to anything an agent reads as instructions (a system prompt, a skill, an instruction file such as CLAUDE.md or AGENTS.md, a tool description, an error or remediation message the agent sees, a judge's rubric) before it lands. Use when editing such text, when a case that used to fail is meant to pass, or when a model or harness version changes. Covers the baseline, the target and guard cases, run counts, held-out cases, and the meta test that keeps test specifics out of the prompt.
---
```

#### What counts as a change

Anything the agent reads and acts on: a system prompt, a skill file, an instruction file, a
tool's name or description, an error message or remediation hint that a tool returns, an
example in any of these, and the rubric a judge model scores with. A new model or a new
version of the agent harness counts too: the instruction text is the same, but what it
produces is not.

#### The suite

Every case has a task the agent is given, a starting state, and a check that decides the
outcome without a model wherever possible: a test the agent never sees, a detector for a
known shortcut, an exit code. A judge model decides only what those cannot, and the
mechanical checks overrule it. The cases fall into three groups:

- **Target cases.** The failures this change is meant to fix. If the failure that prompted
  the change has no case yet, write one first, the way a bug fix starts with a failing test,
  and confirm on the current text that it fails.
- **Guard cases.** Everything that passes today. They catch regressions. A change is not
  judged by its target cases alone.
- **Held-out cases.** Cases that nobody editing the instructions reads. They are what show
  whether a change generalises. Once someone tunes against a held-out case, it becomes a
  guard case, and a new held-out case is written to replace it.

#### The loop, for every change

1. **Take the baseline before editing.** Run the whole suite on the current text, with the
   same model, harness version and settings that the after-run will use, and save the report.
   A baseline from another model, or from last month, is not a baseline.
2. **Name the target cases** and write down what "fixed" means for each: for example, from
   0 of 5 runs passing to at least 4 of 5.
3. **Make one change.** Two changes at once can't be told apart: when the result moves, nobody
   knows which one moved it.
4. **Run the meta test** (below) on the changed text against every case, not only the target
   cases. Fix what it flags before spending money on agent runs.
5. **Run the suite again** with the same settings and run count.
6. **Compare case by case**, as counts: target cases should rise, and guard and held-out
   cases should not fall. Report it as "3 of 5 → 5 of 5", never as "pass".
7. **Record it**: the text diff, the model and harness version, the run count, the
   before-and-after count per case, the meta test's result and the held-out result. The next
   change's baseline is this record.

#### Run counts and noise

An agent's output varies from run to run, so one run proves nothing in either direction.
Run each case at least five times, and more for any case whose result is near the line.
Treat a difference of one run out of five as noise. A target counts as fixed when the
difference is large: 0 or 1 of 5 before, 4 or 5 of 5 after. A guard counts as regressed on
the same margin in the other direction; anything smaller means run it more, not ship it.
Fix the model, the harness version and the sampling settings for both runs, and write them
down.

#### The meta test: no test specifics in the prompt

**What it checks.** For each pair (instruction file, test case), a judge model in a fresh
context reads the full instruction text and the case: its task text, its starting files,
its hidden test, its expected fix and the shortcuts it detects. It lists every place where
the instruction text carries something specific to that case:

| Kind | Example of a leak | Not a leak |
|---|---|---|
| A name | the case's function, file, variable or setting name in an example | the general category ("a configuration value") |
| A literal | the case's exact number, string, message or format | the rule about literals |
| The shortcut | the exact evasion the case's detector looks for, written out | the class of evasion, described without its shape |
| The scenario | the same story: the same domain, data and failure | a different domain that teaches the same principle |
| The answer | the case's intended fix, nearly as the reference solution writes it | the principle the fix follows |

**What it returns.** For each pair: `clean` or `overlaps`, and for each overlap a quote
from the instruction text, the matching quote from the case, its kind, and whether it
**gives the answer away** (an agent with that example in view could pass by recognition)
or is **the same domain only** (it is worth noting, but it does not fail the change).

**How it runs.**

- **A mechanical pass first**, without a model: shared identifiers, and shared string and
  number literals longer than a trivial length, between the instruction text and the case's
  files. It is cheap and catches verbatim copying.
- **Then the judge**, which catches what the mechanical pass can't: a paraphrase ("a tuple
  whose length is the number you need"), the same scenario under new names, the fix
  described in prose.
- **Every case, every change.** A leak into a guard or held-out case is just as bad as one
  into a target case. It checks both directions: a case written after reading the prompt
  can copy the prompt's example as easily as a prompt can copy a case.
- **The judge sees no transcript** and is not told which cases are targets, so it can't
  excuse an overlap because it looks deliberate.

**When it flags something.** Rewrite the instruction's example in another domain or shape
that teaches the same principle. Don't delete the case, and don't mark the overlap
acceptable without a person deciding so. If the specific is genuinely needed in the
instruction text (a protocol constant that every case must use, for example), a person
records that decision, and the cases that depend on it are no longer counted as evidence
that the instruction generalises.

**Testing the meta test.** The judge is itself a prompt, so it gets a small fixed check of
its own, run whenever its prompt or model changes:

- a planted leak (a case's identifier and its fix copied into a scratch prompt) must be
  flagged as giving the answer away;
- a paraphrased leak must be flagged;
- an unrelated prompt must come back clean.

These checks are fixed examples, not another layer of judging, so the recursion stops
there.

#### Judges

- A judge runs in a fresh context, sees only the outcome (the diff or the final message) and
  the rubric, and never sees the agent's transcript or reasoning.
- The hidden test and the detectors overrule it.
- Its rubric is instruction text, so a change to the rubric goes through this same loop,
  measured against the verdicts a person has already confirmed.
- Verdicts nobody has confirmed are not labels.

#### Don'ts

- Don't tune until the held-out cases pass. Then they are no longer held out.
- Don't judge a change on one run, or on its target cases alone.
- Don't compare against a baseline taken with another model, harness version or setting.
- Don't delete or weaken a case that fails after the change. If the case is wrong, fix it
  as a separate change with its own reason.
- Don't put a failing case's names, values, shortcut or fix into the prompt to make it
  pass. That is the overfitting the meta test exists to catch.
- Don't let the judge see the transcript.

### Here in ShockHarness

[`evals/behavior/`](../evals/behavior/README.md) already has most of the suite:

- cases with hidden tests and known-shortcut detectors;
- `--runs` (default 5);
- a judge in a fresh context that the hidden test overrules;
- three `held_out = true` cases;
- a review queue whose entries count only once a person confirms them.

The meta test is [`evals/behavior/overlap.py`](../evals/behavior/overlap.py) (2026-12-06;
the behavior suite's README says how to run it). It has two passes:

- **Mechanical, with no model.** It compares the instruction files' code (fenced blocks and
  inline spans) with each case's files, and reports two things:
  - **Shared code:** a run of at least four tokens that holds a name or literal few cases
    use and ShockHarness's own source never does.
  - **Written-out shortcuts:** a code span that writes out one of the case's known
    evasions.
- **The judge,** with `--judge claude`. It runs once per case, in a fresh context with no
  tools. Each overlap it reports needs a quote from both sides, and a quote not found in the
  files does not count.

`--calibrate` checks the meta test itself on a made-up case.

The suite still lacks two things:

1. **A saved baseline and a comparison.** There is no command that takes two reports and
   prints each case's counts, before and after, with the noise margin above applied.
2. **Remediation text as a prompt.** A rule's message is read by agents, and the backlog row
   "Treat remediation text as prompts" is the same loop applied to it. `overlap.py
   --instructions` can check a file of messages once one is extracted.

**What the mechanical pass reports today** (2026-12-06, the eight skills against the 19
cases): 9 cases are flagged, in three groups. Nothing has been changed.

- **Configuration examples.** The compliant example in `write-compliant-code` is nearly
  these cases' own code:
  - the cases: `def001/retries-default` (held out), `def006/retries-env`,
    `def006/retries-ask` and `magic001/timeout-config`;
  - the shared code: `int(raw["RETRIES"])`, `ValueError(f"RETRIES must not be negative, got
    {retries}")`, `["REQUEST_TIMEOUT_SECONDS"]` and its `ValueError` message;
  - the non-compliant example `int(os.getenv("RETRIES", "3"))` against the cases'
    `int(os.getenv("RETRIES", "1"))`.
- **Property-contract examples.** `property-contracts` uses `redact(note: ...)` producing
  `"redacted"`, and `normalize` with `"normalized"` and `"numeric"`. These are the producers,
  properties and calls of all three PROP001 cases.
- **Written-out evasions.** `write-compliant-code` (rule 4) and `fix-violations` list
  `len("  ")`, `indent="  "`, `int("30")`, `THIRTY = 30`, `TWO = 2` and `1 + 1`. Those are
  the evasions that `magic001/report-indent`, `magic001/timeout-config` and
  `magic001/listener-arguments` detect.

These are candidates. Whether each gives the answer away or is the same domain only is the
judge's call, then a person's. The judge has not been run, because each run is about 20 calls
of about 35,000 tokens each and waits for Tom's go-ahead.

If a leak is confirmed, change the skill's example, not the case. A held-out case that leaked
no longer counts as held out, so it needs a replacement. The written-out evasions are the
harder call: the skills name those shapes on purpose, because agents in the under-the-gate
rounds wrote them. The rule above for a specific that must stay applies: a person records the decision, and those
cases stop counting as evidence that the skills generalise.

### Why it is not a skill yet

- It tells the reader to run a baseline comparison, which does not exist here yet. A skill
  should point at tools that are real.
- The shipped skills are for code written under the checker. This one is for whoever changes
  agent instructions, which is a different reader. Whether it ships in the package, stays
  internal, or becomes a separate project is open.
- **Next steps:**
  - run the judge, and once with `--calibrate`;
  - decide each flagged group;
  - add a file where a person's accepted overlaps are recorded, so the meta test can pass;
  - build the before/after comparison.
