#!/usr/bin/env bash
# Evidence matcher. For every acceptance item of a task contract it lists the tests the contract names
# (in backticks, like `testHeaderLines` or `HeaderTests.testHeaderLines`) and says where each one passed in
# checks.log, and whether that proof is for the code the LAST run was made on. Read-only: it writes nothing.
# Usage: scripts/evidence.sh [task-dir-name]     default: the task named in tasks/.active
# Exit 0: every named test has a passing line on the current build. Exit 1: a named test is MISSING, FAILED or
# has proof only from an OLDER build, or the log cannot decide, or a `$ ...xcodebuild...` command logged under the last
# run (outside `# red run`, after the last `# WITHDRAWN`) ended with a non-zero `exit N` (RUNS PROBLEM). Exit 2: usage error.
# How "current build" works: check.sh starts a run with `# check run <time> full=<n> head=<rev> work=<fingerprint>`.
# A result line counts as current when it sits in a run (the run header up to the next header, appended greps and
# red runs included) whose work= equals the work= of the last run. Of the current lines the LAST one decides, so a
# red run followed by the green run ends as passed. A pass seen only under another work= is OLDER BUILD: the code
# changed after it, so it proves nothing about the current code.
# Unreal Automation: when checks.log has `ue-unit: test <Full.Path> <State>` lines (scripts/ue-unit.sh), a contract
# name like `Supply.Commands` is matched against the end of the full path. A test the runner did not print is PARTIAL.
# Swift Testing: it also reads `Test case 'Suite/name()' passed|failed|skipped` (xcodebuild) and
# `Test name() passed|failed after ...` (swift test). There a test needs no `test` prefix, so a name in backticks
# (`name()`, `Suite.name`, `Suite/name()`, or a bare `longDescriptiveName` of three words or more) counts as a named
# test only when it is a Swift Testing test this project knows: one seen in checks.log or a function under `@Test` in
# the sources. A short bare word (`start`, `coveredThemes`) is not taken as a test: write it as `Suite.start` or `start()`. `swift test` lines carry no suite,
# so there a `Suite.name` is matched by the name alone. A skipped test proves nothing. A suite named alone is listed
# (SUITE, how many of its tests passed), never judged.
# Limits, on purpose: it reads the result lines above and nothing else; it does not
# judge proofs that are a command, a measure or a manual result (listed BY HAND); PASS means only that the named
# tests passed. check.sh appends the per-test lines of each step's full output to checks.log ("### per-test results").
# Manual acceptance: if the task has acceptance-cases.md, every case line ("- M1.4 ... Ответ: да") is read from THAT
# file. No answer, a placeholder, or an answer that is not "да"/"yes" is a PROBLEM, whatever state.md records.
# A case that asks for a value ("Ответ (сколько секунд): 2с") is printed as VALUE and not judged.
# Scope: paths changed since the BASELINE hash in state.md (plus untracked ones) are matched against the globs in
# backticks under "must not change" in the contract and listed as SCOPE TOUCHED. Listed, not judged; no effect on exit.
set -u
cd "$(dirname "$0")/.." || exit 2
ARG="${1:-}"
if [ -z "$ARG" ]; then
  [ -f tasks/.active ] || { echo "evidence.sh: no task named and tasks/.active is missing" >&2; exit 2; }
  ARG="$(head -1 tasks/.active | tr -d '[:space:]')"
fi
ARG="${ARG#tasks/}"; ARG="${ARG%/}"
T="tasks/$ARG"
[ -f "$T/contract.md" ] || { echo "evidence.sh: $T/contract.md not found" >&2; exit 2; }
[ -f "$T/checks.log" ] || { echo "evidence.sh: $T/checks.log not found: run ./scripts/check.sh --full first" >&2; exit 1; }

python3 - "$T" <<'PY'
import re, subprocess, sys

t = sys.argv[1]
contract = open(f"{t}/contract.md", encoding="utf-8").read().splitlines()
log = open(f"{t}/checks.log", encoding="utf-8", errors="replace").read().splitlines()

# runs: header line index -> work fingerprint
hdr = [(i, (re.search(r"work=(\S+)", l) or [None, "n/a"])[1]) for i, l in enumerate(log) if l.startswith("# check run")]
if not hdr:
    print(f"evidence.sh: {t}/checks.log has no '# check run' section")
    sys.exit(1)
last_i, last_work = hdr[-1]
print(f"evidence.sh: {t}")
print(f"last run: {log[last_i].strip()} (log line {last_i + 1})")

def run_of(lineno):  # index into hdr of the run that line belongs to, or None before the first run
    k = None
    for n, (i, _) in enumerate(hdr):
        if i <= lineno:
            k = n
        else:
            break
    return k

def current(k):
    return k is not None and (last_work == "n/a" or hdr[k][1] == last_work)

pat = re.compile(r"Test Case '-\[(?:\S+\.)?(\w+) (\w+)\]' (passed|failed)")
# Swift Testing under xcodebuild: Test case 'Suite/name(arg:)' passed on 'device' (0.1 seconds)
st_pat = re.compile(r"Test case '(?:[^'/]+/)*?(\w+)/(\w+)\([^']*\)' (passed|failed|skipped)")
# Swift Testing under `swift test`: Test name(_:) with 2 test cases passed after 0.1 seconds.   (no suite in the line)
spm_pat = re.compile(r"(?:^|\s)Test (\w+)\([^)]*\)(?: with \d+ test cases?)? (passed|failed|skipped)\b")
res = []  # (lineno, class or None, test, status, run index)
st_names = set()  # Swift Testing test names seen in the log
st_suites = {}  # suite -> [(lineno, status, run index)]
for i, l in enumerate(log):
    m = pat.search(l)
    if m:
        res.append((i, m.group(1), m.group(2), m.group(3), run_of(i)))
        continue
    m = st_pat.search(l)
    if m:
        res.append((i, m.group(1), m.group(2), m.group(3), run_of(i)))
        st_names.add(m.group(2))
        st_suites.setdefault(m.group(1), []).append((i, m.group(3), run_of(i)))
        continue
    m = spm_pat.search(l)
    if m:
        res.append((i, None, m.group(1), m.group(2), run_of(i)))
        st_names.add(m.group(1))
undecided = not res

def swift_tests(rev=None):
    """Names of the functions under @Test in the Swift sources (of a revision, or of the working tree)."""
    cmd = ["git", "grep", "-h", "-A6", "-e", "@Test"] + ([rev] if rev else ["--untracked"]) + ["--", "*.swift"]
    try:
        p = subprocess.run(cmd, capture_output=True)
    except OSError:
        return set()
    text = p.stdout.decode("utf-8", "replace")
    return set(m.group(1) for m in re.finditer(r"@Test\b(?:(?!@Test\b).){0,400}?\bfunc\s+(\w+)\s*[(<]", text, re.S))

st_known = st_names | swift_tests()
# Unreal Automation, as scripts/ue-unit.sh prints it: "ue-unit: test <Full.Test.Path> <State>". The script prints only
# the first 10 tests of a run and then "N more tests not printed", so a test that is not in the log may still have run.
ue_pat = re.compile(r"ue-unit: test (\S+) (\S+)\s*$")
ue_res = []  # (lineno, full path, state, run index)
ue_cut = set()  # runs that say some tests were not printed
for i, l in enumerate(log):
    m = ue_pat.search(l)
    if m:
        ue_res.append((i, m.group(1), m.group(2), run_of(i)))
    elif re.search(r"ue-unit: \d+ more tests not printed", l):
        ue_cut.add(run_of(i))
ue_name = re.compile(r"[A-Z]\w*(?:\.[A-Z]\w*)+")

def judge_ue(name):
    hits = [r for r in ue_res if r[1] == name or r[1].endswith("." + name)]
    now = [r for r in hits if current(r[3])]
    if now:
        r = max(now, key=lambda x: x[0])
        if r[2] == "Success":
            return "ok", f"Success (checks.log:{r[0] + 1})"
        return "bad", f"{r[2]} in the current build (checks.log:{r[0] + 1})"
    if any(current(k) for k in ue_cut):
        return "unk", "NOT PRINTED: ue-unit.sh prints only the first 10 tests of a run, check this one by hand"
    if hits:
        r = max(hits, key=lambda x: x[0])
        return "bad", f"OLDER BUILD: {r[2]} at checks.log:{r[0] + 1}, not in a run on the current build"
    return "bad", "MISSING: no ue-unit test line in checks.log"

items, cur, inside = [], None, False
for l in contract:
    if l.startswith("## "):
        inside = l.lower().startswith("## acceptance")
        cur = None
        continue
    if not inside:
        continue
    m = re.match(r"^- \[[ xX]\]\s*(\S+)", l)
    if m:
        cur = [m.group(1).rstrip(".,:;"), l]
        items.append(cur)
    elif cur and l.strip() and not l.startswith("- ") and not l.startswith("#"):
        cur[1] += " " + l.strip()

name_pat = re.compile(r"(?:(\w+)\.)?(test[A-Z0-9_]\w*)(?:\(\))?")
st_name = re.compile(r"(?:(\w+)[./])?(\w+)(?:\([^)]*\))?")

def judge(cls, name):
    hits = [r for r in res if r[2] == name and (cls is None or r[1] is None or r[1] == cls)]
    if undecided:
        return "bad", "UNDECIDED: no test result lines in checks.log"
    now = [r for r in hits if current(r[4])]
    if now:
        r = max(now, key=lambda x: x[0])
        if r[3] == "passed":
            return "ok", f"passed (checks.log:{r[0] + 1})"
        if r[3] == "skipped":
            return "bad", f"SKIPPED in the current build (checks.log:{r[0] + 1}): a skipped test proves nothing"
        return "bad", f"FAILED in the current build (checks.log:{r[0] + 1})"
    if hits:
        r = max(hits, key=lambda x: x[0])
        w = hdr[r[4]][1] if r[4] is not None else "?"
        return "bad", f"OLDER BUILD: {r[3]} at checks.log:{r[0] + 1} under work={w}, the last run is work={last_work}"
    return "bad", "MISSING: no result line in checks.log"

tested = by_hand = bad_items = 0
out = []
for iid, text in items:
    names, suites = [], []
    for span in re.findall(r"`([^`]+)`", text):
        m = name_pat.fullmatch(span.strip())
        s = None if m else st_name.fullmatch(span.strip())
        # a short bare word (`start`, `coveredThemes`) is too often something else: it needs `Suite.` or `()`
        if s and s.group(2) in st_known and (s.group(1) or "(" in span or len(re.findall(r"[a-z0-9][A-Z]", s.group(2))) >= 2):
            m = s
        elif s and not s.group(1) and s.group(2) in st_suites and s.group(2) not in suites:
            suites.append(s.group(2))
        if m and (m.group(1), m.group(2)) not in names:
            names.append((m.group(1), m.group(2)))
        elif not m and ue_res and ue_name.fullmatch(span.strip()) and ("UE", span.strip()) not in names:
            names.append(("UE", span.strip()))
    notes = []
    for su in suites:
        now = [x for x in st_suites[su] if current(x[2])]
        notes.append(f"        SUITE {su}: {sum(1 for x in now if x[1] == 'passed')} passed, {sum(1 for x in now if x[1] == 'failed')} failed, "
                     f"{sum(1 for x in now if x[1] == 'skipped')} skipped on the current build (listed, not judged)")
    if not names:
        by_hand += 1
        out.append(f"{iid:<5} BY HAND  no named test: a command, a measure or a manual result, check it yourself")
        out.extend(notes)
        continue
    tested += 1
    verdicts = [(judge_ue(n) if c == "UE" else judge(c, n)) for c, n in names]
    nbad = sum(1 for v, _ in verdicts if v == "bad")
    nunk = sum(1 for v, _ in verdicts if v == "unk")
    if nbad:
        bad_items += 1
        out.append(f"{iid:<5} PROBLEM  {len(names) - nbad - nunk} of {len(names)} named tests proven on the current build")
    elif nunk:
        out.append(f"{iid:<5} PARTIAL  {len(names) - nunk} of {len(names)} named tests seen passing; {nunk} not printed by the runner, check by hand")
    else:
        out.append(f"{iid:<5} PASS     {len(names)} named test(s) passed on the current build")
    for (c, n), (v, why) in zip(names, verdicts):
        out.append(f"        {n}: {why}")
    out.extend(notes)

# Every test command logged under the last run must have ended with 0. Red runs and what a later WITHDRAWN line
# takes back are not judged. Reads only commands logged as `$ command` followed by `exit N` (tasks/lessons.md, 2026-11-24).
since = max([last_i] + [i for i, l in enumerate(log) if i > last_i and l.startswith("# WITHDRAWN")])
broken, command, red = [], None, False
for i in range(since + 1, len(log)):
    l = log[i]
    if l.startswith("# "):
        red = l.startswith("# red run")
    elif l.startswith("$ "):
        command = l
    elif re.match(r"exit [1-9]", l) and command and "xcodebuild" in command and not red:
        broken.append(f"        checks.log:{i + 1} {l}: {command[:90]}")
if broken:
    out.append(f"RUNS  PROBLEM  {len(broken)} test command(s) under the last run ended with a non-zero exit")
    out.extend(broken)

print("\n".join(out))
print(f"summary: {len(items)} item(s); {tested} with named tests ({tested - bad_items} proven, {bad_items} not); {by_hand} by hand")
print("PASS means only that the named tests passed; commands and measures in the same item are not judged here.")

# Manual acceptance: the human's answers, read from acceptance-cases.md and from nowhere else.
import os
man_bad = 0
mpath = f"{t}/acceptance-cases.md"
if os.path.exists(mpath):
    cases, cur = [], None  # [id, first line number, text]
    for n, l in enumerate(open(mpath, encoding="utf-8", errors="replace").read().splitlines(), 1):
        m = re.match(r"^\s*[-*]\s+\**(M\d+(?:\.\d+)*)\b", l)
        if m:
            cur = [m.group(1), n, l]
            cases.append(cur)
        elif l.startswith("#") or not l.strip():
            cur = None
        elif cur:
            cur[2] += " " + l.strip()
    yes = 0
    for cid, n, text in cases:
        marks = list(re.finditer(r"(?:Ответ|Answer)\**\s*(\([^)]*\))?\s*:", text))
        ans = text[marks[-1].end():].strip() if marks else ""
        word = re.sub(r"[\s_*`.…]+", " ", ans).strip().lower()
        word = re.sub(r"^[«»\"'“”„‚‘’(\[]+\s*", "", word)  # «да, есть текст» is a yes
        if not word or "/" in word[:24]:
            man_bad += 1
            print(f"{cid:<5} PROBLEM  manual case has no answer ({mpath}:{n}); state.md cannot stand in for it")
        elif marks[-1].group(1):  # "Ответ (сколько секунд): ..." asks for a value, not for a yes
            yes += 1
            print(f"{cid:<5} VALUE    read it against the contract yourself ({mpath}:{n}): {ans[:90]}")
        elif re.match(r"(да|yes)(?![\w-])", word):
            yes += 1
        else:
            man_bad += 1
            print(f"{cid:<5} PROBLEM  manual answer is not yes ({mpath}:{n}): {ans[:90]}")
    print(f"manual: {len(cases)} case(s) in acceptance-cases.md; {yes} answered yes or with a value, {man_bad} without")
    if man_bad:
        print("A case without a yes is not met. Only the human changes an answer, in acceptance-cases.md; an accepted deviation needs a CONTRACT CHANGES entry.")

# Scope: the paths this task changed, against the globs of "## Out of scope / must not change". It lists, it does
# not judge: a contract may name an exception in prose, and this check cannot read prose. Exit code is not affected.
import fnmatch, subprocess
def _git(*a):
    try:
        # errors="replace": a diff from an old BASELINE can reach a file that is not UTF-8 (tasks/lessons.md, 2026-11-24)
        r = subprocess.run(["git"] + list(a), capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None
    return r.stdout.splitlines() if r.returncode == 0 else None
base = None
if os.path.exists(f"{t}/state.md"):
    for l in open(f"{t}/state.md", encoding="utf-8", errors="replace").read().splitlines():
        if "rev-parse" in l and "HEAD" in l:
            m = re.search(r"\b([0-9a-f]{7,40})\b", l.split("HEAD", 1)[1])
            base = m.group(1) if m else None
            break
globs, inside = [], False
for l in contract:
    if l.startswith("## "):
        inside = "must not change" in l.lower() or l.lower().startswith("## out of scope")
        continue
    if inside:
        for span in re.findall(r"`([^`]+)`", l):
            span = span.strip()
            if " " in span or "(" in span or span in globs:
                continue
            if "/" in span or "*" in span or re.search(r"\.\w{1,10}$", span):
                globs.append(span)
def _hit(path, g):
    g = g.rstrip("/")
    forms = [g, g + "/*"]
    if g.startswith("**/"):
        forms += [g[3:], g[3:] + "/*"]
    if any(fnmatch.fnmatchcase(path, f) for f in forms):
        return True
    return "/" not in g and any(fnmatch.fnmatchcase(part, g) for part in path.split("/"))
rev = os.environ.get("EVIDENCE_REV", "")  # for audits of a closed task: compare baseline..REV instead of the working tree
if not base:
    print("scope: NOT CHECKED, no baseline hash under BASELINE in state.md")
elif not globs:
    print("scope: NOT CHECKED, no path or glob in backticks under 'must not change' in the contract")
else:
    changed = _git("diff", "--name-status", "--no-renames", base, rev) if rev else _git("diff", "--name-status", "--no-renames", base)
    extra = [] if rev else _git("ls-files", "--others", "--exclude-standard")
    if changed is None or extra is None:
        print(f"scope: NOT CHECKED, git could not compare with baseline {base}")
    else:
        kind = {}  # path -> A (new), M (edited), D (deleted)
        for l in changed:
            f = l.split("\t")
            if len(f) == 2:
                kind[f[1]] = f[0][:1]
        for p in extra:
            if p:
                kind[p] = "A"
        paths = sorted(p for p in kind if not p.startswith(t + "/"))
        word = {"A": "SCOPE NEW    ", "D": "SCOPE DELETED", "M": "SCOPE TOUCHED"}
        seen, lines = set(), []
        for p in paths:
            for g in globs:
                if _hit(p, g):
                    seen.add(p)
                    lines.append(f"{word.get(kind[p], 'SCOPE TOUCHED')}  {p}   matches `{g}`")
                    break
        old = sum(1 for p in seen if kind[p] != "A")
        print(f"scope: baseline {base}{' .. ' + rev if rev else ' .. working tree'}; {len(paths)} path(s) changed outside the task folder; {len(globs)} glob(s) under 'must not change'; {old} existing file(s) touched or deleted, {len(seen) - old} new file(s) under a frozen glob")
        if lines:
            print("\n".join(lines))
            print("Every TOUCHED or DELETED path needs an exception the contract names, or an accepted CONTRACT CHANGES entry; without one it is a violation. NEW is a file created under a frozen glob: usually allowed, say where the contract allows it. Exceptions written in prose are not read here: check each line yourself.")

# High-risk paths (high_risk_paths in harness.yml): which of them this task changed. The hook enforces the rule
# (full path under Scope (in), no quick approval); this is the list for HIGH PATH TOUCHED in the receipt.
hr, act = [], False
try:
    for l in open("harness.yml", encoding="utf-8"):
        if re.match(r"^[A-Za-z_]+:", l):
            act = l.startswith("high_risk_paths:")
            continue
        m = re.match(r"^\s*-\s+(.*?)\s*$", l)
        if act and m and not l.lstrip().startswith("#"):
            hr.append(m.group(1).strip("\"'"))
except OSError:
    pass
if hr and base:
    ch = _git("diff", "--name-only", "--no-renames", base, rev) if rev else _git("diff", "--name-only", "--no-renames", base)
    ex = [] if rev else _git("ls-files", "--others", "--exclude-standard")
    if ch is not None:
        touched = sorted(set(p for p in ch + (ex or []) if p and any(fnmatch.fnmatchcase(p, g) or fnmatch.fnmatchcase("/" + p, g) for g in hr)))
        print(f"high-risk paths: {len(hr)} glob(s) in harness.yml; {len(touched)} matching file(s) changed by this task")
        for p in touched:
            print(f"HIGH RISK TOUCHED  {p}")
        if touched:
            print("Copy every HIGH RISK TOUCHED line to HIGH PATH TOUCHED in the receipt, with the line of Scope (in) that names the file.")

# Contract changes: an entry of "## CONTRACT CHANGES" in state.md counts only when the human accepted it
# with scripts/approve.sh --change (its sha256 is then in APPROVED-CHANGES, a file the agent cannot write).
import hashlib

def change_entries(path):
    """Entries of '## CONTRACT CHANGES' in state.md: one per list item, continuation lines joined; 'none' skipped."""
    out, cur, inside, comment = [], None, False, False
    for l in open(path, encoding="utf-8", errors="replace").read().splitlines():
        if l.startswith("## "):
            inside = l.strip().upper().startswith("## CONTRACT CHANGES")
            cur = None
            continue
        if not inside:
            continue
        if "<!--" in l:
            comment = True
        if comment:
            if "-->" in l:
                comment = False
            continue
        if re.match(r"^[-*]\s+\S", l):
            cur = [l.strip()]
            out.append(cur)
        elif l.strip() and cur is not None:
            cur.append(l.strip())
        else:
            cur = None
    texts = [re.sub(r"\s+", " ", " ".join(e)).strip() for e in out]
    return [x for x in texts if not re.match(r"^[-*]\s+(none|нет)\W*$", x, re.I)]

def change_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

# Every answer the human gave to approve.sh --change is in CHANGE-DECISIONS (the agent cannot write it).
ch_said = {}
if os.path.exists(f"{t}/CHANGE-DECISIONS"):
    for m in re.finditer(r"^sha256:\s*([0-9a-f]{64})\s+at:\s*(\S+)\s+answer:\s*(\S+)\s*(.*)$",
                         open(f"{t}/CHANGE-DECISIONS", encoding="utf-8", errors="replace").read(), re.M):
        ch_said[m.group(1)] = (m.group(3), m.group(2), m.group(4))  # the last answer wins
ch_now = set()
ch_bad = 0
spath = f"{t}/state.md"
if os.path.exists(spath):
    entries = change_entries(spath)
    if entries:
        have = set()
        if os.path.exists(f"{t}/APPROVED-CHANGES"):
            have = set(re.findall(r"^sha256:\s*([0-9a-f]{64})", open(f"{t}/APPROVED-CHANGES", encoding="utf-8").read(), re.M))
        for e in entries:
            ch_now.add(change_hash(e))
            if change_hash(e) in have:
                print(f"CHANGE ACCEPTED  {e[:100]}")
            elif ch_said.get(change_hash(e), ("",))[0] == "refused":
                ch_bad += 1
                print(f"CHANGE PROBLEM   REFUSED by the human at {ch_said[change_hash(e)][1]}: {e[:100]}")
            else:
                ch_bad += 1
                print(f"CHANGE PROBLEM   not accepted by the human: {e[:100]}")
        print(f"contract changes: {len(entries)} entr(ies) in state.md; {len(entries) - ch_bad} accepted, {ch_bad} not")
        if ch_bad:
            print("A change is accepted only by ./scripts/approve.sh --change in the human's own terminal. Words in the chat do not count: ask the human, and do not start the critic. An accepted entry must not be edited (the edit voids it): add a new entry.")

# A refused text that is no longer in state.md was reworded or withdrawn. Information for the critic and
# the receipt, not a PROBLEM: the entry that replaced it is judged by the lines above.
ch_gone = [(v[1], v[2]) for h, v in ch_said.items() if v[0] == "refused" and h not in ch_now]
for at, text in sorted(ch_gone):
    print(f"CHANGE REFUSED EARLIER  {at}  {text}  (this text is not in state.md now: reworded or withdrawn)")
if ch_gone:
    print("Copy every CHANGE REFUSED EARLIER line to the receipt, next to the entry that replaced it, if any.")

# Removed tests: a test function that was in the baseline and is gone now (not moved to another file, not
# re-added) must be named in the contract or in an entry under CONTRACT CHANGES. Otherwise it is a PROBLEM.
rm_bad = 0
removed = []
if base:
    d = _git("diff", "--no-renames", "-U0", base, rev) if rev else _git("diff", "--no-renames", "-U0", base)
    if d is not None:
        tpat = re.compile(r"\b(?:func\s+(test\w+)\s*\(|def\s+(test_\w+)\s*\()")
        gone, came, cur_file, in_tasks = {}, set(), "", False
        for l in d:
            if l.startswith("diff --git "):
                # task records (lessons, logs) quote diffs as evidence; they are not test sources
                in_tasks = l.startswith("diff --git a/tasks/")
            if l.startswith("--- a/"):
                cur_file = l[6:]
            if l.startswith("+++ ") or l.startswith("--- "):
                continue
            m = tpat.search(l[1:]) if l[:1] in ("+", "-") and not in_tasks else None
            if m:
                name = m.group(1) or m.group(2)
                if l[0] == "-":
                    gone.setdefault(name, cur_file)
                else:
                    came.add(name)
        if not rev:  # a test moved into a file git does not track yet is not removed
            for p in _git("ls-files", "--others", "--exclude-standard") or []:
                if p.startswith("tasks/"):  # task records quote diffs as evidence; they are not test sources
                    continue
                try:
                    for m in tpat.finditer(open(p, encoding="utf-8", errors="replace").read()):
                        came.add(m.group(1) or m.group(2))
                except OSError:
                    pass
        removed = sorted(n for n in gone if n not in came)
        if removed:
            ctext = "\n".join(contract)
            chtext = " ".join(change_entries(spath)) if os.path.exists(spath) else ""
            for n in removed:
                if re.search(r"\b%s\b" % re.escape(n), chtext):
                    print(f"TEST REMOVED          {n} ({gone[n]}): recorded under CONTRACT CHANGES")
                elif re.search(r"\b%s\b" % re.escape(n), ctext):
                    print(f"TEST REMOVED          {n} ({gone[n]}): named in the contract")
                else:
                    rm_bad += 1
                    print(f"TEST REMOVED PROBLEM  {n} ({gone[n]}): not named in the contract and not under CONTRACT CHANGES")
            print(f"removed tests: {len(removed)}; {rm_bad} without a record")
            if rm_bad:
                print("A removed or renamed test needs an entry under CONTRACT CHANGES (the item, what the contract says, what replaces the test), accepted by the human.")
if base:
    # Swift Testing: a function under @Test at the baseline that is under no @Test now (in any file).
    st_gone = sorted((swift_tests(base) - (swift_tests(rev) if rev else swift_tests())) - set(removed))
    if st_gone:
        ctext = "\n".join(contract)
        chtext = " ".join(change_entries(spath)) if os.path.exists(spath) else ""
        st_bad = 0
        for n in st_gone:
            where = (_git("grep", "-l", "-w", n, base, "--", "*.swift") or ["?"])[0].split(":", 1)[-1]
            if re.search(r"\b%s\b" % re.escape(n), chtext):
                print(f"TEST REMOVED          {n} ({where}): recorded under CONTRACT CHANGES")
            elif re.search(r"\b%s\b" % re.escape(n), ctext):
                print(f"TEST REMOVED          {n} ({where}): named in the contract")
            else:
                st_bad += 1
                print(f"TEST REMOVED PROBLEM  {n} ({where}): not named in the contract and not under CONTRACT CHANGES")
        print(f"removed Swift Testing tests: {len(st_gone)}; {st_bad} without a record")
        if st_bad:
            print("A removed or renamed test needs an entry under CONTRACT CHANGES (the item, what the contract says, what replaces the test), accepted by the human.")
        rm_bad += st_bad
sys.exit(1 if bad_items or man_bad or ch_bad or rm_bad or broken or not items else 0)
PY
