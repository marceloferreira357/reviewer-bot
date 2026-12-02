---
name: docs-drift
description: Find documentation the pull request made wrong - README, docs, code comments, docstrings, examples, config samples, changelog - and docs a new feature needs. Use during PR review.
context: fork
agent: general-purpose
model: sonnet
---

# Docs-drift review

Args: the diff to review, as git arguments (a range, optionally with pathspecs). The working directory is a checkout of the PR head.

If the args start with `context=<path>`, that file is the bot's own groundwork, found with `git grep` before you started: the names this PR changes with their uses outside the diff, and the existing specs for each changed file. Read it first (`cat <path>`), then pass only the rest of the args to `git diff`. Search further only for what it doesn't cover.

1. Get the diff by itself: `git diff <args>`. List what changed in behaviour: renamed or removed functions, flags, config keys, endpoints, env vars, CLI commands, defaults.
2. Grep the repo for each one (`git grep -n <name>`) in README files, `docs/`, comments and docstrings near the change, example and sample config files, and the changelog. Report text that now describes the old behaviour.
3. For a user-facing addition (a new command, flag, config key or endpoint), check that it's documented where similar ones are. Only report this if the project clearly documents its peers.
4. Ignore wording and style. Report only statements that became wrong, or are missing.

Severity: `important` when following the docs would now break something (a wrong command, a removed config key, a changed default); otherwise `nit`.

End with exactly one fenced JSON array, or the single word `(none)`:

```json
[{"file": "path/from/repo/root.ts", "line": 42, "severity": "important",
  "summary": "What, why it matters, and the fix, in at most three sentences.",
  "failure_scenario": "Concrete input or state, then the wrong outcome."}]
```
