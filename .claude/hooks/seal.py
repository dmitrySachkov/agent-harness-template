#!/usr/bin/env python3
"""Seal: a record of what the critic and the finding-checker answered, written by the harness, not by the agent.

PostToolUse hook for the subagent tool (registered by the human in .claude/settings.json, matcher "Agent|Task").
When a subagent of type `critic` or `finding-checker` returns, one line is appended to tasks/<active task>/SEALED:
who answered, what the answer was (ACCEPT / REJECT, or the counts of the SUMMARY line), and the fingerprint of the
working tree at that moment (the same work= value scripts/check.sh prints). scripts/second-review.sh adds its own
line through `seal.py note`. scripts/lane.sh --sealed reads the file; guard.py keeps the agent from writing it.

What it proves: the verdict came out of a critic call, on this state of the code. What it does not prove: that the
orchestrator asked the critic an honest question. The first 200 characters of the prompt are kept for the audit.

It never blocks anything: every path ends with exit 0.
"""
import hashlib, json, os, re, subprocess, sys, time

WATCHED = {"critic", "finding-checker"}


def work_of(root):
    """The work= fingerprint of scripts/check.sh: shasum of `shasum` lines of every file outside tasks/."""
    try:
        names = subprocess.run(["git", "ls-files", "-z", "-co", "--exclude-standard", "--", ".", ":!tasks"],
                               cwd=root, capture_output=True).stdout.split(b"\0")
    except OSError:
        return "n/a"
    lines = []
    for n in names:
        if not n:
            continue
        try:
            with open(os.path.join(os.fsencode(root), n), "rb") as fh:
                lines.append(hashlib.sha1(fh.read()).hexdigest().encode() + b"  " + n + b"\n")
        except OSError:
            continue  # deleted but still listed: shasum skips it too
    return hashlib.sha1(b"".join(lines)).hexdigest()[:12] if lines else "n/a"


def text_of(x):
    if isinstance(x, str):
        return x
    if isinstance(x, list):
        return "\n".join(text_of(i) for i in x)
    if isinstance(x, dict):
        for key in ("text", "content", "result", "output"):
            if key in x:
                return text_of(x[key])
    return ""


def append(root, rec):
    try:
        task = open(os.path.join(root, "tasks", ".active"), encoding="utf-8").read().strip()
    except OSError:
        return
    folder = os.path.join(root, "tasks", task)
    if not task or "/" in task or not os.path.isdir(folder):
        return
    rec = dict({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "work": work_of(root)}, **rec)
    with open(os.path.join(folder, "SEALED"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "note":
        # seal.py note second-review status=done bugs=2   (called by scripts/second-review.sh, cwd = project root)
        rec = {"who": sys.argv[2]}
        for kv in sys.argv[3:]:
            k, _, v = kv.partition("=")
            rec[k] = int(v) if v.isdigit() else v
        task = os.environ.get("SEAL_TASK", "")
        root = os.getcwd()
        if task:  # a named task instead of tasks/.active
            folder = os.path.join(root, "tasks", task)
            if os.path.isdir(folder):
                rec = dict({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "work": work_of(root)}, **rec)
                with open(os.path.join(folder, "SEALED"), "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        else:
            append(root, rec)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "work":
        print(work_of(os.getcwd()))
        return
    data = json.load(sys.stdin)
    if data.get("tool_name") not in ("Agent", "Task"):
        return
    tin = data.get("tool_input") or {}
    who = str(tin.get("subagent_type") or "")
    if who not in WATCHED:
        return
    root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    text = text_of(data.get("tool_response"))
    rec = {"who": who, "answer_sha": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
           "asked": re.sub(r"\s+", " ", str(tin.get("prompt") or ""))[:200]}
    if who == "critic":
        m = re.search(r"^\W*VERDICT:\s*\**\s*(ACCEPT|REJECT)\b", text, re.M)
        rec["verdict"] = m.group(1) if m else "NONE"
    else:
        m = re.search(r"^\W*SUMMARY:\s*confirmed (\d+), refuted (\d+), unclear (\d+)", text, re.M)
        if m:
            rec.update(confirmed=int(m.group(1)), refuted=int(m.group(2)), unclear=int(m.group(3)))
        else:
            rec["summary"] = "NONE"
    append(root, rec)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
