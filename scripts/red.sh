#!/usr/bin/env bash
# red.sh: a red run (a test shown to fail under a mutation) that logs itself, so nobody has to write it by hand.
#
#   1. ./scripts/red.sh save <task> <name> <file> [<file> ...]
#        Before the mutation. Keeps a copy of each file (tracked or new) under tasks/<task>/red/<name>/, and the tree
#        fingerprint (work=, as in check.sh). Says whether checks.log has a run on this same work= (the green baseline).
#   2. Make the mutation with your editor, in those files only.
#   3. ./scripts/red.sh run <task> <name> --must "<test> [<test> ...]" -- <test command ...>
#        Appends a `# red run` section to tasks/<task>/checks.log: the clean tree's work=, the mutation as a diff, the
#        tests that MUST fail, the command, its output (last lines and every per-test result line), its exit code,
#        which MUST tests failed, then puts every file back from the copy and checks it byte for byte and the whole
#        tree's work= against the one from step 1. The files are put back even if the command fails or is stopped.
#
# Exit 0: every MUST test failed and the tree is back as it was. Exit 1: a MUST test did not fail (contract change:
# the test or the mutation is not what the contract says). Exit 2: usage, or nothing / something else was changed.
# Exit 4: the tree could not be put back: stop and tell the human.
# Other failures of the run are listed in the log; give each one its reason in state.md (the critic judges them).
# After the red runs, run check.sh again: a red run is not the proof that the tests pass.
set -u
cd "$(git rev-parse --show-toplevel 2>/dev/null || echo "$(dirname "$0")/..")" || exit 2
command -v python3 >/dev/null || { echo "python3 not found" >&2; exit 2; }
exec python3 - "$@" <<'PY'
import datetime, hashlib, json, os, re, shutil, signal, subprocess, sys

def die(msg, code=2):
    print("red.sh: " + msg, file=sys.stderr); sys.exit(code)

def work():
    try:
        files = subprocess.run(["git", "ls-files", "-z", "-co", "--exclude-standard", "--", ".", ":!tasks"],
                               capture_output=True, check=True).stdout.split(b"\0")
    except Exception:
        return "n/a"
    # Same value as check.sh: shasum of every file, then shasum of that listing.
    out = subprocess.run("xargs -0 shasum 2>/dev/null | shasum | cut -c1-12", shell=True,
                         input=b"\0".join(f for f in files if f), capture_output=True).stdout.decode().strip()
    return out or "n/a"

def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.exists(p) else "missing"

def task_dir(t):
    t = t.rstrip("/")
    if t.startswith("tasks/"): t = t[6:]
    if not t or not os.path.isdir("tasks/" + t): die("no task folder tasks/%s" % t)
    return "tasks/" + t

def name_ok(n):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,40}", n): die("name must be letters, digits, . _ - (like M1 or A6-red)")
    return n

def utc(): return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

args = sys.argv[1:]
if len(args) < 3 or args[0] not in ("save", "run"):
    die("usage: red.sh save <task> <name> <file>...  |  red.sh run <task> <name> --must \"<tests>\" -- <command...>")
mode, T, name = args[0], task_dir(args[1]), name_ok(args[2])
D = os.path.join(T, "red", name)
LOG = os.path.join(T, "checks.log")

if mode == "save":
    files = args[3:]
    if not files: die("name the file(s) you will mutate")
    if os.path.exists(os.path.join(D, "state.json")): die("%s was already saved; use another name for another red run" % D)
    rel = []
    for f in files:
        r = os.path.relpath(os.path.abspath(f))
        if r.startswith("..") or r.startswith("tasks/"): die("%s: only project files outside tasks/ can be mutated" % f)
        if not os.path.isfile(r): die("%s: no such file" % f)
        rel.append(r)
    w = work()
    for r in rel:
        dst = os.path.join(D, "orig", r); os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copy2(r, dst)
    json.dump({"files": rel, "sha": {r: sha(r) for r in rel}, "work": w, "saved": utc()},
              open(os.path.join(D, "state.json"), "w"), indent=1)
    green = []
    if os.path.exists(LOG):
        for i, l in enumerate(open(LOG, encoding="utf-8", errors="replace"), 1):
            if l.startswith("# check run") and ("work=" + w) in l: green.append(i)
    print("saved %d file(s) for red run %s; clean tree work=%s" % (len(rel), name, w))
    if green: print("checks.log has a run on this same tree (work=%s) at line(s) %s: check that it passed" % (w, ", ".join(map(str, green[-3:]))))
    else: print("NOTE: checks.log has no run on this tree (work=%s). The contract may want a green run before the red one: "
                "put the files back as they are, run check.sh, then mutate." % w)
    print("now make the mutation in: " + " ".join(rel))
    sys.exit(0)

# run
rest = args[3:]
must = []
if "--" not in rest: die("put the test command after --")
k = rest.index("--"); opts, cmd = rest[:k], rest[k + 1:]
i = 0
while i < len(opts):
    if opts[i] == "--must" and i + 1 < len(opts): must += opts[i + 1].split(); i += 2
    else: die("unknown option %s" % opts[i])
if not must: die("--must \"<test> ...\": name the tests the contract says MUST fail")
if not cmd: die("no test command after --")
try: st = json.load(open(os.path.join(D, "state.json")))
except OSError: die("no saved copy for %s: run `red.sh save %s %s <file>...` before the mutation" % (name, T[6:], name))
if st.get("done"): die("red run %s was already run; save it again under a new name" % name)
files = st["files"]

diff = ""
for r in files:
    d = subprocess.run(["diff", "-u", "--label", "a/" + r, "--label", "b/" + r, os.path.join(D, "orig", r), r],
                       capture_output=True, text=True, errors="replace").stdout
    diff += d
if not diff.strip(): die("the saved files are unchanged: make the mutation first")

def restore():
    bad = []
    for r in files:
        shutil.copy2(os.path.join(D, "orig", r), r)
        if sha(r) != st["sha"][r]: bad.append(r)
    return bad

# Anything else changed since `save`? Put the mutated files back for a moment and compare the fingerprint.
mutated = {r: open(r, "rb").read() for r in files}
bad = restore(); w_now = work()
for r, b in mutated.items(): open(r, "wb").write(b)
if bad: die("could not compare: %s" % ", ".join(bad), 4)
if w_now != st["work"]:
    die("files other than %s changed since `save` (work=%s, saved work=%s): put them back, or save again" % (" ".join(files), w_now, st["work"]))

restored = {"done": False}
def put_back(*_):
    if restored["done"]: return
    restored["done"] = True
    restored["bad"] = restore()
signal.signal(signal.SIGTERM, lambda *a: (put_back(), sys.exit(4)))

logf = open(LOG, "a", encoding="utf-8")
def log(s=""): logf.write(s + "\n"); logf.flush()
if os.path.getsize(LOG) > 0: log()
log("# red run %s %s work=%s (clean tree, saved %s)" % (utc(), name, st["work"], st["saved"]))
log("mutation (diff against the saved files, made by red.sh):")
for l in diff.rstrip("\n").split("\n"): log("    " + l)
log("end of mutation")
log("must fail: " + " ".join(must))
shown = " ".join(cmd)
log("$ " + shown)
rc = 0; out = ""
try:
    p = subprocess.run(cmd if len(cmd) > 1 else ["bash", "-c", cmd[0]], capture_output=True, text=True, errors="replace")
    rc, out = p.returncode, p.stdout + p.stderr
except KeyboardInterrupt:
    put_back(); log("interrupted"); log("restore: " + ("ok" if not restored["bad"] else "FAILED " + " ".join(restored["bad"]))); sys.exit(4)
except OSError as e:
    rc, out = 127, str(e)
finally:
    put_back()
lines = out.splitlines()
for l in lines[-80:]: log(l)
pat = re.compile(r"Test Case '.*' (passed|failed)|Test case '.*' (passed|failed|skipped)|(^|[^A-Za-z0-9])Test [A-Za-z_][A-Za-z0-9_]*\(.*\)( with [0-9]+ test cases?)? (passed|failed|skipped)|Executed [0-9]+ tests?, with|\*\* TEST (SUCCEEDED|FAILED) \*\*|^ue-unit: |^\s+-\[\S+ \S+\]|(FAIL|PASS|Fail|Success)\b")
crash = re.compile(r"(?i)restarting after unexpected exit|unexpected exit|crashed|fatal error|terminating app|"
                   r"signal (?:SIG)?[A-Z]{3,}|exited with signal|test runner (?:exited|crashed)")
per = [l for l in lines[:-80] if pat.search(l) or crash.search(l)]
if per:
    log("### per-test lines from earlier in the output: %d" % len(per))
    for l in per[-3000:]: log(l)
log("exit %d" % rc)
failed_lines = [l for l in lines if re.search(r"fail", l, re.I)]
res = {}
for m in must:
    short = m.split("/")[-1].split(".")[-1]
    hit = any(m in l or (short and re.search(r"(^|[^A-Za-z0-9_])" + re.escape(short) + r"([^A-Za-z0-9_]|$)", l)) for l in failed_lines)
    res[m] = hit
for m in must: log("must fail %s: %s" % (m, "FAILED (as required)" if res[m] else "NOT FAILED"))
bad = restored.get("bad", [])
w_after = work()
log("restore: %s; work after restore=%s (%s)" % ("every file equals its saved copy" if not bad else "FAILED for " + " ".join(bad),
    w_after, "same as before the mutation" if w_after == st["work"] else "DIFFERENT from " + st["work"]))
log("# end of red run " + name)
logf.close()
st["done"] = utc(); json.dump(st, open(os.path.join(D, "state.json"), "w"), indent=1)

print("red run %s: exit %d; %s" % (name, rc, "; ".join("%s %s" % (m, "failed" if res[m] else "DID NOT FAIL") for m in must)))
if bad or w_after != st["work"]:
    print("STOP: the tree is not back as it was (%s). Tell the human." % (", ".join(bad) or "work=%s" % w_after)); sys.exit(4)
print("restored; the tree is as before the mutation. Logged in %s." % LOG)
if not all(res.values()):
    print("A MUST test did not fail: the test or the mutation is not what the contract says. That is a CONTRACT CHANGES entry."); sys.exit(1)
print("Other failures of this run, if any, need a reason in state.md. Run check.sh again before /gate.")
sys.exit(0)
PY
