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
  words ("writes that run later check what they depend on"); no rule reports it. A rule for
  it was prototyped against the 14 pairs and declined: see below.
- **A suppression can go stale.** The one catch was suppressed with a reason that stopped
  being true. A fix that touches a suppressed line is evidence about the suppression; across
  the corpus that can be counted per rule.
- **Four fatal errors share one shape** (a strict state store set to the value it holds).
  That is one project's own API: the choice of comparing in every caller or letting the store
  accept an unchanged value is the project's, not a rule's.
- **Most kinds are about meaning** (UI modes, data semantics, what counts as a change), which
  static rules do not see; tests that write each mode's expected behaviour down are their
  remedy.

## A rule tried on the pairs: the stale value (2026-11-29)

`stale_value.py` is the prototype: in an async function, a local set from shared state (a
member of `this` or of a module-level name, or a getter call on one) before an `await`, and
used after the wait as an argument, an assigned or returned value, with that state not read
again in between. A comparison or a condition is a check, not a use. `pairs` runs it on the
14 stale-value fixes; `files` on a tree.

**Before and after the 14 fixes:**

- **One catch: ff2d9e0b.** `requestTabId = ModeContext.activeTabId` was read before
  `await waitForViewRequestIdle()` and used for the request after it: the refresh asked for
  the old tab. The fix moved the read after the wait, and the finding goes away.
- **One near miss: 13a29b45** (a request about a tab another view had just deleted). The
  prototype fires in the six functions the fix changed, but the tab id was already stale
  before the wait: this view had not yet heard of the delete. The fix makes the server answer
  "no change" and the page check the answer, so all six still fire after the fix.
- **The other twelve have no finding on their fix lines.** Three more have this shape in
  principle, and a local rule cannot see it in any of them:
  - 0048f500 compares band edges measured before the wait with edges re-read after it,
    while the change that went stale was elsewhere (the notes);
  - 3cb92228's saved content comes from a helper, not a member read;
  - 5a89148c's capture is passed into the awaited call and goes stale inside it.
- **The rest are not about a value read before a wait:**
  - answers taken out of order (c36dcf39, 432348c7, a72ce98f);
  - the server's protocol between views (98247ced, 1e3e1589);
  - page state lost in a redraw (cab42af5, 8cf2aaf8);
  - a command dropped while another ran (95acd5ec);
  - work that went on after its dialog closed (f90af76a).

**On today's tree** (MetaList at 8ed272d2, 370 JavaScript files): 21 findings, none a bug
on reading.

| Value kept across the wait | Findings | Why it is kept |
|---|---|---|
| The note being edited | 10 | Its id is read, the note is saved, and the command goes on with that note: its subject, deliberately kept (in one, the wait is on a branch that returns, which the prototype does not follow) |
| The tab shown | 7 | The id is read, an edit is saved and left, and the sort order, filter or folder is asked for that tab, or a tab made from it records it as its origin: the tab the user chose it on |
| Whether a note was being edited | 2 | Recorded as `wasEditing`, for what comes after |
| Other | 2 | The visible neighbour an indent was asked under; a modal's state, where the wait is on a branch that returns |

**Why it is declined.** The value a command is about (the note it was asked on) and the
state the command applies to (the tab shown now) look the same in code. Telling them apart
is the author's intent, not a shape. At about 21 deliberate keeps per catch, the rule would
teach agents to suppress it. Ways to narrow it fail on the pairs:

- requiring a write to shared state loses ff2d9e0b, where the stale id went into a request;
- recognizing more guards does not quiet 13a29b45 after its fix.

What the corpus does support is the skill's wording: for each value read before a wait,
decide whether it names what the command was asked about (keep it) or the state it is
applied to (read it after the wait). The `async-lifecycle` skill now says so.

## Caveats

The kinds and the fix selection are one reading of commit messages and diffs. The scan sees
only the changed files, which is why every catch is confirmed on the whole tree. One project
and one month: other projects' histories are the next corpora.

## Does a fix's test fail on the code before it? (2026-12-24)

The idea: a fix should come with a test that fails on the old code, and a tool can check
that by running it there. Tried on the 70 MetaList fixes. For each one, the Python and Node
test files the fix changed were run on the fix, then on the commit before it with the fix's
whole `tests/` folder put in place. A test counts when it passes on the fix and fails before.

**Which fixes could be tried.** 60 of 70. Nine changed browser suites only, which were not
run, and one (734959da) changed no test.

| What the failing tests showed, read by hand | Fixes |
|---|---|
| The bug: a wrong result, or the error the fix removes | 31 |
| Only that the test uses something the fix added (an import, a function, a parameter) | 17 |
| Something else: a changed request or record, a feature in the same commit, a search of the source text | 12 |
| Nothing: every test passed on the old code | 0 |

- **It found no bad fix.** Every fix that could be tried had a test that fails before it, so
  on this project the check would have reported nothing that needed doing.
- **"It fails on the old code" is weaker than it sounds.** In 29 of the 60 no failing test
  shows the bug. In 17 of those the test cannot reach it: it stops at a name that does not
  exist yet. Demanding a clear demonstration would have questioned 29 fixes, and nothing here
  says any of their tests is bad.
- **New tests that already pass are usual.** 82 of the 378 new tests passed on the old code
  too. Many pin what must not change, so this is not a finding by itself.
- **It is cheap and steady here.** Both runs together took a median of 7 seconds a fix (90%
  under 24, the longest 55), three at a time. The 31 clear cases were run twice, with the
  same result for every test.

**Limits.** One project, whose agents already write the test with the fix; projects where
they do not are where the check could earn its place. The three-way reading is one reader's
judgment. The dependencies were today's, not each commit's; six tests of f368a217 fail on
the fix too, and were left out.

**The 31:** 007a2c85, 044fee0f, 13a29b45, 1e3e1589, 1ee96bc4, 20ea37d0, 39cf5396, 3cb92228,
432348c7, 4461406e, 4affe90d, 55e75e25, 561a5790, 5a89148c, 74f66111, 880e4313, 9993e5cb,
9fec2d5b, a39567cc, b0c5ce9b, b20935ec, b8dc72f4, ba01fd67, c36dcf39, c44b75fc, d0661548,
e79fdd8a, eadfd243, ede74d55, f3ab6055, f90af76a. **The 17:** 04fd003b, 075a48a9, 0bbd84ce,
1b646297, 2d036379, 607c2e21, 61e14686, 637a36a8, 74798ec2, 9f9952b6, acd11f6e, b2247c04,
cab42af5, ccbe451b, d71a8c07, f368a217, fd5f1acc. **The 12:** 0a0fc567, 537055cd, 7593e0f3,
77ae370a, 8993b7ea, 915a4df0, 98247ced, 9b6790bb, b54f436f, c003954b, c07a50a5, ff2d9e0b.
