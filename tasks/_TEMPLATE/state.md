# State: __TITLE__

<!-- Durable state for this task. Write facts, decisions and blockers when they appear. Results are pointers to `checks.log` sections, never retyped values. Raw history is not memory; this file is. -->

## BASELINE
<!-- Filled by /task BEFORE any edit. Paste the raw output, do not summarize. The critic uses it to tell pre-existing changes from this task's changes. -->
- `git rev-parse --short HEAD`:
- `git status --porcelain` (raw):
```
```

## FACTS
<!-- Stable things discovered about the environment. -->
-

## DECISIONS
<!-- Choice and reason. "Reused X because Y." -->
-

## PROGRESS
<!-- One line per step: what was done and where its proof is (`checks.log:<line>` or a section name). Do not restate numbers, test counts or command output here: the log holds them, and the evidence pass list is the per-item record. -->
- completed:
- active:
- blocked:
- remaining:

## CONTRACT CHANGES
<!-- The contract is frozen after approval. If a proof the contract requires (a named test, a case, a check) cannot be
done as written, or you want to move it (for example from a unit test to a manual item), do NOT move it quietly:
write here the item, what the contract says, what you propose, and ask the human. Record his words and the date.
The human accepts each entry with `./scripts/approve.sh --change` in his own terminal. Words in the chat are not an
acceptance: `scripts/evidence.sh` reports every entry he has not accepted that way, and /gate does not go on with one.
Do not edit an accepted entry (the edit voids the acceptance): add a new entry.
Right under its first line every entry has two lines:
`Done already: yes | no` (yes = what the entry describes has already happened: a run, a request, an edit, a step);
`If refused:` what has to be redone or undone (or "nothing: the contract stands and no work is lost").
The human reads these two first: a "no" before the fact costs nothing, a "no" after it costs rework.
A proof that is moved, weakened or dropped without an entry with the human's words is UNMET for the critic.
"none" if nothing changed. -->
- none

## MANUAL ACCEPTANCE
<!-- Delete if the contract has no manual acceptance. Filled from the human's words, never guessed.
Before /gate every field below has a real value. A template placeholder such as <VERSION> counts as empty:
do not start the critic, ask the human first.
Order before the critic: write the field, then check it is in the file (`grep` the value), then start the critic in a
LATER step, never in the same response as the edit (the edit can fail and the critic reads the old file).
The last pass is on the final build: ANY code change after a pass means a full re-pass of every item on the new build,
unless the human says in words which items he accepts from the old build (show him the list of what changed first).
Say how the product was started (from the IDE with a debugger, or the way a user starts it): the two can behave differently. -->
- build given to the human (`work=` from the last `# check run` line of checks.log):
- device or environment, version, how it was started, date:
- result per item: (one line per item M1, M2, ... with the human's own words. A blanket phrase like "all passed" does not
  fill this field: ask him per item, then write it.)

## ATTEMPTS
<!-- One entry per repair attempt after a failed check or REJECT. Read this section before every new attempt: a dead end listed here is not tried again.
- attempt <N> (<check step, or critic round>)
  - EXPECTED: what the contract or the check wanted
  - SAW: what happened instead (test name, file:line, the blocker as the critic wrote it)
  - FENCE: the files this attempt may touch; nothing outside
  - DEAD ENDS: what was tried and did not work, one line each
The same SAW again (`budgets.max_unchanged_failures` in harness.yml) means stop and ask the human. -->
-

## LESSONS
<!-- Failures that should change future behavior. Candidates for /retro. -->
-
