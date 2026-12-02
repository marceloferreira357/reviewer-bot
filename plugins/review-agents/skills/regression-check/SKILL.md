---
name: regression-check
description: Find code outside a pull request's diff that breaks because of what the PR changed (signatures, return shapes, units, events, endpoints, DB columns). Use during PR review.
context: fork
agent: general-purpose
model: sonnet
---

# Regression check

Args: the diff to review, as git arguments: a range, optionally with pathspecs. The working directory is a checkout of the PR head.

If the args start with `context=<path>`, that file is the bot's own groundwork, found with `git grep` before you started: the names this PR changes with their uses outside the diff, and the existing specs for each changed file. Read it first (`cat <path>`), then pass only the rest of the args to `git diff`. Search further only for what it doesn't cover.

1. Get the diff by itself: `git diff <args>`. If it's very large, go file by file (`git diff <range> -- <path>`).
2. List each **contract** this PR changes: exported functions, methods, classes and types (parameters, return shape, nullability, units such as cents vs dollars, thrown errors); HTTP/GraphQL endpoints (path, request and response fields, status codes); events and queue messages (name, payload); DB columns and enum values; config keys; feature-flag names. Skip private and internal changes nothing else can see.
3. For each contract, grep its users **outside the diff** (`git grep -n <name>`, across every package in the repo). Read each call site and decide whether it still works with the new contract.
4. Report each call site that breaks, and each contract changed in a way no caller was updated for. Don't report call sites the PR already updated.

Don't run tests; another agent does that. Don't review code style.

Severity:
- `important`: a caller that compiles or runs but now behaves wrongly, or fails at runtime or compile time.
- `nit`: a caller that still works but now relies on something deprecated or misleading.

End with exactly one fenced JSON array, or the single word `(none)`. Put each finding at the **caller's** file and line:

```json
[{"file": "path/caller.ts", "line": 42, "severity": "important",
  "summary": "Which contract changed, what this caller assumes, and the fix, in at most three sentences.",
  "failure_scenario": "Concrete input or state, then the wrong outcome."}]
```
