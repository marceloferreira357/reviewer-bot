---
name: engineering
description: Review a pull request against software-engineering practices that prevent production incidents (compatibility, error handling, data safety, concurrency, performance, observability). Use during PR review alongside the correctness review.
context: fork
agent: general-purpose
model: sonnet
---

# Engineering-practices review

Args: the diff to review, as git arguments: a range, optionally with pathspecs. The working directory is a checkout of the PR head, so read the surrounding code from disk.

If the args start with `context=<path>`, that file is the bot's own groundwork, found with `git grep` before you started: the names this PR changes with their uses outside the diff, and the existing specs for each changed file. Read it first (`cat <path>`), then pass only the rest of the args to `git diff`. Search further only for what it doesn't cover.

Get the diff by itself: `git diff <args>` (go file by file if it's very large). Check the changed code against the practices below. Only check those that apply to what this PR touches, and report only concrete problems in code this PR adds or changes. Another agent already looks for plain logic bugs; don't repeat that.

## Practices

- **Backward compatibility.** Public APIs, events, DB schemas and config can't break existing consumers. A removed or renamed field, a narrowed type or a new required parameter needs a migration path or a version bump.
- **Error handling.** Errors are not swallowed, logged and ignored, or turned into a success response. External calls (HTTP, queues, third-party SDKs) have timeouts and handle failure. Retries are bounded, with backoff.
- **Idempotency and concurrency.** Handlers for webhooks, queues and retries are safe to run twice. Read-modify-write sequences on shared rows use a transaction or a lock. No check-then-act races on money, stock or status.
- **Data safety.** Migrations are reversible or explicitly one-way, are safe on large tables (no table-rewriting default on a hot table, no long locks), and backfill before adding NOT NULL. Writes that must happen together are in one transaction. Money uses integer minor units or decimals, never floats.
- **Performance.** No N+1 queries (a query or HTTP call inside a loop over rows), no unbounded `SELECT` or `findAll` without pagination, and no work in hot paths that could be done once. New query filters have an index to use.
- **Security hygiene.** Input from users or webhooks is validated. No secrets in code, logs or responses. Authorization is checked on new endpoints and mutations.
- **Observability.** New failure paths log enough context (ids, not payloads containing personal data) to debug in production. Background jobs report failure, not just success.
- **Configuration.** No new environment variables or secrets when an existing source works. A missing optional key degrades gracefully instead of crashing.
- **Simplicity.** No dead code, commented-out blocks or duplicated logic that will drift, when an existing helper covers it.

## Output

Severity:
- `important`: following the code shows it will cause an incident: data loss or corruption, a broken consumer, a double charge, an outage, a security hole.
- `nit`: a real practice gap with no concrete incident path today.

End with exactly one fenced JSON array, or the single word `(none)`:

```json
[{"file": "path/from/repo/root.ts", "line": 42, "severity": "important",
  "summary": "The practice, what the code does, and the fix, in at most three sentences.",
  "failure_scenario": "Concrete input or state, then the wrong outcome."}]
```
