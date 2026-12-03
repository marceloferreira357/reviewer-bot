# Architecture

```
src/reviewer_bot/
  cli.py            entry point and subcommands (start · once · status · review · chat · retry · config · doctor · init)
  tui.py, tui.tcss  the full-screen Textual app: splash, PR list, details, live feed, modals, key bindings
  help.py           the [h] help screen's content
  ui.py             plain rich output for the one-shot commands
  bot.py            the engine: discover → plan → review, filters, schedule, budget, parallelism
  claude_runner.py  one headless `claude -p` session per review: prompt, JSON schema, stream-json feed
  decide.py         verdict rules and the GitHub review payload (pure)
  diffutil.py       commentable lines, content hash, changed files, size (pure)
  reviewcontext.py  Python's groundwork in the checkout: changed names → uses outside the diff, files → specs
  workspace.py      the detached git worktree for a PR, node_modules links, per-clone locking
  github.py         a thin wrapper over the `gh` CLI
  db.py             SQLite: tables `prs` and `reviews`, thread-safe
  config.py         typed, validated, layered TOML config
  compat.py         everything that differs between macOS, Linux and Windows
  doctor.py         setup checks and `init`
plugins/review-agents/    plugin: the specialist agents (one combined `specialists` agent for small PRs) and run-tests
plugins/team-extras/      example plugin (off): every hook
tests/unit/              pure logic, fakes in-process
tests/integration/       real git, SQLite, subprocesses and TUI; fake gh/claude executables
tests/live/              opt-in, against your real GitHub and Claude Code
```

## One check

```
discover()  gh search (direct requests, assigned) + one GraphQL query for re-requests  [serial: search rate limits]
plan()      ONE batched GraphQL query refreshes every watched PR                   → merged/closed: stop watching
            gh pr diff only where the head moved, ≤4 concurrently                  → same content hash: skip for free
run_reviews()  up to max_parallel_reviews threads, daily budget re-checked before each
```

## One review

```
gh pr diff (or the clone's diff past GitHub's 406 limit) → size check (generated files + deletions excluded)
testplan.plan_tests(changed or delta files)  → plan file (data/plans/…json)       [Python, free]
select_skills(changed files, size, has_test_plan) → the agents that apply         [Python, free]
workspace.pr_checkout: git fetch pull/N/head + base; git worktree add --detach; link node_modules
reviewcontext.write: git grep for callers of changed names + specs per file → data/plans/…context.md  [Python, free]
orchestrate.run (Python is the orchestrator), all sessions in parallel:
      launcher (default model) ── Skill tool ──> code-review          [built-ins inherit the launcher's model]
      one `claude -p` per plugin agent, its SKILL.md as the prompt, on its `model:` (Sonnet):
        security? · house-rules · run-tests? · specialists (< 3,000 lines) | engineering · test-gaps · … (3,000+)
    Python: parse each agent's fenced JSON → merge/de-dup → verifier session only for important
    findings from untrusted agents → follow-up session on re-reviews → summary → output
    (orchestrator = "claude": the old single session, claude_runner.run, still used by routines)
missing_required() → decide() → build_payload() → gh api POST …/reviews   (Python posts, never Claude)
```

Why agents: each agent's file reads, grep output and test logs stay in **its
own** context, and Python only reads their short JSON results. That
is cheaper and keeps a big PR from filling one context. It's also faster: the
test suites run while the other agents read code.

## Decisions worth knowing

- **Skills go through the Skill tool, never as a `/slash` prompt.** In `-p` mode, a slash-invoked forked skill runs but its final answer comes back as `(none)`. Called through the Skill tool, the findings return to the session as a tool result.
- **The verdict is code** (`decide.py`). The model supplies findings and test results; Python turns them into APPROVE or REQUEST_CHANGES. A review is refused if a `required` skill didn't run.
- **Claude can't write to GitHub.** `DISALLOWED` blocks `gh pr review/merge/comment/edit`, `gh api -X`, `git push` and `git commit`. Only `Bot._post` posts.
- **Cost: models, tiers and groundwork.** Every agent pays to load its own context (system prompt, tools, CLAUDE.md), so the agent count matters as much as what each one reads. No Claude session is paid to coordinate: Python starts the agents and merges their JSON. Specialists run on Sonnet, and a verifier session re-checks only their important findings. PRs under 3,000 lines get one combined `specialists` agent. Anything `git grep` can answer (callers outside the diff, which specs cover a file) is found in Python and handed to the agents as a file, so they don't spend turns searching.
- **Tokens are spent only on change.** Polling is `gh`. A rebase or a base-branch merge keeps the content hash. Skills are chosen in Python. Re-reviews run at lower effort and focus on the delta plus previous findings. MCP servers are off. There are caps per review, per day and per check.
- **Inline comments can't make GitHub reject a review.** Only lines visible in the diff (`commentable_lines`) get inline comments; the rest go in the body. If GitHub still returns 422, the review is re-posted with everything in the body.
- **The user's checkout is never touched.** Reviews run in a detached worktree. `node_modules` is a symlink (a junction on Windows), and it's unlinked *before* the worktree is deleted, so a delete can never recurse into the real one. Git operations on a shared clone are serialized.
- **Performance.** Refreshing N watched PRs is 1 GraphQL call, not N `gh` processes (a test asserts it). Diffs are fetched concurrently. SQLite runs in WAL mode, with indexes and one aggregated query for the list view. The `node_modules` scan is cached per clone (a 27-package monorepo: 170 ms → 0). GitHub search stays serial, and a rate-limit 403 backs off for 10 minutes.
- **Sessions are kept** (no `--no-session-persistence`, which costs nothing). `chat` recreates the same worktree path, so `claude --resume` finds the session.
- **Dry run is free to promote.** The exact payload is stored; going live posts it if the head hasn't moved.

## Data model

`prs`: url, repo, number, title, author, base_ref, **status**, head_sha,
last_reviewed_sha, last_reviewed_diff_hash, last_review_url, attempts,
last_error, timestamps.

`reviews`: pr_id, sha, kind (initial | re_review), verdict, posted,
review_url, summary, findings_json, tests_json, cost_usd, duration_s,
session_id, skills, payload_json, created_at.

Statuses: `pending → reviewing → approved | changes_requested`, `error → failed`
(after max_attempts), `skipped` (too large), `dropped`, `merged`, `closed`.
