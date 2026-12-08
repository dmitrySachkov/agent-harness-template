#!/usr/bin/env bash
# Second review: a model of another vendor (OpenAI Codex CLI) reads the code and the tests of a finished task
# for defects the critic's rubric does not target. Advisory: it gives no verdict and blocks nothing.
# /gate calls it after ACCEPT. A failure of any kind (no codex, no login, usage limit, timeout) is a SKIP line
# in the result, never an error of the gate. SKIP is not a pass.
#
# Usage:
#   scripts/second-review.sh --start <task-dir>   start in the background, return at once
#   scripts/second-review.sh --wait  <task-dir>   wait up to 9 minutes: exit 0 = result is ready, 3 = still running
#   scripts/second-review.sh <task-dir>           run and wait (for a human in a terminal)
# Result: tasks/<task>/second-review.md. First line: "SECOND REVIEW ..." or "SKIP: <reason>".
#
# What the reviewer sees: a copy of the working tree in a temporary folder (tracked and untracked files, none
# above 1 MB), without AGENTS.md, CLAUDE.md, .claude, .codex and without tasks/, except this task's contract.md
# and diff.patch. It cannot write anywhere (read-only sandbox), and the copy is deleted afterwards.
# Rubric: scripts/second-review-rubric.md. Defaults: model gpt-6.2-sol, reasoning effort high.
# Optional lines in harness.yml (edit by hand):
#   second_review: off                  turn it off for this project
#   second_review_model: gpt-6.2-sol
#   second_review_effort: high
set -u
cd "$(dirname "$0")/.." || exit 2
ROOT="$(pwd)"
RUBRIC="$ROOT/scripts/second-review-rubric.md"
LIMIT_SECONDS="${SECOND_REVIEW_LIMIT:-1500}"

usage() { sed -n '7,11p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
setting() { # key default -> value from harness.yml, quotes and comments stripped
  local v; v="$(sed -n "s/^$1:[[:space:]]*//p" harness.yml 2>/dev/null | head -1 | sed 's/[[:space:]]*#.*$//; s/^"//; s/"$//')"
  echo "${v:-$2}"
}

MODE="run"
case "${1:-}" in
  --start) MODE="start"; shift ;;
  --wait) MODE="wait"; shift ;;
  -h|--help|"") usage ;;
esac
[ $# -ge 1 ] || usage
TASK="$(basename "$1")"
T="tasks/$TASK"
[ -d "$T" ] || { echo "no $T" >&2; exit 2; }
OUT="$T/second-review.md"
STATE="${TMPDIR:-/tmp}/second-review.$(printf '%s' "$ROOT/$TASK" | cksum | cut -d' ' -f1)"
mkdir -p "$STATE" || exit 2
MODEL="${SECOND_REVIEW_MODEL:-$(setting second_review_model gpt-6.2-sol)}"
EFFORT="${SECOND_REVIEW_EFFORT:-$(setting second_review_effort high)}"

skip() { echo "SKIP: $1" > "$OUT"; echo "second review: SKIP: $1"; exit 0; }

if [ "$MODE" = "start" ]; then
  rm -f "$OUT" "$T/second-review-check.md"
  nohup "$ROOT/scripts/second-review.sh" "$TASK" > "$STATE/run.out" 2>&1 < /dev/null &
  echo $! > "$STATE/pid"
  echo "second review: started (model $MODEL, effort $EFFORT). Now run: ./scripts/second-review.sh --wait $TASK"
  exit 0
fi

if [ "$MODE" = "wait" ]; then
  waited=0
  while [ "$waited" -lt 540 ]; do
    if [ -s "$OUT" ]; then echo "second review: ready, $OUT: $(head -1 "$OUT")"; exit 0; fi
    pid="$(cat "$STATE/pid" 2>/dev/null || true)"
    if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
      sleep 2
      [ -s "$OUT" ] || echo "SKIP: the review process ended without a result" > "$OUT"
      echo "second review: ready, $OUT: $(head -1 "$OUT")"; exit 0
    fi
    sleep 10; waited=$((waited + 10))
  done
  echo "second review: still running after $waited s. Run --wait again."
  exit 3
fi

# ---- run ----
rm -f "$OUT"
case "$(setting second_review on)" in off|false|no) skip "turned off in harness.yml" ;; esac
command -v codex >/dev/null 2>&1 || skip "codex is not installed or not on PATH"
command -v python3 >/dev/null 2>&1 || skip "python3 not found"
[ -f "$RUBRIC" ] || skip "no scripts/second-review-rubric.md"
[ -f "$T/contract.md" ] || skip "no $T/contract.md"
[ -s "$T/diff.patch" ] || skip "no $T/diff.patch (run it after the evidence package of /gate)"

WORK="$(mktemp -d)" || skip "mktemp failed"
trap 'rm -rf "$WORK"' EXIT
python3 - "$ROOT" "$WORK" "$TASK" <<'PY' || skip "could not copy the working tree"
import os, shutil, subprocess, sys
root, work, task = sys.argv[1:4]
names = subprocess.run(["git", "-C", root, "ls-files", "-z", "-co", "--exclude-standard"],
                       capture_output=True, check=True).stdout.decode("utf-8", "surrogateescape").split("\0")
drop_dirs = (".claude/", ".codex/", "tasks/")
drop_files = ("AGENTS.md", "CLAUDE.md")
for rel in names:
    if not rel or rel.startswith(drop_dirs) or rel in drop_files:
        continue
    src = os.path.join(root, rel)
    try:
        if os.path.islink(src) or not os.path.isfile(src) or os.path.getsize(src) > 1_000_000:
            continue
        dst = os.path.join(work, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
    except OSError:
        continue
tdir = os.path.join(work, "tasks", task)
os.makedirs(tdir, exist_ok=True)
for name in ("contract.md", "diff.patch"):
    shutil.copyfile(os.path.join(root, "tasks", task, name), os.path.join(tdir, name))
PY
(cd "$WORK" && git init -q . >/dev/null 2>&1)

PROMPT="$(cat "$RUBRIC")

## This run

The task directory is tasks/$TASK/. The current directory is a copy of the working tree of this task.
Change nothing, run nothing that writes. Keep the output format exactly."

(cd "$WORK" && exec codex exec -m "$MODEL" -c "model_reasoning_effort=\"$EFFORT\"" -o "$STATE/answer.md" "$PROMPT") \
  > "$STATE/codex.log" 2>&1 < /dev/null &
CPID=$!
( sleep "$LIMIT_SECONDS"; kill "$CPID" 2>/dev/null ) &
WPID=$!
wait "$CPID"; RC=$?
kill "$WPID" 2>/dev/null

if [ "$RC" -eq 0 ] && grep -q '^FINDINGS' "$STATE/answer.md" 2>/dev/null; then
  {
    echo "SECOND REVIEW model=$(sed -n 's/^model: //p' "$STATE/codex.log" | head -1) effort=$(sed -n 's/^reasoning effort: //p' "$STATE/codex.log" | head -1) at $(date -u +%Y-%m-%dT%H:%M:%SZ). Advisory: no verdict, nothing here is checked yet."
    echo
    cat "$STATE/answer.md"
  } > "$OUT"
  rm -f "$STATE/answer.md"
  echo "second review: ready, $OUT: $(grep -Ec '^[[:space:]]*-[[:space:]]*\[bug\]' "$OUT") bug, $(grep -Ec '^[[:space:]]*-[[:space:]]*\[' "$OUT") findings in all"
  exit 0
fi
REASON="$(grep -m1 '^ERROR' "$STATE/codex.log" 2>/dev/null | cut -c1-200)"
[ "$RC" -gt 128 ] && REASON="stopped after $LIMIT_SECONDS s (time limit)"
skip "${REASON:-codex exit $RC, log: $STATE/codex.log}"
