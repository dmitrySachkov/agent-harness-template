#!/usr/bin/env bash
# Release: move main up to develop. The one command that touches main, and only you run it, in your own terminal.
#
# Usage:  scripts/release.sh            show what develop has that main lacks, check it, ask, then move main
#         scripts/release.sh --dry      show and check only; nothing is moved
# What it does:
#   1. refuses unless: you are in the main checkout, on develop, the tree is clean, and main can be fast-forwarded;
#   2. prints the release: every task closed since main (its receipt.md is new), who merged it (you, or a script with
#      auto_merge), and what is still open in it: confirmed or unclear findings of the second review, NOT VERIFIED,
#      APPROVAL NEEDED, manual cases without a yes;
#   3. runs ./scripts/check.sh --full on develop (RELEASE_NO_CHECK=1 skips it, for a test of this script);
#   4. asks you to type the word  release ; anything else stops with nothing changed;
#   5. moves main to develop without a merge commit and without leaving develop, and puts an annotated tag
#      release-YYYY-MM-DD (release-YYYY-MM-DD.2 for a second one that day) with the list of tasks.
# It never pushes: the two push commands are printed at the end.
set -u
cd "$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "release.sh: not inside a git repository" >&2; exit 2; }
die() { echo "release.sh: $*" >&2; exit 1; }
DRY=""; [ "${1:-}" = "--dry" ] && DRY=1
[ -z "${CLAUDECODE:-}" ] || die "a release is the human's action, not the agent's. Run it in your own terminal."
[ -n "$DRY" ] || [ -t 0 ] || die "run it in a terminal: it asks you a question."
[ "$(git rev-parse --git-dir)" = ".git" ] || die "run this from the main checkout, not from a task checkout."
git show-ref --verify --quiet refs/heads/develop || die "this repository has no develop branch."
MAIN=main; git show-ref --verify --quiet refs/heads/main || MAIN=master
git show-ref --verify --quiet "refs/heads/$MAIN" || die "no main (or master) branch."
[ "$(git branch --show-current)" = "develop" ] || die "you are on '$(git branch --show-current)'. Switch first:  git switch develop"
[ -z "$(git status --porcelain)" ] || die "uncommitted changes on develop. Commit or put them aside first."
git merge-base --is-ancestor "$MAIN" develop || die "$MAIN has commits that develop lacks, so it cannot be moved forward. Bring them into develop first:  git merge $MAIN"
N="$(git rev-list --count "$MAIN..develop")"
[ "$N" != "0" ] || { echo "Nothing to release: $MAIN is already at develop ($(git rev-parse --short develop))."; exit 0; }
OPEN="$(git worktree list --porcelain | grep -c '^worktree ')"
SUMMARY="$(MAIN="$MAIN" python3 - <<'PY'
import os, re, subprocess
main = os.environ["MAIN"]
def git(*a):
    p = subprocess.run(("git",) + a, capture_output=True)
    return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else ""
def read(path):
    try: return open(path, encoding="utf-8", errors="replace").read()
    except OSError: return ""
def section(text, name):
    m = re.search(r"^## %s\s*\n(.*?)(?=^## |\Z)" % re.escape(name), text, re.S | re.M)
    body = re.sub(r"<!--.*?-->", "", m.group(1), flags=re.S) if m else ""
    return [l.strip() for l in body.splitlines() if re.match(r"\s*[-*]\s+\S", l) and not re.match(r"\s*[-*]\s+(none|нет|n/a|—|-)\W*$", l, re.I)]
tasks = sorted(set(p.split("/")[1] for p in git("diff", "--diff-filter=A", "--name-only", main, "develop", "--", "tasks/*/receipt.md").splitlines() if p.count("/") == 2))
by_script, flagged = 0, 0
print("Tasks closed since %s: %d" % (main, len(tasks)))
for t in tasks:
    T = "tasks/" + t
    title = (re.search(r"^# Contract:\s*(.*)$", read(T + "/contract.md"), re.M) or [None, ""])[1].strip()
    c = git("log", "--diff-filter=A", "--format=%h%x09%b", "-1", "develop", "--", T + "/receipt.md").strip()
    auto = "Committed by swarm-worktree.sh finish" in c
    by_script += auto
    rc = read(T + "/receipt.md")
    notes = []
    chk = re.search(r"^SUMMARY: confirmed (\d+), refuted (\d+), unclear (\d+)", read(T + "/second-review-check.md"), re.M)
    sr = read(T + "/second-review.md").strip().splitlines()
    if chk and (int(chk.group(1)) or int(chk.group(3))): notes.append("second review: %s CONFIRMED, %s UNCLEAR" % (chk.group(1), chk.group(3)))
    elif not sr: notes.append("second review: not run")
    elif not sr[0].startswith("SECOND REVIEW"): notes.append("second review: " + sr[0][:80])
    nv, ap = section(rc, "NOT VERIFIED"), section(rc, "APPROVAL NEEDED")
    if nv: notes.append("NOT VERIFIED: %d item(s)" % len(nv))
    if ap: notes.append("APPROVAL NEEDED: %d item(s)" % len(ap))
    cases = read(T + "/acceptance-cases.md")
    if cases:
        ev = subprocess.run(["./scripts/evidence.sh", t], capture_output=True).stdout.decode("utf-8", "replace")
        m = re.search(r"^manual: (\d+) case\(s\).*?; (\d+) answered yes or with a value, (\d+) without", ev, re.M)
        if m and int(m.group(3)): notes.append("manual acceptance: %s of %s case(s) without a yes" % (m.group(3), m.group(1)))
    flagged += bool(notes)
    print("  %s %s  %s" % ("S" if auto else "H", t, title[:90]))
    for n in notes: print("        ! " + n)
print("H = merged after your own commit, S = committed and merged by a script (auto_merge).  By a script: %d.  With open points (!): %d." % (by_script, flagged))
other = [l for l in git("log", "--no-merges", "--format=%h %s", "%s..develop" % main).splitlines()]
print("Commits: %d without merges. Files changed outside tasks/: %d." % (len(other), len([p for p in git("diff", "--name-only", main, "develop").splitlines() if p and not p.startswith("tasks/")])))
PY
)"
echo "Release: $MAIN $(git rev-parse --short "$MAIN") -> develop $(git rev-parse --short develop), $N commit(s)"
echo "$SUMMARY"
[ "$OPEN" -le 1 ] || echo "Note: $((OPEN - 1)) task checkout(s) are still open; they are not part of this release."
if [ -z "${RELEASE_NO_CHECK:-}" ]; then
  LOG="tasks/.swarm-release.log"
  if [ -f tasks/.active ]; then mv tasks/.active tasks/.active.release; trap 'mv tasks/.active.release tasks/.active' EXIT; fi
  echo "running ./scripts/check.sh --full on develop (log: $LOG)"
  if ! ./scripts/check.sh --full > "$LOG" 2>&1; then
    tail -n 15 "$LOG"
    die "check.sh --full FAILED on develop. Nothing was moved. Fix it as a normal task, then run the release again."
  fi
  sed -n '/=== check summary ===/,$p' "$LOG"
  [ -z "$(git status --porcelain)" ] || die "the check left changes in the working tree. Nothing was moved; look at git status."
fi
[ -z "$DRY" ] || { echo "--dry: nothing was moved."; exit 0; }
printf 'Move %s to develop? Type the word  release  to do it: ' "$MAIN"
read -r ANSWER
[ "$ANSWER" = "release" ] || die "not released (you typed '$ANSWER'). Nothing was changed."
BEFORE="$(git rev-parse --short "$MAIN")"
git fetch -q . "develop:$MAIN" || die "git could not move $MAIN forward. Nothing was changed."
TAG="release-$(date +%Y-%m-%d)"; n=2
while git show-ref --verify --quiet "refs/tags/$TAG"; do TAG="release-$(date +%Y-%m-%d).$n"; n=$((n + 1)); done
git tag -a "$TAG" "$MAIN" -m "Release $TAG: $MAIN $BEFORE -> $(git rev-parse --short "$MAIN")" -m "$SUMMARY"
echo "released: $MAIN moved from $BEFORE to $(git rev-parse --short "$MAIN"), tag $TAG. You are still on develop."
echo "Nothing is pushed. When you want it on the remote:"
echo "  git push origin $MAIN develop && git push origin $TAG"
echo "To take this release back before pushing:  git branch -f $MAIN $BEFORE && git tag -d $TAG"
