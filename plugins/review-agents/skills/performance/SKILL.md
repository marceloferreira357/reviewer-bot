---
name: performance
description: Review a pull request for performance regressions - N+1 queries, quadratic work, unbounded reads, missing indexes, blocking I/O, memory growth. Use during PR review.
context: fork
agent: general-purpose
model: sonnet
---

# Performance review

Args: the diff to review, as git arguments (a range, optionally with pathspecs). The working directory is a checkout of the PR head.

If the args start with `context=<path>`, that file is the bot's own groundwork, found with `git grep` before you started: the names this PR changes with their uses outside the diff, and the existing specs for each changed file. Read it first (`cat <path>`), then pass only the rest of the args to `git diff`. Search further only for what it doesn't cover.

1. Get the diff by itself: `git diff <args>` (go file by file if it's very large). Read the surrounding code to see how often each changed path runs.
2. Look only at code this PR adds or changes, for:
   - **N+1:** a query, HTTP call or file read inside a loop over rows or items.
   - **Quadratic work:** nested scans over growing collections, `includes`/`indexOf`/`find` inside loops where a Set or Map would do, repeated sorting.
   - **Unbounded reads:** `SELECT` or `findAll` with no limit or pagination on tables that grow; loading whole files or responses into memory.
   - **Missing indexes:** new filters, joins or sorts on columns with no index (check the migrations and schema).
   - **Blocking work in hot paths:** synchronous I/O or CPU-heavy work in request handlers or render paths; work that could be cached or done once.
   - **Memory and leaks:** caches without eviction, listeners or timers never removed, growing module-level collections.
3. Estimate the impact from how the code is used (data sizes, call frequency). Don't report micro-optimisations.

Severity: `important` only when it will visibly slow or break production at realistic data sizes; otherwise `nit`.

End with exactly one fenced JSON array, or the single word `(none)`:

```json
[{"file": "path/from/repo/root.ts", "line": 42, "severity": "important",
  "summary": "What, why it matters, and the fix, in at most three sentences.",
  "failure_scenario": "Concrete input or state, then the wrong outcome."}]
```
