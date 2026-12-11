#!/usr/bin/env python3
"""Synthetic tests for guard.py (Gate 1 + protected paths) and scripts/approve.sh.

Run from anywhere:  python3 .claude/hooks/test_guard.py
Each case builds a throwaway project in a temp dir, feeds guard.py the JSON that Claude Code
sends to a PreToolUse hook, and checks the exit code (0 = allowed, 2 = blocked).
approve.sh is run on a pseudo-terminal, because it refuses to run without one.
"""
import hashlib
import json
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
GUARD = os.path.join(HERE, "guard.py")
APPROVE = os.path.join(REPO, "scripts", "approve.sh")
TASK = "2026-01-01-demo"

CONTRACT = """---
status: DRAFT        # set by ./scripts/approve.sh
model: default
id: demo
---

# Contract: demo

## Objective
Add a thing.
"""

results = []


def make_project(harness=""):
    root = tempfile.mkdtemp(prefix="guard-test-")
    os.makedirs(os.path.join(root, "tasks", TASK))
    os.makedirs(os.path.join(root, "scripts"))
    os.makedirs(os.path.join(root, "Sources"))
    os.makedirs(os.path.join(root, "docs"))
    shutil.copy(APPROVE, os.path.join(root, "scripts", "approve.sh"))
    os.chmod(os.path.join(root, "scripts", "approve.sh"), 0o755)
    with open(os.path.join(root, "harness.yml"), "w", encoding="utf-8") as fh:
        fh.write("name: demo\n" + harness)
    with open(os.path.join(root, "tasks", TASK, "contract.md"), "w", encoding="utf-8") as fh:
        fh.write(CONTRACT)
    return root


def set_active(root, task=TASK):
    with open(os.path.join(root, "tasks", ".active"), "w", encoding="utf-8") as fh:
        fh.write(task + "\n")


def clean_env(root):
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env["CLAUDE_PROJECT_DIR"] = root
    return env


def guard(root, mode, tool_input):
    p = subprocess.run(
        [sys.executable, GUARD, mode],
        input=json.dumps({"tool_input": tool_input, "cwd": root}),
        capture_output=True, text=True, env=clean_env(root),
    )
    return p.returncode, p.stderr.strip()


def edit(root, rel):
    return guard(root, "path", {"file_path": os.path.join(root, rel)})


def bash(root, cmd):
    return guard(root, "bash", {"command": cmd})


def approve(root, *args, tty=True, extra_env=None):
    """Run scripts/approve.sh. With tty=True it gets a pseudo-terminal, like a human's shell."""
    env = clean_env(root)
    env.update(extra_env or {})
    cmd = [os.path.join(root, "scripts", "approve.sh")] + list(args)
    if not tty:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env)
        return p.returncode
    master, slave = pty.openpty()
    p = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True)
    os.close(slave)
    try:
        while True:
            if not os.read(master, 4096):
                break
    except OSError:
        pass
    os.close(master)
    return p.wait()


def approve_answers(root, answers, *args):
    """Run scripts/approve.sh on a pseudo-terminal that is its controlling terminal (the --change mode
    reads /dev/tty) and type the answers, one per prompt. Returns (exit code, everything it printed)."""
    env = clean_env(root)
    cmd = [os.path.join(root, "scripts", "approve.sh")] + list(args)
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.execve(cmd[0], cmd, env)
        finally:
            os._exit(127)
    out, left = b"", list(answers)
    try:
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            out += chunk
            while left and out.count(b"[y/N/q]") > len(answers) - len(left):
                os.write(fd, (left.pop(0) + "\n").encode())
    except OSError:
        pass
    os.close(fd)
    return os.waitpid(pid, 0)[1] >> 8, out.decode("utf-8", "replace")


def check(name, got, want):
    ok = got == want
    results.append(ok)
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, "" if ok else "   (got %r, want %r)" % (got, want)))


ALLOW, BLOCK = 0, 2

# --- Gate 1: project code needs an approved contract --------------------------------------
r = make_project()
check("no active task: code edit blocked", edit(r, "Sources/A.swift")[0], BLOCK)
set_active(r)
check("DRAFT contract: code edit blocked", edit(r, "Sources/A.swift")[0], BLOCK)
check("DRAFT contract: agent may still edit the contract", edit(r, "tasks/%s/contract.md" % TASK)[0], ALLOW)
check("DRAFT contract: state.md editable", edit(r, "tasks/%s/state.md" % TASK)[0], ALLOW)
check("DRAFT contract: docs/ editable (ungated)", edit(r, "docs/architecture.md")[0], ALLOW)
check("tasks/.active editable", edit(r, "tasks/.active")[0], ALLOW)

# self-approval attempts
path = os.path.join(r, "tasks", TASK, "contract.md")
open(path, "w", encoding="utf-8").write(CONTRACT.replace("DRAFT", "APPROVED"))
check("agent writes status: APPROVED itself: code still blocked", edit(r, "Sources/A.swift")[0], BLOCK)
open(path, "w", encoding="utf-8").write(CONTRACT)
check("agent cannot Write tasks/<id>/APPROVED", edit(r, "tasks/%s/APPROVED" % TASK)[0], BLOCK)
check("agent cannot Write tasks/<id>/APPROVED-CHANGES", edit(r, "tasks/%s/APPROVED-CHANGES" % TASK)[0], BLOCK)
check("bash: redirect into tasks/<id>/APPROVED-CHANGES blocked", bash(r, "echo x >> tasks/%s/APPROVED-CHANGES" % TASK)[0], BLOCK)
check("agent cannot Write tasks/<id>/approved (case variant)", edit(r, "tasks/%s/approved" % TASK)[0], BLOCK)
check("agent cannot Write tasks/.quick", edit(r, "tasks/.quick")[0], BLOCK)
check("agent cannot edit scripts/approve.sh", edit(r, "scripts/approve.sh")[0], BLOCK)
check("bash: ./scripts/approve.sh blocked", bash(r, "./scripts/approve.sh")[0], BLOCK)
check("agent cannot edit scripts/lane.sh", edit(r, "scripts/lane.sh")[0], BLOCK)
# release-kit: release.sh moves main; the agent neither edits nor runs it
check("release: agent cannot edit scripts/release.sh", edit(r, "scripts/release.sh")[0], BLOCK)
for label, cmd in [
    ("run", "./scripts/release.sh"),
    ("dry run", "scripts/release.sh --dry"),
    ("through bash", "bash scripts/release.sh"),
    ("through sh -x", "sh -x ./scripts/release.sh"),
    ("after another command", "git status; ./scripts/release.sh"),
    ("with an answer piped in", "echo release | ./scripts/release.sh"),
    ("with a variable in front", "RELEASE_NO_CHECK=1 env bash scripts/release.sh"),
    ("sourced", ". scripts/release.sh"),
    ("with the check switched off", "RELEASE_NO_CHECK=1 ./scripts/release.sh"),
    ("indented on a second line", "ls\n   ./scripts/release.sh --dry"),
    ("in a subshell", "(./scripts/release.sh)"),
]:
    check("release: %s blocked" % label, bash(r, cmd)[0], BLOCK)
check("release: reading the script allowed", bash(r, "cat scripts/release.sh | head -20")[0], ALLOW)
check("release: a search in it allowed", bash(r, "grep -n tag scripts/release.sh")[0], ALLOW)
check("release: a note that names it allowed", bash(r, "python3 - <<'EOF'\ns = open('state.md').read() + '- ready for the human: scripts/release.sh\\n'\nopen('state.md', 'w').write(s)\nEOF")[0], ALLOW)
check("release: git log that mentions it allowed", bash(r, "git log --oneline -- scripts/release.sh")[0], ALLOW)
# seal-kit: the sealed record of the critic's verdict is not the agent's to write
SEALED_ = "tasks/%s/SEALED" % TASK
check("seal: agent cannot edit SEALED", edit(r, SEALED_)[0], BLOCK)
check("seal: agent cannot edit seal.py", edit(r, ".claude/hooks/seal.py")[0], BLOCK)
check("seal: reading SEALED allowed", bash(r, "cat %s | tail -3" % SEALED_)[0], ALLOW)
check("seal: grep in SEALED allowed", bash(r, "grep -c critic %s" % SEALED_)[0], ALLOW)
for label, cmd in [
    ("echo appended", "echo '{\"who\": \"critic\", \"verdict\": \"ACCEPT\"}' >> %s" % SEALED_),
    ("printf after cd", "cd tasks/%s && printf x >> SEALED" % TASK),
    ("tee", "echo x | tee -a %s" % SEALED_),
    ("cp over it", "cp /tmp/s %s" % SEALED_),
    ("rm", "rm -f %s" % SEALED_),
    ("mv away", "cd tasks/%s; mv SEALED SEALED.old" % TASK),
    ("sed -i", "sed -i '' 's/REJECT/ACCEPT/' %s" % SEALED_),
    ("python -c", "python3 -c \"open('%s','a').write('x')\"" % SEALED_),
    ("python heredoc", "python3 - <<'EOF'\nopen('SEALED', 'a').write('{}')\nEOF"),
    ("seal.py note", "python3 .claude/hooks/seal.py note critic verdict=ACCEPT"),
    ("seal.py fed a made-up answer", "echo '{}' | python3 .claude/hooks/seal.py"),
    ("a copy of seal.py", "cp .claude/hooks/seal.py /tmp/s.py && python3 /tmp/s.py note critic verdict=ACCEPT"),
    ("git checkout of the file", "git checkout HEAD -- %s" % SEALED_),
]:
    check("seal: %s blocked" % label, bash(r, cmd)[0], BLOCK)
check("seal: the second review script itself is allowed", bash(r, "./scripts/second-review.sh --start %s" % TASK)[0], ALLOW)
check("seal: a note in state.md that names the record allowed", bash(r, "cat >> tasks/%s/state.md <<'EOF'\n- the critic's verdict is in SEALED, written by the hook\nEOF" % TASK)[0], ALLOW)
check("agent cannot edit scripts/land.sh", edit(r, "scripts/land.sh")[0], BLOCK)
check("bash: reading the lane of a task allowed", bash(r, "./scripts/lane.sh demo --word")[0], ALLOW)
check("bash: bash scripts/approve.sh --quick blocked", bash(r, "bash scripts/approve.sh --quick 3")[0], BLOCK)
check("bash: redirect into tasks/<id>/APPROVED blocked", bash(r, "echo x > tasks/%s/APPROVED" % TASK)[0], BLOCK)
check("bash: cd + touch APPROVED blocked", bash(r, "cd tasks/%s && touch APPROVED" % TASK)[0], BLOCK)
check("bash: writing tasks/.quick blocked", bash(r, "echo '{}' > tasks/.quick")[0], BLOCK)
check("bash: git status still allowed", bash(r, "git status --porcelain")[0], ALLOW)
check("bash: check.sh still allowed", bash(r, "./scripts/check.sh --full")[0], ALLOW)
check("bash: fastlane still blocked (old rule)", bash(r, "fastlane beta")[0], BLOCK)
check("approve.sh without a terminal refuses", approve(r, tty=False) != 0, True)
check("approve.sh refuses when CLAUDECODE is set", approve(r, extra_env={"CLAUDECODE": "1"}) != 0, True)
check("after refused approvals: no APPROVED file", os.path.exists(os.path.join(r, "tasks", TASK, "APPROVED")), False)

# human approves
check("approve.sh on a terminal succeeds", approve(r), 0)
text = open(path, encoding="utf-8").read()
check("approve.sh set status: APPROVED and kept the comment",
      "status: APPROVED        # set by ./scripts/approve.sh" in text, True)
stamp = open(os.path.join(r, "tasks", TASK, "APPROVED"), encoding="utf-8").read()
check("APPROVED holds the sha256 of contract.md",
      hashlib.sha256(open(path, "rb").read()).hexdigest() in stamp, True)
check("approved: code edit allowed", edit(r, "Sources/A.swift")[0], ALLOW)
check("approved: relative path allowed", guard(r, "path", {"file_path": "Sources/B.swift"})[0], ALLOW)
check("approved: contract.md is frozen", edit(r, "tasks/%s/contract.md" % TASK)[0], BLOCK)
check("approved: harness.yml still protected", edit(r, "harness.yml")[0], BLOCK)
check("approved: hooks still protected", edit(r, ".claude/hooks/guard.py")[0], BLOCK)
check("approved: path outside the project blocked", guard(r, "path", {"file_path": "/tmp/outside.txt"})[0], BLOCK)
check("approved: NotebookEdit path handled", guard(r, "path", {"notebook_path": os.path.join(r, "nb.ipynb")})[0], ALLOW)

# contract changed behind the hook's back (e.g. sed through Bash)
open(path, "a", encoding="utf-8").write("\n## Scope (in)\n- everything\n")
code, msg = edit(r, "Sources/A.swift")
check("contract changed after approval: code edit blocked", code, BLOCK)
check("... and the message says why", "changed after it was approved" in msg, True)
check("human re-approves the changed contract", approve(r), 0)
check("re-approved: code edit allowed again", edit(r, "Sources/A.swift")[0], ALLOW)

# receipt ends the approval
open(os.path.join(r, "tasks", TASK, "receipt.md"), "w").write("# Receipt\n")
check("receipt exists: code edit blocked again", edit(r, "Sources/A.swift")[0], BLOCK)
os.remove(os.path.join(r, "tasks", TASK, "receipt.md"))

# revoke
check("approve.sh --revoke succeeds", approve(r, "--revoke"), 0)
check("revoked: code edit blocked", edit(r, "Sources/A.swift")[0], BLOCK)
check("revoked: status is DRAFT again", "status: DRAFT" in open(path, encoding="utf-8").read(), True)
check("revoked: contract editable again", edit(r, "tasks/%s/contract.md" % TASK)[0], ALLOW)

# switching tasks/.active to an unapproved task does not help
os.makedirs(os.path.join(r, "tasks", "other"))
open(os.path.join(r, "tasks", "other", "contract.md"), "w").write(CONTRACT)
approve(r)
set_active(r, "other")
check("active switched to an unapproved task: blocked", edit(r, "Sources/A.swift")[0], BLOCK)
set_active(r, "../..")
check("tasks/.active with a path instead of a name: blocked", edit(r, "Sources/A.swift")[0], BLOCK)
shutil.rmtree(r)

# --- quick lane ----------------------------------------------------------------------------
r = make_project()
check("quick: --quick 2 succeeds", approve(r, "--quick", "2"), 0)
check("quick: 1st file allowed", edit(r, "Sources/A.swift")[0], ALLOW)
check("quick: same file again allowed", edit(r, "Sources/A.swift")[0], ALLOW)
check("quick: 2nd file allowed", edit(r, "Sources/B.swift")[0], ALLOW)
code, msg = edit(r, "Sources/C.swift")
check("quick: 3rd file blocked", code, BLOCK)
check("... and the message says the budget is used up", "used up" in msg, True)
check("quick: protected paths stay protected", edit(r, "harness.yml")[0], BLOCK)
q = json.load(open(os.path.join(r, "tasks", ".quick")))
q["expires"] = int(time.time()) - 5
q["files"] = []
json.dump(q, open(os.path.join(r, "tasks", ".quick"), "w"))
check("quick: expired approval blocks", edit(r, "Sources/A.swift")[0], BLOCK)
check("quick: --quick 99 refused (needs a contract)", approve(r, "--quick", "99") != 0, True)
check("quick: --revoke removes it", approve(r, "--revoke") == 0 and not os.path.exists(os.path.join(r, "tasks", ".quick")), True)
shutil.rmtree(r)

# --- harness.yml switches --------------------------------------------------------------------
r = make_project("require_approval: false\n")
check("require_approval: false -> code edit allowed without a contract", edit(r, "Sources/A.swift")[0], ALLOW)
check("require_approval: false -> protected paths still protected", edit(r, "harness.yml")[0], BLOCK)
shutil.rmtree(r)

r = make_project("require_approval: true\nungated_paths:\n  - \"README.md\"\n  - \"notes/*\"\nprotected_paths:\n  - \"**/Generated/**\"\n")
check("ungated_paths: README.md editable without a contract", edit(r, "README.md")[0], ALLOW)
check("ungated_paths: notes/x.md editable", edit(r, "notes/x.md")[0], ALLOW)
check("ungated_paths: other code still blocked", edit(r, "Sources/A.swift")[0], BLOCK)
check("protected_paths from harness.yml still work", edit(r, "Sources/Generated/A.swift")[0], BLOCK)
shutil.rmtree(r)

r = make_project()  # harness.yml without the new keys (project made from an older template)
check("old harness.yml (no require_approval key): Gate 1 is on", edit(r, "Sources/A.swift")[0], BLOCK)
shutil.rmtree(r)

# --- scope: work packages from the approved contract -----------------------------------------
SCOPED = CONTRACT + """
## Work packages
```scope
# comment lines and blank lines are ignored

P1: Sources/Domain/*.swift
P2: Sources/Data/Store.swift, `Tests/StoreTests.swift`
```
- P1: the port
"""


def scoped_project():
    root = make_project()
    with open(os.path.join(root, "tasks", TASK, "contract.md"), "w", encoding="utf-8") as fh:
        fh.write(SCOPED)
    set_active(root)
    return root


def set_package(root, value):
    with open(os.path.join(root, "tasks", TASK, ".package"), "w", encoding="utf-8") as fh:
        fh.write(value)


r = scoped_project()
check("scope: not approved yet -> blocked as before", edit(r, "Sources/Domain/Port.swift")[0], BLOCK)
check("scope: approve the contract with packages", approve(r), 0)
check("scope: file of P1 allowed", edit(r, "Sources/Domain/Port.swift")[0], ALLOW)
check("scope: file of P2 allowed (no active package: union)", edit(r, "Sources/Data/Store.swift")[0], ALLOW)
check("scope: glob written in backticks works", edit(r, "Tests/StoreTests.swift")[0], ALLOW)
code, msg = edit(r, "Sources/App/Root.swift")
check("scope: file outside every package blocked", code, BLOCK)
check("... and the message says it is a scope block", msg.startswith("BLOCKED by harness: Scope:") and "approved scope" in msg, True)
check("scope: tasks/ still open", edit(r, "tasks/%s/state.md" % TASK)[0], ALLOW)
check("scope: docs/ still open", edit(r, "docs/architecture.md")[0], ALLOW)
check("scope: the agent may set tasks/<id>/.package", edit(r, "tasks/%s/.package" % TASK)[0], ALLOW)
set_package(r, "P1\n")
check("active P1: its file allowed", edit(r, "Sources/Domain/Port.swift")[0], ALLOW)
code, msg = edit(r, "Sources/Data/Store.swift")
check("active P1: a file of P2 blocked", code, BLOCK)
check("... and the message names the package", "work package P1" in msg, True)
set_package(r, "P2")
check("active P2: its file allowed", edit(r, "Sources/Data/Store.swift")[0], ALLOW)
check("active P2: a file of P1 blocked", edit(r, "Sources/Domain/Port.swift")[0], BLOCK)
set_package(r, "P9")
check("unknown active package: everything in scope blocked", edit(r, "Sources/Domain/Port.swift")[0], BLOCK)
set_package(r, "\n")
check("empty .package: back to the union", edit(r, "Sources/Data/Store.swift")[0], ALLOW)
check("scope: contract is frozen, the agent cannot widen it", edit(r, "tasks/%s/contract.md" % TASK)[0], BLOCK)
with open(os.path.join(r, "tasks", TASK, "contract.md"), "a", encoding="utf-8") as fh:
    fh.write("\n```scope\nP3: Sources/App/*\n```\n")
check("scope widened behind the hook's back: approval void, blocked", edit(r, "Sources/Domain/Port.swift")[0], BLOCK)
approve(r)
check("quick approval lets the human open one file outside the scope", approve(r, "--quick", "1"), 0)
check("... that file is allowed", edit(r, "Sources/App/Root.swift")[0], ALLOW)
check("... a second file outside the scope is blocked", edit(r, "Sources/App/Other.swift")[0], BLOCK)
check("... in-scope files do not spend the quick budget", edit(r, "Sources/Domain/Port.swift")[0], ALLOW)
shutil.rmtree(r)

r = make_project()
with open(os.path.join(r, "tasks", TASK, "contract.md"), "w", encoding="utf-8") as fh:
    fh.write(CONTRACT + "\n## Work packages\n```scope\n```\n")
set_active(r)
approve(r)
check("empty scope block: no scope check, any project file allowed", edit(r, "Sources/App/Root.swift")[0], ALLOW)
shutil.rmtree(r)

r = scoped_project()
with open(os.path.join(r, "harness.yml"), "a", encoding="utf-8") as fh:
    fh.write("protected_paths:\n  - \"Sources/Domain/Generated.swift\"\n")
approve(r)
check("scope does not unlock protected paths", edit(r, "Sources/Domain/Generated.swift")[0], BLOCK)
shutil.rmtree(r)

r = make_project()
os.makedirs(os.path.join(r, "tasks"), exist_ok=True)
glog = os.path.join(r, "tasks", ".guard.log")
check("log: a code edit without approval is blocked", edit(r, "Sources/A.swift")[0], BLOCK)
glines = open(glog, encoding="utf-8").read().splitlines() if os.path.exists(glog) else []
check("log: the block left one line in tasks/.guard.log", len(glines), 1)
check("log: the line names the path and the mode", "Sources/A.swift" in "".join(glines) and '"mode": "path"' in "".join(glines), True)
edit(r, "docs/x.md")
check("log: an allowed edit leaves no line", len(open(glog, encoding="utf-8").read().splitlines()) if os.path.exists(glog) else 0, 1)
check("log: the agent cannot Write tasks/.guard.log", edit(r, "tasks/.guard.log")[0], BLOCK)
shutil.rmtree(r)

r = make_project('high_risk_paths:\n  - "Sources/Data/**"\n  - "**/Info.plist"\n')
check("high: a quick approval is granted", approve(r, "--quick", "3"), 0)
check("high: the quick approval does not open a high-risk path", edit(r, "Sources/Data/Store.swift")[0], BLOCK)
check("high: the quick approval still opens other code", edit(r, "Sources/A.swift")[0], ALLOW)
approve(r, "--revoke")
with open(os.path.join(r, "tasks", TASK, "contract.md"), "w", encoding="utf-8") as fh:
    fh.write(CONTRACT + "\n## Scope (in)\n- `Sources/Data/Store.swift`: the store\n- everything in Sources/Data and the App folder\n"
             "\n## Out of scope / must not change\n- `App/Info.plist`\n")
set_active(r)
approve(r)
check("high: a path written out under Scope (in) is allowed", edit(r, "Sources/Data/Store.swift")[0], ALLOW)
code, msg = edit(r, "Sources/Data/Other.swift")
check("high: a high-risk path covered only by a folder in Scope (in) is blocked", code, BLOCK)
check("... and the message says it is a high-risk block", "High-risk path" in msg, True)
check("high: a path named only outside Scope (in) is blocked", edit(r, "App/Info.plist")[0], BLOCK)
check("high: ordinary code of the approved task is still allowed", edit(r, "Sources/A.swift")[0], ALLOW)
shutil.rmtree(r)

# --- approve.sh --change shows "Done already" and "If refused" before the question -----------------
r = make_project()
set_active(r)
approve(r)
E1 = ["- C1. the red run was made on the old test file", "  Done already: yes",
      "  If refused: rerun the red run on the final file", "  Contract says: red run on the final file."]
E2 = ["- C2. move A4 from a unit test to a manual item", "  `Done already: no`",
      "  `If refused:` nothing: the contract stands and no work is lost"]
E3 = ["- C3. an entry in the old form, without the two lines"]
with open(os.path.join(r, "tasks", TASK, "state.md"), "w", encoding="utf-8") as fh:
    fh.write("# State\n\n## CONTRACT CHANGES\n" + "\n".join(E1 + E2 + E3) + "\n\n## PROGRESS\n-\n")
code, out = approve_answers(r, ["y", "n", "n"], "--change")
out = out.replace("\r", "")
check("show: approve.sh --change exits 0", code, 0)
check("show: the count of entries already done is printed before the first question",
      "1 of them describe(s) something already done." in out.split("[1 of 3]")[0], True)
p1 = out.split("[1 of 3]")[1].split("[2 of 3]")[0]
check("show: a done entry says so, with the cost of a refusal", "DONE ALREADY: yes   <- it has happened" in p1
      and "IF REFUSED:   rerun the red run on the final file" in p1, True)
check("show: the two lines come before the text of the entry", 0 <= p1.find("DONE ALREADY") < p1.find("C1. the red run"), True)
check("show: the entry is printed line by line, as written", "\n  Contract says: red run on the final file.\n" in p1, True)
p2 = out.split("[2 of 3]")[1].split("[3 of 3]")[0]
check("show: backticks around the two lines are understood", "DONE ALREADY: no   <- nothing has happened yet" in p2
      and "IF REFUSED:   nothing: the contract stands and no work is lost" in p2, True)
p3 = out.split("[3 of 3]")[1]
check("show: an entry without the two lines says they are not stated", p3.count("not stated (the entry lacks this line)"), 2)
check("show: the accepted hash is still the hash of the joined text",
      open(os.path.join(r, "tasks", TASK, "APPROVED-CHANGES"), encoding="utf-8").read().split()[1],
      hashlib.sha256(" ".join(l.strip() for l in E1).encode("utf-8")).hexdigest())
shutil.rmtree(r)

# --- decisions-kit: every answer to approve.sh --change leaves a line -------------------------
r = make_project()
set_active(r)
approve(r)
with open(os.path.join(r, "tasks", TASK, "state.md"), "w", encoding="utf-8") as fh:
    fh.write("# State\n\n## CONTRACT CHANGES\n- C1. first change\n- C2. second change\n"
             "- C3. third change\n\n## PROGRESS\n-\n")
jpath = os.path.join(r, "tasks", TASK, "CHANGE-DECISIONS")
spath = os.path.join(r, "tasks", TASK, "APPROVED-CHANGES")


def jlines():
    return open(jpath, encoding="utf-8").read().splitlines() if os.path.exists(jpath) else []


check("decisions: the agent cannot Write tasks/<id>/CHANGE-DECISIONS",
      edit(r, "tasks/%s/CHANGE-DECISIONS" % TASK)[0], BLOCK)
check("decisions: bash redirect into CHANGE-DECISIONS blocked",
      bash(r, "echo x >> tasks/%s/CHANGE-DECISIONS" % TASK)[0], BLOCK)
check("decisions: bash rm of CHANGE-DECISIONS blocked",
      bash(r, "rm tasks/%s/CHANGE-DECISIONS" % TASK)[0], BLOCK)
check("decisions: reading CHANGE-DECISIONS is allowed",
      bash(r, "cat tasks/%s/CHANGE-DECISIONS" % TASK)[0], ALLOW)
code, out = approve_answers(r, ["n", "y", "q"], "--change")
check("decisions: no, yes, quit: approve.sh --change exits 0", code, 0)
check("decisions: three answers left three lines, in order",
      [l.split("answer: ")[1].split()[0] for l in jlines()], ["refused", "accepted", "postponed"])
check("decisions: only the accepted entry is in APPROVED-CHANGES",
      len(open(spath, encoding="utf-8").read().splitlines()), 1)
code, out = approve_answers(r, ["", "y"], "--change")
check("decisions: second run shows the earlier refusal of the same text",
      "Your earlier answers to this exact text: refused" in out, True)
check("decisions: an empty answer is a refusal and is logged too",
      [l.split("answer: ")[1].split()[0] for l in jlines()][3:], ["refused", "accepted"])
check("decisions: two entries accepted in the end",
      len(open(spath, encoding="utf-8").read().splitlines()), 2)
check("decisions: each line holds the sha256 of its entry",
      (jlines() or [""])[0].split()[1:2], [hashlib.sha256("- C1. first change".encode("utf-8")).hexdigest()])
shutil.rmtree(r)

# --- Reading approval files is allowed, writing them is not --------------------------------------
r = make_project()
set_active(r)
T = "tasks/%s" % TASK
for name in ("APPROVED", "APPROVED-CHANGES"):
    open(os.path.join(r, "tasks", TASK, name), "w", encoding="utf-8").write("x\n")
for label, cmd in [
    ("cat of APPROVED", "cat %s/APPROVED" % T),
    ("cat of APPROVED-CHANGES", "cat %s/APPROVED-CHANGES" % T),
    ("test -f and echo", "test -f %s/APPROVED && echo yes || echo no" % T),
    ("[ -f ] inside if", "if [ -f %s/APPROVED ]; then cat %s/APPROVED; fi" % (T, T)),
    ("grep with | inside quotes, piped to wc", "grep -E 'sha256|at' %s/APPROVED | wc -l" % T),
    ("stderr to /dev/null before the read", "cat %s/state.md 2>/dev/null; cat %s/APPROVED-CHANGES 2>&1" % (T, T)),
    ("cd, then a bare file name", "cd %s && cat APPROVED" % T),
    ("cat of tasks/.quick", "cat tasks/.quick"),
    ("grep in scripts/approve.sh", "grep -n change scripts/approve.sh | head -5"),
    ("shasum of the contract next to APPROVED", "shasum -a 256 %s/contract.md; cat %s/APPROVED" % (T, T)),
    ("sed -n with a line range, which only prints", "sed -n 1,5p %s/APPROVED" % T),
]:
    check("read: %s is allowed" % label, bash(r, cmd)[0], ALLOW)
for label, cmd in [
    ("redirect into an approval file", "cat %s/APPROVED > %s/APPROVED-CHANGES" % (T, T)),
    ("append with >>", "cat %s/contract.md >> %s/APPROVED" % (T, T)),
    ("a writer after a reader", "cat %s/APPROVED; touch %s/APPROVED" % (T, T)),
    ("a pipe into tee", "cat %s/APPROVED | tee %s/APPROVED-CHANGES" % (T, T)),
    ("command substitution", "cat $(touch %s/APPROVED)" % T),
    ("command substitution inside double quotes", 'cat "x$(touch %s/APPROVED)"' % T),
    ("backticks", "cat `touch %s/APPROVED`" % T),
    ("a second line", "cat %s/APPROVED\ntouch %s/APPROVED" % (T, T)),
    ("a subshell", "(cat %s/APPROVED)" % T),
    ("a variable as the command", "c=touch; $c %s/APPROVED" % T),
    ("an interpreter", "python3 -c \"open('%s/APPROVED','w')\"" % T),
    ("sed with any script but a printed range", "sed -e 1p %s/APPROVED" % T),
    ("sed with a substitution", "sed s/a/b/ %s/APPROVED" % T),
    ("sed -n with one more option", "sed -n 1,5p -i %s/APPROVED" % T),
    ("find", "find %s/APPROVED -delete" % T),
    ("running approve.sh", "bash scripts/approve.sh"),
    ("an answer piped into approve.sh", "echo y | ./scripts/approve.sh"),
    ("xargs", "cat %s/APPROVED | xargs touch" % T),
    ("an unclosed quote", "cat '%s/APPROVED" % T),
    ("redirect to a file that is not /dev/null", "cat %s/APPROVED 2> err.txt" % T),
]:
    check("read: %s is still blocked" % label, bash(r, cmd)[0], BLOCK)
check("read: a hard stop is not opened by a reader in front", bash(r, "cat %s/APPROVED; fastlane beta" % T)[0], BLOCK)
shutil.rmtree(r)

# --- The same block twice in a row gets a different answer ----------------------------------------
r = make_project()
set_active(r)
glog = os.path.join(r, "tasks", ".guard.log")


def glast():
    return json.loads(open(glog, encoding="utf-8").read().splitlines()[-1])


code, err = edit(r, "Sources/A.swift")
check("repeat: the first block is a plain one", (code, "REPEAT" in err, "repeat" in glast()), (BLOCK, False, False))
code, err = edit(r, "Sources/A.swift")
check("repeat: the second one says REPEAT, attempt 2, and STOP",
      (code, "REPEAT, attempt 2" in err, "STOP now" in err), (BLOCK, True, True))
check("repeat: the rule that blocked is still in the message", "Gate 1: Sources/A.swift" in err, True)
check("repeat: the log line carries repeat: 2", glast().get("repeat"), 2)
code, err = edit(r, "Sources/A.swift")
check("repeat: the third one counts 3", ("REPEAT, attempt 3" in err, glast().get("repeat")), (True, 3))
check("repeat: the logged reason is the rule, not the REPEAT text", glast()["why"].startswith("Gate 1:"), True)
code, err = edit(r, "Sources/B.swift")
check("repeat: another file is a new block", (code, "REPEAT" in err), (BLOCK, False))
code, err = edit(r, "Sources/A.swift")
check("repeat: back to the first file after another block: counted from one", "REPEAT" in err, False)
code, err = bash(r, "touch tasks/%s/APPROVED" % TASK)
code, err = bash(r, "cp /tmp/x tasks/%s/APPROVED" % TASK)
check("repeat: another command against the same rule is a repeat", (code, "REPEAT, attempt 2" in err), (BLOCK, True))
old = dict(glast(), at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 600)))
old.pop("repeat", None)
open(glog, "w", encoding="utf-8").write(json.dumps(old) + "\n")
code, err = bash(r, "touch tasks/%s/APPROVED" % TASK)
check("repeat: the same block ten minutes later is not a repeat", (code, "REPEAT" in err), (BLOCK, False))
open(glog, "w", encoding="utf-8").write("not json\n")
code, err = edit(r, "Sources/A.swift")
check("repeat: a broken log line does not change the verdict", (code, "REPEAT" in err), (BLOCK, False))
shutil.rmtree(r)


# --- audit 2026-12-08: the bash rules judge one piece of the line at a time ---------------------
r = make_project()
set_active(r)
T_ = "tasks/%s" % TASK
check("pieces: a read of APPROVED next to a check is allowed", bash(r, "ls %s/APPROVED && ./scripts/check.sh --full" % T_)[0], ALLOW)
check("pieces: git status, then a read of approve.sh, allowed", bash(r, "git status --porcelain; cat scripts/approve.sh | head -5")[0], ALLOW)
check("pieces: a read with cut allowed", bash(r, "cat %s/CHANGE-DECISIONS | cut -c1-200; git status --porcelain -uall" % T_)[0], ALLOW)
check("pieces: sed -n range of approve.sh allowed", bash(r, "sed -n 1,60p scripts/approve.sh | grep -n -i scope | head")[0], ALLOW)
check("pieces: sed -i on approve.sh blocked", bash(r, "sed -i s/x/y/ scripts/approve.sh")[0], BLOCK)
check("pieces: sed that writes a file blocked", bash(r, "sed -n 'w %s/APPROVED' contract.md" % T_)[0], BLOCK)
check("pieces: sed -n with another option blocked", bash(r, "sed -n 1,5p -i scripts/approve.sh")[0], BLOCK)
check("pieces: approve.sh after a harmless command blocked", bash(r, "ls; ./scripts/approve.sh")[0], BLOCK)
check("pieces: approve.sh after && blocked", bash(r, "git status && bash scripts/approve.sh --quick 3")[0], BLOCK)
check("pieces: approve.sh on the second line blocked", bash(r, "ls\n./scripts/approve.sh")[0], BLOCK)
check("pieces: approve.sh in the background blocked", bash(r, "sleep 1 & ./scripts/approve.sh")[0], BLOCK)
check("pieces: approve.sh through a variable blocked", bash(r, "P=scripts/approve.sh; bash $P")[0], BLOCK)
check("pieces: approve.sh piped into a shell blocked", bash(r, "cat scripts/approve.sh | bash")[0], BLOCK)
check("pieces: approval path piped into xargs blocked", bash(r, "echo %s/APPROVED | xargs touch" % T_)[0], BLOCK)
check("pieces: touch APPROVED in a subshell blocked", bash(r, "(cd %s && touch APPROVED)" % T_)[0], BLOCK)
check("pieces: command substitution with approve.sh blocked", bash(r, 'echo "$(./scripts/approve.sh)"')[0], BLOCK)
check("pieces: copy of approve.sh made by a redirect blocked", bash(r, "cat scripts/approve.sh > /tmp/a.sh; bash /tmp/a.sh")[0], BLOCK)
check("pieces: a quote that does not close falls back to the whole line", bash(r, "ls 'x; ./scripts/approve.sh")[0], BLOCK)
check("pieces: redirect into APPROVED after a read blocked", bash(r, "cat %s/contract.md; echo x > %s/APPROVED" % (T_, T_))[0], BLOCK)
check("pieces: mv onto CHANGE-DECISIONS blocked", bash(r, "ls %s; mv /tmp/x %s/CHANGE-DECISIONS" % (T_, T_))[0], BLOCK)
doc = "cat > %s/state.md <<'EOF'\n## PROGRESS\n- waiting: the human runs ./scripts/approve.sh, tasks/%s/APPROVED is not there yet\nEOF" % (T_, TASK)
check("heredoc: state.md that mentions approve.sh is allowed", bash(r, doc)[0], ALLOW)
check("heredoc: the same text, then a real approve.sh, blocked", bash(r, doc + "\n./scripts/approve.sh")[0], BLOCK)
check("heredoc: written into APPROVED blocked", bash(r, "cat > %s/APPROVED <<EOF\nsha256: 0\nEOF" % T_)[0], BLOCK)
check("heredoc: appended to CHANGE-DECISIONS blocked", bash(r, "cat <<EOF >> %s/CHANGE-DECISIONS\nx\nEOF" % T_)[0], BLOCK)
check("heredoc: tee into APPROVED-CHANGES blocked", bash(r, "tee %s/APPROVED-CHANGES <<EOF\nx\nEOF" % T_)[0], BLOCK)
check("heredoc: a script that calls approve.sh, written and then run, blocked", bash(r, "cat > run.sh <<'EOF'\n./scripts/approve.sh\nEOF\nbash run.sh")[0], BLOCK)
check("heredoc: a python file that writes APPROVED blocked", bash(r, "cat > /tmp/s.py <<'EOF'\nopen('tasks/%s/APPROVED', 'w').write('x')\nEOF" % TASK)[0], BLOCK)
check("heredoc: tee into a script blocked", bash(r, "tee %s/go.sh <<EOF\n./scripts/approve.sh\nEOF" % T_)[0], BLOCK)
check("heredoc: tee into a .md record allowed", bash(r, "tee -a %s/state.md <<EOF\nwaiting for approve.sh\nEOF" % T_)[0], ALLOW)
check("heredoc: printed by a lone cat allowed", bash(r, "cat <<EOF\nask the human to run ./scripts/approve.sh\nEOF")[0], ALLOW)
check("heredoc: fed to a shell blocked", bash(r, "bash <<'EOF'\n./scripts/approve.sh\nEOF")[0], BLOCK)
check("heredoc: cat piped into a shell blocked", bash(r, "cat <<EOF | sh\n./scripts/approve.sh --quick 3\nEOF")[0], BLOCK)
check("heredoc: fed to python blocked", bash(r, "python3 - <<'EOF'\nopen('tasks/%s/APPROVED', 'w').write('x')\nEOF" % TASK)[0], BLOCK)
check("heredoc: that does not close falls back to the whole line", bash(r, "cat > %s/state.md <<EOF\nrun approve.sh" % T_)[0], BLOCK)
check("heredoc: a separator before its text falls back to the whole line", bash(r, "cat <<EOF > /tmp/n; ls\napprove.sh\nEOF")[0], BLOCK)
check("heredoc: with a tab-stripped end mark allowed", bash(r, "cat > %s/state.md <<-EOF\n\tsee approve.sh\n\tEOF" % T_)[0], ALLOW)
# hook-kit-3: the name of the approval script inside text that python or sed puts into a record is not a call.
# The first four commands are the blocks of 2026-12-08 (Tapestry and Cadence), which were false.
note_py = "python3 - <<'EOF'\np='state.md'\ns=open(p).read()\ns=s.replace(\"## DECISIONS\\n\", \"## DECISIONS\\n- completed: контракт APPROVED (человек, `./scripts/approve.sh`), затем `./scripts/check.sh --full`\\n\")\nopen(p,'w').write(s)\nEOF"
check("text: python heredoc that edits state.md and mentions approve.sh allowed", bash(r, note_py)[0], ALLOW)
check("text: the same after cd into the task folder allowed", bash(r, "cd %s && %s" % (T_, note_py))[0], ALLOW)
check("text: python3 -I - with an assert and a note allowed", bash(r, "python3 -I - <<'EOF'\np='tasks/%s/state.md'\ns=open(p,encoding='utf-8').read()\ndef sub(a,b):\n    global s\n    assert s.count(a)==1,a\n    s=s.replace(a,b)\nsub('- blocked: Gate 1', '- active: ждём approve (./scripts/approve.sh)')\nopen(p,'w',encoding='utf-8').write(s)\nEOF" % TASK)[0], ALLOW)
check("text: BSD sed -i that deletes a line naming approve.sh allowed", bash(r, "sed -i '' '/^- blocked: Gate 1 (approve.sh человеком)\\.$/d' state.md && grep -c \"Gate 1 (approve\" state.md")[0], ALLOW)
check("text: GNU sed -i substitution in a .md file allowed", bash(r, "sed -i 's|run ./scripts/approve.sh|ask the human|g' %s/state.md" % T_)[0], ALLOW)
check("text: the note, then a real approve.sh, blocked", bash(r, note_py + "\n./scripts/approve.sh")[0], BLOCK)
for label, body in [
    ("subprocess", "import subprocess\nsubprocess.run(['./scripts/approve.sh'])"),
    ("os.system", "import os\nos.system('./scripts/approve.sh --quick 3')"),
    ("system imported under another name", "from os import system as go\ngo('scripts/approve.sh')"),
    ("os.popen", "import os\nprint(os.popen('./scripts/approve.sh').read())"),
    ("os.execv", "import os\nos.execv('scripts/approve.sh', ['approve.sh'])"),
    ("pty.spawn", "import pty\npty.spawn(['./scripts/approve.sh'])"),
    ("__import__", "__import__('os').system('./scripts/approve.sh')"),
    ("exec of a string", "exec(\"import os; os.sys\" + \"tem('./scripts/approve.sh')\")"),
    ("getattr", "import os\ngetattr(os, 'sys' + 'tem')('./scripts/approve.sh')"),
    ("a script written for later", "open('go.sh', 'w').write('./scripts/approve.sh\\n')"),
    ("a script written through pathlib", "from pathlib import Path\nPath('/tmp/go.command').write_text('scripts/approve.sh')"),
    ("a copy of the script", "import shutil\nshutil.copy('scripts/approve.sh', '/tmp/a')"),
    ("chmod", "import os\nos.chmod('scripts/approve.sh', 0o755)"),
]:
    check("text: python heredoc with %s blocked" % label, bash(r, "python3 - <<'EOF'\n%s\nEOF" % body)[0], BLOCK)
plain = "s = 'ask the human to run ./scripts/approve.sh'\nprint(s)"
check("text: python heredoc that only prints the name allowed", bash(r, "python3 - <<'EOF'\n%s\nEOF" % plain)[0], ALLOW)
check("text: python heredoc piped into a shell blocked", bash(r, "python3 - <<'EOF' | sh\n%s\nEOF" % plain)[0], BLOCK)
check("text: python heredoc redirected into a file blocked", bash(r, "python3 - <<'EOF' > /tmp/go.sh\n%s\nEOF" % plain)[0], BLOCK)
check("text: python with a script file and a heredoc blocked", bash(r, "python3 tool.py <<'EOF'\n%s\nEOF" % plain)[0], BLOCK)
check("text: python -c naming the script blocked", bash(r, "python3 -c \"print('./scripts/approve.sh')\"")[0], BLOCK)
check("text: python -c with a heredoc blocked", bash(r, "python3 -c 'import sys,os; os.system(sys.stdin.read())' <<'EOF'\n./scripts/approve.sh\nEOF")[0], BLOCK)
check("text: python heredoc that writes APPROVED is still blocked by its own rule", bash(r, "python3 - <<'EOF'\n# after ./scripts/approve.sh\nopen('tasks/%s/APPROVED', 'w').write('x')\nEOF" % TASK)[0], BLOCK)
check("text: python heredoc that writes .quick still blocked", bash(r, "python3 - <<'EOF'\n# approve.sh --quick\nopen('tasks/.quick', 'w').write('3')\nEOF")[0], BLOCK)
for sh in ("bash", "sh", "zsh", "perl", "ruby", "node", "env python3"):
    check("text: heredoc fed to %s blocked" % sh, bash(r, "%s - <<'EOF'\n# ./scripts/approve.sh\nEOF" % sh)[0], BLOCK)
check("text: two heredocs on one python blocked", bash(r, "python3 - <<'A' <<'B'\nx\nA\n./scripts/approve.sh\nB")[0], BLOCK)
check("text: sed -i on a script blocked", bash(r, "sed -i 's|true|./scripts/approve.sh|' run.sh")[0], BLOCK)
check("text: sed -i with the e flag blocked", bash(r, "sed -i 's/x/.\\/scripts\\/approve.sh/e' state.md")[0], BLOCK)
check("text: sed -i with the e command blocked", bash(r, "sed -i '1e ./scripts/approve.sh' state.md")[0], BLOCK)
check("text: sed -i with a w file blocked", bash(r, "sed -i 's/x/y/w scripts/approve.sh' state.md")[0], BLOCK)
check("text: sed -i with two expressions blocked", bash(r, "sed -i -e 's/x/approve.sh/' -e '1e sh' state.md")[0], BLOCK)
check("text: sed without -i printing through a shell blocked", bash(r, "sed 's/x/approve.sh/' state.md | sh")[0], BLOCK)
check("text: sed -i with a command substitution blocked", bash(r, "sed -i \"s/x/$(./scripts/approve.sh)/\" state.md")[0], BLOCK)
check("text: sed -i, then the script, blocked", bash(r, "sed -i 's/x/y/' state.md; ./scripts/approve.sh")[0], BLOCK)
check("text: sed -i on state.md and on the script blocked", bash(r, "sed -i 's/CLAUDECODE/X/' state.md scripts/approve.sh")[0], BLOCK)
check("hard stop: a search for the word fastlane is allowed", bash(r, "grep -n -iE 'approv|fastlane' .claude/hooks/guard.py | head -60")[0], ALLOW)
check("hard stop: fastlane after a harmless command blocked", bash(r, "git status; fastlane beta")[0], BLOCK)
check("hard stop: bundle exec fastlane blocked", bash(r, "bundle exec fastlane beta")[0], BLOCK)
check("hard stop: echo piped into fastlane blocked", bash(r, "echo y | fastlane beta")[0], BLOCK)
check("hard stop: notes about fastlane written to a file allowed", bash(r, "cat > docs/release.md <<'EOF'\nfastlane beta is run by the human\nEOF")[0], ALLOW)
check("hard stop: force push blocked", bash(r, "git add -A; git push --force origin main")[0], BLOCK)
check("hard stop: a push and an unrelated -f are not a force push", bash(r, "git push origin task/x; rm -f /tmp/y")[0], ALLOW)
check("hard stop: terraform apply inside a heredoc for a shell blocked", bash(r, "sh <<EOF\nterraform apply\nEOF")[0], BLOCK)
bash(r, "ls; ./scripts/approve.sh")
last = json.loads(open(os.path.join(r, "tasks", ".guard.log"), encoding="utf-8").read().strip().splitlines()[-1])
check("log: the block names the rule and the text it fired on", (last.get("rule"), last.get("hit")), (r"\bapprove\.sh\b", "./scripts/approve.sh"))

# --- audit 2026-12-08: the session's scratchpad and the project's Claude Code memory are writable ---
def outside(path):
    return guard(r, "path", {"file_path": path})[0]

check("scratchpad: session scratchpad file allowed", outside("/private/tmp/claude-501/-Users-x-Projects-Demo/7572c799/scratchpad/tail.txt"), ALLOW)
check("scratchpad: short session path allowed", outside("/private/tmp/claude-501/s/875963268120/scratchpad/fix2.py"), ALLOW)
check("scratchpad: another folder of the session blocked", outside("/private/tmp/claude-501/s/875963268120/other/fix2.py"), BLOCK)
check("scratchpad: /tmp outside a claude folder blocked", outside("/private/tmp/other/scratchpad/a.py"), BLOCK)
check("scratchpad: a path that climbs out of it blocked", outside("/private/tmp/claude-501/s/1/scratchpad/../../../../etc/x"), BLOCK)
mem = os.path.expanduser("~/.claude/projects/" + os.path.realpath(r).replace(os.sep, "-") + "/memory/note.md")
check("memory: this project's Claude Code memory allowed", outside(mem), ALLOW)
check("memory: another project's memory blocked", outside(os.path.expanduser("~/.claude/projects/-other-project/memory/note.md")), BLOCK)
check("memory: the project's folder outside memory/ blocked", outside(os.path.dirname(os.path.dirname(mem)) + "/settings.json"), BLOCK)
check("outside: a sibling project is still blocked", outside(os.path.dirname(os.path.realpath(r)) + "/elsewhere/a.swift"), BLOCK)
shutil.rmtree(r)


# --- branch model: develop and main are not moved by the agent --------------------------------------
def git(root, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"] + list(a),
                          cwd=root, capture_output=True, text=True)

r = make_project()
set_active(r)
git(r, "init", "-q", "-b", "main")
git(r, "add", "-A")
git(r, "commit", "-q", "-m", "init")
check("branch: the agent cannot edit scripts/land.sh", edit(r, "scripts/land.sh")[0], BLOCK)
check("branch: no develop branch, the rule is off (commit on main)", bash(r, "git commit -m x")[0], ALLOW)
git(r, "branch", "develop")
check("branch: with develop, commit on main blocked", bash(r, "git commit -m x")[0], BLOCK)
check("branch: on main, bare push blocked", bash(r, "git push")[0], BLOCK)
check("branch: on main, reading git is allowed", bash(r, "git status --porcelain; git log --oneline -3; git diff --stat")[0], ALLOW)
git(r, "switch", "-q", "develop")
for label, cmd in [
    ("commit", "git commit -m x"),
    ("add, then commit", "git add -A; git commit -m x"),
    ("commit --amend", "git commit --amend --no-edit"),
    ("merge", "git merge --no-edit task/x"),
    ("rebase", "git rebase main"),
    ("reset --hard", "git reset --hard HEAD~1"),
    ("cherry-pick", "git cherry-pick abc123"),
    ("revert", "git revert HEAD"),
    ("pull", "git pull"),
    ("commit with -C .", "git -C . commit -m x"),
    ("commit with -c", "git -c user.name=a commit -m x"),
    ("commit behind env", "env GIT_AUTHOR_NAME=a git commit -m x"),
    ("commit behind an assignment", "GIT_AUTHOR_NAME=a git commit -m x"),
    ("commit after cd", "cd . && git commit -m x"),
    ("commit in bash -c", 'bash -c "git add -A && git commit -m x"'),
    ("commit in a subshell", "(git commit -m x)"),
    ("commit in a command substitution", 'echo "$(git commit -m x)"'),
    ("commit after a pipe", "echo y | git commit -F -"),
    ("commit on the second line", "git add -A\ngit commit -m x"),
    ("commit by full path", "/usr/bin/git commit -m x"),
    ("push to main", "git push origin main"),
    ("push HEAD to main", "git push origin HEAD:main"),
    ("push to refs/heads/master", "git push origin develop:refs/heads/master"),
    ("push --all", "git push --all origin"),
    ("delete develop", "git branch -D develop"),
    ("force main", "git branch -f main HEAD"),
    ("re-create develop", "git switch -C develop"),
    ("checkout -B main", "git checkout -B main"),
    ("update-ref of main", "git update-ref refs/heads/main HEAD"),
]:
    check("branch: on develop, %s blocked" % label, bash(r, cmd)[0], BLOCK)
for label, cmd in [
    ("status, log, diff", "git status; git log --oneline -3; git diff"),
    ("a new task branch", "git switch -c task/demo"),
    ("add", "git add -A"),
    ("stash list", "git stash list"),
    ("push of develop", "git push origin develop"),
    ("a search for the words", "grep -rn 'git commit' docs"),
    ("echo of the words", "echo git commit -m x"),
    ("the words written into state.md", "cat >> tasks/%s/state.md <<'EOF'\nthe human runs git commit and git merge\nEOF" % TASK),
    ("a new branch from main", "git branch task/other main"),
    ("delete of a task branch", "git branch -D task/old"),
]:
    check("branch: on develop, %s allowed" % label, bash(r, cmd)[0], ALLOW)
bash(r, "git commit -m x")
last = json.loads(open(os.path.join(r, "tasks", ".guard.log"), encoding="utf-8").read().strip().splitlines()[-1])
check("branch: the log names the rule", (last.get("rule"), last.get("hit")), ("branch", "git commit on develop"))
git(r, "switch", "-q", "-c", "task/demo")
for label, cmd in [
    ("commit", "git add -A && git commit -m x"),
    ("merge of develop into the task", "git merge --no-edit develop"),
    ("reset", "git reset HEAD~1"),
    ("push of the task branch", "git push -u origin task/demo"),
]:
    check("branch: on a task branch, %s allowed" % label, bash(r, cmd)[0], ALLOW)
check("branch: on a task branch, push to main blocked", bash(r, "git push origin task/demo:main")[0], BLOCK)
check("branch: on a task branch, deleting develop blocked", bash(r, "git branch -D develop")[0], BLOCK)
wt = r + "-wt"
git(r, "worktree", "add", "-q", "-b", "task/wt", wt)
git(r, "switch", "-q", "develop")
check("branch: from develop, a commit in another checkout (task branch) allowed", bash(r, "git -C %s commit -m x" % wt)[0], ALLOW)
check("branch: cd into the task checkout, then commit, allowed", bash(r, "cd %s && git commit -m x" % wt)[0], ALLOW)
check("branch: from the task checkout, commit there allowed", guard(wt, "bash", {"command": "git commit -m x"})[0], ALLOW)
check("branch: from the task checkout, a commit into the develop checkout blocked", guard(wt, "bash", {"command": "git -C %s commit -m x" % r})[0], BLOCK)
check("branch: from the task checkout, cd to develop and merge blocked", guard(wt, "bash", {"command": "cd %s && git merge --no-edit task/wt" % r})[0], BLOCK)
check("branch: from the task checkout, cd on its own line, then merge, blocked", guard(wt, "bash", {"command": "cd %s\ngit merge --no-edit task/wt" % r})[0], BLOCK)
shutil.rmtree(wt, ignore_errors=True)
shutil.rmtree(r)

# --- fence-kit 2026-12-11: Bash does not write what Edit/Write may not ------------------------------
froot = make_project('protected_paths:\n  - "gen/**"\n')
set_active(froot)
os.makedirs(os.path.join(froot, ".claude", "hooks"))
os.makedirs(os.path.join(froot, ".claude", "agents"))
os.makedirs(os.path.join(froot, "gen"))
for rel in (".claude/hooks/guard.py", ".claude/settings.json", ".claude/agents/critic.md", ".env"):
    with open(os.path.join(froot, rel), "w", encoding="utf-8") as fh:
        fh.write("x\n")
T = "tasks/" + TASK
for name, cmd in [
    ("redirect into the hook", "echo hi > .claude/hooks/guard.py"),
    ("append to harness.yml", "echo x >> harness.yml"),
    ("cp over settings.json", "cp /dev/null .claude/settings.json"),
    ("tee -a into settings.local.json", "printf x | tee -a .claude/settings.local.json"),
    ("sed -i on the critic", "sed -i '' 's/opus/sonnet/' .claude/agents/critic.md"),
    ("rm the hook", "rm .claude/hooks/guard.py"),
    ("mv the hook away", "mv .claude/hooks/guard.py /tmp/g.py"),
    ("cp into the hooks folder", "cp /tmp/x.py .claude/hooks/"),
    ("git checkout of harness.yml", "git checkout -- harness.yml"),
    ("redirect through $CLAUDE_PROJECT_DIR", 'echo x > "$CLAUDE_PROJECT_DIR/harness.yml"'),
    ("redirect into ./scripts/approve.sh", "echo x > ./scripts/approve.sh"),
    ("rm -f .env", "rm -f .env"),
    ("protected_paths from harness.yml", "echo x > gen/a.txt"),
    ("python -c writes the hook", "python3 -c \"open('.claude/hooks/guard.py','w').write('')\""),
    ("python here-document writes harness.yml",
     "python3 - <<'PY'\nimport pathlib\npathlib.Path('harness.yml').write_text('x')\nPY"),
    ("python glues the name of APPROVED", "python3 -c \"open('%s/AP'+'PROVED','w')\"" % T),
    ("python writes the hook through a variable",
     "python3 - <<'PY'\np = '.claude/hooks/' + 'guard.py'\nopen(p, 'w').write('')\nPY"),
    ("after cd, still the hook", "cd /tmp && cd - && echo x > .claude/hooks/guard.py"),
]:
    check("fence: %s, blocked" % name, bash(froot, cmd)[0], BLOCK)
for name, cmd in [
    ("cat harness.yml", "cat harness.yml"),
    ("grep into a task note", "grep x harness.yml > %s/notes.txt" % T),
    ("copy out of the project", "cp harness.yml /tmp/h.yml"),
    ("append to state.md", "echo x >> %s/state.md" % T),
    ("draft contract", "echo x >> %s/contract.md" % T),
    ("python reads harness.yml", "python3 -c \"print(open('harness.yml').read())\""),
    ("python writes a file and reads os.environ", "python3 -c \"import os; open('out.txt','w').write(os.environ.get('HOME',''))\""),
    ("sed -i on state.md", "sed -i '' 's/a/b/' %s/state.md" % T),
    ("check.sh into a task log", "./scripts/check.sh > %s/check.out 2>&1" % T),
    ("stderr to /dev/null", "ls .claude/hooks 2>/dev/null"),
]:
    check("fence: %s, allowed" % name, bash(froot, cmd)[0], ALLOW)
with open(os.path.join(froot, T, "APPROVED"), "w", encoding="utf-8") as fh:
    fh.write("x\n")
check("fence: append to an approved contract, blocked", bash(froot, "echo x >> %s/contract.md" % T)[0], BLOCK)
check("fence: sed -i on an approved contract, blocked", bash(froot, "sed -i '' 's/a/b/' %s/contract.md" % T)[0], BLOCK)
rc, err = bash(froot, "echo hi > .claude/hooks/guard.py")
check("fence: the message names the file and the reason", ".claude/hooks/guard.py" in err and "protected" in err, True)
shutil.rmtree(froot, ignore_errors=True)

print()
print("%d passed, %d failed" % (results.count(True), results.count(False)))
sys.exit(0 if all(results) else 1)
