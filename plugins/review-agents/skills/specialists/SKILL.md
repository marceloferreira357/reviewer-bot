---
name: specialists
description: One-pass specialist review of a small or medium pull request (engineering practices, callers outside the diff, test gaps, performance, API contracts, docs, dependencies, accessibility). Use for PRs under 3000 changed lines instead of the separate specialist agents.
context: fork
agent: general-purpose
model: sonnet
---

# Specialist review (small and medium PRs)

Args: the diff to review, as git arguments: a range, optionally with pathspecs. The working directory is a checkout of the PR head, so read the surrounding code from disk.

If the args start with `context=<path>`, that file is the bot's own groundwork, found with `git grep` before you started: the names this PR changes with their uses outside the diff, and the existing specs for each changed file. Read it first (`cat <path>`), then pass only the rest of the args to `git diff`. Search further only for what it doesn't cover.

This one agent does the work of eight specialists, because the PR is small or medium-sized. Another agent already looks for plain logic bugs; don't repeat that. Don't run tests; another agent does that.

1. Get the diff once, by itself: `git diff <args>`, passing the args exactly as given. Read the code around each change.
2. Go through each lens below that applies to what this PR touches. Skip a lens that doesn't apply, and say nothing about it.
3. Report only concrete problems in code this PR adds or changes, or callers it breaks. No style comments, no speculation.

## Lenses

**Engineering.** Backward compatibility of public APIs, events, DB schemas and config. Errors swallowed, logged and ignored, or turned into success; external calls without timeouts; unbounded retries. Webhook, queue and retry handlers that aren't safe to run twice; read-modify-write on shared rows without a transaction or lock; check-then-act races on money, stock or status. Migrations unsafe on large tables or NOT NULL without a backfill; writes that must happen together outside one transaction; money in floats. Unvalidated user or webhook input, secrets in code, logs or responses, missing authorization on new endpoints. New failure paths that log no ids. New environment variables or secrets where an existing source works; a missing optional key that crashes instead of degrading.

**Callers outside the diff.** For each exported function, type, endpoint, event, DB column, enum value, config key or flag whose contract this PR changes (parameters, return shape, nullability, units, thrown errors), `git grep -n <name>` across the repo and read the call sites the PR didn't update. Report each one that now breaks or behaves wrongly, at the caller's file and line.

**Test gaps.** For each behaviour change (output, writes, side effects, error handling), look for a test that would fail if it were reverted: tests in the diff first, then the spec next to the changed file. Name the case to add. `important` only when the untested change moves money, deletes or overwrites data, or changes who can access what, and no test touches that path at all.

**Performance.** A query, HTTP call or file read inside a loop over rows; nested scans over growing collections; `SELECT` or `findAll` with no limit on growing tables; new filters, joins or sorts with no index; blocking work in request handlers; caches without eviction. `important` only when it will visibly slow or break production at realistic data sizes.

**API contracts** (routes, GraphQL, OpenAPI, proto, published events and webhooks, SDK exports, CLI flags). Removed or renamed fields, endpoints or enum values; a field that became required; type, unit, nullability, default or error-code changes; schema files and generated clients not updated with the code. `important` when a deployed consumer would fail or silently misbehave.

**Docs.** For each renamed or removed function, flag, config key, endpoint, env var or default, `git grep -n` it in READMEs, `docs/`, comments, sample config and the changelog, and report text that now describes the old behaviour. `important` when following the docs would now break something.

**Dependencies** (only when manifests or lockfiles change). Unused or duplicate packages, major bumps the code wasn't updated for, copyleft licences in a proprietary project, git or tarball sources, install scripts, a manifest changed without its lockfile. Don't invent CVE numbers.

**Accessibility** (only when UI code changes). WCAG 2.2 AA: controls without labels or accessible names, mouse-only interactions, focus not managed in dialogs, removed focus outlines, contrast below 4.5:1, state shown by colour alone, invalid ARIA. Name the criterion. `important` when it blocks a keyboard or screen-reader user.

## Output

Severity, unless a lens says otherwise:
- `important`: following the code shows it will cause an incident: data loss or corruption, a broken consumer or caller, a double charge, an outage, a security hole.
- `nit`: a real gap with no concrete incident path today.

End with exactly one fenced JSON array, or the single word `(none)`. Start each summary with the lens in brackets, for example `[callers]`:

```json
[{"file": "path/from/repo/root.ts", "line": 42, "severity": "important",
  "summary": "[engineering] The problem, what the code does, and the fix, in at most three sentences.",
  "failure_scenario": "Concrete input or state, then the wrong outcome."}]
```
