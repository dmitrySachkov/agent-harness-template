#!/usr/bin/env bash
# Land one task branch on develop: the last step of Gate 2 for a task done in the main checkout.
# (Tasks of the swarm are landed by scripts/swarm-worktree.sh finish, tasks of the night by a merge of their branch.)
# Run it yourself, in your own terminal, after you have read the receipt and committed the task on its branch.
#
# Usage:  scripts/land.sh [task-branch]      default: the branch you are on
# It merges the branch into develop (--no-ff), runs ./scripts/check.sh --full once on the result, and
#   - check passed: deletes the task branch and leaves you on develop;
#   - check failed: takes the merge back (develop returns to where it was), puts you back on the task branch
#     and shows the end of the log. Nothing of the task is lost.
# It never pushes. LAND_NO_CHECK=1 skips the check (for a test of the script itself).
set -u
cd "$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "land.sh: not inside a git repository" >&2; exit 2; }
die() { echo "land.sh: $*" >&2; exit 1; }
[ -z "${CLAUDECODE:-}" ] || die "landing is the human's action (Gate 2), not the agent's. Run it in your own terminal."
[ "$(git rev-parse --git-dir)" = ".git" ] || die "run this from the main checkout, not from a worktree (the swarm has its own finish)."
git show-ref --verify --quiet refs/heads/develop || die "this repository has no develop branch. Create it once:  git branch develop"
BRANCH="${1:-$(git branch --show-current)}"
case "$BRANCH" in
  develop|main|master|"") die "name a task branch (you are on '$(git branch --show-current)')." ;;
esac
git show-ref --verify --quiet "refs/heads/$BRANCH" || die "no branch $BRANCH"
[ -z "$(git status --porcelain)" ] || die "uncommitted changes. Commit the task on $BRANCH first (Gate 2), or put them aside."
[ "$(git rev-list --count "develop..$BRANCH")" != "0" ] || die "$BRANCH has no commits that develop lacks: nothing to land."
BEFORE="$(git rev-parse develop)"
git switch -q develop || die "could not switch to develop"
if ! OUT="$(git merge --no-ff --no-edit "$BRANCH" 2>&1)"; then
  CONFLICTS="$(git diff --name-only --diff-filter=U)"
  [ ! -f .git/MERGE_HEAD ] || git merge --abort
  git switch -q "$BRANCH"
  if [ -n "$CONFLICTS" ]; then
    echo "CONFLICT merging $BRANCH into develop:" >&2
    printf '%s\n' "$CONFLICTS" | sed 's/^/  conflict: /' >&2
    die "the merge was taken back. Bring develop into the task first (git merge develop), resolve there, run /gate again, then land."
  fi
  printf '%s\n' "$OUT" | tail -n 5 >&2
  die "git could not merge $BRANCH into develop (see above). Nothing was changed; you are on $BRANCH."
fi
echo "merged $BRANCH into develop"
if [ -z "${LAND_NO_CHECK:-}" ]; then
  LOG="tasks/.swarm-land.log"
  # the run belongs to the merge, not to the task named in tasks/.active
  if [ -f tasks/.active ]; then mv tasks/.active tasks/.active.land; trap 'mv tasks/.active.land tasks/.active' EXIT; fi
  echo "running ./scripts/check.sh --full on develop (log: $LOG)"
  if ! ./scripts/check.sh --full > "$LOG" 2>&1; then
    tail -n 15 "$LOG"
    git reset -q --hard "$BEFORE"
    git switch -q "$BRANCH"
    die "check.sh --full FAILED on the merged result. The merge was taken back: develop is where it was, you are on $BRANCH."
  fi
  sed -n '/=== check summary ===/,$p' "$LOG"
fi
git branch -q -d "$BRANCH"
echo "landed: $BRANCH is in develop and the branch is deleted. develop is not pushed."
