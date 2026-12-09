#!/usr/bin/env bash
# gate-diff.sh <task> <N>: the evidence package of /gate, critic round N (step 4 of /gate).
# Writes tasks/<task>/diff.patch and the numbered copy tasks/<task>/diff.attempt-<N>.patch. Never overwrites a numbered copy.
# Content, in this order:
#   git diff HEAD                          the change to tracked files
#   --- untracked files ---                the names of new files (as before)
#   --- untracked file contents ---        the base commit, then every new file outside tasks/ as a diff from /dev/null,
#                                          so the reviewed tree can be rebuilt later: base commit + this file (git apply)
#   --- task files ---                     a hash of every file in the task folder, so a later round shows whether
#                                          only the task's records changed
# A binary new file, or one over GATE_DIFF_MAX bytes (default 524288), is listed with its hash instead of its content.
set -eu
[ $# -eq 2 ] || { echo "usage: $0 <task dir under tasks/> <round number>" >&2; exit 2; }
ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "not a git repository: list the changed files in diff.patch by hand" >&2; exit 2; }
cd "$ROOT"
T="${1%/}"
case "$T" in tasks/*) ;; *) T="tasks/$T" ;; esac
N="$2"
case "$N" in ''|*[!0-9]*) echo "round number must be a number: $N" >&2; exit 2 ;; esac
[ -d "$T" ] || { echo "no task folder $T" >&2; exit 2; }
OUT="$T/diff.attempt-$N.patch"
[ ! -e "$OUT" ] || { echo "$OUT already exists: a numbered copy is never overwritten (is the round number right?)" >&2; exit 1; }
MAX="${GATE_DIFF_MAX:-524288}"
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
{
  git diff HEAD
  echo "--- untracked files ---"
  git ls-files --others --exclude-standard
  echo "--- untracked file contents ---"
  echo "# base $(git rev-parse HEAD 2>/dev/null || echo none)"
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
  find "$T" -type f ! -name 'diff.patch' ! -name 'diff.attempt-*.patch' ! -name '.DS_Store' | LC_ALL=C sort | while IFS= read -r f; do
    echo "$(git hash-object -- "$f") $f"
  done
} > "$TMP"
cp "$TMP" "$T/diff.patch"
cp "$TMP" "$OUT"
echo "wrote $T/diff.patch and $OUT ($(wc -l < "$OUT" | tr -d ' ') lines)"
