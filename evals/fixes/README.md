# Fix corpus: rules judged on bugs that existed

A rule proposal arrives after its bug is fixed, so scanning today's code for the shape finds
nothing, whether the rule is good or not. What tests a rule is the code **before** a fix
against the code **after** it: a useful rule fires on the first and is quiet on the second.
A project's history is full of such pairs, so the same pairs also show which bugs the gate
already reports and which kinds no rule sees.

`run_fixes.py` does the running (its docstring has the usage); `metalist-2026-11.json` is
the first corpus: every behaviour fix of one project in a month, each with its kind and what
the gate said before the fix.

## How a fix is judged

1. **Pick the fixes.** Commits that change code, read by hand: a behaviour fix says what
   went wrong ("no longer", "is kept", "is not fatal"); features, refactors, test-suite
   repairs, releases, docs and commits that only clear gate findings are left out (a
   gate-cleanup commit "catches" everything it cleans).
2. **Scan.** `run_fixes.py scan` analyzes the files each fix changed, before and after, and
   lists the findings the fix removed, marking those on the lines it changed. Most of these
   are on lines that were simply rewritten, so a removed finding is a candidate, not a catch.
3. **Read.** For each candidate: did the finding point at the bug the commit describes?
4. **Confirm.** `run_fixes.py confirm` checks the whole tree before the fix, as the gate
   does. Only a finding there counts: a file analyzed alone can be reported differently.

## MetaList, 2026-10-28 to 2026-11-27

332 commits changed code; 70 are behaviour fixes. The scan took 40 minutes for all 332
(about 7 s a commit); a whole-tree check about 2 minutes a commit.

**What the gate said before the fix.** Of the 70, one had a finding at the bug:

- **c07a50a5** (a search context's folder lost on every server restart). DEF002 flagged the
  lookup that turned a missing entry into "no folder", which is exactly where the folder
  lost in a restart vanished. The finding was suppressed: "set_filter keeps no entry for a
  tab with no folder filter: its absence is NO_FOLDER". True when written; then absence
  gained a second meaning (lost in a restart), and the suppression hid it.
- **c36dcf39** (an older answer overwriting a newer tab change) looked like a second catch
  in the scan: ASYNC001 on the debounced save that raced (`void persistTabStateSnapshot()`).
  The whole tree does not report it, by design: ASYNC001 trusts a project-wide reporting
  `unhandledrejection` listener, which MetaList has and the file alone does not. And the bug
  was the ordering, not a lost rejection.

The rest had no finding at the bug. This is not a fault of the gate, which runs on every
MetaList commit: the bugs that remain are the ones the rules did not see.

**What kinds of bug they were** (by reading each commit):

| Kind | Fixes | Examples |
|---|---|---|
| A value read or captured earlier is applied after newer state replaced it | 14 | a late answer overwriting a newer tab change; a re-read of the search contexts putting back a change made meanwhile; typing lost to a tidy-up that read the box at the click; a caret offset past the end of a redrawn node |
| Input and UI mode: what a click, key or drop does while editing, disconnected or in a floating window | 12 | a bullet row opening while disconnected; typing in a floating window scrolling the page behind |
| What imported or typed data means | 10 | a drop taking the search's tags; a dropped file dated by its upload |
| A change compared too coarsely: a view's own change treated as news | 7 | a view redrawing its whole list after its own edit lock; a chat history reset by any new note |
| A limit of a dependency or the platform | 6 | zxcvbn refusing over 72 characters; Windows' 15 ms clock timing a batch at zero; SDK errors raised mid-stream not wrapped |
| Session, restart and process lifecycle | 5 | state in memory lost on restart; a failed detached install blocking every later update |
| A state store set to the value it holds, which it refuses: a fatal error | 4 | the same error stored twice; two scroll events in one clock tick |
| A resource written before a refusal, shared, left behind or unencrypted | 4 | an older version setting up tables in a newer vault; a pasted note sharing its diagram with the original |
| Performance; one rule written twice and disagreeing; a silent drop; other | 2, 2, 1, 3 | |

## What this says

- **The largest kind is the stale value (14 of 70).** The `async-lifecycle` skill says it in
  words ("writes that run later check what they depend on"); no rule reports it. With 14
  before/after pairs it is the best-placed rule to prototype: a write of shared state after
  an `await` (or in a callback) from a value read before it, with no comparison of what it
  depends on in between. The pairs say at once whether such a rule finds them and goes quiet
  after the fix.
- **A suppression can go stale.** The one catch was suppressed with a reason that stopped
  being true. A fix that touches a suppressed line is evidence about the suppression; across
  the corpus that can be counted per rule.
- **Four fatal errors share one shape** (a strict state store set to the value it holds).
  That is one project's own API: the choice of comparing in every caller or letting the store
  accept an unchanged value is the project's, not a rule's.
- **Most kinds are about meaning** (UI modes, data semantics, what counts as a change), which
  static rules do not see; tests that write each mode's expected behaviour down are their
  remedy.

## Caveats

The kinds and the fix selection are one reading of commit messages and diffs. The scan sees
only the changed files, which is why every catch is confirmed on the whole tree. One project
and one month: other projects' histories are the next corpora.
