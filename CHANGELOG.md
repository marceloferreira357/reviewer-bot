# Changelog

## 0.5.0

- **Plugins.** Folders in `plugins/` (team) or `~/.config/reviewer-bot/plugins/` (personal) bundle config fragments (`[[skills]]` appended), Claude review agents, Python hooks (`filter_prs`, `plan_tests`, `select_skills`, `prompt_extra`, `verdict`, `before_post`, `after_review`) and app key actions. Failures are isolated. `reviewer-bot plugins` lists them, and `plugins new <name>` scaffolds one.
- The shared agents are now the `review-agents` plugin. `team-extras` is a disabled example of every hook.
- **Customisation without code:** `[verdict]` blocking rules, `[prompt]` team instructions, `[ui] theme = "custom"` with `colors`, and `[keys]` to remap any action. A "Customize" tab in help, and plugins listed in settings.
- **Copy anything:** mouse selection plus `ctrl+c`/`cmd+c` in the details, findings, feed and help. The feed keeps its colours. `y` copies the PR link and `Y` the review as Markdown. Copies also go to the system clipboard (Terminal.app ignores OSC 52).
- `reviewer-bot post repo#N` publishes one held dry-run review.
- Fixes: a frame-timer race on quit, and agent result summaries tolerate unfenced JSON.

## 0.4.0

- **Parallel agents.** Each review is an orchestrator that launches its specialist agents in one message: `code-review`, `security-review`, `house-rules`, and the new `engineering` (compatibility, error handling, idempotency, data safety, N+1, observability), `test-gaps`, the new `run-tests` (runs the planned suites from a plan file) and the new `regression-check` (callers outside the diff). Logs stay in each agent's own context.
- **Orchestrator view.** The "Agents" panel shows each running review's pipeline (checkout → agents → merge → verdict) and every agent live: name, state, time, steps, current action, then its result. `a` zooms it.
- **Really big PRs.** `max_changed_lines` defaults to 20,000. Past GitHub's diff limit (HTTP 406) the bot diffs your clone. Agents read a local range with generated files excluded (`ignore_paths`). Large PRs get a bigger per-review cap and timeout.
- **Unlimited daily budget** by default (`max_usd_per_day = 0`, shown as ∞).
- **Performance.** One batched GraphQL query refreshes all watched PRs, diffs are fetched concurrently, SQLite runs in WAL mode with indexes and an aggregated list query, and the `node_modules` scan is cached.
- **Fixes.** The status column re-syncs from the database every 5 s, so changes made elsewhere show up. A GitHub rate limit (403) backs off for 10 minutes. Search requests are serial again.

## 0.3.0

- **Re-requested reviews are found.** GitHub search drops you once you've reviewed a PR, even after the author re-requests you; a GraphQL check of the PRs you've reviewed catches them (a re-requested PR was being missed).
- **Size limit measures review work.** A wholly deleted file counts as one line (a PR deleting 66 specs was wrongly skipped). Too-large PRs are re-measured each check, and `R` / `review` always review.
- **Animations:** verdict celebrations (confetti / shake), a per-review pipeline (checkout → skills → tests → verdict) with a progress glow, a stats strip with count-ups and a 14-day sparkline, row flashes on status changes, a typewriter for new summaries, Claude's own spinner glyphs, and a sign-off on quit. `[ui] reduced_motion` turns them off.

## 0.2.0

- **Only your PRs.** Discovery covers review requests made to you by name and PRs assigned to you. Team-wide requests are opt-in (`[filters] sources`).
- **Per-PR test planning.** Unit, integration, e2e, smoke and regression tests are planned in Python from the changed files, for free. Re-reviews plan from the files changed since the last review. Claude picks the concrete specs.
- Per-repo `test_commands` and `test_rules`.
- One result per test suite in the review (a table) and in the app. A suite the PR broke blocks the merge.
- Token savings: capped test output (`output_tail_lines`), at most `max_spec_files_per_kind` specs per kind, verbatim test commands, and a single check for missing prerequisites.

## 0.1.0

First version.

- Full-screen terminal app (Textual): animated splash with startup checks, PR list, details, live Claude activity feed, help screen (`h`), settings, dark and light Claude themes. Fully keyboard-driven.
- Reviews with Claude Code skills: `code-review`, `security-review`, and plugin agents (`house-rules`, `test-gaps`). Targeted tests, a regression check of callers, re-reviews on push.
- The verdict is decided in code: Approve, or Request changes (or COMMENT), with inline comments anchored to the diff.
- Token savings: no Claude call without a code change, skills chosen in Python, cheaper re-reviews, no MCP servers, caps per review, per day and per check.
- Parallel reviews, active hours and days, repo, author and label filters, a PR size limit, dry run with free promotion to live.
- `chat` resumes the Claude session that reviewed a PR.
- Layered config: team `config.toml` plus personal `config.local.toml`; `init` and `doctor`.
- macOS, Linux and Windows. Unit, integration (real git and subprocesses, fake gh and claude) and opt-in live tests; CI matrix.
