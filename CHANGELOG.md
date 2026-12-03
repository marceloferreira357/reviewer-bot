# Changelog

## 0.12.0

Less strict: only problems likely to hit real users block a PR.

In practice the bot requested changes on most PRs, nearly always for real but rare edge cases (a race under a lock, a retry after a partial failure, an env var that is normally set). New `[verdict] strictness`, `"balanced"` by default:

- **Every blocker is weighed.** The verifier now also checks code-review's important findings, and sorts each into blocks (likely in normal use, with real harm), **should fix** (real, but an edge case or hardening: posted as a comment, doesn't block), nit, or dropped. When unsure, it picks should fix. Old problems a re-review finds again are de-duplicated before the verifier, so it doesn't pay to weigh them.
- **No moving goalposts.** A re-review doesn't add new blockers on files the author didn't touch since the last review; they are posted as should fix.
- **Answers count.** A blocker the author answered ("by design", "won't fix") or whose thread they resolved stops blocking at the next re-review, shown as 💬 under "Since the last review".
- `"lenient"` blocks only security holes, data loss, money errors and a broken main flow; `"strict"` is the old behaviour.

Cheaper again:

- **Lean agent sessions** (`[claude] lean_agents`, `agent_tools`). Every session used to load the repo's project settings: in one repo that is an 85 KB CLAUDE.md, rules and a skill list, ~33k tokens written to cache per session before any work, and re-read on every turn. Agents Python runs itself now start with no project settings and only Read, Grep, Glob and Bash, and are told to grep CLAUDE.md for what they need. A bare session measured $0.13 → $0.01. code-review keeps project settings, since it checks CLAUDE.md rules.
- **The verifier runs on Sonnet** (`verify_model = "sonnet"`), lean.

## 0.11.0

More done in Python, for free, and more motion.

- **Team memory** (`[learning] team_memory`). An answer like "by design", "won't fix" or "intended" on a finding becomes a rule for that repo and area, learned before each re-review and at merge. The context file tells the agents what the team does on purpose, and non-blocking findings that repeat a rule are left out. `reviewer-bot memory` lists rules; `memory forget <id>` drops one.
- **Risk score** (`insights.py`): migrations, auth, money, deploy config, public APIs, size, untested code and past blockers in the same areas. Shown as ◆ in the PR list, in the details and in the plan. The queue goes riskiest first (`[schedule] order = "risk"`, the new default), and a high-risk first review runs code-review at least at `[claude] high_risk_effort`.
- **Flaky specs**: specs seen failing on the base branch are recorded (`failed_specs` in the test runner's output). After `[tests] flaky_after` sightings their failures never block, and the runner stops re-checking them on the base branch. A suite that couldn't start (missing tool) is `not_run`, not `failed`.
- **Overlapping PRs**: the review warns when another open PR the bot tracks changes the same base lines (`[posting] conflict_warnings`).
- **Split nudge**: over `[posting] split_suggestion_lines` (1,500) changed lines across several areas, the review suggests a split.
- **Animations**: high-risk ◆ badges pulse, the month budget gets a glowing meter in the top bar, the plan screen reveals line by line with the cost counting up, and learning events get a 🧠 in the feed. All off under `reduced_motion`.

## 0.10.0

Python orchestrates, the bot learns what your team acts on, and it starts live.

- **Python is the orchestrator** (`[claude] orchestrator = "python"`). Each agent is its own `claude -p` session, started in parallel by Python. Plugin agents run with their `SKILL.md` as the prompt on their `model:`; built-in `code-review` is started by one thin launcher (a forked built-in skill runs on its parent's model, measured). Python parses each agent's JSON, merges and de-duplicates findings, writes the summary, works out the overall test status from the suites (a suite failing for reasons outside the PR no longer reads as "Tests: failed"), and decides. No Claude session is paid to coordinate. `orchestrator = "claude"` keeps the old single session (routines use it).
- **Verifier only when needed.** Important findings from agents not in `trusted_agents` go to one short session (`verify_model`, `verify_effort`) that confirms, downgrades or drops them. Broken team rules stay blocking. On re-reviews, a Sonnet follow-up session (`followup_model`) checks which previous findings were fixed.
- **Security on Sonnet.** `review-agents:security` replaces the built-in `security-review`, which ran inside the orchestrator on Opus and returned free text.
- **Tiers.** The combined `specialists` agent now covers PRs under 3,000 lines (on a 3,169-line PR, 5 of the 9 separate agents found nothing). New `first_review_effort_by_tier`; x-large PRs (3,000+) run code-review at medium by default.
- **Learning loop** (`learning.py`, `[learning]`): every posted finding ends up fixed, pushed back, ignored or dropped, from re-reviews and GitHub threads; no tokens. `reviewer-bot quality` and the dashboard show the act-on rate per agent, lens, repo and path. Non-blocking findings from checks the team rarely acts on are collapsed (`demote_below`); opt-in `skip_below` stops running them. Existing posted reviews are backfilled.
- **Cost, visible:** `P` (and `reviewer-bot plan`) shows what a PR's review would run and roughly cost, decided in Python. The dashboard adds this month's spend and pace, and cost by model, agent and PR size. Each review shows its cost per agent and per model. New `[budget] max_usd_per_month`, shown in the top bar.
- **Live by default.** `init` no longer writes `dry_run = true`; start with `--dry-run` (or set it) to post nothing.
- Measured on two real PRs, same commits, dry run: a 3,169-line PR went $5.38 (0.7) → $3.48 (0.8) → **$2.97**; a 168-line PR $1.36 (0.8) → **$0.92–0.96**.

## 0.9.0

Cheaper small PRs, and more of the work done in Python.

- **Small-PR tier.** Under 200 changed lines, one combined Sonnet `specialists` agent covers every specialist lens (engineering, callers, test gaps, performance, API contracts, docs, dependencies, accessibility) in one pass, instead of 5–8 separate agents that each pay to load their own context. From 200 lines the separate specialists run as before. New `[[skills]] max_changed_lines`.
- **Python does the groundwork** (`reviewcontext.py`). Before the agents start, the bot finds with `git grep` the names the PR changes and where they're used outside the diff, plus the existing specs for each changed file, and writes them to a context file. Specialists and the test runner read it instead of searching (`{context_file}` in skill args). It takes about 0.1 s and costs no tokens.
- Measured on one real 168-line PR, same commit: $1.36 (0.8.0) → $1.12 (tier) → **$0.92** (tier + groundwork). Every run approved with only nits; the recurring findings were found each time.

## 0.8.0

Cheaper reviews, same review quality.

- **Specialist agents run on Sonnet.** `engineering`, `regression-check`, `test-gaps`, `run-tests`, `performance`, `accessibility`, `api-contract`, `dependencies` and `docs-drift` set `model: sonnet` in their `SKILL.md`. The orchestrator and `code-review` stay on your default model, and the orchestrator re-checks each important finding a specialist reports. `code-review` and `security-review` findings are not checked a second time.
- **Agents sized to the PR:** `[[skills]] min_changed_lines`. `performance` starts at 150 changed lines and `docs-drift` at 100.
- **Lean sessions:** `[claude] setting_sources = "project,local"` and `disable_auto_memory = true` keep your personal settings, hooks, plugins and memory out of every agent's context.
- A test suite that fails for reasons the PR didn't cause shows ⚠️ "Not caused by this PR" in the posted table instead of ❌ (it never blocked).
- Each review stores its cost per model (`meta.models` in the review's output).

## 0.7.1

- **Every repo gets test signal.** In `local` mode, a repo that isn't set up on this machine (no clone with installed dependencies) now uses its PR's CI results instead of reporting every test as not run (`[tests] fallback_to_ci = true`). Repos you have set up still test locally.

## 0.7.0

- **Five new review agents** (in `review-agents`, each scoped to the files it's for): `performance`, `accessibility` (WCAG), `api-contract`, `dependencies` and `docs-drift`.
- **For teams and companies:** profiles (`--profile`, `profiles/<name>.toml`, separate data per profile), review language and tone, webhook notifications (Slack/Teams/Discord/any JSON; the URL is read from an environment variable), and queue order.
- **Day-to-day:** snooze (`z`) and ignore (`i`) a PR, `reviewer-bot export` to CSV or JSON.
- **UI:** command palette (`ctrl+p`), PR search (`/`), a review history timeline in the details pane, an animated stats dashboard (`d`), getting-started tips on first run, and three more themes: midnight, paper, high-contrast.

## 0.6.1

- **No per-review cap by default:** `max_usd_per_review` and `max_usd_per_large_review` default to `0` (unlimited, ∞). A capped review stopped half-way with `error_max_budget_usd` and was retried, paying twice. Set a number to cap it again.

## 0.6.0

Based on feedback from a teammate: let CI do the testing, and let it run without a laptop.

- **Test modes:** `[tests] mode = "local" | "ci" | "off"`, switched with `T` in the app or `--tests` on the CLI. In `ci` mode nothing runs locally: the bot reads the PR's check runs and commit statuses, holds a finished review while CI is running, and posts it once CI finishes, without another Claude run. A red CI requests changes, and `ci_wait_minutes` caps the wait.
- **State in GitHub:** each posted review hides what was reviewed (`[posting] embed_state`), so a new machine or a cloud routine picks up where the bot left off instead of re-reviewing.
- **REST-only GitHub** (`gh_rest_only`), switched on automatically when GraphQL or `gh pr` is refused, as behind a cloud routine's proxy.
- **Experimental routine mode:** `reviewer-bot routine next` / `routine submit` plus a committed `reviewer-bot-routine` skill let a scheduled Claude Code cloud task orchestrate the agents. See `docs/ROUTINES.md`.
- The review is split into prepare / complete, so a held or routine review concludes without re-running Claude.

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
