#!/usr/bin/env bash
# Which lane a task belongs to, and whether it may be merged without the human reading it first.
# Read-only: it changes nothing and decides nothing by itself. The scripts the human runs (swarm-worktree.sh finish,
# night.sh) will ask it; until they do, it is a report.
#
#   scripts/lane.sh [<task>]            the active task (tasks/.active) or the one named; folder name or its tail
#   scripts/lane.sh <task> --rev <c>    a closed task, judged at commit <c> (default for a closed task: the commit that
#                                       added its receipt.md)
#   scripts/lane.sh <task> --word       one line for scripts: "<lane> <yes|no>"
#   scripts/lane.sh <task> --sealed     also demand the sealed record (tasks/<task>/SEALED, written by the seal hook
#                                       and by second-review.sh, closed to the agent): the last critic answer in it is
#                                       ACCEPT, none is REJECT, the code has not changed since, and the second review
#                                       ran after it with nothing confirmed or unclear. finish asks with --sealed.
#
# Lane (what kind of task it is):
#   manual          a file under high_risk_paths (harness.yml) is changed, or a file of the harness itself (scripts/,
#                   .claude/, harness.yml, CLAUDE.md, AGENTS.md, tasks/_TEMPLATE/), or more than lane_max_files files
#                   outside tasks/ (harness.yml, default 10), or the changed files cannot be worked out
#   release-check   none of that, and the task has manual acceptance (tasks/<task>/acceptance-cases.md): it may be
#                   merged into develop by a script, its cases go to the release checklist
#   auto            none of that and no manual acceptance
# Before the work (no checks.log yet) the lane is a FORECAST from the contract: the paths under "## Scope (in)".
#
# Merge (may a script merge it into develop): yes only when ALL of these hold, otherwise no and the reasons:
#   the lane is not manual; verdict.md says ACCEPT; no round ended in REJECT; evidence.sh exits 0 (this includes:
#   every CONTRACT CHANGES entry is accepted by the human); the second review ran (not SKIP) and its check has
#   0 CONFIRMED and 0 UNCLEAR; receipt.md exists.
# Exit: 0 always when the task was found (the answer is in the output), 2 on a usage error.
# Test switch: LANE_ROOT=<project dir> judges another project with this copy of the script.
set -u
cd "${LANE_ROOT:-$(dirname "$0")/..}" || exit 2
exec python3 - "$@" <<'LANE_PY'
import fnmatch, glob, json, os, re, subprocess, sys

args, task, rev, word, sealed = sys.argv[1:], "", "", False, False
while args:
    a = args.pop(0)
    if a == "--rev" and args: rev = args.pop(0)
    elif a == "--word": word = True
    elif a == "--sealed": sealed = True
    elif a.startswith("-"):
        print("usage: lane.sh [<task>] [--rev <commit>] [--word] [--sealed]", file=sys.stderr)
        sys.exit(2)
    else: task = a
if not task:
    try: task = open("tasks/.active", encoding="utf-8").read().strip()
    except OSError: print("lane.sh: no task named and tasks/.active is missing", file=sys.stderr); sys.exit(2)
task = task.rstrip("/").split("/")[-1]
if not os.path.isdir("tasks/" + task):
    hits = [d for d in sorted(glob.glob("tasks/2*-" + task)) if os.path.isdir(d)]
    if len(hits) != 1: print("lane.sh: task '%s' not found (or the name fits %d folders)" % (task, len(hits)), file=sys.stderr); sys.exit(2)
    task = os.path.basename(hits[0])
T = "tasks/" + task

def git(*a):
    p = subprocess.run(("git",) + a, capture_output=True)
    return p.stdout.decode("utf-8", "replace").splitlines() if p.returncode == 0 else None

def read(path):
    """The file at --rev for a closed task, otherwise the file on disk."""
    if rev:
        p = subprocess.run(["git", "show", "%s:%s" % (rev, path)], capture_output=True)
        if p.returncode == 0: return p.stdout.decode("utf-8", "replace")
    try: return open(path, encoding="utf-8", errors="replace").read()
    except OSError: return None

def cfg_list(key):
    out, act = [], False
    try:
        for l in open("harness.yml", encoding="utf-8"):
            if re.match(r"^[A-Za-z_]+:", l):
                act = l.startswith(key + ":")
                continue
            m = re.match(r"^\s*-\s+(.*?)\s*$", l)
            if act and m and not l.lstrip().startswith("#"): out.append(m.group(1).strip("\"'"))
    except OSError: pass
    return out

def cfg_int(key, default):
    try:
        for l in open("harness.yml", encoding="utf-8"):
            m = re.match(r"^%s:\s*(\d+)" % re.escape(key), l)
            if m: return int(m.group(1))
    except OSError: pass
    return default

def risky(p): return any(fnmatch.fnmatchcase(p, g) or fnmatch.fnmatchcase("/" + p, g) for g in HR)

HARNESS = re.compile(r"^(scripts/|\.claude/|\.codex/|profiles/|tasks/_TEMPLATE/|harness\.yml$|CLAUDE\.md$|AGENTS\.md$)")

HR, LIMIT = cfg_list("high_risk_paths"), cfg_int("lane_max_files", 10)

# A closed task run from the main checkout: judge it at the commit that closed it.
tracked_receipt = bool(git("ls-files", "--error-unmatch", T + "/receipt.md"))
dirty = bool(git("status", "--porcelain", "--", T))
if not rev and tracked_receipt and not dirty:
    c = git("log", "--diff-filter=A", "--format=%H", "--", T + "/receipt.md")
    if c: rev = c[-1]

contract, state = read(T + "/contract.md"), read(T + "/state.md") or ""
if contract is None: print("lane.sh: %s/contract.md not found" % T, file=sys.stderr); sys.exit(2)
forecast = read(T + "/checks.log") is None

lane_why, facts = [], []
if forecast:
    m = re.search(r"^## Scope \(in\)\s*\n(.*?)(?=^## |\Z)", contract, re.S | re.M)
    named = sorted(set(p for p in re.findall(r"`([^`\s]+)`", m.group(1) if m else "") if "/" in p or "." in p))
    files = [p for p in named if not p.startswith("tasks/")]
    hot = [p for p in files if risky(p)]
    own = [p for p in named if HARNESS.match(p)]
    facts.append("paths named under Scope (in): %d (limit %d)" % (len(files), LIMIT))
    manual_acc = bool(re.search(r"acceptance-cases\.md|^\s*[-*]?\s*\**M\d+\b", contract, re.M))
else:
    base = None
    m = re.search(r"^## BASELINE\s*\n(.*?)(?=^## |\Z)", state, re.S | re.M)
    h = re.search(r"\b[0-9a-f]{7,40}\b", m.group(1)) if m else None
    if h and git("cat-file", "-e", h.group(0) + "^{commit}") is not None: base = h.group(0)
    if base is None and not rev:
        mb = git("merge-base", "HEAD", "develop")
        base = mb[0] if mb else None
    files = None
    if base:
        ch = git("diff", "--name-only", "--no-renames", base, rev) if rev else git("diff", "--name-only", "--no-renames", base)
        ex = [] if rev else git("ls-files", "--others", "--exclude-standard")
        if ch is not None:
            every = sorted(set(p for p in ch + (ex or []) if p))
            files = [p for p in every if not p.startswith("tasks/")]
    if files is None:
        lane_why.append("the changed files cannot be worked out (no baseline commit under BASELINE in state.md)")
        files, hot, own = [], [], []
    else:
        hot = [p for p in files if risky(p)]
        own = [p for p in every if HARNESS.match(p)]
        facts.append("files changed outside tasks/: %d (limit %d), baseline %s%s" % (len(files), LIMIT, base[:7], " .. " + rev[:7] if rev else " .. working tree"))
    cases = read(T + "/acceptance-cases.md")
    manual_acc = cases is not None
if hot: lane_why.append("high-risk path%s: %s" % ("" if len(hot) == 1 else "s", ", ".join(hot[:6]) + (" …" if len(hot) > 6 else "")))
elif not HR: facts.append("high_risk_paths in harness.yml is empty: no path is treated as high-risk")
if own: lane_why.append("the harness itself is changed: %s" % (", ".join(own[:6]) + (" …" if len(own) > 6 else "")))
if len(files) > LIMIT: lane_why.append("%d files outside tasks/, the limit is %d (lane_max_files in harness.yml)" % (len(files), LIMIT))
lane = "manual" if lane_why else ("release-check" if manual_acc else "auto")
if manual_acc: facts.append("manual acceptance: yes (%s)" % ("the contract names it" if forecast else "acceptance-cases.md"))

no = []
if forecast:
    no.append("the work has not been checked yet (no checks.log): this is a forecast from the contract")
else:
    if lane == "manual": no.append("manual lane")
    v = read(T + "/verdict.md")
    first = (v or "").strip().splitlines()[0].strip() if (v or "").strip() else ""
    if not re.match(r"^VERDICT:\s*ACCEPT\b", first): no.append("critic: %s" % (first or "no verdict.md"))
    rounds = []
    if rev:
        names = [n for n in (git("ls-tree", "--name-only", rev, T + "/") or [])]
    else:
        names = glob.glob(T + "/*")
    for n in sorted(names):
        if re.search(r"/verdict[.-]attempt-?\d+\.md$", n):
            body = (read(n) or "").strip().splitlines()
            if body and re.match(r"^VERDICT:\s*REJECT\b", body[0].strip()): rounds.append(os.path.basename(n))
    if rounds: no.append("a round ended in REJECT: %s" % ", ".join(rounds))
    env = dict(os.environ)
    if rev: env["EVIDENCE_REV"] = rev
    e = subprocess.run(["./scripts/evidence.sh", task], capture_output=True, env=env)
    out = e.stdout.decode("utf-8", "replace")
    if e.returncode != 0:
        bad = [l.strip() for l in out.splitlines() if "PROBLEM" in l]
        no.append("evidence.sh exit %d: %d PROBLEM line(s)%s" % (e.returncode, len(bad), ("; first: " + bad[0][:110]) if bad else ""))
    m = re.search(r"^contract changes: (\d+) entr\S* in state\.md; (\d+) accepted, (\d+) not", out, re.M)
    if m: facts.append("contract changes: %s, accepted %s, not accepted %s" % m.groups())
    s = read(T + "/second-review.md")
    s1 = (s or "").strip().splitlines()[0] if (s or "").strip() else ""
    if s is None: no.append("second review: not run")
    elif not s1.startswith("SECOND REVIEW"): no.append("second review: %s" % s1[:100])
    else:
        bugs = len(re.findall(r"^\s*[-*\d.]*\s*\[bug\]", s, re.M))
        c = read(T + "/second-review-check.md")
        if bugs and c is None: no.append("second review: %d [bug] finding(s), not checked" % bugs)
        elif c is not None:
            m = re.search(r"^SUMMARY: confirmed (\d+), refuted (\d+), unclear (\d+)", c, re.M)
            if not m: no.append("second review: the check has no SUMMARY line")
            elif int(m.group(1)) or int(m.group(3)): no.append("second review: %s CONFIRMED, %s UNCLEAR" % (m.group(1), m.group(3)))
            else: facts.append("second review: %d [bug] finding(s), all refuted" % bugs)
        else: facts.append("second review: no [bug] findings")
    if read(T + "/receipt.md") is None: no.append("no receipt.md")
    recs = []
    for l in (read(T + "/SEALED") or "").splitlines():
        try: recs.append(json.loads(l))
        except ValueError: pass
    crit = [(i, r) for i, r in enumerate(recs) if r.get("who") == "critic"]
    if not sealed:
        facts.append("sealed record: %s" % ("%d line(s), last critic answer %s" % (len(recs), crit[-1][1].get("verdict")) if crit else ("%d line(s), no critic answer" % len(recs) if recs else "none")))
    else:
        now = "n/a"
        if not rev:
            w = subprocess.run([sys.executable, ".claude/hooks/seal.py", "work"], capture_output=True)
            now = w.stdout.decode().strip() or "n/a"
        if not recs: no.append("sealed: no record (%s/SEALED). Is the seal hook registered in .claude/settings.json?" % T)
        elif not crit: no.append("sealed: no critic answer in the record")
        else:
            at, last = crit[-1]
            rejected = sum(1 for _, r in crit if r.get("verdict") == "REJECT")
            if last.get("verdict") != "ACCEPT": no.append("sealed: the last critic answer is %s" % last.get("verdict"))
            if rejected: no.append("sealed: %d critic answer(s) were REJECT" % rejected)
            if not rev and last.get("work") != now: no.append("sealed: the code changed after the critic answered (work=%s then, %s now)" % (last.get("work"), now))
            later = [(i, r) for i, r in enumerate(recs) if i > at]
            runs = [(i, r) for i, r in later if r.get("who") == "second-review"]
            if not runs: no.append("sealed: no second review after the critic's answer")
            else:
                ri, run = runs[-1]
                if run.get("status") != "done": no.append("sealed: second review %s" % run.get("status"))
                elif not rev and run.get("work") != now: no.append("sealed: the code changed after the second review")
                elif run.get("bugs"):
                    chk = [r for i, r in later if i > ri and r.get("who") == "finding-checker"]
                    if not chk: no.append("sealed: %s [bug] finding(s), no finding-checker answer after the review" % run.get("bugs"))
                    elif "confirmed" not in chk[-1]: no.append("sealed: the finding-checker gave no SUMMARY line")
                    elif chk[-1]["confirmed"] or chk[-1]["unclear"]: no.append("sealed: %d CONFIRMED, %d UNCLEAR" % (chk[-1]["confirmed"], chk[-1]["unclear"]))
merge = "no" if no else "yes"
if word:
    print(lane, merge)
    sys.exit(0)
print("task:  %s%s" % (task, "   (closed, judged at %s)" % rev[:7] if rev else ""))
print("lane:  %s%s" % (lane, "   FORECAST from the contract" if forecast else ""))
for l in lane_why: print("   because: " + l)
for l in facts: print("   " + l)
print("merge: %s" % merge)
for l in no: print("   - " + l)
LANE_PY
