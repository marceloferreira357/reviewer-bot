# Configuration

There are two TOML files in the repo root. Both are optional and validated at
startup; a typo or an out-of-range value stops the app with a message that
names the key.

| File | Committed | What goes in it |
|---|---|---|
| `config.toml` | yes | **Team defaults**: skills, per-repo test notes, budgets, posting style |
| `config.local.toml` | no (gitignored) | **Your overrides**: where your clones are, dry run, model, hours |

Tables merge key by key, and a value in `config.local.toml` wins.
`uv run reviewer-bot init` writes a starter local file (see
`config.local.example.toml`). `uv run reviewer-bot config` prints the merged
result, and `s` in the app shows it too.

Relative paths resolve against the directory the files are in.

## Top level

| Key | Default | |
|---|---|---|
| `data_dir` | `"data"` | SQLite DB, log, lock file, worktrees, fallback clones |
| `checkouts_root` | `"~/Developer"` | Your clones live at `<checkouts_root>/<repo-name>`; worktrees are added to them |
| `gh_bin` | `"gh"` | GitHub CLI executable |
| `plugin_dirs` | `[]` | Claude Code plugins loaded into every review (`--plugin-dir`) |

## `[schedule]`

| Key | Default | |
|---|---|---|
| `poll_interval_minutes` | `45` | Time between automatic checks |
| `active_hours` | `""` | `"08:30-19:00"` local time; overnight windows such as `"22:00-06:00"` work. `r` ignores it |
| `active_days` | `[]` | `["mon","tue","wed","thu","fri"]`; empty means every day |
| `max_reviews_per_cycle` | `3` | Reviews started per check; the rest queue for the next one |
| `order` | `"risk"` | Which waiting PRs are reviewed first: `risk` (riskiest first: migrations, auth, money, size, untested code, past blockers), `oldest` or `newest` |
| `snooze_hours` | `24` | How long `z` (or `reviewer-bot snooze`) holds a PR back |
| `max_parallel_reviews` | `1` (team file: `2`) | Reviews running at the same time, 1–8 |

## `[tests]`

| Key | Default | |
|---|---|---|
| `mode` | `"local"` | `local` runs the planned suites here · `ci` uses the PR's own CI checks (nothing runs locally; a review waits for CI, then posts without another Claude run) · `off`. `T` in the app or `--tests` switches it |
| `ci_ignore` | `["*coderabbit*"]` | CI checks that aren't tests, as globs |
| `fallback_to_ci` | `true` | In `local` mode, a repo you haven't set up locally (no clone with installed dependencies) uses its PR's CI results instead |
| `ci_wait_minutes` | `60` | In `ci` mode, how long a finished review waits for running CI before posting anyway |
| `kinds` | all | Test kinds the bot may run: `unit` `integration` `e2e` `smoke` `regression` |
| `max_spec_files_per_kind` | `5` | Spec files per kind, most relevant first |
| `output_tail_lines` | `60` | Test output Claude reads per command; full logs are the biggest token cost |
| `workers` | `2` | Worker processes per test command (`--maxWorkers`, `pytest -n`), 1–16 |
| `timeout_minutes` | `15` | Wall-clock budget for test runs in one review |
| `block_on_not_run` | `false` | Request changes when the tests couldn't run at all |
| `flaky_after` | `2` | Times a spec must be seen failing on the base branch before it's known flaky: then its failures never block and the runner doesn't re-check it |

The worst-case CPU load is `max_parallel_reviews × workers` test processes.

### Which tests a PR gets

The kinds are planned **per PR, in Python, for free** (`testplan.py`), from
the changed files:

| Change | Kinds |
|---|---|
| Docs, images only | none |
| Any source file | unit, regression (the existing specs of the callers) |
| Migrations, SQL, ORM, repositories, queues, events, external clients | + integration |
| Routes, controllers, resolvers, pages | + e2e |
| Bootstrap, `package.json`, Docker, SST/serverless, tsconfig, env, CI | + smoke |
| A spec file itself | that spec, in its kind |

On a re-review, only the files changed **since the last review** are planned,
so a one-line unit fix doesn't re-run e2e. Claude then picks the concrete
specs, at most `max_spec_files_per_kind` per kind, and runs them with the
repo's `test_commands`. If a prerequisite such as a database or credentials is
missing, it checks once and reports that kind as *not run*, with the reason,
instead of trying to set it up.
On a laptop, `2 × 2` is a sensible ceiling.

## `[filters]`

| Key | Default | |
|---|---|---|
| `sources` | `["direct", "assigned"]` | Which PRs are yours: `direct` (review requested from you by name), `assigned` (you're an assignee), `team` (requested from a team you're in) |
| `skip_drafts` | `true` | |
| `repos_allow` / `repos_deny` | `[]` | Repo names or `owner/name` |
| `authors_skip` | dependabot, renovate | |
| `labels_skip` | `wip`, `do-not-review`, `no-bot-review` | Case-insensitive |
| `max_changed_lines` | `20000` | Lines to review above which a PR waits for a human (`R` reviews it anyway). Generated files and whole-file deletions don't count. `0` = no limit. Past GitHub's ~20k-line diff limit the bot diffs your clone |
| `ignore_paths` | lockfiles, snapshots, `dist/`, `*.min.*`, generated code | Not counted, not test-planned, excluded from what the agents read |
| `re_review_after_approval` | `true` | Re-review an approved PR when new code lands |

## `[posting]`

| Key | Default | |
|---|---|---|
| `dry_run` | `false` | Record, don't post. Same as `--dry-run`, or `m` in the app |
| `approve_event` | `"APPROVE"` | `"COMMENT"` keeps the final click for you |
| `request_changes_event` | `"REQUEST_CHANGES"` | `"COMMENT"` for a softer bot |
| `inline_comments` | `true` | Findings on diff lines become line comments |
| `min_comment_severity` | `"nit"` | `"important"` posts blockers only |
| `signature` | … | Appended to every review body |
| `language` | `""` | Language for summaries and comments, e.g. `"Portuguese"`; empty = English |
| `tone` | `"neutral"` | `neutral` · `friendly` (encouraging) · `concise` (terse) |
| `split_suggestion_lines` | `1500` | Over this many changed lines across several areas, the review suggests how to split the PR. `0` = never |
| `conflict_warnings` | `true` | Warn in the review when another open PR the bot tracks changes the same lines |
| `embed_state` | `true` | Hide what was reviewed in each posted review, so another machine or a routine resumes from it |

When a dry-run review is followed by going live, and the PR head hasn't moved,
the stored review is posted as-is, without re-running Claude.

## `[verdict]`

| Key | Default | What it does |
|---|---|---|
| `strictness` | `"balanced"` | How high the bar to block a PR is. `strict`: every important finding blocks. `balanced`: every important finding is weighed by the verifier, and only problems likely to hit real users block; real but rare edge cases (two requests racing, a retry after a partial failure, a normally-set config missing) and hardening are posted as "should fix" and don't block. A re-review doesn't add new blockers on files the author didn't touch since the last review, and a blocker the author answered ("by design", "won't fix") or resolved stops blocking. `lenient`: like balanced, but only security holes, data loss, money errors and a broken main flow block |
| `blocking_severities` | `["important"]` | Finding severities that request changes |
| `block_on_test_failures` | `true` | A test suite the PR broke requests changes |

## `[notify]`

| Key | Default | |
|---|---|---|
| `webhook_url_env` | `""` | **Name** of the environment variable holding the webhook URL (Slack, Teams, Discord, Mattermost…). The URL is a secret, so it never goes in a config file, and a URL here is refused |
| `format` | `"slack"` | `slack` sends `{"text": …}`; `json` sends the whole event |
| `events` | finished, failed | `review_finished` · `review_failed` · `held_for_ci` |

## `[learning]`

The bot learns which of its findings authors act on (no tokens: GitHub data and
SQLite). Each posted finding ends up **fixed** (a re-review found it resolved),
**pushed back** (a reply like "won't fix" or "false positive", or a resolved
thread merged unchanged), **ignored** (merged with it still open) or dropped
(closed unmerged). `reviewer-bot quality` and the dashboard (`d`) show the
act-on rate per agent, per lens (`specialists [docs]`), per repo and per path.

| Key | Default | What it does |
|---|---|---|
| `enabled` | `true` | Track outcomes and use them |
| `min_samples` | `15` | Decided findings an agent or lens needs before its score is used |
| `demote_below` | `0.2` | Non-blocking findings from an agent or lens acted on less than this go in a collapsed section instead of inline comments. `0` = never. Blocking findings are never demoted |
| `skip_below` | `0` (off) | Opt-in: stop running an agent, or a `specialists` lens, acted on less than this. Required agents always run |
| `team_memory` | `true` | When someone answers a finding "by design", "won't fix", "intended"…, remember it for that repo and area: the agents are told, and non-blocking findings that repeat it are left out. `reviewer-bot memory` lists the rules; `memory forget <id>` drops one |

## Profiles (teams and companies)

`profiles/<name>.toml` holds one team's or company's settings: repos, agents,
verdict rules, language, notifications… Run with `--profile <name>` or
`REVIEWER_BOT_PROFILE=<name>`. Layering is config.toml < plugins < profile <
config.local.toml, and each profile gets its **own data folder** (database,
logs, worktrees), so several teams can share one install. See
`profiles/example.toml`.

## `[budget]`

| Key | Default | |
|---|---|---|
| `max_usd_per_review` | `0` (∞) | Cap per Claude session (`--max-budget-usd`). `0` = unlimited: a review is never cut off half-way |
| `max_usd_per_day` | `0` (∞) | No new reviews start after this today. `0` = unlimited, shown as `∞` |
| `max_usd_per_month` | `0` (∞) | Same, for this calendar month; shown in the top bar |
| `large_pr_lines` | `3000` | Above this many lines to review, a PR is "large" |
| `max_usd_per_large_review` | `0` (∞) | Cap for large PRs. `0` = unlimited |
| `large_pr_timeout_minutes` | `120` | Timeout for large PRs |
| `max_attempts` | `3` | Errors in a row before a PR is parked as *failed* |

## `[claude]`

| Key | Default | |
|---|---|---|
| `bin` | `"claude"` | |
| `model` / `fallback_model` | `""` | Empty means your Claude Code default |
| `first_review_effort` | `"high"` | low · medium · high · xhigh · max |
| `re_review_effort` | `"medium"` | Re-reviews focus on the delta, so they can be cheaper |
| `first_review_effort_by_tier` | `{ x-large = "medium" }` | First-review effort for PR size tiers that should differ: `small` (< 200 lines) · `medium` (< 800) · `large` (< 3,000) · `x-large`. E.g. `{ x-large = "medium" }`. code-review's effort is most of a big PR's cost |
| `timeout_minutes` | `60` | Kills a stuck session |
| `strict_mcp` | `true` | Loads no MCP servers in reviews (saves tokens every turn) |
| `permission_mode` | `"auto"` | Lets Claude run tests without prompts; GitHub writes and pushes stay blocked |
| `setting_sources` | `"project,local"` | Claude settings loaded in reviews. Leaving out `user` keeps your personal hooks, plugins and settings out of every agent's context. `""` loads them all |
| `disable_auto_memory` | `true` | Keeps your Claude auto-memory out of review sessions |
| `orchestrator` | `"python"` | `"python"`: Python starts each agent in its own session and merges the results. `"claude"`: one orchestrator session does it (routines use this) |
| `trusted_agents` | `["code-review"]` | With `[verdict] strictness = "strict"`: agents whose important findings aren't re-checked. Other strictness levels weigh every blocker |
| `verify_model` / `verify_effort` | `"sonnet"` / `"medium"` | The verifier session that weighs important findings before they can block. Empty model = `model` |
| `lean_agents` | `true` | Agents Python runs itself (all but code-review, plus the verifier and follow-up) start without project settings (CLAUDE.md, `.claude/rules`, the skill list, hooks) and read CLAUDE.md themselves when they need it. A big CLAUDE.md is paid for once per session otherwise: in one repo this cut a session's fixed context from ~45k tokens to ~7k |
| `agent_tools` | `["Read", "Grep", "Glob", "Bash"]` | The only tools lean agents get |
| `high_risk_effort` | `"high"` | A high-risk PR's first review runs code-review at least at this effort, whatever its size tier says. `""` = no bump |
| `followup_model` | `"sonnet"` | Re-reviews: checks which previous findings the new commits fixed |

## `[ui]`

`animate_splash` · `desktop_notifications` (macOS, Linux `notify-send`,
Windows toast) · `show_subagent_steps` · `reduced_motion` (turns off
celebrations, row flashes, the typewriter and count-ups; spinners stay).

## `[repos.<name>]`

| Key | |
|---|---|
| `instructions` | Added to the prompt for this repo, such as how to run its tests and what never to run |
| `checkout` | Your clone of this repo, if it isn't at `<checkouts_root>/<name>` |
| `link_node_modules` | Reuse the clone's `node_modules` in the worktree (default `true`) |
| `test_commands` | `{unit = "…", integration = "…", e2e = "…", smoke = "…", regression = "…"}`: how to run one spec of each kind here, used verbatim (no tokens spent working out the setup) |
| `test_rules` | `[{paths = [globs], kinds = [...], reason = "…"}]`: extra planning rules for this repo |

## `[[skills]]`

See [SKILLS.md](SKILLS.md).
