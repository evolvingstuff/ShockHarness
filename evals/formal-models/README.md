# Formal models: the pilot

Two TLA+ models of one MetaList behavior, written on 2026-12-25 before any rule was: a
change sent again after a lost answer applies once. One is here (`change-once/`), written by
the ShockHarness side from MetaList's code at e7a7534e. The other, `BatchRetry`, is
MetaList's own. The question was whether a model tells more than the tests, and what a tool
can check about it.

## Run it

Java and `tla2tools.jar` are yours to install; nothing is downloaded, and `shockharness check`
never runs a model.

```bash
python evals/formal-models/run_model.py evals/formal-models/change-once --java java --tlc tla2tools.jar
```

It runs the model as written, which must pass, and then once per fault in
`ChangeOnce.links.toml`. Each fault must break the property it is listed under, not merely
fail. With TLC 1.8.0: the model passes (2,946 states), all nine fault runs and the one
assumption probe break what they should, in about ten seconds.

## What it found

The model's faults were then put into MetaList's code, one per copy, and 319 related tests
run on each.

| Fault put into the code | Tests that failed |
| --- | --- |
| none | 0 |
| The change's ID is never recorded (`NoRecord`) | 5 |
| The ID stays recorded when the change fails (`RecordSurvivesFailure`) | 1 |
| IDs are kept in memory only (`IdsInMemory`) | 7 |
| The ID is recorded in a transaction of its own (`RecordInItsOwnTransaction`) | **0** |
| The ID is looked up before the change's turn (`LookupBeforeTurn`) | **0** |

So the model named two ways to apply a change twice that no test would have caught. A test
for each, written from the model's counterexample, passes on MetaList's code and fails on
the broken copy. The other three faults were not tried in code.

It also brought out an assumption nothing in the code states: the server records an ID only
when the change touched a row of the notes database. MetaList's own pilot followed another,
that an ID outlives every retry, and reproduced a real duplicate: a tab suspended for more
than seven days, retrying after the ID was pruned.

## What it did not show

* Whether a model would have found bugs before they shipped. MetaList reproduced two past
  bugs in its model and its tests, but they were chosen knowing the answer.
* That the model describes the code. A person wrote it by reading the code, and only a
  person can say it still holds. That is what LINK001-LINK003 are for: they do not judge the
  model, they say when its ties to the code are broken, untested or out of date.
