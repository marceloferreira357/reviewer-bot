---
name: run-tests
description: Run the test suites the review bot planned for a pull request (unit, integration, e2e, smoke, regression) and report one result per suite. Use only when given a test-plan file.
context: fork
agent: general-purpose
model: sonnet
---

# Run the planned tests

Args: the path of a test-plan JSON file, then optionally the path of the bot's review-context file. That file lists the existing specs for each changed source file (found with `git grep` before you started): use it to choose specs instead of searching. The working directory is a checkout of the PR head, and `origin/<base_ref>` is fetched.

Read the plan first: `cat <path>`. It has:
- `kinds`: the suites to run. For each one: `reasons` (why it was planned), `changed_specs` (spec files the PR itself changed; always run these), and `command` (how this repo runs one spec of that kind; use it verbatim, replacing `{spec}`).
- `limits`: `max_spec_files_per_kind`, `workers`, `output_tail_lines`, `timeout_minutes`.
- `base_ref`, `diff_target`: what the PR changed (`git diff <diff_target> --stat` lists the files).

For each planned kind:
1. **Choose the specs.** Use the `changed_specs`, plus the existing specs that exercise the changed code: the spec next to each changed file, or the specs that import it. For `regression`, use the existing specs of the code that *calls* what changed (grep the callers). At most `max_spec_files_per_kind` per kind, the most relevant first. Never run a whole-repo or whole-package suite.
2. **Run them** with the kind's `command`. Limit workers to `workers` (`--maxWorkers=N`, `pytest -n N`); other reviews may be testing on this machine. Pipe every command through `2>&1 | tail -n <output_tail_lines>` and use quiet reporters. Read the failures and the summary, never full logs.
3. **Check prerequisites once.** If a database, server or credentials are missing, mark that kind `not_run` with the reason and move on. Don't try to set them up.
4. **Find out who broke a failing spec.** If the review-context file lists it under "Specs that already fail on the base branch", it isn't the PR's: set `failures_caused_by_pr` to false without re-running it. Otherwise, if the diff doesn't make it obvious, run the same spec on `origin/<base_ref>` in a temporary `git worktree add` in the parent directory, then remove the worktree. Set `failures_caused_by_pr` accordingly.
5. **A missing tool is not a failure.** If a suite can't start because a command, database or service is missing, it is `not_run`, not `failed`.

Stay within `timeout_minutes` in total. Don't edit tracked files, commit or push.

End with exactly one fenced JSON object:

```json
{"status": "passed|failed|not_run",
 "details": "one line: what ran and the outcome",
 "suites": [{"kind": "unit", "status": "passed|failed|not_run", "specs": ["path/a.spec.ts"],
             "commands": ["npx jest … | tail -n 60"], "details": "12 passed",
             "failed_specs": [], "failures_caused_by_pr": true}]}
```

`failed_specs` lists the spec files that failed in that suite (empty when it passed). `status` is `failed` if any suite failed, `passed` if every suite that ran passed, and otherwise `not_run`. Include one suite entry per planned kind.
