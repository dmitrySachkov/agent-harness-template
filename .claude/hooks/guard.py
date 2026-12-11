#!/usr/bin/env python3
"""PreToolUse guard: hard stops that must not depend on the model remembering a rule.

Usage (from .claude/settings.json):
  guard.py bash   -> blocks dangerous Bash commands (deploy, release, publish, migrations, ...)
                     and attempts to approve a contract from the agent's shell
  guard.py path   -> blocks Edit/Write on protected files, and on project code while there is
                     no valid human approval (Gate 1)

Gate 1 (path mode). Project code is writable only when one of these holds:
  - the active task (tasks/.active) has tasks/<id>/APPROVED whose sha256 matches contract.md,
    and the task has no receipt.md yet;
  - a quick approval (tasks/.quick) is unexpired and still has file budget.
Both are written by scripts/approve.sh, which only the human runs. Always writable: tasks/**
(except an approved contract.md, which is frozen) and the ungated paths (docs/** by default).
Switch: `require_approval: false` in harness.yml turns Gate 1 enforcement off.

Scope (path mode, optional per task). If the approved contract has a fenced block opened by a line
```scope with lines `ID: glob, glob`, project files outside those globs cannot be edited. The block
is part of the hashed contract, so the allow-list is the one the human approved. While
tasks/<id>/.package names one of the IDs, only that package's globs are open: the orchestrator
writes that file before it starts a worker. A contract without the block is not scope-checked.

Exit code 2 blocks the tool call and shows the message on stderr to the agent.
Anything unexpected fails open only for malformed input; a matched rule always blocks.
"""
import calendar
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time

# Built-in hard stops: (regex, human-readable reason). Matched against the whole command.
BASH_RULES = [
    (r"\bfastlane\b", "fastlane (deploy/release tooling). Run builds via scripts/check.sh instead"),
    (r"\bxcrun\s+(altool|notarytool|stapler)\b", "App Store / notarization upload"),
    (r"\bxcodebuild\b.*-exportArchive\b", "archive export for distribution"),
    (r"\b(npm|yarn|pnpm)\s+publish\b", "package publishing"),
    (r"\bpod\s+trunk\s+push\b", "CocoaPods publishing"),
    (r"\bdocker\s+push\b", "image push"),
    (r"\bgh\s+release\b", "release creation"),
    (r"\bkubectl\s+(apply|delete|rollout|replace|patch)\b", "cluster change"),
    (r"\bhelm\s+(install|upgrade|uninstall)\b", "cluster change"),
    (r"\bterraform\s+(apply|destroy)\b", "infrastructure change"),
    (r"\bsupabase\s+db\s+(push|reset)\b", "database migration"),
    (r"\b(prisma|drizzle-kit|knex|sequelize|sequelize-cli|typeorm|alembic|flyway|liquibase)\b.*\b(migrate|upgrade|push|deploy)\b", "database migration"),
    (r"\b(rake|rails)\s+db:(migrate|rollback|reset|drop)\b", "database migration"),
    (r"\bmanage\.py\s+(migrate|flush)\b", "database migration"),
    (r"\bgit\s+push\b.*(--force|\s-f\b)", "force push"),
    (r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?[a-zA-Z]*\s+(/|~|\$HOME)(\s|$)", "destructive delete"),
]

# Gate 1: approving is human-only. Pattern-level, like the rules above: it stops the agent
# from approving by accident or by habit, it is not a defense against deliberate obfuscation.
# A command that only reads (see reads_only below) passes these rules: looking at an approval
# file changes nothing, and blocking it only taught the agent to hunt for another route.
# The rules are matched inside one piece of the line at a time (see split_pieces): `ls tasks/x/APPROVED && ./scripts/check.sh`
# is a read followed by a check, not an approval. A here-document written into a file by cat or tee is not matched at all.
# The first rule (the name of the script) has two more exceptions, see names_the_script_as_text: the name inside the
# text a python here-document or an in-place sed puts into a record is a word in a note, not a call.
APPROVE_WORD = r"\bapprove\.sh\b"
APPROVAL_RULES = [
    APPROVE_WORD,
    r"\btasks/\S*APPROVED\b",
    r"\btasks/\.quick\b",
    r"(>|\btee\b|\bcp\b|\bmv\b|\btouch\b|\bln\b).*\bAPPROVED\b",
    # The journal of the human's answers to approve.sh --change: reading is fine, writing is not.
    r"(>|\btee\b|\bcp\b|\bmv\b|\btouch\b|\bln\b|\brm\b|\bsed\s+-\S*i).*\bCHANGE-DECISIONS\b",
]

# The sealed record of a task (tasks/<task>/SEALED): what the critic and the finding-checker answered and that the
# second review ran. .claude/hooks/seal.py and scripts/second-review.sh write it; scripts/lane.sh --sealed decides
# by it whether a script may merge the task. Same level as the rules above: reading is fine, and a command that
# names the file or the sealing script is not the agent's to run.
SEAL_RULES = [
    r"\btasks/\S*SEALED\b",
    r"(>|\btee\b|\bcp\b|\bmv\b|\btouch\b|\bln\b|\brm\b|\bsed\s+-\S*i|\bopen\s*\().*\bSEALED\b",
    r"\bseal\.py\b",
]

# The release (scripts/release.sh moves main up to develop) is the human's. Matched where the script is the command
# of a piece or of a pipeline stage, or is handed to a shell; the name inside a note or a search is not a call.
RELEASE_RULE = r"(?:(?:^|[|;&(])\s*(?:\w+=\S*\s+)*|\b(?:bash|sh|zsh|exec|command|env|nohup|time|source|xargs)\s+(?:-\S+\s+)*|(?:^|\s)\.\s+)(?:\S*/)?release\.sh\b"

# Commands that cannot write a file or start another program, whatever their arguments are.
# Deliberately short: sed, awk, find, sort, git, xargs and every interpreter are absent, because
# each of them can write or execute with the right flag. A command outside this list is judged
# by APPROVAL_RULES as before.
READ_COMMANDS = {
    "cat", "head", "tail", "grep", "egrep", "fgrep", "wc", "ls", "stat", "test", "[", "[[",
    "cmp", "diff", "shasum", "sha256sum", "md5", "md5sum", "echo", "printf", "cd", "pwd", "true",
    "cut", "tr",
}
# sed is a reader in one shape only: `sed -n 12,40p file ...` (print a range). Every other sed can write.
SED_PRINT = re.compile(r"\d+(,\d+)?p")
# A here-document fed to one of these, alone in its piece of the line, is text going into a file, not code.
DATA_SINKS = {"cat", "tee"}
DATA_FILE = re.compile(r"\.(md|txt|log)$")
# The scratchpad of a Claude Code session: /private/tmp/claude-<uid>/<...>/scratchpad/ (helper files of a task).
SCRATCHPAD = re.compile(r"^(?:/private)?/tmp/claude-[^/]+/(?:[^/]+/)+scratchpad/.")
SHELL_WORDS = {"if", "then", "elif", "else", "fi", "!"}

# Seconds within which the same block, coming again right after itself, is called a repeat.
REPEAT_WINDOW = 120


def reads_only(cmd):
    """True when every command of the line is in READ_COMMANDS and nothing is written anywhere.

    Conservative on purpose: a line break, a command substitution, a subshell, a quote that does not
    close, or a redirect to anything but /dev/null (2>&1 is fine) makes the answer False.
    """
    if not cmd.strip() or "\n" in cmd or "\r" in cmd or "`" in cmd or "$(" in cmd:
        return False
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return False
    first, i = True, 0
    while i < len(tokens):
        tok = tokens[i]
        if tok and all(c in "();<>|&" for c in tok):
            if "(" in tok or ")" in tok:
                return False
            if ">" in tok:
                nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
                if not (nxt == "/dev/null" or (tok == ">&" and nxt in ("1", "2"))):
                    return False
                i += 2
                continue
            if "<" in tok:
                i += 2 if tok == "<" else 1
                continue
            first = True
            i += 1
            continue
        if first:
            if tok in SHELL_WORDS:
                i += 1
                continue
            if tok == "sed":
                args, j = [], i + 1
                while j < len(tokens) and not all(c in "();<>|&" for c in tokens[j]):
                    args.append(tokens[j])
                    j += 1
                if not (len(args) >= 2 and args[0] == "-n" and SED_PRINT.fullmatch(args[1])
                        and not any(a.startswith("-") for a in args[2:])):
                    return False
            elif tok not in READ_COMMANDS:
                return False
            first = False
        i += 1
    return True


# Always protected from Edit/Write (globs relative to the repo root, matched case-insensitively).
BUILTIN_PROTECTED = [
    "harness.yml",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/hooks/*",
    ".claude/agents/critic.md",
    ".claude/agents/contract-reviewer.md",
    "scripts/approve.sh",
    "scripts/land.sh",
    "scripts/release.sh",
    "scripts/lane.sh",
    "tasks/*/APPROVED",
    "tasks/*/APPROVED-CHANGES",
    "tasks/*/CHANGE-DECISIONS",
    "tasks/*/SEALED",
    "tasks/.quick",
    "tasks/.guard.log",
    ".env",
    ".env.*",
    "**/.env",
    "**/.env.*",
]

# Writable without an approved contract (besides tasks/**).
BUILTIN_UNGATED = [
    "docs/*",
]


def read_list(cfg_path, key):
    """Read a simple YAML list under a top-level key (no external YAML dependency)."""
    items, active = [], False
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.rstrip("\n")
                if re.match(r"^[A-Za-z_]+:", line):
                    active = line.startswith(key + ":")
                    continue
                if active:
                    m = re.match(r"^\s*-\s+(.*?)\s*$", line)
                    if m and not line.lstrip().startswith("#"):
                        val = m.group(1)
                        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                            val = val[1:-1]
                        items.append(val)
    except OSError:
        pass
    return items


def read_scalar(cfg_path, key):
    """Read a top-level `key: value` from a simple YAML file. Empty string if absent."""
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            for raw in fh:
                m = re.match(r"^" + re.escape(key) + r":\s*(.*)$", raw.rstrip("\n"))
                if m:
                    return re.sub(r"\s+#.*$", "", m.group(1)).strip().strip("\"'")
    except OSError:
        pass
    return ""


# What makes a python here-document able to start a program or to leave a script behind. With any of these in it,
# the name of the approval script inside the text is judged as before.
PY_RUNS = re.compile(
    r"subprocess|\b(system|popen\w*|spawn\w*|posix_spawn\w*|exec[lv]\w*|fork\w*|startfile)\b|\bpty\b|pexpect|ctypes"
    r"|__import__|importlib|runpy|multiprocessing|\b(eval|exec|compile|getattr)\s*\(|\bchmod\b|\bshutil\b"
    r"|\bsocket\b|\basyncio\b|\.(sh|bash|zsh|command|py|pl|rb)['\"]\s*[,)]"
)
PY_FLAGS = {"-", "-I", "-u", "-B", "-E", "-s", "-S"}
SED_TEXT_EDIT = re.compile(r"^(\d+|\$|/(?:[^/\\\n]|\\.)*/)?(d|s([/|#,])(?:(?!\3)[^\\\n]|\\.)*\3(?:(?!\3)[^\\\n]|\\.)*\3[gI0-9]*)$")


def names_the_script_as_text(head, bodies):
    """True when the name of the approval script in this piece is text on its way into a record, not a call.

    Two shapes only, both taken from blocks that turned out to be false (audit of 2026-12-08, five in a day):
      python3 - <<'EOF' ... EOF    the name is only inside the here-document, the command is a bare python with
                                   harmless flags and no pipe or redirect, and the text has nothing that can start
                                   a program or write a script (PY_RUNS);
      sed -i '' '/…/d' state.md    an in-place sed with one plain d or s expression, on .md, .txt or .log files only.
    Everything else is judged by the rule as before."""
    if "`" in head or "$(" in head:
        return False
    try:
        lex = shlex.shlex(head, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return False
    if not tokens:
        return False
    in_head = re.search(APPROVE_WORD, head) is not None
    if bodies and not in_head:
        if len(bodies) != 1 or os.path.basename(tokens[0]) not in ("python3", "python"):
            return False
        rest = tokens[1:]
        if "<<" not in rest:
            return False
        k = rest.index("<<")
        if len(rest) != k + 2 or any(t not in PY_FLAGS for t in rest[:k]):
            return False
        body = re.sub(APPROVE_WORD, "", bodies[0])
        return PY_RUNS.search(body) is None
    if bodies or tokens[0] != "sed":
        return False
    args = tokens[1:]
    if any(a and all(c in "();<>|&" for c in a) for a in args):
        return False
    if not args or not re.fullmatch(r"-i\S*|--in-place\S*", args[0]):
        return False
    args = args[1:]
    if args and args[0] == "":  # BSD sed: -i ''
        args = args[1:]
    if len(args) < 2 or not SED_TEXT_EDIT.match(args[0]):
        return False
    files = args[1:]
    return all(not f.startswith("-") and DATA_FILE.search(f) and not re.search(APPROVE_WORD, f) for f in files)


def split_pieces(cmd):
    """Cut a command line into the pieces the shell runs one after another: at ; && || & and line breaks that
    are outside quotes. A pipeline stays one piece. The text of a here-document is taken out of the line and
    returned with the piece that opened it. Returns [(text, [bodies])], or None when the line cannot be read
    with confidence (a quote or a here-document that does not close, a separator between `<<` and its text):
    the caller then judges the whole line as one piece, as before."""
    pieces, buf, bodies, pending, quote, i, n = [], [], [], [], None, 0, len(cmd)

    def flush():
        text = "".join(buf).strip()
        if text or bodies:
            pieces.append((text, list(bodies)))
        del buf[:]
        del bodies[:]

    while i < n:
        c = cmd[i]
        if quote == "'":
            buf.append(c)
            if c == "'":
                quote = None
            i += 1
        elif quote == '"':
            if c == "\\" and i + 1 < n:
                buf.append(cmd[i:i + 2])
                i += 2
                continue
            buf.append(c)
            if c == '"':
                quote = None
            i += 1
        elif c == "\\" and i + 1 < n:
            buf.append(cmd[i:i + 2])
            i += 2
        elif c in "'\"":
            quote = c
            buf.append(c)
            i += 1
        elif c == "\n":
            i += 1
            for delim, strip_tabs in pending:
                body, closed = [], False
                while i < n:
                    end = cmd.find("\n", i)
                    end = n if end < 0 else end
                    line = cmd[i:end]
                    i = min(end + 1, n)
                    if (line.lstrip("\t") if strip_tabs else line) == delim:
                        closed = True
                        break
                    body.append(line)
                if not closed:
                    return None
                bodies.append("\n".join(body))
            del pending[:]
            flush()
        elif cmd.startswith("<<<", i):
            buf.append("<<<")
            i += 3
        elif cmd.startswith("<<", i):
            j = i + 2
            strip_tabs = j < n and cmd[j] == "-"
            j += 1 if strip_tabs else 0
            while j < n and cmd[j] in " \t":
                j += 1
            if j < n and cmd[j] in "'\"":
                k = cmd.find(cmd[j], j + 1)
                if k < 0:
                    return None
                delim, k = cmd[j + 1:k], k + 1
            else:
                k = j
                while k < n and cmd[k] not in " \t\n;&|<>()":
                    k += 1
                delim = cmd[j:k].replace("\\", "")
            if not delim:
                return None
            pending.append((delim, strip_tabs))
            buf.append(cmd[i:k])
            i = k
        elif cmd.startswith("&&", i) or cmd.startswith("||", i) or c == ";" or (
                c == "&" and not (i and cmd[i - 1] == ">") and not cmd.startswith("&>", i)):
            if pending:
                return None
            flush()
            i += 2 if cmd[i:i + 2] in ("&&", "||") else 1
        else:
            buf.append(c)
            i += 1
    if quote or pending:
        return None
    flush()
    return pieces


def judged(cmd):
    """The texts the bash rules look at, one per piece of the line. Each rule is matched inside one piece, so a
    word in one command no longer condemns the command next to it. A here-document stays in the text of its
    piece, except when it only feeds a lone cat or tee that writes .md, .txt or .log files (or prints): then it
    is text on its way into a record, not code."""
    return [text for text, _head, _bodies in judged_pieces(cmd)]


def judged_pieces(cmd):
    """judged(), with the command of each piece and the here-documents it was given: [(text, head, bodies)].
    For a line that cannot be read with confidence: one piece, the whole line, no here-documents."""
    pieces = split_pieces(cmd)
    if pieces is None:
        return [(cmd, cmd, [])]
    out = []
    for text, bodies in pieces:
        head = text
        if bodies:
            try:
                lex = shlex.shlex(text, posix=True, punctuation_chars=True)
                lex.whitespace_split = True
                tokens = list(lex)
            except ValueError:
                tokens = []
            lone_sink = bool(tokens) and tokens[0] in DATA_SINKS and not any(
                t and all(c in "|&;()" for c in t) for t in tokens)
            if lone_sink:
                # ...and only into a text file: a script written this way and run by the next command is code.
                targets, k = [], 1
                while k < len(tokens):
                    t = tokens[k]
                    if t in (">", ">>") and k + 1 < len(tokens):
                        targets.append(tokens[k + 1])
                        k += 2
                    elif t and all(c in "<>&" for c in t):
                        k += 2
                    else:
                        if tokens[0] == "tee" and not t.startswith("-"):
                            targets.append(t)
                        k += 1
                lone_sink = all(DATA_FILE.search(t) for t in targets)
            if not lone_sink:
                text = text + "\n" + "\n".join(bodies)
        out.append((text, head, bodies))
    return out


# Branch model. In a repository that has a `develop` branch: work happens on a task branch (task/<id>) made from
# develop; develop, main and master are moved only by the human, or by the scripts the human runs
# (swarm-worktree.sh finish, night.sh, land.sh, release.sh). So on those three branches the agent does not commit,
# merge, rebase, reset, cherry-pick, revert, apply mail or pull; it never pushes to main or master; and it does not
# force, delete or re-create those branches. A repository without `develop` has not adopted the model: the rule is off.
PROTECTED_BRANCHES = ("main", "master", "develop")
GIT_MOVES = {"commit", "merge", "rebase", "reset", "cherry-pick", "revert", "am", "pull"}
GIT_WRAPPERS = {"env", "command", "nohup", "time", "exec", "sudo", "caffeinate"}
GIT_ANY = re.compile(r"\bgit\b[^|;&\n]*?\b(commit|merge|rebase|reset|cherry-pick|revert|am|pull|push|update-ref)\b")


def git_out(args, cwd):
    try:
        p = subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True, timeout=5)
        return p.stdout.strip() if p.returncode == 0 else ""
    except Exception:
        return ""


def git_calls(text):
    """The git commands of one piece of the line: [(subcommand, its arguments, the -C directory or None)].
    A piece the lexer cannot read, or one that hides a command in $(...) or backticks, is searched as plain text."""
    calls = []
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = None
    if tokens is None or "$(" in text or "`" in text:
        calls += [(m.group(1), [], None) for m in GIT_ANY.finditer(text)]
        if tokens is None:
            return calls
    simple, cur = [], []
    for tok in tokens:
        if tok and all(c in "();<>|&" for c in tok):
            if "|" in tok or "(" in tok or ")" in tok or tok in ("&", "&&", ";"):
                simple.append(cur)
                cur = []
            continue
        cur.append(tok)
    simple.append(cur)
    for words in simple:
        i = 0
        while i < len(words) and (re.match(r"^[A-Za-z_]\w*=", words[i]) or words[i] in GIT_WRAPPERS
                                  or (i and words[i].startswith("-") and words[i - 1] in GIT_WRAPPERS)):
            i += 1
        if i >= len(words):
            continue
        if words[i] in ("bash", "sh", "zsh") and "-c" in words[i + 1:]:
            k = words.index("-c", i + 1)
            if k + 1 < len(words):
                for inner in judged(words[k + 1]):
                    calls += git_calls(inner)
            continue
        if os.path.basename(words[i]) != "git":
            continue
        i += 1
        cdir = None
        while i < len(words) and words[i].startswith("-"):
            if words[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") and i + 1 < len(words):
                if words[i] == "-C":
                    cdir = words[i + 1]
                i += 2
            else:
                i += 1
        if i < len(words):
            calls.append((words[i], words[i + 1:], cdir))
    return calls


def branch_rule(texts, cwd):
    """None, or (what, branch) for the first git command of the line that the branch model forbids."""
    cur = cwd
    for text in texts:
        for sub, args, cdir in git_calls(text):
            where = os.path.normpath(os.path.join(cur, os.path.expanduser(cdir))) if cdir else cur
            if not git_out(["rev-parse", "--verify", "--quiet", "refs/heads/develop"], where):
                continue
            br = git_out(["branch", "--show-current"], where)
            flags = [a for a in args if a.startswith("-")]
            names = [a for a in args if not a.startswith("-")]
            if sub in GIT_MOVES and br in PROTECTED_BRANCHES:
                return "git " + sub, br
            if sub == "push":
                dests = [re.sub(r"^refs/heads/", "", r.split(":")[-1].lstrip("+")) for r in names[1:]]
                if any(d in ("main", "master") for d in dests) or "--all" in flags or "--mirror" in flags or (
                        not dests and br in ("main", "master")):
                    return "git push to main", br
            if sub == "branch" and any(n in PROTECTED_BRANCHES for n in names) and any(
                    f in ("--force", "--delete", "--move") or (not f.startswith("--") and set(f[1:]) & set("fdDmM")) for f in flags):
                return "git branch " + " ".join(flags), br
            if sub in ("switch", "checkout") and any(f in ("-C", "-B") for f in flags) and any(n in PROTECTED_BRANCHES for n in names):
                return "git %s %s" % (sub, " ".join(flags)), br
            if sub == "update-ref" and (not args or any(re.search(r"refs/heads/(main|master|develop)$", a) for a in args)):
                return "git update-ref", br
        # a piece that is only `cd <dir>` moves the next pieces there
        m = re.match(r"^\s*cd\s+(\"[^\"$`]+\"|'[^']+'|[^\s;&|$`\"']+)\s*$", text)
        if m:
            cur = os.path.normpath(os.path.join(cur, os.path.expanduser(m.group(1).strip("\"'"))))
    return None


LOG_CTX = {}  # filled in main(): root, mode, what; for a bash block also rule and hit


def repeats(log_path, mode, why, now):
    """How many times in a row the log ends with this same block (same mode, same reason), each
    no more than REPEAT_WINDOW seconds before the next one. 0 when the last line is another block."""
    try:
        with open(log_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 16384))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return 0
    count, later = 0, now
    for line in reversed(lines):
        try:
            rec = json.loads(line)
            at = calendar.timegm(time.strptime(rec.get("at", ""), "%Y-%m-%dT%H:%M:%SZ"))
        except (ValueError, TypeError, AttributeError):
            break
        if rec.get("mode") != mode or rec.get("why") != why or later - at > REPEAT_WINDOW:
            break
        count, later = count + 1, at
    return count


def block(msg):
    # One line per block in tasks/.guard.log, for the harness audit (scripts/verdicts.sh, /audit).
    # A failed write never changes the verdict.
    again = 0
    try:
        root = LOG_CTX.get("root")
        if root and os.path.isdir(os.path.join(root, "tasks")):
            try:
                with open(os.path.join(root, "tasks", ".active"), encoding="utf-8") as fh:
                    task = fh.read().strip()[:120]
            except OSError:
                task = ""
            rec = {
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "task": task,
                "mode": LOG_CTX.get("mode", ""),
                "what": LOG_CTX.get("what", ""),
                "why": msg[:160],
            }
            # Which rule fired and on what text: "what" is cut at 300 characters and often ends before the match.
            for key in ("rule", "hit"):
                if LOG_CTX.get(key):
                    rec[key] = LOG_CTX[key]
            log_path = os.path.join(root, "tasks", ".guard.log")
            again = repeats(log_path, rec["mode"], rec["why"], time.time())
            if again:
                rec["repeat"] = again + 1
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    if again:
        # The hook cannot stop the agent, it can only answer. The second answer is a different one.
        msg = (
            "REPEAT, attempt %d in a row with the same result. Another attempt, or another way to reach "
            "the same file or command, will be blocked too. STOP now: write in state.md what you need and "
            "why, tell the human, and wait for the answer. The rule that blocked you: %s" % (again + 1, msg)
        )
    sys.stderr.write("BLOCKED by harness: " + msg + "\n")
    sys.exit(2)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def read_scope(contract_path):
    """Work packages from the ```scope block of a contract: [(id, [globs])], in file order."""
    packages, inside = [], False
    try:
        with open(contract_path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not inside:
                    inside = line == "```scope"
                    continue
                if line.startswith("```"):
                    break
                m = re.match(r"^([A-Za-z0-9_-]+):\s*(.+)$", line)
                if m:
                    globs = [g.strip().strip("`\"'") for g in m.group(2).split(",")]
                    globs = [g for g in globs if g]
                    if globs:
                        packages.append((m.group(1), globs))
    except OSError:
        pass
    return packages


def scope_check(root, task, rel):
    """(ok, reason). ok is True when the contract has no scope block or `rel` is inside the open globs."""
    tdir = os.path.join(root, "tasks", task)
    packages = read_scope(os.path.join(tdir, "contract.md"))
    if not packages:
        return True, ""
    try:
        with open(os.path.join(tdir, ".package"), encoding="utf-8") as fh:
            active = fh.read().strip()
    except OSError:
        active = ""
    if active:
        chosen = [(pid, globs) for pid, globs in packages if pid == active]
        if not chosen:
            return False, "tasks/%s/.package names '%s', which is not a package of the approved contract" % (task, active)
        where = "work package %s" % active
    else:
        chosen, where = packages, "the approved scope"
    for _, globs in chosen:
        for pat in globs:
            if fnmatch.fnmatchcase(rel, pat):
                return True, ""
    allowed = ", ".join(g for _, globs in chosen for g in globs)
    return False, "it is outside %s of task %s (open there: %s)" % (where, task, allowed)


def active_task(root):
    try:
        with open(os.path.join(root, "tasks", ".active"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def task_approval(root):
    """Is the active task's contract approved by the human, unchanged since, and unfinished?"""
    task = active_task(root)
    if not task:
        return False, "there is no active task (tasks/.active is empty or missing)"
    if not re.match(r"^[\w.-]+$", task) or task in (".", ".."):
        return False, "tasks/.active does not name a task directory"
    tdir = os.path.join(root, "tasks", task)
    contract = os.path.join(tdir, "contract.md")
    if not os.path.isfile(contract):
        return False, "tasks/%s/contract.md does not exist" % task
    if os.path.exists(os.path.join(tdir, "receipt.md")):
        return False, "task %s already has a receipt, so it is finished" % task
    try:
        with open(os.path.join(tdir, "APPROVED"), encoding="utf-8") as fh:
            stamp = fh.read()
    except OSError:
        return False, "the contract of task %s is not approved" % task
    m = re.search(r"^sha256:\s*([0-9a-f]{64})\s*$", stamp, re.M)
    if not m:
        return False, "tasks/%s/APPROVED is malformed" % task
    try:
        current = sha256_file(contract)
    except OSError:
        return False, "tasks/%s/contract.md cannot be read" % task
    if m.group(1) != current:
        return False, "tasks/%s/contract.md changed after it was approved, so the approval no longer holds" % task
    return True, ""


def quick_approval(root, rel):
    """Quick lane: a human-granted, time-limited budget of N files without a contract."""
    path = os.path.join(root, "tasks", ".quick")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        limit = int(data.get("max_files", 0))
        expires = float(data.get("expires", 0))
        files = list(data.get("files") or [])
    except (OSError, ValueError, TypeError, AttributeError):
        return False, ""
    if time.time() > expires:
        return False, "the quick approval has expired"
    if rel in files:
        return True, ""
    if len(files) >= limit:
        return False, "the quick approval is used up (%d of %d files)" % (len(files), limit)
    files.append(rel)
    data["files"] = files
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except OSError:
        return False, "the quick approval could not be updated"
    return True, ""


def high_risk(cfg, rel):
    """The glob of high_risk_paths (harness.yml) that `rel` matches, or an empty string."""
    for pat in read_list(cfg, "high_risk_paths"):
        if fnmatch.fnmatchcase(rel, pat) or fnmatch.fnmatchcase("/" + rel, pat):
            return pat
    return ""


def named_in_scope(root, task, rel):
    """Is `rel` written out as a full path under '## Scope (in)' of the task's contract? A glob or a folder is not."""
    inside, text = False, []
    try:
        with open(os.path.join(root, "tasks", task, "contract.md"), encoding="utf-8") as fh:
            for raw in fh:
                if raw.startswith("## "):
                    inside = raw.lower().startswith("## scope (in)")
                    continue
                if inside:
                    text.append(raw)
    except OSError:
        return False
    return re.search(r"(?<![\w./-])" + re.escape(rel) + r"(?![\w/-])", "".join(text)) is not None


def gate1(root, cfg, rel):
    """Block edits of project code while no human approval is in force."""
    if read_scalar(cfg, "require_approval").lower() in ("false", "no", "off", "0"):
        return
    parts = rel.split("/")
    if parts[0] == "tasks":
        if len(parts) == 3 and parts[2] == "contract.md" \
                and os.path.exists(os.path.join(root, "tasks", parts[1], "APPROVED")):
            block(
                "%s is approved and frozen. If the contract has to change, describe the change in "
                "state.md and ask the human: they edit it and approve again." % rel
            )
        return
    for pat in BUILTIN_UNGATED + read_list(cfg, "ungated_paths"):
        if fnmatch.fnmatchcase(rel, pat):
            return
    high = high_risk(cfg, rel)
    ok, why = task_approval(root)
    scope_block = False
    if ok:
        ok, why = scope_check(root, active_task(root), rel)
        if ok:
            if high and not named_in_scope(root, active_task(root), rel):
                block(
                    "High-risk path: %s matches '%s' (high_risk_paths in harness.yml) and the approved contract does "
                    "not write its full path under '## Scope (in)'. A folder or a glob there does not count. Stop and "
                    "say so: the human adds the path to the contract and approves again. A quick approval does not "
                    "open high-risk paths." % (rel, high)
                )
            return
        scope_block = True
    if high and not scope_block:
        block(
            "High-risk path: %s matches '%s' (high_risk_paths in harness.yml). It can be edited only inside an "
            "approved task whose contract writes its full path under '## Scope (in)'; a quick approval does not "
            "open it. Now: %s. Stop and ask the human for a contract (/task)." % (rel, high, why)
        )
    ok, quick_why = quick_approval(root, rel)
    if ok:
        return
    if scope_block:
        block(
            "Scope: %s cannot be edited, because %s. The scope is part of the approved contract. If the task "
            "really needs this file, stop and say so: the human widens the contract and approves again, or "
            "grants a quick approval. Do not look for another way to write the file." % (rel, why)
        )
    if quick_why:
        why = why + "; " + quick_why
    block(
        "Gate 1: %s cannot be edited, because %s. Project code stays locked until the human runs "
        "./scripts/approve.sh in their own terminal (or ./scripts/approve.sh --quick for a small "
        "change without a contract). You cannot approve it yourself. Stop and ask the human." % (rel, why)
    )


# Fence (fence-kit, 2026-12-11): a Bash command must not write what Edit/Write may not: the protected paths
# (BUILTIN_PROTECTED + protected_paths in harness.yml) and an approved, frozen contract.md. Before this, `echo x >
# .claude/hooks/guard.py`, `>> harness.yml` and `cp /dev/null .claude/settings.json` passed the bash hook. Like the
# other bash rules this is pattern-level: it reads redirects, the usual file commands and inline interpreter code,
# and stops accidents and habits, not a deliberate obfuscation. Targets outside the project are not judged here.
FENCE_SEPARATORS = {"|", "||", "&", "&&", ";", ";;", "(", ")", "|&"}
FENCE_REDIRECTS = {">", ">>", ">|", "&>", "&>>", "<>"}
FENCE_WRAPPERS = {"sudo", "env", "command", "nohup", "time", "exec", "caffeinate", "xargs", "nice"}
FENCE_EVERY_ARG = {"rm", "unlink", "truncate", "chmod", "chown", "chflags", "shred", "touch", "mv", "tee", "mkfifo"}
FENCE_LAST_ARG = {"cp", "install", "ln", "rsync", "ditto"}
FENCE_IN_PLACE = {"sed", "perl", "ruby"}
FENCE_INTERPRETERS = re.compile(r"^(python[0-9.]*|perl|ruby|node|osascript|swift)$")
FENCE_CODE_WRITES = re.compile(
    r"""\bopen\s*\(\s*(?P<a>[^,()]+)\s*,\s*(?:mode\s*=\s*)?['"][^'"]*[wax+][^'"]*['"]"""
    r"""|(?:\bPath|\bpathlib\.Path)\s*\(\s*(?P<b>[^()]+)\)\s*\.(?:write_text|write_bytes|unlink|touch|rename|replace|chmod)\s*\("""
    r"""|\bos\.(?:remove|unlink|rename|replace|truncate|chmod)\s*\(\s*(?P<c>[^,()]+)"""
    r"""|\bshutil\.\w+\s*\(\s*[^,()]+\s*,\s*(?P<d>[^,()]+)"""
    r"""|\bshutil\.(?:rmtree|move)\s*\(\s*(?P<e>[^,()]+)"""
    r"""|\bFile\.(?:write|delete|open)\s*\(\s*(?P<f>[^,()]+)"""
    r"""|\bfs\.\w+(?:Sync)?\s*\(\s*(?P<g>[^,()]+)""")
FENCE_ASSIGN = re.compile(r"""^\s*(\w+)\s*=\s*((?:['"][^'"\n]*['"]\s*\+?\s*)+)$""", re.M)


def fence_rel(root, word):
    """The repo-relative form of a path written in a command, or None when it is outside the project."""
    w = word
    for var in ("${CLAUDE_PROJECT_DIR}", "$CLAUDE_PROJECT_DIR", "${PWD}", "$PWD"):
        if w.startswith(var):
            w = root + w[len(var):]
    if w.startswith("~"):
        w = os.path.expanduser(w)
    if not w or w.startswith("-") or "$" in w:
        return None
    full = os.path.realpath(w if os.path.isabs(w) else os.path.join(root, w))
    real_root = os.path.realpath(root)
    if full == real_root or not full.startswith(real_root + os.sep):
        return None
    return os.path.relpath(full, real_root).replace(os.sep, "/")


def fence_why(root, cfg, rel):
    """Why writing rel is refused: the protected pattern it matches, or the frozen contract. None if it is fine."""
    low = rel.lower()
    for pat in BUILTIN_PROTECTED + read_list(cfg, "protected_paths"):
        p = pat.lower()
        if fnmatch.fnmatchcase(low, p) or fnmatch.fnmatchcase("/" + low, p):
            return "it is protected (matches '%s')" % pat
    parts = rel.split("/")
    if len(parts) == 3 and parts[0] == "tasks" and parts[2] == "contract.md" \
            and os.path.exists(os.path.join(root, "tasks", parts[1], "APPROVED")):
        return "the contract is approved and frozen"
    return None


def fence_targets(root, head):
    """The paths inside the project that one piece of a command line writes, moves or deletes."""
    try:
        lex = shlex.shlex(head, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        return None
    words, out, cmds, cur = [], [], [], []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in FENCE_REDIRECTS or (t and set(t) <= set("<>&|") and ">" in t):
            if i + 1 < len(tokens) and tokens[i + 1] not in ("1", "2", "&1", "&2", "-"):
                out.append(tokens[i + 1])
            i += 2
            continue
        if t in FENCE_SEPARATORS or (t and set(t) <= set("|&;()")):
            cmds.append(cur)
            cur = []
        elif t and set(t) <= set("<"):
            i += 2
            continue
        else:
            cur.append(t)
        i += 1
    cmds.append(cur)
    for c in cmds:
        while c and (re.match(r"^\w+=", c[0]) or c[0] in FENCE_WRAPPERS or c[0].startswith("-")):
            c = c[1:]
        if not c:
            continue
        name, args = os.path.basename(c[0]), c[1:]
        plain = [a for a in args if not a.startswith("-")]
        if name in FENCE_EVERY_ARG:
            out += plain
        elif name in FENCE_LAST_ARG and plain:
            out.append(plain[-1])
            if name == "rsync" and "--remove-source-files" in args:
                out += plain[:-1]
        elif name in FENCE_IN_PLACE and any(a.startswith("-i") or a.startswith("--in-place") or
                                            (a.startswith("-") and not a.startswith("--") and "i" in a[1:])
                                            for a in args):
            out += plain[1:] if not any(a in ("-e", "-f") for a in args) else plain
        elif name == "dd":
            out += [a[3:] for a in args if a.startswith("of=")]
        elif name == "git" and args and args[0] in ("checkout", "restore", "rm", "mv", "apply"):
            out += [a for a in plain[1:]]
        elif name == "install" or name == "patch":
            out += plain
    found = []
    for w in out:
        if any(ch in w for ch in "*?["):
            import glob as _glob
            hits = _glob.glob(w if os.path.isabs(w) else os.path.join(root, w), recursive=True)
            found += [r for r in (fence_rel(root, h) for h in hits) if r]
            pat = fence_rel(root, w)
            if pat:
                found.append(pat)
            continue
        r = fence_rel(root, w)
        if r:
            found.append(r)
    return found


def fence_names(cfg):
    """Literal names of protected things, for inline interpreter code that builds paths itself."""
    names = set()
    for pat in BUILTIN_PROTECTED + read_list(cfg, "protected_paths"):
        tail = pat.split("/")[-1]
        if tail and not set(tail) & set("*?["):
            names.add(tail)
        elif "/" in pat and not set(pat.split("/")[-2]) & set("*?["):
            names.add(pat.split("/")[-2] + "/")
    return sorted(names)


def fence_word(name):
    """A regex for a protected name standing on its own: `.env` in `os.environ` does not count."""
    return r"(?<![\w.])" + re.escape(name) + (r"" if name.endswith("/") else r"(?![\w])")


def fence_check(root, cfg, text, head, bodies):
    """(target, why) for the first refused write in one piece, or None."""
    targets = fence_targets(root, head)
    if targets is None:  # cannot be read: fall back to a plain pattern on the whole text
        targets = []
        for name in fence_names(cfg):
            if re.search(r"(?:>>?|\btee\b|\bcp\b|\bmv\b|\brm\b|\bsed\s+-i)[^|;&\n]*" + fence_word(name), text):
                return name, "it names a protected file next to a write"
    for rel in targets:
        why = fence_why(root, cfg, rel)
        if not why and os.path.isdir(os.path.join(root, rel)):
            why = fence_why(root, cfg, rel + "/_")  # cp file .claude/hooks/ writes into the folder
        if why:
            return rel, why
        if any(ch in rel for ch in "*?["):
            low = rel.lower()
            for pat in BUILTIN_PROTECTED + read_list(cfg, "protected_paths"):
                if fnmatch.fnmatchcase(pat.lower(), low):
                    return rel, "the pattern covers protected '%s'" % pat
    first = head.split()[0] if head.split() else ""
    if not FENCE_INTERPRETERS.match(os.path.basename(first)):
        return None
    code = "\n".join(bodies) if bodies else head
    known = {k: v for k, v in FENCE_ASSIGN.findall(code)}
    for m in FENCE_CODE_WRITES.finditer(code):
        arg = next(g for g in m.groups() if g).strip()
        arg = known.get(arg, arg)
        lit = re.sub(r"""['"]\s*\+\s*['"]""", "", arg).strip().strip("'\"")
        if not lit or re.search(r"[\s'\"]", lit):
            continue
        rel = fence_rel(root, lit)
        why = fence_why(root, cfg, rel) if rel else None
        if why:
            return rel, "inline code writes it: " + why
        for name in fence_names(cfg):
            if re.search(fence_word(name), lit):
                return lit, "inline code writes a protected name"
    return None


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)  # malformed input: nothing to judge
    tool_input = data.get("tool_input") or {}
    root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    cfg = os.path.join(root, "harness.yml")
    LOG_CTX.update(
        root=os.path.realpath(root),
        mode=mode,
        what=str(tool_input.get("command") or tool_input.get("file_path") or tool_input.get("notebook_path") or "")[:300],
    )

    if mode == "bash":
        cmd = tool_input.get("command", "") or ""
        pieces = judged_pieces(cmd)
        texts = [text for text, _head, _bodies in pieces]

        def note(pattern, text, m):
            LOG_CTX.update(rule=pattern, hit=text[max(0, m.start() - 80):m.start() + 120])

        for text, head, bodies in pieces:
            for pattern in APPROVAL_RULES:
                m = re.search(pattern, text)
                if m:
                    if reads_only(text):
                        break
                    if pattern == APPROVE_WORD and names_the_script_as_text(head, bodies):
                        continue  # the other rules still judge this piece
                    note(pattern, text, m)
                    block(
                        "approving a contract is the human's action (Gate 1). Do not run approve.sh and do "
                        "not create or change approval files. Stop and ask the human to run "
                        "./scripts/approve.sh in their own terminal. (If you were only editing a note that "
                        "mentions the script, make that edit with the Edit tool.)"
                    )
        for text, head, bodies in pieces:
            if reads_only(text):
                continue
            hit = fence_check(root, cfg, text, head, bodies)
            if hit:
                LOG_CTX.update(rule="fence", hit="%s: %s" % hit)
                block(
                    "this command would write %s: %s. Bash may not change what the Edit tool may not: protected "
                    "harness files and an approved contract are changed by the human. Describe the change in state.md "
                    "and ask. Reading them (cat, grep, sed -n) is fine." % hit
                )
        for text in texts:
            for pattern in SEAL_RULES:
                m = re.search(pattern, text)
                if m and not reads_only(text):
                    note(pattern, text, m)
                    block(
                        "tasks/<task>/SEALED is the harness's own record of the critic's verdict and of the second "
                        "review. It is written by the seal hook and by scripts/second-review.sh, never by you: do not "
                        "write, move or delete it and do not run seal.py. Reading it (cat, grep) is fine."
                    )
        for text in texts:
            m = re.search(RELEASE_RULE, text)
            if m and not reads_only(text):
                note(RELEASE_RULE, text, m)
                block(
                    "moving main is the human's action. scripts/release.sh is run by the human in their own terminal; "
                    "list what is ready under APPROVAL NEEDED in the receipt and stop."
                )
        rules = list(BASH_RULES) + [(p, "blocked_commands in harness.yml") for p in read_list(cfg, "blocked_commands")]
        for text in texts:
          for pattern, reason in rules:
            try:
                hit = re.search(pattern, text)
            except re.error:
                continue
            if hit and reads_only(text):
                continue  # a command that only reads cannot deploy: `grep fastlane file` is a search
            if hit:
                note(pattern, text, hit)
                block(
                    f"{reason}. This is a hard stop (deploy / release / migration class). "
                    "Finish the preparation, list it under APPROVAL NEEDED in the receipt, and stop. "
                    "The human runs it."
                )
        hit = branch_rule(texts, data.get("cwd") or root)
        if hit:
            LOG_CTX.update(rule="branch", hit="%s on %s" % hit)
            block(
                "Branch rule: `%s` while the checkout is on `%s`. Work is committed on a task branch (task/<id>, made "
                "from develop); develop and main are moved only by the human or by the scripts the human runs "
                "(swarm-worktree.sh finish, night.sh, land.sh). If you are in the main checkout with a new task, create "
                "its branch first: git switch -c task/<id>. Otherwise stop and tell the human what has to be merged." % hit
            )
    elif mode == "path":
        target = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if not target:
            sys.exit(0)
        abs_target = os.path.realpath(target if os.path.isabs(target) else os.path.join(root, target))
        abs_root = os.path.realpath(root)
        if abs_target.startswith(abs_root + os.sep):
            rel = os.path.relpath(abs_target, abs_root).replace(os.sep, "/")
        else:
            # Two places outside the project are the session's own: its scratchpad (helper files of a task,
            # named as normal by the contract template) and Claude Code's memory for this project,
            # ~/.claude/projects/<root with "/" as "-">/memory/.
            if SCRATCHPAD.match(abs_target):
                sys.exit(0)
            memory = os.path.realpath(
                os.path.expanduser("~/.claude/projects/" + abs_root.replace(os.sep, "-") + "/memory")
            )
            if abs_target.startswith(memory + os.sep):
                sys.exit(0)
            block(f"path outside the project workspace: {target}")
        patterns = BUILTIN_PROTECTED + read_list(cfg, "protected_paths")
        low = rel.lower()
        for pat in patterns:
            p = pat.lower()
            if fnmatch.fnmatchcase(low, p) or fnmatch.fnmatchcase("/" + low, p):
                block(
                    f"{rel} is protected (matches '{pat}'). "
                    "If the change is really needed, describe it in state.md and ask the human to make it."
                )
        gate1(abs_root, cfg, rel)
    sys.exit(0)


if __name__ == "__main__":
    main()
