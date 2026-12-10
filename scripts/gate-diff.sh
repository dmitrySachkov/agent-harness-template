#!/usr/bin/env bash
# gate-diff.sh <task> [<N>]: the evidence package of /gate, critic round N (step 4 of /gate).
# N is found by the script: the number of verdict.attempt-*.md files in the task folder, plus 1. A given N must match.
# Writes tasks/<task>/diff.patch and the numbered copy tasks/<task>/diff.attempt-<N>.patch. Never overwrites a numbered copy.
# Content, in this order:
#   git diff HEAD                          the change to tracked files
#   --- untracked files ---                the names of new files (as before)
#   --- untracked file contents ---        the base commit and the tree of this round, then every new file outside tasks/
#                                          as a diff from /dev/null, so the reviewed tree can be rebuilt later:
#                                          base commit + this file (git apply --exclude='tasks/*')
#   --- task files ---                     a hash of every file in the task folder
# From round 2 on it also writes tasks/<task>/diff.round-<N>.patch: what changed outside tasks/ since round N-1.
# Stop rule: when the task already has budgets.max_repair_attempts REJECT verdicts (harness.yml, default 3) since the
# last accepted contract change (APPROVED-CHANGES), it writes nothing and exits 3: the human decides how to go on.
# A binary new file, or one over GATE_DIFF_MAX bytes (default 524288), is listed with its hash instead of its content.
set -eu
[ $# -ge 1 ] && [ $# -le 2 ] || { echo "usage: $0 <task dir under tasks/> [<round number>]" >&2; exit 2; }
ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "not a git repository: list the changed files in diff.patch by hand" >&2; exit 2; }
cd "$ROOT"
T="${1%/}"
case "$T" in tasks/*) ;; *) T="tasks/$T" ;; esac
[ -d "$T" ] || { echo "no task folder $T" >&2; exit 2; }

# --- round number and the stop rule -------------------------------------------------------------------------
done_rounds=0; rejects=0
since=""; [ -f "$T/APPROVED-CHANGES" ] && since="$T/APPROVED-CHANGES"
for v in "$T"/verdict.attempt-*.md; do
  [ -f "$v" ] || continue
  done_rounds=$((done_rounds + 1))
  if head -n 5 "$v" | grep -q '^VERDICT: *REJECT'; then
    if [ -z "$since" ] || [ "$v" -nt "$since" ]; then rejects=$((rejects + 1)); fi
  fi
done
N=$((done_rounds + 1))
if [ $# -eq 2 ]; then
  case "$2" in ''|*[!0-9]*) echo "round number must be a number: $2" >&2; exit 2 ;; esac
  [ "$2" -eq "$N" ] || { echo "this is round $N ($done_rounds verdict.attempt file(s) in $T), not round $2" >&2; exit 2; }
fi
MAXR=$(awk '/^budgets:/{f=1;next} /^[^ \t#]/{f=0} f && $1=="max_repair_attempts:"{print $2; exit}' harness.yml 2>/dev/null || true)
case "$MAXR" in ''|*[!0-9]*) MAXR=3 ;; esac
if [ "$rejects" -ge "$MAXR" ]; then
  echo "STOP: $T has $rejects REJECT verdict(s)$([ -n "$since" ] && echo " since the last accepted contract change") and budgets.max_repair_attempts is $MAXR."
  echo "Do not start the critic again. Write the open findings under PROGRESS/blocked in $T/state.md and ask the human:"
  echo "rework the contract (an accepted change through ./scripts/approve.sh --change starts the count again), or raise the budget."
  exit 3
fi

OUT="$T/diff.attempt-$N.patch"
[ ! -e "$OUT" ] || { echo "$OUT already exists: a numbered copy is never overwritten" >&2; exit 1; }
MAX="${GATE_DIFF_MAX:-524288}"
TMP="$(mktemp)"; IDX="$(mktemp)"
trap 'rm -f "$TMP" "$IDX"' EXIT

# The tree of this round (tracked and new files outside tasks/), kept as a git object so the next round can diff it.
TREE=none
if git rev-parse -q --verify HEAD >/dev/null; then
  rm -f "$IDX"
  if GIT_INDEX_FILE="$IDX" git read-tree HEAD 2>/dev/null \
     && GIT_INDEX_FILE="$IDX" git add -A -- . ':!tasks' 2>/dev/null; then
    TREE=$(GIT_INDEX_FILE="$IDX" git write-tree 2>/dev/null || echo none)
  fi
fi

{
  git diff HEAD
  echo "--- untracked files ---"
  git ls-files --others --exclude-standard
  echo "--- untracked file contents ---"
  echo "# base $(git rev-parse HEAD 2>/dev/null || echo none)"
  echo "# tree $TREE round $N"
  git ls-files -z --others --exclude-standard | while IFS= read -r -d '' f; do
    case "$f" in tasks/*) continue ;; esac
    [ -f "$f" ] || continue
    size=$(wc -c < "$f" | tr -d ' ')
    if [ "$size" -gt "$MAX" ]; then
      echo "# not included (size $size bytes) $(git hash-object -- "$f") $f"
    elif [ "$size" -gt 0 ] && ! grep -Iq . "$f"; then
      echo "# not included (binary) $(git hash-object -- "$f") $f"
    else
      git diff --no-index -- /dev/null "$f" || true
    fi
  done
  echo "--- task files ---"
  find "$T" -type f ! -name 'diff.patch' ! -name 'diff.attempt-*.patch' ! -name 'diff.round-*.patch' ! -name '.DS_Store' | LC_ALL=C sort | while IFS= read -r f; do
    echo "$(git hash-object -- "$f") $f"
  done
} > "$TMP"
cp "$TMP" "$T/diff.patch"
cp "$TMP" "$OUT"
echo "round $N: wrote $T/diff.patch and $OUT ($(wc -l < "$OUT" | tr -d ' ') lines); REJECTs so far: $rejects of $MAXR"

if [ "$N" -gt 1 ]; then
  P=$((N - 1)); PREV="$T/diff.attempt-$P.patch"; RD="$T/diff.round-$N.patch"
  prev_tree=$(sed -n 's/^# tree \([0-9a-f]\{40,64\}\) round .*/\1/p' "$PREV" 2>/dev/null | head -n 1)
  if [ -n "$prev_tree" ] && [ "$TREE" != none ] && git cat-file -e "$prev_tree" 2>/dev/null; then
    { echo "# what changed outside tasks/ between round $P and round $N"; git diff "$prev_tree" "$TREE"; } > "$RD"
    st=$(git diff --stat "$prev_tree" "$TREE" | tail -n 1 | sed 's/^ *//'); echo "wrote $RD (${st:-no change outside tasks/ since round $P})"
  else
    echo "# round $P has no tree to compare with: the critic reviews the whole change in diff.patch" > "$RD"
    echo "wrote $RD (no tree from round $P: whole change only)"
  fi
fi
