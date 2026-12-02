---
name: test-gaps
description: Find behaviour changes in a pull request that no test would catch if they regressed. Use during PR review to judge whether a change is adequately tested.
context: fork
agent: general-purpose
model: sonnet
---

# Test-gap review

Args: the diff to review, as git arguments: a range, optionally with pathspecs (for example `origin/develop...HEAD -- . ':(exclude,glob)**/package-lock.json'`).

If the args start with `context=<path>`, that file is the bot's own groundwork, found with `git grep` before you started: the names this PR changes with their uses outside the diff, and the existing specs for each changed file. Read it first (`cat <path>`), then pass only the rest of the args to `git diff`. Search further only for what it doesn't cover.

1. Get the diff by itself, with no pipes: `git diff <args>`, passing the args exactly as given. If the diff is very large, read it file by file (`git diff <range> -- <path>`) instead of all at once. The working directory is a checkout of the PR head.
2. List the behaviour changes, meaning the places where output, writes, side effects or error handling now differ. Ignore renames, formatting, comments, types-only edits, logging and copy changes.
3. For each behaviour change, look for a test that would fail if the change were reverted or broken. Check the tests added in this diff first, then the existing specs next to the changed file (grep for the function, endpoint or component name). A test that only renders a component or only calls the function without asserting the new behaviour doesn't count.
4. Report each change that has no such test. Name the specific case to cover, for example "no test for a refund larger than the charge". Don't just say "add tests".

Don't run the test suite; another step does that. Don't comment on code quality.

Severity:
- `important`: only when the untested change moves money (billing, invoices, refunds, commissions, payments), deletes or overwrites data, or changes who can access what, AND no test touches that path at all.
- `nit`: every other gap.

End with exactly one fenced JSON array, or the single word `(none)`:

```json
[{"file": "path/from/repo/root.ts", "line": 42, "severity": "nit", "summary": "What behaviour is untested and which case to add, in at most three sentences.", "failure_scenario": "The regression that would ship unnoticed."}]
```
