#!/usr/bin/env bash
# plan-history.sh: what the closed tasks of this project looked like, for /roadmap. Read-only: changes nothing.
#
#   scripts/plan-history.sh --closed
#       Every task (folder tasks/<YYYY-MM-DD>-<slug>/) that has a receipt.md, in the order of the commit that added
#       the receipt:  <name> | approved_at: <time|n/a> | receipt_at: <time|n/a> | hours: <n.n|n/a> | files: <n|n/a>
#         approved_at  the last approval, from tasks/<id>/APPROVED (approve.sh rewrites the file on every approval;
#                      approve.sh --change does not touch it)
#         receipt_at   committer time (%cI) of the commit that added receipt.md
#         hours        receipt_at - approved_at, one decimal. It includes the wait for Gate 2: an upper bound.
#         files        files outside tasks/ changed by the task's own commits: non-merge commits on the first-parent
#                      path from the commit that added contract.md to the one that added receipt.md, both included.
#                      --first-parent keeps the walk on the task branch, --no-merges drops the `git merge develop`
#                      commit (its diff against the first parent would bring develop's files). Edits made to resolve
#                      a conflict inside such a merge are not counted (a known undercount).
#       A missing field is `n/a`; the row is never skipped.
#   scripts/plan-history.sh --since-release
#       The same tasks, but only those whose receipt was added in <last release-* tag>..HEAD:
#       <name> | receipt_at: <time> | receipt: tasks/<name>/receipt.md. With no tag: all of them, and `# no release tag`.
#
# Works from its own folder (the template may be a subfolder of a bigger git repository). Only folders whose name
# starts with a date are tasks: tasks/_TEMPLATE and any other folder are not.
set -u
cd "$(dirname "$0")/.." || exit 2
command -v python3 >/dev/null || { echo "plan-history.sh: python3 not found" >&2; exit 2; }
exec python3 - "$@" <<'PLAN_HISTORY_PY'
import datetime, os, re, subprocess, sys

def git(*a):
    r = subprocess.run(["git"] + list(a), capture_output=True, text=True, errors="replace")
    return r.stdout if r.returncode == 0 else ""

mode = sys.argv[1] if len(sys.argv) == 2 else ""
if mode not in ("--closed", "--since-release"):
    sys.exit("usage: scripts/plan-history.sh --closed | --since-release")
if not git("rev-parse", "--git-dir").strip():
    sys.exit("plan-history.sh: not inside a git repository")

DATED = re.compile(r"^\d{4}-\d{2}-\d{2}-")

def task_names():
    if not os.path.isdir("tasks"):
        return []
    return [n for n in sorted(os.listdir("tasks"))
            if DATED.match(n) and os.path.isdir("tasks/" + n) and os.path.isfile("tasks/%s/receipt.md" % n)]

def adds(path):
    # (commit, committer time) of every commit that added the path, newest first
    rows = [l.split(" ", 1) for l in git("log", "--diff-filter=A", "--format=%H %cI", "--", path).split("\n") if l.strip()]
    return [(h, t) for h, t in rows]

def when(iso):
    return datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))

def approved_at(name):
    try:
        for l in open("tasks/%s/APPROVED" % name, encoding="utf-8", errors="replace"):
            m = re.match(r"approved_at:\s*(\S+)", l)
            if m:
                return m.group(1)
    except OSError:
        pass
    return None

def task_files(first, last):
    parents = git("rev-list", "--parents", "-n", "1", first).split()
    if len(parents) > 1:
        rng = first + "^.." + last
    else:
        rng = last   # the first commit has no parent: walk down to it, so it is included
    out = git("log", "--first-parent", "--no-merges", "--name-only", "--format=", "--relative", rng, "--", ".")
    return {f for f in out.split("\n") if f and not f.startswith("tasks/")}

def row(name):
    r = adds("tasks/%s/receipt.md" % name)
    c = adds("tasks/%s/contract.md" % name)
    appr = approved_at(name)
    rec_h, rec_t = (r[0] if r else (None, None))
    hours = "n/a"
    if appr and rec_t:
        try:
            h = (when(rec_t) - when(appr)).total_seconds() / 3600.0
            hours = "%.1f" % h if h >= 0 else "n/a"
        except ValueError:
            pass
    files = "n/a"
    if rec_h and c:
        files = str(len(task_files(c[-1][0], rec_h)))
    return {"name": name, "commit": rec_h, "receipt_at": rec_t, "approved_at": appr, "hours": hours, "files": files}

rows = [row(n) for n in task_names()]
rows.sort(key=lambda x: (when(x["receipt_at"]).timestamp() if x["receipt_at"] else float("inf"), x["name"]))

if mode == "--closed":
    print("# plan-history --closed: hours = receipt commit - last approval, they include the wait for Gate 2 (an upper bound)")
    for x in rows:
        print("%s | approved_at: %s | receipt_at: %s | hours: %s | files: %s" % (
            x["name"], x["approved_at"] or "n/a", x["receipt_at"] or "n/a", x["hours"], x["files"]))
else:
    tag = git("describe", "--tags", "--match", "release-*", "--abbrev=0", "HEAD").strip()
    if tag:
        print("# plan-history --since-release: receipts added in %s..HEAD" % tag)
        print("# release tag: " + tag)
        inside = set(git("rev-list", tag + "..HEAD").split())
        rows = [x for x in rows if x["commit"] in inside]
    else:
        print("# plan-history --since-release")
        print("# no release tag")
    for x in rows:
        print("%s | receipt_at: %s | receipt: tasks/%s/receipt.md" % (x["name"], x["receipt_at"] or "n/a", x["name"]))
PLAN_HISTORY_PY
