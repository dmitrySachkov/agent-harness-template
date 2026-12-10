---
description: Plan the next work from goals and project debt: find candidates, rank them P1-P4 with hours from closed tasks, write the swarm plan. Stops before any launch
argument-hint: [focus] [hours] [--debt-cap N]
---

Plan the next work. Arguments: $ARGUMENTS

Parse them as: an optional focus (a few words), the hour budget (a number), `--debt-cap N` (percent of the hours kept for debt, default 30). If there is no hour budget, ask the owner for it (AskUserQuestion) and plan nothing until the answer comes.

You are the planner. You plan; you do not start tasks, create task folders, write contracts or edit project code. Tools you use: AskUserQuestion (step 1), Agent (step 3), Bash only to run `./scripts/plan-history.sh` (step 2), Write only for `docs/goals.md`, `tasks/.swarm-plan` and `tasks/.plan-export.md`. Read `tasks/lessons.md` first.

1. **Goals.** If `docs/goals.md` does not exist, ask the owner 3-5 questions about the goals (AskUserQuestion: what the next release must achieve, what hurts users or the team now, what must not break, what is deliberately postponed) and write a one-page `docs/goals.md` from the answers, one goal per line. If the owner declines to answer, write no file: then only debt is planned (see selection in step 3).
2. **History.** Run `./scripts/plan-history.sh --since-release` and `./scripts/plan-history.sh --closed` yourself. The agents never run scripts: you pass the output to them as text in their prompt.
3. **Agents.** Run `planner-scout` with the `--since-release` output and the focus. Then run `planner-prioritizer` with the scout's candidates, the `--closed` output, the hour budget, the debt cap and `high_risk_paths` from `harness.yml`. Selection (the owner may change it): the debt reserve is N% of the hours, filled with debt by priority (P1 to P3) while it fits; the rest of the hours is filled with goals in order; if goals are too few or there is no `docs/goals.md`, free hours are filled with debt beyond N%, and those rows are marked `сверх потолка`. A candidate with no estimate (hours `?`) is never selected for the hours; it is shown apart. The sum of selected hours is at most the budget.
4. **Graph.** Build the dependency graph by the rules of step 3 of `.claude/commands/swarm.md` (read them there, they are not copied here).
5. **Plan file.** If `tasks/.swarm-plan` exists, show it and ask before overwriting: it may hold tasks that are still running. Write the plan: above every task line one comment line `# P<n> · <hours>h · lane: <lane> · source: <path>:<line>` (add `· сверх потолка` for such rows); the task line itself is exactly the format of `/swarm` (`name | [after: ... |] description`), with no priority and no hours in it. Never write a line starting with `+`. A candidate with no estimate is not written to the plan. The format:

```text
<!-- plan-format:begin -->
# P2 · 3h · lane: auto · source: tasks/2026-01-05-fx-login/receipt.md:14
login-token-refresh | try the token refresh after expiry and fix what breaks; files: src/token.swift, src/keychain.swift
# P3 · 2h · lane: auto · source: tasks/2026-01-05-fx-login/receipt.md:17
login-logout-record | after: login-token-refresh | clear the session record on logout; relies on the refresh fix; files: src/logout.swift
<!-- plan-format:end -->
```

6. **Table.** Show: name, priority, hours, comes after, expected lane, source. The lane is a forecast by the rules in the header of `scripts/lane.sh` (read them there; do not copy the list of harness paths here): `manual` if the expected files touch `high_risk_paths`, files of the harness by `lane.sh`, or are more than `lane_max_files`; otherwise `auto`. Do not forecast `release-check`: it depends on `acceptance-cases.md`, which does not exist before `/task`. Below the table, a separate list «без оценки» (hours `?`) with the sources.
7. **Stop.** Do not start the swarm, and do not run anything that creates checkouts or tasks. Give the owner this hint, nothing more:

<!-- owner-next-step:begin -->
The owner reads the plan and the table, then in their own terminal: `./scripts/swarm-worktree.sh launch`
<!-- owner-next-step:end -->

8. **Export.** When the owner names in chat the rows they approve, append one block per row to `tasks/.plan-export.md` (it is for carrying the rows to My Jira by hand; write nothing to any external system). Rows not named are not written. A block is exactly:

```
## <name>
- проект: <name from harness.yml; if it is __PROJECT__, the name of the repository folder>
- приоритет: P<n>
- часы: <n or ?>
- полоса: <lane>
- источник: <path>:<line>
- описание: <one or two sentences>
```

Rules:
- An empty plan is a failure: say why (no history, no goals, budget too small) instead of writing an empty file.
- Every number you show comes from the two agents' output and the history; do not invent hours.
- If the request is one task, say so and suggest plain `/task`.
