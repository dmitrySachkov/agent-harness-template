#!/usr/bin/env python3
"""Seal: a record of what the critic and the finding-checker answered, written by the harness, not by the agent.

Registered by the human in .claude/settings.json for two events (the block is in seal-kit/README.md):
  SubagentStop, matcher "critic|finding-checker"          the answer is the subagent's last message;
  PostToolUse,  matcher "Agent|Task|SubagentHandback"     the answer when the tool call itself returns it, the report
                                                          a subagent hands back through SubagentHandback, and the
                                                          start of the question the critic was asked.
The first live task (2026-12-08) showed that PostToolUse on the subagent tool alone is not enough: the call returned
without the answer. An answer is recorded from whichever event carries it; the same answer seen twice is written once.
When a subagent of type `critic` or `finding-checker` answers, one line is appended to tasks/<active task>/SEALED:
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
    path = os.path.join(folder, "SEALED")
    # The same answer can arrive through two events (SubagentStop and the tool call's own result): write it once.
    same = ("who", "work", "verdict", "confirmed", "refuted", "unclear")
    try:
        last = [json.loads(l) for l in open(path, encoding="utf-8").read().splitlines()[-4:] if l.strip()]
    except (OSError, ValueError):
        last = []
    if any(all(old.get(k) == rec.get(k) for k in same) for old in last):
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def trace(root, data, who, found):
    """One line per call in tasks/.swarm-seal.log (not in git): which event came and what shape it had. No content."""
    try:
        shape = {k: (type(v).__name__ + (":%d" % len(v) if isinstance(v, (str, list, dict)) else "")) for k, v in data.items()}
        resp = data.get("tool_response")
        if isinstance(resp, dict):
            shape["tool_response"] = {k: type(v).__name__ + (":%d" % len(v) if isinstance(v, (str, list, dict)) else "") for k, v in resp.items()}
            if isinstance(resp.get("status"), str):
                shape["status"] = resp["status"][:40]
        rec = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": data.get("hook_event_name"),
               "tool": data.get("tool_name"), "who": who, "found": found, "shape": shape}
        with open(os.path.join(root, "tasks", ".swarm-seal.log"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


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
    if len(sys.argv) >= 2 and sys.argv[1] == "checked":
        # seal.py checked: was THIS tree (same work= fingerprint) already through a green `check.sh --full`?
        # Looks in every tasks/*/SEALED for a line written by check.sh. Prints when, exits 0; otherwise exits 1.
        root, now, hit = os.getcwd(), work_of(os.getcwd()), ""
        tasks = os.path.join(root, "tasks")
        for name in sorted(os.listdir(tasks)) if now != "n/a" and os.path.isdir(tasks) else []:
            try:
                lines = open(os.path.join(tasks, name, "SEALED"), encoding="utf-8").read().splitlines()
            except OSError:
                continue
            for l in lines:
                try:
                    r = json.loads(l)
                except ValueError:
                    continue
                if r.get("who") == "check" and r.get("result") == "pass" and r.get("full") == 1 and r.get("work") == now:
                    hit = max(hit, "%s in %s" % (r.get("at", "?"), name))
        if hit:
            print("%s (work=%s)" % (hit, now))
            sys.exit(0)
        sys.exit(1)
    data = json.load(sys.stdin)
    root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    event, tool = data.get("hook_event_name") or "", data.get("tool_name") or ""
    tin = data.get("tool_input") or {}
    asked = ""
    if event == "SubagentStop":
        who, text = str(data.get("agent_type") or ""), text_of(data.get("last_assistant_message"))
    elif tool == "SubagentHandback":
        # the report a subagent hands back (Claude Code 2.1.271 and later); the event fires inside the subagent
        who, text = str(data.get("agent_type") or ""), text_of(tin.get("message"))
    elif tool in ("Agent", "Task"):
        who, text = str(tin.get("subagent_type") or ""), text_of(data.get("tool_response"))
        asked = re.sub(r"\s+", " ", str(tin.get("prompt") or ""))[:200]
    else:
        return
    if who not in WATCHED:
        return
    rec = {"who": who, "answer_sha": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], "via": event or tool}
    found = False
    if who == "critic":
        m = re.search(r"^\W*VERDICT:\s*\**\s*(ACCEPT|REJECT)\b", text, re.M)
        if m:
            rec["verdict"], found = m.group(1), True
    else:
        m = re.search(r"^\W*SUMMARY:\s*confirmed (\d+), refuted (\d+), unclear (\d+)", text, re.M)
        if m:
            rec.update(confirmed=int(m.group(1)), refuted=int(m.group(2)), unclear=int(m.group(3)))
            found = True
    trace(root, data, who, found)
    if found:
        append(root, rec)
    elif asked:
        # the call came back without an answer (the subagent answers through another event): keep what was asked
        append(root, {"who": who + "-call", "asked": asked})

if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
